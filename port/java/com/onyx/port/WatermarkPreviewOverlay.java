// Copyright (C) 2026 IRedDragonICY
// SPDX-License-Identifier: LicenseRef-NonCommercial-ShareAlike

package com.onyx.port;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Application;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewTreeObserver;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.RelativeLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.lang.ref.WeakReference;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.List;

/**
 * Live Watermark Preview top-bar toggle button + native FragmentWatermarkPreview bridge.
 *
 * Places a compact toggle icon on MainTopBarLayout right to the left of the Leica
 * Vibrant/Authentic button. When enabled, unlocks MiuiCamera's native
 * FragmentWatermarkPreview renderer for ALL active watermarks (Leica, Classic, Film,
 * Disney, Tag, Custom), punches a crystal-clear transparent viewfinder hole for
 * outer-frame watermarks, and edge-pins borders 1:1 to the viewfinder rect.
 */
public final class WatermarkPreviewOverlay {
    private static final String TAG = "OnyxWmPreview";
    private static final String BTN_TAG = "onyx_wm_preview_btn";
    private static final String HUD_PILL_TAG = "onyx_wm_off_hud_pill";
    public static final int NATIVE_CONFIG_ITEM_ID = 0x1e60; // 7776
    private static final int EMPTY_SLOT_ID = 0xd8; // 216
    private static final int WATERMARK_ITEM_ID = 0xdf; // 223
    private static final int LEICA_STYLE_ITEM_ID = 0xbe; // 190
    private static final String CLS_TOP_ITEM = "__ONYX_TOP_ITEM_CLS__";
    private static final String CLS_TOP_BUILDER = "__ONYX_TOP_BUILDER_CLS__";
    private static final String CLS_TOP_RES_UPDATER = "__ONYX_TOP_RES_UPDATER_CLS__";
    private static final String CLS_EXTRA_RES_UPDATER = "__ONYX_EXTRA_RES_UPDATER_CLS__";
    private static final String CLS_TOP_RES = "__ONYX_TOP_RES_CLS__";
    private static final String CLS_EXTRA_RES = "__ONYX_EXTRA_RES_CLS__";
    private static final String PREF_ENABLED = "pref_port_wm_live_preview";
    private static final String PREF_ALPHA = "pref_port_wm_preview_alpha"; // 0=100%, 1=80%, 2=55%
    private static final int CHROMA_KEY = 0xFFFE01FD;

    private static boolean sInit;
    private static boolean sEnabled;
    private static int sAlphaMode; // 0=1.00f, 1=0.80f, 2=0.55f

    private static WeakReference<Object> sPreviewFragment = new WeakReference<>(null);
    private static WeakReference<View> sPreviewRoot = new WeakReference<>(null);
    private static WeakReference<ImageView> sActiveButton = new WeakReference<>(null);
    private static WeakReference<ViewGroup> sTopBarLayout = new WeakReference<>(null);
    private static WeakReference<View> sNativeTopView = new WeakReference<>(null);
    private static WeakReference<View> sRotationAnchor = new WeakReference<>(null);
    private static WeakReference<View> sHudPill = new WeakReference<>(null);
    private static Runnable sHudDismissTask;
    private static String sRefreshMethodName = "ac";
    private static volatile Method sCachedRenderMethod;
    private static final Handler sMainHandler = new Handler(Looper.getMainLooper());

    private WatermarkPreviewOverlay() {}

    private static void ensureInit() {
        if (!sInit) {
            SharedPreferences p = OnyxPortHelper.getPrefs();
            if (p != null) {
                sEnabled = p.getBoolean(PREF_ENABLED, false);
                sAlphaMode = p.getInt(PREF_ALPHA, 0);
            }
            sInit = true;
        }
    }

    public static boolean isEnabled() {
        ensureInit();
        return sEnabled;
    }

    public static void setEnabled(boolean enabled) {
        sEnabled = enabled;
        sInit = true;
        SharedPreferences p = OnyxPortHelper.getPrefs();
        if (p != null) {
            p.edit().putBoolean(PREF_ENABLED, enabled).apply();
        }
    }

    public static float getPreviewAlpha() {
        ensureInit();
        if (sAlphaMode == 1) return 0.80f;
        if (sAlphaMode == 2) return 0.55f;
        return 1.00f;
    }

    private static void setAlphaMode(int mode) {
        sAlphaMode = mode;
        sInit = true;
        SharedPreferences p = OnyxPortHelper.getPrefs();
        if (p != null) {
            p.edit().putInt(PREF_ALPHA, mode).apply();
        }
        applyPreviewImageStyle();
    }

    /**
     * Hooked from FragmentWatermarkPreview.initView(View).
     */
    public static void registerPreviewFragment(Object fragment, View rootView, String refreshMethodName) {
        sPreviewFragment = new WeakReference<>(fragment);
        sPreviewRoot = new WeakReference<>(rootView);
        if (refreshMethodName != null && !refreshMethodName.isEmpty()) {
            sRefreshMethodName = refreshMethodName;
        }
        applyPreviewImageStyle();
        if (isEnabled()) {
            sMainHandler.postDelayed(WatermarkPreviewOverlay::refreshNativePreview, 120L);
        }
    }

    private static void applyPreviewImageStyle() {
        View root = sPreviewRoot.get();
        if (root == null) return;
        try {
            Context ctx = root.getContext();
            int id = ctx.getResources().getIdentifier("preview_watermark", "id", ctx.getPackageName());
            View iv = (id != 0) ? root.findViewById(id) : null;
            if (iv instanceof ImageView) {
                ImageView img = (ImageView) iv;
                img.setAlpha(getPreviewAlpha());
                img.setScaleType(ImageView.ScaleType.FIT_XY);
                ViewGroup.LayoutParams lp = img.getLayoutParams();
                if (lp != null && (lp.width != ViewGroup.LayoutParams.MATCH_PARENT
                        || lp.height != ViewGroup.LayoutParams.MATCH_PARENT)) {
                    lp.width = ViewGroup.LayoutParams.MATCH_PARENT;
                    lp.height = ViewGroup.LayoutParams.MATCH_PARENT;
                    img.setLayoutParams(lp);
                }
            }
        } catch (Throwable ignored) {}
    }

    /**
     * Triggers MiuiCamera's native FragmentWatermarkPreview.updateWatermarkContent()
     * so the exact currently-selected watermark is rendered or hidden immediately.
     */
    public static void refreshNativePreview() {
        sMainHandler.post(() -> {
            applyPreviewImageStyle();
            Object frag = sPreviewFragment.get();
            if (frag == null) {
                Log.w(TAG, "refreshNativePreview: FragmentWatermarkPreview not registered yet");
                return;
            }
            try {
                Method m = frag.getClass().getMethod(sRefreshMethodName);
                m.setAccessible(true);
                m.invoke(frag);
            } catch (Throwable t) {
                Log.e(TAG, "refreshNativePreview failed on " + sRefreshMethodName, t);
            }
        });
    }

    // -------------------------------------------------------------------------
    // Native Preview Renderer Wrapper (1:1 Edge-Pinned + True Transparent Hole)
    // -------------------------------------------------------------------------

    private static Method findRenderMethod(Class<?> wmCls, Class<?> modeCls) {
        Method m = sCachedRenderMethod;
        if (m != null && m.getDeclaringClass().isAssignableFrom(wmCls)) {
            return m;
        }
        for (Method cand : wmCls.getDeclaredMethods()) {
            if (cand.getReturnType() != Bitmap.class) continue;
            Class<?>[] pt = cand.getParameterTypes();
            if (pt.length == 4
                    && Application.class.isAssignableFrom(pt[0])
                    && pt[1] == Bitmap.class
                    && pt[2].isAssignableFrom(modeCls)
                    && pt[3] == int.class) {
                cand.setAccessible(true);
                sCachedRenderMethod = cand;
                return cand;
            }
        }
        return null;
    }

    /**
     * Wraps com.xiaomi.cam.watermark.a.c(Application, Bitmap, LAs/b;, int) inside
     * FragmentWatermarkPreview's background render callable.
     *
     * 1. Runs native render on transparent src bitmap first (pristine AA for in-frame watermarks).
     * 2. If the watermark is an outer-frame ("position":"out") that painted an opaque
     *    background box over the photo area, re-renders with a unique chroma-key sentinel
     *    to punch out the exact photo hole to 100% transparent (0x00000000).
     * 3. Edge-pins all borders cleanly to exact (viewW x viewH) at uniform 1:1 scale so
     *    there are ZERO side gaps and ZERO aspect distortion.
     */
    public static Bitmap renderPreviewBitmap(
            Object wm,
            Application app,
            Bitmap src,
            Object modeEnum,
            int rotation) {
        if (wm == null || app == null || src == null || src.isRecycled()) return null;
        try {
            Method renderMethod = findRenderMethod(wm.getClass(), modeEnum.getClass());
            if (renderMethod == null) {
                Log.e(TAG, "renderPreviewBitmap: render method not found on " + wm.getClass().getName());
                return null;
            }

            final int viewW = src.getWidth();
            final int viewH = src.getHeight();
            if (viewW <= 0 || viewH <= 0) return null;

            // Pass 1: transparent input (best quality for in-frame overlays like Disney/Tag)
            src.eraseColor(Color.TRANSPARENT);
            Bitmap out1 = (Bitmap) renderMethod.invoke(wm, app, src, modeEnum, rotation);
            if (out1 == null || out1.isRecycled()) return null;

            int outW = out1.getWidth();
            int outH = out1.getHeight();

            // Check if the photo center area is opaque (outer frame painted solid bg over hole)
            boolean centerOpaque = isCenterAreaOpaque(out1);

            if (!centerOpaque && outW == viewW && outH == viewH) {
                // Pure in-frame overlay with exact 1:1 viewfinder dimensions
                return out1;
            }

            Bitmap workBmp = out1;
            boolean usedChromaKey = false;

            if (centerOpaque) {
                // Pass 2: chroma-key sentinel to locate & punch exact photo hole
                src.eraseColor(CHROMA_KEY);
                Bitmap out2 = (Bitmap) renderMethod.invoke(wm, app, src, modeEnum, rotation);
                src.eraseColor(Color.TRANSPARENT);
                if (out2 != null && !out2.isRecycled()) {
                    if (out1 != src) {
                        try { out1.recycle(); } catch (Throwable ignored) {}
                    }
                    workBmp = out2;
                    usedChromaKey = true;
                }
            }

            Bitmap fitted = punchHoleAndFit1to1(workBmp, viewW, viewH, usedChromaKey);
            if (fitted != workBmp && workBmp != src) {
                try { workBmp.recycle(); } catch (Throwable ignored) {}
            }
            return fitted;
        } catch (Throwable t) {
            Log.e(TAG, "renderPreviewBitmap failed", t);
            return null;
        }
    }

    private static boolean isCenterAreaOpaque(Bitmap bmp) {
        int w = bmp.getWidth();
        int h = bmp.getHeight();
        if (w < 8 || h < 8) return false;
        int opaqueSamples = 0;
        int[] xs = { w / 3, w / 2, (w * 2) / 3 };
        int[] ys = { h / 4, h / 2, (h * 2) / 3 };
        for (int y : ys) {
            for (int x : xs) {
                if (((bmp.getPixel(x, y) >>> 24) & 0xFF) > 200) {
                    opaqueSamples++;
                }
            }
        }
        return opaqueSamples >= 5;
    }

    private static boolean isChromaPixel(int px) {
        if (px == CHROMA_KEY) return true;
        int a = (px >>> 24) & 0xFF;
        if (a < 240) return false;
        int r = (px >>> 16) & 0xFF;
        int g = (px >>> 8) & 0xFF;
        int b = px & 0xFF;
        return (r >= 246 && g <= 12 && b >= 245);
    }

    private static boolean isChromaFringe(int px) {
        int a = (px >>> 24) & 0xFF;
        if (a == 0) return false;
        int r = (px >>> 16) & 0xFF;
        int g = (px >>> 8) & 0xFF;
        int b = px & 0xFF;
        return (r >= 170 && b >= 170 && g <= 45 && (r - g) >= 130 && (b - g) >= 130);
    }

    private static Bitmap punchHoleAndFit1to1(Bitmap bmp, int viewW, int viewH, boolean chromaKey) {
        int outW = bmp.getWidth();
        int outH = bmp.getHeight();
        int[] pixels = new int[outW * outH];
        bmp.getPixels(pixels, 0, outW, 0, 0, outW, outH);

        int holeL = outW;
        int holeT = outH;
        int holeR = -1;
        int holeB = -1;

        if (chromaKey) {
            for (int y = 0; y < outH; y++) {
                int row = y * outW;
                for (int x = 0; x < outW; x++) {
                    int px = pixels[row + x];
                    if (isChromaPixel(px)) {
                        pixels[row + x] = 0;
                        if (x < holeL) holeL = x;
                        if (x > holeR) holeR = x;
                        if (y < holeT) holeT = y;
                        if (y > holeB) holeB = y;
                    }
                }
            }
            // Strip any 1-2px magenta anti-aliased fringe along the detected hole boundary
            if (holeR >= holeL && holeB >= holeT) {
                int y0 = Math.max(0, holeT - 2);
                int y1 = Math.min(outH - 1, holeB + 2);
                int x0 = Math.max(0, holeL - 2);
                int x1 = Math.min(outW - 1, holeR + 2);
                for (int y = y0; y <= y1; y++) {
                    int row = y * outW;
                    for (int x = x0; x <= x1; x++) {
                        if (isChromaFringe(pixels[row + x])) {
                            pixels[row + x] = 0;
                        }
                    }
                }
            }
        } else {
            // Find existing transparent hole bounds
            for (int y = 0; y < outH; y++) {
                int row = y * outW;
                for (int x = 0; x < outW; x++) {
                    if (((pixels[row + x] >>> 24) & 0xFF) == 0) {
                        if (x < holeL) holeL = x;
                        if (x > holeR) holeR = x;
                        if (y < holeT) holeT = y;
                        if (y > holeB) holeB = y;
                    }
                }
            }
        }

        Bitmap clean = Bitmap.createBitmap(outW, outH, Bitmap.Config.ARGB_8888);
        clean.setPixels(pixels, 0, outW, 0, 0, outW, outH);

        // Already exact 1:1 dimensions after punching hole
        if (outW == viewW && outH == viewH) {
            return clean;
        }

        // Edge-pin all 4 border strips to exact (viewW x viewH) at uniform width scale
        // so there is ZERO side gap and ZERO distortion of logos/text.
        Bitmap result = Bitmap.createBitmap(viewW, viewH, Bitmap.Config.ARGB_8888);
        Canvas canvas = new Canvas(result);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);

        if (holeR < holeL || holeB < holeT) {
            // Fallback: scale to full width, bottom-aligned
            float s = viewW / (float) outW;
            int scaledH = Math.round(outH * s);
            canvas.drawBitmap(clean, null, new Rect(0, viewH - scaledH, viewW, viewH), p);
            clean.recycle();
            return result;
        }

        float s = viewW / (float) outW;
        int srcTopH = holeT;
        int srcBotY = holeB + 1;
        int srcBotH = outH - srcBotY;
        int srcLeftW = holeL;
        int srcRightX = holeR + 1;
        int srcRightW = outW - srcRightX;

        int dstTopH = Math.min(viewH / 3, Math.round(srcTopH * s));
        int dstBotH = Math.min(viewH / 2, Math.round(srcBotH * s));
        int dstLeftW = Math.min(viewW / 4, Math.round(srcLeftW * s));
        int dstRightW = Math.min(viewW / 4, Math.round(srcRightW * s));

        // 1. Top border (flush to top, full width)
        if (srcTopH > 0 && dstTopH > 0) {
            canvas.drawBitmap(
                    clean,
                    new Rect(0, 0, outW, srcTopH),
                    new Rect(0, 0, viewW, dstTopH),
                    p);
        }

        // 2. Bottom border (flush to bottom, full width, exact 1:1 aspect ratio)
        if (srcBotH > 0 && dstBotH > 0) {
            canvas.drawBitmap(
                    clean,
                    new Rect(0, srcBotY, outW, outH),
                    new Rect(0, viewH - dstBotH, viewW, viewH),
                    p);
        }

        // 3. Left border (flush to left, between top & bottom borders)
        if (srcLeftW > 0 && dstLeftW > 0) {
            canvas.drawBitmap(
                    clean,
                    new Rect(0, srcTopH, srcLeftW, srcBotY),
                    new Rect(0, dstTopH, dstLeftW, viewH - dstBotH),
                    p);
        }

        // 4. Right border (flush to right, between top & bottom borders)
        if (srcRightW > 0 && dstRightW > 0) {
            canvas.drawBitmap(
                    clean,
                    new Rect(srcRightX, srcTopH, outW, srcBotY),
                    new Rect(viewW - dstRightW, dstTopH, viewW, viewH - dstBotH),
                    p);
        }

        // 5. Inner overlay pixels (if any watermark element sits inside the photo hole)
        if (srcRightX > srcLeftW && srcBotY > srcTopH) {
            canvas.drawBitmap(
                    clean,
                    new Rect(srcLeftW, srcTopH, srcRightX, srcBotY),
                    new Rect(dstLeftW, dstTopH, viewW - dstRightW, viewH - dstBotH),
                    p);
        }

        clean.recycle();
        return result;
    }

    // -------------------------------------------------------------------------
    // Top-Bar Toggle Button Attachment & Positioning
    // -------------------------------------------------------------------------

    private static boolean isNativeTopItemConfigured() {
        return !CLS_TOP_ITEM.startsWith("__ONYX_");
    }

    public static void attach(ViewGroup topBarLayout) {
        if (topBarLayout == null) return;
        try {
            sTopBarLayout = new WeakReference<>(topBarLayout);
            if (isNativeTopItemConfigured()) {
                View stale = topBarLayout.findViewWithTag(BTN_TAG);
                if (stale != null) detachViewSafe(stale);
                TimemarkManager.attachHost(topBarLayout);
                return;
            }
            View existing = topBarLayout.findViewWithTag(BTN_TAG);
            if (existing instanceof ImageView) {
                float d = topBarLayout.getResources().getDisplayMetrics().density;
                ((ImageView) existing).setImageDrawable(new PreviewToggleDrawable(d, isAnyPreviewActive()));
                sActiveButton = new WeakReference<>((ImageView) existing);
                TimemarkManager.attachHost(topBarLayout);
                return;
            }

            final Context ctx = topBarLayout.getContext();
            final float density = ctx.getResources().getDisplayMetrics().density;
            final int btnSize = Math.round(36f * density);

            final ImageView btn = new ImageView(ctx);
            btn.setTag(BTN_TAG);
            btn.setContentDescription("Watermark Preview");
            btn.setScaleType(ImageView.ScaleType.CENTER_INSIDE);
            btn.setImageDrawable(new PreviewToggleDrawable(density, isAnyPreviewActive()));
            btn.setClickable(true);
            btn.setFocusable(false);

            RelativeLayout.LayoutParams lp = new RelativeLayout.LayoutParams(btnSize, btnSize);
            lp.addRule(RelativeLayout.CENTER_VERTICAL, RelativeLayout.TRUE);
            lp.addRule(RelativeLayout.ALIGN_PARENT_END, RelativeLayout.TRUE);
            lp.setMarginEnd(Math.round(56f * density));
            btn.setLayoutParams(lp);

            btn.setOnClickListener(v -> {
                boolean next = !isEnabled();
                if (next && !isSystemWatermarkEnabled(ctx)) {
                    setEnabled(false);
                    btn.setImageDrawable(new PreviewToggleDrawable(density, isAnyPreviewActive()));
                    refreshNativePreview();
                    showWatermarkOffHudPill(topBarLayout, ctx, density);
                    return;
                }
                dismissHudPill(false);
                setEnabled(next);
                btn.setImageDrawable(new PreviewToggleDrawable(density, isAnyPreviewActive()));
                refreshNativePreview();
            });

            btn.setOnLongClickListener(v -> {
                dismissHudPill(false);
                showQuickOptionsDialog(ctx, density);
                return true;
            });

            topBarLayout.addView(btn);
            sActiveButton = new WeakReference<>(btn);
            TimemarkManager.attachHost(topBarLayout);

            final String pkg = ctx.getPackageName();
            final int idTopBarView = ctx.getResources().getIdentifier("top_bar_view", "id", pkg);
            final int idExpandView = ctx.getResources().getIdentifier("top_bar_expand_view", "id", pkg);
            final int idMenuIndicator = ctx.getResources().getIdentifier("menu_indicator", "id", pkg);

            final Runnable reposition = () -> positionButtonNextToLeica(
                    topBarLayout, btn, idTopBarView, idExpandView, idMenuIndicator, btnSize, density);

            topBarLayout.getViewTreeObserver().addOnGlobalLayoutListener(new ViewTreeObserver.OnGlobalLayoutListener() {
                @Override
                public void onGlobalLayout() {
                    if (!topBarLayout.isAttachedToWindow()) {
                        try {
                            topBarLayout.getViewTreeObserver().removeOnGlobalLayoutListener(this);
                        } catch (Throwable ignored) {}
                        return;
                    }
                    reposition.run();
                }
            });

            topBarLayout.getViewTreeObserver().addOnPreDrawListener(new ViewTreeObserver.OnPreDrawListener() {
                @Override
                public boolean onPreDraw() {
                    if (!topBarLayout.isAttachedToWindow()) {
                        try {
                            topBarLayout.getViewTreeObserver().removeOnPreDrawListener(this);
                        } catch (Throwable ignored) {}
                        return true;
                    }
                    View anchor = sRotationAnchor.get();
                    if (anchor != null) {
                        float r = anchor.getRotation();
                        if (btn.getRotation() != r) {
                            btn.setRotation(r);
                        }
                    }
                    return true;
                }
            });

            topBarLayout.post(reposition);
        } catch (Throwable t) {
            Log.e(TAG, "attach failed", t);
        }
    }

    private static boolean isVisuallyOccupiedSlot(View c) {
        if (c.getVisibility() != View.VISIBLE || c.getWidth() <= 0 || c.getAlpha() < 0.05f) {
            return false;
        }
        if (c instanceof ImageView) {
            Drawable d = ((ImageView) c).getDrawable();
            if (d == null) return false;
            if (d.getAlpha() == 0) return false;
            CharSequence desc = c.getContentDescription();
            if ((desc == null || desc.length() == 0) && d.getIntrinsicWidth() <= 0 && d.getIntrinsicHeight() <= 0) {
                return false;
            }
        }
        return true;
    }

    private static void positionButtonNextToLeica(
            ViewGroup topBarLayout,
            ImageView btn,
            int idTopBarView,
            int idExpandView,
            int idMenuIndicator,
            int btnSize,
            float density) {
        try {
            int parentW = topBarLayout.getWidth();
            int parentH = topBarLayout.getHeight();
            if (parentW <= 0 || parentH <= 0) return;

            View expandView = (idExpandView != 0) ? topBarLayout.findViewById(idExpandView) : null;
            View topBarView = (idTopBarView != 0) ? topBarLayout.findViewById(idTopBarView) : null;

            boolean expandOpen = (expandView != null && expandView.getVisibility() == View.VISIBLE && expandView.getAlpha() > 0.05f);
            boolean topBarHidden = (topBarView != null && (topBarView.getVisibility() != View.VISIBLE || topBarView.getAlpha() < 0.1f));

            if (expandOpen || topBarHidden) {
                if (btn.getVisibility() != View.GONE) btn.setVisibility(View.GONE);
                return;
            }
            if (btn.getVisibility() != View.VISIBLE) btn.setVisibility(View.VISIBLE);

            int minOccupiedRightLeft = Integer.MAX_VALUE;
            int anchorCenterY = parentH / 2;
            View rotAnchor = null;
            if (topBarView instanceof ViewGroup) {
                ViewGroup tbv = (ViewGroup) topBarView;
                for (int i = 0; i < tbv.getChildCount(); i++) {
                    View c = tbv.getChildAt(i);
                    if (!isVisuallyOccupiedSlot(c)) continue;
                    if (rotAnchor == null) rotAnchor = c;
                    int cLeft = tbv.getLeft() + c.getLeft();
                    if (cLeft > parentW * 0.55f) {
                        if (cLeft < minOccupiedRightLeft) {
                            minOccupiedRightLeft = cLeft;
                            anchorCenterY = tbv.getTop() + (c.getTop() + c.getBottom()) / 2;
                            rotAnchor = c;
                        }
                    }
                }
            }
            if (rotAnchor != null) {
                sRotationAnchor = new WeakReference<>(rotAnchor);
                float r = rotAnchor.getRotation();
                if (btn.getRotation() != r) {
                    btn.setRotation(r);
                }
            }

            View menuInd = (idMenuIndicator != 0) ? topBarLayout.findViewById(idMenuIndicator) : null;
            int minSafeX = (menuInd != null && menuInd.getRight() > 0)
                    ? menuInd.getRight() + Math.round(10f * density)
                    : (int) (parentW * 0.56f);

            int gap = Math.round(10f * density);
            int targetLeft;
            if (minOccupiedRightLeft < Integer.MAX_VALUE) {
                targetLeft = minOccupiedRightLeft - gap - btnSize;
            } else {
                targetLeft = parentW - Math.round(92f * density) - btnSize;
            }
            if (targetLeft < minSafeX) {
                targetLeft = minSafeX;
            }

            int targetMarginEnd = Math.max(Math.round(8f * density), parentW - (targetLeft + btnSize));
            RelativeLayout.LayoutParams lp = (RelativeLayout.LayoutParams) btn.getLayoutParams();
            if (lp != null && Math.abs(lp.getMarginEnd() - targetMarginEnd) > 2) {
                lp.setMarginEnd(targetMarginEnd);
                btn.setLayoutParams(lp);
            }
            btn.setTranslationY(anchorCenterY - (parentH / 2f));
        } catch (Throwable ignored) {}
    }

    private static boolean isAnyPreviewActive() {
        return isEnabled() || TimemarkManager.isEnabled();
    }

    private static void refreshButtonIcon(float density) {
        ImageView btn = sActiveButton.get();
        if (btn != null) {
            btn.setImageDrawable(new PreviewToggleDrawable(density, isAnyPreviewActive()));
        }
        View nativeView = sNativeTopView.get();
        if (nativeView instanceof ImageView) {
            Context c = nativeView.getContext();
            int resId = getIconResId(c, isAnyPreviewActive());
            if (resId != 0) {
                ((ImageView) nativeView).setImageResource(resId);
            }
            nativeView.setActivated(isAnyPreviewActive());
        }
    }

    // -------------------------------------------------------------------------
    // Native TopConfigItem & Top Panel Editor Integration (0x1e60 / 7776)
    // -------------------------------------------------------------------------

    private static Context getAppContext() {
        ViewGroup tb = sTopBarLayout.get();
        if (tb != null && tb.getContext() != null) return tb.getContext();
        View root = sPreviewRoot.get();
        if (root != null && root.getContext() != null) return root.getContext();
        try {
            Class<?> at = Class.forName("android.app.ActivityThread");
            Method m = at.getMethod("currentApplication");
            Object app = m.invoke(null);
            if (app instanceof Context) return (Context) app;
        } catch (Throwable ignored) {}
        return null;
    }

    private static int getIconResId(Context ctx, boolean active) {
        if (ctx == null) return 0;
        String name = active ? "ic_onyx_wm_preview_on" : "ic_onyx_wm_preview_off";
        return ctx.getResources().getIdentifier(name, "drawable", ctx.getPackageName());
    }

    private static int getTitleResId(Context ctx) {
        if (ctx == null) return 0;
        return ctx.getResources().getIdentifier("onyx_wm_preview_title", "string", ctx.getPackageName());
    }

    private static void setFieldSafe(Object target, String name, Object val) {
        try {
            Field f = target.getClass().getField(name);
            f.setAccessible(true);
            f.set(target, val);
        } catch (Throwable t) {
            try {
                Field f = target.getClass().getDeclaredField(name);
                f.setAccessible(true);
                f.set(target, val);
            } catch (Throwable ignored) {}
        }
    }

    @SuppressWarnings("unchecked")
    public static void ensureTopItemInList(List list, int mode) {
        if (list == null) return;
        try {
            Integer id = Integer.valueOf(NATIVE_CONFIG_ITEM_ID);
            if (list.contains(id)) return;
            boolean isPhotoLike = (mode == 163 || mode == 167 || mode == 171
                    || list.contains(Integer.valueOf(WATERMARK_ITEM_ID))
                    || list.contains(Integer.valueOf(LEICA_STYLE_ITEM_ID)));
            if (!isPhotoLike) return;
            insertIntoPreferredSlot(list, id);
        } catch (Throwable t) {
            Log.w(TAG, "ensureTopItemInList failed", t);
        }
    }

    @SuppressWarnings("unchecked")
    public static void ensureTopItemInSavedList(List list) {
        if (list == null || list.size() < 6) return;
        try {
            Integer id = Integer.valueOf(NATIVE_CONFIG_ITEM_ID);
            if (list.contains(id)) return;
            boolean isPhotoLike = list.contains(Integer.valueOf(WATERMARK_ITEM_ID))
                    || list.contains(Integer.valueOf(LEICA_STYLE_ITEM_ID));
            if (!isPhotoLike) return;
            insertIntoPreferredSlot(list, id);
        } catch (Throwable t) {
            Log.w(TAG, "ensureTopItemInSavedList failed", t);
        }
    }

    @SuppressWarnings("unchecked")
    private static void insertIntoPreferredSlot(List list, Integer id) {
        int[] preferredSlots = new int[] {4, 3, 5};
        int limit = Math.min(6, list.size());
        for (int slot : preferredSlots) {
            if (slot < limit) {
                Object cur = list.get(slot);
                if (cur instanceof Integer && ((Integer) cur).intValue() == EMPTY_SLOT_ID) {
                    list.set(slot, id);
                    return;
                }
            }
        }
        // Fallback: if all right slots are occupied, place in Menu so it's visible & draggable in Edit
        list.add(id);
    }

    @SuppressWarnings("unchecked")
    public static void addEditComponentDataItem(List mItems) {
        if (mItems == null) return;
        try {
            Context ctx = getAppContext();
            Class<?> itemCls = Class.forName("com.android.camera.data.data.d");
            Object item = itemCls.getDeclaredConstructor().newInstance();
            setFieldSafe(item, "d", -1);
            setFieldSafe(item, "e", -1);
            setFieldSafe(item, "f", -1);
            setFieldSafe(item, "g", -1);
            setFieldSafe(item, "i", -1);
            setFieldSafe(item, "k", -1);
            setFieldSafe(item, "B", 0);
            setFieldSafe(item, "s", String.valueOf(NATIVE_CONFIG_ITEM_ID));
            int iconRes = getIconResId(ctx, false);
            int titleRes = getTitleResId(ctx);
            setFieldSafe(item, "c", iconRes);
            setFieldSafe(item, "l", titleRes != 0 ? titleRes : -1);
            setFieldSafe(item, "j", 0);
            mItems.add(item);
        } catch (Throwable t) {
            Log.e(TAG, "addEditComponentDataItem failed", t);
        }
    }

    public static Object createNativeTopConfigItem() {
        try {
            ClassLoader cl = WatermarkPreviewOverlay.class.getClassLoader();
            Class<?> itemCls = Class.forName(CLS_TOP_ITEM, false, cl);
            Class<?> builderCls = Class.forName(CLS_TOP_BUILDER, false, cl);
            Class<?> resUpdaterCls = Class.forName(CLS_TOP_RES_UPDATER, false, cl);
            Class<?> extraResUpdaterCls = Class.forName(CLS_EXTRA_RES_UPDATER, false, cl);
            Class<?> topResCls = Class.forName(CLS_TOP_RES, false, cl);
            Class<?> extraResCls = Class.forName(CLS_EXTRA_RES, false, cl);

            Object builder = builderCls.getDeclaredConstructor().newInstance();
            setFieldSafe(builder, "a", NATIVE_CONFIG_ITEM_ID);
            setFieldSafe(builder, "b", 0x800005); // Gravity.END

            Object resUpdater = Proxy.newProxyInstance(cl, new Class<?>[] {resUpdaterCls}, new InvocationHandler() {
                @Override
                public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
                    Context ctx = getAppContext();
                    boolean active = isAnyPreviewActive();
                    Object res = topResCls.getDeclaredConstructor().newInstance();
                    setFieldSafe(res, "a", getIconResId(ctx, active));
                    setFieldSafe(res, "b", new int[2]);
                    setFieldSafe(res, "c", new String[2]);
                    setFieldSafe(res, "d", 0);
                    setFieldSafe(res, "e", 0);
                    setFieldSafe(res, "f", getTitleResId(ctx));
                    setFieldSafe(res, "g", "Watermark preview");
                    setFieldSafe(res, "h", active);
                    setFieldSafe(res, "i", true);
                    setFieldSafe(res, "j", 0);
                    setFieldSafe(res, "k", false);
                    setFieldSafe(res, "l", true);
                    setFieldSafe(res, "m", true);
                    return res;
                }
            });

            Object extraResUpdater = Proxy.newProxyInstance(cl, new Class<?>[] {extraResUpdaterCls}, new InvocationHandler() {
                @Override
                public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
                    Context ctx = getAppContext();
                    boolean active = isAnyPreviewActive();
                    Object res = extraResCls.getDeclaredConstructor().newInstance();
                    setFieldSafe(res, "a", 0);
                    setFieldSafe(res, "b", getIconResId(ctx, active));
                    setFieldSafe(res, "c", getTitleResId(ctx));
                    setFieldSafe(res, "d", -1);
                    setFieldSafe(res, "e", null);
                    setFieldSafe(res, "f", null);
                    setFieldSafe(res, "g", active);
                    setFieldSafe(res, "h", true);
                    setFieldSafe(res, "i", null);
                    setFieldSafe(res, "j", false);
                    setFieldSafe(res, "k", true);
                    setFieldSafe(res, "l", false);
                    setFieldSafe(res, "m", true);
                    return res;
                }
            });

            View.OnClickListener clickListener = v -> onNativeTopItemClick(v);

            setFieldSafe(builder, "c", resUpdater);
            setFieldSafe(builder, "d", extraResUpdater);
            setFieldSafe(builder, "e", clickListener);
            setFieldSafe(builder, "f", clickListener);

            return itemCls.getDeclaredConstructor(builderCls).newInstance(builder);
        } catch (Throwable t) {
            Log.e(TAG, "createNativeTopConfigItem failed", t);
            return null;
        }
    }

    private static void onNativeTopItemClick(View v) {
        if (v == null) return;
        Context ctx = v.getContext();
        float density = ctx.getResources().getDisplayMetrics().density;
        sNativeTopView = new WeakReference<>(v);

        // Attach long-press quick menu ONLY on live TopBarView (never in Edit drag-and-drop RecyclerView)
        if (v.getParent() != null && v.getParent().getClass().getName().contains("TopBarView")) {
            v.setOnLongClickListener(lv -> {
                dismissHudPill(false);
                showQuickOptionsDialog(ctx, density);
                return true;
            });
        }

        boolean next = !isEnabled();
        if (next && !isSystemWatermarkEnabled(ctx)) {
            setEnabled(false);
            refreshButtonIcon(density);
            refreshNativePreview();
            ViewGroup anchorBar = sTopBarLayout.get();
            if (anchorBar == null && v.getParent() instanceof ViewGroup) {
                anchorBar = (ViewGroup) v.getParent();
            }
            showWatermarkOffHudPill(anchorBar, ctx, density);
            return;
        }
        dismissHudPill(false);
        setEnabled(next);
        refreshButtonIcon(density);
        refreshNativePreview();
    }

    // -------------------------------------------------------------------------
    // System Watermark Check & Pro-Camera Floating HUD Pill
    // -------------------------------------------------------------------------

    private static boolean isSystemWatermarkEnabled(Context ctx) {
        if (ctx == null) return false;
        try {
            SharedPreferences wmPrefs = ctx.getSharedPreferences("watermark_setting", Context.MODE_PRIVATE);
            if (wmPrefs != null && wmPrefs.contains("watermark_enable")) {
                return wmPrefs.getBoolean("watermark_enable", false);
            }
            SharedPreferences livePrefs = ctx.getSharedPreferences("camera_settings_live", Context.MODE_PRIVATE);
            if (livePrefs != null && livePrefs.contains("pref_watermark_switch_key")) {
                try {
                    String val = livePrefs.getString("pref_watermark_switch_key", null);
                    if (val != null) {
                        return "true".equalsIgnoreCase(val) || "1".equals(val);
                    }
                } catch (ClassCastException ignored) {
                    return livePrefs.getBoolean("pref_watermark_switch_key", false);
                }
            }
        } catch (Throwable t) {
            Log.w(TAG, "isSystemWatermarkEnabled check failed", t);
        }
        return false;
    }

    private static void dismissHudPill(boolean animate) {
        if (sHudDismissTask != null) {
            sMainHandler.removeCallbacks(sHudDismissTask);
            sHudDismissTask = null;
        }
        final View existing = sHudPill.get();
        sHudPill = new WeakReference<>(null);
        if (existing == null) return;
        existing.animate().cancel();
        if (animate && existing.isAttachedToWindow()) {
            final float shift = -4f * existing.getResources().getDisplayMetrics().density;
            existing.animate()
                    .alpha(0f)
                    .translationY(shift)
                    .setDuration(180L)
                    .setInterpolator(new DecelerateInterpolator())
                    .withEndAction(() -> detachViewSafe(existing))
                    .start();
        } else {
            detachViewSafe(existing);
        }
    }

    private static void detachViewSafe(View v) {
        try {
            if (v != null && v.getParent() instanceof ViewGroup) {
                ((ViewGroup) v.getParent()).removeView(v);
            }
        } catch (Throwable ignored) {}
    }

    private static void showWatermarkOffHudPill(ViewGroup topBarLayout, Context ctx, float density) {
        try {
            dismissHudPill(false);
            if (topBarLayout == null || ctx == null) return;

            View rootView = topBarLayout.getRootView();
            if (rootView == null) return;
            View content = rootView.findViewById(android.R.id.content);
            ViewGroup host = (content instanceof FrameLayout)
                    ? (FrameLayout) content
                    : (rootView instanceof ViewGroup ? (ViewGroup) rootView : null);
            if (host == null) return;

            View stale = host.findViewWithTag(HUD_PILL_TAG);
            if (stale != null) detachViewSafe(stale);

            int[] barLoc = new int[2];
            int[] hostLoc = new int[2];
            topBarLayout.getLocationInWindow(barLoc);
            host.getLocationInWindow(hostLoc);
            int topMargin = (barLoc[1] - hostLoc[1]) + topBarLayout.getHeight() + Math.round(8f * density);
            int minMargin = Math.round(48f * density);
            int maxMargin = Math.round(220f * density);
            if (topMargin < minMargin || topMargin > maxMargin) {
                topMargin = Math.round(76f * density);
            }

            LinearLayout pill = new LinearLayout(ctx);
            pill.setTag(HUD_PILL_TAG);
            pill.setOrientation(LinearLayout.HORIZONTAL);
            pill.setGravity(Gravity.CENTER_VERTICAL);
            pill.setClickable(true);
            pill.setFocusable(false);
            pill.setElevation(4f * density);

            int padH = Math.round(14f * density);
            int padV = Math.round(8f * density);
            pill.setPadding(padH, padV, padH, padV);

            GradientDrawable bg = new GradientDrawable();
            bg.setShape(GradientDrawable.RECTANGLE);
            bg.setCornerRadius(999f * density);
            bg.setColor(0xCC141414);
            bg.setStroke(Math.max(1, Math.round(0.75f * density)), 0x33FFFFFF);
            pill.setBackground(bg);

            // Message
            TextView msg = new TextView(ctx);
            msg.setText("Watermark is off");
            msg.setTextColor(0xF2FFFFFF);
            msg.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
            msg.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
            msg.setSingleLine(true);
            msg.setIncludeFontPadding(false);
            pill.addView(msg);

            // Thin hairline divider
            View divider = new View(ctx);
            LinearLayout.LayoutParams divLp = new LinearLayout.LayoutParams(
                    Math.max(1, Math.round(1f * density)),
                    Math.round(12f * density));
            int divMargin = Math.round(10f * density);
            divLp.setMargins(divMargin, 0, divMargin, 0);
            divider.setLayoutParams(divLp);
            divider.setBackgroundColor(0x38FFFFFF);
            pill.addView(divider);

            // Action label
            TextView action = new TextView(ctx);
            action.setText("Enable");
            action.setTextColor(0xFFFFCE1B);
            action.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
            action.setTypeface(Typeface.create("sans-serif-medium", Typeface.BOLD));
            action.setSingleLine(true);
            action.setIncludeFontPadding(false);
            pill.addView(action);

            pill.setOnClickListener(v -> {
                dismissHudPill(false);
                enableLastWatermarkAndPreview(ctx, density);
            });

            FrameLayout.LayoutParams pillLp = new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT,
                    Gravity.TOP | Gravity.CENTER_HORIZONTAL);
            pillLp.topMargin = topMargin;
            pill.setLayoutParams(pillLp);

            pill.setAlpha(0f);
            pill.setTranslationY(-6f * density);
            host.addView(pill);
            sHudPill = new WeakReference<>(pill);

            pill.animate()
                    .alpha(1f)
                    .translationY(0f)
                    .setDuration(180L)
                    .setInterpolator(new DecelerateInterpolator())
                    .start();

            sHudDismissTask = () -> dismissHudPill(true);
            sMainHandler.postDelayed(sHudDismissTask, 3200L);
        } catch (Throwable t) {
            Log.e(TAG, "showWatermarkOffHudPill failed", t);
        }
    }

    private static void enableLastWatermarkAndPreview(Context ctx, float density) {
        if (ctx == null) return;
        try {
            SharedPreferences wmPrefs = ctx.getSharedPreferences("watermark_setting", Context.MODE_PRIVATE);
            if (wmPrefs != null) {
                wmPrefs.edit().putBoolean("watermark_enable", true).commit();
            }
            SharedPreferences livePrefs = ctx.getSharedPreferences("camera_settings_live", Context.MODE_PRIVATE);
            if (livePrefs != null) {
                livePrefs.edit().putString("pref_watermark_switch_key", "true").apply();
            }
            setEnabled(true);
            refreshButtonIcon(density);
            refreshNativePreview();
            sMainHandler.postDelayed(WatermarkPreviewOverlay::refreshNativePreview, 120L);
        } catch (Throwable t) {
            Log.w(TAG, "enableLastWatermarkAndPreview failed", t);
        }
    }

    private static void showQuickOptionsDialog(Context ctx, float density) {
        try {
            ensureInit();
            boolean tmOn = TimemarkManager.isEnabled();
            String tmTplName = TimemarkManager.getActiveTemplate().name;
            String[] items = new String[] {
                (tmOn ? "\u2713 " : "   ") + "Timemark Live + Photo: " + (tmOn ? "ON" : "OFF"),
                "   Move Timemark Position (Drag & Drop)",
                "   Edit Timemark Fields (" + tmTplName + ")",
                "   Timemark Templates (Gallery / Save / Export)",
                (sAlphaMode == 0 ? "\u2713 " : "   ") + "Leica Preview Opacity: Sharp (100%)",
                (sAlphaMode == 1 ? "\u2713 " : "   ") + "Leica Preview Opacity: Semi (80%)",
                (sAlphaMode == 2 ? "\u2713 " : "   ") + "Leica Preview Opacity: Subtle (55%)",
                "   Watermark Brand: POCO F7",
                "   Watermark Brand: Xiaomi 17 Ultra by Leica",
                "   Watermark Brand: LEITZPHONE"
            };
            new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                    .setTitle("Watermark & Timemark")
                    .setItems(items, (dialog, which) -> {
                        if (which == 0) {
                            boolean next = !TimemarkManager.isEnabled();
                            TimemarkManager.setEnabled(next);
                            refreshButtonIcon(density);
                            Toast.makeText(ctx, next ? "Timemark ON (" + tmTplName + ")" : "Timemark OFF", Toast.LENGTH_SHORT).show();
                        } else if (which == 1) {
                            TimemarkManager.enterEditMode(ctx);
                            refreshButtonIcon(density);
                        } else if (which == 2) {
                            if (!TimemarkManager.isEnabled()) {
                                TimemarkManager.setEnabled(true);
                                refreshButtonIcon(density);
                            }
                            TimemarkManager.showContentEditorDialog(ctx);
                        } else if (which == 3) {
                            TimemarkManager.showTemplateManagerDialog(ctx);
                            refreshButtonIcon(density);
                        } else if (which >= 4 && which <= 6) {
                            setAlphaMode(which - 4);
                            if (!isEnabled()) {
                                setEnabled(true);
                                refreshButtonIcon(density);
                            }
                            refreshNativePreview();
                        } else if (which == 7) {
                            OnyxPortHelper.setWmBrandMode(0);
                            Toast.makeText(ctx, "Brand: POCO F7", Toast.LENGTH_SHORT).show();
                            refreshNativePreview();
                        } else if (which == 8) {
                            OnyxPortHelper.setWmBrandMode(1);
                            Toast.makeText(ctx, "Brand: Xiaomi 17 Ultra by Leica", Toast.LENGTH_SHORT).show();
                            refreshNativePreview();
                        } else if (which == 9) {
                            OnyxPortHelper.setWmBrandMode(2);
                            Toast.makeText(ctx, "Brand: LEITZPHONE", Toast.LENGTH_SHORT).show();
                            refreshNativePreview();
                        }
                    })
                    .setNegativeButton(android.R.string.cancel, null)
                    .show();
        } catch (Throwable t) {
            Log.e(TAG, "showQuickOptionsDialog failed", t);
        }
    }

    // -------------------------------------------------------------------------
    // Top-bar vector icon (Leica frame badge with live active indicator)
    // -------------------------------------------------------------------------
    private static final class PreviewToggleDrawable extends Drawable {
        private final float d;
        private final boolean active;
        private final Paint strokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint fillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint dotPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF frame = new RectF();

        PreviewToggleDrawable(float density, boolean active) {
            this.d = density;
            this.active = active;
            int fg = active ? 0xFFFFCE1B : 0xF2FFFFFF;

            strokePaint.setStyle(Paint.Style.STROKE);
            strokePaint.setStrokeWidth(1.6f * d);
            strokePaint.setColor(fg);
            strokePaint.setShadowLayer(2f * d, 0f, 0.5f * d, 0x88000000);

            fillPaint.setStyle(Paint.Style.FILL);
            fillPaint.setColor(fg);

            dotPaint.setStyle(Paint.Style.FILL);
            dotPaint.setColor(0xFFE30613);
        }

        @Override
        public void draw(Canvas canvas) {
            int w = getBounds().width();
            int h = getBounds().height();
            float cx = w * 0.5f;
            float cy = h * 0.5f;
            float boxW = 20f * d;
            float boxH = 19f * d;
            float left = cx - boxW * 0.5f;
            float top = cy - boxH * 0.5f;
            float right = cx + boxW * 0.5f;
            float bottom = cy + boxH * 0.5f;

            frame.set(left, top, right, bottom);
            canvas.drawRoundRect(frame, 2.8f * d, 2.8f * d, strokePaint);

            float stripTop = bottom - 5.2f * d;
            canvas.drawLine(left + 0.8f * d, stripTop, right - 0.8f * d, stripTop, strokePaint);

            float midStripY = (stripTop + bottom) * 0.5f;
            canvas.drawRoundRect(
                    new RectF(left + 2.8f * d, midStripY - 0.9f * d, cx + 1.5f * d, midStripY + 0.9f * d),
                    0.8f * d, 0.8f * d, fillPaint);

            if (active) {
                canvas.drawCircle(right - 4.0f * d, midStripY, 1.8f * d, dotPaint);
            } else {
                canvas.drawCircle(right - 4.0f * d, midStripY, 1.4f * d, fillPaint);
            }

            float m = 3.2f * d;
            float arm = 3.0f * d;
            canvas.drawLine(left + m, top + m, left + m + arm, top + m, strokePaint);
            canvas.drawLine(left + m, top + m, left + m, top + m + arm, strokePaint);
        }

        @Override public void setAlpha(int alpha) { strokePaint.setAlpha(alpha); fillPaint.setAlpha(alpha); }
        @Override public void setColorFilter(android.graphics.ColorFilter cf) { strokePaint.setColorFilter(cf); fillPaint.setColorFilter(cf); }
        @Override public int getOpacity() { return android.graphics.PixelFormat.TRANSLUCENT; }
        @Override public int getIntrinsicWidth() { return Math.round(28f * d); }
        @Override public int getIntrinsicHeight() { return Math.round(28f * d); }
    }
}
