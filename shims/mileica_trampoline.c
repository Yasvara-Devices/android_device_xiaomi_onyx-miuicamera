#include <stdint.h>
#include <stddef.h>
#include <dlfcn.h>
#ifdef MITIE_P010_UPCONVERT
#include <arm_neon.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#endif

#define ANDROID_LOG_INFO  4
#define ANDROID_LOG_WARN  5
#define ANDROID_LOG_ERROR 6

extern int __android_log_print(int prio, const char *tag, const char *fmt, ...);
extern void *memcpy(void *dst, const void *src, size_t n);
extern void *memset(void *dst, int c, size_t n);

#ifndef TAG
#define TAG "MiLeicaTrampoline"
#endif
#ifndef REAL_PLUGIN_PATH
#define REAL_PLUGIN_PATH "/odm/lib64/libmileicafilter_venice.so"
#endif
#ifndef REAL_PLUGIN_CTOR
#define REAL_PLUGIN_CTOR "_ZN19MiLeicaFilterPluginC1Ev"
#endif
#ifndef REAL_PLUGIN_SIZE
#define REAL_PLUGIN_SIZE 0x188
#endif
#ifndef PLUGIN_NAME_STR
#define PLUGIN_NAME_STR  "com.xiaomi.plugin.mileicafilter"
#endif
#ifndef ONYX_IMAGE_PARAMS_SIZE
#define ONYX_IMAGE_PARAMS_SIZE 0xa8
#endif

#ifndef MAX_PORTS
#define MAX_PORTS 8
#endif
#ifndef MAX_FRAMES_PER_PORT
#define MAX_FRAMES_PER_PORT 4
#endif

/* libc++ std::string (64-bit long layout) */
typedef struct {
    uint64_t cap;   /* odd = long string; cap = alloc_size | 1 */
    uint64_t size;
    char *data;
} libcxx_string_t;

/* Minimal libc++ RB-tree node & map<uint32_t, std::vector<ImageParams>> */
typedef struct rb_node {
    struct rb_node *left;      /* +0x00 */
    struct rb_node *right;     /* +0x08 */
    struct rb_node *parent;    /* +0x10 */
    uint64_t is_black;         /* +0x18 */
    uint32_t key;              /* +0x20 */
    uint32_t pad;              /* +0x24 */
    void *vec_begin;           /* +0x28 */
    void *vec_end;             /* +0x30 */
    void *vec_cap;             /* +0x38 */
} rb_node_t;

typedef struct {
    rb_node_t *begin_node;     /* +0x00 */
    rb_node_t *root_left;      /* +0x08 (end_node.__left_) */
    uint64_t size;             /* +0x10 */
} rb_map_t;

/* Venice ProcessRequestInfo: inputBuffersMap (+0x00), outputBuffersMap (+0x18), ... frameNum (+0x48) */
typedef struct {
    rb_map_t input_map;        /* +0x00 .. +0x17 */
    rb_map_t output_map;       /* +0x18 .. +0x2f */
    uint8_t mid[0x18];         /* +0x30 .. +0x47 */
    uint32_t frame_num;        /* +0x48 */
    uint8_t tail[0x54];        /* +0x4c .. +0x9f */
} venice_process_req_t;

/* Venice ImageParams (0x130 bytes exact — verified from std::vector<ImageParams> stride) */
typedef struct __attribute__((aligned(16))) {
    uint8_t raw[0x130];
} venice_image_params_t;

typedef struct {
    void **vtable;
    void *real_plugin;
} onyx_plugin_wrapper_t;

typedef struct {
    void **vtable;
} trampoline_provider_t;

/* Imported symbols from libmialgoengine.so / libc++ */
extern void *_Znwm(size_t n);
extern void _ZdlPvm(void *p, size_t n);
extern void _ZN7mialgo215ProviderManager3addEPNS_8ProviderE(void *mgr, void *provider);
extern void _ZN7mialgo28ProviderD2Ev(void *self);
extern uint32_t _ZN20PluginWraperProvider23PLUMA_INTERFACE_VERSIONE;
extern libcxx_string_t _ZN20PluginWraperProvider19PLUMA_PROVIDER_TYPEE;

static void *g_real_handle = NULL;
#ifdef REAL_PROV_VTABLE_DELTA
typedef void *(*create_fn)(void *);
static create_fn g_real_create = NULL;
#else
typedef void (*ctor_fn)(void *);
static ctor_fn g_real_ctor = NULL;
#endif

static inline void **real_vt(onyx_plugin_wrapper_t *w) {
    return *(void ***)w->real_plugin;
}

static uint8_t g_dummy_img_flag = 0;

/* MiMetadata::find(uint32_t tag) helper for Smart-Trigger plugins */
typedef struct {
    size_t index;
    uint32_t tag;
    uint8_t type;
    uint8_t pad[3];
    size_t count;
    const void *data;
} mi_meta_entry_t;

typedef mi_meta_entry_t (*mi_meta_find_fn)(const void *meta, uint32_t tag);
static mi_meta_find_fn g_meta_find = NULL;
static int g_meta_find_checked = 0;

static mi_meta_entry_t query_meta_tag(const void *params, uint32_t tag) {
    mi_meta_entry_t empty;
    memset(&empty, 0, sizeof(empty));
    if (!params) return empty;
    if (!g_meta_find_checked) {
        g_meta_find = (mi_meta_find_fn)dlsym(RTLD_DEFAULT, "_ZNK10MiMetadata4findEj");
        g_meta_find_checked = 1;
    }
    if (!g_meta_find) return empty;
    const void *meta = *(const void *const *)((const uint8_t *)params + 0x18);
    if (!meta) return empty;
    return g_meta_find(meta, tag);
}

#define TAG_ANDROID_CONTROL_ZOOM_RATIO         0x0001002fu
#define TAG_ANDROID_STATISTICS_FACE_RECTANGLES 0x00110006u

#ifdef ALLOC_PER_REQ_OBJ
static uint8_t __attribute__((aligned(16))) g_per_req_ctx[0x100];
static uint8_t __attribute__((aligned(16))) g_per_req_obj[0x308];
static void reset_per_req_obj(void) {
    memset(g_per_req_ctx, 0, sizeof(g_per_req_ctx));
    memset(g_per_req_obj, 0, sizeof(g_per_req_obj));
    *(int32_t *)(g_per_req_obj + 0x48) = -1;
    *(void **)(g_per_req_obj + 0x300) = g_per_req_ctx;
}
#endif

static void translate_image_params(const uint8_t *onyx, venice_image_params_t *venice) {
    memset(venice, 0, sizeof(*venice));
    if (!onyx) return;

    /* Common header fields: format (+0x00), width (+0x04), height (+0x08), bufferType (+0x18) */
    memcpy(venice->raw + 0x00, onyx + 0x00, 0x1c);

    /* planeStride (+0x24 -> +0x38), sliceheight (+0x28 -> +0x3c) */
    memcpy(venice->raw + 0x38, onyx + 0x24, 8);

    /* std::shared_ptr<MiMetadata> pMetadata (+0x30..+0x3f -> +0x40..+0x4f) - borrowed! */
    memcpy(venice->raw + 0x40, onyx + 0x30, 16);

    /* numberOfPlanes (+0x60 -> +0x70), fd[3] (+0x64..+0x6f -> +0x74..+0x7f), plane[3] (+0x70..+0x87 -> +0x80..+0x97) */
    memcpy(venice->raw + 0x70, onyx + 0x60, 0x28);

    /* native_handle_t* pNativeHandle (+0x88 -> +0xb0) */
    memcpy(venice->raw + 0xb0, onyx + 0x88, 8);

    /* Venice ImageParams +0x100: pointer to output/status byte written by SdSrPlugin etc. */
    *(uint8_t **)(venice->raw + 0x100) = &g_dummy_img_flag;
}

static const rb_node_t *rb_next(const rb_node_t *n, const rb_node_t *end_node) {
    if (!n || n == end_node) return end_node;
    if (n->right) {
        n = n->right;
        while (n->left) n = n->left;
        return n;
    }
    while (n->parent && n->parent != end_node && n == n->parent->right) {
        n = n->parent;
    }
    return n->parent ? n->parent : end_node;
}

static rb_node_t *build_bst(rb_node_t *nodes, int lo, int hi, rb_node_t *parent) {
    if (lo > hi) return NULL;
    int mid = (lo + hi) / 2;
    rb_node_t *n = &nodes[mid];
    n->parent = parent;
    n->is_black = 1;
    n->left = build_bst(nodes, lo, mid - 1, n);
    n->right = build_bst(nodes, mid + 1, hi, n);
    return n;
}

static int translate_buffer_map(const rb_map_t *onyx_map, rb_map_t *venice_map,
                                rb_node_t *out_nodes,
                                venice_image_params_t out_imgs[MAX_PORTS][MAX_FRAMES_PER_PORT]) {
    const rb_node_t *end_node = (const rb_node_t *)&onyx_map->root_left;
    const rb_node_t *cur = onyx_map->begin_node;
    int count = 0;
    while (cur && cur != end_node && count < MAX_PORTS) {
        memset(&out_nodes[count], 0, sizeof(rb_node_t));
        out_nodes[count].key = cur->key;
        int nframes = 0;
        if (cur->vec_begin && cur->vec_end && cur->vec_end > cur->vec_begin) {
            size_t span = (const uint8_t *)cur->vec_end - (const uint8_t *)cur->vec_begin;
            nframes = (int)(span / ONYX_IMAGE_PARAMS_SIZE);
            if (nframes < 1) nframes = 1;
            if (nframes > MAX_FRAMES_PER_PORT) nframes = MAX_FRAMES_PER_PORT;
            for (int f = 0; f < nframes; f++) {
                const uint8_t *src = (const uint8_t *)cur->vec_begin + (size_t)f * ONYX_IMAGE_PARAMS_SIZE;
                translate_image_params(src, &out_imgs[count][f]);
            }
            out_nodes[count].vec_begin = &out_imgs[count][0];
            out_nodes[count].vec_end = &out_imgs[count][nframes];
            out_nodes[count].vec_cap = &out_imgs[count][nframes];
        }
        count++;
        cur = rb_next(cur, end_node);
    }
    if (count > 0) {
        venice_map->root_left = build_bst(out_nodes, 0, count - 1, (rb_node_t *)&venice_map->root_left);
        venice_map->begin_node = &out_nodes[0];
        venice_map->size = (uint64_t)count;
    } else {
        venice_map->root_left = NULL;
        venice_map->begin_node = (rb_node_t *)&venice_map->root_left;
        venice_map->size = 0;
    }
    return count;
}

/* ===== Wrapped PluginWraper vtable methods ===== */

static int wrap_initialize(onyx_plugin_wrapper_t *w, void *create_info, const void *onyx_iface) {
    typedef int (*init_fn)(void *, void *, const void *);
    uint8_t padded_iface[0x80];
    memset(padded_iface, 0, sizeof(padded_iface));
    if (onyx_iface) {
        memcpy(padded_iface, onyx_iface, 0x58);
    }
    uint32_t op_mode = create_info ? *(const uint32_t *)((const uint8_t *)create_info + 0x40) : 0;
    uint32_t node_type = create_info ? *(const uint32_t *)((const uint8_t *)create_info + 0x44) : 0;
    void *meta = create_info ? *(void *const *)((const uint8_t *)create_info + 0x48) : NULL;
    __android_log_print(ANDROID_LOG_INFO, TAG, "initialize: ci=%p opMode=0x%x nodeType=%u meta=%p",
                        create_info, op_mode, node_type, meta);
    init_fn fn = (init_fn)real_vt(w)[0x00 / 8];
#ifdef TRANSLATE_CREATE_INFO_NODEMASK
    uint8_t v_ci[0x140];
    memset(v_ci, 0, sizeof(v_ci));
    if (create_info) {
        memcpy(v_ci, create_info, 0xf8);
        uint32_t onyx_node_mask = *(const uint32_t *)((const uint8_t *)create_info + 0xd8);
        uint32_t onyx_feat_type = *(const uint32_t *)((const uint8_t *)create_info + 0xdc);
        *(uint32_t *)(v_ci + 0xf8) = onyx_node_mask;
        *(uint32_t *)(v_ci + 0xfc) = onyx_feat_type;
        __android_log_print(ANDROID_LOG_INFO, TAG, "initialize: translated nodeMask=0x%x featType=%u",
                            onyx_node_mask, onyx_feat_type);
    }
    int rc = fn(w->real_plugin, create_info ? (void *)v_ci : NULL, padded_iface);
#else
    int rc = fn(w->real_plugin, create_info, padded_iface);
#endif
    __android_log_print(ANDROID_LOG_INFO, TAG, "initialize -> rc=%d", rc);
    return rc;
}

#define NAKED_FWD(name, off_str) \
__attribute__((naked)) static void name(void) { \
    __asm__ volatile( \
        "ldr x0, [x0, #8]\n" \
        "ldr x16, [x0]\n" \
        "ldr x16, [x16, #" off_str "]\n" \
        "br x16\n" \
    ); \
}

#ifdef SKIP_PREPROCESS
static int wrap_preProcess(onyx_plugin_wrapper_t *w, void *info) {
    (void)w; (void)info;
    return 0;
}
#else
NAKED_FWD(wrap_preProcess, "0x08")
#endif
/* +0x10 = needPreProcess(MiaParams): Onyx sizeof(MiaParams) == 0x70; zero-pad to
 * 256B so Venice trailing fields never touch adjacent Onyx stack shared_ptrs. */
static int wrap_vt10(onyx_plugin_wrapper_t *w, void *params) {
#ifdef SKIP_PREPROCESS
    (void)w; (void)params;
    return 0;
#else
    typedef int (*fn_t)(void *, void *);
    uint8_t padded_params[256];
    memset(padded_params, 0, sizeof(padded_params));
    if (params) {
        memcpy(padded_params, params, 0x70);
    }
    return ((fn_t)real_vt(w)[0x10 / 8])(w->real_plugin, padded_params);
#endif
}
NAKED_FWD(wrap_vt18,       "0x18")
NAKED_FWD(wrap_vt20,       "0x20")

#ifdef MITIE_P010_UPCONVERT
typedef struct {
    uint64_t len;
    uint32_t fd;
    uint32_t fd_flags;
    uint64_t heap_flags;
} dma_heap_alloc_data_t;

typedef struct {
    uint64_t flags;
} dma_buf_sync_t;

#define MITIE_DMA_HEAP_IOCTL_ALLOC 0xc0184800u
#define MITIE_DMA_BUF_IOCTL_SYNC   0x40086200u
#define MITIE_DMA_BUF_SYNC_WRITE   (1ull << 1)
#define MITIE_DMA_BUF_SYNC_START   (0ull << 2)
#define MITIE_DMA_BUF_SYNC_END     (1ull << 2)

static int alloc_p010_dmabuf(size_t total_bytes, void **out_map) {
    static const char *heaps[] = {
        "/dev/dma_heap/qcom,system",
        "/dev/dma_heap/system",
    };
    int heap_fd = -1;
    for (int i = 0; i < 2; i++) {
        heap_fd = open(heaps[i], O_RDONLY | O_CLOEXEC);
        if (heap_fd >= 0) break;
    }
    if (heap_fd < 0) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "P010: failed to open /dev/dma_heap");
        return -1;
    }
    dma_heap_alloc_data_t req;
    memset(&req, 0, sizeof(req));
    req.len = total_bytes;
    req.fd_flags = O_RDWR | O_CLOEXEC;
    int rc = ioctl(heap_fd, MITIE_DMA_HEAP_IOCTL_ALLOC, &req);
    close(heap_fd);
    if (rc < 0 || (int)req.fd < 0) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "P010: DMA_HEAP_IOCTL_ALLOC failed rc=%d len=%zu", rc, total_bytes);
        return -1;
    }
    void *ptr = mmap(NULL, total_bytes, PROT_READ | PROT_WRITE, MAP_SHARED, (int)req.fd, 0);
    if (ptr == MAP_FAILED) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "P010: mmap failed len=%zu", total_bytes);
        close((int)req.fd);
        return -1;
    }
    *out_map = ptr;
    return (int)req.fd;
}

static void upconvert_plane_u8_to_p010(const uint8_t *src, uint32_t src_stride,
                                       uint8_t *dst, uint32_t dst_stride,
                                       uint32_t width, uint32_t rows) {
    uint8x16_t zero = vdupq_n_u8(0);
    for (uint32_t r = 0; r < rows; r++) {
        const uint8_t *s = src + (size_t)r * src_stride;
        uint8_t *d = dst + (size_t)r * dst_stride;
        uint32_t x = 0;
        for (; x + 16 <= width; x += 16) {
            uint8x16_t v = vld1q_u8(s + x);
            /* Little-endian P010: low byte = 0, high byte = v8 => uint16_t(v8 << 8) */
            uint8x16_t lo = vzip1q_u8(zero, v);
            uint8x16_t hi = vzip2q_u8(zero, v);
            vst1q_u8(d + (x << 1), lo);
            vst1q_u8(d + (x << 1) + 16, hi);
        }
        uint16_t *d16 = (uint16_t *)(d + (x << 1));
        for (; x < width; x++) {
            *d16++ = (uint16_t)s[x] << 8;
        }
    }
}
#endif

static int wrap_processRequest(onyx_plugin_wrapper_t *w, const uint8_t *onyx_req) {
    typedef int (*proc_fn)(void *, void *);
    if (!onyx_req) {
        return 0;
    }

    const rb_map_t *in_map = (const rb_map_t *)(onyx_req + 0x00);
    const rb_map_t *out_map = (const rb_map_t *)(onyx_req + 0x18);
    if (!in_map->begin_node || !out_map->begin_node || in_map->size == 0 || out_map->size == 0) {
        __android_log_print(ANDROID_LOG_WARN, TAG, "processRequest: empty input/output map");
        return 0;
    }

    venice_image_params_t v_in[MAX_PORTS][MAX_FRAMES_PER_PORT];
    venice_image_params_t v_out[MAX_PORTS][MAX_FRAMES_PER_PORT];
    rb_node_t in_nodes[MAX_PORTS];
    rb_node_t out_nodes[MAX_PORTS];
    venice_process_req_t v_req;
    memset(&v_req, 0, sizeof(v_req));

    int n_in = translate_buffer_map(in_map, &v_req.input_map, in_nodes, v_in);
    int n_out = translate_buffer_map(out_map, &v_req.output_map, out_nodes, v_out);
    /* v_req.mid (+0x30) is std::vector<std::string> on Venice — keep zero-initialized (empty) */
    v_req.frame_num = *(const uint32_t *)(onyx_req + 0x48);
#ifdef ALLOC_PER_REQ_OBJ
    /* Venice ProcessRequestInfo +0x70 = std::shared_ptr<PerReqObj> {ptr, ctrl=NULL} */
    void *per_req_sp[2] = { g_per_req_obj, NULL };
    memcpy(((uint8_t *)&v_req) + 0x70, per_req_sp, sizeof(per_req_sp));
#endif

    const uint8_t *onyx_in = (const uint8_t *)in_map->begin_node->vec_begin;
    const uint8_t *onyx_out = (const uint8_t *)out_map->begin_node->vec_begin;
    uint32_t fmt = onyx_in ? *(const uint32_t *)(onyx_in + 0x00) : 0;
    uint32_t wid = onyx_in ? *(const uint32_t *)(onyx_in + 0x04) : 0;
    uint32_t hgt = onyx_in ? *(const uint32_t *)(onyx_in + 0x08) : 0;
    uint32_t stride = onyx_in ? *(const uint32_t *)(onyx_in + 0x24) : 0;
    void *in_h = onyx_in ? *(void *const *)(onyx_in + 0x88) : NULL;
    void *out_h = onyx_out ? *(void *const *)(onyx_out + 0x88) : NULL;
    __android_log_print(ANDROID_LOG_INFO, TAG,
                        "processRequest: frame=%u inPorts=%d outPorts=%d fmt=0x%x %ux%u stride=%u inH=%p outH=%p",
                        v_req.frame_num, n_in, n_out, fmt, wid, hgt, stride, in_h, out_h);

#ifdef MITIE_P010_UPCONVERT
    int p10_fd = -1;
    void *p10_map = NULL;
    size_t p10_total = 0;
    if (n_in > 0 && wid > 0 && hgt > 0 && stride >= wid && stride < wid * 2) {
        uint32_t sliceh = *(const uint32_t *)(v_in[0][0].raw + 0x3c);
        const uint8_t *y_src = *(const uint8_t *const *)(v_in[0][0].raw + 0x80);
        const uint8_t *uv_src = *(const uint8_t *const *)(v_in[0][0].raw + 0x88);
        if (y_src && uv_src) {
            uint32_t p10_stride = ((wid * 2u) + 63u) & ~63u;
            uint32_t p10_sliceh = (sliceh >= hgt) ? sliceh : hgt;
            size_t y_bytes = (size_t)p10_stride * p10_sliceh;
            size_t uv_bytes = (size_t)p10_stride * ((hgt + 1u) / 2u);
            p10_total = (y_bytes + uv_bytes + 4095u) & ~(size_t)4095u;
            p10_fd = alloc_p010_dmabuf(p10_total, &p10_map);
            if (p10_fd >= 0 && p10_map) {
                dma_buf_sync_t sync_start = { MITIE_DMA_BUF_SYNC_START | MITIE_DMA_BUF_SYNC_WRITE };
                dma_buf_sync_t sync_end   = { MITIE_DMA_BUF_SYNC_END   | MITIE_DMA_BUF_SYNC_WRITE };
                ioctl(p10_fd, MITIE_DMA_BUF_IOCTL_SYNC, &sync_start);
                upconvert_plane_u8_to_p010(y_src, stride, (uint8_t *)p10_map, p10_stride, wid, hgt);
                upconvert_plane_u8_to_p010(uv_src, stride, (uint8_t *)p10_map + y_bytes, p10_stride, wid, (hgt + 1u) / 2u);
                ioctl(p10_fd, MITIE_DMA_BUF_IOCTL_SYNC, &sync_end);

                *(uint32_t *)(v_in[0][0].raw + 0x38) = p10_stride;
                *(uint32_t *)(v_in[0][0].raw + 0x3c) = p10_sliceh;
                *(int32_t *)(v_in[0][0].raw + 0x74) = p10_fd;
                *(int32_t *)(v_in[0][0].raw + 0x78) = p10_fd;
                *(void **)(v_in[0][0].raw + 0x80) = p10_map;
                *(void **)(v_in[0][0].raw + 0x88) = (uint8_t *)p10_map + y_bytes;
                __android_log_print(ANDROID_LOG_INFO, TAG,
                                    "P010: upconverted NV12 %ux%u (stride=%u) -> P010 fd=%d stride=%u total=%zu",
                                    wid, hgt, stride, p10_fd, p10_stride, p10_total);
            }
        }
    }
#endif

    proc_fn fn = (proc_fn)real_vt(w)[0x28 / 8];
    int rc = fn(w->real_plugin, &v_req);

#ifdef MITIE_P010_UPCONVERT
    if (p10_map) {
        munmap(p10_map, p10_total);
    }
    if (p10_fd >= 0) {
        close(p10_fd);
    }
#endif

    __android_log_print(ANDROID_LOG_INFO, TAG, "processRequest -> rc=%d", rc);
    return rc;
}

static int wrap_processRequestV2(onyx_plugin_wrapper_t *w, void *req2) {
    typedef int (*fn_t)(void *, void *);
#ifdef WRAP_PROCESS_REQ_V2
    if (!req2) return 0;
    const uint8_t *onyx_req = (const uint8_t *)req2;
    const rb_map_t *in_map = (const rb_map_t *)(onyx_req + 0x00);
    venice_image_params_t v_in[MAX_PORTS][MAX_FRAMES_PER_PORT];
    rb_node_t in_nodes[MAX_PORTS];
    uint8_t v_req2[0xa0];
    memset(v_req2, 0, sizeof(v_req2));
    int n_in = (in_map->begin_node && in_map->size > 0)
        ? translate_buffer_map(in_map, (rb_map_t *)(v_req2 + 0x00), in_nodes, v_in) : 0;
    /* ProcessRequestInfoV2 is inplace: only inputBuffersMap at +0x00..+0x17; copy remaining fields verbatim */
    memcpy(v_req2 + 0x18, onyx_req + 0x18, 0x88);
    uint32_t v2_fmt = 0;
    int v2_nframes = 0;
    if (n_in > 0 && in_nodes[0].vec_begin && in_nodes[0].vec_end) {
        v2_fmt = *(const uint32_t *)((const uint8_t *)in_nodes[0].vec_begin + 0x00);
        v2_nframes = (int)(((const uint8_t *)in_nodes[0].vec_end - (const uint8_t *)in_nodes[0].vec_begin) / sizeof(venice_image_params_t));
    }
    __android_log_print(ANDROID_LOG_INFO, TAG,
                        "processRequestV2: inPorts=%d nframes=%d fmt=0x%x frameNum=%u isFirst=%u",
                        n_in, v2_nframes, v2_fmt, *(const uint32_t *)(onyx_req + 0x18), (unsigned)onyx_req[0x30]);
#ifdef DEFLICKER2_SAFE_RAW_GATE
    /* Deflicker2Detect requires multi-frame RAW10 (0x25) / RAW16 (0x20) batch (splitFrameInfos derefs vec2); bypass YUV or single-frame */
    if ((v2_fmt != 0x25u && v2_fmt != 0x20u) || v2_nframes < 2) {
        __android_log_print(ANDROID_LOG_INFO, TAG, "processRequestV2: bypass non-RAW/single-frame (fmt=0x%x nframes=%d)", v2_fmt, v2_nframes);
        return 0;
    }
#endif
    int rc = ((fn_t)real_vt(w)[0x30 / 8])(w->real_plugin, v_req2);
    __android_log_print(ANDROID_LOG_INFO, TAG, "processRequestV2 -> rc=%d", rc);
    return rc;
#else
    __android_log_print(ANDROID_LOG_WARN, TAG, "processRequestV2 called (forwarding)");
    return ((fn_t)real_vt(w)[0x30 / 8])(w->real_plugin, req2);
#endif
}

#ifdef WRAP_CUSTOMIZE_OUT
/* Onyx std::map<int, MiaFrameInfo> node: 0x48 bytes (key @ +0x1c, MiaFrameInfo[0x28] @ +0x20) */
typedef struct onyx_fi_node {
    struct onyx_fi_node *left;     /* +0x00 */
    struct onyx_fi_node *right;    /* +0x08 */
    struct onyx_fi_node *parent;   /* +0x10 */
    uint8_t is_black;              /* +0x18 */
    uint8_t pad[3];                /* +0x19 */
    int32_t key;                   /* +0x1c */
    uint8_t info[0x28];            /* +0x20 .. +0x47 */
} onyx_fi_node_t;

/* Venice std::map<int, MiaFrameInfo> node: 0x60 bytes (key @ +0x20, MiaFrameInfo[0x38] @ +0x28) */
typedef struct venice_fi_node {
    struct venice_fi_node *left;   /* +0x00 */
    struct venice_fi_node *right;  /* +0x08 */
    struct venice_fi_node *parent; /* +0x10 */
    uint64_t is_black;             /* +0x18 */
    int32_t key;                   /* +0x20 */
    int32_t pad;                   /* +0x24 */
    uint8_t info[0x38];            /* +0x28 .. +0x5f */
} venice_fi_node_t;

static venice_fi_node_t *build_vfi_bst(venice_fi_node_t *nodes, int lo, int hi, venice_fi_node_t *parent) {
    if (lo > hi) return NULL;
    int mid = (lo + hi) / 2;
    venice_fi_node_t *n = &nodes[mid];
    n->parent = parent;
    n->is_black = 1;
    n->left = build_vfi_bst(nodes, lo, mid - 1, n);
    n->right = build_vfi_bst(nodes, mid + 1, hi, n);
    return n;
}

static onyx_fi_node_t *build_ofi_bst(onyx_fi_node_t **nodes, int lo, int hi, onyx_fi_node_t *parent) {
    if (lo > hi) return NULL;
    int mid = (lo + hi) / 2;
    onyx_fi_node_t *n = nodes[mid];
    n->parent = parent;
    n->is_black = 1;
    n->left = build_ofi_bst(nodes, lo, mid - 1, n);
    n->right = build_ofi_bst(nodes, mid + 1, hi, n);
    return n;
}

static int translate_onyx_fi_map(const rb_map_t *src, rb_map_t *dst, venice_fi_node_t *pool, int max_n) {
    const rb_node_t *end_node = (const rb_node_t *)&src->root_left;
    const rb_node_t *cur = src->begin_node;
    int count = 0;
    while (cur && cur != end_node && count < max_n) {
        const onyx_fi_node_t *on = (const onyx_fi_node_t *)cur;
        memset(&pool[count], 0, sizeof(venice_fi_node_t));
        pool[count].key = on->key;
        memcpy(pool[count].info, on->info, 0x28);
        *(int32_t *)(pool[count].info + 0x30) = -1;
        count++;
        cur = rb_next(cur, end_node);
    }
    if (count > 0) {
        dst->root_left = (rb_node_t *)build_vfi_bst(pool, 0, count - 1, (venice_fi_node_t *)&dst->root_left);
        dst->begin_node = (rb_node_t *)&pool[0];
        dst->size = (uint64_t)count;
    } else {
        dst->root_left = NULL;
        dst->begin_node = (rb_node_t *)&dst->root_left;
        dst->size = 0;
    }
    return count;
}

static void free_vfi_heap_nodes(venice_fi_node_t *n, venice_fi_node_t *pool_start, venice_fi_node_t *pool_end) {
    if (!n) return;
    free_vfi_heap_nodes(n->left, pool_start, pool_end);
    free_vfi_heap_nodes(n->right, pool_start, pool_end);
    if (n < pool_start || n >= pool_end) {
        _ZdlPvm(n, sizeof(venice_fi_node_t));
    }
}

static void free_ofi_nodes(onyx_fi_node_t *n) {
    if (!n) return;
    free_ofi_nodes(n->left);
    free_ofi_nodes(n->right);
    _ZdlPvm(n, sizeof(onyx_fi_node_t));
}

static uint64_t wrap_vt38(onyx_plugin_wrapper_t *w, rb_map_t *o_out, const rb_map_t *o_in,
                          const rb_map_t *o_def, const void *extend) {
    typedef uint64_t (*fn_t)(void *, void *, const void *, const void *, const void *);
    venice_fi_node_t pool_out[16], pool_in[16], pool_def[16];
    rb_map_t v_out, v_in, v_def;
    translate_onyx_fi_map(o_out, &v_out, pool_out, 16);
    translate_onyx_fi_map(o_in, &v_in, pool_in, 16);
    translate_onyx_fi_map(o_def, &v_def, pool_def, 16);

    uint64_t rc = ((fn_t)real_vt(w)[0x38 / 8])(w->real_plugin, &v_out, &v_in, &v_def, extend);

    /* Rebuild Onyx o_out map from Venice v_out */
    onyx_fi_node_t *new_nodes[16];
    int count = 0;
    const rb_node_t *v_end = (const rb_node_t *)&v_out.root_left;
    const rb_node_t *cur = v_out.begin_node;
    while (cur && cur != v_end && count < 16) {
        const venice_fi_node_t *vn = (const venice_fi_node_t *)cur;
        onyx_fi_node_t *on = (onyx_fi_node_t *)_Znwm(sizeof(onyx_fi_node_t));
        memset(on, 0, sizeof(*on));
        on->key = vn->key;
        memcpy(on->info, vn->info, 0x28);
        uint32_t fmt = *(const uint32_t *)(on->info + 0x00);
        uint32_t wid = *(const uint32_t *)(on->info + 0x04);
        uint32_t hgt = *(const uint32_t *)(on->info + 0x08);
        __android_log_print(ANDROID_LOG_INFO, TAG, "customizeOut[%d]: fmt=%u %ux%u", on->key, fmt, wid, hgt);
        new_nodes[count++] = on;
        cur = rb_next(cur, v_end);
    }

    free_vfi_heap_nodes((venice_fi_node_t *)v_out.root_left, pool_out, pool_out + 16);

    /* Replace o_out tree */
    free_ofi_nodes((onyx_fi_node_t *)o_out->root_left);
    if (count > 0) {
        o_out->root_left = (rb_node_t *)build_ofi_bst(new_nodes, 0, count - 1, (onyx_fi_node_t *)&o_out->root_left);
        o_out->begin_node = (rb_node_t *)new_nodes[0];
        o_out->size = (uint64_t)count;
    } else {
        o_out->root_left = NULL;
        o_out->begin_node = (rb_node_t *)&o_out->root_left;
        o_out->size = 0;
    }
    return rc;
}
#else
NAKED_FWD(wrap_vt38, "0x38")
#endif
NAKED_FWD(wrap_vt40, "0x40")
NAKED_FWD(wrap_vt48, "0x48")

static int wrap_flushRequest(onyx_plugin_wrapper_t *w, void *info) {
    typedef int (*fn_t)(void *, void *);
    return ((fn_t)real_vt(w)[0x50 / 8])(w->real_plugin, info);
}

static void wrap_destroy(onyx_plugin_wrapper_t *w) {
    typedef void (*fn_t)(void *);
    ((fn_t)real_vt(w)[0x58 / 8])(w->real_plugin);
}

static int wrap_isEnabled(onyx_plugin_wrapper_t *w, void *params) {
    typedef int (*fn_t)(void *, void *);
    /* Zero-pad MiaParams so Venice-only trailing fields (e.g. shared_ptr perReqObj) read as NULL */
    uint8_t padded_params[256];
    memset(padded_params, 0, sizeof(padded_params));
    if (params) {
        memcpy(padded_params, params, 0x70);
    }
#ifdef ALLOC_PER_REQ_OBJ
    reset_per_req_obj();
    void *per_req_sp[2] = { g_per_req_obj, NULL };
    memcpy(padded_params + 0x80, per_req_sp, sizeof(per_req_sp));
#endif

#ifdef SMART_FACE_TRIGGER
    {
        mi_meta_entry_t fe = query_meta_tag(params, TAG_ANDROID_STATISTICS_FACE_RECTANGLES);
        int faces = (fe.data && fe.count >= 4) ? (int)(fe.count / 4) : 0;
        if (faces <= 0) {
            __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> 0 (smart-face: 0 faces)");
            return 0;
        }
        int en = ((fn_t)real_vt(w)[0x60 / 8])(w->real_plugin, padded_params);
        __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> 1 (smart-face: %d faces, real=%d)", faces, en);
        return 1;
    }
#elif defined(SMART_ZOOM_MIN)
    {
        mi_meta_entry_t ze = query_meta_tag(params, TAG_ANDROID_CONTROL_ZOOM_RATIO);
        float zoom = (ze.data && ze.count >= 1) ? *(const float *)ze.data : 1.0f;
        int en = ((fn_t)real_vt(w)[0x60 / 8])(w->real_plugin, padded_params);
        if (en) {
            __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> 1 (real=1, zoom=%.2fx)", zoom);
            return 1;
        }
        if (zoom >= (float)(SMART_ZOOM_MIN)) {
            __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> 1 (smart-zoom: %.2fx >= %.1fx)", zoom, (float)(SMART_ZOOM_MIN));
            return 1;
        }
        __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> 0 (smart-zoom: %.2fx < %.1fx)", zoom, (float)(SMART_ZOOM_MIN));
        return 0;
    }
#elif defined(SMART_ALWAYS_ON)
    {
        int en = ((fn_t)real_vt(w)[0x60 / 8])(w->real_plugin, padded_params);
        __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> 1 (smart-on, real=%d)", en);
        return 1;
    }
#else
    int en = ((fn_t)real_vt(w)[0x60 / 8])(w->real_plugin, padded_params);
#ifdef FORCE_ENABLE
    __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> %d (FORCED to 1)", en);
    return 1;
#else
    __android_log_print(ANDROID_LOG_INFO, TAG, "isEnabled -> %d", en);
    return en;
#endif
#endif
}

static void wrap_reset(onyx_plugin_wrapper_t *w) {
    typedef void (*fn_t)(void *);
    ((fn_t)real_vt(w)[0x68 / 8])(w->real_plugin);
}

/* +0x70 = onPrepareRequest(PrepareRequestInfo*) returning std::shared_ptr<void> via x8
 * +0x78 = onProcessDestroy(std::shared_ptr<void>)
 * Use naked AArch64 tail-calls to preserve x1..x7 and x8 indirect-return register verbatim! */
#ifdef SKIP_PREPARE
static uint64_t wrap_vt70(onyx_plugin_wrapper_t *w) {
    (void)w;
    return 0;
}
static uint64_t wrap_vt78(onyx_plugin_wrapper_t *w) {
    (void)w;
    return 0;
}
#else
__attribute__((naked)) static void wrap_vt70(void) {
    __asm__ volatile(
        "ldr x0, [x0, #8]\n"
        "ldr x16, [x0]\n"
        "ldr x16, [x16, #0x70]\n"
        "br x16\n"
    );
}

__attribute__((naked)) static void wrap_vt78(void) {
    __asm__ volatile(
        "ldr x0, [x0, #8]\n"
        "ldr x16, [x0]\n"
        "ldr x16, [x16, #0x78]\n"
        "br x16\n"
    );
}
#endif

static void wrap_dtor_d1(onyx_plugin_wrapper_t *w) {
    if (w && w->real_plugin) {
        typedef void (*fn_t)(void *);
        ((fn_t)real_vt(w)[0x88 / 8])(w->real_plugin);
        w->real_plugin = NULL;
    }
}

static void wrap_dtor_d0(onyx_plugin_wrapper_t *w) {
    wrap_dtor_d1(w);
    _ZdlPvm(w, sizeof(*w));
}

static void wrap_vt90(onyx_plugin_wrapper_t *w, void *a, void *b) {
    typedef void (*fn_t)(void *, void *, void *);
    ((fn_t)real_vt(w)[0x90 / 8])(w->real_plugin, a, b);
}

static uint64_t wrap_vt98(onyx_plugin_wrapper_t *w) {
    typedef uint64_t (*fn_t)(void *);
    return ((fn_t)real_vt(w)[0x98 / 8])(w->real_plugin);
}

static uint64_t wrap_vta0(onyx_plugin_wrapper_t *w) {
    typedef uint64_t (*fn_t)(void *);
    return ((fn_t)real_vt(w)[0xa0 / 8])(w->real_plugin);
}

static void *g_plugin_vtable[] = {
    (void *)wrap_initialize,       /* +0x00 */
    (void *)wrap_preProcess,       /* +0x08 */
    (void *)wrap_vt10,             /* +0x10 */
    (void *)wrap_vt18,             /* +0x18 */
    (void *)wrap_vt20,             /* +0x20 */
    (void *)wrap_processRequest,   /* +0x28 */
    (void *)wrap_processRequestV2, /* +0x30 */
    (void *)wrap_vt38,             /* +0x38 */
    (void *)wrap_vt40,             /* +0x40 */
    (void *)wrap_vt48,             /* +0x48 */
    (void *)wrap_flushRequest,     /* +0x50 */
    (void *)wrap_destroy,          /* +0x58 */
    (void *)wrap_isEnabled,        /* +0x60 */
    (void *)wrap_reset,            /* +0x68 */
    (void *)wrap_vt70,             /* +0x70 */
    (void *)wrap_vt78,             /* +0x78 */
    (void *)wrap_dtor_d1,          /* +0x80 */
    (void *)wrap_dtor_d0,          /* +0x88 */
    (void *)wrap_vt90,             /* +0x90 */
    (void *)wrap_vt98,             /* +0x98 */
    (void *)wrap_vta0,             /* +0xa0 */
};

/* ===== Pluma Provider vtable methods ===== */

static void prov_dtor_d1(void *self) {
    _ZN7mialgo28ProviderD2Ev(self);
}

static void prov_dtor_d0(void *self) {
    _ZN7mialgo28ProviderD2Ev(self);
    _ZdlPvm(self, sizeof(trampoline_provider_t));
}

static uint32_t prov_getVersion(void *self) {
    (void)self;
    return _ZN20PluginWraperProvider23PLUMA_INTERFACE_VERSIONE;
}

static libcxx_string_t prov_plumaGetType(void *self) {
    (void)self;
    /* Copy PLUMA_PROVIDER_TYPE (handles both short & long libc++ std::string) */
    libcxx_string_t out;
    const uint8_t *src = (const uint8_t *)&_ZN20PluginWraperProvider19PLUMA_PROVIDER_TYPEE;
    if ((src[0] & 1) == 0) {
        memcpy(&out, src, sizeof(out));
    } else {
        const libcxx_string_t *s = (const libcxx_string_t *)src;
        size_t alloc = (s->size + 16) & ~(size_t)15;
        char *buf = (char *)_Znwm(alloc);
        memcpy(buf, s->data, s->size + 1);
        out.cap = alloc | 1;
        out.size = s->size;
        out.data = buf;
    }
    return out;
}

static void *prov_create(void *self) {
    (void)self;
#ifdef REAL_PROV_VTABLE_DELTA
    if (!g_real_create) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "prov_create: real create missing!");
        return NULL;
    }
    void *real = g_real_create(NULL);
#else
    if (!g_real_ctor) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "prov_create: real ctor missing!");
        return NULL;
    }
    void *real = _Znwm(REAL_PLUGIN_SIZE);
    memset(real, 0, REAL_PLUGIN_SIZE);
    g_real_ctor(real);
#endif

    onyx_plugin_wrapper_t *w = (onyx_plugin_wrapper_t *)_Znwm(sizeof(*w));
    w->vtable = g_plugin_vtable;
    w->real_plugin = real;
    __android_log_print(ANDROID_LOG_INFO, TAG, "prov_create: real=%p wrapper=%p", real, w);
    return w;
}

static libcxx_string_t prov_getName(void *self) {
    (void)self;
    const size_t len = sizeof(PLUGIN_NAME_STR) - 1;
    const size_t alloc = (len + 16) & ~(size_t)15;
    char *buf = (char *)_Znwm(alloc);
    memcpy(buf, PLUGIN_NAME_STR, len + 1);
    libcxx_string_t out;
    out.cap = alloc | 1;
    out.size = len;
    out.data = buf;
    return out;
}

static void *g_provider_vtable[] = {
    (void *)prov_dtor_d1,      /* +0x00 */
    (void *)prov_dtor_d0,      /* +0x08 */
    (void *)prov_getVersion,   /* +0x10 */
    (void *)prov_plumaGetType, /* +0x18 */
    (void *)prov_create,       /* +0x20 */
    (void *)prov_getName,      /* +0x28 */
};


#ifdef HOOK_ONYX_FD_DATA
#include <sys/mman.h>
#include <unistd.h>

typedef int (*get_fd_data_fn)(void *self, void *meta_sp, void *out_venice);
typedef int (*get_tag_from_name_fn)(const char *name, uint32_t *out_tag);
static get_fd_data_fn g_orig_get_fd_data = NULL;
static uint32_t g_fd_raw_tag = 0;
static int g_fd_raw_tag_checked = 0;

static int hook_qcom_get_fd_data(void *self, void *meta_sp, void *out_venice) {
    if (!meta_sp || !out_venice) {
        return g_orig_get_fd_data ? g_orig_get_fd_data(self, meta_sp, out_venice) : -1;
    }
    if (!g_meta_find_checked) {
        g_meta_find = (mi_meta_find_fn)dlsym(RTLD_DEFAULT, "_ZNK10MiMetadata4findEj");
        g_meta_find_checked = 1;
    }
    if (!g_fd_raw_tag_checked) {
        get_tag_from_name_fn fn = (get_tag_from_name_fn)dlsym(
            RTLD_DEFAULT, "_ZN10MiMetadata14getTagFromNameEPKcPj");
        if (fn) {
            uint32_t tag = 0;
            if (fn("xiaomi.fd.mifdrawsnapshotparam", &tag) == 0 && tag != 0 && tag != 0xFFFFFFFFu) {
                g_fd_raw_tag = tag;
            }
        }
        g_fd_raw_tag_checked = 1;
    }
    const void *meta = *(const void *const *)meta_sp;
    if (meta && g_meta_find && g_fd_raw_tag != 0) {
        mi_meta_entry_t e = g_meta_find(meta, g_fd_raw_tag);
        if (e.data && e.count == 0x268) {
            /* Onyx MiFDRawSnapshotParam (616B = 0x268) -> Venice XMMiFDRawSnapshotParam (984B = 0x3d8).
             * Venice inserts uint32_t faceIds[10] (0x28 bytes) at +0x238, shifting
             * refDimension (+0x238 -> +0x260) and sensorDimension (+0x248 -> +0x270) by +0x28. */
            const uint8_t *s = (const uint8_t *)e.data;
            uint8_t *d = (uint8_t *)out_venice;
            memset(d, 0, 0x3d8);
            memcpy(d, s, 0x238);
            uint32_t num_faces = *(const uint32_t *)(s + 0x00);
            uint32_t num_backup = *(const uint32_t *)(s + 0x04);
            if (num_faces == 0 && num_backup > 0) {
                if (num_backup > 10) num_backup = 10;
                *(uint32_t *)(d + 0x00) = num_backup;
                memcpy(d + 0x08, s + 0x120, num_backup * 16);
            }
            memcpy(d + 0x260, s + 0x238, 16);
            memcpy(d + 0x270, s + 0x248, 8);
            const uint32_t *r0 = (const uint32_t *)(d + 0x08);
            const uint32_t *ref = (const uint32_t *)(d + 0x260);
            const uint32_t *sen = (const uint32_t *)(d + 0x270);
            __android_log_print(ANDROID_LOG_INFO, TAG,
                "GetFdData(Onyx->Venice): n=%u(bk=%u) face0=[%u,%u,%u,%u] ref=[%u,%u,%u,%u] sen=[%u,%u]",
                *(uint32_t *)(d + 0x00), num_backup,
                r0[0], r0[1], r0[2], r0[3],
                ref[0], ref[1], ref[2], ref[3], sen[0], sen[1]);
            return 0;
        }
        __android_log_print(ANDROID_LOG_WARN, TAG,
            "GetFdData: fallback tag=0x%x data=%p type=%u count=%zu",
            g_fd_raw_tag, e.data, (unsigned)e.type, e.count);
    }
    return g_orig_get_fd_data ? g_orig_get_fd_data(self, meta_sp, out_venice) : -1;
}

static void install_onyx_fd_data_hook(void) {
    void **ztv = (void **)dlsym(g_real_handle, "_ZTVN10metahelper18QcomMetadataHelperE");
    void *orig = dlsym(g_real_handle, "_ZN10metahelper18QcomMetadataHelper9GetFdDataENSt3__110shared_ptrI10MiMetadataEEPN8miholder22XMMiFDRawSnapshotParamE");
    if (!ztv || !orig) {
        void *mh = dlopen("/odm/lib64/libmetadataHelper.so", RTLD_NOW | RTLD_NOLOAD);
        if (!mh) mh = dlopen("libmetadataHelper.so", RTLD_NOW | RTLD_NOLOAD);
        if (!mh) mh = dlopen("/odm/lib64/libmetadataHelper.so", RTLD_NOW | RTLD_LOCAL);
        if (mh) {
            if (!ztv) ztv = (void **)dlsym(mh, "_ZTVN10metahelper18QcomMetadataHelperE");
            if (!orig) orig = dlsym(mh, "_ZN10metahelper18QcomMetadataHelper9GetFdDataENSt3__110shared_ptrI10MiMetadataEEPN8miholder22XMMiFDRawSnapshotParamE");
        }
    }
    if (!ztv || !orig) {
        __android_log_print(ANDROID_LOG_WARN, TAG, "install_onyx_fd_data_hook: ztv=%p orig=%p", (void *)ztv, orig);
        return;
    }
    for (int i = 2; i < 180; i++) {
        if (ztv[i] == orig) {
            long pagesz = sysconf(_SC_PAGESIZE);
            if (pagesz <= 0) pagesz = 4096;
            uintptr_t slot = (uintptr_t)&ztv[i];
            uintptr_t page = slot & ~(uintptr_t)(pagesz - 1);
            if (mprotect((void *)page, (size_t)pagesz, PROT_READ | PROT_WRITE) == 0) {
                g_orig_get_fd_data = (get_fd_data_fn)orig;
                ztv[i] = (void *)hook_qcom_get_fd_data;
                mprotect((void *)page, (size_t)pagesz, PROT_READ);
                __android_log_print(ANDROID_LOG_INFO, TAG,
                    "install_onyx_fd_data_hook: hooked QcomMetadataHelper::GetFdData at ztv[%d] (vptr+0x%x)",
                    i, (i - 2) * 8);
            } else {
                __android_log_print(ANDROID_LOG_ERROR, TAG, "install_onyx_fd_data_hook: mprotect RW failed");
            }
            return;
        }
    }
    __android_log_print(ANDROID_LOG_WARN, TAG, "install_onyx_fd_data_hook: GetFdData slot not found in vtable");
}
#endif

int miviconnect(void *provider_mgr) {
    /* Ensure libcameraopt_stub.so is loaded globally so Venice plugins resolve missing symbols */
    dlopen("libcameraopt_stub.so", RTLD_NOW | RTLD_GLOBAL);
    g_real_handle = dlopen(REAL_PLUGIN_PATH, RTLD_NOW | RTLD_LOCAL);
    if (!g_real_handle) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "dlopen(%s) failed: %s",
                            REAL_PLUGIN_PATH, dlerror());
        return 0;
    }
#ifdef REAL_PROV_VTABLE_DELTA
    void *mv = dlsym(g_real_handle, "miviconnect");
    if (!mv) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "dlsym(miviconnect) failed: %s", dlerror());
        return 0;
    }
    void **prov_vt = (void **)((uint8_t *)mv + (ptrdiff_t)(REAL_PROV_VTABLE_DELTA));
    g_real_create = (create_fn)prov_vt[0x20 / 8];
    if (!g_real_create) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "prov_vt[4] is NULL!");
        return 0;
    }
#else
    g_real_ctor = (ctor_fn)dlsym(g_real_handle, REAL_PLUGIN_CTOR);
    if (!g_real_ctor) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "dlsym(%s) failed: %s",
                            REAL_PLUGIN_CTOR, dlerror());
        return 0;
    }
#endif
    trampoline_provider_t *p = (trampoline_provider_t *)_Znwm(sizeof(*p));
    p->vtable = g_provider_vtable;
#ifdef HOOK_ONYX_FD_DATA
    install_onyx_fd_data_hook();
#endif
    _ZN7mialgo215ProviderManager3addEPNS_8ProviderE(provider_mgr, p);
    __android_log_print(ANDROID_LOG_INFO, TAG, "miviconnect OK! real=%s", REAL_PLUGIN_PATH);
    return 1;
}
