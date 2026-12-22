# onyx-miuicamera

MiuiCamera port and dynamic smali patcher for POCO F7 (`onyx`), verified on Xiaomi 17 Ultra (`6.7.000500.0`) and Mi18 (`6.8.003520.2`) bases.

- Telegram: https://t.me/ireddragonicy_archive
- License: Non-Commercial Share-Alike Open Source (`LICENSE`) — **all source code must stay open source; monetization, paywalled builds, and paid ROMs are strictly prohibited.**

## Layout

- `port/java/` — Java mod sources (`OnyxPortHelper`, `ZoomModSettingsFragment`, `ProModSettingsFragment`, `TimemarkManager`, `TimemarkTemplate`, `WatermarkPreviewOverlay`) compiled via `javac` -> `d8` -> `baksmali` with dynamic R8 symbol remapping.
- `port/config/port_profile.json` — Compat fixes, Leica/Leitzphone toggles, watermark & Timemark options, Smooth Zoom Mod, and Pro Mod flags.
- `port/tools/` — Dynamic patcher (`patch_camera.py`), build/sign pipeline (`build_and_sign.py`), and ADB deploy helper (`deploy_adb.py`).
- `sepolicy/vendor/` — Camera app, HAL, and HEIC Codec2 SELinux rules.
- `shims/` & `patches/patch_micamera_policy.py` — MIVI2 `libgui` shim and HAL policy abort guard.

## Build & Install

Requires JDK 11+, Python 3.10+, Android SDK build-tools (`d8`, `zipalign`, `apksigner`), and `apktool.jar` (in `port/tools/apktool.jar` or `APKTOOL_JAR`).

```bash
# Build from a stock MiuiCamera APK and install into vendor/xiaomi/onyx-miuicamera
python3 port/tools/build_and_sign.py --apk /path/to/MiuiCamera.apk --install-rom

# Build directly from an OTA zip
python3 port/tools/build_and_sign.py --ota /path/to/ota.zip --install-rom

# Fast rebuild after editing Java/config + install to ROM + deploy over ADB
python3 port/tools/build_and_sign.py --reuse-decompiled --install-rom --install-adb --launch

# Revert ADB overlay back to ROM APK
python3 port/tools/deploy_adb.py --revert
```
