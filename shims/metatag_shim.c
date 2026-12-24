#include <stdint.h>
#include <stddef.h>
#include "venice_metatags.h"

#define RTLD_DEFAULT ((void *)0)
#define ANDROID_LOG_INFO 4
extern void *dlsym(void *handle, const char *symbol);
extern int __android_log_print(int prio, const char *tag, const char *fmt, ...);

#define TAG "VeniceMetaTagShim"
#define UNRESOLVED_SENTINEL 0xFFFFFFFEu
#define NOT_FOUND_SENTINEL  0xFFFFFFFFu

typedef int (*get_tag_from_name_fn)(const char *name, uint32_t *out_tag);

static uintptr_t g_metatag_singleton[8] = {0};
static uint32_t g_tag_cache[VENICE_META_TAG_COUNT];
static int g_cache_inited = 0;
static get_tag_from_name_fn g_get_tag_fn = NULL;

static void ensure_init(void) {
    if (__builtin_expect(g_cache_inited, 1)) {
        return;
    }
    for (size_t i = 0; i < VENICE_META_TAG_COUNT; i++) {
        g_tag_cache[i] = UNRESOLVED_SENTINEL;
    }
    g_get_tag_fn = (get_tag_from_name_fn)dlsym(RTLD_DEFAULT, "_ZN10MiMetadata14getTagFromNameEPKcPj");
    __android_log_print(ANDROID_LOG_INFO, TAG, "init: MiMetadata::getTagFromName=%p", (void *)g_get_tag_fn);
    g_cache_inited = 1;
}

void *_ZN14MetaTagWrapper11getInstanceEv(void) {
    ensure_init();
    return (void *)g_metatag_singleton;
}

static const char *onyx_alias_for(const char *venice_name) {
    if (!venice_name) return NULL;
    /* Manual strcmp without libc header */
    const char *a = venice_name;
    const char *t1 = "com.qti.stats.internal.perFrame.frameControl.AECFrameControl";
    int eq = 1;
    for (size_t i = 0; a[i] || t1[i]; i++) { if (a[i] != t1[i]) { eq = 0; break; } }
    if (eq) return "org.quic.camera2.statsconfigs.AECFrameControl";

    const char *t2 = "com.qti.stats.internal.perFrame.frameControl.AWBFrameControl";
    eq = 1;
    for (size_t i = 0; a[i] || t2[i]; i++) { if (a[i] != t2[i]) { eq = 0; break; } }
    if (eq) return "org.quic.camera2.statsconfigs.AWBFrameControl";
    return NULL;
}

uint32_t _ZNK14MetaTagWrapperclERK14META_TAG_INDEX(const void *self, const void *idx_ptr) {
    (void)self;
    ensure_init();
    if (!idx_ptr) {
        return NOT_FOUND_SENTINEL;
    }
    uint64_t idx = *(const uint64_t *)idx_ptr;
    if (idx >= VENICE_META_TAG_COUNT) {
        return NOT_FOUND_SENTINEL;
    }
    uint32_t cached = g_tag_cache[idx];
    if (cached != UNRESOLVED_SENTINEL) {
        return cached;
    }
    const char *name = kVeniceMetaTagNames[idx];
    uint32_t tag = NOT_FOUND_SENTINEL;
    if (g_get_tag_fn && name && name[0]) {
        uint32_t out = 0;
        int ret = g_get_tag_fn(name, &out);
        if (ret == 0 && out != 0 && out != NOT_FOUND_SENTINEL) {
            tag = out;
        } else {
            const char *alias = onyx_alias_for(name);
            if (alias) {
                out = 0;
                ret = g_get_tag_fn(alias, &out);
                if (ret == 0 && out != 0 && out != NOT_FOUND_SENTINEL) {
                    tag = out;
                }
            }
        }
    }
    g_tag_cache[idx] = tag;
    __android_log_print(ANDROID_LOG_INFO, TAG, "resolve[0x%llx] %s -> 0x%x",
                        (unsigned long long)idx, name ? name : "(null)", tag);
    return tag;
}
