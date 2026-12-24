// Copyright (C) 2026 IRedDragonICY
// SPDX-License-Identifier: GPL-3.0-or-later

package com.onyx.port;

import android.app.AlertDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Outline;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewOutlineProvider;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import androidx.preference.Preference;
import androidx.preference.PreferenceGroup;
import com.android.camera.fragment.settings.b;
import miuix.preference.TextPreference;

/**
 * Unified Pro Mod & Customization settings screen:
 *  - App icon visual picker (M3E Default, Google Camera, Leica Obsidian, Leica Red, Stock)
 *  - Smooth Zoom (Mod): 7 tuned Bezier curves, 6 speeds, extra 10x+ zoom buttons & video zoom
 *  - Video / Audio bitrate & Photo JPEG / HEIC quality overrides
 *  - Ultra HDR (GainMap) mode & Slow-Mo 120/240fps true HFR
 *  - Unlimited recording duration, thermal & low-battery bypass, force mute shutter
 */
public class ProModSettingsFragment extends b {
    private static final String[] CURVE_NAMES = {
            "Linear (Stock)",
            "Standard (Material)",
            "Cinematic S-Curve",
            "Long-tail (Fast Start)",
            "Silky Lens Switch (Default)",
            "Cinema Dolly (Ultra Smooth)",
            "Glide Ease (Cubic)"
    };

    private static final String[] SPEED_NAMES = {
            "1.0x (Stock)",
            "1.5x (Fast)",
            "2.0x (Snappy)",
            "3.0x (Default)",
            "4.5x (Cinematic)",
            "6.0x (Ultra Slow)"
    };
    private static final int[] SPEED_VALUES = { 100, 150, 200, 300, 450, 600 };

    private static final String[] RATIO_PRESETS = {
            "3.0,5.0,7.5,10.0",
            "2.0,3.0,5.0,10.0",
            "2.0,3.0,5.0",
            "4.3,6.7,10.0",
            "2.0,3.0,5.0,7.5,10.0,15.0"
    };

    private static final String[] VIDEO_BITRATE_LABELS = {
            "Stock", "35 Mbps", "50 Mbps", "80 Mbps", "100 Mbps",
            "120 Mbps", "150 Mbps", "200 Mbps", "Custom (Mbps)..."
    };
    private static final int[] VIDEO_BITRATE_VALUES = { 0, 35, 50, 80, 100, 120, 150, 200 };

    private static final String[] AUDIO_BITRATE_LABELS = {
            "Stock", "192 kbps (48 kHz)", "256 kbps (48 kHz)", "320 kbps (48 kHz)", "512 kbps (48 kHz)"
    };
    private static final int[] AUDIO_BITRATE_VALUES = { 0, 192, 256, 320, 512 };

    private static final String[] ULTRA_HDR_LABELS = {
            "Off when HDR is Off (Default)",
            "Always Off (SDR only)",
            "Stock (Always On)"
    };

    private void addEntry(String key, String title, String summary) {
        Context ctx = requireContext();
        TextPreference pref = new TextPreference(ctx, null);
        pref.__SYM_SET_KEY__(key);
        pref.__SYM_SET_TITLE__(title);
        pref.__SYM_SET_SUMMARY__(summary);
        pref.__SYM_ICON__ = M3SettingIcon.forKey(ctx, key);
        pref.__SYM_PERSISTENT__ = false;
        pref.__SYM_ONCLICK__ = this;
        ((PreferenceGroup) mPreferenceGroup).__SYM_ADD_PREF__(pref);
    }

    private static String onOff(boolean v) {
        return v ? "On" : "Off";
    }

    private void setSummary(String key, String text) {
        Preference p = findPreference(key);
        if (p != null) p.__SYM_SET_SUMMARY__(text);
    }

    public void refreshSummaries() {
        SharedPreferences p = OnyxPortHelper.getPrefs();
        setSummary("pref_pro_app_icon", OnyxPortHelper.appIconLabel(OnyxPortHelper.getAppIconIndex()));
        // Smooth Zoom
        setSummary("pref_zoom_mod_smooth", onOff(OnyxPortHelper.isSmoothZoomEnabled()));
        if (p != null) {
            setSummary("pref_zoom_mod_curve", OnyxPortHelper.curveLabel(p.getInt("curve", 4)));
            setSummary("pref_zoom_mod_speed", OnyxPortHelper.speedLabel(p.getInt("speed_pct", 300)));
            setSummary("pref_zoom_mod_buttons", onOff(p.getBoolean("extra_buttons", true)));
            setSummary("pref_zoom_mod_ratios", p.getString("extra_ratios", "3.0,5.0,7.5,10.0"));
            setSummary("pref_zoom_mod_recbtn", onOff(p.getBoolean("record_buttons", true)));
            setSummary("pref_zoom_mod_vidzoom", onOff(p.getBoolean("video_max_zoom", true)));
        }
        // Camera Quality & Pro Mod
        setSummary("pref_pro_vid_br", OnyxPortHelper.videoBitrateLabel(OnyxPortHelper.getVideoBitrateMbps()));
        setSummary("pref_pro_aud_br", OnyxPortHelper.audioBitrateLabel(OnyxPortHelper.getAudioBitrateKbps()));
        setSummary("pref_pro_pic_q", OnyxPortHelper.photoQualityLabel(OnyxPortHelper.getPhotoQualityPct()));
        setSummary("pref_pro_ultrahdr", OnyxPortHelper.ultraHdrModeLabel(OnyxPortHelper.getUltraHdrMode()));
        setSummary("pref_pro_slowmo_hfr", OnyxPortHelper.slowMoModeLabel(OnyxPortHelper.isSlowMoTrueHfr()));
        setSummary("pref_pro_unlim_dur", onOff(OnyxPortHelper.isUnlimitedDuration()));
        setSummary("pref_pro_thermal", onOff(OnyxPortHelper.isBypassThermal()));
        setSummary("pref_pro_battery", onOff(OnyxPortHelper.isBypassLowBattery()));
        setSummary("pref_pro_mute", onOff(OnyxPortHelper.isForceMuteSound()));
        setSummary("pref_pro_about", OnyxPortHelper.getAppVersionName() + " \u00b7 " + OnyxPortHelper.TELEGRAM_ARCHIVE_DISPLAY);
    }

    @Override
    public void addCurrentPreferences() {
        // Appearance
        addEntry("pref_pro_app_icon", "App icon", "Material 3 Expressive");
        // Smooth Zoom (merged)
        addEntry("pref_zoom_mod_smooth", "Smooth zoom animation", "On");
        addEntry("pref_zoom_mod_curve", "Zoom curve / mood", "Silky Lens Switch (Default)");
        addEntry("pref_zoom_mod_speed", "Zoom speed", "3.0x (Default)");
        addEntry("pref_zoom_mod_buttons", "Extra zoom buttons (up to 10x)", "On");
        addEntry("pref_zoom_mod_ratios", "Extra zoom ratios preset", "3.0,5.0,7.5,10.0");
        addEntry("pref_zoom_mod_recbtn", "Keep zoom buttons while recording", "On");
        addEntry("pref_zoom_mod_vidzoom", "Full zoom range in video (10x+)", "On");
        // Camera Quality & Pro Mod
        addEntry("pref_pro_vid_br", "Video bitrate", "Stock");
        addEntry("pref_pro_aud_br", "Audio bitrate (AAC 48 kHz)", "Stock");
        addEntry("pref_pro_pic_q", "Photo JPEG / HEIC quality (%)", "Stock");
        addEntry("pref_pro_ultrahdr", "Ultra HDR (GainMap) mode", "Off when HDR is Off (Default)");
        addEntry("pref_pro_slowmo_hfr", "Slow-Mo 120/240fps output", "30fps Slow-Mo (Default)");
        addEntry("pref_pro_unlim_dur", "Unlimited video recording duration", "On");
        addEntry("pref_pro_thermal", "Bypass thermal & Slow-Mo overheat limit", "On");
        addEntry("pref_pro_battery", "Bypass low-battery flash & video limit", "On");
        addEntry("pref_pro_mute", "Force mute shutter & video sounds", "Off");
        addEntry("pref_pro_about", "Mod by _IRedDragonICY (Telegram)", OnyxPortHelper.TELEGRAM_ARCHIVE_DISPLAY);
        refreshSummaries();
    }

    @Override
    public int getFragmentTitle() {
        return 0x7f14eeef; // Replaced with discovered Pro/Settings title at patch time
    }

    @Override
    public boolean onPreferenceClick(Preference pref) {
        String key = pref.__SYM_KEY__;
        SharedPreferences p = OnyxPortHelper.getPrefs();
        if (key == null || p == null) return false;

        switch (key) {
            case "pref_pro_app_icon":
                showAppIconDialog();
                return true;
            case "pref_zoom_mod_smooth":
                OnyxPortHelper.setSmoothZoomEnabled(!OnyxPortHelper.isSmoothZoomEnabled());
                refreshSummaries();
                return true;
            case "pref_zoom_mod_buttons":
                toggleBool(p, "extra_buttons", true);
                return true;
            case "pref_zoom_mod_recbtn":
                toggleBool(p, "record_buttons", true);
                return true;
            case "pref_zoom_mod_vidzoom":
                toggleBool(p, "video_max_zoom", true);
                return true;
            case "pref_zoom_mod_curve":
                new AlertDialog.Builder(requireContext(), OnyxPortHelper.DARK_DIALOG_THEME)
                        .setTitle("Zoom curve / mood")
                        .setSingleChoiceItems(CURVE_NAMES, p.getInt("curve", 4), (d, which) -> {
                            d.dismiss();
                            p.edit().putInt("curve", which).apply();
                            refreshSummaries();
                        })
                        .setNegativeButton("Cancel", null)
                        .show();
                return true;
            case "pref_zoom_mod_speed":
                int curSpd = p.getInt("speed_pct", 300);
                int selSpd = 3;
                for (int i = 0; i < SPEED_VALUES.length; i++) {
                    if (curSpd <= SPEED_VALUES[i]) {
                        selSpd = i;
                        break;
                    }
                }
                new AlertDialog.Builder(requireContext(), OnyxPortHelper.DARK_DIALOG_THEME)
                        .setTitle("Zoom speed")
                        .setSingleChoiceItems(SPEED_NAMES, selSpd, (d, which) -> {
                            d.dismiss();
                            int val = (which >= 0 && which < SPEED_VALUES.length) ? SPEED_VALUES[which] : 300;
                            p.edit().putInt("speed_pct", val).apply();
                            refreshSummaries();
                        })
                        .setNegativeButton("Cancel", null)
                        .show();
                return true;
            case "pref_zoom_mod_ratios":
                String curRat = p.getString("extra_ratios", "3.0,5.0,7.5,10.0");
                int selRat = 0;
                for (int i = 0; i < RATIO_PRESETS.length; i++) {
                    if (RATIO_PRESETS[i].equals(curRat)) {
                        selRat = i;
                        break;
                    }
                }
                new AlertDialog.Builder(requireContext(), OnyxPortHelper.DARK_DIALOG_THEME)
                        .setTitle("Extra zoom ratios preset")
                        .setSingleChoiceItems(RATIO_PRESETS, selRat, (d, which) -> {
                            d.dismiss();
                            String val = (which >= 0 && which < RATIO_PRESETS.length)
                                    ? RATIO_PRESETS[which] : RATIO_PRESETS[0];
                            p.edit().putString("extra_ratios", val).apply();
                            refreshSummaries();
                        })
                        .setNegativeButton("Cancel", null)
                        .show();
                return true;
            case "pref_pro_pic_q":
                showNumberDialog(true);
                return true;
            case "pref_pro_ultrahdr":
                new AlertDialog.Builder(requireContext(), OnyxPortHelper.DARK_DIALOG_THEME)
                        .setTitle("Ultra HDR (GainMap) mode")
                        .setSingleChoiceItems(ULTRA_HDR_LABELS, OnyxPortHelper.getUltraHdrMode(), (d, which) -> {
                            d.dismiss();
                            p.edit().putInt("pro_ultrahdr_mode", which).apply();
                            refreshSummaries();
                        })
                        .setNegativeButton("Cancel", null)
                        .show();
                return true;
            case "pref_pro_slowmo_hfr":
                toggleBool(p, "pro_slowmo_hfr", true);
                return true;
            case "pref_pro_unlim_dur":
                toggleBool(p, "pro_unlimited_dur", true);
                return true;
            case "pref_pro_thermal":
                toggleBool(p, "pro_bypass_thermal", true);
                return true;
            case "pref_pro_battery":
                toggleBool(p, "pro_bypass_battery", true);
                return true;
            case "pref_pro_mute":
                toggleBool(p, "pro_force_mute", false);
                return true;
            case "pref_pro_about":
                OnyxPortHelper.openTelegramArchive(requireContext());
                return true;
            case "pref_pro_vid_br":
                int curV = OnyxPortHelper.getVideoBitrateMbps();
                int selV = VIDEO_BITRATE_LABELS.length - 1;
                for (int i = 0; i < VIDEO_BITRATE_VALUES.length; i++) {
                    if (curV == VIDEO_BITRATE_VALUES[i]) {
                        selV = i;
                        break;
                    }
                }
                new AlertDialog.Builder(requireContext(), OnyxPortHelper.DARK_DIALOG_THEME)
                        .setTitle("Video bitrate")
                        .setSingleChoiceItems(VIDEO_BITRATE_LABELS, selV, (d, which) -> {
                            d.dismiss();
                            if (which == VIDEO_BITRATE_LABELS.length - 1) {
                                showNumberDialog(false);
                                return;
                            }
                            int val = (which >= 0 && which < VIDEO_BITRATE_VALUES.length)
                                    ? VIDEO_BITRATE_VALUES[which] : 0;
                            p.edit().putInt("pro_video_bitrate", val).apply();
                            refreshSummaries();
                        })
                        .setNegativeButton("Cancel", null)
                        .show();
                return true;
            case "pref_pro_aud_br":
                int curA = OnyxPortHelper.getAudioBitrateKbps();
                int selA = 0;
                for (int i = 0; i < AUDIO_BITRATE_VALUES.length; i++) {
                    if (curA <= AUDIO_BITRATE_VALUES[i]) {
                        selA = i;
                        break;
                    }
                    selA = i;
                }
                new AlertDialog.Builder(requireContext(), OnyxPortHelper.DARK_DIALOG_THEME)
                        .setTitle("Audio bitrate (AAC 48 kHz)")
                        .setSingleChoiceItems(AUDIO_BITRATE_LABELS, selA, (d, which) -> {
                            d.dismiss();
                            int val = (which >= 0 && which < AUDIO_BITRATE_VALUES.length)
                                    ? AUDIO_BITRATE_VALUES[which] : 0;
                            p.edit().putInt("pro_audio_bitrate", val).apply();
                            refreshSummaries();
                        })
                        .setNegativeButton("Cancel", null)
                        .show();
                return true;
            default:
                return false;
        }
    }

    private int dp(Context ctx, float v) {
        return Math.round(v * ctx.getResources().getDisplayMetrics().density);
    }

    private void showAppIconDialog() {
        Context ctx = requireContext();
        int curIdx = OnyxPortHelper.getAppIconIndex();

        ScrollView scroll = new ScrollView(ctx);
        LinearLayout list = new LinearLayout(ctx);
        list.setOrientation(LinearLayout.VERTICAL);
        int padH = dp(ctx, 18);
        int padV = dp(ctx, 12);
        list.setPadding(padH, padV, padH, padV);
        scroll.addView(list);

        final AlertDialog[] dlgRef = new AlertDialog[1];
        String pkg = ctx.getPackageName();

        for (int i = 0; i < OnyxPortHelper.APP_ICON_LABELS.length; i++) {
            final int idx = i;
            boolean selected = (i == curIdx);

            LinearLayout card = new LinearLayout(ctx);
            card.setOrientation(LinearLayout.HORIZONTAL);
            card.setGravity(Gravity.CENTER_VERTICAL);
            int cPadH = dp(ctx, 14);
            int cPadV = dp(ctx, 11);
            card.setPadding(cPadH, cPadV, cPadH, cPadV);

            GradientDrawable bg = new GradientDrawable();
            bg.setCornerRadius(dp(ctx, 16));
            bg.setColor(selected ? Color.parseColor("#2A2E38") : Color.parseColor("#1A1C22"));
            bg.setStroke(dp(ctx, selected ? 1.5f : 1f),
                    selected ? Color.parseColor("#E30613") : Color.parseColor("#2C303A"));
            card.setBackground(bg);

            LinearLayout.LayoutParams cardLp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            cardLp.bottomMargin = dp(ctx, 10);
            card.setLayoutParams(cardLp);

            // Live adaptive icon preview clipped to smooth squircle
            ImageView iconView = new ImageView(ctx);
            int iconSize = dp(ctx, 50);
            LinearLayout.LayoutParams ivLp = new LinearLayout.LayoutParams(iconSize, iconSize);
            ivLp.rightMargin = dp(ctx, 14);
            iconView.setLayoutParams(ivLp);
            iconView.setScaleType(ImageView.ScaleType.CENTER_CROP);
            final float radius = dp(ctx, 14);
            iconView.setOutlineProvider(new ViewOutlineProvider() {
                @Override
                public void getOutline(View view, Outline outline) {
                    outline.setRoundRect(0, 0, view.getWidth(), view.getHeight(), radius);
                }
            });
            iconView.setClipToOutline(true);

            int resId = ctx.getResources().getIdentifier(
                    OnyxPortHelper.APP_ICON_MIPMAPS[i], "mipmap", pkg);
            if (resId != 0) {
                try {
                    Drawable dr = ctx.getDrawable(resId);
                    if (dr != null) iconView.setImageDrawable(dr);
                } catch (Throwable ignored) {}
            }
            card.addView(iconView);

            // Title + subtitle column
            LinearLayout textCol = new LinearLayout(ctx);
            textCol.setOrientation(LinearLayout.VERTICAL);
            LinearLayout.LayoutParams tcLp = new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            textCol.setLayoutParams(tcLp);

            TextView tvTitle = new TextView(ctx);
            tvTitle.setText(OnyxPortHelper.APP_ICON_LABELS[i]);
            tvTitle.setTextColor(Color.WHITE);
            tvTitle.setTextSize(15f);
            tvTitle.setTypeface(Typeface.DEFAULT_BOLD);
            textCol.addView(tvTitle);

            TextView tvSub = new TextView(ctx);
            tvSub.setText(OnyxPortHelper.APP_ICON_SUBTITLES[i]);
            tvSub.setTextColor(Color.parseColor("#9AA0A6"));
            tvSub.setTextSize(12f);
            tvSub.setPadding(0, dp(ctx, 2), 0, 0);
            textCol.addView(tvSub);

            card.addView(textCol);

            // Active pill badge
            if (selected) {
                TextView badge = new TextView(ctx);
                badge.setText("\u2713");
                badge.setTextColor(Color.WHITE);
                badge.setTextSize(13f);
                badge.setTypeface(Typeface.DEFAULT_BOLD);
                badge.setGravity(Gravity.CENTER);
                int bSize = dp(ctx, 26);
                LinearLayout.LayoutParams bLp = new LinearLayout.LayoutParams(bSize, bSize);
                bLp.leftMargin = dp(ctx, 8);
                badge.setLayoutParams(bLp);
                GradientDrawable bBg = new GradientDrawable();
                bBg.setShape(GradientDrawable.OVAL);
                bBg.setColor(Color.parseColor("#E30613"));
                badge.setBackground(bBg);
                card.addView(badge);
            }

            card.setOnClickListener(v -> {
                OnyxPortHelper.applyAppIcon(ctx, idx);
                refreshSummaries();
                if (dlgRef[0] != null) dlgRef[0].dismiss();
            });

            list.addView(card);
        }

        dlgRef[0] = new AlertDialog.Builder(ctx, OnyxPortHelper.DARK_DIALOG_THEME)
                .setTitle("Choose App Icon")
                .setView(scroll)
                .setNegativeButton("Close", null)
                .create();
        dlgRef[0].show();
    }

    private void showNumberDialog(boolean isPhoto) {
        Context ctx = requireContext();
        LinearLayout root = new LinearLayout(ctx);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(60, 24, 60, 12);

        TextView msg = new TextView(ctx);
        msg.setText(isPhoto
                ? "Enter quality 1-100% (0 = Stock). 50MP auto-capped at 95% for stability."
                : "Enter custom video bitrate in Mbps (5-500, 0 = Stock).");
        msg.setTextSize(13f);
        msg.setTextColor(OnyxPortHelper.COLOR_LABEL);
        msg.setPadding(0, 0, 0, 12);
        root.addView(msg);

        EditText input = new EditText(ctx);
        input.setInputType(InputType.TYPE_CLASS_NUMBER);
        input.setSingleLine(true);
        input.setTextColor(OnyxPortHelper.COLOR_TEXT);
        input.setHintTextColor(OnyxPortHelper.COLOR_HINT);
        input.setHint(isPhoto ? "e.g. 98 (0 = Stock)" : "e.g. 120 (0 = Stock)");
        int cur = isPhoto ? OnyxPortHelper.getPhotoQualityPct() : OnyxPortHelper.getVideoBitrateMbps();
        if (cur > 0) {
            String s = String.valueOf(cur);
            input.setText(s);
            input.setSelection(s.length());
        }
        root.addView(input);

        String prefKey = isPhoto ? "pro_photo_quality" : "pro_video_bitrate";
        new AlertDialog.Builder(ctx, OnyxPortHelper.DARK_DIALOG_THEME)
                .setTitle(isPhoto ? "Photo JPEG / HEIC quality (%)" : "Custom video bitrate (Mbps)")
                .setView(root)
                .setPositiveButton("Apply", (d, w) -> {
                    SharedPreferences p = OnyxPortHelper.getPrefs();
                    if (p == null) return;
                    try {
                        String raw = input.getText().toString().trim();
                        int val = raw.isEmpty() ? 0 : Integer.parseInt(raw);
                        if (val < 0) val = 0;
                        if (isPhoto) {
                            val = Math.min(100, val);
                        } else if (val > 0) {
                            val = Math.max(5, Math.min(500, val));
                        }
                        p.edit().putInt(prefKey, val).apply();
                        refreshSummaries();
                    } catch (Throwable ignored) {}
                })
                .setNeutralButton("Reset Stock", (d, w) -> {
                    SharedPreferences p = OnyxPortHelper.getPrefs();
                    if (p == null) return;
                    p.edit().putInt(prefKey, 0).apply();
                    refreshSummaries();
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void toggleBool(SharedPreferences p, String key, boolean def) {
        p.edit().putBoolean(key, !p.getBoolean(key, def)).apply();
        refreshSummaries();
    }

    @Override
    public void onResume() {
        super.onResume();
        refreshSummaries();
    }

    @Override
    public void registerPreferenceListener() {}
}
