#include <stdint.h>
#include <dlfcn.h>

/* Missing Mi18 midebug offline log symbols not present in Onyx libcom.xiaomi.debug.so */
int _ZN7midebug21gMiCamOfflineLogLevelE = 0;
int _ZN7midebug21gMiCamOfflineLogGroupE = 0;

void _ZN7midebug3Log18catchLogEncryptLogEjPKciS2_cS2_z(
    unsigned int a, const char *b, int c, const char *d, char e, const char *f, ...) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
}

/* Additional Mi18 midebug symbols referenced by libmetadataHelper.so */
static uintptr_t g_midebug_iface_singleton[8] = {0};
void *_ZN7midebug16MiDebugInterface11getInstanceENS_19MiOfflineLoggerTypeE(int t) {
    (void)t;
    return (void *)g_midebug_iface_singleton;
}
void _ZN7midebug16MiDebugInterface17stopOfflineLoggerEv(void *self) { (void)self; }
void _ZN7midebug3Log13skyNetTriggerEPKcz(const char *fmt, ...) { (void)fmt; }

/* cameraopt::AlgoControllerAdapter stubs */
void _ZN9cameraopt21AlgoControllerAdapterC1ERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE(
    void *self, const void *name) {
    (void)name;
    if (self) *(uintptr_t *)self = 0;
}
void _ZN9cameraopt21AlgoControllerAdapterC2ERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE(
    void *self, const void *name) {
    (void)name;
    if (self) *(uintptr_t *)self = 0;
}
void _ZN9cameraopt21AlgoControllerAdapterD1Ev(void *self) { (void)self; }
void _ZN9cameraopt21AlgoControllerAdapterD2Ev(void *self) { (void)self; }
int _ZN9cameraopt21AlgoControllerAdapter7getFlagEv(void *self) {
    (void)self;
    return 0;
}

/* Missing Mi18 DFXEvent / CameraDFX symbols referenced by libcom.xiaomi.cam.miexifmgr.so */
void _ZN8DFXEventC1E12DFXErrorCode(void *self, int code) { (void)self; (void)code; }
void _ZN8DFXEventD1Ev(void *self) { (void)self; }
void _ZN8DFXEvent16setSkynetMessageENSt3__112basic_stringIcNS0_11char_traitsIcEENS0_9allocatorIcEEEE(
    void *self, void *msg) { (void)self; (void)msg; }
void _ZN8DFXEvent9putStringERKNSt3__112basic_stringIcNS0_11char_traitsIcEENS0_9allocatorIcEEEES8_b(
    void *self, const void *k, const void *v, int b) { (void)self; (void)k; (void)v; (void)b; }
void _ZN9CameraDFX11GetExifInfoENSt3__112basic_stringIcNS0_11char_traitsIcEENS0_9allocatorIcEEEE(
    void *msg) { (void)msg; }
void _ZN9CameraDFX11ReportToDFXER8DFXEventi(void *ev, int flag) { (void)ev; (void)flag; }

/* Additional cameraopt::CameraOptStub symbols referenced by libcom.xiaomi.cam.miexifmgr.so */
static uintptr_t g_cameraopt_stub_singleton[8] = {0};
void *_ZN9cameraopt13CameraOptStub11getInstanceEv(void) { return (void *)g_cameraopt_stub_singleton; }
void _ZN9cameraopt13CameraOptStub23TrackerManager_addEventEPvRKNSt3__112basic_stringIcNS2_11char_traitsIcEENS2_9allocatorIcEEEE(void *self, void *p, const void *s) { (void)self; (void)p; (void)s; }
void *_ZN9cameraopt13CameraOptStub29TrackerManager_createRecorderERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE(void *self, const void *s) { (void)self; (void)s; return (void *)0; }
void _ZN9cameraopt13CameraOptStub30VideoExifManager_resetExifInfoEv(void *self) { (void)self; }
void _ZN9cameraopt13CameraOptStub33VideoExifManager_getDropFrameInfoEv(void *self) { (void)self; }
void _ZN9cameraopt13CameraOptStub39UseOverlapAdapter_sendDataToAwareCenterEiRKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE(void *self, int a, const void *s) { (void)self; (void)a; (void)s; }
void _ZN9cameraopt28AlgoControllerManagerAdapter21getAlgoControllerInfoERNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE(void *self, void *s) { (void)self; (void)s; }

/* Missing mialgo2::PluginUtils::dumpToFile overload referenced by com.xiaomi.plugin.portraitrelux.so */
int _ZN7mialgo211PluginUtils10dumpToFileEPKcPNS_13MiImageBufferEPNSt3__112basic_stringIcNS5_11char_traitsIcEENS5_9allocatorIcEEEE(
    const char *path, void *buf, void *out_name) {
    (void)path; (void)buf; (void)out_name;
    return 0;
}

/* Missing mialgo2::PluginPerfLockManager symbols referenced by com.xiaomi.plugin.portraitrelux.so */
void _ZN7mialgo221PluginPerfLockManagerC1EjNS_14Perf_Lock_AlgoEb(void *self, unsigned int a, int b, int c) {
    (void)self; (void)a; (void)b; (void)c;
}
void _ZN7mialgo221PluginPerfLockManagerC2EjNS_14Perf_Lock_AlgoEb(void *self, unsigned int a, int b, int c) {
    (void)self; (void)a; (void)b; (void)c;
}
void _ZN7mialgo221PluginPerfLockManagerD1Ev(void *self) { (void)self; }
void _ZN7mialgo221PluginPerfLockManagerD2Ev(void *self) { (void)self; }

/* Additional Mi18 DFXEvent / CameraDFX / PluginUtils stubs for edof, supermoon, sdsr, mialgooptics */
void _ZN8DFXEvent15setErrorPictureENSt3__112basic_stringIcNS0_11char_traitsIcEENS0_9allocatorIcEEEE(
    void *self, void *pic) {
    (void)self; (void)pic;
}
void _ZN9CameraDFX11ReportToDFXE12DFXErrorCodei(int code, int flag) {
    (void)code; (void)flag;
}
int _ZN7mialgo211PluginUtils22generateJsonFileOfDumpENSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEERNS1_3mapIjNS1_6vectorIS7_NS5_IS7_EEEENS1_4lessIjEENS5_INS1_4pairIKjSB_EEEEEEjjP9MiaParamsP10CreateInfoP14PreProcessInfoP18ProcessRequestInfo(
    void *a, void *b, unsigned int c, unsigned int d, void *e, void *f, void *g, void *h) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; (void)h;
    return 0;
}
void _Z19utilsLogPrintOnlinejjPKcS0_jS0_z(
    unsigned int a, unsigned int b, const char *c, const char *d, unsigned int e, const char *f, ...) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
}
const char *_Z21utilsLogNoDirFileNamePKc(const char *path) {
    return path ? path : "";
}

/* Missing Mi18 MiMetadata(MetaUsage, shared_ptr<BaseMetaAttribute>) ctor referenced by libmimanualpgtm_venice.so */
typedef void (*mimeta_default_ctor_t)(void *self);
__attribute__((visibility("default")))
void _ZN10MiMetadataC1E9MetaUsageNSt3__110shared_ptrI17BaseMetaAttributeEE(void *self, int usage, void *attr) {
    (void)usage; (void)attr;
    static mimeta_default_ctor_t fn = 0;
    if (!fn) fn = (mimeta_default_ctor_t)dlsym(RTLD_DEFAULT, "_ZN10MiMetadataC1Ev");
    if (fn) fn(self);
}
__attribute__((visibility("default")))
void _ZN10MiMetadataC2E9MetaUsageNSt3__110shared_ptrI17BaseMetaAttributeEE(void *self, int usage, void *attr) {
    _ZN10MiMetadataC1E9MetaUsageNSt3__110shared_ptrI17BaseMetaAttributeEE(self, usage, attr);
}
