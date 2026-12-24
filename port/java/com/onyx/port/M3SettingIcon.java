// Copyright (C) 2026 IRedDragonICY
// SPDX-License-Identifier: GPL-3.0-or-later

package com.onyx.port;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorFilter;
import android.graphics.DashPathEffect;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.drawable.Drawable;
import android.os.Build;

/**
 * Dynamic Material You (Material 3 Expressive) tonal squircle badge icons
 * for Pro Mod & Customization settings entries.
 *
 * Uses live Android 12+ dynamic wallpaper palette (system_accent1/2/3)
 * with Material Symbols rounded-stroke vector glyphs rendered cleanly at any DPI.
 */
public final class M3SettingIcon extends Drawable {
    public static final int TONE_PRIMARY = 0;
    public static final int TONE_SECONDARY = 1;
    public static final int TONE_TERTIARY = 2;

    private final String mKey;
    private final int mSizePx;
    private final float mDensity;
    private final int mContainerColor;
    private final int mGlyphColor;

    private final Paint mBgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint mRimPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint mStrokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint mFillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final RectF mTmpRect = new RectF();
    private final Path mTmpPath = new Path();

    private M3SettingIcon(Context ctx, String key, int tone) {
        mKey = key != null ? key : "";
        mDensity = (ctx != null && ctx.getResources() != null)
                ? ctx.getResources().getDisplayMetrics().density : 3.0f;
        mSizePx = Math.round(36f * mDensity);

        int bg;
        int fg;
        if (ctx != null && Build.VERSION.SDK_INT >= 31) {
            if (tone == TONE_SECONDARY) {
                bg = resolveColor(ctx, android.R.color.system_accent2_700, 0xFF332D41);
                fg = resolveColor(ctx, android.R.color.system_accent2_100, 0xFFE8DEF8);
            } else if (tone == TONE_TERTIARY) {
                bg = resolveColor(ctx, android.R.color.system_accent3_700, 0xFF492532);
                fg = resolveColor(ctx, android.R.color.system_accent3_100, 0xFFFFD8E4);
            } else {
                bg = resolveColor(ctx, android.R.color.system_accent1_700, 0xFF381E72);
                fg = resolveColor(ctx, android.R.color.system_accent1_100, 0xFFEADDFF);
            }
        } else {
            if (tone == TONE_SECONDARY) {
                bg = 0xFF332D41;
                fg = 0xFFE8DEF8;
            } else if (tone == TONE_TERTIARY) {
                bg = 0xFF492532;
                fg = 0xFFFFD8E4;
            } else {
                bg = 0xFF381E72;
                fg = 0xFFEADDFF;
            }
        }
        mContainerColor = bg;
        mGlyphColor = fg;

        mBgPaint.setStyle(Paint.Style.FILL);
        mBgPaint.setColor(mContainerColor);

        mRimPaint.setStyle(Paint.Style.STROKE);
        mRimPaint.setStrokeWidth(1.0f * mDensity);
        mRimPaint.setColor(Color.argb(40, Color.red(mGlyphColor), Color.green(mGlyphColor), Color.blue(mGlyphColor)));

        mStrokePaint.setStyle(Paint.Style.STROKE);
        mStrokePaint.setColor(mGlyphColor);
        mStrokePaint.setStrokeCap(Paint.Cap.ROUND);
        mStrokePaint.setStrokeJoin(Paint.Join.ROUND);

        mFillPaint.setStyle(Paint.Style.FILL);
        mFillPaint.setColor(mGlyphColor);
    }

    private static int resolveColor(Context ctx, int resId, int fallback) {
        try {
            return ctx.getColor(resId);
        } catch (Throwable ignored) {
            return fallback;
        }
    }

    public static Drawable forKey(Context ctx, String key) {
        int tone = TONE_PRIMARY;
        if (key != null) {
            switch (key) {
                case "pref_zoom_mod_curve":
                case "pref_zoom_mod_speed":
                case "pref_zoom_mod_ratios":
                case "pref_pro_aud_br":
                case "pref_pro_slowmo_hfr":
                case "pref_pro_battery":
                    tone = TONE_SECONDARY;
                    break;
                case "pref_zoom_mod_recbtn":
                case "pref_zoom_mod_vidzoom":
                case "pref_pro_ultrahdr":
                case "pref_pro_thermal":
                case "pref_pro_mute":
                    tone = TONE_TERTIARY;
                    break;
                default:
                    tone = TONE_PRIMARY;
                    break;
            }
        }
        return new M3SettingIcon(ctx, key, tone);
    }

    @Override
    public int getIntrinsicWidth() {
        return mSizePx;
    }

    @Override
    public int getIntrinsicHeight() {
        return mSizePx;
    }

    @Override
    public void draw(Canvas canvas) {
        Rect b = getBounds();
        float w = b.width() > 0 ? b.width() : mSizePx;
        float h = b.height() > 0 ? b.height() : mSizePx;
        float size = Math.min(w, h);
        float left = b.left + (w - size) * 0.5f;
        float top = b.top + (h - size) * 0.5f;
        float radius = size * 0.32f; // M3 Expressive soft squircle

        mTmpRect.set(left, top, left + size, top + size);
        canvas.drawRoundRect(mTmpRect, radius, radius, mBgPaint);

        float inset = mRimPaint.getStrokeWidth() * 0.5f;
        mTmpRect.inset(inset, inset);
        canvas.drawRoundRect(mTmpRect, radius - inset, radius - inset, mRimPaint);

        // Coordinate space: 24x24 viewport centered at 54% of badge size
        float iconSize = size * 0.54f;
        float scale = iconSize / 24f;
        float ox = left + (size - iconSize) * 0.5f;
        float oy = top + (size - iconSize) * 0.5f;

        canvas.save();
        canvas.translate(ox, oy);
        canvas.scale(scale, scale);
        mStrokePaint.setStrokeWidth(2.0f);
        mStrokePaint.setPathEffect(null);
        drawGlyph(canvas, mKey);
        canvas.restore();
    }

    private void drawGlyph(Canvas c, String key) {
        mTmpPath.reset();
        switch (key) {
            case "pref_pro_app_icon":
                // 4 rounded app-grid tiles (top-right highlighted filled)
                mTmpRect.set(3.5f, 3.5f, 10.5f, 10.5f);
                c.drawRoundRect(mTmpRect, 2.2f, 2.2f, mStrokePaint);
                mTmpRect.set(13.5f, 3.5f, 20.5f, 10.5f);
                c.drawRoundRect(mTmpRect, 2.2f, 2.2f, mFillPaint);
                mTmpRect.set(3.5f, 13.5f, 10.5f, 20.5f);
                c.drawRoundRect(mTmpRect, 2.2f, 2.2f, mStrokePaint);
                mTmpRect.set(13.5f, 13.5f, 20.5f, 20.5f);
                c.drawRoundRect(mTmpRect, 2.2f, 2.2f, mStrokePaint);
                break;

            case "pref_zoom_mod_smooth":
                // Magnifying lens with smooth arc glint
                c.drawCircle(10.5f, 10.5f, 6.5f, mStrokePaint);
                c.drawLine(15.5f, 15.5f, 20.5f, 20.5f, mStrokePaint);
                mTmpRect.set(7.2f, 7.2f, 13.8f, 13.8f);
                c.drawArc(mTmpRect, 205f, 65f, false, mStrokePaint);
                break;

            case "pref_zoom_mod_curve":
                // Bezier S-curve with start/end nodes
                mTmpPath.moveTo(4f, 19f);
                mTmpPath.cubicTo(11f, 19f, 13f, 5f, 20f, 5f);
                c.drawPath(mTmpPath, mStrokePaint);
                c.drawCircle(4f, 19f, 2.0f, mFillPaint);
                c.drawCircle(20f, 5f, 2.0f, mFillPaint);
                break;

            case "pref_zoom_mod_speed":
                // Speedometer gauge
                mTmpRect.set(3.5f, 5.5f, 20.5f, 22.5f);
                c.drawArc(mTmpRect, 180f, 180f, false, mStrokePaint);
                c.drawLine(12f, 15f, 16.5f, 9.5f, mStrokePaint);
                c.drawCircle(12f, 15f, 2.0f, mFillPaint);
                break;

            case "pref_zoom_mod_buttons":
                // Zoom-in magnifying glass (+)
                c.drawCircle(10.5f, 10.5f, 6.5f, mStrokePaint);
                c.drawLine(15.5f, 15.5f, 20.5f, 20.5f, mStrokePaint);
                c.drawLine(10.5f, 7.8f, 10.5f, 13.2f, mStrokePaint);
                c.drawLine(7.8f, 10.5f, 13.2f, 10.5f, mStrokePaint);
                break;

            case "pref_zoom_mod_ratios":
            case "pref_pro_mod":
                // Material Tune sliders (3 horizontal tracks + knobs)
                c.drawLine(4f, 7f, 20f, 7f, mStrokePaint);
                c.drawCircle(9f, 7f, 2.2f, mFillPaint);
                c.drawLine(4f, 12f, 20f, 12f, mStrokePaint);
                c.drawCircle(16f, 12f, 2.2f, mFillPaint);
                c.drawLine(4f, 17f, 20f, 17f, mStrokePaint);
                c.drawCircle(11f, 17f, 2.2f, mFillPaint);
                break;

            case "pref_zoom_mod_recbtn":
                // Camcorder body + lens triangle + record dot
                mTmpRect.set(3.5f, 6.5f, 15.5f, 17.5f);
                c.drawRoundRect(mTmpRect, 2.5f, 2.5f, mStrokePaint);
                mTmpPath.moveTo(15.5f, 10.5f);
                mTmpPath.lineTo(20.5f, 7.8f);
                mTmpPath.lineTo(20.5f, 16.2f);
                mTmpPath.lineTo(15.5f, 13.5f);
                c.drawPath(mTmpPath, mStrokePaint);
                c.drawCircle(9.5f, 12f, 1.8f, mFillPaint);
                break;

            case "pref_zoom_mod_vidzoom":
                // 4-corner expand frame
                // Top-left
                mTmpPath.moveTo(4f, 9f); mTmpPath.lineTo(4f, 4f); mTmpPath.lineTo(9f, 4f);
                // Top-right
                mTmpPath.moveTo(15f, 4f); mTmpPath.lineTo(20f, 4f); mTmpPath.lineTo(20f, 9f);
                // Bottom-left
                mTmpPath.moveTo(4f, 15f); mTmpPath.lineTo(4f, 20f); mTmpPath.lineTo(9f, 20f);
                // Bottom-right
                mTmpPath.moveTo(15f, 20f); mTmpPath.lineTo(20f, 20f); mTmpPath.lineTo(20f, 15f);
                c.drawPath(mTmpPath, mStrokePaint);
                c.drawCircle(12f, 12f, 2.2f, mFillPaint);
                break;

            case "pref_pro_vid_br":
                // Cinema filmstrip frame
                mTmpRect.set(3.5f, 5f, 20.5f, 19f);
                c.drawRoundRect(mTmpRect, 2.2f, 2.2f, mStrokePaint);
                c.drawLine(7.5f, 5f, 7.5f, 19f, mStrokePaint);
                c.drawLine(16.5f, 5f, 16.5f, 19f, mStrokePaint);
                c.drawLine(3.5f, 9.5f, 7.5f, 9.5f, mStrokePaint);
                c.drawLine(3.5f, 14.5f, 7.5f, 14.5f, mStrokePaint);
                c.drawLine(16.5f, 9.5f, 20.5f, 9.5f, mStrokePaint);
                c.drawLine(16.5f, 14.5f, 20.5f, 14.5f, mStrokePaint);
                break;

            case "pref_pro_aud_br":
                // 5-bar audio waveform
                c.drawLine(4.5f, 10f, 4.5f, 14f, mStrokePaint);
                c.drawLine(8.2f, 7f, 8.2f, 17f, mStrokePaint);
                c.drawLine(12f, 4.5f, 12f, 19.5f, mStrokePaint);
                c.drawLine(15.8f, 7.5f, 15.8f, 16.5f, mStrokePaint);
                c.drawLine(19.5f, 10f, 19.5f, 14f, mStrokePaint);
                break;

            case "pref_pro_pic_q":
                // Photo frame with mountains + sun
                mTmpRect.set(3.5f, 4.5f, 20.5f, 19.5f);
                c.drawRoundRect(mTmpRect, 2.5f, 2.5f, mStrokePaint);
                c.drawCircle(8.5f, 9f, 1.5f, mFillPaint);
                mTmpPath.moveTo(5.5f, 17f);
                mTmpPath.lineTo(10.5f, 12.2f);
                mTmpPath.lineTo(13.5f, 15f);
                mTmpPath.lineTo(16.2f, 11.5f);
                mTmpPath.lineTo(19f, 17f);
                c.drawPath(mTmpPath, mStrokePaint);
                break;

            case "pref_pro_ultrahdr":
                // 4-point HDR sparkle star
                mTmpPath.moveTo(12f, 3.5f);
                mTmpPath.quadTo(12f, 12f, 20.5f, 12f);
                mTmpPath.quadTo(12f, 12f, 12f, 20.5f);
                mTmpPath.quadTo(12f, 12f, 3.5f, 12f);
                mTmpPath.quadTo(12f, 12f, 12f, 3.5f);
                mTmpPath.close();
                c.drawPath(mTmpPath, mFillPaint);
                break;

            case "pref_pro_slowmo_hfr":
                // Slow-motion dashed ring + play triangle
                mStrokePaint.setPathEffect(new DashPathEffect(new float[]{3.2f, 2.8f}, 0f));
                c.drawCircle(12f, 12f, 8.2f, mStrokePaint);
                mStrokePaint.setPathEffect(null);
                mTmpPath.moveTo(10f, 8.5f);
                mTmpPath.lineTo(16.2f, 12f);
                mTmpPath.lineTo(10f, 15.5f);
                mTmpPath.close();
                c.drawPath(mTmpPath, mFillPaint);
                break;

            case "pref_pro_unlim_dur":
                // Infinity symbol
                mTmpPath.moveTo(12f, 12f);
                mTmpPath.cubicTo(9.2f, 7.2f, 4f, 7.2f, 4f, 12f);
                mTmpPath.cubicTo(4f, 16.8f, 9.2f, 16.8f, 12f, 12f);
                mTmpPath.cubicTo(14.8f, 7.2f, 20f, 7.2f, 20f, 12f);
                mTmpPath.cubicTo(20f, 16.8f, 14.8f, 16.8f, 12f, 12f);
                c.drawPath(mTmpPath, mStrokePaint);
                break;

            case "pref_pro_thermal":
                // Thermometer
                mTmpRect.set(9.5f, 3.8f, 14.5f, 15.5f);
                c.drawRoundRect(mTmpRect, 2.5f, 2.5f, mStrokePaint);
                c.drawCircle(12f, 16.8f, 3.4f, mFillPaint);
                c.drawLine(12f, 8.5f, 12f, 16.8f, mStrokePaint);
                break;

            case "pref_pro_battery":
                // Battery + lightning bolt
                mTmpRect.set(6.5f, 5.5f, 17.5f, 20.5f);
                c.drawRoundRect(mTmpRect, 2.0f, 2.0f, mStrokePaint);
                c.drawLine(10f, 3.5f, 14f, 3.5f, mStrokePaint);
                mTmpPath.moveTo(13f, 8.5f);
                mTmpPath.lineTo(9.8f, 13.2f);
                mTmpPath.lineTo(12.4f, 13.2f);
                mTmpPath.lineTo(11f, 17.5f);
                mTmpPath.lineTo(14.2f, 12.6f);
                mTmpPath.lineTo(11.6f, 12.6f);
                mTmpPath.close();
                c.drawPath(mTmpPath, mFillPaint);
                break;

            case "pref_pro_mute":
                // Speaker with diagonal slash
                mTmpPath.moveTo(5f, 10f);
                mTmpPath.lineTo(8.5f, 10f);
                mTmpPath.lineTo(13f, 6.2f);
                mTmpPath.lineTo(13f, 17.8f);
                mTmpPath.lineTo(8.5f, 14f);
                mTmpPath.lineTo(5f, 14f);
                mTmpPath.close();
                c.drawPath(mTmpPath, mStrokePaint);
                c.drawLine(16.2f, 9.2f, 20.2f, 14.8f, mStrokePaint);
                c.drawLine(20.2f, 9.2f, 16.2f, 14.8f, mStrokePaint);
                break;

            case "pref_pro_about":
                // Telegram paper plane
                mTmpPath.moveTo(20f, 5f);
                mTmpPath.lineTo(4f, 11.2f);
                mTmpPath.lineTo(10.2f, 13.6f);
                mTmpPath.lineTo(17.5f, 7.8f);
                mTmpPath.lineTo(12.2f, 14.6f);
                mTmpPath.lineTo(16.8f, 19f);
                mTmpPath.close();
                c.drawPath(mTmpPath, mStrokePaint);
                break;

            default:
                c.drawCircle(12f, 12f, 6f, mStrokePaint);
                break;
        }
    }

    @Override
    public void setAlpha(int alpha) {
        mBgPaint.setAlpha(alpha);
        mStrokePaint.setAlpha(alpha);
        mFillPaint.setAlpha(alpha);
    }

    @Override
    public void setColorFilter(ColorFilter colorFilter) {
        mBgPaint.setColorFilter(colorFilter);
        mStrokePaint.setColorFilter(colorFilter);
        mFillPaint.setColorFilter(colorFilter);
    }

    @Override
    public int getOpacity() {
        return PixelFormat.TRANSLUCENT;
    }
}
