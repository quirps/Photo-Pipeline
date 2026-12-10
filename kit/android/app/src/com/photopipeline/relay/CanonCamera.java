package com.photopipeline.relay;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbManager;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;

import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

public final class CanonCamera {
    public static final String ACTION_USB_PERMISSION = "com.photopipeline.relay.USB_PERMISSION";
    private static final String PREF_IMPORTED = "cam_imported";
    private static final String PREF_BASELINE = "cam_baseline";
    private static final String PREF_FORCE = "cam_force";
    private static final String PREF_SEEN = "cam_seen_handle";
    private static final String PREF_CAPTURE_TOKEN = "capture_token";
    private static final String PREF_CAPTURE_BARCODE = "capture_barcode";
    private static final String KEY_STATUS = "cam_status";
    private static final String KEY_ERROR = "cam_last_error";
    private static final String KEY_ERROR_TIME = "cam_last_error_time";
    private static final int MAX_IMPORT = 100 * 1024 * 1024;

    public interface Stop {
        boolean stopped();
    }

    private CanonCamera() {
    }

    public static UsbDevice findCanon(Context context) {
        UsbManager manager = (UsbManager) context.getSystemService(Context.USB_SERVICE);
        if (manager == null) return null;
        for (UsbDevice device : manager.getDeviceList().values()) {
            if (device.getVendorId() == CanonPtp.CANON_VENDOR) return device;
        }
        return null;
    }

    public static void requestPermission(Activity activity) {
        UsbManager manager = (UsbManager) activity.getSystemService(Context.USB_SERVICE);
        UsbDevice device = findCanon(activity);
        if (manager == null || device == null) {
            int seen = manager == null ? -1 : manager.getDeviceList().size();
            setStatus(activity, "No Canon camera (0x04A9) on USB. USB devices seen: "
                    + seen + ". Tap USB diagnostics for details.");
            UsbDiagnostics.save(activity, UsbDiagnostics.collect(activity));
            return;
        }
        if (manager.hasPermission(device)) {
            importNow(activity);
            return;
        }
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) flags |= PendingIntent.FLAG_MUTABLE;
        PendingIntent pending = PendingIntent.getBroadcast(
                activity, 0,
                new Intent(ACTION_USB_PERMISSION).setPackage(activity.getPackageName()),
                flags);
        manager.requestPermission(device, pending);
        setStatus(activity, "Allow USB access for the camera, then import starts.");
    }

    public static void importNow(Context context) {
        UploadService.prefs(context).edit()
                .putBoolean("cam_watch", true)
                .putBoolean(PREF_FORCE, true)
                .apply();
        UploadService.start(context);
    }

    private static final class Capture {
        long token;
        String barcode;
    }

    private static Capture fetchCapture(Context context) {
        String server = UploadService.prefs(context).getString("server", UploadService.DEFAULT_SERVER).trim();
        if (server.isEmpty()) return null;
        HttpURLConnection connection = null;
        try {
            URL url = new URL(server.replaceAll("/+$", "") + "/api/capture");
            connection = (HttpURLConnection) url.openConnection();
            connection.setConnectTimeout(8000);
            connection.setReadTimeout(8000);
            connection.setRequestMethod("GET");
            connection.setRequestProperty("Connection", "close");
            int code = connection.getResponseCode();
            if (code < 200 || code >= 300) return null;
            InputStream input = connection.getInputStream();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[4096];
            int count;
            while ((count = input.read(buffer)) > 0) out.write(buffer, 0, count);
            input.close();
            JSONObject json = new JSONObject(out.toString("UTF-8"));
            Capture cap = new Capture();
            cap.token = json.optLong("token", -1L);
            cap.barcode = json.optString("barcode", "");
            return cap;
        } catch (Exception error) {
            PtpLog.e("capture: fetch /api/capture failed", error);
            return null;
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    /**
     * Scan-triggered capture loop. The camera is only opened for the dump that
     * follows a new item token, then fully released, so it is free to shoot between items.
     */
    public static void captureLoop(Context context, Stop stop) {
        if (context.getSystemService(Context.USB_SERVICE) == null) {
            PtpLog.e("capture: no USB service", null);
            return;
        }
        File dir = context.getExternalFilesDir(null);
        if (dir == null) dir = context.getFilesDir();
        PtpLog.init(new File(dir, "ptp-debug.log"));
        PtpLog.d("capture: start (scan-triggered mode)");
        android.content.SharedPreferences prefs = UploadService.prefs(context);
        long lastToken = prefs.getLong(PREF_CAPTURE_TOKEN, -1L);
        int remoteFailures = 0;
        while (!stop.stopped()) {
            if (!prefs.getBoolean("cam_watch", true)) {
                setStatus(context, "Camera auto-import is off.");
                sleep(2000);
                continue;
            }
            Capture cap = fetchCapture(context);
            if (cap == null) {
                remoteFailures++;
                if (remoteFailures == 1) setStatus(context, "Camera: cannot reach the PC to check for a scan.");
                sleep(3000);
                continue;
            }
            remoteFailures = 0;
            if (lastToken < 0) {
                lastToken = cap.token;
                prefs.edit().putLong(PREF_CAPTURE_TOKEN, cap.token)
                        .putString(PREF_CAPTURE_BARCODE, cap.barcode).apply();
                setStatus(context, "Camera: ready. Scan an item to pull that item's photos.");
                sleep(1500);
                continue;
            }
            boolean force = prefs.getBoolean(PREF_FORCE, false);
            if (force || cap.token > lastToken) {
                String barcode = cap.barcode == null ? "" : cap.barcode;
                if (barcode.isEmpty()) {
                    // No part selected on the PC. Importing now would upload the
                    // shots with no barcode (stored but unattached, or the wrong
                    // item). Wait until a part is scanned.
                    setStatus(context, "Camera: no active part on the PC; scan an item first.");
                    sleep(1500);
                    continue;
                }
                prefs.edit().putBoolean(PREF_FORCE, false)
                        .putString("barcode", barcode)
                        .putLong(PREF_CAPTURE_TOKEN, cap.token)
                        .putString(PREF_CAPTURE_BARCODE, barcode).apply();
                lastToken = cap.token;
                setStatus(context, "Camera: pulling photos" + (barcode.isEmpty() ? "..." : " for " + barcode + "..."));
                int imported = captureOnce(context, true);
                if (imported > 0) {
                    setStatus(context, "Camera imported " + imported + " shot" + (imported == 1 ? "" : "s")
                            + ". Uploading...");
                    UploadService.scan(context);
                } else {
                    setStatus(context, "Camera: no new photos for " + (barcode.isEmpty() ? "this item." : barcode + "."));
                }
            }
            sleep(1500);
        }
        PtpLog.d("capture: loop exit");
    }

    private static int captureOnce(Context context, boolean force) {
        UsbManager manager = (UsbManager) context.getSystemService(Context.USB_SERVICE);
        UsbDevice device = findCanon(context);
        if (manager == null || device == null) {
            setStatus(context, "Camera: waiting for USB. No Canon (0x04A9) attached.");
            return 0;
        }
        if (!manager.hasPermission(device)) {
            setStatus(context, "Camera found. Open Pipeline Relay and allow USB access.");
            return 0;
        }
        CanonPtp ptp = new CanonPtp();
        try {
            if (!ptp.open(manager, device)) {
                setError(context, "capture open", new IOException("openDevice or claimInterface failed"));
                return 0;
            }
            ptp.openSession();
            UploadService.prefs(context).edit().remove(KEY_ERROR).putLong(KEY_ERROR_TIME, 0L).apply();
            int imported = poll(context, ptp, force);
            return imported;
        } catch (Exception error) {
            PtpLog.e("capture: dump failed", error);
            try {
                ptp.recoverPipe("capture dump");
            } catch (Exception ignored) {
            }
            setError(context, "capture", error);
            return 0;
        } finally {
            close(ptp);
        }
    }

    public static void watch(Context context, Stop stop) {
        UsbManager manager = (UsbManager) context.getSystemService(Context.USB_SERVICE);
        if (manager == null) {
            PtpLog.e("watch: no USB service", null);
            return;
        }
        File dir = context.getExternalFilesDir(null);
        if (dir == null) dir = context.getFilesDir();
        PtpLog.init(new File(dir, "ptp-debug.log"));
        PtpLog.d("watch: start, log=" + PtpLog.path());
        CanonPtp ptp = null;
        UsbDevice bound = null;
        String phase = "starting";
        while (!stop.stopped()) {
            try {
                if (!UploadService.prefs(context).getBoolean("cam_watch", true)) {
                    close(ptp);
                    ptp = null;
                    bound = null;
                    setStatus(context, "Camera auto-import is off.");
                    sleep(3000);
                    continue;
                }
                UsbDevice device = findCanon(context);
                if (device == null) {
                    close(ptp);
                    ptp = null;
                    bound = null;
                    setStatus(context, "Camera: waiting for USB. No Canon (0x04A9) attached.");
                    sleep(3000);
                    continue;
                }
                if (!manager.hasPermission(device)) {
                    close(ptp);
                    ptp = null;
                    bound = null;
                    setStatus(context, "Camera found. Open Pipeline Relay and allow USB access.");
                    sleep(4000);
                    continue;
                }
                if (ptp == null || bound == null || !bound.equals(device)) {
                    close(ptp);
                    bound = device;
                    ptp = new CanonPtp();
                    phase = "open USB";
                    PtpLog.d("watch: phase=open USB device=" + device.getDeviceName());
                    setStatus(context, "Camera: opening USB interface...");
                    if (!ptp.open(manager, device)) {
                        ptp = null;
                        PtpLog.e("watch: openDevice or claimInterface failed", null);
                        setError(context, phase, new IOException("openDevice or claimInterface failed"));
                        sleep(4000);
                        continue;
                    }
                    phase = "OpenSession";
                    PtpLog.d("watch: phase=OpenSession");
                    setStatus(context, "Camera: opening PTP session...");
                    ptp.openSession();
                    PtpLog.d("watch: OpenSession done model=" + ptp.model());
                    // A live session means any earlier error is stale; clear it so the
                    // diagnostics header never reports a failure from a previous build/run.
                    UploadService.prefs(context).edit()
                            .remove(KEY_ERROR)
                            .putLong(KEY_ERROR_TIME, 0L)
                            .apply();
                    setStatus(context, "Camera connected: " + ptp.model());
                }
                boolean force = UploadService.prefs(context).getBoolean(PREF_FORCE, false);
                phase = "events";
                ptp.drainEvents();
                phase = "list and download";
                PtpLog.d("watch: phase=list and download force=" + force);
                int imported = poll(context, ptp, force);
                PtpLog.d("watch: poll done imported=" + imported + " force=" + force);
                if (force) UploadService.prefs(context).edit().putBoolean(PREF_FORCE, false).apply();
                if (imported > 0) {
                    setStatus(context, "Camera imported " + imported + " shot" + (imported == 1 ? "" : "s") + ".");
                } else if (!force) {
                    int lastImport = UploadService.prefs(context).getInt("cam_last_import", 0);
                    long lastTime = UploadService.prefs(context).getLong("cam_last_import_time", 0);
                    String when = lastTime > 0
                            ? android.text.format.DateFormat.format("MMM d HH:mm:ss", lastTime).toString()
                            : "never";
                    setStatus(context, "Camera ready: " + ptp.model()
                            + ". Last import: " + lastImport + " (" + when + ").");
                }
            } catch (Exception error) {
                PtpLog.e("watch: phase=" + phase + " error", error);
                try {
                    if (ptp != null) {
                        ptp.recoverPipe("watch phase=" + phase);
                        ptp.abandon();
                    }
                } catch (Exception ignored) {
                }
                ptp = null;
                bound = null;
                setError(context, phase, error);
            }
            sleep(4000);
        }
        PtpLog.d("watch: loop exit");
        close(ptp);
    }

    private static int poll(Context context, CanonPtp ptp, boolean force) throws IOException {
        List<Integer> handles = ptp.allObjectHandles();
        PtpLog.d("poll: handles=" + handles.size() + " force=" + force);
        if (handles.isEmpty()) return 0;
        Collections.sort(handles, new java.util.Comparator<Integer>() {
            @Override
            public int compare(Integer left, Integer right) {
                return Long.compare(left & 0xFFFFFFFFL, right & 0xFFFFFFFFL);
            }
        });
        android.content.SharedPreferences prefs = UploadService.prefs(context);
        Set<String> imported = new HashSet<>(prefs.getStringSet(PREF_IMPORTED, new HashSet<String>()));
        long seen = prefs.getLong(PREF_SEEN, -1L);
        long maxHandle = handles.get(handles.size() - 1) & 0xFFFFFFFFL;
        PtpLog.d("poll: seen=" + seen + " maxHandle=" + maxHandle + " importedKeys=" + imported.size());

        // Newest first. Do not gate on a stored handle: Canon's handle order is not a
        // reliable "newer than" relation, and a bad baseline used to block every photo.
        // Dedupe by filename:size instead, and keep a bounded batch per poll.
        List<Integer> ordered = new ArrayList<>(handles);
        Collections.reverse(ordered);
        int limit = force ? 20 : 12;
        PtpLog.d("poll: ordered=" + ordered.size() + " limit=" + limit + " force=" + force);
        int count = 0;
        long advanced = seen;
        for (int handle : ordered) {
            if (count >= limit) break;
            long unsigned = handle & 0xFFFFFFFFL;
            CanonPtp.ObjectInfo info;
            try {
                info = ptp.objectInfo(handle);
            } catch (IOException error) {
                PtpLog.e("poll: ObjectInfo handle=" + handle + " failed", error);
                throw new IOException("ObjectInfo handle " + handle + ": " + error.getMessage());
            }
            String key = key(info);
            if (!info.isJpeg() || imported.contains(key)) {
                PtpLog.d("poll: skip handle=" + handle + " jpeg=" + info.isJpeg()
                        + " alreadyImported=" + imported.contains(key) + " key=" + key);
                continue;
            }
            if (info.size <= 0 || info.size > MAX_IMPORT) {
                PtpLog.w("poll: skip handle=" + handle + " size out of range " + info.size);
                imported.add(key);
                prefs.edit().putStringSet(PREF_IMPORTED, imported).apply();
                continue;
            }
            PtpLog.d("poll: downloading handle=" + handle + " name=" + info.filename + " size=" + info.size);
            setStatus(context, "Camera: downloading " + info.filename + " (" + (count + 1) + " of " + limit + ")...");
            byte[] data = ptp.object(handle);
            Uri uri = save(context, data, info.filename);
            if (uri != null) {
                imported.add(key);
                count++;
                advanced = Math.max(advanced, unsigned);
                PtpLog.d("poll: saved handle=" + handle + " uri=" + uri);
                prefs.edit()
                        .putStringSet(PREF_IMPORTED, imported)
                        .putLong(PREF_SEEN, advanced)
                        .apply();
            } else {
                PtpLog.e("poll: save returned null for handle=" + handle, null);
            }
        }
        prefs.edit().putBoolean(PREF_BASELINE, true)
                .putLong(PREF_SEEN, advanced < 0 ? maxHandle : advanced)
                .apply();
        if (count > 0) {
            prefs.edit()
                    .putStringSet(PREF_IMPORTED, imported)
                    .putInt("cam_last_import", count)
                    .putLong("cam_last_import_time", System.currentTimeMillis())
                    .apply();
        }
        PtpLog.d("poll: finished imported=" + count);
        return count;
    }

    private static String key(CanonPtp.ObjectInfo info) {
        return info.filename + ":" + info.size;
    }

    private static Uri save(Context context, byte[] data, String name) {
        String safe = (name == null || name.isEmpty()) ? "IMG.jpg" : name.replaceAll("[^A-Za-z0-9._-]", "_");
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                ContentResolver resolver = context.getContentResolver();
                ContentValues values = new ContentValues();
                values.put(MediaStore.Images.Media.DISPLAY_NAME, safe);
                values.put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg");
                values.put(MediaStore.Images.Media.RELATIVE_PATH, "DCIM/PipelineCamera");
                values.put(MediaStore.Images.Media.IS_PENDING, 1);
                Uri uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values);
                if (uri == null) return null;
                OutputStream output = resolver.openOutputStream(uri);
                if (output == null) return null;
                try {
                    output.write(data);
                } finally {
                    output.close();
                }
                ContentValues done = new ContentValues();
                done.put(MediaStore.Images.Media.IS_PENDING, 0);
                resolver.update(uri, done, null, null);
                return uri;
            }
            File dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DCIM), "PipelineCamera");
            if (!dir.exists() && !dir.mkdirs()) return null;
            File file = new File(dir, safe);
            int suffix = 2;
            String stem = safe;
            String ext = "";
            int dot = safe.lastIndexOf('.');
            if (dot > 0) {
                stem = safe.substring(0, dot);
                ext = safe.substring(dot);
            }
            while (file.exists()) {
                file = new File(dir, stem + "-" + suffix + ext);
                suffix++;
            }
            try (FileOutputStream output = new FileOutputStream(file)) {
                output.write(data);
            }
            return Uri.fromFile(file);
        } catch (Exception error) {
            setError(context, "save " + safe, error);
            return null;
        }
    }

    private static void close(CanonPtp ptp) {
        if (ptp != null) ptp.close();
    }

    private static void setStatus(Context context, String text) {
        android.content.SharedPreferences prefs = UploadService.prefs(context);
        if (!text.equals(prefs.getString(KEY_STATUS, ""))) {
            prefs.edit().putString(KEY_STATUS, text).apply();
        }
    }

    private static void setError(Context context, String phase, Exception error) {
        String detail = error.getMessage() == null ? String.valueOf(error) : error.getMessage();
        String message = "Camera error (" + phase + "): " + detail;
        UploadService.prefs(context).edit()
                .putString(KEY_STATUS, message)
                .putString(KEY_ERROR, message)
                .putLong(KEY_ERROR_TIME, System.currentTimeMillis())
                .apply();
    }

    private static void sleep(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }
}
