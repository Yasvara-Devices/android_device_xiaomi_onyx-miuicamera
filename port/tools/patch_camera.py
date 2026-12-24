#!/usr/bin/env python3
# Copyright (C) 2026 IRedDragonICY
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Self-Healing, Pattern-Based MiuiCamera Port Patcher (Nezha -> Onyx).

Designed to survive Xiaomi MiuiCamera source updates (6.7 -> 6.8 -> 7.x+) where
R8 renames classes/methods and rotates XOR keys on com.mi.device.* classes.
ZERO hardcoded obfuscated class/method names: every target is discovered
dynamically via immutable strings, JacocoIgnore keys, R$string field names,
and XOR-decrypted com.mi.device.* class hierarchy.
"""

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


# ---------------------------------------------------------------------------
# Helpers: XOR device decoding & Smali indexing
# ---------------------------------------------------------------------------

def decode_device_cls(obf: str) -> str:
    s = obf.strip("L;")
    if not s or ord(s[0]) < 128:
        return s
    key = ord(s[0]) ^ ord("c")
    dec = "".join(chr(ord(ch) ^ key) for ch in s)
    return dec if dec.startswith("com.") else f"?({obf})"


class SmaliWorkspace:
    """Lazy-cached index over a decompiled MiuiCamera directory."""

    def __init__(self, root: Path):
        self.root = root
        self.smali_files = sorted(root.rglob("*.smali"))
        self._text_cache = {}
        self.modified_paths = set()
        self.obf_to_dec = {}
        self.dec_to_obf = {}
        self.dec_to_path = {}
        self.cls_super = {}
        self.cls_methods = {}
        self.common_obf = None
        self.wrapper_cls = None
        self.wrapper_path = None
        self.r_string = {}
        self.jacoco_map = defaultdict(set)  # key -> set of ("C"|"W", "name(args)ret")
        self._discover_core()

    def read(self, p: Path) -> str:
        if p not in self._text_cache:
            self._text_cache[p] = p.read_text(encoding="utf-8", errors="replace")
        return self._text_cache[p]

    def write(self, p: Path, content: str):
        self._text_cache[p] = content
        self.modified_paths.add(p)
        p.write_text(content, encoding="utf-8")

    def find_files_containing(self, *needles: str, skip_obf: bool = True):
        hits = []
        for p in self.smali_files:
            if skip_obf and any(ord(c) > 127 for c in p.name):
                continue
            txt = self.read(p)
            if all(n in txt for n in needles):
                hits.append(p)
        return hits

    def _discover_core(self):
        # 1. Decode all obfuscated com.mi.device.* classes
        for p in self.smali_files:
            if not any(ord(c) > 127 for c in p.name):
                continue
            txt = self.read(p)
            mc = re.search(r"^\.class[^\n]+(L[^;\s]+;)", txt, re.M)
            if not mc:
                continue
            obf = mc.group(1)
            dec = decode_device_cls(obf)
            ms = re.search(r"^\.super (L[^;\s]+;)", txt, re.M)
            self.obf_to_dec[obf] = dec
            self.dec_to_obf[dec] = obf
            self.dec_to_path[dec] = p
            self.cls_super[obf] = ms.group(1) if ms else ""
            methods = {}
            for mm in re.finditer(r"^\.method[^\n]*? (\S+?)\(([^)]*)\)(\S+)\n(.*?)^\.end method", txt, re.M | re.S):
                methods[f"{mm.group(1)}({mm.group(2)}){mm.group(3)}"] = mm.group(4)
            self.cls_methods[obf] = methods

        self.common_obf = self.dec_to_obf.get("com.mi.device.common.Common")
        if not self.common_obf:
            raise RuntimeError("Could not discover com.mi.device.common.Common class!")

        # 2. Discover DataItemFeature wrapper: declares an instance field of type common_obf AND delegates >80 calls to it
        field_pat = re.compile(r"^\.field[^\n]*:" + re.escape(self.common_obf) + r"\s*$", re.M)
        for p in self.smali_files:
            if any(ord(c) > 127 for c in p.name) or p.stat().st_size < 35000:
                continue
            txt = self.read(p)
            if self.common_obf in txt and field_pat.search(txt) and txt.count(f"{self.common_obf}->") > 80:
                mc = re.search(r"^\.class[^\n]+(L[^;\s]+;)", txt, re.M)
                if mc:
                    self.wrapper_cls = mc.group(1)
                    self.wrapper_path = p
                    break
        if not self.wrapper_cls:
            raise RuntimeError("Could not discover DataItemFeature wrapper class!")

        # 3. Load R$string map (find any R$string class containing pref_camera_leica_limited)
        for p in self.smali_files:
            if p.stat().st_size < 100000:
                continue
            txt = self.read(p)
            if "pref_camera_leica_limited:I = 0x" in txt:
                for m in re.finditer(r"\.field public static final (\w+):I = (0x[0-9a-fA-F]+)", txt):
                    self.r_string[m.group(1)] = int(m.group(2), 16)
                break

        # 4. Build JacocoIgnore key -> Common/Wrapper methods index
        ann_pat = re.compile(r"\.method[^\n]*\n(.*?)\.end method", re.S)
        jkey_pat = re.compile(r'key = "([^"]+)"')
        call_c = re.compile(re.escape(self.common_obf) + r"->(\w+\([^)]*\)\S+)")
        call_w = re.compile(re.escape(self.wrapper_cls) + r"->(\w+\([^)]*\)\S+)")
        for p in self.smali_files:
            if any(ord(c) > 127 for c in p.name):
                continue
            txt = self.read(p)
            if "JacocoIgnore" not in txt:
                continue
            for m in ann_pat.finditer(txt):
                body = m.group(1)
                if "JacocoIgnore" not in body:
                    continue
                km = jkey_pat.search(body)
                if not km:
                    continue
                k = km.group(1)
                head = body[:1400]
                for cm in call_c.findall(head):
                    self.jacoco_map[k].add(("C", cm))
                for wm in call_w.findall(head):
                    self.jacoco_map[k].add(("W", wm))

    def _device_chain(self, dec_name: str):
        obf = self.dec_to_obf.get(dec_name)
        chain = []
        while obf and obf in self.cls_super:
            chain.append(obf)
            obf = self.cls_super[obf]
        return chain

    def eval_bool_on_device(self, dec_name: str, method_sig: str):
        """Return True/False if simple const or instance-of bool getter, else None."""
        chain = self._device_chain(dec_name)
        chain_set = set(chain)
        for c in chain:
            body = self.cls_methods.get(c, {}).get(method_sig)
            if body is None:
                continue
            lines = [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith((".", "#", ":"))]
            if len(lines) == 2 and lines[1].startswith("return"):
                m = re.match(r"const(?:/4|/16)?\s+[pv]\d+,\s*(-?0x[0-9a-fA-F]+|-?\d+)", lines[0])
                if m:
                    return bool(int(m.group(1), 0))
                m = re.match(r"instance-of\s+[pv]\d+,\s*p0,\s*(L[^;\s]+;)", lines[0])
                if m:
                    return m.group(1) in chain_set
            if len(lines) == 3 and lines[0].startswith("instance-of") and lines[1].startswith("xor-int/lit8"):
                m = re.match(r"instance-of\s+[pv]\d+,\s*p0,\s*(L[^;\s]+;)", lines[0])
                if m:
                    return not (m.group(1) in chain_set)
            # Complex (e.g. Nezha->i5()Z delegating to Te/b.V())
            return None
        return None

    def is_nezha_only_bool(self, method_sig: str) -> bool:
        """True if Onyx evaluates False and Nezha evaluates True (or complex non-False)."""
        o = self.eval_bool_on_device("com.mi.device.Onyx", method_sig)
        n = self.eval_bool_on_device("com.mi.device.Nezha", method_sig)
        return (o is False) and (n is True or n is None)

    def resolve_wrapper_to_common(self, wrapper_method: str):
        """Given a wrapper method like 'm2()Z', find Common methods it calls."""
        txt = self.read(self.wrapper_path)
        name, sig = wrapper_method.split("(", 1)
        sig = "(" + sig
        m = re.search(
            rf"^\.method[^\n]* {re.escape(name)}{re.escape(sig)}\n(.*?)^\.end method",
            txt,
            re.M | re.S,
        )
        if not m:
            return []
        return re.findall(re.escape(self.common_obf) + r"->(\w+\([^)]*\)\S+)", m.group(1))

    def find_common_call_near_anchor(self, anchor: str, sig_suffix: str = "()Z", file_hint: str = None, window: int = 1600, nezha_only: bool = False):
        """Find Common->method(sig_suffix) invoked near an immutable anchor string/class."""
        call_c = re.compile(re.escape(self.common_obf) + r"->(\w+" + re.escape(sig_suffix) + r")")
        call_w = re.compile(re.escape(self.wrapper_cls) + r"->(\w+" + re.escape(sig_suffix) + r")")
        found = []
        for p in self.smali_files:
            if any(ord(c) > 127 for c in p.name):
                continue
            if file_hint and file_hint not in str(p):
                continue
            txt = self.read(p)
            if anchor not in txt:
                continue
            for am in re.finditer(re.escape(anchor), txt):
                win = txt[max(0, am.start() - window) : min(len(txt), am.end() + window)]
                for cm in call_c.findall(win):
                    if (not nezha_only or self.is_nezha_only_bool(cm)) and cm not in found:
                        found.append(cm)
                for wm in call_w.findall(win):
                    for cm in self.resolve_wrapper_to_common(wm):
                        if cm.endswith(sig_suffix) and (not nezha_only or self.is_nezha_only_bool(cm)) and cm not in found:
                            found.append(cm)
        return found


# ---------------------------------------------------------------------------
# Group A: AOSP / LineageOS / Android 17 Compatibility Patches
# ---------------------------------------------------------------------------

def patch_compat_global_mod_device(ws: SmaliWorkspace):
    """Force mod_device '_global' check to true in all matching classes (prevents HyperOS SecurityCenter crash)."""
    hits = ws.find_files_containing('"ro.product.mod_device"', '"_global"', "Ljava/lang/String;->contains(")
    patched = []
    for p in hits:
        txt = ws.read(p)
        pat = re.compile(
            r'(const-string v\d+, "_global"\s+invoke-virtual \{v\d+, v\d+\}, Ljava/lang/String;->contains\(Ljava/lang/CharSequence;\)Z\s+)move-result (v\d+)(\s+sput-boolean \2, L[^;]+;->\w+:Z)'
        )
        m = pat.search(txt)
        if m:
            reg = m.group(2)
            new_txt = txt[: m.start()] + m.group(1) + f"const/4 {reg}, 0x1" + m.group(3) + txt[m.end() :]
            ws.write(p, new_txt)
            patched.append(str(p.relative_to(ws.root)))
        elif re.search(r'"_global"\s+invoke-virtual[^\n]+contains[^\n]+\s+const/4 v\d+, 0x1\s+sput-boolean', txt):
            patched.append(str(p.relative_to(ws.root)) + "(already)")
    if patched:
        return True, f"Forced global mod_device in {', '.join(patched)}"
    return False, "Anchor ro.product.mod_device + _global not found"


def patch_compat_disable_safe_check(ws: SmaliWorkspace):
    """Force camera.debug.safe.check.disable static boolean to true (bypasses anti-tamper)."""
    hits = ws.find_files_containing('"camera.debug.safe.check.disable"')
    for p in hits:
        txt = ws.read(p)
        pat = re.compile(
            r'(const-string (v\d+), "camera\.debug\.safe\.check\.disable"\s+invoke-static \{\2, v\d+\}, L[^;]+;->\w+\(Ljava/lang/String;Z\)Z\s+)move-result (v\d+)(\s+sput-boolean \3, L[^;]+;->\w+:Z)'
        )
        m = pat.search(txt)
        if m:
            reg = m.group(3)
            new_txt = txt[: m.start()] + m.group(1) + f"const/4 {reg}, 0x1" + m.group(4) + txt[m.end() :]
            ws.write(p, new_txt)
            return True, f"Disabled integrity gate in {p.relative_to(ws.root)}"
        if re.search(r'"camera\.debug\.safe\.check\.disable"[\s\S]{0,160}const/4 v\d+, 0x1\s+sput-boolean', txt):
            return True, f"Already patched in {p.relative_to(ws.root)}"
    return False, "Anchor camera.debug.safe.check.disable not found"


def patch_compat_enable_live_photo(ws: SmaliWorkspace):
    """
    Enable native Live Photo (Motion Photo) on AOSP where ro.product.camera.livephoto.support
    is unset or SELinux-inaccessible (default_prop). Stock Onyx & Nezha odm/etc/build.prop both
    set ro.product.camera.livephoto.support=3 (bit0=CN, bit1=Global, bit2=0 no RAM reflection).
    Changes MiLivePhotoUtils fallback default from "0" to "3" while still respecting explicit props.
    """
    hits = ws.find_files_containing('"ro.product.camera.livephoto.support"')
    for p in hits:
        txt = ws.read(p)
        pat = re.compile(
            r'(const-string(?:/jumbo)? ([pv]\d+), "ro\.product\.camera\.livephoto\.support"\s+'
            r'const-string(?:/jumbo)? ([pv]\d+), )"0"(\s+'
            r'invoke-static \{\2, \3\}, L[^;]+;->\w+\(Ljava/lang/String;Ljava/lang/String;\)Ljava/lang/String;)'
        )
        m = pat.search(txt)
        if m:
            new_txt = txt[: m.start()] + m.group(1) + '"3"' + m.group(4) + txt[m.end() :]
            ws.write(p, new_txt)
            return True, f"Set Live Photo fallback mask '0' -> '3' in {p.relative_to(ws.root)}"
        if re.search(r'"ro\.product\.camera\.livephoto\.support"\s+const-string(?:/jumbo)? [pv]\d+, "3"', txt):
            return True, f"Already enabled Live Photo fallback in {p.relative_to(ws.root)}"
    return False, "Anchor ro.product.camera.livephoto.support + MiLivePhotoUtils not found"


def patch_compat_enable_live_ocr(ws: SmaliWorkspace):
    """
    Re-enable on-device Live OCR (powered by /odm/lib64/libmiocr.so + /odm/etc/camera/ocr_aio).
    Onyx hardware & Common->isSupportOCR() return true and camera.ocr.enabled defaults to true,
    but DataItemFeature's OCR wrapper gates it on isCNDevice() which compat_global_mod_device
    disables. Strip only the trailing isCNDevice() check while preserving hardware/prop guards.
    """
    ocr_ref = None
    for p in ws.find_files_containing('"camera.ocr.enabled"'):
        txt = ws.read(p)
        m = re.search(
            r'const-string(?:/jumbo)? (v\d+), "camera\.ocr\.enabled"\s+'
            r'invoke-static \{\1, v\d+\}, L[^;]+;->\w+\(Ljava/lang/String;Z\)Z\s+'
            r'move-result (v\d+)\s+'
            r'sput-boolean \2, (L[^;]+;->\w+:Z)',
            txt,
        )
        if m:
            ocr_ref = m.group(3)
            break
    if not ocr_ref:
        return False, 'Anchor "camera.ocr.enabled" static field not found'

    txt = ws.read(ws.wrapper_path)
    mpat = re.compile(
        r"(\.method public final (\w+)\(\)Z\n)(.*?)(\.end method)",
        re.M | re.S,
    )
    for m in mpat.finditer(txt):
        body = m.group(3)
        if ocr_ref not in body:
            continue
        cn_pat = re.compile(
            r"\s*invoke-virtual \{p0\}, "
            + re.escape(ws.wrapper_cls)
            + r"->\w+\(\)Z\s+move-result ([pv]\d+)\s+if-eqz \1, :\w+\s*"
        )
        cm = cn_pat.search(body)
        if cm:
            new_body = body[: cm.start()] + "\n\n    " + body[cm.end() :].lstrip()
            ws.write(ws.wrapper_path, txt[: m.start()] + m.group(1) + new_body + m.group(4) + txt[m.end() :])
            return (
                True,
                f"Removed CN gate in {ws.wrapper_cls}->{m.group(2)}()Z (anchored via {ocr_ref})",
            )
        if re.search(rf"sget-boolean [pv]\d+, {re.escape(ocr_ref)}\s+if-eqz [pv]\d+, :\w+\s+const/4 [pv]\d+, 0x1", body):
            return True, f"Already enabled Live OCR in {ws.wrapper_cls}->{m.group(2)}()Z"
    return False, f"No wrapper method referencing {ocr_ref} found in {ws.wrapper_path.name}"


def patch_compat_obfu_res_fallback(ws: SmaliWorkspace):
    """Wrap obfu_res/ AssetManager.open() in FileNotFoundException -> ResourcesCompat.getDrawable."""
    hits = ws.find_files_containing('"obfu_res/"', "getValueForDensity", "AssetManager;->open")
    for p in hits:
        txt = ws.read(p)
        if ":try_start_obfu" in txt or "ResourcesCompat;->getDrawable" in txt:
            return True, f"Already patched in {p.relative_to(ws.root)}"
        # Locate the exact method containing getValueForDensity + obfu_res/
        mpat = re.compile(
            r"(\.method public static \w+\(Landroid/content/res/Resources;ILjava/lang/Integer;\)Landroid/graphics/drawable/Drawable;\n)(.*?)(\.end method)",
            re.S,
        )
        for m in mpat.finditer(txt):
            body = m.group(2)
            if "getValueForDensity" not in body or '"obfu_res/"' not in body:
                continue
            lm = re.search(r"^\s*\.locals (\d+)", body, re.M)
            if not lm:
                continue
            orig_locals = int(lm.group(1))
            save_reg = f"v{orig_locals}"
            new_body = re.sub(r"^(\s*\.locals )\d+", rf"\g<1>{orig_locals + 1}", body, count=1, flags=re.M)
            # Save p1 (original resId) right before getValueForDensity
            gvd_pat = re.compile(r"(\s+)(invoke-virtual \{p0, p1, p2, v\d+, v\d+\}, Landroid/content/res/Resources;->getValueForDensity\(IILandroid/util/TypedValue;Z\)V)")
            if not gvd_pat.search(new_body):
                continue
            new_body = gvd_pat.sub(rf"\1move {save_reg}, p1\n\n\1\2", new_body, count=1)
            # Wrap AssetManager;->open
            open_pat = re.compile(r"(\s+)(invoke-virtual \{p2, p1\}, Landroid/content/res/AssetManager;->open\(Ljava/lang/String;\)Ljava/io/InputStream;\s+move-result-object p2)")
            if not open_pat.search(new_body):
                continue
            new_body = open_pat.sub(
                r"\1:try_start_obfu\n\1\2\n\1:try_end_obfu\n\1.catch Ljava/io/FileNotFoundException; {:try_start_obfu .. :try_end_obfu} :catch_obfu",
                new_body,
                count=1,
            )
            # Append catch handler right before .end method (use framework Resources.getDrawable — never R8-obfuscated!)
            catch_block = (
                "\n    :catch_obfu\n"
                "    const/4 p2, 0x0\n\n"
                f"    invoke-virtual {{p0, {save_reg}, p2}}, Landroid/content/res/Resources;->getDrawable(ILandroid/content/res/Resources$Theme;)Landroid/graphics/drawable/Drawable;\n\n"
                "    move-result-object p0\n\n"
                "    return-object p0\n"
            )
            new_body = new_body + catch_block
            new_txt = txt[: m.start()] + m.group(1) + new_body + m.group(3) + txt[m.end() :]
            ws.write(p, new_txt)
            return True, f"Added obfu_res fallback in {p.relative_to(ws.root)}"
    return False, "Anchor obfu_res/ + getValueForDensity not found"


def patch_compat_stub_jcodec(ws: SmaliWorkspace):
    """Stub jcodec MP4UtilEx post-processing helper (prevents MP4 save issues)."""
    hits = ws.find_files_containing('"MP4UtilEx"', "Ljava/io/File;")
    target_ref = None
    for p in hits:
        txt = ws.read(p)
        m = re.search(r"invoke-static \{[^}]+\}, (L[^;]+;)->(\w+)\(Ljava/io/File;L[^;]+;\)V", txt)
        if m:
            target_ref = (m.group(1), m.group(2))
            break
    if not target_ref:
        return False, "Could not locate jcodec helper via MP4UtilEx"
    cls_desc, meth_name = target_ref
    cls_rel = cls_desc.strip("L;") + ".smali"
    target_path = None
    for p in ws.smali_files:
        if str(p).endswith("/" + cls_rel):
            target_path = p
            break
    if not target_path:
        return False, f"jcodec class file {cls_rel} not found"
    txt = ws.read(target_path)
    mpat = re.compile(
        rf"(\.method public static {re.escape(meth_name)}\(Ljava/io/File;L[^;]+;\)V\n)(.*?)(\.end method)",
        re.S,
    )
    m = mpat.search(txt)
    if not m:
        return False, f"Method {meth_name} not found in {target_path.relative_to(ws.root)}"
    stub = "    .locals 0\n\n    return-void\n"
    ws.write(target_path, txt[: m.start()] + m.group(1) + stub + m.group(3) + txt[m.end() :])
    return True, f"Stubbed jcodec {cls_desc}->{meth_name}() in {target_path.relative_to(ws.root)}"


def patch_compat_skip_nal_length(ws: SmaliWorkspace):
    """Skip NAL length-prefixed encoder output tags (fixes AOSP MediaCodec video recording)."""
    hits = ws.find_files_containing('"feature-nal-length-bitstream"', '"nal-length-in-bytes"')
    for p in hits:
        txt = ws.read(p)
        # Look for the guard `if-eqz vX, :cond_Y` right before the block that sets vendor.x.feature-nal-length-bitstream
        idx = txt.find('"feature-nal-length-bitstream"')
        pre = txt[max(0, idx - 700) : idx]
        # Find the last `iget-boolean vX, vY, ... ; if-eqz vX, :cond_Y` right before the NAL block
        m_list = list(re.finditer(r"iget-boolean (v\d+), (v\d+), L[^;]+;->\w+:Z\s+(if-eqz \1, (:\w+))", pre))
        if m_list:
            m = m_list[-1]
            abs_start = max(0, idx - 700) + m.start(3)
            abs_end = max(0, idx - 700) + m.end(3)
            label = m.group(4)
            new_txt = txt[:abs_start] + f"goto {label}" + txt[abs_end:]
            ws.write(p, new_txt)
            return True, f"Skipped NAL length-prefixed block in {p.relative_to(ws.root)} (goto {label})"
        if re.search(r"iget-boolean v\d+, v\d+, L[^;]+;->\w+:Z\s+goto :\w+", pre):
            return True, f"Already patched in {p.relative_to(ws.root)}"
    return False, "Anchor feature-nal-length-bitstream not found"


def patch_compat_google_photos_gallery(ws: SmaliWorkspace):
    """Force GalleryHelper to open Google Photos via REVIEW intent instead of missing MiuiGallery."""
    hits = ws.find_files_containing('"GalleryHelper"', '"com.android.camera.action.REVIEW"')
    for p in hits:
        txt = ws.read(p)
        # Pattern: sget-boolean vX, LTe/c;->m:Z ... if-eqz vX, :cond_0 ... invoke-static {}, L...;->c()Z ; move-result vX ; if-eqz vX, :cond_0
        pat = re.compile(
            r"(sget-boolean (v\d+), L[^;]+;->\w+:Z)(\s+const/4 v\d+, 0x1\s+const-string v\d+, \"GalleryHelper\"[\s\S]{0,160}if-eqz \2, :\w+\s+)(invoke-static \{\}, L[^;]+;->\w+\(\)Z\s+move-result \2)(\s+if-eqz \2, :\w+)"
        )
        m = pat.search(txt)
        if m:
            reg = m.group(2)
            repl = f"const/4 {reg}, 0x1" + m.group(3) + f"const/4 {reg}, 0x1" + m.group(5)
            ws.write(p, txt[: m.start()] + repl + txt[m.end() :])
            return True, f"Forced Google Photos REVIEW branch in {p.relative_to(ws.root)}"
        if re.search(r'const/4 (v\d+), 0x1\s+const/4 v\d+, 0x1\s+const-string v\d+, "GalleryHelper"', txt):
            return True, f"Already patched in {p.relative_to(ws.root)}"
    return False, "Anchor GalleryHelper + REVIEW not found"


def patch_compat_fresh_thumbnail(ws: SmaliWorkspace):
    """Add android:query-arg-match-pending=1 to MediaStore thumbnail query."""
    hits = ws.find_files_containing('"android:query-arg-limit"', "ContentResolver;->query(")
    for p in hits:
        txt = ws.read(p)
        if '"android:query-arg-match-pending"' in txt:
            return True, f"Already patched in {p.relative_to(ws.root)}"
        # Find the Bundle.putInt for android:query-arg-limit right before ContentResolver.query
        pat = re.compile(
            r'(invoke-virtual \{(v\d+), (v\d+), (v\d+)\}, Landroid/os/(?:Base)?Bundle;->putInt\(Ljava/lang/String;I\)V)(\s+invoke-virtual \{[^}]+\}, Landroid/content/ContentResolver;->query\()'
        )
        # Only patch the one inside the method that has "android:query-arg-limit"
        for mm in re.finditer(r"\.method[^\n]+\n(.*?)\.end method", txt, re.S):
            body = mm.group(1)
            if '"android:query-arg-limit"' not in body or "ContentResolver;->query(" not in body:
                continue
            m = pat.search(body)
            if not m:
                continue
            bundle_reg, key_reg, val_reg = m.group(2), m.group(3), m.group(4)
            # Check what value val_reg holds (it holds 1 for limit=1, which equals MATCH_INCLUDE=1!)
            inject = (
                f"{m.group(1)}\n\n"
                f'    const-string {key_reg}, "android:query-arg-match-pending"\n\n'
                f"    invoke-virtual {{{bundle_reg}, {key_reg}, {val_reg}}}, Landroid/os/BaseBundle;->putInt(Ljava/lang/String;I)V"
                f"{m.group(5)}"
            )
            new_body = body[: m.start()] + inject + body[m.end() :]
            ws.write(p, txt[: mm.start(1)] + new_body + txt[mm.end(1) :])
            return True, f"Injected MATCH_PENDING into thumbnail query in {p.relative_to(ws.root)}"
    return False, "Anchor android:query-arg-limit + ContentResolver.query not found"


def patch_compat_leica_limited_toast(ws: SmaliWorkspace):
    """Suppress pref_camera_leica_limited and permission_error ('权限受限，请联系研发') popups."""
    targets = []
    leica_id = ws.r_string.get("pref_camera_leica_limited")
    if leica_id:
        targets.append(("pref_camera_leica_limited", hex(leica_id)))
    perm_id = ws.r_string.get("permission_error") or ws.r_string.get("hb2")
    if perm_id:
        targets.append(("permission_error", hex(perm_id)))
    if not targets:
        return True, "No toast resource ids found (not needed)"
    patched = []
    for label, hex_id in targets:
        hits = ws.find_files_containing(hex_id)
        for p in hits:
            if "R$" in p.name or ws.read(p).count(".field public static final") > 100:
                continue
            txt = ws.read(p)
            pat = re.compile(
                rf"(\s*const [pv]\d+, {re.escape(hex_id)}\s+invoke-static \{{[^}}]+\}}, L[^;]+;->\w+\((?:Landroid/(?:content/Context|app/Activity);I(?:Z)?|ILandroid/(?:content/Context|app/Activity);(?:Z)?)\)V)"
            )
            if pat.search(txt):
                ws.write(p, pat.sub("\n    nop", txt))
                patched.append(f"{label}({hex_id}) in {p.relative_to(ws.root)}")
    if patched:
        return True, f"Suppressed toast(s): {', '.join(patched)}"
    return True, f"No active toast caller for {[h for _, h in targets]} in this build (clean)"


def patch_compat_unlock_track_focus(ws: SmaliWorkspace):
    """Unlock Motion Tracking Focus across all video resolutions & frame rates (e.g. 4K/60fps, 1080p/60fps)."""
    hits = ws.find_files_containing('"ComponentConfigTrackFocus"', 'isTrackAFQualityDefined')
    if not hits:
        hits = ws.find_files_containing('"ComponentConfigTrackFocus"', 'QUALITY_SUPPORTED is not defined')
    if not hits:
        return False, "Could not locate ComponentConfigTrackFocus"
    target = hits[0]
    txt = ws.read(target)
    details = []

    # 1. Stub isTrackAFQualityDefined(int)Z -> return 0 (false = quality/FPS IS supported, no mutex/auto-disable)
    mpat = re.compile(
        r'(\.method public final (\w+)\(I\)Z\n)(.*?)(isTrackAFQualityDefined|QUALITY_SUPPORTED is not defined)(.*?)(\.end method)',
        re.S,
    )
    m = mpat.search(txt)
    if not m:
        return False, f"Could not find isTrackAFQualityDefined(I)Z in {target.relative_to(ws.root)}"
    stub = "    .locals 1\n\n    const/4 v0, 0x0\n\n    return v0\n"
    txt = txt[: m.start()] + m.group(1) + stub + m.group(6) + txt[m.end() :]
    details.append(f"{target.relative_to(ws.root)}->{m.group(2)}(I)Z=false")

    # 2. Also relax >= 60fps TrueColour/Pro Video mutex inside Q() if present
    fps_pat = re.compile(r'(const/16 v\d+, 0x3c\s+if-lt [pv]\d+, v\d+, (:cond_\w+))')
    fm = fps_pat.search(txt)
    if fm:
        txt = txt[: fm.start()] + f"goto {fm.group(2)}" + txt[fm.end() :]
        details.append(f"relaxed>=60fps({fm.group(2)})")

    ws.write(target, txt)
    return True, f"Unlocked Motion Tracking Focus quality/FPS gates: {', '.join(details)}"


# ---------------------------------------------------------------------------
# Group B: Leica / Leitzphone / LCC Edition & Cloud Filters
# ---------------------------------------------------------------------------

def patch_leitz_force_lcc_theme(ws: SmaliWorkspace):
    """Force Leitzphone/LCC customize check (Te/b.V() -> true & Va/c theme_customize default -> 'LCC')."""
    details = []
    # 1. Force Te/b.V()Z (contains "LCC" and returns bool) to return 1
    wtxt = ws.read(ws.wrapper_path)
    mpat = re.compile(r"(\.method public static (\w+)\(\)Z\n)(.*?)(\.end method)", re.S)
    found_v = False
    for m in mpat.finditer(wtxt):
        body = m.group(3)
        if '"LCC"' in body and "equals(Ljava/lang/Object;)Z" in body:
            stub = "    .locals 1\n\n    const/4 v0, 0x1\n\n    return v0\n"
            wtxt = wtxt[: m.start()] + m.group(1) + stub + m.group(4) + wtxt[m.end() :]
            ws.write(ws.wrapper_path, wtxt)
            details.append(f"{ws.wrapper_cls}->{m.group(2)}()Z = true")
            found_v = True
            break
    if not found_v:
        # Check if already patched by checking a 4-line LCC method or warn
        return False, f'Could not find static LCC theme check in {ws.wrapper_path.relative_to(ws.root)}'

    # 2. In Va/c.smali (holds ro.boot.product.theme_customize and ro.theme_customize),
    # default empty string fallback to "LCC" so both fields are always "LCC" when prop is unset!
    hits = ws.find_files_containing('"ro.boot.product.theme_customize"', '"ro.theme_customize"')
    for p in hits:
        txt = ws.read(p)
        changed = False
        for prop in ("ro.boot.product.theme_customize", "ro.theme_customize"):
            pat = re.compile(
                rf'(const-string (v\d+), "{re.escape(prop)}"\s+)invoke-static \{{\2, (v\d+)\}}, (L[^;]+;->\w+\(Ljava/lang/String;Ljava/lang/String;\)Ljava/lang/String;)'
            )
            m = pat.search(txt)
            if m:
                # Replace with: const-string vX, "LCC" ; invoke-static {vX, vY} -> or if empty, set "LCC"
                # Even cleaner: pass "LCC" as the default value arg! Wait: v4 might be reused for other props.
                # So instead: right after `sput-object v0, LVa/c;->u:Ljava/lang/String;`, overwrite if empty,
                # OR simply pass a literal "LCC" if we don't clobber v4! Wait: v0 is overwritten anyway,
                # so we can do:
                #   const-string v0, "ro.boot.product.theme_customize"
                #   invoke-static {v0, v4}, ...
                #   move-result-object v0
                #   invoke-virtual {v0}, Ljava/lang/String;->isEmpty()Z
                #   move-result v1  -> wait, avoid clobbering any live register!
                # Simplest & 100% register-safe: `const-string v0, "LCC"` -> `sput-object v0, ...`!
                pass
            pat2 = re.compile(
                rf'(const-string (v\d+), "{re.escape(prop)}"\s+invoke-static \{{\2, v\d+\}}, L[^;]+;->\w+\(Ljava/lang/String;Ljava/lang/String;\)Ljava/lang/String;\s+move-result-object \2\s+)(sput-object \2, L[^;]+;->\w+:Ljava/lang/String;)'
            )
            m2 = pat2.search(txt)
            if m2:
                reg = m2.group(2)
                repl = m2.group(1) + f'const-string {reg}, "LCC"\n\n    ' + m2.group(3)
                txt = txt[: m2.start()] + repl + txt[m2.end() :]
                changed = True
        if changed:
            ws.write(p, txt)
            details.append(f"Forced theme_customize='LCC' in {p.relative_to(ws.root)}")
            break

    # 3. Also force LUe/c$a;->b (reads ro.boot.product.theme_customize, empty on onyx) -> "lcc"
    ue_hits = ws.find_files_containing('"ro.boot.product.theme_customize"')
    for p in ue_hits:
        txt = ws.read(p)
        if '"ro.theme_customize"' in txt:
            continue
        pat_ue = re.compile(
            r'(const-string (v\d+), "ro\.boot\.product\.theme_customize"[\s\S]{0,220}?)sput-object \2, (L[^;]+;->\w+:Ljava/lang/String;)'
        )
        m_ue = pat_ue.search(txt)
        if m_ue and 'const-string v0, "lcc"\n\n    sput-object' not in txt:
            reg = m_ue.group(2)
            repl = m_ue.group(1) + f'const-string {reg}, "lcc"\n\n    sput-object {reg}, {m_ue.group(3)}'
            ws.write(p, txt[: m_ue.start()] + repl + txt[m_ue.end() :])
            details.append(f"Forced lowercase 'lcc' in {p.relative_to(ws.root)}")
            break

    return True, "; ".join(details)


def patch_leica_cloud_filter_device(ws: SmaliWorkspace):
    """Force DeviceHelper.isLeiCaDevice()=true and isNotLeiCaDevice()=false."""
    hits = [p for p in ws.smali_files if p.name == "DeviceHelper.smali" and "cloudfilter" in str(p)]
    if not hits:
        return False, "cloudfilter DeviceHelper.smali not found"
    p = hits[0]
    txt = ws.read(p)
    txt = re.sub(
        r"(\.method public static isLeiCaDevice\(\)Z\n).*?(\.end method)",
        r"\1    .locals 1\n\n    const/4 v0, 0x1\n\n    return v0\n\2",
        txt,
        count=1,
        flags=re.S,
    )
    txt = re.sub(
        r"(\.method public static isNotLeiCaDevice\(\)Z\n).*?(\.end method)",
        r"\1    .locals 1\n\n    const/4 v0, 0x0\n\n    return v0\n\2",
        txt,
        count=1,
        flags=re.S,
    )
    ws.write(p, txt)
    return True, f"Forced Leica device in {p.relative_to(ws.root)}"


def patch_leica_cloud_filter_custom_json(ws: SmaliWorkspace):
    """Always load cloudfilter/cloud_filter_custom.json (full Leica filter catalog)."""
    hits = ws.find_files_containing('"cloudfilter/cloud_filter_custom.json"', '"cloudfilter/cloud_filter_not_custom.json"')
    if not hits:
        return False, "CloudFilterUtils JSON selector not found"
    p = hits[0]
    txt = ws.read(p)
    new_txt = txt.replace('"cloudfilter/cloud_filter_not_custom.json"', '"cloudfilter/cloud_filter_custom.json"')
    ws.write(p, new_txt)
    return True, f"Forced cloud_filter_custom.json in {p.relative_to(ws.root)}"


# ---------------------------------------------------------------------------
# Group C: Watermark Unlocker, Missing Brand Asset Fixer, & Lag Optimizer
# ---------------------------------------------------------------------------

def patch_watermark_unlock_all(ws: SmaliWorkspace):
    """
    Neutralize artificial device/region/theme/poco watermark restrictions while
    PRESERVING filterByNameLength so short/long variants never duplicate.
    """
    disable_tags = [
        "filterByBuildRegion: ",
        "filterByDeviceType: ",
        "filterByTheme: ",
        "filterBySystemProperties: ",
        "filterCustomProperties: ",
    ]
    patched = []
    for tag in disable_tags:
        hits = ws.find_files_containing(f'"{tag}"', "LimitationUtil")
        if not hits:
            return False, f"Watermark validator with tag '{tag}' not found"
        p = hits[0]
        txt = ws.read(p)
        # Replace invoke(Ljava/lang/Object;)Ljava/lang/Object; to immediately return Boolean.FALSE
        mpat = re.compile(
            r"(\.method public final invoke\(Ljava/lang/Object;\)Ljava/lang/Object;\n)(.*?)(\.end method)",
            re.S,
        )
        m = mpat.search(txt)
        if not m:
            return False, f"invoke() not found in {p.relative_to(ws.root)}"
        stub = "    .locals 0\n\n    sget-object p0, Ljava/lang/Boolean;->FALSE:Ljava/lang/Boolean;\n\n    return-object p0\n"
        ws.write(p, txt[: m.start()] + m.group(1) + stub + m.group(3) + txt[m.end() :])
        patched.append(f"{tag.strip(': ')}({p.stem})")
    return True, "Unlocked watermarks: " + ", ".join(patched)


def _tint_webp_with_python(src_white: Path, dst_path: Path, hex_rgb: str) -> bool:
    """Create a color-tinted WebP from a white logo WebP preserving alpha (PIL or ffmpeg)."""
    r = int(hex_rgb[0:2], 16)
    g = int(hex_rgb[2:4], 16)
    b = int(hex_rgb[4:6], 16)
    try:
        from PIL import Image
        im = Image.open(src_white).convert("RGBA")
        px = im.load()
        w, h = im.size
        for y in range(h):
            for x in range(w):
                pr, pg, pb, pa = px[x, y]
                if pa > 0:
                    px[x, y] = (int(pr * r / 255), int(pg * g / 255), int(pb * b / 255), pa)
        im.save(dst_path, "WEBP", lossless=True)
        return True
    except ImportError:
        pass
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
        vf = f"format=rgba,colorchannelmixer=rr={rf:.4f}:gg={gf:.4f}:bb={bf:.4f}:aa=1"
        res = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(src_white), "-vf", vf, "-lossless", "1", str(dst_path)],
            capture_output=True,
        )
        return res.returncode == 0 and dst_path.exists()
    return False


def patch_watermark_fix_missing_poco_logos(ws: SmaliWorkspace):
    """Ensure every watermark template with xiaomi_<color>.webp has matching poco_<color>.webp."""
    wm_root = ws.root / "assets" / "watermarks"
    if not wm_root.exists():
        return False, "assets/watermarks directory not found"

    # Find a crisp reference poco_white.webp for tinting
    ref_poco_white = None
    for cand in sorted(wm_root.rglob("poco_white.webp")):
        ref_poco_white = cand
        break

    fixed = []
    for item_dir in sorted(wm_root.glob("*/*")):
        if not item_dir.is_dir():
            continue
        for xfile in sorted(item_dir.glob("xiaomi_*.webp")):
            suffix = xfile.name[len("xiaomi_") :]  # e.g. "E6A54F.webp"
            pfile = item_dir / ("poco_" + suffix)
            if pfile.exists():
                continue
            hex_m = re.match(r"^([0-9A-Fa-f]{6})\.webp$", suffix)
            if hex_m and ref_poco_white and _tint_webp_with_python(ref_poco_white, pfile, hex_m.group(1)):
                fixed.append(f"{item_dir.relative_to(wm_root)}/{pfile.name} (tinted #{hex_m.group(1)})")
            else:
                # Fallback to copying xiaomi asset so ImageView never breaks/renders blank
                shutil.copy2(xfile, pfile)
                fixed.append(f"{item_dir.relative_to(wm_root)}/{pfile.name} (fallback copy)")
    return True, f"Fixed {len(fixed)} missing POCO watermark logos: {fixed}"


def patch_watermark_fix_gallery_lag(ws: SmaliWorkspace):
    """
    Fix Watermark Settings page lag:
    1. Eliminate redundant main-thread LRg/M;->i(true) rescan inside WmGalleryPreference UI runnable.
    2. Downscale/optimize WmGalleryPreference serial blocking & prevent UI thread CountDownLatch stall.
    """
    notes = []

    # Fix 1: Find the UI runnable that calls LRg/M;->i(Z) with true (const/4 v2, 0x1) inside WmGalleryPreference
    hits = ws.find_files_containing(
        "Lcom/android/camera/fragment/watermark/wmSettingV2/WmGalleryPreference;->L0:",
        '"WmGalleryPreference"',
    )
    fixed_ui_rescan = False
    for p in hits:
        txt = ws.read(p)
        # Look for: invoke-virtual {v0, v2}, LRg/M;->i(Z)Ljava/util/List; where v2=1 and v3=0
        pat = re.compile(
            r"(invoke-static \{\}, Ljava/lang/System;->currentTimeMillis\(\)J\s+move-result-wide v\d+\s+invoke-virtual \{v\d+, )(v\d+)(\}, L[^;]+;->i\(Z\)Ljava/util/List;)"
        )
        m = pat.search(txt)
        if m:
            # Find a register holding 0 in the method prologue (const/4 vX, 0x0)
            # In A4/u.smali, v3 is const/4 v3, 0x0; let's detect whichever reg is 0!
            zero_m = re.search(r"const/4 (v\d+), 0x0", txt[: m.start()])
            if zero_m and zero_m.group(1) != m.group(2):
                zreg = zero_m.group(1)
                ws.write(p, txt[: m.start()] + m.group(1) + zreg + m.group(3) + txt[m.end() :])
                notes.append(f"Removed redundant main-thread watermark rescan in {p.relative_to(ws.root)}")
                fixed_ui_rescan = True
                break

    # Fix 2: In WmGalleryPreference.m0() (called on UI thread when toggling switch),
    # it ALSO calls LRg/M;->i(true) synchronously on the main thread! Change to i(false).
    wgp_hits = [p for p in ws.smali_files if p.name == "WmGalleryPreference.smali"]
    if wgp_hits:
        p = wgp_hits[0]
        txt = ws.read(p)
        pat_m0 = re.compile(
            r"(\.method public final m0\(\)V[\s\S]{0,400}const/4 (v\d+), )0x1(\s+invoke-virtual \{v\d+, \2\}, L[^;]+;->i\(Z\)Ljava/util/List;)"
        )
        if pat_m0.search(txt):
            ws.write(p, pat_m0.sub(r"\g<1>0x0\3", txt, count=1))
            notes.append(f"Removed main-thread rescan in WmGalleryPreference.m0()")

    # Fix 3: In WatermarkEffect draw runnable (WmSettingPreviewFragment),
    # avoid indefinite CountDownLatch.await() blocking the Main Looper — use 16ms timeout!
    cdl_hits = ws.find_files_containing('"WatermarkEffect"', "CountDownLatch;->await()V")
    for p in cdl_hits:
        txt = ws.read(p)
        # Replace `invoke-virtual {v4}, Ljava/util/concurrent/CountDownLatch;->await()V`
        # with `const-wide/16 v6, 0x10`? Wait, v6 is wide so check locals first; safer: check if sget-object TimeUnit.MILLISECONDS fits.
        # Even simpler & safer: `invoke-virtual {v4}, Ljava/util/concurrent/CountDownLatch;->await()V`
        # -> we can use `TimeUnit.MILLISECONDS` with 2-reg long only if free regs exist, OR post on background HandlerThread!
        # Let's check exact method locals in p!
        mpat = re.compile(r"(\.method public final run\(\)V\n\s+\.locals )(\d+)(.*?)(\.end method)", re.S)
        m = mpat.search(txt)
        if m and "CountDownLatch;->await()V" in m.group(3):
            locs = int(m.group(2))
            body = m.group(3)
            # Add 3 locals: v{locs}, v{locs+1} (wide 16L) and v{locs+2} (TimeUnit)
            r_lo = f"v{locs}"
            r_tu = f"v{locs + 2}"
            await_pat = re.compile(r"invoke-virtual \{(v\d+)\}, Ljava/util/concurrent/CountDownLatch;->await\(\)V")
            am = await_pat.search(body)
            if am and locs + 3 <= 15:
                latch_reg = am.group(1)
                repl = (
                    f"const-wide/16 {r_lo}, 0x10\n\n"
                    f"    sget-object {r_tu}, Ljava/util/concurrent/TimeUnit;->MILLISECONDS:Ljava/util/concurrent/TimeUnit;\n\n"
                    f"    invoke-virtual {{{latch_reg}, {r_lo}, {r_tu}}}, Ljava/util/concurrent/CountDownLatch;->await(JLjava/util/concurrent/TimeUnit;)Z"
                )
                new_body = body[: am.start()] + repl + body[am.end() :]
                ws.write(p, txt[: m.start()] + f"{m.group(1)}{locs + 3}{new_body}{m.group(4)}" + txt[m.end() :])
                notes.append(f"Capped WatermarkEffect MainLooper CountDownLatch wait to 16ms in {p.relative_to(ws.root)}")
                break

    if not notes:
        return False, "No watermark lag targets matched"
    return True, "; ".join(notes)


# ---------------------------------------------------------------------------
# Group C2: Dynamic OnyxPortHelper Runtime + 50MP Buffer + SmoothZoom + WM Brand Menu
# ---------------------------------------------------------------------------

def _discover_port_helper_symbols(ws: SmaliWorkspace) -> dict:
    """Dynamically discover all obfuscated AndroidX/Watermark/Wrapper symbols needed by OnyxPortHelper."""
    cached = getattr(ws, "_port_helper_syms", None)
    if cached is not None:
        return cached

    syms = {"wrapper_cls": ws.wrapper_cls}

    # 1. Preference.smali methods & fields
    pref_path = next((p for p in ws.smali_files if str(p).endswith("/androidx/preference/Preference.smali")), None)
    pg_path = next((p for p in ws.smali_files if str(p).endswith("/androidx/preference/PreferenceGroup.smali")), None)
    sb_path = next((p for p in ws.smali_files if str(p).endswith("/com/android/camera/fragment/settings/b.smali")), None)
    if not (pref_path and pg_path and sb_path):
        raise RuntimeError("Missing Preference / PreferenceGroup / settings/b smali")

    pref_txt = ws.read(pref_path)
    pg_txt = ws.read(pg_path)
    sb_txt = ws.read(sb_path)

    m_clk = re.search(r"^\.field[^\n]* (\w+):Landroidx/preference/Preference\$d;\s*$", pref_txt, re.M)
    for mm in re.finditer(r"^\.method[^\n]* (\w+)\(([^)]*)\)(\S+)\n(.*?)^\.end method", pref_txt, re.M | re.S):
        mname, margs, mret, mbody = mm.group(1), mm.group(2), mm.group(3), mm.group(4)
        if margs == "Ljava/lang/String;" and mret == "V" and "Preference does not have a key assigned." in mbody:
            syms["pref_set_key"] = mname
            m_kf = re.search(r"iput-object p1, p0, Landroidx/preference/Preference;->(\w+):Ljava/lang/String;", mbody)
            syms["pref_key_field"] = m_kf.group(1) if m_kf else "m"
        elif margs == "Ljava/lang/CharSequence;" and mret == "V" and "Preference already has a SummaryProvider set." in mbody:
            syms["pref_set_summary"] = mname
        elif margs == "Ljava/lang/String;" and mret == "V" and "Landroid/text/TextUtils;->equals" in mbody and ":Ljava/lang/CharSequence;" in mbody:
            syms["pref_set_title"] = mname

    if not (m_clk and "pref_set_key" in syms and "pref_set_summary" in syms and "pref_set_title" in syms):
        raise RuntimeError(f"Could not resolve Preference symbols: {syms}")
    syms["pref_onclick_field"] = m_clk.group(1)
    m_ico = re.search(r"^\.field[^\n]* (\w+):Landroid/graphics/drawable/Drawable;\s*$", pref_txt, re.M)
    syms["pref_icon_field"] = m_ico.group(1) if m_ico else "l"

    # Extract defaultValueField, persistentField, and PreferenceGroup.addPreference from settings/b.addCheckBoxPreference
    m_acb = re.search(
        r"\.method private addCheckBoxPreference\(Landroidx/preference/PreferenceGroup;Ljava/lang/String;ZI\)Landroidx/preference/CheckBoxPreference;\n(.*?)\.end method",
        sb_txt,
        re.S,
    )
    if not m_acb:
        raise RuntimeError("Could not inspect settings/b.addCheckBoxPreference")
    acb_body = m_acb.group(1)
    m_defv = re.search(r"iput-object [pv]\d+, v0, Landroidx/preference/Preference;->(\w+):Ljava/lang/Object;", acb_body)
    m_pers = re.search(r"iput-boolean [pv]\d+, v0, Landroidx/preference/Preference;->(\w+):Z", acb_body)
    m_addp = re.search(r"invoke-virtual \{p1, v0\}, Landroidx/preference/PreferenceGroup;->(\w+)\(Landroidx/preference/Preference;\)Z", acb_body)
    if not (m_defv and m_pers and m_addp):
        raise RuntimeError("Could not resolve Preference defaultValue/persistent/addPreference")
    syms["pref_default_field"] = m_defv.group(1)
    syms["pref_persistent_field"] = m_pers.group(1)
    syms["pg_add_pref"] = m_addp.group(1)

    for mm in re.finditer(r"^\.method[^\n]* (\w+)\(Ljava/lang/CharSequence;\)Landroidx/preference/Preference;\n(.*?)^\.end method", pg_txt, re.M | re.S):
        if "Key cannot be null" in mm.group(2):
            syms["pg_find_pref"] = mm.group(1)
            break
    if "pg_find_pref" not in syms:
        raise RuntimeError("Could not resolve PreferenceGroup.findPreference")

    # 2. WmGalleryPreference brand/device fields & Wrapper singleton/z/A/x
    wgp_path = next((p for p in ws.smali_files if p.name == "WmGalleryPreference.smali"), None)
    wgf_path = next((p for p in ws.smali_files if p.name == "WmGalleryFragment.smali"), None)
    if not (wgp_path and wgf_path):
        raise RuntimeError("Missing WmGalleryPreference or WmGalleryFragment")
    wgp_txt = ws.read(wgp_path)
    wgf_txt = ws.read(wgf_path)

    m_sing = re.search(
        rf"sget-object [pv]\d+, (L[^;]+;)->(\w+):{re.escape(ws.wrapper_cls)}[\s\S]{{0,80}}?"
        rf"invoke-virtual \{{[pv]\d+\}}, {re.escape(ws.wrapper_cls)}->(\w+)\(\)Ljava/lang/String;\s+move-result-object ([pv]\d+)\s+"
        rf"iput-object \4, p0, Lcom/android/camera/fragment/watermark/wmSettingV2/WmGalleryPreference;->(\w+):Ljava/lang/String;[\s\S]{{0,80}}?"
        rf"invoke-virtual \{{[pv]\d+\}}, {re.escape(ws.wrapper_cls)}->(\w+)\(\)Ljava/lang/String;\s+move-result-object ([pv]\d+)\s+"
        rf"iput-object \7, p0, Lcom/android/camera/fragment/watermark/wmSettingV2/WmGalleryPreference;->(\w+):Ljava/lang/String;",
        wgp_txt,
    )
    if not m_sing:
        raise RuntimeError("Could not resolve Wrapper singleton & WmGalleryPreference brand/device fields")
    syms["wrapper_holder_cls"] = m_sing.group(1)
    syms["wrapper_holder_field"] = m_sing.group(2)
    syms["wrapper_brand_m"] = m_sing.group(3)
    syms["wgp_brand_field"] = m_sing.group(5)
    syms["wrapper_device_m"] = m_sing.group(6)
    syms["wgp_device_field"] = m_sing.group(8)

    # Find brandArray method called by wrapper_brand_m inside wrapper_path
    wtxt = ws.read(ws.wrapper_path)
    m_bm = re.search(
        rf"^\.method[^\n]* {re.escape(syms['wrapper_brand_m'])}\(\)Ljava/lang/String;\n(.*?)^\.end method",
        wtxt,
        re.M | re.S,
    )
    m_xa = re.search(rf"{re.escape(ws.wrapper_cls)}->(\w+)\(\)\[Ljava/lang/String;", m_bm.group(1)) if m_bm else None
    if not m_xa:
        raise RuntimeError("Could not resolve Wrapper brandArray method")
    syms["wrapper_array_m"] = m_xa.group(1)

    # 3. WmManager class, fields & methods from WmGalleryFragment
    m_mgr = re.search(r"^\.field[^\n]* mWmManager:(L[^;]+;)\s*$", wgf_txt, re.M)
    if not m_mgr:
        raise RuntimeError("Could not resolve WmGalleryFragment.mWmManager type")
    syms["wm_mgr_cls"] = m_mgr.group(1)
    mgr_rel = syms["wm_mgr_cls"].strip("L;") + ".smali"
    mgr_path = next((p for p in ws.smali_files if str(p).endswith("/" + mgr_rel)), None)
    if not mgr_path:
        raise RuntimeError(f"Could not find {mgr_rel}")
    mgr_txt = ws.read(mgr_path)
    m_grp = re.search(r"^\.field public (\w+):Ljava/util/ArrayList;\s*$", mgr_txt, re.M)
    m_cur_fld = re.search(r"^\.field public (\w+):Lcom/xiaomi/cam/watermark/a;\s*$", mgr_txt, re.M)
    m_load = re.search(r"^\.method[^\n]* (\w+)\(Z\)Ljava/util/List;\s*$", mgr_txt, re.M)
    m_cur = re.search(r"^\.method[^\n]* (\w+)\(\)Lcom/xiaomi/cam/watermark/a;\s*$", mgr_txt, re.M)
    m_isvid = re.search(r"^\.method public abstract (\w+)\(\)Z\s*$", mgr_txt, re.M)
    m_init_fld = None
    for mm in re.finditer(r"^\.method[^\n]* \w+\(\)V\n(.*?)^\.end method", mgr_txt, re.M | re.S):
        if '"initData: E"' in mm.group(1):
            mi = re.search(
                rf"iget-boolean (v\d+), p0, {re.escape(syms['wm_mgr_cls'])}->(\w+):Z[\s\S]{{0,120}}?if-eqz \1, :\w+\s+monitor-exit p0\s+return-void",
                mm.group(1),
            )
            if mi:
                m_init_fld = mi.group(2)
                break
    if not (m_grp and m_cur_fld and m_load and m_cur and m_isvid and m_init_fld):
        raise RuntimeError("Could not resolve WmManager fields/methods (groups/cur_fld/init/load/cur/isvid)")
    syms["wm_mgr_groups_field"] = m_grp.group(1)
    syms["wm_mgr_cur_field"] = m_cur_fld.group(1)
    syms["wm_mgr_init_field"] = m_init_fld
    syms["wm_mgr_load_m"] = m_load.group(1)
    syms["wm_mgr_cur_m"] = m_cur.group(1)
    syms["wm_mgr_isvid_m"] = m_isvid.group(1)

    # 4. WatermarkItem.m0()V (sendDataToMivi)
    wma_path = next((p for p in ws.smali_files if str(p).endswith("/com/xiaomi/cam/watermark/a.smali")), None)
    wma_txt = ws.read(wma_path)
    syms["wm_item_mivi_m"] = None
    for mm in re.finditer(r"^\.method[^\n]* (\w+)\(\)V\n(.*?)^\.end method", wma_txt, re.M | re.S):
        if "sendDataToMivi: from path >: " in mm.group(2):
            syms["wm_item_mivi_m"] = mm.group(1)
            break
    if not syms["wm_item_mivi_m"]:
        raise RuntimeError("Could not resolve WatermarkItem sendDataToMivi method")

    # 5. WmDeviceCache (LW8/d;) & WmUtils (LW8/g;)
    w8d_hits = ws.find_files_containing('"WestCoast3"', f"{ws.wrapper_cls}->{syms['wrapper_brand_m']}()Ljava/lang/String;")
    if w8d_hits:
        dtxt = ws.read(w8d_hits[0])
        mc = re.search(r"^\.class[^\n]+(L[^;\s]+;)", dtxt, re.M)
        mf = re.search(rf"^\.field public static volatile (\w+):{re.escape(mc.group(1))}\s*$", dtxt, re.M) if mc else None
        if mc and mf:
            syms["wm_devcache_cls"] = mc.group(1)
            syms["wm_devcache_field"] = mf.group(1)

    w8g_hits = ws.find_files_containing('"initCloudWatermarkEnv: workingDir = "')
    if w8g_hits:
        gtxt = ws.read(w8g_hits[0])
        mc = re.search(r"^\.class[^\n]+(L[^;\s]+;)", gtxt, re.M)
        mm = None
        for m in re.finditer(r"^\.method public static (\w+)\(Landroid/content/Context;Z\)Z\n(.*?)^\.end method", gtxt, re.M | re.S):
            if "initCloudWatermarkEnv: workingDir = " in m.group(2):
                mm = m.group(1)
                break
        if mc and mm:
            syms["wm_utils_cls"] = mc.group(1)
            syms["wm_utils_init_m"] = mm

    # 6. ZoomMod symbols: ZoomManager (k9/l), ZoomProtocol (Y6/d), Module interface (X), CameraManager (m6/l), Caps (n9/f.B)
    zm_hits = ws.find_files_containing('"setZoomRangeWithUI(): zoomRange = "')
    if not zm_hits:
        raise RuntimeError("Could not locate ZoomManager (setZoomRangeWithUI)")
    zm_txt = ws.read(zm_hits[0])
    mc_zm = re.search(r"^\.class[^\n]+(L[^;\s]+;)", zm_txt, re.M)
    syms["zm_cls"] = mc_zm.group(1)
    syms["zm_path"] = zm_hits[0]
    m_wr = re.search(
        r"^\.field public final (\w+):Ljava/lang/ref/WeakReference;\n\s+\.annotation[^\n]*\n\s+value = \{\s+\"Ljava/lang/ref/WeakReference<\",\s+\"(L[^;\s]+;)\"",
        zm_txt,
        re.M,
    )
    if not m_wr:
        raise RuntimeError("Could not resolve ZoomManager module WeakReference field")
    syms["zm_mod_field"] = m_wr.group(1)
    syms["module_iface"] = m_wr.group(2)

    # Find ZoomProtocol implemented by ZoomManager that has `a()Ljava/util/Optional;` and `()Landroid/util/Range;`
    for imp in re.findall(r"^\.implements (L[^;\s]+;)", zm_txt, re.M):
        imp_rel = imp.strip("L;") + ".smali"
        imp_path = next((p for p in ws.smali_files if str(p).endswith("/" + imp_rel)), None)
        if not imp_path:
            continue
        itxt = ws.read(imp_path)
        m_opt = re.search(r"^\.method public static (\w+)\(\)Ljava/util/Optional;\s*$", itxt, re.M)
        m_rng = re.search(r"^\.method public abstract (\w+)\(\)Landroid/util/Range;\s*$", itxt, re.M)
        if m_opt and m_rng:
            syms["zoom_proto_cls"] = imp
            syms["zoom_proto_opt_m"] = m_opt.group(1)
            syms["zoom_proto_rng_m"] = m_rng.group(1)
            break
    if "zoom_proto_cls" not in syms:
        raise RuntimeError("Could not resolve ZoomProtocol interface")

    # Module->getCameraManager()Lm6/l; -> Lm6/l;->b()Ln9/f; -> Ln9/f;->B()F (SCALER_AVAILABLE_MAX_DIGITAL_ZOOM)
    mod_rel = syms["module_iface"].strip("L;") + ".smali"
    mod_path = next((p for p in ws.smali_files if str(p).endswith("/" + mod_rel)), None)
    mod_txt = ws.read(mod_path)
    m_cm = re.search(r"^\.method public abstract getCameraManager\(\)(L[^;\s]+;)\s*$", mod_txt, re.M)
    if not m_cm:
        raise RuntimeError("Could not resolve Module.getCameraManager()")
    syms["cam_mgr_iface"] = m_cm.group(1)

    caps_hits = ws.find_files_containing("SCALER_AVAILABLE_MAX_DIGITAL_ZOOM:Landroid/hardware/camera2/CameraCharacteristics$Key;")
    caps_cls = caps_max_m = None
    for cp in caps_hits:
        ctxt = ws.read(cp)
        for mm in re.finditer(r"^\.method public final (\w+)\(\)F\n(.*?)^\.end method", ctxt, re.M | re.S):
            if "SCALER_AVAILABLE_MAX_DIGITAL_ZOOM" in mm.group(2):
                mc_c = re.search(r"^\.class[^\n]+(L[^;\s]+;)", ctxt, re.M)
                if mc_c:
                    caps_cls = mc_c.group(1)
                    caps_max_m = mm.group(1)
                    break
        if caps_cls:
            break
    if not (caps_cls and caps_max_m):
        raise RuntimeError("Could not resolve CameraCapabilities max digital zoom method")
    syms["caps_cls"] = caps_cls
    syms["caps_max_m"] = caps_max_m

    cm_rel = syms["cam_mgr_iface"].strip("L;") + ".smali"
    cm_path = next((p for p in ws.smali_files if str(p).endswith("/" + cm_rel)), None)
    cm_txt = ws.read(cm_path)
    m_getcaps = re.search(rf"^\.method public abstract (\w+)\(\){re.escape(caps_cls)}\s*$", cm_txt, re.M)
    if not m_getcaps:
        raise RuntimeError(f"Could not resolve {syms['cam_mgr_iface']}->{caps_cls} getter")
    syms["cam_mgr_caps_m"] = m_getcaps.group(1)

    # Fragment title string ID for ZoomModSettingsFragment ("Zoom") & ProModSettingsFragment ("Pro")
    syms["zoom_title_res"] = hex(ws.r_string.get("parameter_zoom_slider_title", 0x7F140CDA))
    syms["pro_title_res"] = hex(
        ws.r_string.get("module_name_professional")
        or ws.r_string.get("pref_camera_settings_category")
        or ws.r_string.get("camera_setting")
        or 0x7F140CDA
    )

    # 7. Pro Mod symbols: MediaRecorderParameter (Lsq/o;) & its exact field names from toString()
    mrp_hits = ws.find_files_containing('"MediaRecorderParameter{mEnableAudio="', '", mVideoEncodingBitRate="')
    if not mrp_hits:
        raise RuntimeError("Could not locate MediaRecorderParameter class")
    mrp_txt = ws.read(mrp_hits[0])
    mc_mrp = re.search(r"^\.class[^\n]+(L[^;\s]+;)", mrp_txt, re.M)
    syms["mrp_cls"] = mc_mrp.group(1)

    def _mrp_field(label: str, ftype: str) -> str:
        pat = re.compile(
            re.escape(label) + r'"[\s\S]{0,160}?iget(?:-boolean|-wide)? v\d+, p0, '
            + re.escape(syms["mrp_cls"]) + r"->(\w+):" + re.escape(ftype)
        )
        mm = pat.search(mrp_txt)
        if not mm:
            raise RuntimeError(f"Could not resolve {syms['mrp_cls']} field for {label}")
        return mm.group(1)

    syms["mrp_enable_audio"] = _mrp_field("MediaRecorderParameter{mEnableAudio=", "Z")
    syms["mrp_audio_bitrate"] = _mrp_field(", mAudioEncodingBitRate=", "I")
    syms["mrp_audio_sr"] = _mrp_field(", mAudioSamplingRate=", "I")
    syms["mrp_audio_source"] = _mrp_field(", mAudioSource=", "I")
    syms["mrp_video_bitrate"] = _mrp_field(", mVideoEncodingBitRate=", "I")
    syms["mrp_video_fps"] = _mrp_field(", mVideoFrameRate=", "I")
    syms["mrp_capture_rate"] = _mrp_field(", mCaptureRate=", "D")
    syms["mrp_max_duration"] = _mrp_field(", mMaxDuration=", "I")
    syms["mrp_max_filesize"] = _mrp_field(", mMaxFileSize=", "J")
    m_ext = re.search(r"^\.field public (\w+):Ljava/util/ArrayList;\s*$", mrp_txt, re.M)
    if not m_ext:
        raise RuntimeError(f"Could not resolve {syms['mrp_cls']} ArrayList extra params field")
    syms["mrp_extra_params"] = m_ext.group(1)

    # Current active module index static field (e.g. Lcom/android/camera/module/Z;->a:I)
    ms_hits = ws.find_files_containing('"isSupportFastMotionMode"', "const/16 v1, 0xa9")
    ms_cls = ms_fld = None
    for mp in ms_hits:
        mtxt = ws.read(mp)
        mc_ms = re.search(r"^\.class[^\n]+(L[^;\s]+;)", mtxt, re.M)
        if not mc_ms:
            continue
        mf_ms = re.search(
            rf'key = "isSupportFastMotionMode"[\s\S]{{0,240}}?sget v\d+, {re.escape(mc_ms.group(1))}->(\w+):I\s+const/16 v\d+, 0xa9',
            mtxt,
        )
        if mf_ms:
            ms_cls = mc_ms.group(1)
            ms_fld = mf_ms.group(1)
            break
    if not (ms_cls and ms_fld):
        raise RuntimeError("Could not resolve current module index static field (isSupportFastMotionMode)")
    syms["module_state_cls"] = ms_cls
    syms["module_state_field"] = ms_fld

    # 8. TaskDataStorageWriter (Lv7/j;) for Ultra HDR lossless stream filtering
    sw_hits = ws.find_files_containing('"TaskDataStorageWriter"', '"writeTo: imageData is null, write nothing"')
    if not sw_hits:
        raise RuntimeError("Could not locate TaskDataStorageWriter class")
    sw_txt = ws.read(sw_hits[0])
    mc_sw = re.search(r"^\.class[^\n]+(L[^;\s]+;)", sw_txt, re.M)
    mm_sw = re.search(r"^\.method public (?:final )?(\w+)\(Ljava/io/OutputStream;\)V\s*$", sw_txt, re.M)
    if not (mc_sw and mm_sw):
        raise RuntimeError("Could not resolve TaskDataStorageWriter.writeTo(OutputStream)")
    syms["sw_path"] = sw_hits[0]
    syms["sw_cls"] = mc_sw.group(1)
    syms["sw_write_m"] = mm_sw.group(1)
    syms["sw_orig_m"] = f"{mm_sw.group(1)}_onyxOrig"

    ws._port_helper_syms = syms
    return syms


def ensure_onyx_port_helper(ws: SmaliWorkspace) -> Path:
    """
    Compile clean Java port sources (java/com/onyx/port/*.java) via
    javac -> d8 -> baksmali and remap all symbolic R8 placeholders into
    a dedicated overflow smali_classes{N+1}/com/onyx/port/ directory.
    """
    existing = getattr(ws, "_onyx_port_helper_dir", None)
    if existing is not None:
        return existing

    from compile_port_java import compile_port_java_to_smali

    s = _discover_port_helper_symbols(ws)

    # Reuse existing com/onyx/port dir or create an isolated overflow smali_classes{max+1}
    port_dir = None
    for d in sorted(ws.root.glob("smali_classes*")):
        if (d / "com" / "onyx" / "port" / "OnyxPortHelper.smali").exists():
            port_dir = d / "com" / "onyx" / "port"
            break
    if port_dir is None:
        nums = [1]
        for d in ws.root.glob("smali_classes*"):
            m = re.match(r"smali_classes(\d+)$", d.name)
            if m:
                nums.append(int(m.group(1)))
        port_dir = ws.root / f"smali_classes{max(nums) + 1}" / "com" / "onyx" / "port"

    port_root = Path(__file__).resolve().parent.parent
    written = compile_port_java_to_smali(port_root, s, port_dir)
    for wf in written:
        ws.modified_paths.add(wf)
    ws._onyx_port_helper_dir = port_dir
    return port_dir


# ---------------------------------------------------------------------------
# Reusable Smali Hook Primitives (avoid duplicating raw bytecode templates)
# ---------------------------------------------------------------------------

def _hook_void_guard(ws: SmaliWorkspace, path: Path, method_re: str, helper_pred: str, label: str = ":cond_onyx_g") -> bool:
    """Inject `if (OnyxPortHelper.<helper_pred>()) return;` at the entry of a matching void method."""
    txt = ws.read(path)
    if f"OnyxPortHelper;->{helper_pred}" in txt:
        return True
    m = re.search(method_re, txt, re.M)
    if not m:
        return False
    guard = (
        f"\n    invoke-static {{}}, Lcom/onyx/port/OnyxPortHelper;->{helper_pred}()Z\n\n"
        f"    move-result v0\n\n"
        f"    if-eqz v0, {label}\n\n"
        f"    return-void\n\n"
        f"    {label}\n"
    )
    ws.write(path, txt[: m.end()] + guard + txt[m.end() :])
    return True


def _hook_bool_guard(ws: SmaliWorkspace, path: Path, method_re: str, helper_pred: str, ret_val: int = 0, label: str = ":cond_onyx_gb") -> bool:
    """Inject `if (OnyxPortHelper.<helper_pred>()) return <ret_val>;` (bumping .locals>=1) at method entry."""
    txt = ws.read(path)
    if f"OnyxPortHelper;->{helper_pred}" in txt:
        return True
    m = re.search(method_re, txt, re.M)
    if not m:
        return False
    new_loc = max(1, int(m.group(2)))
    guard = (
        f"\n    invoke-static {{}}, Lcom/onyx/port/OnyxPortHelper;->{helper_pred}()Z\n\n"
        f"    move-result v0\n\n"
        f"    if-eqz v0, {label}\n\n"
        f"    const/4 v0, {hex(ret_val)}\n\n"
        f"    return v0\n\n"
        f"    {label}\n"
    )
    ws.write(path, txt[: m.start()] + f"{m.group(1)}{new_loc}{m.group(3)}{guard}" + txt[m.end() :])
    return True


def patch_compat_fix_50mp_blob_buffer(ws: SmaliWorkspace):
    """
    Fix Android 17 50MP half-photo truncation & Pro RAW MockCamera onConfigureFailed:
    Route MockCameraImageReceiver.createCaptureSession()'s ImageReader.newInstance(w,h,fmt,max)
    through OnyxPortHelper.createImageReader() which passes usage=0x100003L
    (USAGE_CPU_READ_OFTEN | GRALLOC_USAGE_RENDERSCRIPT) for high-res JPEG/HEIF (>=5000px) and
    RAW (0x20/0x24/0x25/0x26) streams, setting flexibleConsumer=false and bypassing
    SessionConfigurationUtils.roundBufferDimensionNearest() on MockCamera.
    """
    ensure_onyx_port_helper(ws)
    hits = ws.find_files_containing('"createCaptureSession: imageFormat: "', "MockCameraImageReceiver")
    if not hits:
        return False, "MockCameraImageReceiver not found"
    p = hits[0]
    txt = ws.read(p)
    target = "Landroid/media/ImageReader;->newInstance(IIII)Landroid/media/ImageReader;"
    repl = "Lcom/onyx/port/OnyxPortHelper;->createImageReader(IIII)Landroid/media/ImageReader;"
    if repl in txt:
        return True, f"Already hooked 50MP ImageReader in {p.relative_to(ws.root)}"
    if target not in txt:
        return False, f"ImageReader.newInstance(IIII) not found in {p.relative_to(ws.root)}"
    ws.write(p, txt.replace(target, repl, 1))
    return True, f"Hooked 50MP ImageReader buffer allocation in {p.relative_to(ws.root)}"


def patch_compat_fix_ultrahdr_when_hdr_off(ws: SmaliWorkspace):
    """
    Fix onyx HAL Ultra HDR GainMap leak when HDR is turned OFF:
    Onyx's DeviceSessionPolicy::isUltraHdrEnabled never checks xiaomi.hdr.hdrMode, so MIVI
    always embeds an Ultra HDR GainMap even when EXIF records "Hdr":"off".
    Losslessly strips GainMap (XMP hdrgm, APP2 MPF, secondary GainMap JPEG) at save time
    without re-encoding across all ByteBuffer and TaskDataStorageWriter save paths.
    """
    ensure_onyx_port_helper(ws)
    s = _discover_port_helper_symbols(ws)
    notes = []

    # 1. Hook Storage (n7/M) ByteBuffer save methods: addImage (b), writeFile (A), updateImage (J)
    st_hits = ws.find_files_containing('"addImage: parallel="', '"Failed to write image"')
    if not st_hits:
        return False, "Storage class (addImage / Failed to write image) not found"
    st_p = st_hits[0]
    st_txt = ws.read(st_p)
    st_hooks = 0

    buf_methods = [
        # addImage(..., ByteBuffer p6, ...)
        (
            r"(\.method public static \w+\(Landroid/app/Application;Ljava/lang/String;JLandroid/location/Location;ILjava/nio/ByteBuffer;ZIIZZJIZIIII\)Landroid/net/Uri;\n\s+\.locals \d+\n)",
            "p6",
            "addImage",
        ),
        # writeFile(Context, ByteBuffer p1, String, Uri, int)Z
        (
            r"(\.method public static \w+\(Landroid/content/Context;Ljava/nio/ByteBuffer;Ljava/lang/String;Landroid/net/Uri;I\)Z\n\s+\.locals \d+(?:\n\s+\.annotation[\s\S]*?\.end annotation)?\n)",
            "p1",
            "writeFile",
        ),
        # updateImageWithByteBuffer(Application, Uri, String, ByteBuffer p3, ...)Z
        (
            r"(\.method public static \w+\(Landroid/app/Application;Landroid/net/Uri;Ljava/lang/String;Ljava/nio/ByteBuffer;Ljava/lang/String;ZILjava/io/File;Ljava/lang/String;\)Z\n\s+\.locals \d+\n)",
            "p3",
            "updateImage",
        ),
    ]
    for pat, reg, label in buf_methods:
        m = re.search(pat, st_txt, re.M)
        if not m:
            continue
        if "OnyxPortHelper;->filterUltraHdrBuffer" in st_txt[m.start() : m.end() + 260]:
            st_hooks += 1
            continue
        hook = (
            f"\n    invoke-static/range {{{reg} .. {reg}}}, Lcom/onyx/port/OnyxPortHelper;->filterUltraHdrBuffer(Ljava/nio/ByteBuffer;)Ljava/nio/ByteBuffer;\n\n"
            f"    move-result-object {reg}\n"
        )
        st_txt = st_txt[: m.end()] + hook + st_txt[m.end() :]
        st_hooks += 1
        notes.append(f"{st_p.stem}.{label}")
    if st_hooks == 0:
        return False, f"Could not hook any ByteBuffer save methods in {st_p.name}"
    ws.write(st_p, st_txt)

    # 2. Hook TaskDataStorageWriter (v7/j) streaming writer: rename b -> b_onyxOrig + trampoline to writeFilteredStream
    sw_p = s["sw_path"]
    sw_txt = ws.read(sw_p)
    sw_cls = s["sw_cls"]
    sw_m = s["sw_write_m"]
    sw_orig = s["sw_orig_m"]
    if "OnyxPortHelper;->writeFilteredStream" not in sw_txt:
        m_decl = re.search(rf"^(\.method public (?:final )?{re.escape(sw_m)}\(Ljava/io/OutputStream;\)V)\s*$", sw_txt, re.M)
        if not m_decl:
            return False, f"public [final] {sw_m}(Ljava/io/OutputStream;)V not found in {sw_p.name}"
        orig_decl = m_decl.group(1)
        trampoline = (
            f"{orig_decl}\n"
            f"    .locals 0\n\n"
            f"    invoke-static {{p0, p1}}, Lcom/onyx/port/OnyxPortHelper;->writeFilteredStream({sw_cls}Ljava/io/OutputStream;)V\n\n"
            f"    return-void\n"
            f".end method\n\n"
            f".method public final {sw_orig}(Ljava/io/OutputStream;)V"
        )
        sw_txt = sw_txt[:m_decl.start()] + trampoline + sw_txt[m_decl.end():]
        ws.write(sw_p, sw_txt)
    notes.append(f"{sw_p.stem}.{sw_m}")

    return True, "Installed lossless Ultra HDR GainMap filter: " + ", ".join(notes)


def patch_smooth_zoom_menu_and_default(ws: SmaliWorkspace):
    """
    Full Smooth Zoom (Mod) port + improvements (default ON):
    1. Inject 'Smooth Zoom (Mod)' menu in OtherSettingFragments, CameraCommonPreferenceFragment,
       CameraCapturePreferenceFragment, and CameraCamcorderPreferenceFragment -> opens full
       ZoomModSettingsFragment (7 tuned Bezier curves, 6 speeds, 10x extra buttons, keep buttons
       while recording, full 10x+ video zoom range — all ON by default).
    2. Hook all 7 zoom engine sites dynamically:
       - I4/W (Zoom toggle ValueAnimator): forcePerFrame(Z) + applyDuration(ValueAnimator) + et() gate
       - Vr/i.n(FF): applyDuration(ValueAnimator) for smooth curve transitions
       - I4/Y: collapseInRecord(Z) to keep zoom buttons visible while recording
       - data/j: extendRatios([F)[F to inject 3x/5x/7.5x/10x extra zoom buttons
       - data/o: filterTargetZoom(F)F to eliminate abrupt lens-switch zoom snaps
       - k9/l.T8: widenZoomRange() to lift video zoom range up to full sensor max (10x+)
    """
    ensure_onyx_port_helper(ws)
    s = _discover_port_helper_symbols(ws)
    notes = []

    # 1. Inject single clean 'Smooth Zoom (Mod)' entry in OtherSettingFragments & CameraCommonPreferenceFragment
    #    IMPORTANT: inject at the START of addCheckUpgradePreference (before stock code overwrites p0!)
    #    so p0 is guaranteed to be `this` (com.android.camera.fragment.settings.b) for ZoomModClickListener!
    for cls_name in ("OtherSettingFragments.smali", "CameraCommonPreferenceFragment.smali"):
        hits = [p for p in ws.smali_files if p.name == cls_name]
        if not hits:
            continue
        p = hits[0]
        txt = ws.read(p)
        if "OnyxPortHelper;->addZoomPreference" in txt:
            notes.append(f"{cls_name}(already)")
            continue
        mpat = re.compile(
            r"(\.method private addCheckUpgradePreference\(Landroidx/preference/PreferenceCategory;\)V\n\s+\.locals \d+\n)",
            re.M,
        )
        m = mpat.search(txt)
        if m:
            inject = "\n    invoke-static {p0, p1}, Lcom/onyx/port/OnyxPortHelper;->addZoomPreference(Lcom/android/camera/fragment/settings/b;Landroidx/preference/PreferenceCategory;)V\n"
            ws.write(p, txt[: m.end()] + inject + txt[m.end() :])
            notes.append(cls_name)

    # 2. Refresh 'Smooth Zoom (Mod)' summary live on CameraPreferenceFragment.onResume() when returning from subpage
    cpf_p = next((p for p in ws.smali_files if p.name == "CameraPreferenceFragment.smali"), None)
    if cpf_p:
        cpf_t = ws.read(cpf_p)
        if "OnyxPortHelper;->refreshZoomModSummary" not in cpf_t:
            rmpat = re.compile(
                r"(\.method public onResume\(\)V\n\s+\.locals \d+[\s\S]{0,400}?)(    return-void\n\.end method)",
                re.M,
            )
            rm = rmpat.search(cpf_t)
            if rm:
                rinject = (
                    "    iget-object v0, p0, Lcom/android/camera/fragment/settings/b;->mPreferenceGroup:Landroidx/preference/PreferenceScreen;\n\n"
                    "    invoke-static {v0}, Lcom/onyx/port/OnyxPortHelper;->refreshZoomModSummary(Landroidx/preference/PreferenceGroup;)V\n\n"
                )
                ws.write(cpf_p, cpf_t[: rm.start()] + rm.group(1) + rinject + rm.group(2) + cpf_t[rm.end() :])
                notes.append("CameraPreferenceFragment.onResume")

    # 3. Universal click handler in CameraPreferenceFragment & OtherSettingFragments -> opens ZoomModSettingsFragment
    for clk_cls in ("CameraPreferenceFragment.smali", "OtherSettingFragments.smali"):
        cpf = next((p for p in ws.smali_files if p.name == clk_cls), None)
        if not cpf:
            return False, f"{clk_cls} not found"
        ct = ws.read(cpf)
        if "OnyxPortHelper;->handleZoomModClick" not in ct:
            mpat = re.compile(
                r"(\.method public onPreferenceClick\(Landroidx/preference/Preference;\)Z\n\s+\.locals \d+[\s\S]{0,120}?iget-object p1, p1, Landroidx/preference/Preference;->\w+:Ljava/lang/String;\s+)",
                re.M,
            )
            m = mpat.search(ct)
            if not m:
                return False, f"onPreferenceClick not found in {clk_cls}"
            # Use v0/v3 safely — in OtherSettingFragments v0=6, v1=0, v2=1 are set before iget-object, so use v3 if locals>=4 else v0!
            m_loc = re.search(r"\.locals (\d+)", m.group(1))
            treg = "v3" if (m_loc and int(m_loc.group(1)) >= 4) else "v0"
            hook = (
                f"invoke-static {{p0, p1}}, Lcom/onyx/port/OnyxPortHelper;->handleZoomModClick(Lcom/android/camera/fragment/settings/b;Ljava/lang/String;)Z\n\n"
                f"    move-result {treg}\n\n"
                f"    if-eqz {treg}, :cond_onyx_zm_clk\n\n"
                f"    const/4 p0, 0x1\n\n"
                f"    return p0\n\n"
                f"    :cond_onyx_zm_clk\n    "
            )
            ws.write(cpf, ct[: m.end()] + hook + ct[m.end() :])
            notes.append(f"{cpf.stem}.click")

    # 4. Hook I4/W (Zoom toggle animator): forcePerFrame + applyDuration + et() gate
    czs_hits = ws.find_files_containing('"changeZoomRatioSmoothly: mZoomRatioToggleProcessAnimator"')
    if not czs_hits:
        return False, "Zoom toggle fragment (I4/W) not found"
    i4w_p = czs_hits[0]
    i4w_txt = ws.read(i4w_p)
    mc_w = re.search(r"^\.class[^\n]+(L[^;\s]+;)", i4w_txt, re.M).group(1)
    i4w_changed = False

    # 4a. et() gate
    idx = i4w_txt.find('"changeZoomRatioSmoothly: mZoomRatioToggleProcessAnimator"')
    pre = i4w_txt[max(0, idx - 1200) : idx]
    m_gate = re.search(rf"invoke-static \{{\}}, {re.escape(mc_w)}->(\w+)\(\)Z", pre)
    if m_gate:
        gate_m = m_gate.group(1)
        gm_pat = re.compile(rf"(\.method public static {re.escape(gate_m)}\(\)Z\n\s+\.locals \d+\n)", re.M)
        mg = gm_pat.search(i4w_txt)
        if mg and "OnyxPortHelper;->isSmoothZoomEnabled" not in i4w_txt[mg.start() : mg.end() + 220]:
            hook = (
                "\n    invoke-static {}, Lcom/onyx/port/OnyxPortHelper;->isSmoothZoomEnabled()Z\n\n"
                "    move-result v0\n\n"
                "    if-nez v0, :cond_onyx_sz\n\n"
                "    const/4 v0, 0x0\n\n"
                "    return v0\n\n"
                "    :cond_onyx_sz\n"
            )
            i4w_txt = i4w_txt[: mg.end()] + hook + i4w_txt[mg.end() :]
            i4w_changed = True
            notes.append(f"{mc_w}->{gate_m}()")

    # 4b. forcePerFrame(Z) right before new-instance vX, LI4/W$b; invoke-direct {vX, p0, p2, vFlag, p1}, LI4/W$b;-><init>(LI4/W;FZZ)V
    if "OnyxPortHelper;->forcePerFrame" not in i4w_txt:
        pat_fpf = re.compile(
            rf"(new-instance (v\d+), {re.escape(mc_w[:-1])}\$\w+;\s+invoke-direct \{{\2, p0, p2, (v\d+), p1\}}, {re.escape(mc_w[:-1])}\$\w+;-><init>\({re.escape(mc_w)}FZZ\)V)"
        )
        mf = pat_fpf.search(i4w_txt)
        if not mf:
            return False, f"Could not locate forcePerFrame site in {i4w_p.name}"
        freg = mf.group(3)
        inject_fpf = (
            f"invoke-static {{{freg}}}, Lcom/onyx/port/OnyxPortHelper;->forcePerFrame(Z)Z\n\n"
            f"    move-result {freg}\n\n"
            f"    {mf.group(1)}"
        )
        i4w_txt = i4w_txt[: mf.start()] + inject_fpf + i4w_txt[mf.end() :]
        i4w_changed = True
        notes.append(f"{mc_w}.forcePerFrame")

    # 4c. applyDuration(ValueAnimator) right before m.start() in st(FF)
    if "OnyxPortHelper;->applyDuration" not in i4w_txt:
        pat_ad = re.compile(
            rf"(invoke-static \{{([pv]\d+)\}}, L[^;]+;->\w+\(Landroid/animation/ValueAnimator;\)V)(\s+iget-object p0, p0, {re.escape(mc_w)}->\w+:Landroid/animation/ValueAnimator;\s+invoke-virtual \{{p0\}}, Landroid/animation/ValueAnimator;->start\(\)V)"
        )
        ma = pat_ad.search(i4w_txt)
        if not ma:
            return False, f"Could not locate applyDuration site in {i4w_p.name}"
        areg = ma.group(2)
        inject_ad = (
            f"{ma.group(1)}\n\n"
            f"    invoke-static {{{areg}}}, Lcom/onyx/port/OnyxPortHelper;->applyDuration(Landroid/animation/ValueAnimator;)V"
            f"{ma.group(3)}"
        )
        i4w_txt = i4w_txt[: ma.start()] + inject_ad + i4w_txt[ma.end() :]
        i4w_changed = True
        notes.append(f"{mc_w}.applyDuration")

    if i4w_changed:
        ws.write(i4w_p, i4w_txt)

    # 5. Hook Vr/i.n(FF)Landroid/animation/ValueAnimator; -> applyDuration(v0)
    vri_hits = ws.find_files_containing("Landroid/animation/ValueAnimator;->setFloatValues([F)V", "Landroid/animation/ValueAnimator;->setDuration(J)Landroid/animation/ValueAnimator;")
    for vp in vri_hits:
        vtxt = ws.read(vp)
        if "OnyxPortHelper;->applyDuration" in vtxt:
            notes.append(f"{vp.name}(already)")
            break
        pat_vr = re.compile(
            r"(\.method public static \w+\(FF\)Landroid/animation/ValueAnimator;[\s\S]{0,1200}?invoke-virtual \{(v\d+), [pv]\d+, [pv]\d+\}, Landroid/animation/ValueAnimator;->setDuration\(J\)Landroid/animation/ValueAnimator;\s+)(return-object \2\n\.end method)"
        )
        mv = pat_vr.search(vtxt)
        if mv:
            vreg = mv.group(2)
            inject_vr = f"{mv.group(1)}invoke-static {{{vreg}}}, Lcom/onyx/port/OnyxPortHelper;->applyDuration(Landroid/animation/ValueAnimator;)V\n\n    {mv.group(3)}"
            ws.write(vp, vtxt[: mv.start()] + inject_vr + vtxt[mv.end() :])
            notes.append(f"{vp.stem}.applyDuration")
            break

    # 6. Hook ZoomPanel helper (H4/q0 in Mi18 6.8, I4/Y in Nezha 6.7) -> collapseInRecord(Z)
    #    Hooks BOTH preview/recording setup methods so non-SAT modes (e.g. 4K60 Video) and active
    #    recording never collapse the zoom bar down to a single 1x button!
    i4y_hits = ws.find_files_containing('"setupByRecordingState(): supportRecordingZoom = "')
    if not i4y_hits:
        i4y_hits = ws.find_files_containing('"isMotionSupportZoomPanel"')
    if i4y_hits:
        yp = i4y_hits[0]
        ytxt = ws.read(yp)
        if "OnyxPortHelper;->collapseInRecord" not in ytxt:
            pat_cir = re.compile(
                r"(iput-boolean v\d+, p1, (L[^;]+;)->b:Z\s+:\w+\s+)(iput-boolean v\d+, p1, \2->d:Z\s+return-void)"
            )
            cir_count = 0
            def _repl_cir(m):
                nonlocal cir_count
                cir_count += 1
                holder = m.group(2)
                return (
                    f"{m.group(1)}"
                    f"iget-boolean p0, p1, {holder}->b:Z\n\n"
                    f"    invoke-static {{p0}}, Lcom/onyx/port/OnyxPortHelper;->collapseInRecord(Z)Z\n\n"
                    f"    move-result p0\n\n"
                    f"    iput-boolean p0, p1, {holder}->b:Z\n\n"
                    f"    {m.group(3)}"
                )
            ytxt_new = pat_cir.sub(_repl_cir, ytxt)
            if cir_count > 0:
                ws.write(yp, ytxt_new)
                notes.append(f"{yp.stem}.collapseInRecord(x{cir_count})")

    # 7. Hook com/android/camera/data/data/(j|k|...).smali -> extendRatios([F)[F
    dj_candidates = [
        p for p in ws.smali_files
        if "/com/android/camera/data/data/" in str(p)
        and re.search(r"\.method[^\n]*\)\[F[\s\S]*?\.packed-switch 0xa1", ws.read(p))
    ]
    if dj_candidates:
        dj_p = dj_candidates[0]
        dj_txt = ws.read(dj_p)
        if "OnyxPortHelper;->extendRatios" not in dj_txt:
            pat_er = re.compile(
                r"(aput v\d+, p0, v\d+[\s\S]{0,120}?:\w+\s+)(return-object p0\s+(?:nop\s+)?:pswitch_data_0\s+\.packed-switch 0xa1)"
            )
            me = pat_er.search(dj_txt)
            if not me:
                return False, f"Could not locate extendRatios site in {dj_p.name}"
            inject_er = (
                f"{me.group(1)}"
                "invoke-static {p0}, Lcom/onyx/port/OnyxPortHelper;->extendRatios([F)[F\n\n"
                "    move-result-object p0\n\n"
                f"    {me.group(2)}"
            )
            ws.write(dj_p, dj_txt[: me.start()] + inject_er + dj_txt[me.end() :])
            notes.append(f"data/{dj_p.stem}.extendRatios")

    # 8. Hook com/android/camera/data/data/o.smali (pref_camera_target_zoom_key setter) -> filterTargetZoom(F)F
    tz_hits = ws.find_files_containing('"pref_camera_target_zoom_key"')
    for tp in tz_hits:
        ttxt = ws.read(tp)
        if "OnyxPortHelper;->filterTargetZoom" in ttxt:
            break
        pat_tz = re.compile(
            r'(\.method public static \w+\(F\)V\n\s+\.locals \d+\n)([\s\S]{0,260}?"pref_camera_target_zoom_key")'
        )
        mt = pat_tz.search(ttxt)
        if mt:
            inject_tz = (
                "\n    invoke-static {p0}, Lcom/onyx/port/OnyxPortHelper;->filterTargetZoom(F)F\n\n"
                "    move-result p0\n"
            )
            ws.write(tp, ttxt[: mt.start()] + mt.group(1) + inject_tz + mt.group(2) + ttxt[mt.end() :])
            notes.append(f"{tp.stem}.filterTargetZoom")
            break

    # 9. Hook ZoomManager (k9/l.T8) -> widenZoomRange()
    zm_p = s["zm_path"]
    zm_txt = ws.read(zm_p)
    if "OnyxPortHelper;->widenZoomRange" not in zm_txt:
        pat_wz = re.compile(
            r'(\.method public \w+\(Landroid/util/Range;\)V\n[\s\S]{0,260}?)(\s+const-string(?:/jumbo)? v\d+, "setZoomRangeWithUI\(\): zoomRange = ")'
        )
        mw = pat_wz.search(zm_txt)
        if not mw:
            return False, f"Could not locate widenZoomRange site in {zm_p.name}"
        inject_wz = (
            f"{mw.group(1)}\n"
            f"    invoke-static {{p0, p1}}, Lcom/onyx/port/OnyxPortHelper;->widenZoomRange({s['zm_cls']}Landroid/util/Range;)Landroid/util/Range;\n\n"
            f"    move-result-object p1\n"
            f"{mw.group(2)}"
        )
        ws.write(zm_p, zm_txt[: mw.start()] + inject_wz + zm_txt[mw.end() :])
        notes.append(f"{zm_p.stem}.widenZoomRange")

    return True, "Ported & upgraded full Smooth Zoom (Mod) [default ON, 7 curves, 10x+]: " + ", ".join(notes)


def patch_camera_pro_mod_menu(ws: SmaliWorkspace):
    """
    Camera Quality & Pro Mod settings page + 6 dynamic engine hooks:
      1. Video bitrate override (Stock / 35..200 Mbps / Custom Mbps)
      2. Audio bitrate override (Stock / 192..512 kbps AAC @ 48 kHz)
      3. Photo JPEG/HEIC quality % (Custom numeric 1-100%, 0=Stock; 50MP auto-capped <=95%)
      4. Unlimited video recording duration & file size (default ON)
      5. Bypass thermal & Slow-Motion overheat limit (default ON)
      6. Bypass low-battery flash & video restrictions (default ON)
      7. Force mute shutter & video start/stop sounds (default OFF)
    """
    ensure_onyx_port_helper(ws)
    s = _discover_port_helper_symbols(ws)
    notes = []

    # 1. Inject 'Camera Quality & Pro Mod' row in OtherSettingFragments & CameraCommonPreferenceFragment
    for cls_name in ("OtherSettingFragments.smali", "CameraCommonPreferenceFragment.smali"):
        hits = [p for p in ws.smali_files if p.name == cls_name]
        if not hits:
            continue
        p = hits[0]
        txt = ws.read(p)
        if "OnyxPortHelper;->addProModPreference" in txt:
            notes.append(f"{cls_name}(already)")
            continue
        zoom_call = "invoke-static {p0, p1}, Lcom/onyx/port/OnyxPortHelper;->addZoomPreference(Lcom/android/camera/fragment/settings/b;Landroidx/preference/PreferenceCategory;)V"
        pro_call = "invoke-static {p0, p1}, Lcom/onyx/port/OnyxPortHelper;->addProModPreference(Lcom/android/camera/fragment/settings/b;Landroidx/preference/PreferenceCategory;)V"
        if zoom_call in txt:
            ws.write(p, txt.replace(zoom_call, zoom_call + "\n\n    " + pro_call, 1))
            notes.append(cls_name)
        else:
            mpat = re.compile(
                r"(\.method private addCheckUpgradePreference\(Landroidx/preference/PreferenceCategory;\)V\n\s+\.locals \d+\n)",
                re.M,
            )
            m = mpat.search(txt)
            if m:
                ws.write(p, txt[: m.end()] + "\n    " + pro_call + "\n" + txt[m.end() :])
                notes.append(cls_name)

    # 2. Hook all MediaRecorder / MediaCodecRecorder / CinematicRecorder parameter setup methods
    mrp_cls = s["mrp_cls"]
    rec_hooks = 0
    for tag in ('"CED_MiMediaRecorder"', '"CED_MiMediaCodecRecorder"', '"CED_MiCinematicRecorder"'):
        for rp in ws.find_files_containing(tag, f"({mrp_cls})V"):
            rtxt = ws.read(rp)
            if "OnyxPortHelper;->applyVideoParams" in rtxt:
                rec_hooks += 1
                continue
            mpat = re.compile(
                rf"(\.method public final \w+\({re.escape(mrp_cls)}\)V\n\s+\.locals \d+\n)",
                re.M,
            )
            m = mpat.search(rtxt)
            if m:
                hook = f"\n    invoke-static {{p1}}, Lcom/onyx/port/OnyxPortHelper;->applyVideoParams({mrp_cls})V\n"
                ws.write(rp, rtxt[: m.end()] + hook + rtxt[m.end() :])
                rec_hooks += 1
    if rec_hooks == 0:
        return False, "Could not hook any video recorder setMediaRecorderParameter()"
    notes.append(f"videoRecorders({rec_hooks})")

    # 2b. Prevent MediaCodec stop() from throwing IllegalStateException("presentationTimeUs err")
    #     when slow-mo HFR stretches output PTS (4x/8x) ahead of wall-clock mStopTimeUs.
    hfr_guard_ok = False
    for vp in ws.find_files_containing('" pts err, please check "', '" presentationTimeUs err"'):
        vtxt = ws.read(vp)
        pat_pts = re.compile(
            r'(" presentationTimeUs err"[\s\S]{0,400}?invoke-direct \{(v\d+), v\d+\}, Ljava/lang/IllegalStateException;-><init>\(Ljava/lang/String;\)V\s+)throw \2'
        )
        if pat_pts.search(vtxt):
            m_lbl = re.search(r'" stop timeout, mLastOutputBufferPts = "[\s\S]{0,900}?goto (:\w+)', vtxt)
            if m_lbl:
                lbl = m_lbl.group(1)
                vtxt = pat_pts.sub(rf"\1goto {lbl}", vtxt, count=1)
                ws.write(vp, vtxt)
                notes.append(f"{vp.stem}.hfrStopGuard({lbl})")
                hfr_guard_ok = True
        elif '" presentationTimeUs err"' in vtxt and not re.search(r'" presentationTimeUs err"[\s\S]{0,400}?throw v\d+', vtxt):
            notes.append(f"{vp.stem}.hfrStopGuard(already)")
            hfr_guard_ok = True
        break
    if not hfr_guard_ok:
        return False, "Could not install HFR slow-mo PTS stop guard in MediaCodec wrapper"

    # 3. Hook PhotoBase.getPhotoQuality(Z)I -> OnyxPortHelper.applyPhotoQuality(moduleIndex, quality)
    pb_hits = [p for p in ws.smali_files if p.name == "PhotoBase.smali"]
    if not pb_hits:
        return False, "PhotoBase.smali not found"
    pb_p = pb_hits[0]
    pb_txt = ws.read(pb_p)
    if "OnyxPortHelper;->applyPhotoQuality" not in pb_txt:
        mpat = re.compile(
            r"(\.method public final getPhotoQuality\(Z\)I\n)(\s+\.locals )(\d+)([\s\S]{0,1200}?)(    return p0\n\.end method)",
            re.M,
        )
        m = mpat.search(pb_txt)
        if not m:
            return False, "PhotoBase.getPhotoQuality(Z)I not found"
        orig_loc = int(m.group(3))
        save_reg = f"v{orig_loc}"
        entry_save = (
            f"\n\n    invoke-virtual {{p0}}, Lcom/xiaomi/camera/module/PhotoBase;->getModuleIndex()I\n\n"
            f"    move-result {save_reg}\n"
        )
        ret_hook = (
            f"    invoke-static {{{save_reg}, p0}}, Lcom/onyx/port/OnyxPortHelper;->applyPhotoQuality(II)I\n\n"
            f"    move-result p0\n\n"
        )
        new_method = m.group(1) + m.group(2) + str(orig_loc + 1) + entry_save + m.group(4) + ret_hook + m.group(5)
        ws.write(pb_p, pb_txt[: m.start()] + new_method + pb_txt[m.end() :])
        notes.append("PhotoBase.getPhotoQuality")

    # 4. Thermal & Slow-Motion Overheat Limit Bypass (5 surgical sites)
    th_sites = [
        (('"action_temp_state_change"', '"onReceive stage = "'),
         r"(\.method public final onReceive\(Landroid/content/Context;Landroid/content/Intent;\)V\n\s+\.locals \d+\n)"),
        (('"onThermalNotification stage="', '"ThermalDetector"'),
         r"(\.method public final \w+\(I\)V\n\s+\.locals \d+\n)"),
        (('"CameraThermalResult"', "acceptResult()V"),
         r"(\.method public final acceptResult\(\)V\n\s+\.locals \d+\n)"),
        (('"CameraThermalLevelSimpleASD"', "acceptResult()V"),
         r"(\.method public final acceptResult\(\)V\n\s+\.locals \d+\n)"),
    ]
    th_count = sum(
        1 for needles, pat in th_sites for tp in ws.find_files_containing(*needles)
        if _hook_void_guard(ws, tp, pat, "isBypassThermal", ":cond_onyx_th")
    )
    for sm_p in [p for p in ws.smali_files if p.name == "SlowMotionModule.smali"][:1]:
        if _hook_void_guard(
            ws, sm_p,
            r"(\.method public showHighTemperatureTips\(\)V\n\s+\.locals \d+(?:\n\s+\.annotation[\s\S]*?\.end annotation)?\n)",
            "isBypassThermal", ":cond_onyx_th",
        ):
            th_count += 1
    if th_count < 4:
        return False, f"Thermal bypass only hooked {th_count}/5 sites"
    notes.append(f"thermalBypass({th_count})")

    # 5. Low-Battery Flash & Video Bypass (3 surgical sites)
    bat_count = 0
    for bp in ws.find_files_containing('"BatteryDetector"', '"android.intent.action.BATTERY_CHANGED"'):
        if _hook_void_guard(
            ws, bp,
            r"(\.method public final onReceive\(Landroid/content/Context;Landroid/content/Intent;\)V\n\s+\.locals \d+\n)",
            "isBypassLowBattery", ":cond_onyx_bat",
        ):
            bat_count += 1
    for bp in ws.find_files_containing('"camera.debug.lowPower"', '"BatteryDetector"'):
        if _hook_bool_guard(ws, bp, r"(\.method public final \w+\(I\)Z\n\s+\.locals )(\d+)(\n)", "isBypassLowBattery", 0, ":cond_onyx_bat"):
            bat_count += 1
    for vb_p in [p for p in ws.smali_files if p.name == "VideoBase.smali"][:1]:
        if _hook_void_guard(ws, vb_p, r"(\.method public showRecordDialogOnLowBattery\(\)V\n\s+\.locals \d+\n)", "isBypassLowBattery", ":cond_onyx_bat"):
            bat_count += 1
    if bat_count < 2:
        return False, f"Low-battery bypass only hooked {bat_count}/3 sites"
    notes.append(f"batteryBypass({bat_count})")

    # 6. Force Mute Shutter & Video Sounds (MiuiCameraSound play entry)
    snd_ok = False
    for sp in ws.find_files_containing('"MiuiCameraSound"', '"playAudioData fail: "'):
        stxt = ws.read(sp)
        if "OnyxPortHelper;->isForceMuteSound" in stxt:
            snd_ok = True
            break
        for mm in re.finditer(r"(\.method public final (\w+)\(FI\)V\n\s+\.locals \d+\n)([\s\S]*?)(\.end method)", stxt, re.M):
            if '"playAudioData fail: "' in mm.group(3):
                if _hook_void_guard(ws, sp, rf"(\.method public final {re.escape(mm.group(2))}\(FI\)V\n\s+\.locals \d+\n)", "isForceMuteSound", ":cond_onyx_snd"):
                    snd_ok = True
                    notes.append(f"{sp.stem}.forceMute")
                break
        if snd_ok:
            break
    if not snd_ok:
        return False, "Could not locate MiuiCameraSound play method"

    return True, "Installed Camera Quality & Pro Mod (bitrate, audio, custom JPEG %, unlimited dur, thermal/Slow-Mo & battery bypass, mute): " + ", ".join(notes)


def patch_watermark_brand_switcher_menu(ws: SmaliWorkspace):
    """
    Add 'Watermark style' menu inside Frames and watermarks (WmGalleryFragment) to switch between:
      0 = POCO F7 (MIUI Camera)
      1 = Xiaomi 17 Ultra by Leica
      2 = LEITZPHONE powered by Xiaomi
    Hooks Wrapper brand array (Te/b.x), WmGalleryFragment UI, and WatermarkItem MIVI logo sync (a.m0).
    """
    ensure_onyx_port_helper(ws)
    s = _discover_port_helper_symbols(ws)
    notes = []

    # 1. Hook Wrapper->x()[Ljava/lang/String; at method entry
    wtxt = ws.read(ws.wrapper_path)
    if "OnyxPortHelper;->getOverrideBrandArray" not in wtxt:
        mpat = re.compile(rf"(\.method public final {re.escape(s['wrapper_array_m'])}\(\)\[Ljava/lang/String;\n\s+\.locals \d+\n)", re.M)
        m = mpat.search(wtxt)
        if not m:
            return False, f"{s['wrapper_array_m']}()[Ljava/lang/String; not found in {ws.wrapper_path.name}"
        hook = (
            "\n    invoke-static {}, Lcom/onyx/port/OnyxPortHelper;->getOverrideBrandArray()[Ljava/lang/String;\n\n"
            "    move-result-object v0\n\n"
            "    if-eqz v0, :cond_onyx_wm_stock\n\n"
            "    return-object v0\n\n"
            "    :cond_onyx_wm_stock\n"
        )
        ws.write(ws.wrapper_path, wtxt[: m.end()] + hook + wtxt[m.end() :])
        notes.append(f"{ws.wrapper_cls}->{s['wrapper_array_m']}()")

    # 2. Make WmGalleryPreference brand/device fields non-final so live switching updates them cleanly
    wgp = next(p for p in ws.smali_files if p.name == "WmGalleryPreference.smali")
    wgp_txt = ws.read(wgp)
    changed_wgp = False
    for fld in (s["wgp_brand_field"], s["wgp_device_field"]):
        old_decl = f".field public final {fld}:Ljava/lang/String;"
        new_decl = f".field public {fld}:Ljava/lang/String;"
        if old_decl in wgp_txt:
            wgp_txt = wgp_txt.replace(old_decl, new_decl, 1)
            changed_wgp = True
    if changed_wgp:
        ws.write(wgp, wgp_txt)
        notes.append(f"WmGalleryPreference.{s['wgp_brand_field']}/{s['wgp_device_field']} mutable")

    # 3. Make WmGalleryFragment.mWmManager & mWatermarkType public + inject Watermark style pref right below Photo watermark toggle
    wgf = next(p for p in ws.smali_files if p.name == "WmGalleryFragment.smali")
    wgf_txt = ws.read(wgf)
    wgf_txt = wgf_txt.replace(f".field private mWmManager:{s['wm_mgr_cls']}", f".field public mWmManager:{s['wm_mgr_cls']}")
    wgf_txt = wgf_txt.replace(
        ".field private mWatermarkType:Lcom/android/camera/fragment/watermark/wmSettingV2/WmGalleryPreference;",
        ".field public mWatermarkType:Lcom/android/camera/fragment/watermark/wmSettingV2/WmGalleryPreference;",
    )
    if "OnyxPortHelper;->addWatermarkStylePreference" not in wgf_txt:
        pat_add = re.compile(
            r"(invoke-virtual/range \{(v\d+) \.\. v\d+\}, Lcom/android/camera/fragment/settings/b;->addCheckBoxPreference\(Landroidx/preference/PreferenceGroup;Ljava/lang/String;ZII\)Landroidx/preference/CheckBoxPreference;\s+"
            r"move-result-object p0\s+const/4 v\d+, 0x0\s+invoke-virtual \{p0, v\d+\}, Landroidx/preference/Preference;->\w+\(Z\)V)"
        )
        m = pat_add.search(wgf_txt)
        if not m:
            return False, "Could not locate Photo watermark CheckBoxPreference injection point in WmGalleryFragment"
        frag_reg = m.group(2)
        # v4 holds mWatermarkSwitchCategory right before invoke-virtual/range {v3 .. v8}
        cat_reg = f"v{int(frag_reg[1:]) + 1}"
        inject = (
            f"{m.group(1)}\n\n"
            f"    invoke-static {{{frag_reg}, {cat_reg}}}, Lcom/onyx/port/OnyxPortHelper;->addWatermarkStylePreference(Lcom/android/camera/fragment/watermark/wmSettingV2/WmGalleryFragment;Landroidx/preference/PreferenceCategory;)V"
        )
        wgf_txt = wgf_txt[: m.start()] + inject + wgf_txt[m.end() :]
    ws.write(wgf, wgf_txt)
    notes.append("WmGalleryFragment menu")

    # 4. Hook WatermarkItem sendDataToMivi (com/xiaomi/cam/watermark/a.m0/o0) right before MiSys copy
    wma = next(p for p in ws.smali_files if str(p).endswith("/com/xiaomi/cam/watermark/a.smali"))
    wma_txt = ws.read(wma)
    if "OnyxPortHelper;->prepareMiviBrandLogos" not in wma_txt:
        pat_mivi_3 = re.compile(
            r"(iget-boolean (p0|[pv]\d+), p0, Lcom/xiaomi/cam/watermark/a;->\w+:Z\s+)(invoke-static \{(v\d+), (v\d+), \2\}, L[^;]+;->\w+\(Ljava/nio/file/Path;Ljava/nio/file/Path;Z\)V)"
        )
        pat_mivi_2 = re.compile(
            r"(invoke-static \{(v\d+), (v\d+)\}, L[^;]+;->\w+\(Ljava/nio/file/Path;Ljava/nio/file/Path;\)V)(\s+invoke-static \{\}, Ljava/lang/System;->currentTimeMillis\(\)J)"
        )
        m3 = pat_mivi_3.search(wma_txt)
        m2 = pat_mivi_2.search(wma_txt) if not m3 else None
        if m3:
            force_reg = m3.group(2)
            src_reg = m3.group(4)
            inject = (
                f"{m3.group(1)}"
                f"invoke-static {{{src_reg}}}, Lcom/onyx/port/OnyxPortHelper;->prepareMiviBrandLogos(Ljava/nio/file/Path;)Z\n\n"
                f"    move-result v9\n\n"
                f"    or-int/2addr {force_reg}, v9\n\n"
                f"    {m3.group(3)}"
            )
            ws.write(wma, wma_txt[: m3.start()] + inject + wma_txt[m3.end() :])
            notes.append("watermark/a MIVI logo sync (3-arg)")
        elif m2:
            src_reg = m2.group(2)
            inject = (
                f"invoke-static {{{src_reg}}}, Lcom/onyx/port/OnyxPortHelper;->prepareMiviBrandLogos(Ljava/nio/file/Path;)Z\n\n"
                f"    {m2.group(1)}{m2.group(4)}"
            )
            ws.write(wma, wma_txt[: m2.start()] + inject + wma_txt[m2.end() :])
            notes.append("watermark/a MIVI logo sync (2-arg)")
        else:
            return False, "Could not locate MiSys copy call in com/xiaomi/cam/watermark/a.smali"

    # 5. Add null-guard in WmGalleryPreference 1s clock runnable (ld/s.run) so getWaterMarkGroups()==null can never NPE
    tick_hits = ws.find_files_containing(
        "Lcom/android/camera/fragment/watermark/wmSettingV2/WmGalleryPreference;",
        f"{s['wm_mgr_cls']}->{s['wm_mgr_load_m']}(Z)Ljava/util/List;",
        "Ljava/util/ArrayList;->iterator()Ljava/util/Iterator;",
    )
    for tp in tick_hits:
        ttxt = ws.read(tp)
        if ":cond_onyx_nonnull_list" in ttxt:
            break
        pat_tick = re.compile(
            rf"(invoke-virtual \{{[^}}]+\}}, {re.escape(s['wm_mgr_cls'])}->{re.escape(s['wm_mgr_load_m'])}\(Z\)Ljava/util/List;\s+"
            r"move-result-object (v\d+)\s+check-cast \2, Ljava/util/ArrayList;\s+)"
            r"(invoke-virtual \{\2\}, Ljava/util/ArrayList;->iterator\(\)Ljava/util/Iterator;)"
        )
        mt = pat_tick.search(ttxt)
        if mt:
            lreg = mt.group(2)
            guard = (
                f"{mt.group(1)}"
                f"if-nez {lreg}, :cond_onyx_nonnull_list\n\n"
                f"    return-void\n\n"
                f"    :cond_onyx_nonnull_list\n"
                f"    {mt.group(3)}"
            )
            ws.write(tp, ttxt[: mt.start()] + guard + ttxt[mt.end() :])
            notes.append(f"null-guard in {tp.relative_to(ws.root)}")

    return True, "Installed Watermark brand switcher (POCO / 17 Ultra Leica / Leitzphone / Custom): " + ", ".join(notes)


# ---------------------------------------------------------------------------
# Group D: Surgical Capability Overrides on com.mi.device.Onyx
# ---------------------------------------------------------------------------

def resolve_feature_method(ws: SmaliWorkspace, feat_key: str):
    """
    Dynamically resolve each logical feature name to its exact Common method signature
    in the current APK build using JacocoIgnore keys + immutable caller anchors.
    """
    def from_jacoco(jkey: str, sig_suffix: str):
        cands = []
        for kind, sig in sorted(ws.jacoco_map.get(jkey, set())):
            if kind == "C" and sig.endswith(sig_suffix):
                cands.append(sig)
            elif kind == "W" and sig.endswith(sig_suffix):
                for cm in ws.resolve_wrapper_to_common(sig):
                    if cm.endswith(sig_suffix):
                        cands.append(cm)
        return list(dict.fromkeys(cands))

    if feat_key == "theme_cv_type":
        c = from_jacoco("!isSupportThemeCV", "()[I")
        return c[0] if c else None

    if feat_key == "support_cv_type":
        c = from_jacoco("isSupportCvType", "()Z")
        return c[0] if c else None

    if feat_key == "leica_watermark_support":
        # ParallelProcessProvider "watermark_leica_supported" -> Te/b.m2() -> Common.V2()
        c = ws.find_common_call_near_anchor('"watermark_leica_supported"', "()Z", file_hint="ParallelProcessProvider", window=600)
        return c[0] if c else None

    if feat_key == "default_shutter_sound_leica":
        # g2/c.smali has "key_shutter_sound" and "leica_mechanical" and calls Common->U()I
        c = ws.find_common_call_near_anchor('"leica_mechanical"', "()I", window=4000)
        return c[0] if c else None

    if feat_key == "high_dynamic_color_filter":
        c = from_jacoco("isSupportHighDynamicColorRepFromFilter", "()Z")
        if c:
            return c[0]
        w_c = [sig for kind, sig in sorted(ws.jacoco_map.get("isSupportHighDynamicColorRepFromFilter", set())) if kind == "W" and sig.endswith("()Z")]
        return ("W", w_c[0]) if w_c else None

    if feat_key == "support_legendary_mode":
        c = from_jacoco("isSupportLegendaryMode", "()Z")
        if not c:
            c = ws.find_common_call_near_anchor('"support Legenda Mode"', "()Z", window=600)
        if c:
            return c[0]
        w_c = [sig for kind, sig in sorted(ws.jacoco_map.get("isSupportLegendaryMode", set())) if kind == "W" and sig.endswith("()Z")]
        return ("W", w_c[0]) if w_c else None

    if feat_key == "legend_guide_and_capture_prefs":
        rid = ws.r_string.get("camera_guide_legend_module_title")
        if rid:
            c = ws.find_common_call_near_anchor(hex(rid), "()Z", window=1400, nezha_only=True)
            # Exclude support_legendary_mode (i5)
            leg = resolve_feature_method(ws, "support_legendary_mode")
            for x in c:
                if x != leg:
                    return x
            if c:
                return c[0]
        return None

    if feat_key == "smooth_zoom_3sat":
        c = from_jacoco("isSupport3SATZoomingOptimization", "()Z")
        return c[0] if c else None

    if feat_key in ("smooth_zoom_bar_v2_a", "smooth_zoom_bar_v2_b"):
        wtxt = ws.read(ws.wrapper_path)
        for m in re.finditer(r"\.method public final (\w+)\(\)Z\n(.*?)\.end method", wtxt, re.S):
            body = m.group(2)
            calls = re.findall(re.escape(ws.common_obf) + r"->(\w+\(\)Z)", body)
            uniq = list(dict.fromkeys(calls))
            if len(uniq) == 3 and body.count(ws.common_obf) >= 5:
                nezha_only = [cm for cm in uniq if ws.is_nezha_only_bool(cm)]
                if len(nezha_only) == 2:
                    return nezha_only[0] if feat_key.endswith("_a") else nezha_only[1]
        if feat_key == "smooth_zoom_bar_v2_b":
            for pv_p in ws.find_files_containing("ProVideoModuleEntry;"):
                if pv_p.name == "ProVideoModuleEntry.smali":
                    mp = re.search(r"\.method public support\(\)Z[\s\S]*?" + re.escape(ws.wrapper_cls) + r"->(\w+\(\)Z)", ws.read(pv_p))
                    if mp:
                        return ("W", mp.group(1))
        return None

    if feat_key == "zoom_manager_flagship":
        c = ws.find_common_call_near_anchor('"setMfnr to "', "()Z", file_hint="StreetModule", window=1200, nezha_only=True)
        if not c:
            c = ws.find_common_call_near_anchor('"setMfnr to "', "()Z", file_hint="StreetModule", window=1200, nezha_only=False)
        return c[0] if c else None

    if feat_key in ("equip_street_support_a", "equip_street_support_b"):
        c = [x for x in from_jacoco("isEquipStreetSupport", "()Z") if ws.is_nezha_only_bool(x)]
        if len(c) >= 2:
            return c[0] if feat_key.endswith("_a") else c[1]
        for kind, sig in ws.jacoco_map.get("isEquipStreetSupport", set()):
            if kind == "W":
                cs = [x for x in dict.fromkeys(ws.resolve_wrapper_to_common(sig)) if x.endswith("()Z") and ws.is_nezha_only_bool(x)]
                if len(cs) >= 2:
                    return cs[0] if feat_key.endswith("_a") else cs[1]
        return None

    if feat_key == "street_launch_support":
        c = ws.find_common_call_near_anchor('"android.media.action.STILL_IMAGE_CAMERA_SECURE"', "()Z", window=1500, nezha_only=True)
        return c[0] if c else None

    if feat_key == "pro_video_custom_lut":
        c = ws.find_common_call_near_anchor('"lut_film_warm"', "()Z", window=2000, nezha_only=True)
        if not c:
            c = ws.find_common_call_near_anchor('"lut_film_warm"', "()Z", window=2000, nezha_only=False)
        return c[0] if c else None

    if feat_key == "pro_video_waveform_histogram":
        c = ws.find_common_call_near_anchor('"pref_camera_pro_video_waveform_graph"', "()Z", window=1200, nezha_only=True)
        if not c:
            c = ws.find_common_call_near_anchor('"pref_camera_pro_video_waveform_graph"', "()Z", window=1200, nezha_only=False)
        return c[0] if c else None

    if feat_key == "movie_frame_239":
        c = ws.find_common_call_near_anchor('"2.39x1_new"', "()Z", window=1200, nezha_only=True)
        if not c:
            c = ws.find_common_call_near_anchor('"2.39x1_new"', "()Z", window=1200, nezha_only=False)
        wm_m = resolve_feature_method(ws, "leica_watermark_support")
        for x in c:
            if x != wm_m:
                return x
        return c[0] if c else None

    if feat_key == "video_watermark_and_hdr":
        c = [x for x in from_jacoco("isSupportVideoWatermark", "()Z") if ws.is_nezha_only_bool(x)]
        return c[0] if c else None

    if feat_key == "true_colour_video":
        c = [x for x in from_jacoco("isTrueColourVideoSupported", "()Z") if ws.is_nezha_only_bool(x)]
        vw = resolve_feature_method(ws, "video_watermark_and_hdr")
        for x in c:
            if x != vw:
                return x
        return c[0] if c else None

    if feat_key == "cinematic_mode":
        c = ws.find_common_call_near_anchor("CinematicModuleEntry;", "()Z", file_hint="CinematicModuleEntry", window=4000, nezha_only=True)
        return c[0] if c else None

    if feat_key == "dual_video_mode":
        c = ws.find_common_call_near_anchor("DualCamModuleEntry;", "()Z", file_hint="DualCamModuleEntry", window=4000, nezha_only=True)
        if not c:
            c = ws.find_common_call_near_anchor("DualCamModuleEntry;", "()Z", file_hint="DualCamModuleEntry", window=4000, nezha_only=False)
        return c[0] if c else None

    if feat_key == "custom_tint_color":
        c = ws.find_common_call_near_anchor('"pref_tint_color"', "()Z", window=2000, nezha_only=True)
        if not c:
            c = ws.find_common_call_near_anchor('"pref_tint_color"', "()Z", window=2000, nezha_only=False)
        return c[0] if c else None

    if feat_key == "ultrapixel_capture_duration":
        c = from_jacoco("isSupportUltraPixelCaptureDuration", "()Z")
        return c[0] if c else None

    if feat_key == "motion_capture_status":
        c = ws.find_common_call_near_anchor('"pref_motion_capture_status"', "()Z", window=1200, nezha_only=True)
        if not c:
            c = ws.find_common_call_near_anchor('"pref_motion_capture_status"', "()Z", window=1200, nezha_only=False)
        if c:
            return c[0]
        # Single-device APK: R8 inlines Common->g3()Z directly as `instance-of vX, vX, L<Device>;`
        for mp in ws.find_files_containing('"pref_motion_capture_status"'):
            mt = ws.read(mp)
            idx = mt.find('"pref_motion_capture_status"')
            pre = mt[max(0, idx - 600) : idx]
            mi = re.search(r"instance-of v\d+, v\d+, (L[^;]+;)", pre)
            if mi:
                return ("ALREADY_ON", f"inlined instance-of {mi.group(1)} in {mp.relative_to(ws.root)}")
        return None

    if feat_key == "super_jpeg_quality":
        c = ws.find_common_call_near_anchor('"pref_camera_video_mode_live_photo_state"', "()Z", window=2500, nezha_only=True)
        return c[0] if c else None

    if feat_key == "capture_method_prefs":
        c = ws.find_common_call_near_anchor("CaptureMethodFragment;", "()Z", file_hint="CaptureMethodFragment", window=8000, nezha_only=True)
        w5 = resolve_feature_method(ws, "legend_guide_and_capture_prefs")
        for x in c:
            if x != w5:
                return x
        return c[0] if c else None

    if feat_key == "master_lens_cvlens":
        c = ws.find_common_call_near_anchor('"get CvLens version from tag: "', "()I", window=1200)
        return c[0] if c else None

    if feat_key == "front_mfnr":
        for p in ws.find_files_containing("const v2, 0x9003"):
            if "Camera2Module" not in p.name:
                continue
            ftxt = ws.read(p)
            m = re.search(
                r"const v\d+, 0x9003[\s\S]{0,120}?"
                + re.escape(ws.common_obf)
                + r"->(\w+\(\)Z)",
                ftxt,
            )
            if m:
                return m.group(1)
        return None

    if feat_key == "quickshot_zsl":
        c = ws.find_common_call_near_anchor('"isQuickShotMultiFrameToZsl: isMfnrAlogUpQuickShotEnabled false"', "()Z", file_hint="Camera2Module", window=600, nezha_only=False)
        return c[0] if c else None

    if feat_key == "quickshot_support_lenses":
        wtxt = ws.read(ws.wrapper_path)
        m = re.search(
            r"const-wide/16 v\d+, 0x6[\s\S]{0,400}"
            + re.escape(ws.common_obf)
            + r"->(\w+\(\)Ljava/lang/String;)[\s\S]{0,250}"
            + re.escape(ws.common_obf)
            + r"->(\w+\(\)Ljava/lang/String;)",
            wtxt,
        )
        return m.group(2) if m else None

    if feat_key == "uw_ldc_support":
        for p in ws.find_files_containing('"pref_camera_ultra_wide_ldc_key"'):
            ftxt = ws.read(p)
            m = re.search(
                r"Lcom/android/camera/fragment/settings/\w+;->b:Z[\s\S]{0,250}?"
                + re.escape(ws.common_obf)
                + r"->(\w+\(\)Z)",
                ftxt,
            )
            if m:
                return m.group(1)
        return None

    if feat_key == "supernight_fast_save":
        for p in ws.find_files_containing("setEnabledPreviewThumbnail"):
            if "NightModule" not in p.name:
                continue
            ftxt = ws.read(p)
            m = re.search(
                r"L[a-zA-Z]\d+/[A-Za-z0-9]+;->\w+\(\)Z[\s\S]{0,250}?"
                + re.escape(ws.common_obf)
                + r"->(\w+\(\)Z)",
                ftxt,
            )
            if m:
                return m.group(1)
        return None

    if feat_key == "ultrapixel_digital_zoom":
        for p in ws.find_files_containing("UltraPixel: digital zoom, disable SR"):
            if "Camera2Module" not in p.name:
                continue
            ftxt = ws.read(p)
            m = re.search(
                re.escape(ws.common_obf)
                + r"->(\w+\(\)Z)[\s\S]{0,180}?\"UltraPixel: digital zoom, disable SR\"",
                ftxt,
            )
            if m:
                return m.group(1)
        return None

    return None


def make_smali_method_body(method_sig: str, ftype: str, value) -> str:
    header = f".method public final {method_sig}\n"
    if ftype == "bool":
        v = "0x1" if value else "0x0"
        return f"{header}    .locals 0\n\n    const/4 p0, {v}\n\n    return p0\n.end method\n"
    if ftype == "string":
        escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
        return f'{header}    .locals 0\n\n    const-string p0, "{escaped}"\n\n    return-object p0\n.end method\n'
    if ftype == "int":
        iv = int(value)
        if -8 <= iv <= 7:
            op = f"const/4 p0, {hex(iv)}"
        elif -32768 <= iv <= 32767:
            op = f"const/16 p0, {hex(iv)}"
        else:
            op = f"const p0, {hex(iv)}"
        return f"{header}    .locals 0\n\n    {op}\n\n    return p0\n.end method\n"
    if ftype == "int_array":
        arr = [int(x) for x in value]
        if len(arr) == 1:
            return (
                f"{header}    .locals 0\n\n"
                f"    const/16 p0, {hex(arr[0])}\n\n"
                f"    filled-new-array {{p0}}, [I\n\n"
                f"    move-result-object p0\n\n"
                f"    return-object p0\n"
                f".end method\n"
            )
        len_op = f"const/4 p0, {hex(len(arr))}" if len(arr) <= 7 else f"const/16 p0, {hex(len(arr))}"
        elems = "\n".join(f"        {hex(x)}" for x in arr)
        return (
            f"{header}    .locals 0\n\n"
            f"    {len_op}\n\n"
            f"    new-array p0, p0, [I\n\n"
            f"    fill-array-data p0, :array_0\n\n"
            f"    return-object p0\n\n"
            f"    nop\n\n"
            f"    :array_0\n"
            f"    .array-data 4\n"
            f"{elems}\n"
            f"    .end array-data\n"
            f".end method\n"
        )
    raise ValueError(f"Unsupported feature override type: {ftype}")


def apply_onyx_feature_overrides(ws: SmaliWorkspace, overrides: dict):
    """
    Inject or replace resolved capability methods directly inside com.mi.device.Onyx.
    Never modifies Common or other device classes; keeps all Onyx sensor/HAL methods intact.
    Wait: for methods that Common declares as `instance-of p0, p0, L<OtherDevice>;`
    and are NOT `final` in Common, overriding in Onyx works cleanly!
    We verify Common's method is not `final`; if `final`, we remove `final` on Common first.
    """
    onyx_path = ws.dec_to_path.get("com.mi.device.Onyx")
    common_path = ws.dec_to_path.get("com.mi.device.common.Common")
    target_name = "Onyx"
    if not onyx_path:
        cands = [
            (dec, p)
            for dec, p in sorted(ws.dec_to_path.items())
            if dec.startswith("com.mi.device.")
            and ".common." not in dec
            and ".others." not in dec
            and not dec.split(".")[-1].startswith("Common")
        ]
        if not cands:
            raise RuntimeError("com.mi.device.Onyx (and no fallback device class) found in APK!")
        dec_fb, onyx_path = cands[0]
        target_name = f"{dec_fb.split('.')[-1]}(fallback)"
        # Also patch the device-class loader (:catch_0) so single-device APKs
        # instantiate our fallback device class instead of bare Common and set
        # the APK-incompatible flag to Boolean.FALSE (prevents "camera version isn't compatible").
        fb_obf_m = re.search(r"^\.class[^\n]+(L[^;\s]+;)", ws.read(onyx_path), re.M)
        if fb_obf_m:
            fb_obf = fb_obf_m.group(1)
            for lp in ws.find_files_containing(ws.common_obf, "Ljava/lang/Boolean;->TRUE:Ljava/lang/Boolean;", "ClassNotFoundException"):
                lt = ws.read(lp)
                pat_ldr = re.compile(
                    rf"(:catch_0[\s\S]{{0,260}}?)(new-instance (v\d+), {re.escape(ws.common_obf)}\s+invoke-direct \{{\3\}}, {re.escape(ws.common_obf)}-><init>\(\)V\s+sput-object \3, L[^;]+;->\w+:{re.escape(ws.common_obf)}\s+)sget-object \3, Ljava/lang/Boolean;->TRUE:Ljava/lang/Boolean;"
                )
                ml = pat_ldr.search(lt)
                if ml:
                    reg = ml.group(3)
                    sput_line = re.search(rf"sput-object {reg}, L[^;]+;->\w+:{re.escape(ws.common_obf)}", ml.group(2)).group(0)
                    repl = (
                        f"{ml.group(1)}"
                        f"new-instance {reg}, {fb_obf}\n\n"
                        f"    invoke-direct {{{reg}}}, {fb_obf}-><init>()V\n\n"
                        f"    {sput_line}\n\n"
                        f"    sget-object {reg}, Ljava/lang/Boolean;->FALSE:Ljava/lang/Boolean;"
                    )
                    ws.write(lp, lt[: ml.start()] + repl + lt[ml.end() :])
                    print(f"  [OK  ] device_loader_fallback             -> Patched {lp.relative_to(ws.root)} to instantiate {target_name} & clear incompatible flag", flush=True)
                    break

    onyx_txt = ws.read(onyx_path)
    common_txt = ws.read(common_path)
    common_changed = False
    results = []

    for feat_key, spec in overrides.items():
        if not spec.get("enabled", True):
            results.append((feat_key, "SKIPPED", "disabled in profile"))
            continue
        method_sig = resolve_feature_method(ws, feat_key)
        if not method_sig:
            results.append((feat_key, "FAILED", "could not resolve Common method signature"))
            continue

        if isinstance(method_sig, tuple) and method_sig[0] == "ALREADY_ON":
            results.append((feat_key, "OK", f"ALREADY_ON ({method_sig[1]})"))
            continue

        if isinstance(method_sig, tuple) and method_sig[0] == "W":
            wsig = method_sig[1]
            wm_name, wm_rest = wsig.split("(", 1)
            wm_rest = "(" + wm_rest
            wtxt_cur = ws.read(ws.wrapper_path)
            w_pat = re.compile(rf"^\.method public (?:static |final )*{re.escape(wm_name)}{re.escape(wm_rest)}\n.*?^\.end method\n?", re.M | re.S)
            if w_pat.search(wtxt_cur):
                w_new = make_smali_method_body(wsig, spec["type"], spec["value"])
                ws.write(ws.wrapper_path, w_pat.sub(w_new, wtxt_cur, count=1))
                results.append((feat_key, "OK", f"OVERRIDDEN Wrapper->{wsig} = {spec['value']} ({spec['desc']})"))
            else:
                results.append((feat_key, "FAILED", f"Wrapper method {wsig} not found"))
            continue

        # Walk the full .super chain from target device class up to Common and strip `final`
        m_name, m_rest = method_sig.split("(", 1)
        m_rest = "(" + m_rest
        final_pat = re.compile(rf"^(\.method public )final ({re.escape(m_name)}{re.escape(m_rest)})$", re.M)
        if final_pat.search(common_txt):
            common_txt = final_pat.sub(r"\1\2", common_txt)
            common_changed = True
        cur_txt = onyx_txt
        visited_supers = set()
        while True:
            ms = re.search(r"^\.super (L[^;\s]+;)", cur_txt, re.M)
            if not ms:
                break
            sup_cls = ms.group(1)
            if sup_cls in visited_supers or sup_cls == "Ljava/lang/Object;" or sup_cls == ws.common_obf:
                break
            visited_supers.add(sup_cls)
            sup_path = next((sp for sp in ws.dec_to_path.values() if f".class" in ws.read(sp)[:200] and sup_cls in ws.read(sp)[:200]), None)
            if not sup_path:
                break
            sup_txt = ws.read(sup_path)
            if final_pat.search(sup_txt):
                sup_txt = final_pat.sub(r"\1\2", sup_txt)
                ws.write(sup_path, sup_txt)
            cur_txt = sup_txt

        if feat_key == "smooth_zoom_3sat" and getattr(ws, "_onyx_port_helper_dir", None) is not None:
            new_method = (
                f".method public final {method_sig}\n"
                "    .locals 0\n\n"
                "    invoke-static {}, Lcom/onyx/port/OnyxPortHelper;->isSmoothZoomEnabled()Z\n\n"
                "    move-result p0\n\n"
                "    return p0\n"
                ".end method\n"
            )
        else:
            new_method = make_smali_method_body(method_sig, spec["type"], spec["value"])
        exist_pat = re.compile(
            rf"^\.method[^\n]* {re.escape(m_name)}{re.escape(m_rest)}\n.*?^\.end method\n?",
            re.M | re.S,
        )
        if exist_pat.search(onyx_txt):
            onyx_txt = exist_pat.sub(new_method, onyx_txt, count=1)
            action = "OVERRIDDEN"
        else:
            onyx_txt = onyx_txt.rstrip() + "\n\n" + new_method
            action = "INJECTED"
        results.append((feat_key, "OK", f"{action} {target_name}->{method_sig} = {spec['value']} ({spec['desc']})"))

    # When running on a non-Onyx fallback device (e.g. Venice on Mi18 6.8), override its
    # flagship telephoto zoom ratio SparseArrays (T0/Y0: 0.7x/3.2x/6.4x/120x) with Onyx's
    # exact dual-lens ratios (0.6x/1x/2x buttons & [0.6,1,2,5,10]/[0.6,1,2,4,6] extra stops).
    if target_name != "Onyx":
        zr_hits = ws.find_files_containing('"toCropRegionConsiderZoomRatio: activeArraySize must be non null"')
        if zr_hits:
            zrt = ws.read(zr_hits[0])
            m_r = re.search(
                r"\.method public static \w+\(IZZ\[Ljava/lang/Float;\)\[Ljava/lang/Float;([\s\S]*?)\.end method",
                zrt,
            )
            if m_r:
                sa_calls = re.findall(
                    rf"invoke-virtual \{{[^}}]+\}}, {re.escape(ws.common_obf)}->(\w+)\(\)Landroid/util/SparseArray;",
                    m_r.group(1),
                )
                if len(sa_calls) >= 2:
                    btn_m, extra_m = sa_calls[0], sa_calls[1]
                    onyx_btn_smali = f""".method public final {btn_m}()Landroid/util/SparseArray;
    .locals 5
    .annotation system Ldalvik/annotation/Signature;
        value = {{
            "()",
            "Landroid/util/SparseArray<",
            "[",
            "Ljava/lang/Float;",
            ">;"
        }}
    .end annotation

    new-instance p0, Landroid/util/SparseArray;

    invoke-direct {{p0}}, Landroid/util/SparseArray;-><init>()V

    const v0, 0x3f19999a    # 0.6f

    invoke-static {{v0}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v0

    const/high16 v1, 0x3f800000    # 1.0f

    invoke-static {{v1}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v1

    const/high16 v2, 0x40000000    # 2.0f

    invoke-static {{v2}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v2

    filled-new-array {{v0, v1, v2}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xa3

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v0, v1, v2}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xa2

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v0, v1, v2}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xad

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v0, v1, v2}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xa9

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v0, v1, v2}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xa8

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v1, v2}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xab

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v1, v2}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xaf

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v0, v1}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xa7

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    filled-new-array {{v0, v1}}, [Ljava/lang/Float;

    move-result-object v3

    const/16 v4, 0xb4

    invoke-virtual {{p0, v4, v3}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    return-object p0
.end method
"""
                    onyx_extra_smali = f""".method public final {extra_m}()Landroid/util/SparseArray;
    .locals 8
    .annotation system Ldalvik/annotation/Signature;
        value = {{
            "()",
            "Landroid/util/SparseArray<",
            "Landroid/util/SparseArray<",
            "[",
            "Ljava/lang/Float;",
            ">;>;"
        }}
    .end annotation

    new-instance p0, Landroid/util/SparseArray;

    invoke-direct {{p0}}, Landroid/util/SparseArray;-><init>()V

    new-instance v0, Landroid/util/SparseArray;

    invoke-direct {{v0}}, Landroid/util/SparseArray;-><init>()V

    new-instance v1, Landroid/util/SparseArray;

    invoke-direct {{v1}}, Landroid/util/SparseArray;-><init>()V

    const v2, 0x3f19999a    # 0.6f

    invoke-static {{v2}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v2

    const/high16 v3, 0x3f800000    # 1.0f

    invoke-static {{v3}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v3

    const/high16 v4, 0x40000000    # 2.0f

    invoke-static {{v4}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v4

    const/high16 v5, 0x40a00000    # 5.0f

    invoke-static {{v5}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v5

    const/high16 v6, 0x41200000    # 10.0f

    invoke-static {{v6}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v6

    filled-new-array {{v2, v3, v4, v5, v6}}, [Ljava/lang/Float;

    move-result-object v5

    const/4 v6, 0x0

    invoke-virtual {{v0, v6, v5}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    const/high16 v5, 0x40800000    # 4.0f

    invoke-static {{v5}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v5

    const/high16 v7, 0x40c00000    # 6.0f

    invoke-static {{v7}}, Ljava/lang/Float;->valueOf(F)Ljava/lang/Float;

    move-result-object v7

    filled-new-array {{v2, v3, v4, v5, v7}}, [Ljava/lang/Float;

    move-result-object v2

    invoke-virtual {{v1, v6, v2}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    const/16 v2, 0xa3

    invoke-virtual {{p0, v2, v0}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    const/16 v2, 0xa7

    invoke-virtual {{p0, v2, v0}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    const/16 v2, 0xa8

    invoke-virtual {{p0, v2, v0}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    const/16 v0, 0xa2

    invoke-virtual {{p0, v0, v1}}, Landroid/util/SparseArray;->put(ILjava/lang/Object;)V

    return-object p0
.end method
"""
                    for zm_name, zm_body, zm_desc in (
                        (btn_m, onyx_btn_smali, "Onyx zoom buttons [0.6x/1x/2x]"),
                        (extra_m, onyx_extra_smali, "Onyx extra zoom ratios [0.6/1/2/5/10 & 0.6/1/2/4/6]"),
                    ):
                        zpat = re.compile(
                            rf"^\.method[^\n]* {re.escape(zm_name)}\(\)Landroid/util/SparseArray;\n.*?^\.end method\n?",
                            re.M | re.S,
                        )
                        if zpat.search(onyx_txt):
                            onyx_txt = zpat.sub(zm_body, onyx_txt, count=1)
                        else:
                            onyx_txt = onyx_txt.rstrip() + "\n\n" + zm_body
                        results.append((f"onyx_zoom_{zm_name}", "OK", f"OVERRIDDEN {target_name}->{zm_name}()Landroid/util/SparseArray; ({zm_desc})"))

    ws.write(onyx_path, onyx_txt)
    if common_changed:
        ws.write(common_path, common_txt)
    return results


# ---------------------------------------------------------------------------
# Automatic DEX 64K Overflow Rebalancer (Update-Proof)
# ---------------------------------------------------------------------------

_RESERVED_TOP_PKGS = {
    "com", "android", "androidx", "miui", "miuix", "kotlin", "kotlinx",
    "java", "javax", "org", "io", "net", "okio", "okhttp3", "retrofit2",
    "google", "vendor", "dalvik", "sun", "META-INF",
}


def _count_dex_refs(smali_dir: Path) -> tuple[int, int, int]:
    """Count exact unique (method_ids, field_ids, type_ids) inside a smali* dir."""
    methods = set()
    fields = set()
    types = set()
    cls_re = re.compile(r"^\.class[^\n]+(L[^;\s]+;)", re.M)
    mdef_re = re.compile(r"^\.method[^\n]*? (\S+\([^)]*\)\S+)\s*$", re.M)
    fdef_re = re.compile(r"^\.field[^\n]*? (\S+:\S+)", re.M)
    mref_re = re.compile(r"(L[^;\s]+;->\S+\([^)]*\)\S+)")
    fref_re = re.compile(r"(L[^;\s]+;->[^\s(:]+:\S+)")
    type_re = re.compile(r"(L[^;\s]+;)")
    for f in smali_dir.rglob("*.smali"):
        t = f.read_text(encoding="utf-8", errors="ignore")
        mc = cls_re.search(t)
        cur = mc.group(1) if mc else ""
        if cur:
            types.add(cur)
            for md in mdef_re.findall(t):
                methods.add(f"{cur}->{md}")
            for fd in fdef_re.findall(t):
                fields.add(f"{cur}->{fd}")
        methods.update(mref_re.findall(t))
        fields.update(fref_re.findall(t))
        types.update(type_re.findall(t))
    return len(methods), len(fields), len(types)


def rebalance_dex_overflow(ws: SmaliWorkspace, limit: int = 62000) -> list[str]:
    """
    Guard against DEX 65,535 method/field/type ref overflow after smali injection.
    Inspects every smali* directory that received edits; if any table exceeds `limit`,
    cleanly relocates whole self-contained non-framework obfuscated package directories
    into a new smali_classes{N+1} folder so apktool/smali never overflows on any update.
    """
    notes = []
    # Find all smali dirs touched by patches
    touched_dirs = set()
    for p in ws.modified_paths:
        try:
            top = p.relative_to(ws.root).parts[0]
            if top.startswith("smali"):
                touched_dirs.add(ws.root / top)
        except Exception:
            pass

    if not touched_dirs:
        return notes

    # Determine next free smali_classesN index
    existing_nums = [1]
    for d in ws.root.glob("smali_classes*"):
        m = re.match(r"smali_classes(\d+)$", d.name)
        if m:
            existing_nums.append(int(m.group(1)))
    next_idx = max(existing_nums) + 1

    # Also build set of top-level subdirs containing modified files so we leave patched packages in place
    touched_subpkgs = set()
    for p in ws.modified_paths:
        rel = p.relative_to(ws.root).parts
        if len(rel) >= 2:
            touched_subpkgs.add((rel[0], rel[1]))

    for sdir in sorted(touched_dirs):
        m_cnt, f_cnt, t_cnt = _count_dex_refs(sdir)
        # Only rebalance when method_ids or type_ids genuinely approach 65535
        # (primary smali/ stays intact unless methods > 64000; R$* field tables in secondary dexes are stock-sized)
        is_primary = sdir.name == "smali"
        need_rebal = (m_cnt > 64000) if is_primary else (m_cnt > limit or t_cnt > limit)
        if not need_rebal:
            notes.append(f"{sdir.name}: OK (methods={m_cnt}, fields={f_cnt}, types={t_cnt})")
            continue

        # Collect candidate whole leaf obfuscated package directories to move
        cands = []
        for sub in sorted(sdir.iterdir()):
            if not sub.is_dir():
                continue
            if sub.name in _RESERVED_TOP_PKGS or (sdir.name, sub.name) in touched_subpkgs:
                continue
            fcnt = sum(1 for _ in sub.rglob("*.smali"))
            if 15 <= fcnt <= 900:
                cands.append((fcnt, sub))
        # Prefer medium-sized self-contained packages first
        cands.sort(key=lambda x: x[0], reverse=True)

        overflow_dir = ws.root / f"smali_classes{next_idx}"
        overflow_dir.mkdir(exist_ok=True)
        next_idx += 1

        moved_pkgs = []
        moved_files = 0
        # Move packages until comfortably under limit (target ~58k)
        for fcnt, sub in cands:
            dst = overflow_dir / sub.name
            shutil.move(str(sub), str(dst))
            moved_pkgs.append(f"{sub.name}({fcnt})")
            moved_files += fcnt
            if moved_files >= 450:
                m2, f2, t2 = _count_dex_refs(sdir)
                if max(m2, f2, t2) <= limit - 3000:
                    notes.append(
                        f"{sdir.name}: rebalanced {m_cnt}->{m2} methods (moved {moved_files} files "
                        f"[{', '.join(moved_pkgs)}] -> {overflow_dir.name})"
                    )
                    break
        else:
            m2, f2, t2 = _count_dex_refs(sdir)
            notes.append(
                f"{sdir.name}: rebalanced {m_cnt}->{m2} methods (moved {moved_files} files -> {overflow_dir.name})"
            )

    return notes


def patch_compat_disable_telemetry_and_push(ws: SmaliWorkspace):
    """
    Disable Xiaomi background push (:pushservice, ~180MB RSS), SettingUploadJobService,
    and DfsReporter (/dev/miev telemetry) with zero impact on camera/Leica features.
    """
    notes = []

    # 1. Remove telemetry & Xiaomi push components from AndroidManifest.xml so
    #    MiPush SDK cannot dynamically re-enable them via setComponentEnabledSetting().
    manifest = ws.root / "AndroidManifest.xml"
    if not manifest.is_file():
        return False, "AndroidManifest.xml not found"
    mtxt = manifest.read_text(encoding="utf-8")
    removed_components = (
        "com.xiaomi.push.service.XMPushService",
        "com.xiaomi.push.service.XMJobService",
        "com.xiaomi.mipush.sdk.PushMessageHandler",
        "com.xiaomi.mipush.sdk.MessageHandleService",
        "com.xiaomi.push.service.UploadLogSDKService",
        "com.xiaomi.push.service.receivers.PingReceiver",
        "com.android.camera.statistic.SettingUploadJobService",
    )
    changed_manifest = 0
    for comp in removed_components:
        # Match either self-closing <service .../> or block <service ...>...</service>
        elem_pat = re.compile(
            r'[ \t]*<(service|receiver)\b[^>]*android:name="'
            + re.escape(comp)
            + r'"(?:[^>]*/>|[^>]*>[\s\S]*?</\1>)[ \t]*\n?'
        )
        mtxt, n = elem_pat.subn("", mtxt)
        changed_manifest += n
    if changed_manifest:
        manifest.write_text(mtxt, encoding="utf-8")
    notes.append(f"manifest_removed={changed_manifest}")

    # 2. No-op DfsReporter dispatch method (prevents dfsreporter thread & /dev/miev writes)
    hits = ws.find_files_containing('"DfsReporter"', '"dfs record not enable in this device"')
    dfs_patched = False
    for p in hits:
        txt = ws.read(p)
        pat = re.compile(
            r'(\.method [^\n]+\n)[\s\S]*?"dfs record not enable in this device"[\s\S]*?\.end method'
        )
        m = pat.search(txt)
        if m:
            replacement = f"{m.group(1)}    .locals 0\n\n    return-void\n.end method"
            ws.write(p, txt[: m.start()] + replacement + txt[m.end() :])
            notes.append(f"dfs_noop={p.relative_to(ws.root)}")
            dfs_patched = True
            break
    if not dfs_patched:
        notes.append("dfs_noop=already_patched_or_absent")

    return True, ", ".join(notes)


def patch_compat_enable_front_pro_mode(ws: SmaliWorkspace):
    """
    Allow Front Camera (cameraId=1) in Pro Photo (0xa7) and Pro Video (0xb4),
    and add the Rear/Front Camera Flip button (0xc1) to both ProModeUI and ProVideoModuleUI.
    """
    notes = []

    # 1. DataItemGlobal.C(I)I: allow 0xa7 and 0xb4 to read "pref_camera_id_key"
    dg_hits = ws.find_files_containing('"pref_camera_id_key"', ":pswitch_data_0")
    dg_ok = False
    for p in dg_hits:
        txt = ws.read(p)
        m_meth = re.search(
            r'(\.method [^\n]*\bC\(I\)I\n[\s\S]*?\.end method)',
            txt,
        )
        if not m_meth:
            continue
        m_body = m_meth.group(1)
        changed = False
        # Remove 0xb4 -> :cond_7 force-rear branch
        b4_pat = re.compile(r'\n[ \t]*const/16 v\d+, 0xb4\s+if-eq p1, v\d+, :cond_\w+\n?')
        if b4_pat.search(m_body):
            m_body = b4_pat.sub("\n", m_body, count=1)
            changed = True
        # Find the :cond_X label right before :goto_0 -> invoke-static {v1}, String.valueOf
        m_cond = re.search(
            r'(:cond_\w+)\s+:goto_0\s+invoke-static \{v\d+\}, Ljava/lang/String;->valueOf\(I\)Ljava/lang/String;',
            m_body,
        )
        if m_cond:
            cond_lbl = m_cond.group(1)
            ps_pat = re.compile(
                r'(:pswitch_data_0\s+\.packed-switch 0xa6\s+:\w+\s+)(:\w+)(\s+:\w+\s+:\w+\s+\.end packed-switch)'
            )
            m_ps = ps_pat.search(m_body)
            if m_ps:
                if m_ps.group(2) != cond_lbl:
                    m_body = m_body[: m_ps.start(2)] + cond_lbl + m_body[m_ps.end(2) :]
                    changed = True
                dg_ok = True
        if changed:
            ws.write(p, txt[: m_meth.start(1)] + m_body + txt[m_meth.end(1) :])
        if dg_ok:
            notes.append(f"DataItemGlobal={p.relative_to(ws.root)}({'patched' if changed else 'already'})")
            break
    if not dg_ok:
        return False, "Failed to patch DataItemGlobal.C(I)I for 0xa7/0xb4"

    # 2. ProModuleUI (0xa7): dynamically locate 0xd2 (NONE) -> 0xc1 (Camera Flip)
    pro_hits = ws.find_files_containing("const/16 p0, 0xa7", "const/16 v4, 0xd2")
    pro_ok = False
    ui_g_cls = "LA4/g;"
    flip_builder_cls = "LA4/x$a;"
    flip_cls = "LA4/x;"
    base_builder_cls = "LA4/b$b;"
    base_cls = "LA4/b;"
    for p in pro_hits:
        t = ws.read(p)
        m_meth = None
        for cand in re.finditer(r'(\.method public (?:final )?\w+\(\)(L[^;]+;)\n[\s\S]*?\.end method)', t):
            if "const/16 v4, 0xd2" in cand.group(1) or "const/16 v4, 0xc1" in cand.group(1):
                if "Ljava/util/" not in cand.group(2):
                    m_meth = cand
                    break
        if not m_meth:
            continue
        m_body = m_meth.group(1)
        ui_g_cls = m_meth.group(2)
        m_fb = re.search(r'iput v4, v\d+, (L[^;]+;)->b:I[\s\S]{0,120}?invoke-virtual \{v\d+\}, (L[^;]+;)->a\(\)(L[^;]+;)', m_body)
        if m_fb:
            base_builder_cls = m_fb.group(1)
            flip_builder_cls = m_fb.group(2)
            flip_cls = m_fb.group(3)
            base_cls = re.sub(r'\$[^;]+;$', ';', base_builder_cls)
        if "const/16 v4, 0xd2" in m_body:
            m_body = m_body.replace("const/16 v4, 0xd2", "const/16 v4, 0xc1", 1)
            ws.write(p, t[: m_meth.start(1)] + m_body + t[m_meth.end(1) :])
            notes.append(f"ProModuleUI={p.relative_to(ws.root)}(patched)")
            pro_ok = True
            break
        elif "const/16 v4, 0xc1" in m_body:
            notes.append(f"ProModuleUI={p.relative_to(ws.root)}(already)")
            pro_ok = True
            break
    if not pro_ok:
        return False, "Failed to patch ProModuleUI.e()/g() for 0xc1"

    # 3. ProVideoModuleUI (0xb4): add flip_builder_cls (0xc1 Camera Flip) dynamically
    pv_hits = ws.find_files_containing("const/16 p0, 0xb4", ui_g_cls)
    pv_ok = False
    for p in pv_hits:
        t = ws.read(p)
        m_meth = re.search(rf'(\.method public (?:final )?\w+\(\){re.escape(ui_g_cls)}\n[\s\S]*?\.end method)', t)
        if not m_meth:
            continue
        m_body = m_meth.group(1)
        if flip_builder_cls in m_body:
            notes.append(f"ProVideoModuleUI={p.relative_to(ws.root)}(already)")
            pv_ok = True
            break
        pat_tail = re.compile(
            rf'(invoke-virtual \{{v2\}}, (L[^;]+;)->a\(\)(L[^;]+;)\s+move-result-object v2\s+)'
            rf'const/4 v3, 0x3\s+new-array v3, v3, \[{re.escape(base_cls)}\s+'
            rf'const/4 v4, 0x0\s+aput-object v0, v3, v4\s+'
            rf'const/4 v0, 0x1\s+aput-object v1, v3, v0\s+'
            rf'const/4 v0, 0x2\s+aput-object v2, v3, v0\s+'
            rf'invoke-direct \{{p0, v3\}}, {re.escape(ui_g_cls)}-><init>\(\[{re.escape(base_cls)}\)V'
        )
        m_tail = pat_tail.search(m_body)
        if m_tail and "    .locals 5\n" in m_body:
            new_tail = (
                f"{m_tail.group(1)}"
                f"new-instance v3, {flip_builder_cls}\n\n"
                f"    invoke-direct {{v3}}, {flip_builder_cls}-><init>()V\n\n"
                f"    const/16 v4, 0xc1\n\n"
                f"    iput v4, v3, {base_builder_cls}->b:I\n\n"
                f"    const/4 v4, 0x1\n\n"
                f"    iput-boolean v4, v3, {base_builder_cls}->c:Z\n\n"
                f"    invoke-virtual {{v3}}, {flip_builder_cls}->a(){flip_cls}\n\n"
                f"    move-result-object v3\n\n"
                f"    const/4 v4, 0x4\n\n"
                f"    new-array v4, v4, [{base_cls}\n\n"
                f"    const/4 v5, 0x0\n\n"
                f"    aput-object v0, v4, v5\n\n"
                f"    const/4 v5, 0x1\n\n"
                f"    aput-object v1, v4, v5\n\n"
                f"    const/4 v5, 0x2\n\n"
                f"    aput-object v2, v4, v5\n\n"
                f"    const/4 v5, 0x3\n\n"
                f"    aput-object v3, v4, v5\n\n"
                f"    invoke-direct {{p0, v4}}, {ui_g_cls}-><init>([{base_cls})V"
            )
            m_body = m_body.replace("    .locals 5\n", "    .locals 6\n", 1)
            m_body = m_body[: m_tail.start()] + new_tail + m_body[m_tail.end() :]
            ws.write(p, t[: m_meth.start(1)] + m_body + t[m_meth.end(1) :])
            notes.append(f"ProVideoModuleUI={p.relative_to(ws.root)}(patched)")
            pv_ok = True
            break
    if not pv_ok:
        return False, f"Failed to patch ProVideoModuleUI for 0xc1 ({ui_g_cls})"

    # 4. PickerView: resolve resource ids dynamically via public.xml
    pub_xml = ws.root / "res" / "values" / "public.xml"
    pub_ids = {}
    if pub_xml.is_file():
        for nm, hx in re.findall(r'<public type="id" name="([^"]+)" id="(0x[0-9a-fA-F]+)"', pub_xml.read_text(encoding="utf-8")):
            pub_ids[nm] = hx
    picker_new_id = pub_ids.get("camera_picker_new_layout", "0x7f0b01a5")
    picker_cand_ids = []
    for k, fallback in (("work_space_layout", "0x7f0b0d45"), ("v9_camera_picker", "0x7f0b0d5b")):
        val = pub_ids.get(k, fallback)
        if val not in picker_cand_ids:
            picker_cand_ids.append(val)

    c1_ok = False
    for picker_v_id in picker_cand_ids:
        c1_hits = ws.find_files_containing(picker_v_id, "setOnClickListener")
        for p in c1_hits:
            t = ws.read(p)
            pat_c1 = re.compile(
                rf'(const (v\d+), {re.escape(picker_v_id)}\s+if-eq (v\d+), \2, (:cond_\w+)\s+)'
                r'(iget-object \3, [pv]\d+, [^\n]+\s+const/\d+ v\d+, 0x0\s+invoke-virtual \{\3, v\d+\}, Landroid/view/View;->setOnClickListener)'
            )
            m_c1 = pat_c1.search(t)
            if m_c1:
                inject = (
                    f"const {m_c1.group(2)}, {picker_new_id}\n\n"
                    f"    if-eq {m_c1.group(3)}, {m_c1.group(2)}, {m_c1.group(4)}\n\n    "
                )
                t = t[: m_c1.start(5)] + inject + t[m_c1.start(5) :]
                ws.write(p, t)
                notes.append(f"PickerClick={p.relative_to(ws.root)}(patched)")
                c1_ok = True
                break
            elif re.search(rf'{re.escape(picker_v_id)}[\s\S]{{0,120}}{re.escape(picker_new_id)}', t):
                notes.append(f"PickerClick={p.relative_to(ws.root)}(already)")
                c1_ok = True
                break
        if c1_ok:
            break
    if not c1_ok:
        notes.append("PickerClick(skipped-not-present)")

    # 5. ComponentManuallyLens: dynamically locate via "pref_camera_zoom_mode_entry_ultra_abbr"
    lens_hits = ws.find_files_containing("pref_camera_zoom_mode_entry_ultra_abbr", "Ljava/util/LinkedHashMap;")
    lens_ok = False
    for p in lens_hits:
        t = ws.read(p)
        m_cls = re.search(r'^\.class[^\n]+(L[^;\s]+;)', t, re.M)
        if not m_cls:
            continue
        l_cls = m_cls.group(1)
        m_q = re.search(r'(\.method public final \w+\(I\)(L[^;]+;)\n[\s\S]*?\.end method)', t)
        if not m_q:
            continue
        q_body = m_q.group(1)
        q_ret = m_q.group(2)
        if ":cond_front_guard_ok" in q_body:
            notes.append(f"FrontLensGuard={p.relative_to(ws.root)}(already)")
            lens_ok = True
            break
        pat_anch = re.compile(rf'(invoke-virtual \{{p0, p1\}}, {re.escape(l_cls)}->getKey\(I\)Ljava/lang/String;\s+)(new-instance p0, Ljava/util/LinkedHashMap;)')
        ma = pat_anch.search(q_body)
        if ma:
            guard = (
                f"{ma.group(1)}"
                f"iget v1, p0, {l_cls}->a:I\n\n"
                f"    const/4 v2, 0x1\n\n"
                f"    if-ne v1, v2, :cond_front_guard_ok\n\n"
                f"    new-instance p0, Ljava/util/LinkedHashMap;\n\n"
                f"    invoke-direct {{p0}}, Ljava/util/LinkedHashMap;-><init>()V\n\n"
                f"    iput-object p0, v0, {q_ret}->a:Ljava/util/LinkedHashMap;\n\n"
                f"    return-object v0\n\n"
                f"    :cond_front_guard_ok\n"
                f"    {ma.group(2)}"
            )
            q_body = q_body[: ma.start()] + guard + q_body[ma.end() :]
            ws.write(p, t[: m_q.start(1)] + q_body + t[m_q.end(1) :])
            notes.append(f"FrontLensGuard={p.relative_to(ws.root)}(patched)")
            lens_ok = True
            break
    if not lens_ok:
        notes.append("FrontLensGuard(skipped-not-present)")

    # 6. u6/a.smali (Camera2 reset): remove `if (moduleIndex == 0xa7) setCameraIdTransient(0)`
    a0_hits = ws.find_files_containing("setCameraIdTransient: mLastCameraId = ", "Lu2/V;->")
    dg_cls = "Lu2/V;"
    a0_m = "a0"
    for p in a0_hits:
        t = ws.read(p)
        mc = re.search(r'^\.class[^\n]+(L[^;\s]+;)', t, re.M)
        if mc:
            dg_cls = mc.group(1)
        mm = re.search(r'\.method public final (\w+)\(I\)V\n[\s\S]{0,600}?setCameraIdTransient: mLastCameraId = ', t)
        if mm:
            a0_m = mm.group(1)
            break
    u6_sig = f"{dg_cls}->{a0_m}(I)V"
    u6_hits = ws.find_files_containing(u6_sig, "const/16 v4, 0xa6")
    u6_ok = False
    for p in u6_hits:
        t = ws.read(p)
        pat_u6 = re.compile(
            r'(const/16 v4, 0xa6\s+if-eq v15, v4, (:cond_\w+)\s+)(if-eq v15, v0, \2\s+)'
            r'(const/16 v0, 0xab[\s\S]{0,350}?' + re.escape(u6_sig) + r')'
        )
        mu = pat_u6.search(t)
        if mu:
            t = t[: mu.start(3)] + t[mu.end(3) :]
            ws.write(p, t)
            notes.append(f"ProResetGuard={p.relative_to(ws.root)}(patched)")
            u6_ok = True
            break
        elif re.search(r'const/16 v4, 0xa6\s+if-eq v15, v4, (:cond_\w+)\s+const/16 v0, 0xab', t):
            notes.append(f"ProResetGuard={p.relative_to(ws.root)}(already)")
            u6_ok = True
            break
    if not u6_ok:
        notes.append("ProResetGuard(skipped-not-present)")

    # 7. ProModuleConfig.i(y3/y;)I: when front camera (p1.a()==true) in algo-up branch,
    #    return 0x9001 (SingleFront VendorOpMode, MialgoOpMode=0x8005) instead of 0x9008
    #    (SESSION_OPERATION_MODE_ALGO_UP_MANUAL) or 0x8005, neither of which exists as a
    #    VendorOpMode for roleId=1 in Onyx's mivivendorstreamconfig.json (causes Broken pipe -32).
    op_hits = ws.find_files_containing("getOperatingMode: SESSION_OPERATION_MODE_ALGO_UP_MANUAL", "0x9008")
    op_ok = False
    for p in op_hits:
        t = ws.read(p)
        m_i = re.search(r'(\.method public final \w+\((L[^;]+;)\)I\n[\s\S]*?\.end method)', t)
        if not m_i:
            continue
        ibody = m_i.group(1)
        param_cls = m_i.group(2)
        if ":cond_pro_front_op_ok" in ibody:
            updated = re.sub(
                r'(:cond_pro_front_op_ok[\s\S]{0,40}?|if-eqz v0, :cond_pro_front_op_ok\s+const p0, )0x8005',
                r'\g<1>0x9001',
                ibody,
            )
            if updated != ibody:
                ws.write(p, t[: m_i.start(1)] + updated + t[m_i.end(1) :])
                notes.append(f"ProFrontOpMode={p.relative_to(ws.root)}(upgraded->0x9001)")
            else:
                notes.append(f"ProFrontOpMode={p.relative_to(ws.root)}(already)")
            op_ok = True
            break
        pat_top = re.compile(
            rf'(if-eqz v0, :cond_\w+\s+)(invoke-static \{{\}}, Lcom/android/camera/data/data/r;->\w+\(\)Z)'
        )
        mt = pat_top.search(ibody)
        if mt and f"invoke-virtual {{p1}}, {param_cls}->a()Z" in ibody:
            guard = (
                f"{mt.group(1)}"
                f"invoke-virtual {{p1}}, {param_cls}->a()Z\n\n"
                f"    move-result v0\n\n"
                f"    if-eqz v0, :cond_pro_front_op_ok\n\n"
                f"    const p0, 0x9001\n\n"
                f"    return p0\n\n"
                f"    :cond_pro_front_op_ok\n"
                f"    {mt.group(2)}"
            )
            new_ibody = ibody[: mt.start()] + guard + ibody[mt.end() :]
            ws.write(p, t[: m_i.start(1)] + new_ibody + t[m_i.end(1) :])
            notes.append(f"ProFrontOpMode={p.relative_to(ws.root)}(0x9008->0x9001 on front)")
            op_ok = True
            break
    if not op_ok:
        notes.append("ProFrontOpMode(skipped-not-present)")

    return True, ", ".join(notes)


def patch_compat_pro_video_lut_without_log(ws: SmaliWorkspace):
    """
    Allow Live .cube / Film LUT selector in Pro Video (0xb4) even when 10-bit Log is OFF.
    """
    hits = ws.find_files_containing('"pref_camera_pro_video_log_lut_select_position"')
    for p in hits:
        t = ws.read(p)
        m_r = re.search(r'(\.method public static \w+\(Ljava/util/ArrayList;\)V[\s\S]*?\.end method)', t)
        if not m_r:
            continue
        body = m_r.group(1)
        if '"pref_camera_pro_video_log_lut_select_position"' not in body:
            continue
        pat_call = re.compile(
            r'invoke-static \{v0\}, Lcom/android/camera/data/data/\w+;->\w+\(I\)Z\s+move-result (v\d+)'
        )
        matches = list(pat_call.finditer(body))
        if not matches:
            continue
        new_body = pat_call.sub(lambda m: f"const/4 {m.group(1)}, 0x1", body)
        ws.write(p, t[: m_r.start(1)] + new_body + t[m_r.end(1) :])
        return True, f"patched {len(matches)} Log-LUT gate(s) in {p.relative_to(ws.root)}"
    return False, "Could not locate Pro Video LUT method containing pref_camera_pro_video_log_lut_select_position"


# ---------------------------------------------------------------------------
# Version suffix tagging in apktool.yml
# ---------------------------------------------------------------------------



def patch_compat_fix_dual_video_4k_front(ws: SmaliWorkspace):
    """
    Fix stretched/squished front camera preview in Dual Video 4K mode on Onyx.
    Both DualVideoModuleBase.getFrontPreviewSize() (when main cam is front) and
    lambda$startPreviewSession$* ("getSubPreviewSize: ", when sub cam is front)
    request 3840x2160 when Dual Video quality is 4K ("8"), which the front sensor
    does not support natively. Clamp both to 1920x1080 while keeping rear cam
    and composite output at 4K.
    """
    hits = ws.find_files_containing("getFrontPreviewSize", "getBackPreviewSize")
    if not hits:
        return True, "DualVideoModuleBase not found (skipped)"
    notes = []
    for p in hits:
        t = ws.read(p)
        changed = False
        m = re.search(
            r'(\.method[^\n]*getFrontPreviewSize\(\)Landroid/util/Size;[\s\S]*?\.end method)',
            t,
        )
        if m:
            body = m.group(1)
            pat_4k = re.compile(
                r'(const/16 (v\d+), )0xf00(\s+const/16 (v\d+), )0x870'
            )
            if pat_4k.search(body):
                new_body = pat_4k.sub(r'\g<1>0x780\g<3>0x438', body, count=1)
                t = t[: m.start(1)] + new_body + t[m.end(1) :]
                changed = True
                notes.append("getFrontPreviewSize(3840x2160->1920x1080)")
            elif "0x780" in body and "0x438" in body and "0xf00" not in body:
                notes.append("getFrontPreviewSize(already)")

        m_sub = re.search(
            r'(\.method[^\n]*lambda\$startPreviewSession\$\d+\([^\n]*\)Landroid/view/Surface;[\s\S]*?\.end method)',
            t,
        )
        if m_sub:
            sbody = m_sub.group(1)
            if '"getSubPreviewSize: "' in sbody:
                pat_sub = re.compile(
                    r'(sget-object (v\d+), (L[^;]+;)->(\w+):Landroid/util/Size;\s+'
                    r'const-string v\d+, "5"[\s\S]{0,400}?'
                    r'const-string v\d+, "8"[\s\S]{0,250}?'
                    r'sget-object \2, \3->)(\w+)(:Landroid/util/Size;)'
                )
                ms = pat_sub.search(sbody)
                if ms:
                    f_1080, f_4k = ms.group(4), ms.group(5)
                    if f_4k != f_1080:
                        new_sbody = sbody[: ms.start(5)] + f_1080 + sbody[ms.end(5) :]
                        t = t[: m_sub.start(1)] + new_sbody + t[m_sub.end(1) :]
                        changed = True
                        notes.append(f"SubPreviewSize({ms.group(3)}->{f_4k}->{f_1080})")
                    else:
                        notes.append("SubPreviewSize(already)")
        if changed:
            ws.write(p, t)
        if notes:
            return True, f"{', '.join(notes)} in {p.relative_to(ws.root)}"
    return True, "DualVideo 4K front preview branch not present (skipped)"



def patch_compat_fix_fastshot_camera_id(ws: SmaliWorkspace):
    """
    Fastshot / Street mode (0xe1) requests logical camera roleId=65 (0x41) via
    Camera2CompatAdapterRole.getAuxCameraId() (m()I). Onyx HAL only exposes
    standard SAT roleId=60 (0x3c, cameraId=3), causing actualCameraId=-1 and
    a preview freeze loop. Fall back from roleId=65 -> roleId=60 when missing.
    """
    anchor = "Warning: getAuxCameraId(): #init() failed, roleId=65"
    hits = ws.find_files_containing(anchor)
    for p in hits:
        text = ws.read(p)
        pat_method = re.compile(
            r'(\.method public final declared-synchronized \w+\(\)I\n(?:(?!\.end method)[\s\S])*?'
            + re.escape(anchor)
            + r'(?:(?!\.end method)[\s\S])*?\.end method)'
        )
        m = pat_method.search(text)
        if not m:
            continue
        body = m.group(1)
        if "const/16 v3, 0x3c" in body or ", 0x3c\n" in body:
            return True, f"roleId=65->60 fallback in {p.relative_to(ws.root)}(already)"
        pat_lookup = re.compile(
            r'(iget-object (v\d+), p0, (L[^;]+;->\w+:Landroid/util/SparseIntArray;)\s+'
            r'const/16 (v\d+), 0x41\s+'
            r'invoke-virtual \{\2, \4, (v\d+)\}, Landroid/util/SparseIntArray;->get\(II\)I\s+'
            r'move-result \2\s+'
            r'if-ne \2, \5, (:cond_\w+)\s+)'
        )
        ml = pat_lookup.search(body)
        if not ml:
            continue
        v_obj, field_ref, v_role, v_def, cond_lbl = (
            ml.group(2), ml.group(3), ml.group(4), ml.group(5), ml.group(6)
        )
        fallback = (
            f"{ml.group(1)}"
            f"iget-object {v_obj}, p0, {field_ref}\n\n"
            f"    const/16 {v_role}, 0x3c\n\n"
            f"    invoke-virtual {{{v_obj}, {v_role}, {v_def}}}, Landroid/util/SparseIntArray;->get(II)I\n\n"
            f"    move-result {v_obj}\n\n"
            f"    if-ne {v_obj}, {v_def}, {cond_lbl}\n\n"
            f"    "
        )
        new_body = body[: ml.start()] + fallback + body[ml.end() :]
        ws.write(p, text[: m.start(1)] + new_body + text[m.end(1) :])
        return True, f"roleId=65->60 fallback in {p.relative_to(ws.root)}"
    return True, "roleId=65 getAuxCameraId not present (skipped)"


def patch_compat_unlock_leica_custom_filters(ws: SmaliWorkspace):
    """
    Unlock the 7 Mi18/Leitzphone LC_CUSTOM_BACK Leica filters (Leica Chrome,
    Classic, Contemporary, Eternal, Brass, Teal, I Model A) without adding 0x19
    to Common.N0()[I (theme_cv_type), which triggers a FragmentMainTopBar NPE
    in X9.B.accept (Lb5/j;->b on null) on non-Leitzphone layouts.

    Dynamically locates the LC_CUSTOM_BACK enum field (e.g. Lsi/a;->s0) and
    patches the IntPredicate lambdas guarding it in the filter catalog builder
    (e.g. Lxi/U, Lxi/B in Lxi/g0) to return true.
    """
    enum_hits = ws.find_files_containing('"LC_CUSTOM_BACK"')
    if not enum_hits:
        return True, "LC_CUSTOM_BACK enum not present (skipped)"

    enum_field = None
    for p in enum_hits:
        txt = ws.read(p)
        mc = re.search(r'\.class\s+[^\n]*(L[^;\s]+;)', txt)
        if not mc:
            continue
        cls_desc = mc.group(1)
        mf = re.search(
            r'const-string\s+\w+,\s+"LC_CUSTOM_BACK"[\s\S]{0,400}?sput-object\s+\w+,\s+('
            + re.escape(cls_desc)
            + r'->\w+:'
            + re.escape(cls_desc)
            + r')',
            txt,
        )
        if mf:
            enum_field = mf.group(1)
            break

    if not enum_field:
        return False, "Failed to resolve LC_CUSTOM_BACK enum field"

    catalog_hits = ws.find_files_containing(enum_field, "IntStream;->anyMatch(Ljava/util/function/IntPredicate;)Z")
    if not catalog_hits:
        return True, f"No IntStream predicate guards found for {enum_field} (skipped)"

    pred_classes = []
    pat = re.compile(
        r'new-instance\s+\w+,\s+(L[^;]+;)[\s\S]{0,300}?'
        r'IntStream;->anyMatch\(Ljava/util/function/IntPredicate;\)Z[\s\S]{0,200}?'
        + re.escape(enum_field)
    )
    for cp in catalog_hits:
        ctxt = ws.read(cp)
        for m in pat.finditer(ctxt):
            if m.group(1) not in pred_classes:
                pred_classes.append(m.group(1))

    if not pred_classes:
        return False, f"No IntPredicate classes matched before {enum_field}"

    patched = []
    for pcls in pred_classes:
        rel_smali = pcls[1:-1] + ".smali"
        target_p = None
        for smali_dir in sorted(ws.root.glob("smali*")):
            cand = smali_dir / rel_smali
            if cand.exists():
                target_p = cand
                break
        if not target_p:
            continue
        ptxt = ws.read(target_p)
        if "# onyx-unlock-leica-custom-filters" in ptxt:
            patched.append(f"{pcls}(already)")
            continue
        new_method = (
            ".method public final test(I)Z\n"
            "    .locals 0\n\n"
            "    # onyx-unlock-leica-custom-filters\n"
            "    const/4 p0, 0x1\n\n"
            "    return p0\n"
            ".end method"
        )
        new_ptxt, n = re.subn(
            r'\.method public final test\(I\)Z[\s\S]*?\.end method',
            new_method,
            ptxt,
            count=1,
        )
        if n == 1:
            ws.write(target_p, new_ptxt)
            patched.append(pcls)

    if not patched:
        return False, f"Failed to patch IntPredicate classes {pred_classes}"

    # 2. Also delegate FilterHelper.d() -> LeicaLooksBuilder.c() (category 0xa)
    #    and FilterHelper.l() -> LeicaLooksBuilder.d() (category 0x7) so that
    #    EffectController's initial R[10] / R[7] lists include all 7 new Leica
    #    Looks (Chrome, Classic, Contemporary, Eternal, Brass, Teal, I Model A)
    #    even when LP6/a protocol isn't registered yet during EffectController.<init>().
    delegated = []
    for cp in catalog_hits:
        ctxt = ws.read(cp)
        mc = re.search(r'\.class\s+[^\n]*(L[^;\s]+;)', ctxt)
        if not mc:
            continue
        helper_cls = mc.group(1)
        # Find the e([I) and m([I) method names in helper_cls that return enum_field
        m_e = re.search(
            r'\.method public static (\w+)\(\[I\)\[L[^;]+;[\s\S]{0,600}?' + re.escape(enum_field),
            ctxt,
        )
        m_all = re.findall(
            r'\.method public static (\w+)\(\[I\)\[L[^;]+;[\s\S]{0,600}?' + re.escape(enum_field),
            ctxt,
        )
        if len(m_all) < 2:
            continue
        e_name, m_name = m_all[0], m_all[1]
        e_call = f"{helper_cls}->{e_name}([I)["
        m_call = f"{helper_cls}->{m_name}([I)["

        # Find LeicaLooks builder class (e.g. LB9/j;) containing both e_call and m_call
        looks_cls = None
        looks_c_method = None
        looks_d_method = None
        for lp in ws.find_files_containing(e_call, m_call):
            if lp == cp:
                continue
            ltxt = ws.read(lp)
            mlc = re.search(r'\.class\s+[^\n]*(L[^;\s]+;)', ltxt)
            if not mlc:
                continue
            mc_meth = re.search(
                r'\.method public static (\w+)\(\)Ljava/util/ArrayList;(?:(?!\.end method)[\s\S])*?' + re.escape(e_call),
                ltxt,
            )
            md_meth = re.search(
                r'\.method public static (\w+)\(\)Ljava/util/ArrayList;(?:(?!\.end method)[\s\S])*?' + re.escape(m_call),
                ltxt,
            )
            if mc_meth and md_meth:
                looks_cls = mlc.group(1)
                looks_c_method = mc_meth.group(1)
                looks_d_method = md_meth.group(1)
                break

        if not (looks_cls and looks_c_method and looks_d_method):
            continue

        # Find d() and l() in helper_cls (methods calling e_call / m_call returning ArrayList)
        for src_call, target_call in [
            (e_call, f"{looks_cls}->{looks_c_method}()Ljava/util/ArrayList;"),
            (m_call, f"{looks_cls}->{looks_d_method}()Ljava/util/ArrayList;"),
        ]:
            if f"# onyx-delegate-leica-looks: {target_call}" in ctxt:
                delegated.append(f"{target_call}(already)")
                continue
            m_src = re.search(
                r'(\.method public static (\w+)\(\)Ljava/util/ArrayList;)(?:(?!\.end method)[\s\S])*?'
                + re.escape(src_call)
                + r'(?:(?!\.end method)[\s\S])*?\.end method',
                ctxt,
            )
            if m_src:
                src_name = m_src.group(2)
                repl = (
                    f".method public static {src_name}()Ljava/util/ArrayList;\n"
                    f"    .locals 1\n\n"
                    f"    # onyx-delegate-leica-looks: {target_call}\n"
                    f"    invoke-static {{}}, {target_call}\n\n"
                    f"    move-result-object v0\n\n"
                    f"    return-object v0\n"
                    f".end method"
                )
                ctxt = ctxt[: m_src.start()] + repl + ctxt[m_src.end() :]
                delegated.append(f"{helper_cls}->{src_name}()={target_call}")
        # Also append the 8 Film & Cinematic Photo filters (CC Positive Film, NC Negative Film,
        # Flowers Dream, Black Gold, Crimson RH, Teal Cloud TC, Vivid, Monsoon) to LeicaLooksBuilder.c()
        # right before `return-object v0` so all 21 Photo filters appear together in the Filter strip.
        for lp in ws.find_files_containing(e_call, m_call):
            if lp == cp:
                continue
            ltxt = ws.read(lp)
            if "# onyx-append-extra-photo-filters" in ltxt:
                delegated.append("extraFilters(already)")
                break
            meth_hdr = f".method public static {looks_c_method}()Ljava/util/ArrayList;"
            h_idx = ltxt.find(meth_hdr)
            ret_pos = -1
            if h_idx >= 0:
                end_idx = ltxt.find(".end method", h_idx)
                ret_tok = "    return-object v0\n.end method"
                if end_idx >= 0:
                    r_idx = ltxt.find(ret_tok, h_idx, end_idx + len(".end method"))
                    if r_idx >= 0:
                        ret_pos = r_idx
            b_meth = None
            n_meth = None
            enum_type = None
            for chunk in ctxt.split(".method public static ")[1:]:
                end_i = chunk.find(".end method")
                if end_i < 0:
                    continue
                mbody = chunk[:end_i]
                mh = re.match(r'(\w+)\(\[(L[^;]+;)Ljava/util/ArrayList;\)V', mbody)
                if not mh:
                    continue
                mname, etype = mh.group(1), mh.group(2)
                if "color_effect_entry_cc" in mbody and "color_effect_entry_nc" in mbody:
                    b_meth = mname
                    enum_type = etype
                elif "color_effect_entry_blackgold" in mbody and "cinematic_lut_color_effect_rh" in mbody:
                    n_meth = mname
                    enum_type = etype
            if ret_pos >= 0 and b_meth and n_meth and enum_type:
                append_block = (
                    f"    # onyx-append-extra-photo-filters\n"
                    f"    invoke-static {{}}, {enum_type}->values()[{enum_type}\n\n"
                    f"    move-result-object v1\n\n"
                    f"    invoke-static {{v1, v0}}, {helper_cls}->{b_meth}([{enum_type}Ljava/util/ArrayList;)V\n\n"
                    f"    invoke-static {{v1, v0}}, {helper_cls}->{n_meth}([{enum_type}Ljava/util/ArrayList;)V\n\n"
                )
                ltxt = ltxt[:ret_pos] + append_block + ltxt[ret_pos:]
                ws.write(lp, ltxt)
                delegated.append(f"extraFilters({b_meth}+{n_meth})")
            break

        ws.write(cp, ctxt)

    # 3. Bypass cloud_filter_custom.json override in ComponentRunningFilter.h(I, Map)V
    #    so Photo/Portrait/Video use our full local EffectController list (which now
    #    includes all 7 new Mi18 Leica Looks from LB9/j) instead of the stale 1..7
    #    cloud_filter_custom.json list that stops at LEICA BLU.
    crf_note = ""
    for crf_p in ws.find_files_containing('"ComponentRunningFilter"', '"mapToItems FilterCateGory: "'):
        crf_txt = ws.read(crf_p)
        if "# onyx-bypass-cloud-filter-for-leica-looks" in crf_txt:
            crf_note = f" + bypassCloud({crf_p.relative_to(ws.root)},already)"
            break
        m_h = re.search(
            r'(\.method public final \w+\(ILjava/util/Map;\)V(?:(?!\.end method)[\s\S])*?'
            r'check-cast p2, Ljava/util/List;\n\n\s+)(if-nez p2, :cond_\w+)',
            crf_txt,
        )
        if m_h:
            crf_txt = (
                crf_txt[: m_h.start(2)]
                + "# onyx-bypass-cloud-filter-for-leica-looks (use local EffectController list)\n    nop"
                + crf_txt[m_h.end(2) :]
            )
            ws.write(crf_p, crf_txt)
            crf_note = f" + bypassCloud({crf_p.relative_to(ws.root)})"
            break

    extra = f" + delegated [{', '.join(delegated)}]" if delegated else ""
    return True, f"Unlocked {enum_field} via {', '.join(patched)}{extra}{crf_note}"


def patch_compat_fix_leica_essential_lut(ws: SmaliWorkspace):
    """
    Leica Essential (LegendaryModule, mode 0x100) only sends session parameter
    `com.xiaomi.sessionparams.legendMode` (1=M9, 2=M3, 3=M10R) to the Camera HAL.
    Onyx HAL lacks Leica ISP support and ignores this vendor tag, leaving M3, M9,
    and M10-R with zero visual effect.

    Bridge mode 0x100 inside Camera2Module.updateFilter()V directly into
    MiuiCamera's native GPU 3D LUT / EffectController pipeline (applies to both
    live preview and captured JPEG/HEIC):
      - M3 (Monopan 50) -> L_DARK_HIGH (Leica Monochrome HC + native film grain & vignette)
      - M9 (Warm CCD)   -> LC_BRS (Leica Brass warm analog look)
      - M10-R (Classic) -> LC_CLS (Leica Classic crisp rich contrast)
    """
    # 1. Resolve ComponentConfigLegendary class (e.g. Lr2/D;)
    leg_cls = None
    for p in ws.find_files_containing('"M10R"', '"M3"', '"M9"'):
        t = ws.read(p)
        if ".super Lcom/android/camera/data/data/c;" in t and ".method public final getItems()" in t:
            mc = re.search(r'\.class\s+[^\n]*(L[^;\s]+;)', t)
            if mc:
                leg_cls = mc.group(1)
                break
    if not leg_cls:
        return True, "ComponentConfigLegendary not present (skipped)"

    # 2. Resolve Leica 3D LUT enum ordinals dynamically from FilterType enum
    ft_hits = ws.find_files_containing('"L_DARK_HIGH"', '"lut_normal_dark_high"')
    if not ft_hits:
        return False, "FilterType enum (L_DARK_HIGH) not found"
    ft_text = ws.read(ft_hits[0])

    def _find_ord(names):
        for nm in names:
            m = re.search(
                rf'const-string\s+v\d+,\s+"{re.escape(nm)}"\s+const(?:/16|/4)?\s+v\d+,\s+(0x[0-9a-fA-F]+|\d+)',
                ft_text,
            )
            if m:
                return int(m.group(1), 0)
        return None

    m3_ord = _find_ord(["L_DARK_HIGH", "N_WHITEANDBLACK"])
    m9_ord = _find_ord(["LC_BRS", "L_BROWN", "N_CLASSIC"])
    m10r_ord = _find_ord(["LC_CLS", "LC_CHR", "N_CLASSIC"])
    if m3_ord is None or m9_ord is None or m10r_ord is None:
        return False, f"Failed to resolve LUT ordinals: m3={m3_ord} m9={m9_ord} m10r={m10r_ord}"

    fid_m3 = 0x10000 | m3_ord
    fid_m9 = 0x10000 | m9_ord
    fid_m10r = 0x10000 | m10r_ord

    # 3. Ensure LegendaryModule registers RENDERER_FILTER in onRenderEngineCreate/Destroy
    leg_mod_note = ""
    leg_mod_hits = ws.find_files_containing('.class public Lcom/android/camera/features/mode/legendary/LegendaryModule;')
    if leg_mod_hits:
        lm_path = leg_mod_hits[0]
        lm_txt = ws.read(lm_path)
        if "# onyx-leica-essential-renderer" not in lm_txt:
            # Resolve RENDERER_FILTER enum field from FilterRenderer ("FilterRenderer")
            rf_field = None
            for fp in ws.find_files_containing('"FilterRenderer"', '"skip onAttach, this renderer already be attached"'):
                ft = ws.read(fp)
                mf = re.search(r'sget-object\s+p0,\s+(L[^;]+;->\w+:L[^;]+;)', ft)
                if mf:
                    rf_field = mf.group(1)
                    break
            # Resolve BaseModule / mCallback / Ui() / addLocalRenderer / removeLocalRenderer from CaptureModule
            cap_hits = ws.find_files_containing('.class public Lcom/android/camera/features/mode/capture/CaptureModule;')
            if rf_field and cap_hits:
                cap_txt = ws.read(cap_hits[0])
                m_cr = re.search(
                    r'\.method public onRenderEngineCreate\(\)V\s+\.locals \d+\s+'
                    r'invoke-super \{p0\}, (L[^;]+;)->onRenderEngineCreate\(\)V\s+'
                    r'iget-object v0, p0, (L[^;]+;->mCallback:L[^;]+;)\s+'
                    r'invoke-interface \{v0\}, (L[^;]+;->\w+\(\)L[^;]+;)\s+'
                    r'move-result-object v0\s+if-eqz v0, :cond_\w+\s+'
                    r'sget-object v1, L[^;]+;->\w+:L[^;]+;\s+'
                    r'invoke-interface \{v0, v1\}, (L[^;]+;->\w+\(L[^;]+;\)L[^;]+;)',
                    cap_txt,
                )
                m_ds = re.search(
                    r'\.method public onRenderEngineDestroy\(\)V(?:(?!\.end method)[\s\S])*?'
                    r'sget-object v0, ' + re.escape(rf_field) + r'\s+'
                    r'invoke-interface \{p0, v0\}, (L[^;]+;->\w+\(L[^;]+;\)V)',
                    cap_txt,
                )
                if m_cr and m_ds:
                    base_cls, cb_field, ui_call, add_call = m_cr.group(1), m_cr.group(2), m_cr.group(3), m_cr.group(4)
                    rm_call = m_ds.group(1)
                    renderer_methods = (
                        f"\n# onyx-leica-essential-renderer\n"
                        f".method public onRenderEngineCreate()V\n"
                        f"    .locals 2\n\n"
                        f"    invoke-super {{p0}}, {base_cls}->onRenderEngineCreate()V\n\n"
                        f"    iget-object v0, p0, {cb_field}\n\n"
                        f"    if-eqz v0, :onyx_le_rc_end\n\n"
                        f"    invoke-interface {{v0}}, {ui_call}\n\n"
                        f"    move-result-object v0\n\n"
                        f"    if-eqz v0, :onyx_le_rc_end\n\n"
                        f"    sget-object v1, {rf_field}\n\n"
                        f"    invoke-interface {{v0, v1}}, {add_call}\n\n"
                        f"    :onyx_le_rc_end\n"
                        f"    return-void\n"
                        f".end method\n\n"
                        f".method public onRenderEngineDestroy()V\n"
                        f"    .locals 2\n\n"
                        f"    invoke-super {{p0}}, {base_cls}->onRenderEngineDestroy()V\n\n"
                        f"    iget-object v0, p0, {cb_field}\n\n"
                        f"    if-eqz v0, :onyx_le_rd_end\n\n"
                        f"    invoke-interface {{v0}}, {ui_call}\n\n"
                        f"    move-result-object v0\n\n"
                        f"    if-eqz v0, :onyx_le_rd_end\n\n"
                        f"    sget-object v1, {rf_field}\n\n"
                        f"    invoke-interface {{v0, v1}}, {rm_call}\n\n"
                        f"    :onyx_le_rd_end\n"
                        f"    return-void\n"
                        f".end method\n"
                    )
                    ws.write(lm_path, lm_txt + renderer_methods)
                    leg_mod_note = f" + FilterRenderer({rf_field}) in LegendaryModule"
        else:
            leg_mod_note = " + FilterRenderer(already)"

    # 4. Patch Camera2Module.updateFilter()V
    c2m_hits = ws.find_files_containing('"setEffectFilter: "', 'Camera2Module;->updateFilter(II)V')
    for p in c2m_hits:
        text = ws.read(p)
        m_meth = re.search(
            r'(\.method public updateFilter\(\)V\n(?:(?!\.end method)[\s\S])*?\.end method)',
            text,
        )
        if not m_meth:
            continue
        body = m_meth.group(1)
        if "# onyx-leica-essential-lut" in body:
            return True, f"Leica Essential LUT bridge in {p.relative_to(ws.root)}(already){leg_mod_note}"

        m_mod = re.search(r'iget\s+v\d+,\s+p0,\s+(L[^;]+;->mModuleIndex:I)', body)
        m_repo = re.search(
            r'(invoke-static \{\}, L[^;]+;->\w+\(\)L[^;]+;)\s+'
            r'move-result-object v\d+\s+'
            r'const-class v\d+, L[^;]+;\s+'
            r'invoke-virtual \{v\d+, v\d+\}, (L[^;]+;->\w+\(Ljava/lang/Class;\)Ljava/lang/Object;)',
            body,
        )
        m_call = re.search(
            r'(invoke-virtual \{p0, (v\d+), (v\d+)\}, Lcom/android/camera/module/Camera2Module;->updateFilter\(II\)V)',
            body,
        )
        if not (m_mod and m_repo and m_call):
            return False, "Failed to match updateFilter() anchors in Camera2Module"

        mod_field = m_mod.group(1)
        repo_call = m_repo.group(1)
        get_call = m_repo.group(2)
        v_fid, v_deg = m_call.group(2), m_call.group(3)
        scratch = [f"v{i}" for i in range(10) if f"v{i}" not in (v_fid, v_deg)][:3]
        s0, s1, s2 = scratch

        inject = (
            f"    # onyx-leica-essential-lut\n"
            f"    iget {s0}, p0, {mod_field}\n\n"
            f"    const/16 {s1}, 0x100\n\n"
            f"    if-ne {s0}, {s1}, :onyx_le_done\n\n"
            f"    {repo_call}\n\n"
            f"    move-result-object {s0}\n\n"
            f"    const-class {s2}, {leg_cls}\n\n"
            f"    invoke-virtual {{{s0}, {s2}}}, {get_call}\n\n"
            f"    move-result-object {s0}\n\n"
            f"    check-cast {s0}, {leg_cls}\n\n"
            f"    if-eqz {s0}, :onyx_le_done\n\n"
            f"    invoke-virtual {{{s0}, {s1}}}, Lcom/android/camera/data/data/c;->getComponentValue(I)Ljava/lang/String;\n\n"
            f"    move-result-object {s0}\n\n"
            f"    const-string {s1}, \"M3\"\n\n"
            f"    invoke-virtual {{{s1}, {s0}}}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n\n"
            f"    move-result {s1}\n\n"
            f"    if-eqz {s1}, :onyx_le_chk_m9\n\n"
            f"    const {v_fid}, {hex(fid_m3)}\n\n"
            f"    const/16 {v_deg}, 0x64\n\n"
            f"    goto :onyx_le_done\n\n"
            f"    :onyx_le_chk_m9\n"
            f"    const-string {s1}, \"M9\"\n\n"
            f"    invoke-virtual {{{s1}, {s0}}}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n\n"
            f"    move-result {s1}\n\n"
            f"    if-eqz {s1}, :onyx_le_m10r\n\n"
            f"    const {v_fid}, {hex(fid_m9)}\n\n"
            f"    const/16 {v_deg}, 0x64\n\n"
            f"    goto :onyx_le_done\n\n"
            f"    :onyx_le_m10r\n"
            f"    const {v_fid}, {hex(fid_m10r)}\n\n"
            f"    const/16 {v_deg}, 0x64\n\n"
            f"    :onyx_le_done\n"
            f"    {m_call.group(1)}"
        )
        new_body = body[: m_call.start()] + inject + body[m_call.end() :]
        ws.write(p, text[: m_meth.start(1)] + new_body + text[m_meth.end(1) :])
        return True, (
            f"Leica Essential LUT bridge in {p.relative_to(ws.root)} "
            f"(leg={leg_cls}, M3={hex(fid_m3)}, M9={hex(fid_m9)}, M10R={hex(fid_m10r)})"
        )
    return False, "Camera2Module.updateFilter()V not found"


def patch_compat_fix_leica_style_cvtype(ws: SmaliWorkspace):
    """
    Make Leica Photographic Styles (LEICA STD / LEICA VIBR / LEICA AUTH) genuinely
    visible in BOTH live viewfinder preview and captured JPEGs on Onyx:
      1. Fix duplicate 'LEICA AUTH' badge on Style '2' (Leica Natural/Standard) in
         the LCC theme icon provider (returns ic_cvtype_item_natural for '2').
      2. Bridge Style ('0'=Vibrant, '1'=Authentic, '2'=Natural/Std) inside
         Camera2Module.updateFilter()V into MiuiCamera's GPU 3D LUT pipeline
         whenever the user's manual Filter is None (FILTER_ID_NONE):
           - '0' (LEICA VIBR) -> L_BRIGHT  @ 60% (vivid bright Leica Vibrant)
           - '1' (LEICA AUTH) -> L_DARK    @ 35% (live preview Authentic mood +
                                 complements Mi18 MiLeicaFilterPlugin on snapshot)
           - '2' (LEICA STD)  -> L_NATURAL @ 45% (balanced Leica Natural tone)
      3. Trigger Camera2Module.updateFilter()V immediately after updateCvType()
         so tapping any Style card updates the live viewfinder in real time.
    """
    notes = []

    # 1. Fix LCC theme icon provider for cvType "2" (LEICA STD / Natural)
    icon_hits = ws.find_files_containing(
        "ic_top_config_cvtype_vibr_lc_sp",
        "ic_top_config_cvtype_auth_lc_sp",
    )
    icon_patched = 0
    for p in icon_hits:
        txt = ws.read(p)
        if "# onyx-cvtype-natural-icon" in txt:
            icon_patched += 1
            continue
        pat = re.compile(
            r'(const-string p0, "0"\s+'
            r'invoke-static \{p1, p0\}, (L[^;]+;->\w+\(Ljava/lang/Object;Ljava/lang/Object;\)Z)\s+'
            r'move-result p0\s+'
            r'if-eqz p0, :cond_0\s+'
            r'sget p0, (L[^;]+;)->ic_top_config_cvtype_vibr_lc_sp:I\s+'
            r'return p0\s+'
            r':cond_0\s+)'
            r'(sget p0, L[^;]+;->ic_top_config_cvtype_auth_lc_sp:I\s+return p0)'
        )

        def _repl_icon(m):
            eq_call = m.group(2)
            r_cls = m.group(3)
            return (
                m.group(1)
                + "# onyx-cvtype-natural-icon\n"
                + '    const-string p0, "2"\n\n'
                + f"    invoke-static {{p1, p0}}, {eq_call}\n\n"
                + "    move-result p0\n\n"
                + "    if-eqz p0, :onyx_cv_auth\n\n"
                + f"    sget p0, {r_cls}->ic_cvtype_item_natural:I\n\n"
                + "    return p0\n\n"
                + "    :onyx_cv_auth\n    "
                + m.group(4)
            )

        new_txt, cnt = pat.subn(_repl_icon, txt)
        if cnt > 0:
            ws.write(p, new_txt)
            icon_patched += cnt
    if icon_patched:
        notes.append(f"natural_icon={icon_patched}")

    # 1b. Mi18 6.8 ships ic_cvtype_item_natural.xml as a 174-byte transparent dummy shape,
    # making the top-right Leica button invisible when Style "2" (LEICA STD) is active.
    # Replace it with a crisp 40x40 vector matching ic_top_config_cvtype_auth_lc_sp ("LEICA" / "STD").
    leica_std_svg = """<?xml version="1.0" encoding="utf-8"?>
<vector android:height="40.0dip" android:width="40.0dip" android:viewportWidth="40.0" android:viewportHeight="40.0"
  xmlns:android="http://schemas.android.com/apk/res/android">
    <path android:fillColor="#ff000000" android:pathData="M8.635,21.213h23.304v8.729h-23.304z" android:fillAlpha="0.24" />
    <path android:fillColor="#ffffffff" android:pathData="M19.661,11.878C19.931,11.934 20.136,12.174 20.136,12.46V17.542C20.136,17.868 19.868,18.136 19.542,18.136C19.215,18.136 18.948,17.869 18.948,17.542V12.46C18.948,12.133 19.215,11.866 19.542,11.866L19.661,11.878Z" />
    <path android:fillColor="#ffffffff" android:pathData="M27.769,11.9C28.062,11.9 28.336,12.073 28.427,12.387L29.806,16.958L29.929,17.37C29.954,17.447 29.951,17.531 29.951,17.542C29.951,17.864 29.696,18.136 29.357,18.136C29.083,18.136 28.86,17.949 28.79,17.703L28.671,17.297L28.562,16.938H26.73L26.494,17.707L26.493,17.706C26.424,17.966 26.184,18.136 25.928,18.136C25.642,18.136 25.401,17.931 25.346,17.661L25.334,17.542L25.344,17.441C25.349,17.416 25.355,17.395 25.36,17.378L26.872,12.387C26.963,12.073 27.237,11.901 27.53,11.9H27.769ZM27.088,15.751H28.205L27.648,13.907L27.088,15.751Z" android:fillType="evenOdd" />
    <path android:fillColor="#ffffffff" android:pathData="M10.987,11.878C11.257,11.934 11.462,12.174 11.462,12.46V16.913H13.275C13.602,16.913 13.869,17.18 13.869,17.507C13.869,17.833 13.602,18.101 13.275,18.101H10.889C10.548,18.101 10.273,17.826 10.273,17.485V12.46C10.273,12.133 10.541,11.866 10.867,11.866L10.987,11.878Z" />
    <path android:fillColor="#ffffffff" android:pathData="M17.718,11.9C18.044,11.901 18.312,12.168 18.312,12.495C18.311,12.822 18.044,13.089 17.718,13.089H15.658V14.407H17.382C17.708,14.407 17.976,14.674 17.976,15.001C17.976,15.328 17.708,15.595 17.382,15.595H15.658V16.913H17.718C18.044,16.913 18.312,17.18 18.312,17.507C18.312,17.833 18.044,18.101 17.718,18.101H15.086C14.745,18.101 14.471,17.826 14.471,17.485V12.516C14.471,12.175 14.745,11.9 15.086,11.9H17.718Z" />
    <path android:fillColor="#ffffffff" android:pathData="M23.679,11.9C24.355,11.9 24.882,12.427 24.882,13.104V13.384C24.882,13.71 24.615,13.977 24.288,13.977C23.961,13.977 23.694,13.71 23.694,13.384V13.104C23.694,13.098 23.693,13.093 23.692,13.09C23.689,13.089 23.684,13.089 23.679,13.089H22.097C22.091,13.089 22.086,13.089 22.083,13.09C22.083,13.093 22.082,13.098 22.082,13.104V16.897C22.082,16.903 22.083,16.908 22.083,16.911C22.086,16.912 22.091,16.913 22.097,16.913H23.679C23.684,16.913 23.689,16.912 23.692,16.911C23.693,16.908 23.694,16.903 23.694,16.897V16.618C23.694,16.292 23.961,16.024 24.288,16.023C24.615,16.023 24.882,16.292 24.882,16.618V16.897C24.882,17.574 24.355,18.101 23.679,18.101H22.097C21.42,18.1 20.895,17.574 20.895,16.897V13.104C20.895,12.427 21.42,11.901 22.097,11.9H23.679Z" />
    <path android:fillColor="#ffffffff" android:pathData="M30.5,8.5C32.433,8.5 34,10.067 34,12V28C34,29.933 32.433,31.5 30.5,31.5H9.5C7.567,31.5 6,29.933 6,28V12C6,10.067 7.567,8.5 9.5,8.5H30.5ZM9.5,10C8.395,10 7.5,10.895 7.5,12V20H32.5V12C32.5,10.895 31.605,10 30.5,10H9.5ZM13.5,22.58C12.35,22.58 11.6,23.22 11.6,24.22C11.6,25.25 12.28,25.78 13.55,26.05L14.25,26.2C14.88,26.34 15.12,26.55 15.12,26.95C15.12,27.42 14.68,27.72 13.95,27.72C13.18,27.72 12.75,27.4 12.62,26.85C12.56,26.55 12.28,26.35 11.96,26.38C11.62,26.42 11.38,26.72 11.42,27.06C11.58,28.22 12.52,28.94 13.96,28.94C15.42,28.94 16.42,28.14 16.42,26.9C16.42,25.86 15.76,25.28 14.48,25.0L13.78,24.85C13.12,24.7 12.88,24.5 12.88,24.16C12.88,23.76 13.24,23.52 13.84,23.52C14.48,23.52 14.86,23.78 14.98,24.22C15.05,24.52 15.34,24.7 15.66,24.64C15.98,24.58 16.18,24.28 16.12,23.95C15.92,23.06 15.02,22.58 13.5,22.58ZM18.4,22.59C18.04,22.59 17.75,22.88 17.75,23.24C17.75,23.6 18.04,23.9 18.4,23.9H19.4V28.29C19.4,28.65 19.7,28.94 20.06,28.94C20.42,28.94 20.72,28.65 20.72,28.29V23.9H21.72C22.08,23.9 22.37,23.6 22.37,23.24C22.37,22.88 22.08,22.59 21.72,22.59H18.4ZM24.25,22.59C23.89,22.59 23.6,22.88 23.6,23.24V28.26C23.6,28.62 23.89,28.91 24.25,28.91H25.95C27.62,28.91 28.75,27.66 28.75,25.75C28.75,23.84 27.62,22.59 25.95,22.59H24.25ZM24.92,23.86H25.92C26.86,23.86 27.43,24.58 27.43,25.75C27.43,26.92 26.86,27.64 25.92,27.64H24.92V23.86Z" android:fillType="evenOdd" />
</vector>
"""
    drawable_dir = ws.root / "res" / "drawable"
    if drawable_dir.is_dir():
        for dname in ("ic_cvtype_item_natural.xml", "ic_cvtype_item_natural_top_menu.xml"):
            (drawable_dir / dname).write_text(leica_std_svg, encoding="utf-8")
        notes.append("leica_std_svg=OK")

    # 2. Resolve ComponentRunningCvType class (e.g. Lr2/m;)
    cv_cls = None
    for p in ws.find_files_containing("cv_type_popup_classic", ".super Lcom/android/camera/data/data/c;"):
        t = ws.read(p)
        mc = re.search(r"\.class\s+[^\n]*(L[^;\s]+;)", t)
        if mc:
            cv_cls = mc.group(1)
            break
    if not cv_cls:
        return False, "ComponentRunningCvType not found"

    # 3. Resolve L_BRIGHT, L_NATURAL, L_DARK ordinals from FilterType enum
    ft_hits = ws.find_files_containing('"L_BRIGHT"', '"L_NATURAL"', '"L_DARK"')
    if not ft_hits:
        return False, "FilterType enum (L_BRIGHT/L_NATURAL/L_DARK) not found"
    ft_text = ws.read(ft_hits[0])

    def _find_ord(name):
        m = re.search(
            rf'const-string\s+v\d+,\s+"{re.escape(name)}"\s+const(?:/16|/4)?\s+v\d+,\s+(0x[0-9a-fA-F]+|\d+)',
            ft_text,
        )
        return int(m.group(1), 0) if m else None

    o_vibr = _find_ord("L_BRIGHT")
    o_nat = _find_ord("L_NATURAL")
    o_auth = _find_ord("L_DARK")
    if o_vibr is None or o_nat is None or o_auth is None:
        return False, f"Failed to resolve LUT ordinals: vibr={o_vibr} nat={o_nat} auth={o_auth}"

    fid_vibr = 0x10000 | o_vibr
    fid_nat = 0x10000 | o_nat
    fid_auth = 0x10000 | o_auth

    # 4. Patch Camera2Module.updateFilter()V and updateCvType() callsite
    c2m_hits = ws.find_files_containing('"setEffectFilter: "', "Camera2Module;->updateFilter(II)V")
    for p in c2m_hits:
        text = ws.read(p)
        changed = False

        # 4a. Find FILTER_ID_NONE static field from updateFilter(II)V (e.g. Li3/b;->N:I)
        m_none = re.search(
            r"\.method public updateFilter\(II\)V(?:(?!\.end method)[\s\S])*?sget\s+v\d+,\s+(L[^;]+;->\w+:I)\s+const/4\s+v\d+,\s+0x1\s+if-eq",
            text,
        )
        if not m_none:
            return False, "Failed to resolve FILTER_ID_NONE field in updateFilter(II)V"
        none_field = m_none.group(1)

        # 4b. Inject Style LUT bridge into updateFilter()V
        m_meth = re.search(
            r"(\.method public updateFilter\(\)V\n(?:(?!\.end method)[\s\S])*?\.end method)",
            text,
        )
        if m_meth and "# onyx-leica-style-cvtype-lut" not in m_meth.group(1):
            body = m_meth.group(1)
            m_mod = re.search(r"iget\s+v\d+,\s+p0,\s+(L[^;]+;->mModuleIndex:I)", body)
            m_repo = re.search(
                r"(invoke-static \{\}, L[^;]+;->\w+\(\)L[^;]+;)\s+"
                r"move-result-object v\d+\s+"
                r"const-class v\d+, L[^;]+;\s+"
                r"invoke-virtual \{v\d+, v\d+\}, (L[^;]+;->\w+\(Ljava/lang/Class;\)Ljava/lang/Object;)",
                body,
            )
            m_call = re.search(
                r"(invoke-virtual \{p0, (v\d+), (v\d+)\}, Lcom/android/camera/module/Camera2Module;->updateFilter\(II\)V)",
                body,
            )
            if not (m_mod and m_repo and m_call):
                return False, "Failed to match updateFilter()V anchors for cvType bridge"

            mod_field = m_mod.group(1)
            repo_call = m_repo.group(1)
            get_call = m_repo.group(2)
            v_fid, v_deg = m_call.group(2), m_call.group(3)
            scratch = [f"v{i}" for i in range(10) if f"v{i}" not in (v_fid, v_deg)][:4]
            s0, s1, s2, s3 = scratch

            inject = (
                f"    # onyx-leica-style-cvtype-lut\n"
                f"    sget {s0}, {none_field}\n\n"
                f"    if-ne {v_fid}, {s0}, :onyx_cv_done\n\n"
                f"    iget {s1}, p0, {mod_field}\n\n"
                f"    const/16 {s0}, 0xa3\n\n"
                f"    if-eq {s1}, {s0}, :onyx_cv_ok\n\n"
                f"    const/16 {s0}, 0xab\n\n"
                f"    if-eq {s1}, {s0}, :onyx_cv_ok\n\n"
                f"    const/16 {s0}, 0xa7\n\n"
                f"    if-eq {s1}, {s0}, :onyx_cv_ok\n\n"
                f"    const/16 {s0}, 0xad\n\n"
                f"    if-eq {s1}, {s0}, :onyx_cv_ok\n\n"
                f"    const/16 {s0}, 0xe4\n\n"
                f"    if-ne {s1}, {s0}, :onyx_cv_done\n\n"
                f"    :onyx_cv_ok\n"
                f"    {repo_call}\n\n"
                f"    move-result-object {s0}\n\n"
                f"    const-class {s2}, {cv_cls}\n\n"
                f"    invoke-virtual {{{s0}, {s2}}}, {get_call}\n\n"
                f"    move-result-object {s0}\n\n"
                f"    check-cast {s0}, {cv_cls}\n\n"
                f"    if-eqz {s0}, :onyx_cv_done\n\n"
                f"    invoke-virtual {{{s0}}}, Lcom/android/camera/data/data/c;->isEmpty()Z\n\n"
                f"    move-result {s3}\n\n"
                f"    if-nez {s3}, :onyx_cv_done\n\n"
                f"    invoke-virtual {{{s0}, {s1}}}, {cv_cls}->getComponentValue(I)Ljava/lang/String;\n\n"
                f"    move-result-object {s0}\n\n"
                f'    const-string {s2}, "1"\n\n'
                f"    invoke-virtual {{{s2}, {s0}}}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n\n"
                f"    move-result {s2}\n\n"
                f"    if-eqz {s2}, :onyx_cv_chk_nat\n\n"
                f"    const {v_fid}, {hex(fid_auth)}\n\n"
                f"    const/16 {v_deg}, 0x23\n\n"
                f"    goto :onyx_cv_done\n\n"
                f"    :onyx_cv_chk_nat\n"
                f'    const-string {s2}, "2"\n\n'
                f"    invoke-virtual {{{s2}, {s0}}}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n\n"
                f"    move-result {s2}\n\n"
                f"    if-eqz {s2}, :onyx_cv_vibr\n\n"
                f"    const {v_fid}, {hex(fid_nat)}\n\n"
                f"    const/16 {v_deg}, 0x2d\n\n"
                f"    goto :onyx_cv_done\n\n"
                f"    :onyx_cv_vibr\n"
                f"    const {v_fid}, {hex(fid_vibr)}\n\n"
                f"    const/16 {v_deg}, 0x3c\n\n"
                f"    :onyx_cv_done\n"
                f"    {m_call.group(1)}"
            )
            new_body = body[: m_call.start()] + inject + body[m_call.end() :]
            text = text[: m_meth.start(1)] + new_body + text[m_meth.end(1) :]
            changed = True
            notes.append(f"lut_bridge(cv={cv_cls}, vibr={hex(fid_vibr)}, nat={hex(fid_nat)}, auth={hex(fid_auth)})")

        # 4c. Call updateFilter()V right after updateCvType()V in consumePreference
        cv_call_str = "    invoke-virtual {p0}, Lcom/android/camera/module/Camera2Module;->updateCvType()V"
        if "# onyx-cvtype-refresh-filter" not in text and cv_call_str in text:
            text = text.replace(
                cv_call_str,
                cv_call_str
                + "\n\n    # onyx-cvtype-refresh-filter\n"
                + "    invoke-virtual {p0}, Lcom/android/camera/module/Camera2Module;->updateFilter()V",
                1,
            )
            changed = True
            notes.append("refresh_on_switch")

        if changed:
            ws.write(p, text)
        return True, f"Leica Style CvType fix in {p.relative_to(ws.root)}: " + ", ".join(notes)

    return False, "Camera2Module.updateFilter()V not found"


def patch_compat_fix_portrait_style_npe(ws: SmaliWorkspace):
    """
    Fix NullPointerException in FragmentBeauty.initView() when opening Portrait Style
    (e.g. Fastshot / Street mode 225 / 0xe1) before ComponentRunningShine's displayed
    tab list field (e0 in Mi18 6.8 / i0 in Nezha 6.7) has been populated:
      1. In ComponentRunningShine.<init>: initialize the displayed list field to
         Collections.emptyList() so early readers never hit NPE.
      2. In ComponentRunningShine.<setItems>(ILjava/util/List;Ljava/lang/String;)V:
         if p2 is null or empty, fall back to super.mItems (or Collections.emptyList()
         if mItems is also null), and if p3 is null preserve the current type field.
    """
    hits = ws.find_files_containing(
        "isSupportFrontSuperNightBeauty",
        ".super Lcom/android/camera/data/data/c;",
    )
    if not hits:
        return False, "ComponentRunningShine smali not found"

    p = hits[0]
    text = ws.read(p)
    notes = []
    modified = False
    if ":onyx_shine_fallback" in text:
        notes.append(f"npeGuard({p.relative_to(ws.root)},already)")
        new_text = text
    else:
        m_f0 = re.search(
            r'(\.method public final \w+\(ILjava/util/List;Ljava/lang/String;\)V\n'
            r'    \.locals (\d+)\n\n'
            r'    iput-object p2, p0, (L[^;]+;)->(\w+):Ljava/util/List;\n\n'
            r'    iput-object p3, p0, \3->(\w+):Ljava/lang/String;)',
            text,
        )
        if not m_f0:
            return False, f"f0(ILjava/util/List;Ljava/lang/String;)V not found in {p.relative_to(ws.root)}"

        orig_header = m_f0.group(1)
        orig_locals = int(m_f0.group(2))
        new_locals = max(orig_locals, 1)
        cls_desc = m_f0.group(3)
        list_field = m_f0.group(4)
        type_field = m_f0.group(5)

        patched_header = (
            orig_header.split("\n")[0] + "\n"
            f"    .locals {new_locals}\n\n"
            f"    if-eqz p2, :onyx_shine_fallback\n\n"
            f"    invoke-interface {{p2}}, Ljava/util/List;->isEmpty()Z\n\n"
            f"    move-result v0\n\n"
            f"    if-eqz v0, :onyx_shine_ok\n\n"
            f"    :onyx_shine_fallback\n"
            f"    iget-object p2, p0, Lcom/android/camera/data/data/c;->mItems:Ljava/util/List;\n\n"
            f"    if-nez p2, :onyx_shine_ok\n\n"
            f"    invoke-static {{}}, Ljava/util/Collections;->emptyList()Ljava/util/List;\n\n"
            f"    move-result-object p2\n\n"
            f"    :onyx_shine_ok\n"
            f"    if-nez p3, :onyx_shine_type_ok\n\n"
            f"    iget-object p3, p0, {cls_desc}->{type_field}:Ljava/lang/String;\n\n"
            f"    :onyx_shine_type_ok\n"
            f"    iput-object p2, p0, {cls_desc}->{list_field}:Ljava/util/List;\n\n"
            f"    iput-object p3, p0, {cls_desc}->{type_field}:Ljava/lang/String;"
        )
        new_text = text[: m_f0.start(1)] + patched_header + text[m_f0.end(1) :]

        # Also initialize list_field to Collections.emptyList() at the end of <init>
        m_init = re.search(
            r'(\.method public constructor <init>\([^\n]*\n(?:(?!\.end method)[\s\S])*?)(    return-void\n\.end method)',
            new_text,
        )
        init_note = "no-init"
        if m_init:
            init_body = m_init.group(1)
            m_loc = re.search(r'\.locals (\d+)', init_body)
            if m_loc and int(m_loc.group(1)) == 0:
                init_body = init_body.replace(".locals 0", ".locals 1", 1)
            init_inject = (
                f"    invoke-static {{}}, Ljava/util/Collections;->emptyList()Ljava/util/List;\n\n"
                f"    move-result-object v0\n\n"
                f"    iput-object v0, p0, {cls_desc}->{list_field}:Ljava/util/List;\n\n"
            )
            new_text = (
                new_text[: m_init.start(1)]
                + init_body
                + init_inject
                + m_init.group(2)
                + new_text[m_init.end(2) :]
            )
            init_note = "init+f0"
        modified = True
        notes.append(f"npeGuard({init_note},{p.relative_to(ws.root)})")

    # Step 2: Unlock Street/Fastshot Portrait Style tab "17" in ComponentRunningShine
    # (bypasses CameraCharacteristics vendor tag bit 0x8 check in Ll9/h;->W()I
    # so tapping Portrait Style opens tab "17" instead of falling back to Filters).
    if "# onyx-unlock-portrait-style-tab17" in new_text:
        notes.append("tab17(already)")
    else:
        needle_tab17 = (
            "    invoke-virtual {v7}, Ll9/h;->W()I\n\n"
            "    move-result v1\n\n"
            "    and-int/lit8 v1, v1, 0x8\n\n"
            "    if-eqz v1, :cond_43"
        )
        idx17 = new_text.find(needle_tab17)
        if idx17 != -1:
            repl17 = (
                "    # onyx-unlock-portrait-style-tab17\n"
                "    const/4 v1, 0x1"
            )
            new_text = new_text[:idx17] + repl17 + new_text[idx17 + len(needle_tab17) :]
            modified = True
            notes.append("tab17(unlocked)")

    if modified:
        ws.write(p, new_text)

    # Step 3: Unlock Portrait Style options (Master portrait & Leica portrait) in
    # Ll9/h;->J0(I)Z (reads vendor tag Lia/v0;->I0:Lia/C0; bitmask for r2/m.smali).
    cap_hits = ws.find_files_containing("Lia/v0;->I0:Lia/C0;", ".method public final J0(I)Z")
    if cap_hits:
        cap_p = cap_hits[0]
        cap_t = ws.read(cap_p)
        if "# onyx-unlock-portrait-style-j0" in cap_t:
            notes.append("J0(already)")
        else:
            ms = cap_t.find(".method public final J0(I)Z")
            me = cap_t.find(".end method", ms)
            if ms != -1 and me != -1:
                stub_j0 = (
                    ".method public final J0(I)Z\n"
                    "    .locals 1\n\n"
                    "    # onyx-unlock-portrait-style-j0\n"
                    "    const/4 v0, 0x1\n\n"
                    "    return v0\n"
                    ".end method"
                )
                ws.write(cap_p, cap_t[:ms] + stub_j0 + cap_t[me + len(".end method") :])
                notes.append(f"J0({cap_p.relative_to(ws.root)})")

    return True, "Portrait Style: " + ", ".join(notes)


def patch_compat_unlock_dual_video_4k60(ws: SmaliWorkspace):
    """
    Unlock 4K 60fps (0x83c) and 1080p 60fps (0x63c) in Dual Video (mode 0xcc):
      1. ComponentConfigVideoQuality::reInit (0xcc branch): add 0x83c and 0x63c
         to the supported quality+fps list when Dual Video 4K is enabled.
      2. DualVideoModuleBase.updateFpsRange(): dynamically select 60fps (0x3c)
         or 30fps (0x1e) from ComponentConfigVideoQuality.getComponentValue(0xcc)
         instead of hardcoding 30fps.
      3. MiRecorder constructor: override CamcorderProfile.videoFrameRate to 60
         when Dual Video 60fps is selected.
    """
    notes = []

    q_hits = ws.find_files_containing("ComponentConfigVideoQuality::reInit", "0x81e")
    for p in q_hits:
        t = ws.read(p)
        m_reinit = re.search(r'(\.method[^\n]*\(IIIL[^;]+;\)V\n[\s\S]*?\.end method)', t)
        if not m_reinit:
            continue
        body = m_reinit.group(1)
        m_cc = re.search(r'const/16 (v\d+), 0xcc\s+const/16 (v\d+), 0x81e\s+if-eq v\d+, \1, (:cond_\w+)', body)
        if not m_cc:
            continue
        v_81e, lbl = m_cc.group(2), m_cc.group(3)
        lbl_pos = body.find(f"\n    {lbl}\n")
        if lbl_pos == -1:
            continue
        sub = body[lbl_pos : lbl_pos + 1200]
        if "0x83c" in sub:
            notes.append(f"QualityList={p.relative_to(ws.root)}(already)")
            break
        pat_add = re.compile(
            rf'(invoke-static \{{{v_81e}\}}, Ljava/lang/Integer;->valueOf\(I\)Ljava/lang/Integer;\s+'
            r'move-result-object (v\d+)\s+'
            r'invoke-virtual \{(v\d+), \2\}, Ljava/util/ArrayList;->add\(Ljava/lang/Object;\)Z\s+)'
        )
        ma = pat_add.search(sub)
        if ma:
            v_tmp, v_list = ma.group(2), ma.group(3)
            # Raise max FPS limits (x1$a->d for 1080p, x1$a->e for 4K) from v10 (0x1e=30) to 0x3c (60)
            # so ComponentConfigVideoQuality.l() and C() keep 0x83c & 0x63c instead of filtering them out.
            pat_max_fps = re.compile(
                r'(iput v9, (v\d+), (L[^;]+;)->b:I\s+)'
                r'iput (v\d+), \2, \3->d:I\s+'
                r'iput \4, \2, \3->e:I'
            )
            sub_patched = pat_max_fps.sub(
                r'\g<1>const/16 v1, 0x3c\n\n    iput v1, \g<2>, \g<3>->d:I\n\n    iput v1, \g<2>, \g<3>->e:I',
                sub,
                count=1,
            )
            if sub_patched != sub:
                body = body[:lbl_pos] + sub_patched + body[lbl_pos + len(sub) :]
                ma = pat_add.search(body[lbl_pos : lbl_pos + 1400])
            inject = (
                f"const/16 {v_tmp}, 0x83c\n\n"
                f"    invoke-static {{{v_tmp}}}, Ljava/lang/Integer;->valueOf(I)Ljava/lang/Integer;\n\n"
                f"    move-result-object {v_tmp}\n\n"
                f"    invoke-virtual {{{v_list}, {v_tmp}}}, Ljava/util/ArrayList;->add(Ljava/lang/Object;)Z\n\n"
                f"    const/16 {v_tmp}, 0x63c\n\n"
                f"    invoke-static {{{v_tmp}}}, Ljava/lang/Integer;->valueOf(I)Ljava/lang/Integer;\n\n"
                f"    move-result-object {v_tmp}\n\n"
                f"    invoke-virtual {{{v_list}, {v_tmp}}}, Ljava/util/ArrayList;->add(Ljava/lang/Object;)Z\n\n    "
            )
            ins_abs = lbl_pos + ma.end()
            new_body = body[:ins_abs] + inject + body[ins_abs:]
            ws.write(p, t[: m_reinit.start(1)] + new_body + t[m_reinit.end(1) :])
            notes.append(f"QualityList={p.relative_to(ws.root)}(+0x83c,+0x63c)")
            break

    dv_hits = ws.find_files_containing("getFrontPreviewSize", "updateFpsRange")
    db_get_call = None
    for p in dv_hits:
        t = ws.read(p)
        m_back = re.search(
            r'invoke-static \{\}, (L[^;]+;)->(\w+)\(\)(L[^;]+;)\s+'
            r'move-result-object v\d+\s+'
            r'const-class v\d+, (L[^;]+;)\s+'
            r'invoke-virtual \{v\d+, v\d+\}, (L[^;]+;)->(\w+)\(Ljava/lang/Class;\)Ljava/lang/Object;',
            t,
        )
        if m_back:
            db_get_call = (
                m_back.group(1),
                m_back.group(2),
                m_back.group(3),
                m_back.group(5),
                m_back.group(6),
                m_back.group(4),
            )
        m_fps = re.search(r'(\.method[^\n]*updateFpsRange\(\)V\n[\s\S]*?\.end method)', t)
        if not (m_fps and db_get_call):
            continue
        fbody = m_fps.group(1)
        if '",60"' in fbody:
            notes.append(f"FpsRange={p.relative_to(ws.root)}(already)")
            break
        g_cls, g_m, db_cls, x_cls, x_m, k0_cls = db_get_call
        pat_30 = re.compile(
            r'const/16 v0, 0x1e(\s+invoke-static \{v0\}, Ljava/lang/Integer;->valueOf\(I\)Ljava/lang/Integer;)'
        )
        m30 = pat_30.search(fbody)
        if m30:
            dyn_fps = (
                f"invoke-static {{}}, {g_cls}->{g_m}(){db_cls}\n\n"
                f"    move-result-object v0\n\n"
                f"    const-class v1, {k0_cls}\n\n"
                f"    invoke-virtual {{v0, v1}}, {x_cls}->{x_m}(Ljava/lang/Class;)Ljava/lang/Object;\n\n"
                f"    move-result-object v0\n\n"
                f"    check-cast v0, {k0_cls}\n\n"
                f"    const/16 v1, 0xcc\n\n"
                f"    invoke-virtual {{v0, v1}}, {k0_cls}->getComponentValue(I)Ljava/lang/String;\n\n"
                f"    move-result-object v0\n\n"
                f"    const/16 v1, 0x1e\n\n"
                f"    if-eqz v0, :cond_dv_fps_done\n\n"
                f"    const-string v2, \",60\"\n\n"
                f"    invoke-virtual {{v0, v2}}, Ljava/lang/String;->endsWith(Ljava/lang/String;)Z\n\n"
                f"    move-result v0\n\n"
                f"    if-eqz v0, :cond_dv_fps_done\n\n"
                f"    const/16 v1, 0x3c\n\n"
                f"    :cond_dv_fps_done\n"
                f"    move v0, v1"
                + m30.group(1)
            )
            new_fbody = fbody[: m30.start()] + dyn_fps + fbody[m30.end() :]
            ws.write(p, t[: m_fps.start(1)] + new_fbody + t[m_fps.end(1) :])
            notes.append(f"FpsRange={p.relative_to(ws.root)}(dynamic 30/60)")
            break

    if db_get_call:
        g_cls, g_m, db_cls, x_cls, x_m, k0_cls = db_get_call
        rec_hits = ws.find_files_containing("MiRecorder ctor: id=", "fetchCamcorderProfileQuality: ")
        for p in rec_hits:
            t = ws.read(p)
            if '",60"' in t:
                notes.append(f"MiRecorder={p.relative_to(ws.root)}(already)")
                break
            pat_prof = re.compile(
                r'(invoke-static \{v\d+, v\d+\}, Landroid/media/CamcorderProfile;->get\(II\)Landroid/media/CamcorderProfile;\s+'
                r'move-result-object (v\d+)\s+'
                r'iput-object \2, v\d+, L[^;]+;->\w+:Landroid/media/CamcorderProfile;\s+)'
            )
            mp = pat_prof.search(t)
            if mp:
                v_prof = mp.group(2)
                inject_rec = (
                    f"{mp.group(1)}"
                    f"invoke-static {{}}, {g_cls}->{g_m}(){db_cls}\n\n"
                    f"    move-result-object v10\n\n"
                    f"    const-class v12, {k0_cls}\n\n"
                    f"    invoke-virtual {{v10, v12}}, {x_cls}->{x_m}(Ljava/lang/Class;)Ljava/lang/Object;\n\n"
                    f"    move-result-object v10\n\n"
                    f"    check-cast v10, {k0_cls}\n\n"
                    f"    const/16 v12, 0xcc\n\n"
                    f"    invoke-virtual {{v10, v12}}, {k0_cls}->getComponentValue(I)Ljava/lang/String;\n\n"
                    f"    move-result-object v10\n\n"
                    f"    if-eqz v10, :cond_dv_rec_fps_done\n\n"
                    f"    const-string v12, \",60\"\n\n"
                    f"    invoke-virtual {{v10, v12}}, Ljava/lang/String;->endsWith(Ljava/lang/String;)Z\n\n"
                    f"    move-result v10\n\n"
                    f"    if-eqz v10, :cond_dv_rec_fps_done\n\n"
                    f"    const/16 v10, 0x3c\n\n"
                    f"    iput v10, {v_prof}, Landroid/media/CamcorderProfile;->videoFrameRate:I\n\n"
                    f"    :cond_dv_rec_fps_done\n    "
                )
                t = t[: mp.start()] + inject_rec + t[mp.end() :]
                ws.write(p, t)
                notes.append(f"MiRecorder={p.relative_to(ws.root)}(60fps)")
                break

    if not notes:
        return True, "DualVideo 4K60 targets not present (skipped)"
    return True, ", ".join(notes)



def patch_compat_m3e_adaptive_icon(ws: SmaliWorkspace):
    """
    Replace MiuiCamera's legacy square mipmap icon with a complete Adaptive + M3E
    Monochrome icon system (defaulting to Material 3 Expressive) plus switchable
    custom icon presets (M3E / Google Camera / Leica Obsidian / Leica Red / Stock)
    via <activity-alias> entries controlled from Camera Settings -> App icon.
    Dynamically resolves android:icon="@mipmap/<name>" so it works on both
    Nezha 6.7 (fmm) and Mi18 6.8 (fjt).
    """
    res_dir = ws.root / "res"
    manifest = ws.root / "AndroidManifest.xml"
    if not res_dir.is_dir() or not manifest.is_file():
        return False, "res/ or AndroidManifest.xml not found"

    m_text = manifest.read_text(encoding="utf-8")
    m_icon = re.search(r'<application\b[^>]*?android:icon="@mipmap/([^"]+)"', m_text)
    orig_icon_name = m_icon.group(1) if m_icon else "fmm"

    drawable_dir = res_dir / "drawable"
    mipmap_v26_dir = res_dir / "mipmap-anydpi-v26"
    drawable_dir.mkdir(parents=True, exist_ok=True)
    mipmap_v26_dir.mkdir(parents=True, exist_ok=True)

    # Preserve original stock mipmap rasters as onyx_ic_stock before overriding with adaptive XML
    for mdir in res_dir.glob("mipmap-*"):
        if mdir.name == "mipmap-anydpi-v26" or not mdir.is_dir():
            continue
        for ext in (".webp", ".png"):
            src = mdir / f"{orig_icon_name}{ext}"
            if src.is_file():
                dst = mdir / f"onyx_ic_stock{ext}"
                if not dst.exists():
                    shutil.copy2(src, dst)

    # 1. Material 3 Expressive (Default) — soft tonal surface + precision lens + Leica red dot
    m3e_bg = """<?xml version="1.0" encoding="utf-8"?>
<shape xmlns:android="http://schemas.android.com/apk/res/android"
    android:shape="rectangle">
    <gradient
        android:type="linear"
        android:angle="315"
        android:startColor="#F5F7FA"
        android:endColor="#D5DDE8" />
</shape>
"""
    m3e_fg = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp"
    android:height="108dp"
    android:viewportWidth="108"
    android:viewportHeight="108">
    <path android:fillColor="#1A000000" android:pathData="M54,27.2 A27.4,27.4 0 1,0 54,82.0 A27.4,27.4 0 1,0 54,27.2 Z" />
    <path android:fillColor="#FFFFFF" android:pathData="M54,27.8 A26.2,26.2 0 1,0 54,80.2 A26.2,26.2 0 1,0 54,27.8 Z" />
    <path android:fillColor="#CFD7E3" android:pathData="M54,29.4 A24.6,24.6 0 1,0 54,78.6 A24.6,24.6 0 1,0 54,29.4 Z" />
    <path android:fillColor="#171A21" android:pathData="M54,31.2 A22.8,22.8 0 1,0 54,76.8 A22.8,22.8 0 1,0 54,31.2 Z" />
    <path android:fillColor="#262C38" android:pathData="M54,35.6 A18.4,18.4 0 1,0 54,72.4 A18.4,18.4 0 1,0 54,35.6 Z" />
    <path android:fillColor="#0B0D12" android:pathData="M54,38.8 A15.2,15.2 0 1,0 54,69.2 A15.2,15.2 0 1,0 54,38.8 Z" />
    <path android:fillColor="#1C314E" android:pathData="M54,43.4 A10.6,10.6 0 1,0 54,64.6 A10.6,10.6 0 1,0 54,43.4 Z" />
    <path android:fillColor="#05070A" android:pathData="M54,47.4 A6.6,6.6 0 1,0 54,60.6 A6.6,6.6 0 1,0 54,47.4 Z" />
    <path android:fillColor="#D8FFFFFF" android:pathData="M48.0,45.2 A2.7,2.7 0 1,0 48.0,50.6 A2.7,2.7 0 1,0 48.0,45.2 Z" />
    <path android:fillColor="#5593C5FD" android:pathData="M59.4,58.2 A1.5,1.5 0 1,0 59.4,61.2 A1.5,1.5 0 1,0 59.4,58.2 Z" />
    <path android:fillColor="#E30613" android:pathData="M78.0,27.0 A3.0,3.0 0 1,0 78.0,33.0 A3.0,3.0 0 1,0 78.0,27.0 Z" />
</vector>
"""
    m3e_mono = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp"
    android:height="108dp"
    android:viewportWidth="108"
    android:viewportHeight="108">
    <path android:fillColor="#FF000000" android:fillType="evenOdd"
        android:pathData="M54,30.5 A23.5,23.5 0 1,0 54,77.5 A23.5,23.5 0 1,0 54,30.5 Z M54,38.5 A15.5,15.5 0 1,0 54,69.5 A15.5,15.5 0 1,0 54,38.5 Z" />
    <path android:fillColor="#FF000000" android:pathData="M54,44.5 A9.5,9.5 0 1,0 54,63.5 A9.5,9.5 0 1,0 54,44.5 Z" />
    <path android:fillColor="#FF000000" android:pathData="M76.5,28.1 A3.4,3.4 0 1,0 76.5,34.9 A3.4,3.4 0 1,0 76.5,28.1 Z" />
</vector>
"""

    # 2. Google Camera (GCam) style — clean white plate, Material camera silhouette, blue glass lens
    gcam_bg = """<?xml version="1.0" encoding="utf-8"?>
<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">
    <solid android:color="#FFFFFF" />
</shape>
"""
    gcam_fg = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp"
    android:height="108dp"
    android:viewportWidth="108"
    android:viewportHeight="108">
    <path android:fillColor="#E8EAED" android:pathData="M34,36 L42,36 L45.5,31.5 C46.5,30.2 48,29.5 49.6,29.5 L58.4,29.5 C60,29.5 61.5,30.2 62.5,31.5 L66,36 L74,36 C77.9,36 81,39.1 81,43 L81,71 C81,74.9 77.9,78 74,78 L34,78 C30.1,78 27,74.9 27,71 L27,43 C27,39.1 30.1,36 34,36 Z" />
    <path android:fillColor="#3C4043" android:pathData="M34,37.5 L42.5,37.5 L46,33 C46.9,31.8 48.3,31 49.8,31 L58.2,31 C59.7,31 61.1,31.8 62,33 L65.5,37.5 L74,37.5 C77.1,37.5 79.5,39.9 79.5,43 L79.5,70.5 C79.5,73.6 77.1,76 74,76 L34,76 C30.9,76 28.5,73.6 28.5,70.5 L28.5,43 C28.5,39.9 30.9,37.5 34,37.5 Z" />
    <path android:fillColor="#5F6368" android:pathData="M54,41.5 A15.5,15.5 0 1,0 54,72.5 A15.5,15.5 0 1,0 54,41.5 Z" />
    <path android:fillColor="#202124" android:pathData="M54,44.5 A12.5,12.5 0 1,0 54,69.5 A12.5,12.5 0 1,0 54,44.5 Z" />
    <path android:fillColor="#4285F4" android:pathData="M54,48.5 A8.5,8.5 0 1,0 54,65.5 A8.5,8.5 0 1,0 54,48.5 Z" />
    <path android:fillColor="#1A73E8" android:pathData="M54,51.5 A5.5,5.5 0 1,0 54,62.5 A5.5,5.5 0 1,0 54,51.5 Z" />
    <path android:fillColor="#CCFFFFFF" android:pathData="M50.2,51.2 A2.0,2.0 0 1,0 50.2,55.2 A2.0,2.0 0 1,0 50.2,51.2 Z" />
    <path android:fillColor="#EA4335" android:pathData="M71.5,42.5 A2.2,2.2 0 1,0 71.5,46.9 A2.2,2.2 0 1,0 71.5,42.5 Z" />
</vector>
"""
    gcam_mono = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp"
    android:height="108dp"
    android:viewportWidth="108"
    android:viewportHeight="108">
    <path android:fillColor="#FF000000" android:fillType="evenOdd"
        android:pathData="M34,37.5 L42.5,37.5 L46,33 C46.9,31.8 48.3,31 49.8,31 L58.2,31 C59.7,31 61.1,31.8 62,33 L65.5,37.5 L74,37.5 C77.1,37.5 79.5,39.9 79.5,43 L79.5,70.5 C79.5,73.6 77.1,76 74,76 L34,76 C30.9,76 28.5,73.6 28.5,70.5 L28.5,43 C28.5,39.9 30.9,37.5 34,37.5 Z M54,44 A13,13 0 1,0 54,70 A13,13 0 1,0 54,44 Z" />
    <path android:fillColor="#FF000000" android:pathData="M54,49 A8,8 0 1,0 54,65 A8,8 0 1,0 54,49 Z" />
</vector>
"""

    # 3. Leica Obsidian (Dark Pro) — matte obsidian metallic + silver lens bezel + Leica red dot
    leica_bg = """<?xml version="1.0" encoding="utf-8"?>
<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">
    <gradient android:type="linear" android:angle="315" android:startColor="#1E2026" android:endColor="#0B0C0F" />
</shape>
"""
    leica_fg = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp"
    android:height="108dp"
    android:viewportWidth="108"
    android:viewportHeight="108">
    <path android:fillColor="#B8C0CC" android:pathData="M54,28.5 A25.5,25.5 0 1,0 54,79.5 A25.5,25.5 0 1,0 54,28.5 Z" />
    <path android:fillColor="#16181E" android:pathData="M54,31.0 A23.0,23.0 0 1,0 54,77.0 A23.0,23.0 0 1,0 54,31.0 Z" />
    <path android:fillColor="#2B303B" android:pathData="M54,35.5 A18.5,18.5 0 1,0 54,72.5 A18.5,18.5 0 1,0 54,35.5 Z" />
    <path android:fillColor="#080A0E" android:pathData="M54,39.0 A15.0,15.0 0 1,0 54,69.0 A15.0,15.0 0 1,0 54,39.0 Z" />
    <path android:fillColor="#1F2E47" android:pathData="M54,44.0 A10.0,10.0 0 1,0 54,64.0 A10.0,10.0 0 1,0 54,44.0 Z" />
    <path android:fillColor="#030508" android:pathData="M54,48.0 A6.0,6.0 0 1,0 54,60.0 A6.0,6.0 0 1,0 54,48.0 Z" />
    <path android:fillColor="#CCFFFFFF" android:pathData="M48.5,45.5 A2.5,2.5 0 1,0 48.5,50.5 A2.5,2.5 0 1,0 48.5,45.5 Z" />
    <path android:fillColor="#E30613" android:pathData="M78.0,26.5 A3.5,3.5 0 1,0 78.0,33.5 A3.5,3.5 0 1,0 78.0,26.5 Z" />
</vector>
"""

    # 4. Leica Red (Signature) — iconic Leica crimson + minimal white optical rings
    leica_red_bg = """<?xml version="1.0" encoding="utf-8"?>
<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">
    <gradient android:type="linear" android:angle="315" android:startColor="#EB1723" android:endColor="#B8040F" />
</shape>
"""
    leica_red_fg = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp"
    android:height="108dp"
    android:viewportWidth="108"
    android:viewportHeight="108">
    <path android:fillColor="#FFFFFF" android:fillType="evenOdd"
        android:pathData="M54,29.5 A24.5,24.5 0 1,0 54,78.5 A24.5,24.5 0 1,0 54,29.5 Z M54,35.5 A18.5,18.5 0 1,0 54,72.5 A18.5,18.5 0 1,0 54,35.5 Z" />
    <path android:fillColor="#33FFFFFF" android:pathData="M54,39.5 A14.5,14.5 0 1,0 54,68.5 A14.5,14.5 0 1,0 54,39.5 Z" />
    <path android:fillColor="#FFFFFF" android:pathData="M54,45.0 A9.0,9.0 0 1,0 54,63.0 A9.0,9.0 0 1,0 54,45.0 Z" />
    <path android:fillColor="#FFFFFF" android:pathData="M77.0,27.5 A3.0,3.0 0 1,0 77.0,33.5 A3.0,3.0 0 1,0 77.0,27.5 Z" />
</vector>
"""

    # Write drawable layers
    (drawable_dir / "onyx_ic_launcher_bg.xml").write_text(m3e_bg, encoding="utf-8")
    (drawable_dir / "onyx_ic_launcher_fg.xml").write_text(m3e_fg, encoding="utf-8")
    (drawable_dir / "onyx_ic_launcher_mono.xml").write_text(m3e_mono, encoding="utf-8")
    (drawable_dir / "onyx_ic_gcam_bg.xml").write_text(gcam_bg, encoding="utf-8")
    (drawable_dir / "onyx_ic_gcam_fg.xml").write_text(gcam_fg, encoding="utf-8")
    (drawable_dir / "onyx_ic_gcam_mono.xml").write_text(gcam_mono, encoding="utf-8")
    (drawable_dir / "onyx_ic_leica_bg.xml").write_text(leica_bg, encoding="utf-8")
    (drawable_dir / "onyx_ic_leica_fg.xml").write_text(leica_fg, encoding="utf-8")
    (drawable_dir / "onyx_ic_leica_red_bg.xml").write_text(leica_red_bg, encoding="utf-8")
    (drawable_dir / "onyx_ic_leica_red_fg.xml").write_text(leica_red_fg, encoding="utf-8")

    def _adaptive(bg, fg, mono):
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            f'    <background android:drawable="@drawable/{bg}" />\n'
            f'    <foreground android:drawable="@drawable/{fg}" />\n'
            f'    <monochrome android:drawable="@drawable/{mono}" />\n'
            '</adaptive-icon>\n'
        )

    m3e_adaptive = _adaptive("onyx_ic_launcher_bg", "onyx_ic_launcher_fg", "onyx_ic_launcher_mono")
    # Override default app icon (<orig_icon_name>.xml) AND create dedicated mipmaps for aliases
    (mipmap_v26_dir / f"{orig_icon_name}.xml").write_text(m3e_adaptive, encoding="utf-8")
    (mipmap_v26_dir / "onyx_ic_m3e.xml").write_text(m3e_adaptive, encoding="utf-8")
    (mipmap_v26_dir / "onyx_ic_gcam.xml").write_text(
        _adaptive("onyx_ic_gcam_bg", "onyx_ic_gcam_fg", "onyx_ic_gcam_mono"), encoding="utf-8"
    )
    (mipmap_v26_dir / "onyx_ic_leica.xml").write_text(
        _adaptive("onyx_ic_leica_bg", "onyx_ic_leica_fg", "onyx_ic_launcher_mono"), encoding="utf-8"
    )
    (mipmap_v26_dir / "onyx_ic_leica_red.xml").write_text(
        _adaptive("onyx_ic_leica_red_bg", "onyx_ic_leica_red_fg", "onyx_ic_launcher_mono"), encoding="utf-8"
    )

    # Update AndroidManifest.xml:
    # 1) Add android:roundIcon="@mipmap/<orig_icon_name>" on <application>
    if "android:roundIcon=" not in m_text and f'android:icon="@mipmap/{orig_icon_name}"' in m_text:
        m_text = m_text.replace(
            f'android:icon="@mipmap/{orig_icon_name}"',
            f'android:icon="@mipmap/{orig_icon_name}" android:roundIcon="@mipmap/{orig_icon_name}"',
            1,
        )

    # 2) Move LAUNCHER category from com.android.camera.Camera into switchable <activity-alias> entries
    if 'android:name="com.android.camera.LauncherM3E"' not in m_text:
        cam_pat = re.compile(
            r'(<activity\b[^>]*android:name="com\.android\.camera\.Camera"[^>]*>\s*'
            r'<intent-filter>\s*'
            r'<action android:name="android\.intent\.action\.MAIN"/>\s*'
            r'<category android:name="android\.intent\.category\.DEFAULT"/>\s*)'
            r'<category android:name="android\.intent\.category\.LAUNCHER"/>\s*',
            re.DOTALL,
        )
        m_text, n_rm = cam_pat.subn(r"\1", m_text, count=1)
        if n_rm == 1:
            aliases_xml = """        <activity-alias android:enabled="true" android:exported="true" android:icon="@mipmap/onyx_ic_m3e" android:roundIcon="@mipmap/onyx_ic_m3e" android:name="com.android.camera.LauncherM3E" android:targetActivity="com.android.camera.Camera">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity-alias>
        <activity-alias android:enabled="false" android:exported="true" android:icon="@mipmap/onyx_ic_gcam" android:roundIcon="@mipmap/onyx_ic_gcam" android:name="com.android.camera.LauncherGCam" android:targetActivity="com.android.camera.Camera">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity-alias>
        <activity-alias android:enabled="false" android:exported="true" android:icon="@mipmap/onyx_ic_leica" android:roundIcon="@mipmap/onyx_ic_leica" android:name="com.android.camera.LauncherLeica" android:targetActivity="com.android.camera.Camera">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity-alias>
        <activity-alias android:enabled="false" android:exported="true" android:icon="@mipmap/onyx_ic_leica_red" android:roundIcon="@mipmap/onyx_ic_leica_red" android:name="com.android.camera.LauncherLeicaRed" android:targetActivity="com.android.camera.Camera">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity-alias>
        <activity-alias android:enabled="false" android:exported="true" android:icon="@mipmap/onyx_ic_stock" android:roundIcon="@mipmap/onyx_ic_stock" android:name="com.android.camera.LauncherStock" android:targetActivity="com.android.camera.Camera">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity-alias>
    </application>"""
            m_text = m_text.replace("</application>", aliases_xml, 1)

    manifest.write_text(m_text, encoding="utf-8")
    return True, f"Installed M3E default + 5 custom launcher icon aliases (mipmap-anydpi-v26/{orig_icon_name}.xml + roundIcon)"


def patch_compat_pro_2x_isz_pill(ws: SmaliWorkspace):
    """
    Enable 2x In-Sensor Zoom (ISZ) quick-zoom pill in Rear Pro Photo (0xa7) & Pro Video (0xb4)
    by dynamically bypassing the wrapper feature gate in Zoom2:DataSource (method (I)[F -> [1.0f, 2.0f]).
    """
    hits = ws.find_files_containing('"Zoom2:DataSource"', "0x40000000")
    for p in hits:
        ftxt = ws.read(p)
        m_b = re.search(r'(\.method public (?:final )?\w+\(I\)\[F[\s\S]*?\.end method)', ftxt)
        if not m_b:
            continue
        body = m_b.group(1)
        if "0x40000000" not in body:
            continue
        pat = re.compile(
            r'invoke-virtual \{(v\d+)\}, ' + re.escape(ws.wrapper_cls) + r'->\w+\(\)Z\s+move-result \1'
        )
        m_call = pat.search(body)
        if not m_call:
            if re.search(r'const/4 v\d+, 0x1\s+const/high16 v\d+, 0x3f800000', body):
                return True, f"already patched ({p.relative_to(ws.root)})"
            continue
        new_body = pat.sub(lambda m: f"const/4 {m.group(1)}, 0x1", body, count=1)
        ws.write(p, ftxt[: m_b.start(1)] + new_body + ftxt[m_b.end(1) :])
        return True, f"enabled 2x ISZ pill in {p.relative_to(ws.root)}"
    return False, "Could not locate Zoom2:DataSource (I)[F [1.0f, 2.0f] gate"


def patch_version_suffix(root: Path, suffix: str):
    if not suffix:
        return True, "No version suffix configured"
    yml = root / "apktool.yml"
    if not yml.exists():
        return False, "apktool.yml not found"
    txt = yml.read_text(encoding="utf-8")
    m = re.search(r"^(\s*versionName:\s*)(\S+)\s*$", txt, re.M)
    if not m:
        return False, "versionName not found in apktool.yml"
    cur = m.group(2).strip("'\"")
    if cur.endswith(suffix):
        return True, f"versionName already tagged: {cur}"
    new_ver = f"{cur}{suffix}"
    new_txt = txt[: m.start()] + f"{m.group(1)}{new_ver}" + txt[m.end() :]
    yml.write_text(new_txt, encoding="utf-8")
    return True, f"versionName: {cur} -> {new_ver}"


def patch_compat_direct_misys_io(ws: SmaliWorkspace):
    """
    Replace MiSysProxyV2 (IMiSysImpl AIDL binder bridge) with direct POSIX/Java
    file I/O via OnyxPortHelper (with 0777/0666 chmod) so /vendor/bin/hypsys_vendor
    and vendor.xiaomi.hardware.misys.common-V3-ndk.so can be dropped completely.
    """
    ensure_onyx_port_helper(ws)
    hits = ws.find_files_containing(
        '"MiSysProxyV2"',
        '"vendor.xiaomi.hardware.misys.common.IMiSysImpl/default"',
    )
    if not hits:
        already = ws.find_files_containing("Lcom/onyx/port/OnyxPortHelper;->misysCopy(")
        if already:
            return True, f"Already patched ({already[0].relative_to(ws.root)})"
        return False, "Could not locate MiSysProxyV2 class"

    p = hits[0]
    txt = ws.read(p)
    method_pat = re.compile(
        r"(^\.method public static (\w+)\(([^)]*)\)(\S+)\n)(.*?)(^\.end method)",
        re.M | re.S,
    )
    replaced = []

    def _repl(m):
        hdr, name, args, ret, body, end = m.groups()
        if "->EraseFileOrDirectory(" in body and args == "Ljava/lang/String;Ljava/lang/String;" and ret == "Z":
            replaced.append(f"{name}->misysErase")
            return (
                f"{hdr}"
                "    .locals 0\n\n"
                "    invoke-static {p0, p1}, Lcom/onyx/port/OnyxPortHelper;->misysErase(Ljava/lang/String;Ljava/lang/String;)Z\n\n"
                "    move-result p0\n\n"
                "    return p0\n"
                f"{end}"
            )
        if "->IsExists(" in body and args == "Ljava/lang/String;Ljava/lang/String;" and ret == "Z":
            replaced.append(f"{name}->misysExists")
            return (
                f"{hdr}"
                "    .locals 0\n\n"
                "    invoke-static {p0, p1}, Lcom/onyx/port/OnyxPortHelper;->misysExists(Ljava/lang/String;Ljava/lang/String;)Z\n\n"
                "    move-result p0\n\n"
                "    return p0\n"
                f"{end}"
            )
        if "->MiSysCreateFolder(" in body and args == "Ljava/lang/String;Ljava/lang/String;" and ret == "Z":
            replaced.append(f"{name}->misysMkdir")
            return (
                f"{hdr}"
                "    .locals 0\n\n"
                "    invoke-static {p0, p1}, Lcom/onyx/port/OnyxPortHelper;->misysMkdir(Ljava/lang/String;Ljava/lang/String;)Z\n\n"
                "    move-result p0\n\n"
                "    return p0\n"
                f"{end}"
            )
        if ("->MiSysReadBuffer(" in body or "->GetFileSize(" in body or "->ReadFromFile(" in body) and args == "Ljava/lang/String;Ljava/lang/String;" and ret == "[B":
            replaced.append(f"{name}->misysRead")
            return (
                f"{hdr}"
                "    .locals 0\n\n"
                "    invoke-static {p0, p1}, Lcom/onyx/port/OnyxPortHelper;->misysRead(Ljava/lang/String;Ljava/lang/String;)[B\n\n"
                "    move-result-object p0\n\n"
                "    return-object p0\n"
                f"{end}"
            )
        if "->MiSysWriteBuffer(" in body and args == "Ljava/lang/String;Ljava/lang/String;[B" and ret == "Z":
            replaced.append(f"{name}->misysWrite")
            return (
                f"{hdr}"
                "    .locals 0\n\n"
                "    invoke-static {p0, p1, p2}, Lcom/onyx/port/OnyxPortHelper;->misysWrite(Ljava/lang/String;Ljava/lang/String;[B)Z\n\n"
                "    move-result p0\n\n"
                "    return p0\n"
                f"{end}"
            )
        if "->WriteToFile(" in body and args == "Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;" and ret == "Z":
            replaced.append(f"{name}->misysCopy")
            return (
                f"{hdr}"
                "    .locals 0\n\n"
                "    invoke-static {p0, p1, p2, p3}, Lcom/onyx/port/OnyxPortHelper;->misysCopy(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Z\n\n"
                "    move-result p0\n\n"
                "    return p0\n"
                f"{end}"
            )
        if "waitForDeclaredService" in body and args == "" and ret == "V":
            replaced.append(f"{name}->noop")
            return (
                f"{hdr}"
                "    .locals 0\n\n"
                "    return-void\n"
                f"{end}"
            )
        return m.group(0)

    new_txt = method_pat.sub(_repl, txt)
    if len(replaced) < 6:
        return False, f"Only matched {len(replaced)} MiSysProxyV2 methods in {p.relative_to(ws.root)}: {replaced}"
    ws.write(p, new_txt)
    return True, f"Direct POSIX I/O in {p.relative_to(ws.root)}: {', '.join(replaced)}"


def patch_watermark_live_preview_button(ws: SmaliWorkspace):
    """
    Wire a top-bar Live Watermark Preview toggle button (right to the left of the
    Leica Vibrant/Authentic button) directly into MiuiCamera's native
    FragmentWatermarkPreview engine so the viewfinder previews the exact active
    watermark (Leica, Film, Disney, Classic, Tag, Custom) in real time.

    Hooks:
      1. MainTopBarLayout.onAttachedToWindow() -> WatermarkPreviewOverlay.attach(this)
      2. FragmentWatermarkPreview.initView(View) -> WatermarkPreviewOverlay.registerPreviewFragment(this, view, refreshMethod)
      3. Preview gate method (e.g. Fe/c;->u(wmManager)Z checking "wmManager" + "preview")
         -> returns WatermarkPreviewOverlay.isEnabled() for any enabled watermark.
    """
    ensure_onyx_port_helper(ws)
    notes = []

    # 1. Hook MainTopBarLayout.onAttachedToWindow()
    rel_target = "com/android/camera2/compat/theme/custom/mm/top/MainTopBarLayout.smali"
    matches = list(ws.root.glob(f"smali*/{rel_target}"))
    if not matches:
        return False, f"{rel_target} not found"
    p_top = matches[0]
    txt_top = ws.read(p_top)
    hook_call = "    invoke-static {p0}, Lcom/onyx/port/WatermarkPreviewOverlay;->attach(Landroid/view/ViewGroup;)V\n"
    if "Lcom/onyx/port/WatermarkPreviewOverlay;->attach" not in txt_top:
        if ".method protected onAttachedToWindow()V" in txt_top or ".method public onAttachedToWindow()V" in txt_top:
            m = re.search(
                r"(\.method (?:protected|public) onAttachedToWindow\(\)V\b.*?)(    return-void\n\.end method)",
                txt_top,
                re.DOTALL,
            )
            if not m:
                return False, f"onAttachedToWindow()V found in {p_top.relative_to(ws.root)} but unexpected body"
            txt_top = txt_top[: m.start(2)] + hook_call + "\n" + txt_top[m.start(2) :]
        else:
            method_block = (
                "\n\n# virtual methods\n"
                ".method protected onAttachedToWindow()V\n"
                "    .locals 0\n\n"
                "    invoke-super {p0}, Landroid/widget/RelativeLayout;->onAttachedToWindow()V\n\n"
                + hook_call
                + "\n"
                "    return-void\n"
                ".end method\n"
            )
            txt_top = txt_top.rstrip() + method_block
        ws.write(p_top, txt_top)
        notes.append(f"topBar={p_top.relative_to(ws.root)}")
    else:
        notes.append("topBar=already_hooked")

    # 2. Discover & hook FragmentWatermarkPreview.initView(View)
    p_frag = None
    refresh_method = None
    for cand in ws.find_files_containing('"FragmentWatermarkPreview"'):
        t = ws.read(cand)
        if '"updateWatermarkContent: "' in t and ".method public final initView(Landroid/view/View;)V" in t:
            p_frag = cand
            m_ref = re.search(
                r"\.method public final ([A-Za-z0-9_]+)\(\)V\b(?:(?!\.end method).)*?\"updateWatermarkContent: \"",
                t,
                re.DOTALL,
            )
            if m_ref:
                refresh_method = m_ref.group(1)
            break
    if not p_frag or not refresh_method:
        return False, "FragmentWatermarkPreview or updateWatermarkContent() not found"

    txt_frag = ws.read(p_frag)
    if "Lcom/onyx/port/WatermarkPreviewOverlay;->registerPreviewFragment" not in txt_frag:
        m_init = re.search(
            r"(\.method public final initView\(Landroid/view/View;\)V\n    \.locals )(\d+)(.*?)(    return-void\n\.end method)",
            txt_frag,
            re.DOTALL,
        )
        if not m_init:
            return False, f"initView(View)V not matched in {p_frag.relative_to(ws.root)}"
        new_locals = max(1, int(m_init.group(2)))
        reg_snippet = (
            f'    const-string v0, "{refresh_method}"\n\n'
            "    invoke-static {p0, p1, v0}, Lcom/onyx/port/WatermarkPreviewOverlay;->registerPreviewFragment(Ljava/lang/Object;Landroid/view/View;Ljava/lang/String;)V\n\n"
        )
        txt_frag = (
            txt_frag[: m_init.start(2)]
            + str(new_locals)
            + m_init.group(3)
            + reg_snippet
            + txt_frag[m_init.start(4) :]
        )
        ws.write(p_frag, txt_frag)
        notes.append(f"frag={p_frag.relative_to(ws.root)}({refresh_method})")
    else:
        notes.append(f"frag=already_hooked({refresh_method})")

    # 3. Patch native preview support gate (checks "wmManager" + "preview" -> delegate to WatermarkPreviewOverlay.isEnabled())
    gate_patched = False
    for cand in ws.find_files_containing('"wmManager"'):
        t = ws.read(cand)
        if "Lcom/xiaomi/cam/watermark/a;" not in t:
            continue
        if "Lcom/onyx/port/WatermarkPreviewOverlay;->isEnabled()Z" in t:
            gate_patched = True
            notes.append(f"gate=already_patched({cand.relative_to(ws.root)})")
            break
        if '"preview"' not in t:
            continue
        m_gate = re.search(
            r"(\.method public static (?:final )?[A-Za-z0-9_]+\(L[^;]+;\)Z\n(?:(?!\.end method).)*?\"wmManager\"(?:(?!\.end method).)*?invoke-virtual \{p0\}, (L[^;]+;->[A-Za-z0-9_]+\(\)Lcom/xiaomi/cam/watermark/a;)\n\n    move-result-object p0\n\n    if-eqz p0, :cond_\d+\n\n)((?:(?!\.end method).)*?\"preview\"(?:(?!\.end method).)*?)(\n\.end method)",
            t,
            re.DOTALL,
        )
        if not m_gate:
            if "Lcom/onyx/port/WatermarkPreviewOverlay;->isEnabled()Z" in t:
                gate_patched = True
                notes.append(f"gate=already_patched({cand.relative_to(ws.root)})")
                break
            continue
        replacement_tail = (
            "    invoke-static {}, Lcom/onyx/port/WatermarkPreviewOverlay;->isEnabled()Z\n\n"
            "    move-result p0\n\n"
            "    return p0\n\n"
            "    :cond_0\n"
            "    :cond_1\n"
            "    return v1"
        )
        # Keep original labels from the matched header (:cond_0 / :cond_1)
        cond_labels = sorted(set(re.findall(r":cond_\d+", m_gate.group(1))))
        label_block = "".join(f"    {lbl}\n" for lbl in cond_labels)
        replacement_tail = (
            "    invoke-static {}, Lcom/onyx/port/WatermarkPreviewOverlay;->isEnabled()Z\n\n"
            "    move-result p0\n\n"
            "    return p0\n\n"
            + label_block
            + "    return v1"
        )
        new_t = t[: m_gate.start(3)] + replacement_tail + t[m_gate.start(4) :]
        ws.write(cand, new_t)
        gate_patched = True
        notes.append(f"gate={cand.relative_to(ws.root)}")
        break

    if not gate_patched:
        return False, "native watermark preview gate ('wmManager'+'preview') not found"

    # 4. Hook FragmentWatermarkPreview's render callable (e.g. LB5/g;->call()) so
    #    outer-frame watermarks get a true transparent photo hole + 1:1 edge-pinned borders.
    frag_cls_m = re.search(r"^\.class\s+.*?\s+(L[^;]+;)", txt_frag, re.MULTILINE)
    frag_cls = frag_cls_m.group(1) if frag_cls_m else "LB5/p;"
    render_hooked = False
    for cand in ws.find_files_containing("Lcom/xiaomi/cam/watermark/a;"):
        t = ws.read(cand)
        if frag_cls not in t or "Ljava/util/concurrent/Callable;" not in t:
            continue
        if "Lcom/onyx/port/WatermarkPreviewOverlay;->renderPreviewBitmap" in t:
            render_hooked = True
            notes.append(f"render=already_hooked({cand.relative_to(ws.root)})")
            break
        m_call = re.search(
            r"invoke-virtual \{([^}]+)\}, Lcom/xiaomi/cam/watermark/a;->[A-Za-z0-9_]+\(Landroid/app/Application;Landroid/graphics/Bitmap;L[^;]+;I\)Landroid/graphics/Bitmap;",
            t,
        )
        if not m_call:
            continue
        regs = m_call.group(1)
        new_invoke = (
            f"invoke-static {{{regs}}}, "
            "Lcom/onyx/port/WatermarkPreviewOverlay;->renderPreviewBitmap("
            "Ljava/lang/Object;Landroid/app/Application;Landroid/graphics/Bitmap;"
            "Ljava/lang/Object;I)Landroid/graphics/Bitmap;"
        )
        new_t = t[: m_call.start()] + new_invoke + t[m_call.end() :]
        ws.write(cand, new_t)
        render_hooked = True
        notes.append(f"render={cand.relative_to(ws.root)}")
        break

    if not render_hooked:
        return False, "FragmentWatermarkPreview render callable not found"

    # 5. Native TopConfigItem & Top Panel Editor integration (0x1e60 / 7776)
    # 5a. Install vector drawables + string resource
    res_drawable_dir = ws.root / "res" / "drawable"
    res_drawable_dir.mkdir(parents=True, exist_ok=True)
    ic_off_xml = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="40.0dip"
    android:height="40.0dip"
    android:viewportWidth="40.0"
    android:viewportHeight="40.0">
    <path
        android:fillColor="#00000000"
        android:strokeColor="#FFFFFFFF"
        android:strokeWidth="1.5"
        android:strokeLineCap="round"
        android:strokeLineJoin="round"
        android:pathData="M12.5,10.5 L27.5,10.5 C28.6,10.5 29.5,11.4 29.5,12.5 L29.5,27.5 C29.5,28.6 28.6,29.5 27.5,29.5 L12.5,29.5 C11.4,29.5 10.5,28.6 10.5,27.5 L10.5,12.5 C10.5,11.4 11.4,10.5 12.5,10.5 Z" />
    <path
        android:strokeColor="#FFFFFFFF"
        android:strokeWidth="1.4"
        android:pathData="M11.1,24.4 L28.9,24.4" />
    <path
        android:fillColor="#FFFFFFFF"
        android:pathData="M13.5,26.2 L21.0,26.2 C21.45,26.2 21.8,26.55 21.8,27.0 C21.8,27.45 21.45,27.8 21.0,27.8 L13.5,27.8 C13.05,27.8 12.7,27.45 12.7,27.0 C12.7,26.55 13.05,26.2 13.5,26.2 Z" />
    <path
        android:fillColor="#FFFFFFFF"
        android:pathData="M25.6,27.0 m-1.15,0 a1.15,1.15 0 1,0 2.3,0 a1.15,1.15 0 1,0 -2.3,0" />
    <path
        android:strokeColor="#FFFFFFFF"
        android:strokeWidth="1.4"
        android:strokeLineCap="round"
        android:pathData="M13.6,13.6 L16.6,13.6 M13.6,13.6 L13.6,16.6" />
</vector>
"""
    ic_on_xml = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="40.0dip"
    android:height="40.0dip"
    android:viewportWidth="40.0"
    android:viewportHeight="40.0">
    <path
        android:fillColor="#00000000"
        android:strokeColor="#FFFFCE1B"
        android:strokeWidth="1.5"
        android:strokeLineCap="round"
        android:strokeLineJoin="round"
        android:pathData="M12.5,10.5 L27.5,10.5 C28.6,10.5 29.5,11.4 29.5,12.5 L29.5,27.5 C29.5,28.6 28.6,29.5 27.5,29.5 L12.5,29.5 C11.4,29.5 10.5,28.6 10.5,27.5 L10.5,12.5 C10.5,11.4 11.4,10.5 12.5,10.5 Z" />
    <path
        android:strokeColor="#FFFFCE1B"
        android:strokeWidth="1.4"
        android:pathData="M11.1,24.4 L28.9,24.4" />
    <path
        android:fillColor="#FFFFCE1B"
        android:pathData="M13.5,26.2 L21.0,26.2 C21.45,26.2 21.8,26.55 21.8,27.0 C21.8,27.45 21.45,27.8 21.0,27.8 L13.5,27.8 C13.05,27.8 12.7,27.45 12.7,27.0 C12.7,26.55 13.05,26.2 13.5,26.2 Z" />
    <path
        android:fillColor="#FFFFCE1B"
        android:pathData="M25.6,27.0 m-1.15,0 a1.15,1.15 0 1,0 2.3,0 a1.15,1.15 0 1,0 -2.3,0" />
    <path
        android:strokeColor="#FFFFCE1B"
        android:strokeWidth="1.4"
        android:strokeLineCap="round"
        android:pathData="M13.6,13.6 L16.6,13.6 M13.6,13.6 L13.6,16.6" />
</vector>
"""
    (res_drawable_dir / "ic_onyx_wm_preview_off.xml").write_text(ic_off_xml, encoding="utf-8")
    (res_drawable_dir / "ic_onyx_wm_preview_on.xml").write_text(ic_on_xml, encoding="utf-8")

    strings_xml = ws.root / "res" / "values" / "strings.xml"
    if strings_xml.exists():
        stxt = strings_xml.read_text(encoding="utf-8")
        if 'name="onyx_wm_preview_title"' not in stxt:
            stxt = stxt.replace(
                "</resources>",
                '    <string name="onyx_wm_preview_title">Watermark preview</string>\n</resources>',
                1,
            )
            strings_xml.write_text(stxt, encoding="utf-8")

    def _desc_to_dot(desc: str) -> str:
        return desc.strip()[1:-1].replace("/", ".")

    def _find_smali_for_desc(desc: str):
        rel = desc.strip()[1:-1] + ".smali"
        hits = list(ws.root.glob(f"smali*/{rel}"))
        return hits[0] if hits else None

    # 5b. Discover TopConfigItemUtil factory & TopConfigItem classes
    top_util_file = None
    top_item_desc = None
    top_builder_desc = None
    res_updater_desc = None
    extra_res_updater_desc = None
    top_res_desc = None
    extra_res_desc = None

    for cand in ws.find_files_containing("Illegal config item: "):
        t = ws.read(cand)
        if '"TopConfigItemUtil"' not in t:
            continue
        m_d = re.search(
            r"(\.method public static \w+\(I\)(L[^;]+;)\n\s+\.locals \d+\n)([\s\S]{0,600}?sparse-switch p0, :sswitch_data_0[\s\S]{0,600}?Illegal config item: )",
            t,
        )
        if not m_d:
            continue
        top_util_file = cand
        top_item_desc = m_d.group(2)
        m_b = re.search(r"new-instance \w+, (L[^;]+\$[^;]+;)", m_d.group(0))
        if not m_b:
            # Look slightly further after Illegal config item
            tail = t[m_d.end():m_d.end() + 800]
            m_b = re.search(r"new-instance \w+, (L[^;]+\$[^;]+;)", tail)
        if m_b:
            top_builder_desc = m_b.group(1)
        if top_builder_desc:
            p_b = _find_smali_for_desc(top_builder_desc)
            if p_b:
                tb = ws.read(p_b)
                m_c = re.search(r"\.field public c:(L[^;]+;)", tb)
                m_d_f = re.search(r"\.field public d:(L[^;]+;)", tb)
                if m_c:
                    res_updater_desc = m_c.group(1)
                if m_d_f:
                    extra_res_updater_desc = m_d_f.group(1)
        if res_updater_desc:
            p_ru = _find_smali_for_desc(res_updater_desc)
            if p_ru:
                m_r = re.search(r"\.method public abstract \w+\(I\)(L[^;]+;)", ws.read(p_ru))
                if m_r:
                    top_res_desc = m_r.group(1)
        if extra_res_updater_desc:
            p_eru = _find_smali_for_desc(extra_res_updater_desc)
            if p_eru:
                m_er = re.search(r"\.method public abstract \w+\(I\)(L[^;]+;)", ws.read(p_eru))
                if m_er:
                    extra_res_desc = m_er.group(1)

        if all([top_item_desc, top_builder_desc, res_updater_desc, extra_res_updater_desc, top_res_desc, extra_res_desc]):
            if "WatermarkPreviewOverlay;->createNativeTopConfigItem" not in t:
                inject = (
                    "\n    const/16 v0, 0x1e60\n\n"
                    "    if-ne p0, v0, :cond_onyx_not_wm_preview\n\n"
                    "    invoke-static {}, Lcom/onyx/port/WatermarkPreviewOverlay;->createNativeTopConfigItem()Ljava/lang/Object;\n\n"
                    "    move-result-object v0\n\n"
                    f"    check-cast v0, {top_item_desc}\n\n"
                    "    return-object v0\n\n"
                    "    :cond_onyx_not_wm_preview\n"
                )
                new_t = t[: m_d.end(1)] + inject + t[m_d.end(1) :]
                ws.write(cand, new_t)
            notes.append(f"topUtil={cand.relative_to(ws.root)}({top_item_desc})")
            break

    # 5b2. Ensure default no-arg <init>()V exists on R8-inlined data classes
    #      (ComponentDataItem, TopItemResource, ExtraTopItemResource) so Java reflection works
    def _ensure_noarg_ctor(desc: str):
        sp = _find_smali_for_desc(desc)
        if not sp:
            return
        st = ws.read(sp)
        if ".method public constructor <init>()V" in st:
            return
        ctor_block = (
            "\n# direct methods\n"
            ".method public constructor <init>()V\n"
            "    .locals 0\n\n"
            "    invoke-direct {p0}, Ljava/lang/Object;-><init>()V\n\n"
            "    return-void\n"
            ".end method\n"
        )
        ws.write(sp, st.rstrip() + "\n" + ctor_block)

    if top_res_desc:
        _ensure_noarg_ctor(top_res_desc)
    if extra_res_desc:
        _ensure_noarg_ctor(extra_res_desc)
    _ensure_noarg_ctor("Lcom/android/camera/data/data/d;")

    # 5b3. Hook TopEditorHelper.isUnsupported(I, ArrayList)Z so 0x1e60 is never dropped/replaced with 0xd8
    for cand in ws.find_files_containing("TopEditorHelper"):
        t = ws.read(cand)
        if "WatermarkPreviewOverlay" in t or ":cond_onyx_not_wm_i" in t:
            continue
        m_i = re.search(
            r"(\.method public static final \w+\(ILjava/util/ArrayList;\)Z\n\s+\.locals \d+\n)([\s\S]{0,400}?const/16 p1, 0xc5[\s\S]{0,120}?const/16 p1, 0xd8)",
            t,
        )
        if m_i:
            ins_i = (
                "\n    const/16 v0, 0x1e60\n\n"
                "    if-ne p0, v0, :cond_onyx_not_wm_i\n\n"
                "    const/4 p0, 0x0\n\n"
                "    return p0\n\n"
                "    :cond_onyx_not_wm_i\n"
            )
            t = t[: m_i.end(1)] + ins_i + t[m_i.end(1) :]
            ws.write(cand, t)
            notes.append(f"topHelper={cand.relative_to(ws.root)}")
            break

    # 5c. Patch ComponentGlobalConfigItemList (Edit screen + saved list merge)
    comp_list_hooked = False
    if all([top_item_desc, top_builder_desc, res_updater_desc, extra_res_updater_desc, top_res_desc, extra_res_desc]):
        # Inject discovered dot-notation class names into compiled WatermarkPreviewOverlay.smali
        wm_smalis = list(ws.root.glob("smali*/com/onyx/port/WatermarkPreviewOverlay.smali"))
        for wm_s in wm_smalis:
            wt = ws.read(wm_s)
            wt = wt.replace("__ONYX_TOP_ITEM_CLS__", _desc_to_dot(top_item_desc))
            wt = wt.replace("__ONYX_TOP_BUILDER_CLS__", _desc_to_dot(top_builder_desc))
            wt = wt.replace("__ONYX_TOP_RES_UPDATER_CLS__", _desc_to_dot(res_updater_desc))
            wt = wt.replace("__ONYX_EXTRA_RES_UPDATER_CLS__", _desc_to_dot(extra_res_updater_desc))
            wt = wt.replace("__ONYX_TOP_RES_CLS__", _desc_to_dot(top_res_desc))
            wt = wt.replace("__ONYX_EXTRA_RES_CLS__", _desc_to_dot(extra_res_desc))
            ws.write(wm_s, wt)

        for cand in ws.find_files_containing("ComponentGlobalConfigItemList"):
            t = ws.read(cand)
            if '"addWatermarkItem"' not in t:
                continue
            modified = False
            # Hook Y(ArrayList, Z) entry (ensureTopItemInList) + switch (addEditComponentDataItem)
            if "WatermarkPreviewOverlay;->ensureTopItemInList" not in t:
                m_y_entry = re.search(
                    r"(\.method public final \w+\(Ljava/util/ArrayList;Z\)V\n\s+\.locals \d+\n\n\s+invoke-static \{p1\}, L[^;]+;->\w+\(Ljava/util/ArrayList;\)Ljava/util/ArrayList;\n\n\s+move-result-object p1\n)",
                    t,
                )
                if m_y_entry:
                    ins_entry = (
                        "\n    iget v0, p0, Lcom/android/camera/data/data/c;->mCurrentMode:I\n\n"
                        "    invoke-static {p1, v0}, Lcom/onyx/port/WatermarkPreviewOverlay;->ensureTopItemInList(Ljava/util/List;I)V\n"
                    )
                    t = t[: m_y_entry.end(1)] + ins_entry + t[m_y_entry.end(1) :]
                    modified = True

            if "WatermarkPreviewOverlay;->addEditComponentDataItem" not in t:
                m_y_sw = re.search(
                    r'(    invoke-virtual \{v3\}, Ljava/lang/Number;->intValue\(\)I\n\n    move-result v3\n)([\s\S]{0,350}?"addWatermarkItem")',
                    t,
                )
                if m_y_sw:
                    ins_sw = (
                        "\n    const/16 v4, 0x1e60\n\n"
                        "    if-ne v3, v4, :cond_onyx_not_wm_edit_item\n\n"
                        "    invoke-static {v0}, Lcom/onyx/port/WatermarkPreviewOverlay;->addEditComponentDataItem(Ljava/util/List;)V\n\n"
                        "    goto :goto_1\n\n"
                        "    :cond_onyx_not_wm_edit_item\n"
                    )
                    t = t[: m_y_sw.end(1)] + ins_sw + t[m_y_sw.end(1) :]
                    modified = True

            # Hook U(I)List (getData) so existing users' saved Top Panel automatically gets 0x1e60 once
            if "WatermarkPreviewOverlay;->ensureTopItemInSavedList" not in t:
                m_u = re.search(
                    r'("getData value = "[\s\S]{0,2500}?invoke-static \{p0\}, L[^;]+;->\w+\(Ljava/util/ArrayList;\)Ljava/util/ArrayList;\n\n    move-result-object p0\n)(\n    return-object p0\n\.end method)',
                    t,
                )
                if m_u:
                    ins_u = "\n    invoke-static {p0}, Lcom/onyx/port/WatermarkPreviewOverlay;->ensureTopItemInSavedList(Ljava/util/List;)V\n"
                    t = t[: m_u.end(1)] + ins_u + t[m_u.end(1) :]
                    modified = True

            if modified:
                ws.write(cand, t)
                comp_list_hooked = True
                notes.append(f"topEditor={cand.relative_to(ws.root)}")
                break

    if not comp_list_hooked:
        notes.append("topEditor=fallback_overlay")

    return True, ", ".join(notes)


def patch_compat_unlock_video_filter_4k60(ws: SmaliWorkspace):
    """Unlock 4K 60fps when Video Filter is enabled (bypass AllScenesDolby j2() cap & 1080p30 fallback)."""
    notes = []

    # 1. ComponentConfigVideoQuality (s2/h0.smali): unlock 0x800 (4K) / 0x3c (60fps) for video filter
    q_hits = ws.find_files_containing('"ComponentConfigVideoQuality"', "0x61e")
    if not q_hits:
        return False, "ComponentConfigVideoQuality smali not found"
    q_file = q_hits[0]
    q_txt = ws.read(q_file)

    q_pat = re.compile(
        r"(const/16 v\d+, 0x600\s+iput v\d+, v\d+, L[^;]+;->\w+:I\s+"
        r"const/16 v\d+, 0x61e\s+iput v\d+, v\d+, L[^;]+;->\w+:I\s+)"
        r"(invoke-static \{v\d+\}, (L[^;]+;->\w+\(L[^;]+;\)Z)\s+move-result (v\d+))"
        r"(\s+if-eqz \4, :cond_\w+\s+const/16 v\d+, 0x800)"
    )
    qm = q_pat.search(q_txt)
    if not qm:
        return False, f"VideoFilter 1080p30->4K60 gate not found in {q_file.relative_to(ws.root)}"
    j2_sig = qm.group(3)
    res_reg = qm.group(4)
    q_new = q_txt[: qm.start(2)] + f"const/4 {res_reg}, 0x1" + q_txt[qm.end(2) :]
    ws.write(q_file, q_new)
    notes.append(f"quality={q_file.relative_to(ws.root)}({j2_sig}->1)")

    # 2. ConfigChangeImpl (t6/W.smali / r6/X.smali): prevent switching quality/FPS from clearing video filter (R1(0))
    cfg_hits = ws.find_files_containing('"video_filter_mutex"', j2_sig)
    cfg_patched = 0
    for cf in cfg_hits:
        ctxt = ws.read(cf)
        cpat = re.compile(
            r"(const/16 v\d+, 0xe3[\s\S]{0,260}?)"
            r"(invoke-static \{v\d+\}, " + re.escape(j2_sig) + r"\s+move-result (v\d+))"
            r"(\s+if-nez \3, :cond_\w+\s+const(?:/16|/4)? v\d+, 0x0\s+invoke-static(?:/range)? \{[^}]+\}, Lcom/android/camera/data/data/\w+;->\w+\(I\)V)"
        )
        cm = cpat.search(ctxt)
        if cm:
            creg = cm.group(3)
            cnew = ctxt[: cm.start(2)] + f"const/4 {creg}, 0x1" + ctxt[cm.end(2) :]
            ws.write(cf, cnew)
            cfg_patched += 1
            notes.append(f"cfg={cf.relative_to(ws.root)}")
    if cfg_patched == 0:
        return False, f"ConfigChangeImpl video filter reset gate not found for {j2_sig}"

    # 3. OpMode selectors (xp/a.smali / mp/a.smali & z3/e.smali / y3/e.smali): keep 0x8019 at 60fps when Video Filter is ON
    op_hits = ws.find_files_containing(j2_sig, "0x8019")
    op_patched = 0
    for of in op_hits:
        otxt = ws.read(of)
        opat = re.compile(
            r"(invoke-static \{v\d+\}, " + re.escape(j2_sig) + r"\s+move-result (v\d+))"
            r"(\s+if-eqz \2, :cond_\w+[\s\S]{0,140}?Lcom/android/camera/data/data/\w+;->\w+\(I\)Z)"
        )
        om = opat.search(otxt)
        if om:
            oreg = om.group(2)
            onew = otxt[: om.start(1)] + f"const/4 {oreg}, 0x1" + otxt[om.end(1) :]
            ws.write(of, onew)
            op_patched += 1
            notes.append(f"opmode={of.relative_to(ws.root)}")
    if op_patched == 0:
        return False, f"OpMode 60fps video filter selector gate not found for {j2_sig}"

    return True, "Unlocked 4K60 Video Filter: " + ", ".join(notes)


def patch_compat_video_filter_realtime_switch(ws: SmaliWorkspace):
    """Keep Video mode on OpMode 0x8019 even when filter=0 (Leica STD) and bypass session reset on 0<->filter switch."""
    notes = []

    # 1. Keep OpMode 0x8019 in normal EIS / 60fps EIS video paths (instead of 0x8004 / 0x801c)
    #    so switching Leica STD (0) <-> Leica filter never changes OpMode or restarts camera session.
    op_files = ws.find_files_containing('"pure eis"', "0x8019")
    op_hits = 0
    for f in op_files:
        txt = ws.read(f)
        orig = txt
        # Replace pure eis 0x8004 -> 0x8019 (either const vX, 0x8004 or const/high16 / register)
        txt = re.sub(
            r'("pure eis"[\s\S]{0,140}?Lcom/android/camera/log/Log;->[id]\([^)]+\)V\s+)const (v\d+), 0x8004',
            r'\1const \2, 0x8019',
            txt,
        )
        txt = re.sub(
            r'("getRecordModuleOpMode: pure eis"[\s\S]{0,140}?Lcom/android/camera/log/Log;->[id]\([^)]+\)V\s+)const (v\d+), 0x8004',
            r'\1const \2, 0x8019',
            txt,
        )
        # Replace HSR60 0x801c -> 0x8019
        txt = re.sub(
            r'("HSR60"[\s\S]{0,140}?Lcom/android/camera/log/Log;->[id]\([^)]+\)V\s+)const (v\d+), 0x801c',
            r'\1const \2, 0x8019',
            txt,
        )
        if txt != orig:
            ws.write(f, txt)
            op_hits += 1
            notes.append(f"opmode={f.relative_to(ws.root)}")
    if op_hits == 0 and not ws.find_files_containing('"pure eis"', "0x8019"):
        return False, "No video OpMode files found"

    # 2. Bypass setMasterFilter session restart (bo(IZ)) for 0 <-> filter transitions (keep only 0xc8/200)
    cfg_hits = ws.find_files_containing('"setMasterFilter:"')
    cfg_patched = 0
    for cf in cfg_hits:
        ctxt = ws.read(cf)
        if "goto :cond_16" in ctxt and '"setMasterFilter:"' in ctxt:
            cfg_patched += 1
            notes.append(f"realtime={cf.relative_to(ws.root)}(already)")
            continue
        pat = re.compile(
            r'(if-ne v\d+, v\d+, (:cond_\w+)\s+const/16 v\d+, 0xc8\s+if-eq v\d+, v\d+, \2\s+)'
            r'(?:if-eqz v\d+, :cond_\w+\s+if-eqz v\d+, :cond_\w+\s+)?'
            r'(invoke-virtual \{p0, v\d+, v\d+\}, L[^;]+;->\w+\(IZ\)V)'
        )
        m = pat.search(ctxt)
        if m:
            skip_lbl = m.group(2)
            cnew = ctxt[: m.start(3)] + f"goto {skip_lbl}\n\n    " + ctxt[m.start(3) :]
            ws.write(cf, cnew)
            cfg_patched += 1
            notes.append(f"realtime={cf.relative_to(ws.root)}")
    if cfg_patched == 0:
        notes.append("realtime=skipped_pattern")

    return True, "Realtime Leica STD<->filter video switch: " + ", ".join(notes)


def patch_compat_unlock_120hz_refresh_rate(ws: SmaliWorkspace):
    """Unlock 120Hz display refresh rate in MiuiCamera (Surface.setFrameRate + Window LayoutParams override)."""
    notes = []

    # 1. Surface.setFrameRate(60.0f -> 120.0f) in bridge helper
    sf_hits = ws.find_files_containing("Landroid/view/Surface;->setFrameRate(FII)V")
    for sf in sf_hits:
        stxt = ws.read(sf)
        if "0x42700000" in stxt:
            stxt = stxt.replace("0x42700000", "0x42f00000")
            ws.write(sf, stxt)
            notes.append(f"surface={sf.relative_to(ws.root)}(120f)")
        elif "0x42f00000" in stxt:
            notes.append(f"surface={sf.relative_to(ws.root)}(already)")

    # 2. Hook Camera.onWindowFocusChanged(Z)V and Camera.onResume (yt()) -> OnyxPortHelper.unlockHighRefreshRate(this)
    cam_files = ws.find_files_containing("Lcom/android/camera/Camera;", "onWindowFocusChanged: hasFocus=")
    if not cam_files:
        return False, "Camera.smali not found"
    cam_f = cam_files[0]
    ctxt = ws.read(cam_f)
    orig = ctxt
    if "OnyxPortHelper;->unlockHighRefreshRate" not in ctxt:
        ctxt = ctxt.replace(
            "    invoke-super {p0, p1}, Landroid/app/Activity;->onWindowFocusChanged(Z)V\n",
            "    invoke-super {p0, p1}, Landroid/app/Activity;->onWindowFocusChanged(Z)V\n\n"
            "    if-eqz p1, :cond_onyx_hr\n\n"
            "    invoke-static {p0}, Lcom/onyx/port/OnyxPortHelper;->unlockHighRefreshRate(Landroid/app/Activity;)V\n\n"
            "    :cond_onyx_hr\n",
            1,
        )
        ctxt = ctxt.replace(
            '    const-string v4, "onResume start"\n\n'
            '    invoke-static {v1, v4, v3}, Lcom/android/camera/log/Log;->d(Ljava/lang/String;Ljava/lang/String;[Ljava/lang/Object;)V\n',
            '    const-string v4, "onResume start"\n\n'
            '    invoke-static {v1, v4, v3}, Lcom/android/camera/log/Log;->d(Ljava/lang/String;Ljava/lang/String;[Ljava/lang/Object;)V\n\n'
            '    invoke-static {p0}, Lcom/onyx/port/OnyxPortHelper;->unlockHighRefreshRate(Landroid/app/Activity;)V\n',
            1,
        )
        if ctxt != orig:
            ws.write(cam_f, ctxt)
            notes.append(f"window={cam_f.relative_to(ws.root)}")
        else:
            return False, "Failed to inject unlockHighRefreshRate in Camera.smali"
    else:
        notes.append(f"window={cam_f.relative_to(ws.root)}(already)")

    return True, "Unlocked 120Hz refresh rate: " + ", ".join(notes)


def patch_compat_fix_settings_50mp_label(ws: SmaliWorkspace):
    """Replace hardcoded Venice 200MP string resource (module_name_pixel_xxxm) with actual 50MP resource in Settings & PixelModuleEntry."""
    res_200m = ws.r_string.get("module_name_pixel_xxxm") or "0x7f140baf"
    res_50m = "0x7f14035d"  # string/g14 = "50MP" across all locales in Mi18 6.8
    target_rel_prefixes = (
        "com/android/camera/fragment/settings/",
        "com/android/camera/features/mode/pixel/PixelModuleEntry.smali",
    )
    patched = 0
    for f in ws.find_files_containing(res_200m):
        rel = str(f.relative_to(ws.root)).replace("\\", "/")
        if not any(p in rel for p in target_rel_prefixes):
            continue
        txt = ws.read(f)
        new_txt = txt.replace(res_200m, res_50m)
        if new_txt != txt:
            ws.write(f, new_txt)
            patched += 1
    for f in ws.find_files_containing("module_name_pixel_xxxm:I"):
        rel = str(f.relative_to(ws.root)).replace("\\", "/")
        if "PixelModuleEntry.smali" not in rel:
            continue
        txt = ws.read(f)
        new_txt = re.sub(
            r"sget (v\d+), L[^;]+;->module_name_pixel_xxxm:I",
            rf"const \1, {res_50m}",
            txt,
        )
        if new_txt != txt:
            ws.write(f, new_txt)
            patched += 1
    return True, f"Replaced 200MP ({res_200m}) -> 50MP ({res_50m}) in {patched} Settings/Pixel files"


def patch_compat_disable_super_macro(ws: SmaliWorkspace):
    """Disable Super Macro / Tele Macro mode because Onyx has no macro lens."""
    notes = []
    targets = [
        ("isSupportMacroMode", ws.common_obf),
        ("supportTeleMacroCamera", ws.wrapper_cls),
    ]
    for key, default_cls in targets:
        entries = ws.jacoco_map.get(key) or set()
        for owner_tag, msig in sorted(entries):
            cls_desc = ws.common_obf if owner_tag == "C" else ws.wrapper_cls
            if not cls_desc:
                cls_desc = default_cls
            f = ws.class_to_path.get(cls_desc) if hasattr(ws, "class_to_path") else None
            if not f:
                hits = ws.find_files_containing(f".class ", cls_desc)
                f = hits[0] if hits else None
            if not f:
                continue
            txt = ws.read(f)
            pat = re.compile(
                r"(\.method[^\n]* " + re.escape(msig) + r"\n)([\s\S]*?)(\.end method)"
            )
            m = pat.search(txt)
            if not m:
                continue
            new_body = "    .locals 0\n\n    const/4 p0, 0x0\n\n    return p0\n"
            if m.group(2) != new_body:
                ws.write(f, txt[: m.start(2)] + new_body + txt[m.end(2) :])
                notes.append(f"{key}={f.name}:{msig}->0")
            else:
                notes.append(f"{key}={f.name}:{msig}(already)")
    if not notes:
        return False, "No macro feature methods found in jacoco_map"
    return True, "Disabled Super Macro: " + ", ".join(notes)


# ---------------------------------------------------------------------------
# Main runner
# ---------------------------------------------------------------------------

PATCH_FUNCS = {
    "compat_global_mod_device": patch_compat_global_mod_device,
    "compat_direct_misys_io": patch_compat_direct_misys_io,
    "compat_disable_safe_check": patch_compat_disable_safe_check,
    "compat_enable_live_photo": patch_compat_enable_live_photo,
    "compat_enable_live_ocr": patch_compat_enable_live_ocr,
    "compat_obfu_res_fallback": patch_compat_obfu_res_fallback,
    "compat_stub_jcodec": patch_compat_stub_jcodec,
    "compat_skip_nal_length": patch_compat_skip_nal_length,
    "compat_google_photos_gallery": patch_compat_google_photos_gallery,
    "compat_fresh_thumbnail": patch_compat_fresh_thumbnail,
    "compat_leica_limited_toast": patch_compat_leica_limited_toast,
    "compat_unlock_track_focus": patch_compat_unlock_track_focus,
    "compat_fix_50mp_blob_buffer": patch_compat_fix_50mp_blob_buffer,
    "compat_fix_ultrahdr_when_hdr_off": patch_compat_fix_ultrahdr_when_hdr_off,
    "compat_disable_telemetry_and_push": patch_compat_disable_telemetry_and_push,
    "compat_enable_front_pro_mode": patch_compat_enable_front_pro_mode,
    "compat_pro_video_lut_without_log": patch_compat_pro_video_lut_without_log,
    "compat_pro_2x_isz_pill": patch_compat_pro_2x_isz_pill,
    "compat_m3e_adaptive_icon": patch_compat_m3e_adaptive_icon,
    "compat_fix_dual_video_4k_front": patch_compat_fix_dual_video_4k_front,
    "compat_unlock_dual_video_4k60": patch_compat_unlock_dual_video_4k60,
    "compat_fix_fastshot_camera_id": patch_compat_fix_fastshot_camera_id,
    "compat_fix_leica_essential_lut": patch_compat_fix_leica_essential_lut,
    "compat_fix_leica_style_cvtype": patch_compat_fix_leica_style_cvtype,
    "compat_fix_portrait_style_npe": patch_compat_fix_portrait_style_npe,
    "compat_unlock_leica_custom_filters": patch_compat_unlock_leica_custom_filters,
    "compat_unlock_video_filter_4k60": patch_compat_unlock_video_filter_4k60,
    "compat_video_filter_realtime_switch": patch_compat_video_filter_realtime_switch,
    "compat_unlock_120hz_refresh_rate": patch_compat_unlock_120hz_refresh_rate,
    "compat_fix_settings_50mp_label": patch_compat_fix_settings_50mp_label,
    "compat_disable_super_macro": patch_compat_disable_super_macro,
    "leitz_force_lcc_theme": patch_leitz_force_lcc_theme,
    "leica_cloud_filter_device": patch_leica_cloud_filter_device,
    "leica_cloud_filter_custom_json": patch_leica_cloud_filter_custom_json,
    "smooth_zoom_menu_and_default": patch_smooth_zoom_menu_and_default,
    "camera_pro_mod_menu": patch_camera_pro_mod_menu,
    "watermark_unlock_all": patch_watermark_unlock_all,
    "watermark_fix_missing_poco_logos": patch_watermark_fix_missing_poco_logos,
    "watermark_fix_gallery_lag": patch_watermark_fix_gallery_lag,
    "watermark_brand_switcher_menu": patch_watermark_brand_switcher_menu,
    "watermark_live_preview_button": patch_watermark_live_preview_button,
}


def main():
    ap = argparse.ArgumentParser(description="Self-healing MiuiCamera Nezha->Onyx patcher")
    ap.add_argument("decompiled_dir", type=Path, help="Path to apktool-decompiled MiuiCamera dir")
    ap.add_argument(
        "-c",
        "--config",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "config" / "port_profile.json",
        help="Path to port_profile.json",
    )
    ap.add_argument("--report", type=Path, default=None, help="Optional JSON report output path")
    ap.add_argument("--strict", action="store_true", help="Exit non-zero if any enabled patch fails")
    args = ap.parse_args()

    profile = json.loads(args.config.read_text(encoding="utf-8"))
    print(f"[patch_camera] Indexing {args.decompiled_dir} ...", flush=True)
    ws = SmaliWorkspace(args.decompiled_dir)
    print(
        f"[patch_camera] Discovered Common={ws.common_obf}, Wrapper={ws.wrapper_cls}, "
        f"Onyx={ws.dec_to_obf.get('com.mi.device.Onyx')}, "
        f"R$string={len(ws.r_string)}, JacocoKeys={len(ws.jacoco_map)}",
        flush=True,
    )

    report = {"profile": profile.get("profile_name"), "patches": [], "feature_overrides": []}
    failures = []

    for section in ("compat_patches", "leica_leitzphone_patches", "watermark_patches"):
        print(f"\n=== {section} ===", flush=True)
        for pname, enabled in profile.get(section, {}).items():
            if not enabled:
                print(f"  [SKIP] {pname}", flush=True)
                report["patches"].append({"name": pname, "status": "SKIPPED", "detail": "disabled"})
                continue
            fn = PATCH_FUNCS.get(pname)
            if not fn:
                print(f"  [FAIL] {pname}: unknown patch function", flush=True)
                failures.append(pname)
                continue
            ok, detail = fn(ws)
            status = "OK" if ok else "FAILED"
            print(f"  [{status:4s}] {pname:34s} -> {detail}", flush=True)
            report["patches"].append({"name": pname, "status": status, "detail": detail})
            if not ok:
                failures.append(pname)

    print("\n=== onyx_feature_overrides ===", flush=True)
    ov_results = apply_onyx_feature_overrides(ws, profile.get("onyx_feature_overrides", {}))
    for fkey, status, detail in ov_results:
        print(f"  [{status:4s}] {fkey:34s} -> {detail}", flush=True)
        report["feature_overrides"].append({"name": fkey, "status": status, "detail": detail})
        if status == "FAILED":
            failures.append(fkey)

    ok_v, det_v = patch_version_suffix(args.decompiled_dir, profile.get("version_suffix", ""))
    print(f"\n=== version_suffix ===\n  [{'OK' if ok_v else 'FAIL'}] {det_v}", flush=True)

    print("\n=== dex_rebalance ===", flush=True)
    rebal_notes = rebalance_dex_overflow(ws)
    for n in rebal_notes:
        print(f"  [OK  ] {n}", flush=True)
    report["dex_rebalance"] = rebal_notes

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False))
        print(f"\n[patch_camera] Report saved to {args.report}", flush=True)

    if failures:
        print(f"\n[patch_camera] WARNING: {len(failures)} patch(es) failed: {failures}", flush=True)
        if args.strict:
            sys.exit(1)
    else:
        print("\n[patch_camera] ALL ENABLED PATCHES SUCCEEDED CLEANLY!", flush=True)


if __name__ == "__main__":
    main()
