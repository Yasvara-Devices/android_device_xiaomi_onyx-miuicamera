// Copyright (C) 2026 IRedDragonICY
// SPDX-License-Identifier: GPL-3.0-or-later

package com.onyx.port;

import android.app.AlertDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.DashPathEffect;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.location.Address;
import android.location.Geocoder;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.lang.ref.WeakReference;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Full Timemark Engine for MiuiCamera:
 *  - Live GPS, Reverse Geocoding, Altitude, Compass & OSM Mini-Map tile cache
 *  - Single 1:1 WYSIWYG Canvas renderer shared by live viewfinder & JPEG burn-in
 *  - Interactive Drag-and-Drop Edit Mode directly on the viewfinder
 *  - Multi-template Save / Load / Delete / Export / Import
 *  - EXIF-preserving 1:1 JPEG burn-in on photo capture
 */
public final class TimemarkManager {
    private static final String TAG = "OnyxTimemark";
    private static final String PREF_ENABLED = "pref_port_tm_enabled";
    private static final String OVERLAY_TAG = "onyx_timemark_overlay";
    private static final String TOOLBAR_TAG = "onyx_timemark_toolbar";

    private static boolean sInit;
    private static boolean sEnabled;
    private static boolean sEditMode;
    private static TimemarkTemplate sActiveTemplate;

    private static WeakReference<ViewGroup> sTopBarRef = new WeakReference<>(null);
    private static WeakReference<TimemarkOverlayView> sOverlayRef = new WeakReference<>(null);
    private static WeakReference<View> sToolbarRef = new WeakReference<>(null);

    private static final Handler sMainHandler = new Handler(Looper.getMainLooper());
    private static final ExecutorService sBgExec = Executors.newSingleThreadExecutor();

    // Live telemetry state (volatile for safe read on JPEG save thread)
    private static volatile boolean sHasFix;
    private static volatile double sLat;
    private static volatile double sLon;
    private static volatile float sAccuracy;
    private static volatile double sAltitude;
    private static volatile boolean sHasAltitude;
    private static volatile float sAzimuthDeg = -1f;
    private static volatile String sAddressLine = "";
    private static volatile double sLastGeoLat = Double.NaN;
    private static volatile double sLastGeoLon = Double.NaN;
    private static volatile long sLastGeoMs;

    // Mini-map cached tile
    private static volatile String sLastMapKey = "";
    private static volatile Bitmap sMapCropBitmap;

    // App context + cached official Timemark brand logo bitmaps
    private static volatile Context sAppCtx;
    private static final Map<String, Bitmap> sLogoCache = new HashMap<>();

    private static Bitmap getLogoBitmap(String assetName) {
        if (assetName == null || assetName.isEmpty()) return null;
        synchronized (sLogoCache) {
            if (sLogoCache.containsKey(assetName)) {
                Bitmap b = sLogoCache.get(assetName);
                return (b != null && !b.isRecycled()) ? b : null;
            }
        }
        Context ctx = sAppCtx;
        if (ctx == null) return null;
        Bitmap decoded = null;
        try (InputStream is = ctx.getAssets().open("timemark_logos/" + assetName)) {
            decoded = BitmapFactory.decodeStream(is);
        } catch (Throwable t) {
            Log.w(TAG, "logo load failed: " + assetName, t);
        }
        synchronized (sLogoCache) {
            sLogoCache.put(assetName, decoded);
        }
        return decoded;
    }

    private static String computePhotoCode(Date now) {
        long bucket = now.getTime() / 60000L;
        long h = Math.abs(bucket * 2654435761L ^ 0x5A3C9E1FL);
        String chars = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
        StringBuilder sb = new StringBuilder(10);
        for (int i = 0; i < 10; i++) {
            sb.append(chars.charAt((int) (h % chars.length())));
            h = (h / 7L) + (i * 31L + 13L);
            if (h < 0) h = -h;
        }
        return sb.toString();
    }

    private static LocationManager sLocMgr;
    private static LocationListener sLocListener;
    private static SensorManager sSensorMgr;
    private static SensorEventListener sSensorListener;
    private static boolean sTelemetryActive;

    private TimemarkManager() {}

    private static void ensureInit() {
        if (!sInit) {
            SharedPreferences p = OnyxPortHelper.getPrefs();
            if (p != null) {
                sEnabled = p.getBoolean(PREF_ENABLED, false);
            }
            sActiveTemplate = TimemarkTemplate.loadActive();
            sInit = true;
        }
        if (sActiveTemplate == null) {
            sActiveTemplate = TimemarkTemplate.loadActive();
        }
    }

    public static boolean isEnabled() {
        ensureInit();
        return sEnabled;
    }

    public static void setEnabled(boolean enabled) {
        ensureInit();
        sEnabled = enabled;
        if (!enabled) sEditMode = false;
        SharedPreferences p = OnyxPortHelper.getPrefs();
        if (p != null) {
            p.edit().putBoolean(PREF_ENABLED, enabled).apply();
        }
        ViewGroup tb = sTopBarRef.get();
        if (tb != null) {
            syncOverlay(tb);
        }
    }

    public static boolean isEditMode() {
        return sEditMode;
    }

    public static TimemarkTemplate getActiveTemplate() {
        ensureInit();
        return sActiveTemplate;
    }

    public static void setActiveTemplate(TimemarkTemplate tpl) {
        if (tpl == null) return;
        sActiveTemplate = tpl.copy();
        TimemarkTemplate.setActiveId(sActiveTemplate.id);
        invalidateOverlay();
    }

    public static void attachHost(ViewGroup topBarLayout) {
        if (topBarLayout == null) return;
        sTopBarRef = new WeakReference<>(topBarLayout);
        topBarLayout.post(() -> syncOverlay(topBarLayout));
    }

    public static void enterEditMode(Context ctx) {
        if (!isEnabled()) {
            setEnabled(true);
        }
        sEditMode = true;
        ViewGroup tb = sTopBarRef.get();
        if (tb != null) {
            syncOverlay(tb);
        }
        Toast.makeText(ctx, "Drag the Timemark card directly on screen", Toast.LENGTH_SHORT).show();
    }

    public static void exitEditMode() {
        sEditMode = false;
        TimemarkTemplate.saveOrUpdate(getActiveTemplate());
        ViewGroup tb = sTopBarRef.get();
        if (tb != null) {
            syncOverlay(tb);
        }
    }

    private static void invalidateOverlay() {
        sMainHandler.post(() -> {
            TimemarkOverlayView ov = sOverlayRef.get();
            if (ov != null) ov.invalidate();
        });
    }

    private static ViewGroup findPreviewContainer(ViewGroup topBarLayout) {
        View root = topBarLayout.getRootView();
        if (root == null) return null;
        Context ctx = topBarLayout.getContext();
        int id = ctx.getResources().getIdentifier("v6_frame_layout", "id", ctx.getPackageName());
        if (id != 0) {
            View v = root.findViewById(id);
            if (v instanceof ViewGroup) return (ViewGroup) v;
        }
        return null;
    }

    public static void syncOverlay(ViewGroup topBarLayout) {
        if (topBarLayout == null) return;
        if (sAppCtx == null && topBarLayout.getContext() != null) {
            sAppCtx = topBarLayout.getContext().getApplicationContext();
        }
        sMainHandler.post(() -> {
            try {
                ViewGroup container = findPreviewContainer(topBarLayout);
                if (container == null) return;
                Context ctx = container.getContext();

                TimemarkOverlayView ov = null;
                View existing = container.findViewWithTag(OVERLAY_TAG);
                if (existing instanceof TimemarkOverlayView) {
                    ov = (TimemarkOverlayView) existing;
                }

                if (!isEnabled()) {
                    if (ov != null) {
                        ov.setVisibility(View.GONE);
                        ov.stopTicker();
                    }
                    removeToolbar(container);
                    stopTelemetry();
                    return;
                }

                if (ov == null) {
                    ov = new TimemarkOverlayView(ctx);
                    ov.setTag(OVERLAY_TAG);
                    FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                            ViewGroup.LayoutParams.MATCH_PARENT,
                            ViewGroup.LayoutParams.MATCH_PARENT);
                    ov.setLayoutParams(lp);
                    container.addView(ov);
                }
                sOverlayRef = new WeakReference<>(ov);
                ov.setVisibility(View.VISIBLE);
                ov.bringToFront();
                ov.startTicker();
                ov.invalidate();

                startTelemetry(ctx.getApplicationContext());

                if (sEditMode) {
                    showEditToolbar(container, ctx);
                } else {
                    removeToolbar(container);
                }
            } catch (Throwable t) {
                Log.e(TAG, "syncOverlay failed", t);
            }
        });
    }

    private static void removeToolbar(ViewGroup container) {
        View tb = container.findViewWithTag(TOOLBAR_TAG);
        if (tb != null) {
            container.removeView(tb);
        }
        sToolbarRef = new WeakReference<>(null);
    }

    private static void showEditToolbar(ViewGroup container, Context ctx) {
        removeToolbar(container);
        float d = ctx.getResources().getDisplayMetrics().density;

        LinearLayout bar = new LinearLayout(ctx);
        bar.setTag(TOOLBAR_TAG);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        int padH = Math.round(10f * d);
        int padV = Math.round(6f * d);
        bar.setPadding(padH, padV, padH, padV);
        bar.setBackgroundColor(0xDD1A1A1A);
        bar.setElevation(8f * d);

        bar.addView(makeToolChip(ctx, d, " - ", v -> {
            TimemarkTemplate t = getActiveTemplate();
            t.scale = Math.max(0.70f, t.scale - 0.08f);
            invalidateOverlay();
        }));
        bar.addView(makeToolChip(ctx, d, " + ", v -> {
            TimemarkTemplate t = getActiveTemplate();
            t.scale = Math.min(1.45f, t.scale + 0.08f);
            invalidateOverlay();
        }));
        bar.addView(makeToolChip(ctx, d, "Style", v -> {
            TimemarkTemplate t = getActiveTemplate();
            t.style = (t.style + 1) % TimemarkTemplate.STYLE_COUNT;
            invalidateOverlay();
            Toast.makeText(ctx, "Style: " + TimemarkTemplate.styleLabel(t.style), Toast.LENGTH_SHORT).show();
        }));
        bar.addView(makeToolChip(ctx, d, "Templates", v -> showTemplateManagerDialog(ctx)));
        bar.addView(makeToolChip(ctx, d, "Save", v -> showSaveAsDialog(ctx)));
        bar.addView(makeToolChip(ctx, d, "Done", v -> exitEditMode()));

        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.gravity = Gravity.TOP | Gravity.CENTER_HORIZONTAL;
        lp.topMargin = Math.round(12f * d);
        bar.setLayoutParams(lp);
        container.addView(bar);
        bar.bringToFront();
        sToolbarRef = new WeakReference<>(bar);
    }

    private static TextView makeToolChip(Context ctx, float d, String label, View.OnClickListener click) {
        TextView tv = new TextView(ctx);
        tv.setText(label);
        tv.setTextColor(0xFFFFCE1B);
        tv.setTextSize(12.5f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        int ph = Math.round(10f * d);
        int pv = Math.round(6f * d);
        tv.setPadding(ph, pv, ph, pv);
        tv.setOnClickListener(click);
        return tv;
    }

    // -------------------------------------------------------------------------
    // Live Telemetry: Location, Reverse Geocoder, Compass & OSM Mini-Map
    // -------------------------------------------------------------------------

    private static void startTelemetry(final Context appCtx) {
        if (sTelemetryActive) return;
        sTelemetryActive = true;
        try {
            sLocMgr = (LocationManager) appCtx.getSystemService(Context.LOCATION_SERVICE);
            if (sLocMgr != null) {
                Location best = null;
                for (String prov : new String[] { LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER }) {
                    try {
                        Location last = sLocMgr.getLastKnownLocation(prov);
                        if (last != null && (best == null || last.getTime() > best.getTime())) {
                            best = last;
                        }
                    } catch (SecurityException ignored) {}
                }
                if (best != null) {
                    onLocationUpdated(appCtx, best);
                }

                sLocListener = new LocationListener() {
                    @Override public void onLocationChanged(Location loc) {
                        onLocationUpdated(appCtx, loc);
                    }
                    @Override public void onStatusChanged(String p, int s, Bundle e) {}
                    @Override public void onProviderEnabled(String p) {}
                    @Override public void onProviderDisabled(String p) {}
                };
                try {
                    if (sLocMgr.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                        sLocMgr.requestLocationUpdates(LocationManager.GPS_PROVIDER, 2500L, 2f, sLocListener, Looper.getMainLooper());
                    }
                } catch (Throwable ignored) {}
                try {
                    if (sLocMgr.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                        sLocMgr.requestLocationUpdates(LocationManager.NETWORK_PROVIDER, 4000L, 5f, sLocListener, Looper.getMainLooper());
                    }
                } catch (Throwable ignored) {}
            }
        } catch (Throwable t) {
            Log.w(TAG, "startTelemetry location failed", t);
        }

        try {
            sSensorMgr = (SensorManager) appCtx.getSystemService(Context.SENSOR_SERVICE);
            if (sSensorMgr != null) {
                Sensor rot = sSensorMgr.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR);
                if (rot != null) {
                    sSensorListener = new SensorEventListener() {
                        private final float[] rotMat = new float[9];
                        private final float[] orient = new float[3];
                        @Override
                        public void onSensorChanged(SensorEvent event) {
                            SensorManager.getRotationMatrixFromVector(rotMat, event.values);
                            SensorManager.getOrientation(rotMat, orient);
                            float deg = (float) Math.toDegrees(orient[0]);
                            if (deg < 0f) deg += 360f;
                            sAzimuthDeg = deg;
                        }
                        @Override public void onAccuracyChanged(Sensor s, int a) {}
                    };
                    sSensorMgr.registerListener(sSensorListener, rot, SensorManager.SENSOR_DELAY_UI);
                }
            }
        } catch (Throwable ignored) {}
    }

    private static void stopTelemetry() {
        if (!sTelemetryActive) return;
        sTelemetryActive = false;
        try {
            if (sLocMgr != null && sLocListener != null) {
                sLocMgr.removeUpdates(sLocListener);
            }
        } catch (Throwable ignored) {}
        try {
            if (sSensorMgr != null && sSensorListener != null) {
                sSensorMgr.unregisterListener(sSensorListener);
            }
        } catch (Throwable ignored) {}
    }

    private static void onLocationUpdated(final Context appCtx, Location loc) {
        if (loc == null) return;
        sLat = loc.getLatitude();
        sLon = loc.getLongitude();
        sAccuracy = loc.getAccuracy();
        sHasAltitude = loc.hasAltitude();
        if (sHasAltitude) sAltitude = loc.getAltitude();
        sHasFix = true;
        invalidateOverlay();

        long now = System.currentTimeMillis();
        boolean movedFar = Double.isNaN(sLastGeoLat)
                || Math.abs(sLat - sLastGeoLat) > 0.00025
                || Math.abs(sLon - sLastGeoLon) > 0.00025;
        if (movedFar || (now - sLastGeoMs) > 25000L) {
            sLastGeoLat = sLat;
            sLastGeoLon = sLon;
            sLastGeoMs = now;
            final double fLat = sLat;
            final double fLon = sLon;
            sBgExec.execute(() -> {
                resolveAddressBg(appCtx, fLat, fLon);
                fetchMiniMapTileBg(fLat, fLon);
            });
        }
    }

    private static void resolveAddressBg(Context appCtx, double lat, double lon) {
        try {
            if (!Geocoder.isPresent()) return;
            Geocoder geo = new Geocoder(appCtx, Locale.getDefault());
            List<Address> res = geo.getFromLocation(lat, lon, 1);
            if (res != null && !res.isEmpty()) {
                Address a = res.get(0);
                StringBuilder sb = new StringBuilder();
                String street = a.getThoroughfare();
                String subLoc = a.getSubLocality();
                String locName = a.getLocality();
                String admin = a.getSubAdminArea();
                if (street != null && !street.isEmpty()) sb.append(street);
                if (subLoc != null && !subLoc.isEmpty()) {
                    if (sb.length() > 0) sb.append(", ");
                    sb.append(subLoc);
                }
                if (locName != null && !locName.isEmpty() && !locName.equals(subLoc)) {
                    if (sb.length() > 0) sb.append(", ");
                    sb.append(locName);
                } else if (admin != null && !admin.isEmpty()) {
                    if (sb.length() > 0) sb.append(", ");
                    sb.append(admin);
                }
                if (sb.length() == 0 && a.getMaxAddressLineIndex() >= 0) {
                    sb.append(a.getAddressLine(0));
                }
                String formatted = sb.toString().trim();
                if (!formatted.isEmpty()) {
                    sAddressLine = formatted;
                    invalidateOverlay();
                }
            }
        } catch (Throwable ignored) {}
    }

    private static void fetchMiniMapTileBg(double lat, double lon) {
        try {
            int zoom = 16;
            double n = Math.pow(2.0, zoom);
            double xExact = (lon + 180.0) / 360.0 * n;
            double latRad = Math.toRadians(lat);
            double yExact = (1.0 - Math.log(Math.tan(latRad) + 1.0 / Math.cos(latRad)) / Math.PI) / 2.0 * n;
            int tx = (int) Math.floor(xExact);
            int ty = (int) Math.floor(yExact);
            String key = zoom + "/" + tx + "/" + ty;
            if (key.equals(sLastMapKey) && sMapCropBitmap != null && !sMapCropBitmap.isRecycled()) {
                return;
            }

            URL url = new URL("https://tile.openstreetmap.org/" + key + ".png");
            HttpURLConnection conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(4500);
            conn.setReadTimeout(4500);
            conn.setRequestProperty("User-Agent", "MiuiCameraTimemark/1.0 (Android)");
            if (conn.getResponseCode() == 200) {
                try (InputStream is = conn.getInputStream()) {
                    Bitmap tile = BitmapFactory.decodeStream(is);
                    if (tile != null) {
                        // Draw pin at exact fractional position inside tile and crop 160x160 around it
                        int tw = tile.getWidth();
                        int th = tile.getHeight();
                        int px = (int) Math.round((xExact - tx) * tw);
                        int py = (int) Math.round((yExact - ty) * th);
                        int cropSize = Math.min(168, Math.min(tw, th));
                        int left = Math.max(0, Math.min(tw - cropSize, px - cropSize / 2));
                        int top = Math.max(0, Math.min(th - cropSize, py - cropSize / 2));

                        Bitmap cropped = Bitmap.createBitmap(cropSize, cropSize, Bitmap.Config.ARGB_8888);
                        Canvas c = new Canvas(cropped);
                        c.drawBitmap(tile, new Rect(left, top, left + cropSize, top + cropSize),
                                new Rect(0, 0, cropSize, cropSize), null);

                        float pinX = px - left;
                        float pinY = py - top;
                        Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG);
                        ring.setColor(0x55E30613);
                        c.drawCircle(pinX, pinY, 14f, ring);
                        Paint white = new Paint(Paint.ANTI_ALIAS_FLAG);
                        white.setColor(Color.WHITE);
                        c.drawCircle(pinX, pinY, 7.5f, white);
                        Paint dot = new Paint(Paint.ANTI_ALIAS_FLAG);
                        dot.setColor(0xFFE30613);
                        c.drawCircle(pinX, pinY, 5.2f, dot);

                        tile.recycle();
                        sLastMapKey = key;
                        sMapCropBitmap = cropped;
                        invalidateOverlay();
                    }
                }
            }
            conn.disconnect();
        } catch (Throwable ignored) {}
    }

    private static String compassLabel(float deg) {
        if (deg < 0f) return "";
        String[] dirs = { "N", "NE", "E", "SE", "S", "SW", "W", "NW" };
        int idx = Math.round(deg / 45f) % 8;
        return dirs[idx] + " " + Math.round(deg) + "\u00B0";
    }

    // -------------------------------------------------------------------------
    // Single 1:1 WYSIWYG Canvas Renderer (Shared by Viewfinder & JPEG Burn-In)
    // -------------------------------------------------------------------------

    public static RectF drawTimemark(
            Canvas canvas,
            int targetW,
            int targetH,
            TimemarkTemplate tpl,
            boolean editMode) {
        if (canvas == null || tpl == null || targetW <= 0 || targetH <= 0) return new RectF();

        final float ref = Math.min(targetW, targetH);
        final float u = (ref / 1080f) * tpl.scale;

        final int st = tpl.style;
        final boolean isStrip = (st == TimemarkTemplate.STYLE_BOTTOM_STRIP);
        final boolean isMinimal = (st == TimemarkTemplate.STYLE_MINIMAL_CLEAN);
        final boolean isClassicBar = (st == TimemarkTemplate.STYLE_CLASSIC_BAR);
        final boolean isGpsMapCard = (st == TimemarkTemplate.STYLE_GPS_MAP_CARD);
        final boolean isAttendancePill = (st == TimemarkTemplate.STYLE_ATTENDANCE_PILL);
        final boolean isProjectTable = (st == TimemarkTemplate.STYLE_PROJECT_TABLE);
        final boolean isVerifiedBadge = (st == TimemarkTemplate.STYLE_VERIFIED_BADGE);
        final boolean isTwoTone = (st == TimemarkTemplate.STYLE_TWO_TONE);
        final boolean noCardBg = (isMinimal || isClassicBar);

        // Live telemetry strings
        Date now = new Date();
        String timeStr = tpl.showSeconds
                ? new SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(now)
                : new SimpleDateFormat("HH:mm", Locale.getDefault()).format(now);
        String dateShort = new SimpleDateFormat("yyyy-MM-dd", Locale.getDefault()).format(now);
        String dayStr = new SimpleDateFormat("EEEE", Locale.getDefault()).format(now);
        String dateFull = new SimpleDateFormat("EEE, dd MMM yyyy", Locale.getDefault()).format(now);
        String tzShort = TimeZone.getDefault().getDisplayName(false, TimeZone.SHORT);

        String addrStr = sAddressLine;
        if (addrStr == null || addrStr.isEmpty()) {
            addrStr = sHasFix ? "Locating address..." : "Yogyakarta, Indonesia";
        }
        String coordStr = sHasFix
                ? String.format(Locale.US, "%.6f, %.6f%s", sLat, sLon,
                        (sAccuracy > 0f) ? String.format(Locale.US, " (\u00B1%.0fm)", sAccuracy) : "")
                : "-7.795580, 110.369490";

        List<String> lines = new ArrayList<>();
        if (tpl.showAddress) {
            lines.add(isProjectTable ? ("Location: " + addrStr) : addrStr);
        }
        if (tpl.showCoords) {
            lines.add(isProjectTable ? ("GPS     : " + coordStr) : coordStr);
        }
        if (tpl.showAltitude || tpl.showCompass) {
            StringBuilder sensorSb = new StringBuilder();
            if (tpl.showAltitude) {
                sensorSb.append(sHasAltitude
                        ? String.format(Locale.US, "Alt %.0f m", sAltitude)
                        : "Alt 114 m");
            }
            if (tpl.showCompass) {
                if (sensorSb.length() > 0) sensorSb.append("  \u2022  ");
                sensorSb.append(sAzimuthDeg >= 0f ? compassLabel(sAzimuthDeg) : "NE 45\u00B0");
            }
            lines.add(isProjectTable ? ("Sensor  : " + sensorSb) : sensorSb.toString());
        }
        if (tpl.customNote != null && !tpl.customNote.trim().isEmpty()) {
            String note = tpl.customNote.trim();
            lines.add(isProjectTable ? ("Note    : " + note) : note);
        }
        if (tpl.showPhotoCode) {
            String codeLine = "Photo Code: " + computePhotoCode(now);
            lines.add(isProjectTable ? ("Code    : " + computePhotoCode(now)) : codeLine);
        }

        // Paints
        int primaryTextColor = isProjectTable ? 0xFF14181F : Color.WHITE;
        int secondaryTextColor = isProjectTable ? 0xFF3E4756 : 0xE6EAEAEA;

        Paint timePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        timePaint.setColor(isTwoTone ? Color.WHITE : primaryTextColor);
        timePaint.setTextSize((isClassicBar ? 62f : (isTwoTone ? 44f : 44f)) * u);
        timePaint.setTypeface(Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD));

        Paint titlePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        titlePaint.setColor((isAttendancePill || isProjectTable || isVerifiedBadge) ? Color.WHITE : tpl.accentColor);
        titlePaint.setTextSize(25f * u);
        titlePaint.setTypeface(Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD));

        Paint datePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        datePaint.setColor(isTwoTone ? 0xEEFFFFFF : secondaryTextColor);
        datePaint.setTextSize(23f * u);
        datePaint.setTypeface(Typeface.SANS_SERIF);

        Paint linePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        linePaint.setColor(primaryTextColor);
        linePaint.setTextSize(23f * u);
        linePaint.setTypeface(Typeface.SANS_SERIF);

        if (noCardBg) {
            float sh = 4.5f * u;
            timePaint.setShadowLayer(sh, 0f, 1.5f * u, 0xD8000000);
            titlePaint.setShadowLayer(sh, 0f, 1.5f * u, 0xD8000000);
            datePaint.setShadowLayer(sh, 0f, 1.5f * u, 0xD8000000);
            linePaint.setShadowLayer(sh, 0f, 1.5f * u, 0xD8000000);
        }

        float padH = (noCardBg ? 14f : 22f) * u;
        float padV = (noCardBg ? 12f : 18f) * u;
        float mapSize = (tpl.showMap && !noCardBg && !isProjectTable && !isTwoTone) ? 146f * u : 0f;
        float mapGap = (mapSize > 0f) ? 16f * u : 0f;
        float twoToneBlockW = isTwoTone ? 196f * u : 0f;
        float bannerH = isProjectTable ? 50f * u : 0f;

        float maxTextW = isStrip
                ? (targetW - padH * 2f - mapSize - mapGap - 20f * u)
                : Math.min(targetW * 0.88f - padH * 2f - mapSize - mapGap - twoToneBlockW, 650f * u);
        if (maxTextW < 210f * u) maxTextW = 210f * u;

        List<String> wrapped = new ArrayList<>();
        for (String rawLine : lines) {
            wrapLine(rawLine, linePaint, maxTextW, wrapped, 2);
        }

        boolean hasTitle = tpl.customTitle != null && !tpl.customTitle.trim().isEmpty();
        String titleText = hasTitle ? tpl.customTitle.trim() : (isProjectTable ? "PROJECT REPORT" : (isVerifiedBadge ? "VERIFIED TIME & GPS" : (isAttendancePill ? "CLOCK IN" : "")));
        boolean showTitleBanner = (isProjectTable || isAttendancePill || isVerifiedBadge || hasTitle);

        float measuredTextW = 0f;
        if (showTitleBanner && !titleText.isEmpty()) {
            measuredTextW = Math.max(measuredTextW, titlePaint.measureText(titleText) + 44f * u);
        }
        if (tpl.showTime) {
            if (isClassicBar) {
                float cw = timePaint.measureText(timeStr) + 28f * u + Math.max(datePaint.measureText(dateShort), datePaint.measureText(dayStr));
                measuredTextW = Math.max(measuredTextW, Math.min(cw, maxTextW));
            } else if (!isTwoTone) {
                float hw = timePaint.measureText(timeStr) + 12f * u + datePaint.measureText(dateFull + " " + tzShort);
                measuredTextW = Math.max(measuredTextW, Math.min(hw, maxTextW));
            }
        }
        for (String wl : wrapped) {
            measuredTextW = Math.max(measuredTextW, linePaint.measureText(wl));
        }
        measuredTextW = Math.min(measuredTextW, maxTextW);

        float textColH = 0f;
        if (isAttendancePill || isVerifiedBadge) {
            textColH += 42f * u;
        } else if (hasTitle && !isProjectTable) {
            textColH += 32f * u;
        }
        if (tpl.showTime && !isTwoTone) {
            textColH += isClassicBar ? 74f * u : 54f * u;
        }
        textColH += wrapped.size() * (30f * u);
        if (textColH < mapSize) textColH = mapSize;
        if (isTwoTone && textColH < 126f * u) textColH = 126f * u;

        Bitmap logoBmp = (tpl.logoAsset != null && !tpl.logoAsset.isEmpty()) ? getLogoBitmap(tpl.logoAsset) : null;
        boolean hasLogoBadge = (logoBmp == null && tpl.logoBadgeText != null && !tpl.logoBadgeText.trim().isEmpty());
        float logoSlotH = (logoBmp != null || hasLogoBadge) ? (60f * u) : 0f;
        float logoGap = (logoSlotH > 0f) ? (10f * u) : 0f;

        float cardW = isStrip
                ? targetW
                : Math.min(targetW * 0.94f, padH * 2f + twoToneBlockW + measuredTextW + mapGap + mapSize + (isGpsMapCard ? 4f * u : 16f * u));
        float cardH = bannerH + padV * 2f + textColH;
        float totalH = logoSlotH + logoGap + cardH;

        float left;
        float totalTop;
        if (isStrip) {
            left = 0f;
            totalTop = targetH - totalH;
        } else {
            float freeW = Math.max(0f, targetW - cardW);
            float freeH = Math.max(0f, targetH - totalH);
            left = tpl.normX * freeW;
            totalTop = tpl.normY * freeH;
        }
        float top = totalTop + logoSlotH + logoGap;

        // 0. Brand Logo / Badge above watermark card (authentic Timemark placement)
        if (logoBmp != null) {
            float maxLH = 54f * u;
            float maxLW = Math.min(cardW * 0.72f, 220f * u);
            float aspect = (float) logoBmp.getWidth() / Math.max(1f, logoBmp.getHeight());
            float drawH = maxLH;
            float drawW = drawH * aspect;
            if (drawW > maxLW) {
                drawW = maxLW;
                drawH = drawW / Math.max(0.1f, aspect);
            }
            float ly = top - logoGap - drawH;
            float lx = isStrip ? (left + 16f * u) : left;
            Paint lp = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
            canvas.drawBitmap(logoBmp, null, new RectF(lx, ly, lx + drawW, ly + drawH), lp);
        } else if (hasLogoBadge) {
            String bt = tpl.logoBadgeText.trim();
            Paint bp = new Paint(Paint.ANTI_ALIAS_FLAG);
            bp.setColor(Color.WHITE);
            bp.setTextSize(22f * u);
            bp.setTypeface(Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD));
            float bw = bp.measureText(bt) + 28f * u;
            float bh = 40f * u;
            float lx = isStrip ? (left + 16f * u) : left;
            float ly = top - logoGap - bh;
            Paint bbg = new Paint(Paint.ANTI_ALIAS_FLAG);
            bbg.setColor(tpl.accentColor);
            canvas.drawRoundRect(new RectF(lx, ly, lx + bw, ly + bh), 10f * u, 10f * u, bbg);
            Paint bstroke = new Paint(Paint.ANTI_ALIAS_FLAG);
            bstroke.setStyle(Paint.Style.STROKE);
            bstroke.setStrokeWidth(1.5f * u);
            bstroke.setColor(0x88FFFFFF);
            canvas.drawRoundRect(new RectF(lx, ly, lx + bw, ly + bh), 10f * u, 10f * u, bstroke);
            canvas.drawText(bt, lx + 14f * u, ly + bh * 0.69f, bp);
        }

        RectF cardRect = new RectF(left, top, left + cardW, top + cardH);
        float cornerR = isStrip ? 0f : 18f * u;

        // 1. Background per style
        if (!noCardBg) {
            int saveBg = canvas.save();
            if (cornerR > 0f) {
                Path clipCard = new Path();
                clipCard.addRoundRect(cardRect, cornerR, cornerR, Path.Direction.CW);
                canvas.clipPath(clipCard);
            }

            Paint bgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
            int alphaByte = Math.round(Math.max(0.25f, Math.min(1f, tpl.bgAlpha)) * 255f);
            if (isProjectTable) {
                bgPaint.setColor(Color.argb(alphaByte, 248, 250, 252));
            } else {
                bgPaint.setColor(Color.argb(alphaByte, 14, 17, 22));
            }
            canvas.drawRect(cardRect, bgPaint);

            // Project Table top solid colored banner (Timemark id3/id34)
            if (isProjectTable) {
                Paint bannerPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
                bannerPaint.setColor(tpl.accentColor);
                canvas.drawRect(left, top, left + cardW, top + bannerH, bannerPaint);
                canvas.drawText(titleText, left + padH, top + bannerH * 0.68f, titlePaint);
            }

            // Two-Tone left solid accent time block (Timemark id150)
            if (isTwoTone) {
                Paint blockPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
                blockPaint.setColor(tpl.accentColor);
                canvas.drawRect(left, top, left + twoToneBlockW, top + cardH, blockPaint);
                float cx = left + twoToneBlockW * 0.5f;
                timePaint.setTextAlign(Paint.Align.CENTER);
                datePaint.setTextAlign(Paint.Align.CENTER);
                canvas.drawText(timeStr, cx, top + cardH * 0.46f, timePaint);
                canvas.drawText(dateShort, cx, top + cardH * 0.67f, datePaint);
                canvas.drawText(dayStr, cx, top + cardH * 0.84f, datePaint);
                timePaint.setTextAlign(Paint.Align.LEFT);
                datePaint.setTextAlign(Paint.Align.LEFT);
            }

            canvas.restoreToCount(saveBg);

            // Subtle glass border
            if (!isStrip) {
                Paint borderPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
                borderPaint.setStyle(Paint.Style.STROKE);
                borderPaint.setStrokeWidth(1.5f * u);
                borderPaint.setColor(isProjectTable ? 0x44000000 : 0x38FFFFFF);
                canvas.drawRoundRect(cardRect, cornerR, cornerR, borderPaint);
            }
        }

        // 2. Mini-Map placement (LEFT for GPS Map Card id43, RIGHT for others)
        float textLeft = left + padH + twoToneBlockW;
        if (mapSize > 0f && isGpsMapCard) {
            float ml = left + padH * 0.75f;
            float mt = top + (cardH - mapSize) * 0.5f;
            drawMiniMapBox(canvas, new RectF(ml, mt, ml + mapSize, mt + mapSize), u);
            textLeft = ml + mapSize + mapGap;
        } else if (mapSize > 0f) {
            float ml = left + cardW - padH - mapSize;
            float mt = top + bannerH + (cardH - bannerH - mapSize) * 0.5f;
            drawMiniMapBox(canvas, new RectF(ml, mt, ml + mapSize, mt + mapSize), u);
        }

        // 3. Text & Header rendering
        float tx = textLeft;
        float ty = top + bannerH + padV;

        if (isAttendancePill || isVerifiedBadge) {
            String badgeLabel = isVerifiedBadge ? ("\u2713 " + titleText) : titleText;
            float pillW = titlePaint.measureText(badgeLabel) + 26f * u;
            float pillH = 34f * u;
            Paint pillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
            pillPaint.setColor(tpl.accentColor);
            canvas.drawRoundRect(new RectF(tx, ty, tx + pillW, ty + pillH), pillH * 0.5f, pillH * 0.5f, pillPaint);
            canvas.drawText(badgeLabel, tx + 13f * u, ty + pillH * 0.72f, titlePaint);
            ty += pillH + 10f * u;
        } else if (hasTitle && !isProjectTable) {
            ty += 24f * u;
            canvas.drawText(titleText, tx, ty, titlePaint);
            ty += 8f * u;
        }

        if (tpl.showTime && !isTwoTone) {
            if (isClassicBar) {
                // Timemark id2: Giant clock | Vertical accent bar | Stacked date & day
                float tY = ty + 54f * u;
                canvas.drawText(timeStr, tx, tY, timePaint);
                float tw = timePaint.measureText(timeStr);
                Paint barPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
                barPaint.setColor(tpl.accentColor);
                float bx = tx + tw + 12f * u;
                canvas.drawRoundRect(new RectF(bx, ty + 8f * u, bx + 6f * u, ty + 60f * u), 3f * u, 3f * u, barPaint);
                canvas.drawText(dateShort, bx + 16f * u, ty + 30f * u, datePaint);
                canvas.drawText(dayStr, bx + 16f * u, ty + 58f * u, datePaint);
                ty += 74f * u;
            } else {
                ty += 40f * u;
                canvas.drawText(timeStr, tx, ty, timePaint);
                float tw = timePaint.measureText(timeStr);
                String fullDate = dateFull + " " + tzShort;
                float availRight = (mapSize > 0f && !isGpsMapCard) ? (left + cardW - padH - mapSize - mapGap) : (left + cardW - padH);
                if (tx + tw + 12f * u + datePaint.measureText(fullDate) <= availRight) {
                    canvas.drawText(fullDate, tx + tw + 12f * u, ty - 4f * u, datePaint);
                } else {
                    ty += 26f * u;
                    canvas.drawText(fullDate, tx, ty, datePaint);
                }
                ty += 12f * u;
            }
        }

        for (String wl : wrapped) {
            ty += 24f * u;
            canvas.drawText(wl, tx, ty, linePaint);
            ty += 6f * u;
        }

        // 4. Edit Mode dashed yellow selection frame
        if (editMode) {
            Paint editPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
            editPaint.setStyle(Paint.Style.STROKE);
            editPaint.setStrokeWidth(3.5f * u);
            editPaint.setColor(0xFFFFCE1B);
            editPaint.setPathEffect(new DashPathEffect(new float[] { 16f * u, 10f * u }, 0f));
            canvas.drawRoundRect(cardRect, 18f * u, 18f * u, editPaint);
        }

        return cardRect;
    }

    private static void drawMiniMapBox(Canvas canvas, RectF rect, float u) {
        int save = canvas.save();
        Path clip = new Path();
        clip.addRoundRect(rect, 14f * u, 14f * u, Path.Direction.CW);
        canvas.clipPath(clip);

        Bitmap mapBmp = sMapCropBitmap;
        if (mapBmp != null && !mapBmp.isRecycled()) {
            Paint p = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
            canvas.drawBitmap(mapBmp, null, rect, p);
        } else {
            // Sleek dark vector map placeholder while waiting for GPS/network
            Paint bg = new Paint();
            bg.setColor(0xFF1F2630);
            canvas.drawRect(rect, bg);
            Paint grid = new Paint(Paint.ANTI_ALIAS_FLAG);
            grid.setColor(0x33FFFFFF);
            grid.setStrokeWidth(1.2f * u);
            float step = rect.width() / 4f;
            for (int i = 1; i < 4; i++) {
                canvas.drawLine(rect.left + i * step, rect.top, rect.left + i * step, rect.bottom, grid);
                canvas.drawLine(rect.left, rect.top + i * step, rect.right, rect.top + i * step, grid);
            }
            float cx = rect.centerX();
            float cy = rect.centerY();
            Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG);
            ring.setColor(0x55E30613);
            canvas.drawCircle(cx, cy, 18f * u, ring);
            Paint dot = new Paint(Paint.ANTI_ALIAS_FLAG);
            dot.setColor(0xFFE30613);
            canvas.drawCircle(cx, cy, 8f * u, dot);
        }
        canvas.restoreToCount(save);

        Paint border = new Paint(Paint.ANTI_ALIAS_FLAG);
        border.setStyle(Paint.Style.STROKE);
        border.setStrokeWidth(1.5f * u);
        border.setColor(0x66FFFFFF);
        canvas.drawRoundRect(rect, 14f * u, 14f * u, border);
    }

    private static void wrapLine(String text, Paint paint, float maxW, List<String> out, int maxLines) {
        if (text == null || text.isEmpty()) return;
        if (paint.measureText(text) <= maxW) {
            out.add(text);
            return;
        }
        String[] words = text.split("\\s+");
        StringBuilder cur = new StringBuilder();
        int count = 0;
        for (String w : words) {
            String candidate = (cur.length() == 0) ? w : (cur + " " + w);
            if (paint.measureText(candidate) <= maxW) {
                cur.setLength(0);
                cur.append(candidate);
            } else {
                if (cur.length() > 0) {
                    out.add(cur.toString());
                    count++;
                    if (count >= maxLines) return;
                }
                cur.setLength(0);
                cur.append(w);
            }
        }
        if (cur.length() > 0 && count < maxLines) {
            out.add(cur.toString());
        }
    }

    // -------------------------------------------------------------------------
    // 1:1 EXIF-Preserving JPEG Burn-In (Called on Photo Capture Save Pipeline)
    // -------------------------------------------------------------------------

    public static byte[] applyToJpegIfEnabled(byte[] raw, int off, int len) {
        if (!isEnabled() || raw == null || len < 32) return null;
        try {
            // Verify JPEG SOI
            if ((raw[off] & 0xFF) != 0xFF || (raw[off + 1] & 0xFF) != 0xD8) return null;

            int orientation = parseExifOrientation(raw, off, len);
            int rotDeg = 0;
            if (orientation == 6) rotDeg = 90;
            else if (orientation == 3) rotDeg = 180;
            else if (orientation == 8) rotDeg = 270;

            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inMutable = true;
            opts.inPreferredConfig = Bitmap.Config.ARGB_8888;
            Bitmap bmp = BitmapFactory.decodeByteArray(raw, off, len, opts);
            if (bmp == null) return null;

            Canvas canvas = new Canvas(bmp);
            int w = bmp.getWidth();
            int h = bmp.getHeight();
            TimemarkTemplate tpl = getActiveTemplate();

            // Rotate canvas to match viewer's upright orientation without modifying raw pixels/EXIF!
            if (rotDeg == 90) {
                canvas.translate(w, 0);
                canvas.rotate(90f);
                drawTimemark(canvas, h, w, tpl, false);
            } else if (rotDeg == 180) {
                canvas.translate(w, h);
                canvas.rotate(180f);
                drawTimemark(canvas, w, h, tpl, false);
            } else if (rotDeg == 270) {
                canvas.translate(0, h);
                canvas.rotate(270f);
                drawTimemark(canvas, h, w, tpl, false);
            } else {
                drawTimemark(canvas, w, h, tpl, false);
            }

            int quality = OnyxPortHelper.applyPhotoQuality(163, 97);
            ByteArrayOutputStream encoded = new ByteArrayOutputStream(len);
            bmp.compress(Bitmap.CompressFormat.JPEG, quality, encoded);
            bmp.recycle();

            byte[] freshJpeg = encoded.toByteArray();
            return spliceOriginalAppSegments(raw, off, len, freshJpeg);
        } catch (Throwable t) {
            Log.e(TAG, "applyToJpegIfEnabled failed", t);
            return null;
        }
    }

    /**
     * Copies all original APP1..APP15 metadata segments (EXIF, GPS, XMP, ICC, Xiaomi tags)
     * from the original camera JPEG into the newly compressed Timemark JPEG.
     */
    private static byte[] spliceOriginalAppSegments(byte[] orig, int off, int len, byte[] fresh) {
        if (fresh == null || fresh.length < 4) return fresh;
        ByteArrayOutputStream out = new ByteArrayOutputStream(fresh.length + 65536);
        // Write SOI
        out.write(0xFF);
        out.write(0xD8);

        // Copy APP1..APP15 from orig
        int p = off + 2;
        int end = off + len;
        while (p + 4 <= end && (orig[p] & 0xFF) == 0xFF) {
            int marker = orig[p + 1] & 0xFF;
            if (marker == 0xDA || marker == 0xD9) break; // SOS or EOI
            if (marker == 0x00 || (marker >= 0xD0 && marker <= 0xD7)) {
                p += 2;
                continue;
            }
            int segLen = ((orig[p + 2] & 0xFF) << 8) | (orig[p + 3] & 0xFF);
            if (segLen < 2 || p + 2 + segLen > end) break;
            if (marker >= 0xE1 && marker <= 0xEF) {
                out.write(orig, p, 2 + segLen);
            }
            p += 2 + segLen;
        }

        // Write fresh JPEG body (skipping fresh SOI and fresh JFIF APP0 if present)
        int fp = 2;
        while (fp + 4 <= fresh.length && (fresh[fp] & 0xFF) == 0xFF) {
            int m = fresh[fp + 1] & 0xFF;
            if (m == 0xE0) {
                int sl = ((fresh[fp + 2] & 0xFF) << 8) | (fresh[fp + 3] & 0xFF);
                if (sl >= 2 && fp + 2 + sl <= fresh.length) {
                    fp += 2 + sl;
                    continue;
                }
            }
            break;
        }
        out.write(fresh, fp, fresh.length - fp);
        return out.toByteArray();
    }

    private static int parseExifOrientation(byte[] data, int off, int len) {
        int p = off + 2;
        int end = Math.min(off + len, off + 65536);
        while (p + 4 <= end && (data[p] & 0xFF) == 0xFF) {
            int marker = data[p + 1] & 0xFF;
            if (marker == 0xDA || marker == 0xD9) break;
            int segLen = ((data[p + 2] & 0xFF) << 8) | (data[p + 3] & 0xFF);
            if (segLen < 2 || p + 2 + segLen > end) break;
            if (marker == 0xE1 && segLen > 14
                    && data[p + 4] == 'E' && data[p + 5] == 'x'
                    && data[p + 6] == 'i' && data[p + 7] == 'f') {
                int tiff = p + 10;
                boolean le = (data[tiff] == 'I' && data[tiff + 1] == 'I');
                int ifdOff = readInt32(data, tiff + 4, le);
                int ifd = tiff + ifdOff;
                if (ifd + 2 > p + 2 + segLen) return 1;
                int entries = readUInt16(data, ifd, le);
                for (int i = 0; i < entries; i++) {
                    int e = ifd + 2 + i * 12;
                    if (e + 12 > p + 2 + segLen) break;
                    int tag = readUInt16(data, e, le);
                    if (tag == 0x0112) {
                        return readUInt16(data, e + 8, le);
                    }
                }
            }
            p += 2 + segLen;
        }
        return 1;
    }

    private static int readUInt16(byte[] b, int o, boolean le) {
        return le ? ((b[o] & 0xFF) | ((b[o + 1] & 0xFF) << 8))
                  : (((b[o] & 0xFF) << 8) | (b[o + 1] & 0xFF));
    }

    private static int readInt32(byte[] b, int o, boolean le) {
        return le ? ((b[o] & 0xFF) | ((b[o + 1] & 0xFF) << 8) | ((b[o + 2] & 0xFF) << 16) | ((b[o + 3] & 0xFF) << 24))
                  : (((b[o] & 0xFF) << 24) | ((b[o + 1] & 0xFF) << 16) | ((b[o + 2] & 0xFF) << 8) | (b[o + 3] & 0xFF));
    }

    // -------------------------------------------------------------------------
    // Editor & Template Manager Dialogs
    // -------------------------------------------------------------------------

    public static void showContentEditorDialog(final Context ctx) {
        final TimemarkTemplate tpl = getActiveTemplate();
        final String[] labels = {
            "Date & Time",
            "Show Seconds",
            "Auto Address (Geocoder)",
            "GPS Coordinates",
            "Altitude",
            "Compass Heading",
            "Location Mini-Map",
            "Photo Code (Verification)"
        };
        final boolean[] checked = {
            tpl.showTime,
            tpl.showSeconds,
            tpl.showAddress,
            tpl.showCoords,
            tpl.showAltitude,
            tpl.showCompass,
            tpl.showMap,
            tpl.showPhotoCode
        };

        new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Timemark Fields: " + tpl.name)
                .setMultiChoiceItems(labels, checked, (d, which, isChecked) -> checked[which] = isChecked)
                .setPositiveButton("Save", (d, w) -> {
                    tpl.showTime = checked[0];
                    tpl.showSeconds = checked[1];
                    tpl.showAddress = checked[2];
                    tpl.showCoords = checked[3];
                    tpl.showAltitude = checked[4];
                    tpl.showCompass = checked[5];
                    tpl.showMap = checked[6];
                    tpl.showPhotoCode = checked[7];
                    TimemarkTemplate.saveOrUpdate(tpl);
                    invalidateOverlay();
                })
                .setNeutralButton("Edit Text / Accent", (d, w) -> showTextAndAccentDialog(ctx))
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    private static void showTextAndAccentDialog(final Context ctx) {
        final TimemarkTemplate tpl = getActiveTemplate();
        float d = ctx.getResources().getDisplayMetrics().density;
        LinearLayout layout = new LinearLayout(ctx);
        layout.setOrientation(LinearLayout.VERTICAL);
        int pad = Math.round(18f * d);
        layout.setPadding(pad, pad / 2, pad, pad / 2);

        final EditText etTitle = new EditText(ctx);
        etTitle.setHint("Title (e.g. Field Attendance)");
        etTitle.setText(tpl.customTitle);
        etTitle.setInputType(InputType.TYPE_CLASS_TEXT);
        layout.addView(etTitle);

        final EditText etNote = new EditText(ctx);
        etNote.setHint("Note / Officer / Project ID");
        etNote.setText(tpl.customNote);
        etNote.setInputType(InputType.TYPE_CLASS_TEXT);
        layout.addView(etNote);

        new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Custom Timemark Text")
                .setView(layout)
                .setPositiveButton("Apply", (dlg, w) -> {
                    tpl.customTitle = etTitle.getText().toString().trim();
                    tpl.customNote = etNote.getText().toString().trim();
                    TimemarkTemplate.saveOrUpdate(tpl);
                    invalidateOverlay();
                })
                .setNeutralButton("Accent Color", (dlg, w) -> showAccentColorDialog(ctx))
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    private static void showAccentColorDialog(final Context ctx) {
        final TimemarkTemplate tpl = getActiveTemplate();
        final String[] names = { "Gold (Default)", "Leica Red", "Cyan Blue", "Emerald Green", "Pure White" };
        final int[] colors = { 0xFFFFCE1B, 0xFFE30613, 0xFF00D2FF, 0xFF2EE59D, 0xFFFFFFFF };
        new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Timemark Accent Color")
                .setItems(names, (dlg, which) -> {
                    tpl.accentColor = colors[which];
                    TimemarkTemplate.saveOrUpdate(tpl);
                    invalidateOverlay();
                })
                .show();
    }

    /**
     * Renders a crisp miniature preview card of a TimemarkTemplate on a dark viewfinder backdrop
     * so the user can visually browse every template just like the Timemark app.
     */
    private static Bitmap renderTemplateThumbnail(TimemarkTemplate tpl) {
        int tw = 460;
        int th = 260;
        Bitmap bmp = Bitmap.createBitmap(tw, th, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(bmp);

        // Simulated subtle camera viewfinder backdrop
        Paint bg = new Paint();
        bg.setColor(0xFF282E38);
        c.drawRect(0, 0, tw, th, bg);
        Paint grid = new Paint(Paint.ANTI_ALIAS_FLAG);
        grid.setColor(0x14FFFFFF);
        grid.setStrokeWidth(1.5f);
        c.drawLine(tw / 3f, 0, tw / 3f, th, grid);
        c.drawLine(tw * 2f / 3f, 0, tw * 2f / 3f, th, grid);
        c.drawLine(0, th / 2f, tw, th / 2f, grid);

        // Render centered preview at readable thumbnail scale
        TimemarkTemplate previewTpl = tpl.copy();
        previewTpl.scale = 1.15f;
        if (previewTpl.style != TimemarkTemplate.STYLE_BOTTOM_STRIP) {
            previewTpl.normX = 0.5f;
            previewTpl.normY = 0.5f;
        }
        drawTimemark(c, tw, th, previewTpl, false);
        return bmp;
    }

    public static void showTemplateManagerDialog(final Context ctx) {
        if (sAppCtx == null && ctx != null) {
            sAppCtx = ctx.getApplicationContext();
        }
        final List<TimemarkTemplate> all = TimemarkTemplate.loadAll();
        final String activeId = getActiveTemplate().id;
        final float d = ctx.getResources().getDisplayMetrics().density;

        LinearLayout root = new LinearLayout(ctx);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF14161A);
        int pad = Math.round(12f * d);
        root.setPadding(pad, pad, pad, pad);

        // Header bar
        final TextView header = new TextView(ctx);
        header.setText("Timemark Templates (" + all.size() + ")");
        header.setTextColor(Color.WHITE);
        header.setTextSize(15.5f);
        header.setTypeface(Typeface.DEFAULT_BOLD);
        header.setPadding(Math.round(4f * d), 0, 0, Math.round(8f * d));
        root.addView(header);

        // Category filter tabs: All | Popular | Brand | Custom
        final LinearLayout tabBar = new LinearLayout(ctx);
        tabBar.setOrientation(LinearLayout.HORIZONTAL);
        tabBar.setPadding(0, 0, 0, Math.round(8f * d));
        root.addView(tabBar);

        // Scrollable 2-column visual template gallery
        final ScrollView scroll = new ScrollView(ctx);
        LinearLayout.LayoutParams scrollLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, Math.round(390f * d));
        scroll.setLayoutParams(scrollLp);

        final LinearLayout grid = new LinearLayout(ctx);
        grid.setOrientation(LinearLayout.VERTICAL);
        scroll.addView(grid);
        root.addView(scroll);

        // Bottom action strip
        LinearLayout actions = new LinearLayout(ctx);
        actions.setOrientation(LinearLayout.HORIZONTAL);
        actions.setGravity(Gravity.CENTER);
        actions.setPadding(0, Math.round(10f * d), 0, Math.round(2f * d));
        root.addView(actions);

        final AlertDialog dialog = new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setView(root)
                .create();

        final String[] tabKeys = { "all", TimemarkTemplate.CAT_POPULAR, TimemarkTemplate.CAT_BRAND, TimemarkTemplate.CAT_CUSTOM };
        final String[] tabLabels = { "All", "Popular", "Brands", "Custom" };
        final TextView[] tabViews = new TextView[tabKeys.length];
        final String[] selectedTab = { "all" };

        final Runnable[] renderGrid = new Runnable[1];
        renderGrid[0] = () -> {
            grid.removeAllViews();
            scroll.scrollTo(0, 0);

            String filter = selectedTab[0];
            List<TimemarkTemplate> filtered = new ArrayList<>();
            for (TimemarkTemplate t : all) {
                if ("all".equals(filter) || filter.equals(t.category)) {
                    filtered.add(t);
                }
            }
            header.setText("Timemark Templates (" + filtered.size() + "/" + all.size() + ")");

            // Update tab chip styling
            for (int ti = 0; ti < tabViews.length; ti++) {
                boolean sel = tabKeys[ti].equals(filter);
                TextView tv = tabViews[ti];
                tv.setTextColor(sel ? 0xFF14161A : 0xDDFFFFFF);
                GradientDrawable tbg = new GradientDrawable();
                tbg.setColor(sel ? 0xFFFFCE1B : 0xFF252A34);
                tbg.setCornerRadius(14f * d);
                tv.setBackground(tbg);
            }

            if (filtered.isEmpty()) {
                TextView empty = new TextView(ctx);
                empty.setText("No templates in this category yet.\nTap '+ Save' to save a custom template.");
                empty.setTextColor(0xAAFFFFFF);
                empty.setTextSize(12.5f);
                empty.setGravity(Gravity.CENTER);
                empty.setPadding(0, Math.round(60f * d), 0, Math.round(60f * d));
                grid.addView(empty);
                return;
            }

            LinearLayout currentRow = null;
            int gap = Math.round(8f * d);
            for (int i = 0; i < filtered.size(); i++) {
                final TimemarkTemplate tpl = filtered.get(i);
                final boolean isActive = tpl.id != null && tpl.id.equals(activeId);

                if (i % 2 == 0) {
                    currentRow = new LinearLayout(ctx);
                    currentRow.setOrientation(LinearLayout.HORIZONTAL);
                    LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(
                            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                    rlp.bottomMargin = gap;
                    currentRow.setLayoutParams(rlp);
                    grid.addView(currentRow);
                }

                LinearLayout card = new LinearLayout(ctx);
                card.setOrientation(LinearLayout.VERTICAL);
                LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
                if (i % 2 == 0) clp.rightMargin = gap / 2;
                else clp.leftMargin = gap / 2;
                card.setLayoutParams(clp);

                GradientDrawable bg = new GradientDrawable();
                bg.setColor(0xFF1E222A);
                bg.setCornerRadius(10f * d);
                bg.setStroke(Math.round((isActive ? 2.5f : 1f) * d), isActive ? 0xFFFFCE1B : 0x33FFFFFF);
                card.setBackground(bg);
                int cp = Math.round(6f * d);
                card.setPadding(cp, cp, cp, cp);

                ImageView thumb = new ImageView(ctx);
                thumb.setScaleType(ImageView.ScaleType.FIT_CENTER);
                thumb.setAdjustViewBounds(true);
                thumb.setImageBitmap(renderTemplateThumbnail(tpl));
                thumb.setLayoutParams(new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, Math.round(92f * d)));
                card.addView(thumb);

                TextView nameTv = new TextView(ctx);
                nameTv.setText((isActive ? "\u2713 " : "") + tpl.name);
                nameTv.setTextColor(isActive ? 0xFFFFCE1B : Color.WHITE);
                nameTv.setTextSize(12.2f);
                nameTv.setTypeface(Typeface.DEFAULT_BOLD);
                nameTv.setSingleLine(true);
                nameTv.setPadding(Math.round(4f * d), Math.round(5f * d), Math.round(4f * d), 0);
                card.addView(nameTv);

                TextView subTv = new TextView(ctx);
                String catTag = TimemarkTemplate.CAT_BRAND.equals(tpl.category) ? "Brand"
                        : (TimemarkTemplate.CAT_CUSTOM.equals(tpl.category) ? "Custom" : TimemarkTemplate.styleLabel(tpl.style));
                subTv.setText(catTag + (tpl.showPhotoCode ? " \u2022 Code" : (tpl.showMap ? " \u2022 Map" : "")));
                subTv.setTextColor(0xAAFFFFFF);
                subTv.setTextSize(10.2f);
                subTv.setSingleLine(true);
                subTv.setPadding(Math.round(4f * d), 0, Math.round(4f * d), Math.round(2f * d));
                card.addView(subTv);

                card.setOnClickListener(v -> {
                    setActiveTemplate(tpl);
                    if (!isEnabled()) setEnabled(true);
                    dialog.dismiss();
                    Toast.makeText(ctx, "Template: " + tpl.name, Toast.LENGTH_SHORT).show();
                });

                card.setOnLongClickListener(v -> {
                    showTemplateItemActions(ctx, tpl, all.size(), dialog);
                    return true;
                });

                currentRow.addView(card);
            }

            if (filtered.size() % 2 == 1 && currentRow != null) {
                View spacer = new View(ctx);
                LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(0, 1, 1f);
                slp.leftMargin = gap / 2;
                spacer.setLayoutParams(slp);
                currentRow.addView(spacer);
            }
        };

        for (int ti = 0; ti < tabKeys.length; ti++) {
            final String key = tabKeys[ti];
            TextView tv = new TextView(ctx);
            tv.setText(tabLabels[ti]);
            tv.setTextSize(11.5f);
            tv.setTypeface(Typeface.DEFAULT_BOLD);
            tv.setGravity(Gravity.CENTER);
            int ph = Math.round(11f * d);
            int pv = Math.round(5f * d);
            tv.setPadding(ph, pv, ph, pv);
            LinearLayout.LayoutParams tlp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            tlp.rightMargin = Math.round(6f * d);
            tv.setLayoutParams(tlp);
            tv.setOnClickListener(v -> {
                selectedTab[0] = key;
                renderGrid[0].run();
            });
            tabViews[ti] = tv;
            tabBar.addView(tv);
        }

        renderGrid[0].run();

        // Action buttons
        actions.addView(makeGalleryBtn(ctx, d, "+ Save", v -> {
            dialog.dismiss();
            showSaveAsDialog(ctx);
        }));
        actions.addView(makeGalleryBtn(ctx, d, "Fields", v -> {
            dialog.dismiss();
            if (!isEnabled()) setEnabled(true);
            showContentEditorDialog(ctx);
        }));
        actions.addView(makeGalleryBtn(ctx, d, "Move", v -> {
            dialog.dismiss();
            enterEditMode(ctx);
        }));
        actions.addView(makeGalleryBtn(ctx, d, "Backup", v -> {
            dialog.dismiss();
            showBackupDialog(ctx);
        }));

        dialog.show();
    }

    private static TextView makeGalleryBtn(Context ctx, float d, String label, View.OnClickListener click) {
        TextView tv = new TextView(ctx);
        tv.setText(label);
        tv.setTextColor(0xFFFFCE1B);
        tv.setTextSize(11.5f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFF252A34);
        bg.setCornerRadius(8f * d);
        bg.setStroke(Math.round(1f * d), 0x44FFCE1B);
        tv.setBackground(bg);
        int ph = Math.round(9f * d);
        int pv = Math.round(6f * d);
        tv.setPadding(ph, pv, ph, pv);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.leftMargin = Math.round(4f * d);
        lp.rightMargin = Math.round(4f * d);
        tv.setLayoutParams(lp);
        tv.setOnClickListener(click);
        return tv;
    }

    private static void showTemplateItemActions(final Context ctx, final TimemarkTemplate tpl, int totalCount, final AlertDialog parentDialog) {
        List<String> opts = new ArrayList<>();
        opts.add("Use & Edit Fields");
        opts.add("Use & Move Position");
        opts.add("Duplicate / Save as New");
        if (totalCount > 1) {
            opts.add("Delete Template");
        }
        new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle(tpl.name)
                .setItems(opts.toArray(new String[0]), (d, which) -> {
                    if (which == 0) {
                        setActiveTemplate(tpl);
                        if (!isEnabled()) setEnabled(true);
                        parentDialog.dismiss();
                        showContentEditorDialog(ctx);
                    } else if (which == 1) {
                        setActiveTemplate(tpl);
                        parentDialog.dismiss();
                        enterEditMode(ctx);
                    } else if (which == 2) {
                        setActiveTemplate(tpl);
                        parentDialog.dismiss();
                        showSaveAsDialog(ctx);
                    } else if (which == 3) {
                        if (TimemarkTemplate.deleteById(tpl.id)) {
                            sActiveTemplate = TimemarkTemplate.loadActive();
                            invalidateOverlay();
                            parentDialog.dismiss();
                            Toast.makeText(ctx, "Deleted: " + tpl.name, Toast.LENGTH_SHORT).show();
                            showTemplateManagerDialog(ctx);
                        }
                    }
                })
                .show();
    }

    private static void showBackupDialog(final Context ctx) {
        String[] opts = {
            "\u2191 Export to Documents/MiuiCamera_Timemark/templates.json",
            "\u2193 Import from Documents/MiuiCamera_Timemark/templates.json",
            "\u21BA Reset to Default Templates (45)"
        };
        new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Timemark Template Backup")
                .setItems(opts, (d, which) -> {
                    if (which == 0) {
                        String path = TimemarkTemplate.exportBackup();
                        Toast.makeText(ctx, path != null ? "Exported: " + path : "Export failed", Toast.LENGTH_LONG).show();
                    } else if (which == 1) {
                        int cnt = TimemarkTemplate.importBackup();
                        if (cnt > 0) {
                            sActiveTemplate = TimemarkTemplate.loadActive();
                            invalidateOverlay();
                            Toast.makeText(ctx, "Imported " + cnt + " templates", Toast.LENGTH_SHORT).show();
                        } else {
                            Toast.makeText(ctx, "No backup file found", Toast.LENGTH_SHORT).show();
                        }
                    } else if (which == 2) {
                        List<TimemarkTemplate> defs = TimemarkTemplate.defaultTemplates();
                        TimemarkTemplate.saveAll(defs);
                        TimemarkTemplate.setActiveId(defs.get(0).id);
                        sActiveTemplate = defs.get(0);
                        invalidateOverlay();
                        Toast.makeText(ctx, "Reset to " + defs.size() + " default templates", Toast.LENGTH_SHORT).show();
                    }
                })
                .show();
    }

    public static void showSaveAsDialog(final Context ctx) {
        final TimemarkTemplate cur = getActiveTemplate();
        final EditText et = new EditText(ctx);
        et.setHint("Template name (e.g. Site Inspection)");
        et.setText(cur.name);
        et.setInputType(InputType.TYPE_CLASS_TEXT);
        new AlertDialog.Builder(ctx, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Save Timemark Template")
                .setView(et)
                .setPositiveButton("Save as New", (dlg, w) -> {
                    String name = et.getText().toString().trim();
                    if (name.isEmpty()) name = "Template " + (TimemarkTemplate.loadAll().size() + 1);
                    TimemarkTemplate copy = cur.copy();
                    copy.id = "custom_" + System.currentTimeMillis();
                    copy.category = TimemarkTemplate.CAT_CUSTOM;
                    copy.name = name;
                    TimemarkTemplate.saveOrUpdate(copy);
                    sActiveTemplate = copy;
                    invalidateOverlay();
                    Toast.makeText(ctx, "Saved: " + name, Toast.LENGTH_SHORT).show();
                })
                .setNeutralButton("Overwrite Active", (dlg, w) -> {
                    String name = et.getText().toString().trim();
                    if (!name.isEmpty()) cur.name = name;
                    TimemarkTemplate.saveOrUpdate(cur);
                    invalidateOverlay();
                    Toast.makeText(ctx, "Updated: " + cur.name, Toast.LENGTH_SHORT).show();
                })
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    // -------------------------------------------------------------------------
    // Interactive Viewfinder Overlay (Pass-Through Normal / Drag-and-Drop Edit)
    // -------------------------------------------------------------------------

    private static final class TimemarkOverlayView extends View {
        private RectF lastCardRect = new RectF();
        private boolean dragging;
        private float downX, downY;
        private float startNormX, startNormY;
        private boolean snapX, snapY;
        private final Paint snapPaint = new Paint(Paint.ANTI_ALIAS_FLAG);

        private final Runnable ticker = new Runnable() {
            @Override
            public void run() {
                if (getVisibility() == VISIBLE && isAttachedToWindow()) {
                    invalidate();
                    postDelayed(this, 1000L);
                }
            }
        };

        TimemarkOverlayView(Context ctx) {
            super(ctx);
            snapPaint.setColor(0x88FFCE1B);
            snapPaint.setStrokeWidth(2f);
        }

        void startTicker() {
            removeCallbacks(ticker);
            postDelayed(ticker, 1000L);
        }

        void stopTicker() {
            removeCallbacks(ticker);
        }

        @Override
        protected void onDetachedFromWindow() {
            stopTicker();
            super.onDetachedFromWindow();
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            int w = getWidth();
            int h = getHeight();
            if (w <= 0 || h <= 0) return;

            TimemarkTemplate tpl = getActiveTemplate();
            if (sEditMode && dragging) {
                if (snapX) {
                    canvas.drawLine(w * 0.5f, 0f, w * 0.5f, h, snapPaint);
                }
                if (snapY) {
                    canvas.drawLine(0f, h * 0.5f, w, h * 0.5f, snapPaint);
                }
            }
            lastCardRect = drawTimemark(canvas, w, h, tpl, sEditMode);
        }

        @Override
        public boolean onTouchEvent(MotionEvent event) {
            // Normal mode: 100% pass-through so tap-to-focus, zoom & swipe work untouched!
            if (!sEditMode) return false;

            TimemarkTemplate tpl = getActiveTemplate();
            if (tpl.style == TimemarkTemplate.STYLE_BOTTOM_STRIP) {
                return false;
            }

            float x = event.getX();
            float y = event.getY();
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    // Generous touch slop around the card in edit mode
                    RectF hit = new RectF(lastCardRect);
                    hit.inset(-36f, -36f);
                    if (hit.contains(x, y)) {
                        dragging = true;
                        downX = x;
                        downY = y;
                        startNormX = tpl.normX;
                        startNormY = tpl.normY;
                        getParent().requestDisallowInterceptTouchEvent(true);
                        return true;
                    }
                    return false;

                case MotionEvent.ACTION_MOVE:
                    if (!dragging) return false;
                    float freeW = Math.max(1f, getWidth() - lastCardRect.width());
                    float freeH = Math.max(1f, getHeight() - lastCardRect.height());
                    float nx = startNormX + (x - downX) / freeW;
                    float ny = startNormY + (y - downY) / freeH;

                    // Magnetic snap to edges & center
                    snapX = false;
                    snapY = false;
                    if (Math.abs(nx - 0.03f) < 0.035f) nx = 0.03f;
                    else if (Math.abs(nx - 0.97f) < 0.035f) nx = 0.97f;
                    else if (Math.abs(nx - 0.50f) < 0.035f) { nx = 0.50f; snapX = true; }

                    if (Math.abs(ny - 0.04f) < 0.035f) ny = 0.04f;
                    else if (Math.abs(ny - 0.94f) < 0.035f) ny = 0.94f;
                    else if (Math.abs(ny - 0.50f) < 0.035f) { ny = 0.50f; snapY = true; }

                    tpl.normX = Math.max(0f, Math.min(1f, nx));
                    tpl.normY = Math.max(0f, Math.min(1f, ny));
                    invalidate();
                    return true;

                case MotionEvent.ACTION_UP:
                case MotionEvent.ACTION_CANCEL:
                    if (dragging) {
                        dragging = false;
                        snapX = false;
                        snapY = false;
                        TimemarkTemplate.saveOrUpdate(tpl);
                        invalidate();
                        return true;
                    }
                    return false;
            }
            return false;
        }
    }
}
