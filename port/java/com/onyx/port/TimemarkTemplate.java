// Copyright (C) 2026 IRedDragonICY
// SPDX-License-Identifier: GPL-3.0-or-later

package com.onyx.port;

import android.content.SharedPreferences;
import android.os.Environment;
import android.util.Log;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Serializable Timemark template model + 45 authentic presets extracted from
 * Timemark (com.oceangalaxy.camera.new) plus popular Indonesian work brands,
 * official bundled logos, Photo Code authenticity stamp, and JSON backup.
 */
public final class TimemarkTemplate {
    private static final String TAG = "OnyxTimemark";
    private static final String PREF_TEMPLATES_JSON = "pref_port_tm_templates_v3";
    private static final String PREF_ACTIVE_ID = "pref_port_tm_active_id_v3";

    public static final String CAT_POPULAR = "popular";
    public static final String CAT_BRAND = "brand";
    public static final String CAT_CUSTOM = "custom";

    public static final int STYLE_CLASSIC_BAR = 0;     // Big clock | date + clean shadowed info (Timemark id2/34)
    public static final int STYLE_GPS_MAP_CARD = 1;    // Mini-Map left + dark glass info right (Timemark id43/150)
    public static final int STYLE_ATTENDANCE_PILL = 2; // Colored pill header + dark card (Timemark id1/10/21)
    public static final int STYLE_PROJECT_TABLE = 3;   // Colored header banner + light structured table card (Timemark id100/110/120)
    public static final int STYLE_VERIFIED_BADGE = 4;  // Verified GPS & Time checkmark stamp card (Timemark id80/90)
    public static final int STYLE_TWO_TONE = 5;        // Solid accent time block left + dark info right (Timemark id200)
    public static final int STYLE_BOTTOM_STRIP = 6;    // Full-width edge-to-edge bottom bar (Timemark id20)
    public static final int STYLE_MINIMAL_CLEAN = 7;   // Ultra-clean shadowed text, no card/map (Timemark simple)
    public static final int STYLE_COUNT = 8;

    public String id;
    public String name;
    public String category = CAT_POPULAR;
    public int style = STYLE_GPS_MAP_CARD;
    public float normX = 0.03f;   // 0.0..1.0 within (viewW - cardW)
    public float normY = 0.94f;   // 0.0..1.0 within (viewH - cardH)
    public float scale = 1.0f;    // 0.70..1.45
    public float bgAlpha = 0.78f; // 0.0..0.95
    public int accentColor = 0xFFFFC233;

    public boolean showTime = true;
    public boolean showSeconds = true;
    public boolean showAddress = true;
    public boolean showCoords = true;
    public boolean showAltitude = false;
    public boolean showCompass = false;
    public boolean showMap = true;
    public boolean showPhotoCode = false;

    public String customTitle = "";
    public String customNote = "";
    public String logoAsset = "";     // filename in assets/timemark_logos/
    public String logoBadgeText = ""; // crisp pill fallback when no PNG asset

    public TimemarkTemplate() {}

    public static String styleLabel(int style) {
        switch (style) {
            case STYLE_CLASSIC_BAR: return "Classic Clock";
            case STYLE_GPS_MAP_CARD: return "GPS Map Card";
            case STYLE_ATTENDANCE_PILL: return "Attendance Pill";
            case STYLE_PROJECT_TABLE: return "Project Report";
            case STYLE_VERIFIED_BADGE: return "Verified Stamp";
            case STYLE_TWO_TONE: return "Two-Tone Split";
            case STYLE_BOTTOM_STRIP: return "Bottom Strip";
            case STYLE_MINIMAL_CLEAN: return "Minimal Clean";
            default: return "Custom";
        }
    }

    public TimemarkTemplate copy() {
        TimemarkTemplate c = new TimemarkTemplate();
        c.id = this.id;
        c.name = this.name;
        c.category = this.category;
        c.style = this.style;
        c.normX = this.normX;
        c.normY = this.normY;
        c.scale = this.scale;
        c.bgAlpha = this.bgAlpha;
        c.accentColor = this.accentColor;
        c.showTime = this.showTime;
        c.showSeconds = this.showSeconds;
        c.showAddress = this.showAddress;
        c.showCoords = this.showCoords;
        c.showAltitude = this.showAltitude;
        c.showCompass = this.showCompass;
        c.showMap = this.showMap;
        c.showPhotoCode = this.showPhotoCode;
        c.customTitle = this.customTitle;
        c.customNote = this.customNote;
        c.logoAsset = this.logoAsset;
        c.logoBadgeText = this.logoBadgeText;
        return c;
    }

    public JSONObject toJson() {
        JSONObject o = new JSONObject();
        try {
            o.put("id", id != null ? id : "custom");
            o.put("name", name != null ? name : "Custom");
            o.put("category", category != null ? category : CAT_CUSTOM);
            o.put("style", style);
            o.put("normX", normX);
            o.put("normY", normY);
            o.put("scale", scale);
            o.put("bgAlpha", bgAlpha);
            o.put("accentColor", accentColor);
            o.put("showTime", showTime);
            o.put("showSeconds", showSeconds);
            o.put("showAddress", showAddress);
            o.put("showCoords", showCoords);
            o.put("showAltitude", showAltitude);
            o.put("showCompass", showCompass);
            o.put("showMap", showMap);
            o.put("showPhotoCode", showPhotoCode);
            o.put("customTitle", customTitle != null ? customTitle : "");
            o.put("customNote", customNote != null ? customNote : "");
            o.put("logoAsset", logoAsset != null ? logoAsset : "");
            o.put("logoBadgeText", logoBadgeText != null ? logoBadgeText : "");
        } catch (Throwable t) {
            Log.e(TAG, "toJson failed", t);
        }
        return o;
    }

    public static TimemarkTemplate fromJson(JSONObject o) {
        TimemarkTemplate t = new TimemarkTemplate();
        if (o == null) return t;
        t.id = o.optString("id", "tpl_" + System.currentTimeMillis());
        t.name = o.optString("name", "Custom");
        t.category = o.optString("category", CAT_CUSTOM);
        t.style = Math.max(0, Math.min(STYLE_COUNT - 1, o.optInt("style", STYLE_GPS_MAP_CARD)));
        t.normX = clamp((float) o.optDouble("normX", 0.03), 0f, 1f);
        t.normY = clamp((float) o.optDouble("normY", 0.94), 0f, 1f);
        t.scale = clamp((float) o.optDouble("scale", 1.0), 0.70f, 1.45f);
        t.bgAlpha = clamp((float) o.optDouble("bgAlpha", 0.78), 0f, 0.95f);
        t.accentColor = o.optInt("accentColor", 0xFFFFC233);
        t.showTime = o.optBoolean("showTime", true);
        t.showSeconds = o.optBoolean("showSeconds", true);
        t.showAddress = o.optBoolean("showAddress", true);
        t.showCoords = o.optBoolean("showCoords", true);
        t.showAltitude = o.optBoolean("showAltitude", false);
        t.showCompass = o.optBoolean("showCompass", false);
        t.showMap = o.optBoolean("showMap", true);
        t.showPhotoCode = o.optBoolean("showPhotoCode", false);
        t.customTitle = o.optString("customTitle", "");
        t.customNote = o.optString("customNote", "");
        t.logoAsset = o.optString("logoAsset", "");
        t.logoBadgeText = o.optString("logoBadgeText", "");
        return t;
    }

    private static float clamp(float v, float lo, float hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    private static TimemarkTemplate make(
            String id, String name, String cat, int style, int accent,
            float bgAlpha, float scale, float nx, float ny,
            boolean sec, boolean addr, boolean coords, boolean alt, boolean compass, boolean map, boolean code,
            String title, String note, String logoAsset, String badge) {
        TimemarkTemplate t = new TimemarkTemplate();
        t.id = id;
        t.name = name;
        t.category = cat;
        t.style = style;
        t.accentColor = accent;
        t.bgAlpha = bgAlpha;
        t.scale = scale;
        t.normX = nx;
        t.normY = ny;
        t.showTime = true;
        t.showSeconds = sec;
        t.showAddress = addr;
        t.showCoords = coords;
        t.showAltitude = alt;
        t.showCompass = compass;
        t.showMap = map;
        t.showPhotoCode = code;
        t.customTitle = title;
        t.customNote = note;
        t.logoAsset = logoAsset;
        t.logoBadgeText = badge;
        return t;
    }

    public static List<TimemarkTemplate> defaultTemplates() {
        List<TimemarkTemplate> L = new ArrayList<>();

        // ═══════════════════════════════════════════════════════════════════
        // POPULAR USE CASES (21 — extracted directly from Timemark DB)
        // ═══════════════════════════════════════════════════════════════════
        L.add(make("tm_time_loc", "Time & Location", CAT_POPULAR, STYLE_CLASSIC_BAR, 0xFFFFC233,
                0.0f, 1.0f, 0.04f, 0.94f, false, true, true, false, false, false, true,
                "", "", "", ""));
        L.add(make("tm_clock_in", "Clock In", CAT_POPULAR, STYLE_ATTENDANCE_PILL, 0xFF2888A6,
                0.78f, 1.0f, 0.03f, 0.94f, true, true, true, false, false, true, true,
                "CLOCK IN", "Work Attendance", "", ""));
        L.add(make("tm_patrol", "Patrol", CAT_POPULAR, STYLE_GPS_MAP_CARD, 0xFF0023FF,
                0.80f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, true, false,
                "SECURITY PATROL", "Work Record", "", ""));
        L.add(make("tm_completed", "Completed", CAT_POPULAR, STYLE_VERIFIED_BADGE, 0xFF391A13,
                0.82f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "COMPLETED", "", "", ""));
        L.add(make("tm_custom_text", "Custom Text", CAT_POPULAR, STYLE_CLASSIC_BAR, 0xFFFFC233,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, false, false, true,
                "CUSTOM TEXT", "Field Note", "", ""));
        L.add(make("tm_transport", "Transport", CAT_POPULAR, STYLE_TWO_TONE, 0xFF1E40AF,
                0.82f, 0.96f, 0.03f, 0.94f, false, true, true, false, false, true, false,
                "TRANSPORT", "Plat: B 888 UU", "", ""));
        L.add(make("tm_inspection", "Inspection", CAT_POPULAR, STYLE_GPS_MAP_CARD, 0xFFFA4700,
                0.82f, 0.96f, 0.03f, 0.94f, false, true, true, true, true, true, false,
                "INSPECTION", "", "", ""));
        L.add(make("tm_visit_report", "Visit Report", CAT_POPULAR, STYLE_ATTENDANCE_PILL, 0xFF2888A6,
                0.78f, 0.96f, 0.03f, 0.94f, false, true, true, false, false, true, true,
                "VISIT REPORT", "Daily Visit", "", ""));
        L.add(make("tm_timeproof", "TimeProof", CAT_POPULAR, STYLE_VERIFIED_BADGE, 0xFF2888A6,
                0.80f, 0.98f, 0.03f, 0.04f, true, true, true, false, false, false, true,
                "TIME PROOF", "", "", ""));
        L.add(make("tm_map", "Map", CAT_POPULAR, STYLE_GPS_MAP_CARD, 0xFFFFC233,
                0.78f, 1.0f, 0.03f, 0.94f, false, true, true, false, false, true, false,
                "", "", "", ""));
        L.add(make("tm_express", "Express", CAT_POPULAR, STYLE_TWO_TONE, 0xFFFF0000,
                0.82f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "EXPRESS", "Proof of Delivery", "", ""));
        L.add(make("tm_sheet", "Sheet", CAT_POPULAR, STYLE_PROJECT_TABLE, 0xFF0A66C2,
                0.92f, 0.95f, 0.03f, 0.94f, false, true, true, false, false, false, false,
                "WORK RECORD", "Status: Completed", "", ""));
        L.add(make("tm_cleaned", "Cleaned", CAT_POPULAR, STYLE_VERIFIED_BADGE, 0xFF004B92,
                0.82f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "CLEANED", "REPORT", "", ""));
        L.add(make("tm_project", "Project", CAT_POPULAR, STYLE_PROJECT_TABLE, 0xFFFC9216,
                0.92f, 0.95f, 0.03f, 0.94f, false, true, true, true, false, false, false,
                "PROJECT", "Team: Field Ops", "", ""));
        L.add(make("tm_loc_weather", "Location & Weather", CAT_POPULAR, STYLE_CLASSIC_BAR, 0xFFFFC233,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, true, false, false,
                "", "", "", ""));
        L.add(make("tm_construction", "Construction Record", CAT_POPULAR, STYLE_PROJECT_TABLE, 0xFFFC9216,
                0.92f, 0.94f, 0.03f, 0.94f, false, true, true, true, false, false, false,
                "CONSTRUCTION RECORD", "Site Progress", "", ""));
        L.add(make("tm_service", "Service", CAT_POPULAR, STYLE_PROJECT_TABLE, 0xFFFFC233,
                0.92f, 0.94f, 0.03f, 0.94f, false, true, true, false, false, false, false,
                "SERVICE REPORT", "1. Service details", "", ""));
        L.add(make("tm_work_report", "Work Report", CAT_POPULAR, STYLE_BOTTOM_STRIP, 0xFFFC9216,
                0.82f, 0.96f, 0.0f, 1.0f, false, true, true, false, false, true, false,
                "WORK REPORT", "", "", ""));
        L.add(make("tm_activity", "Activity Record", CAT_POPULAR, STYLE_VERIFIED_BADGE, 0xFF131F23,
                0.84f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "ACTIVITY RECORD", "", "", ""));
        L.add(make("tm_services_clean", "Services", CAT_POPULAR, STYLE_ATTENDANCE_PILL, 0xFFF1E8DA,
                0.80f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "COMPLETED", "", "", ""));
        L.add(make("tm_simple", "Simple style", CAT_POPULAR, STYLE_MINIMAL_CLEAN, 0xFFFFC233,
                0.0f, 0.98f, 0.97f, 0.94f, false, true, false, false, false, false, false,
                "", "", "", ""));

        // ═══════════════════════════════════════════════════════════════════
        // BRAND & KERJA — 18 Official Timemark Indonesian Logos + 6 Extra
        // ═══════════════════════════════════════════════════════════════════
        L.add(make("br_jte", "J&T Express", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFF2888A6,
                0.80f, 0.98f, 0.03f, 0.94f, true, true, true, false, false, false, true,
                "B 888 UU", "J&T Express Delivery", "jte.png", ""));
        L.add(make("br_spx", "SPX Express", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFFEE4D2D,
                0.80f, 0.98f, 0.03f, 0.94f, true, true, true, false, false, false, true,
                "B 888 UU", "SPX Express Delivery", "spxexpress.png", ""));
        L.add(make("br_pln", "PLN", CAT_BRAND, STYLE_GPS_MAP_CARD, 0xFF404040,
                0.82f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, true, true,
                "SECURITY PATROL", "Work Record", "pln.png", ""));
        L.add(make("br_kai", "KAI", CAT_BRAND, STYLE_CLASSIC_BAR, 0xFFFFC233,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, true, false, false,
                "", "PT Kereta Api Indonesia", "kai.png", ""));
        L.add(make("br_g4s", "G4S Security", CAT_BRAND, STYLE_GPS_MAP_CARD, 0xFF0023FF,
                0.82f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, true, false,
                "SECURITY PATROL", "Work Record", "gss.png", ""));
        L.add(make("br_telkom", "Telkom Akses", CAT_BRAND, STYLE_CLASSIC_BAR, 0xFFC62A1F,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, false, false, true,
                "", "Telkom Akses", "telkom.png", ""));
        L.add(make("br_adhi", "Adhi Karya", CAT_BRAND, STYLE_VERIFIED_BADGE, 0xFF391A13,
                0.82f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "COMPLETED", "PT Adhi Karya (Persero) Tbk", "adhi.png", ""));
        L.add(make("br_hk", "HK & JAYA", CAT_BRAND, STYLE_PROJECT_TABLE, 0xFFFC9216,
                0.92f, 0.94f, 0.03f, 0.94f, false, true, true, true, false, false, false,
                "CONSTRUCTION RECORD", "HK & JAYA", "hk.png", ""));
        L.add(make("br_kfc", "KFC", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFFFF0000,
                0.80f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, false,
                "COMPLETED", "KFC Indonesia", "kfc.png", ""));
        L.add(make("br_qmb", "QMB", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFF2888A6,
                0.80f, 0.98f, 0.03f, 0.94f, true, true, true, false, false, false, true,
                "CLOCK IN", "QMB New Energy", "qmb.png", ""));
        L.add(make("br_indomaret", "Indomaret", CAT_BRAND, STYLE_CLASSIC_BAR, 0xFFFFC233,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, false, false, true,
                "", "Indomaret", "indomaret.png", ""));
        L.add(make("br_aice", "Aice", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFF2888A6,
                0.80f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, false,
                "CLOCK IN", "Aice Ice Cream", "aice.png", ""));
        L.add(make("br_oppo", "OPPO", CAT_BRAND, STYLE_CLASSIC_BAR, 0xFF1CCC00,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, false, false, false,
                "", "OPPO Indonesia", "oppo.png", ""));
        L.add(make("br_khongguan", "Khong Guan", CAT_BRAND, STYLE_CLASSIC_BAR, 0xFFFF0000,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, false, false, false,
                "", "Khong Guan", "khongguan.png", ""));
        L.add(make("br_indomie", "Indomie", CAT_BRAND, STYLE_GPS_MAP_CARD, 0xFFFFC233,
                0.80f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, true, false,
                "", "Indomie", "indomie.png", ""));
        L.add(make("br_tss", "TSS", CAT_BRAND, STYLE_VERIFIED_BADGE, 0xFF004B92,
                0.82f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, false,
                "CLEANED", "TSS Facility", "tss.png", ""));
        L.add(make("br_wahana", "Wahana Express", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFF2888A6,
                0.80f, 0.98f, 0.03f, 0.94f, true, true, true, false, false, false, true,
                "B 888 UU", "Wahana Express", "wahanaexpress.png", ""));
        L.add(make("br_smartfren", "Smartfren", CAT_BRAND, STYLE_CLASSIC_BAR, 0xFFC62A1F,
                0.0f, 0.98f, 0.04f, 0.94f, false, true, true, false, false, false, true,
                "", "Smartfren", "smartfren.png", ""));

        // 6 Extra Popular Indonesian Work Brands (badge pill)
        L.add(make("br_wings", "Wings Group", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFFE60012,
                0.80f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "CLOCK IN", "Kunjungan Toko / Sales", "", "WINGS"));
        L.add(make("br_unilever", "Unilever", CAT_BRAND, STYLE_PROJECT_TABLE, 0xFF1F36C7,
                0.92f, 0.94f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "VISIT REPORT", "Audit Display / Merchandising", "", "UNILEVER"));
        L.add(make("br_pointcoffee", "Point Coffee", CAT_BRAND, STYLE_ATTENDANCE_PILL, 0xFF00704A,
                0.80f, 0.98f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "OUTLET CHECK", "Quality Control", "", "POINT COFFEE"));
        L.add(make("br_shopeefood", "ShopeeFood", CAT_BRAND, STYLE_TWO_TONE, 0xFFEE4D2D,
                0.82f, 0.98f, 0.03f, 0.94f, true, true, true, false, false, false, true,
                "DELIVERY", "ShopeeFood Driver", "", "SHOPEEFOOD"));
        L.add(make("br_bri", "BRI", CAT_BRAND, STYLE_PROJECT_TABLE, 0xFF00529C,
                0.92f, 0.94f, 0.03f, 0.94f, false, true, true, false, false, false, true,
                "LAPORAN KERJA", "Bank Rakyat Indonesia", "", "BRI"));
        L.add(make("br_pupr", "PUPR", CAT_BRAND, STYLE_PROJECT_TABLE, 0xFF0D47A1,
                0.92f, 0.94f, 0.03f, 0.94f, false, true, true, true, false, false, true,
                "PROYEK PUPR", "Monitoring Lapangan", "", "PUPR"));

        return L;
    }

    public static List<TimemarkTemplate> loadAll() {
        SharedPreferences p = OnyxPortHelper.getPrefs();
        if (p != null) {
            String raw = p.getString(PREF_TEMPLATES_JSON, null);
            if (raw != null && !raw.isEmpty()) {
                try {
                    JSONArray arr = new JSONArray(raw);
                    List<TimemarkTemplate> list = new ArrayList<>();
                    for (int i = 0; i < arr.length(); i++) {
                        list.add(fromJson(arr.getJSONObject(i)));
                    }
                    if (!list.isEmpty()) return list;
                } catch (Throwable t) {
                    Log.w(TAG, "loadAll parse failed, resetting defaults", t);
                }
            }
        }
        List<TimemarkTemplate> defs = defaultTemplates();
        saveAll(defs);
        return defs;
    }

    public static void saveAll(List<TimemarkTemplate> list) {
        SharedPreferences p = OnyxPortHelper.getPrefs();
        if (p == null || list == null) return;
        JSONArray arr = new JSONArray();
        for (TimemarkTemplate t : list) {
            arr.put(t.toJson());
        }
        p.edit().putString(PREF_TEMPLATES_JSON, arr.toString()).apply();
    }

    public static String getActiveId() {
        SharedPreferences p = OnyxPortHelper.getPrefs();
        return (p != null) ? p.getString(PREF_ACTIVE_ID, "tm_time_loc") : "tm_time_loc";
    }

    public static void setActiveId(String id) {
        SharedPreferences p = OnyxPortHelper.getPrefs();
        if (p != null && id != null) {
            p.edit().putString(PREF_ACTIVE_ID, id).apply();
        }
    }

    public static TimemarkTemplate loadActive() {
        List<TimemarkTemplate> list = loadAll();
        String activeId = getActiveId();
        for (TimemarkTemplate t : list) {
            if (activeId.equals(t.id)) return t;
        }
        return list.get(0);
    }

    public static void saveOrUpdate(TimemarkTemplate tpl) {
        if (tpl == null) return;
        List<TimemarkTemplate> list = loadAll();
        boolean replaced = false;
        for (int i = 0; i < list.size(); i++) {
            if (tpl.id != null && tpl.id.equals(list.get(i).id)) {
                list.set(i, tpl.copy());
                replaced = true;
                break;
            }
        }
        if (!replaced) {
            if (tpl.id == null || tpl.id.isEmpty()) {
                tpl.id = "custom_" + System.currentTimeMillis();
            }
            list.add(tpl.copy());
        }
        saveAll(list);
        setActiveId(tpl.id);
    }

    public static boolean deleteById(String id) {
        if (id == null) return false;
        List<TimemarkTemplate> list = loadAll();
        if (list.size() <= 1) return false;
        boolean removed = false;
        for (int i = 0; i < list.size(); i++) {
            if (id.equals(list.get(i).id)) {
                list.remove(i);
                removed = true;
                break;
            }
        }
        if (removed) {
            saveAll(list);
            if (id.equals(getActiveId())) {
                setActiveId(list.get(0).id);
            }
        }
        return removed;
    }

    public static File getBackupFile() {
        File docs = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOCUMENTS);
        File dir = new File(docs, "MiuiCamera_Timemark");
        if (!dir.exists()) {
            dir.mkdirs();
        }
        return new File(dir, "templates.json");
    }

    public static String exportBackup() {
        try {
            File out = getBackupFile();
            List<TimemarkTemplate> list = loadAll();
            JSONArray arr = new JSONArray();
            for (TimemarkTemplate t : list) arr.put(t.toJson());
            try (FileOutputStream fos = new FileOutputStream(out)) {
                fos.write(arr.toString(2).getBytes(StandardCharsets.UTF_8));
            }
            return out.getAbsolutePath();
        } catch (Throwable t) {
            Log.e(TAG, "exportBackup failed", t);
            return null;
        }
    }

    public static int importBackup() {
        try {
            File in = getBackupFile();
            if (!in.isFile()) return -1;
            byte[] buf = new byte[(int) in.length()];
            try (FileInputStream fis = new FileInputStream(in)) {
                int off = 0;
                while (off < buf.length) {
                    int r = fis.read(buf, off, buf.length - off);
                    if (r < 0) break;
                    off += r;
                }
            }
            JSONArray arr = new JSONArray(new String(buf, StandardCharsets.UTF_8));
            List<TimemarkTemplate> imported = new ArrayList<>();
            for (int i = 0; i < arr.length(); i++) {
                imported.add(fromJson(arr.getJSONObject(i)));
            }
            if (imported.isEmpty()) return 0;
            saveAll(imported);
            setActiveId(imported.get(0).id);
            return imported.size();
        } catch (Throwable t) {
            Log.e(TAG, "importBackup failed", t);
            return -1;
        }
    }
}
