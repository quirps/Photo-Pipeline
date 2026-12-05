package com.photopipeline.relay;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.hardware.usb.UsbConstants;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbEndpoint;
import android.hardware.usb.UsbInterface;
import android.hardware.usb.UsbManager;
import android.net.Uri;
import android.os.Build;
import android.provider.MediaStore;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.Map;

public final class UsbDiagnostics {
    private UsbDiagnostics() {
    }

    public static String collect(Context context) {
        File logDir = context.getExternalFilesDir(null);
        if (logDir == null) logDir = context.getFilesDir();
        PtpLog.init(new File(logDir, "ptp-debug.log"));
        StringBuilder sb = new StringBuilder();
        SimpleDateFormat fmt = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US);
        sb.append("Pipeline Relay USB diagnostics\n");
        sb.append("time=").append(fmt.format(new Date())).append('\n');
        try {
            PackageInfo pi = context.getPackageManager().getPackageInfo(context.getPackageName(), 0);
            sb.append("app=").append(pi.packageName).append(" v").append(pi.versionName)
                    .append(" (").append(pi.versionCode).append(")\n");
        } catch (Exception error) {
            sb.append("app=?\n");
        }
        sb.append("android=").append(Build.VERSION.RELEASE).append(" sdk=").append(Build.VERSION.SDK_INT).append('\n');
        sb.append("device=").append(Build.MANUFACTURER).append(' ').append(Build.MODEL).append('\n');
        PackageManager pm = context.getPackageManager();
        sb.append("FEATURE_USB_HOST=").append(pm.hasSystemFeature(PackageManager.FEATURE_USB_HOST)).append('\n');
        sb.append("expected_canon_vendor=0x").append(Integer.toHexString(CanonPtp.CANON_VENDOR))
                .append(" (").append(CanonPtp.CANON_VENDOR).append(")\n");
        android.content.SharedPreferences relay = UploadService.prefs(context);
        sb.append("cam_watch=").append(relay.getBoolean("cam_watch", true)).append('\n');
        sb.append("last_status=").append(nullToDash(relay.getString("status", ""))).append('\n');
        sb.append("last_attempt=").append(relay.getLong("last_attempt", 0)).append('\n');
        sb.append("last_ok=").append(relay.getLong("last_ok", 0)).append('\n');
        sb.append("cam_status=").append(nullToDash(relay.getString("cam_status", ""))).append('\n');
        sb.append("cam_last_error=").append(nullToDash(relay.getString("cam_last_error", ""))).append('\n');
        sb.append("cam_last_error_time=").append(relay.getLong("cam_last_error_time", 0)).append('\n');
        sb.append("cam_baseline=").append(relay.getBoolean("cam_baseline", false)).append('\n');
        sb.append("cam_seen_handle=").append(relay.getLong("cam_seen_handle", -1)).append('\n');
        sb.append("cam_last_import=").append(relay.getInt("cam_last_import", 0)).append('\n');
        sb.append("cam_last_import_time=").append(relay.getLong("cam_last_import_time", 0)).append('\n');
        sb.append("cam_imported_count=")
                .append(relay.getStringSet("cam_imported", new java.util.HashSet<String>()).size()).append('\n');
        sb.append("last_scan_id=").append(relay.getLong("last_scan_id", 0)).append('\n');
        sb.append("uploaded_count=")
                .append(relay.getStringSet("uploaded", new java.util.HashSet<String>()).size()).append('\n');

        UsbManager manager = (UsbManager) context.getSystemService(Context.USB_SERVICE);
        if (manager == null) {
            sb.append("usb_manager=NULL (no USB service on this device)\n");
            return sb.toString();
        }

        Map<String, UsbDevice> devices = manager.getDeviceList();
        sb.append("device_count=").append(devices.size()).append('\n');
        if (devices.isEmpty()) {
            sb.append("NOTE=No USB devices enumerated at all. The phone is not seeing the camera. "
                    + "Check the USB-C OTG host adapter, use a data cable (charge-only cables fail), "
                    + "set the camera to PTP, and power the camera on.\n");
        }

        int index = 0;
        boolean canon = false;
        for (Map.Entry<String, UsbDevice> entry : devices.entrySet()) {
            UsbDevice device = entry.getValue();
            if (device.getVendorId() == CanonPtp.CANON_VENDOR) canon = true;
            sb.append("\n[").append(index++).append("] name=").append(entry.getKey()).append('\n');
            sb.append("  vid=0x").append(Integer.toHexString(device.getVendorId()))
                    .append(" (").append(device.getVendorId()).append(")")
                    .append(" pid=0x").append(Integer.toHexString(device.getProductId()))
                    .append(" (").append(device.getProductId()).append(")\n");
            sb.append("  class=0x").append(Integer.toHexString(device.getDeviceClass()))
                    .append(" subclass=0x").append(Integer.toHexString(device.getDeviceSubclass()))
                    .append(" protocol=0x").append(Integer.toHexString(device.getDeviceProtocol())).append('\n');
            sb.append("  manufacturer=").append(safeName(device, 0))
                    .append(" product=").append(safeName(device, 1))
                    .append(" serial=").append(safeName(device, 2)).append('\n');
            boolean permission;
            try {
                permission = manager.hasPermission(device);
            } catch (Exception error) {
                permission = false;
            }
            sb.append("  hasPermission=").append(permission)
                    .append(" canon_match=").append(device.getVendorId() == CanonPtp.CANON_VENDOR).append('\n');
            int interfaces = device.getInterfaceCount();
            sb.append("  interfaces=").append(interfaces).append('\n');
            for (int i = 0; i < interfaces; i++) {
                UsbInterface intf = device.getInterface(i);
                sb.append("    iface[").append(i).append("] id=").append(intf.getId())
                        .append(" class=0x").append(Integer.toHexString(intf.getInterfaceClass()))
                        .append(" subclass=0x").append(Integer.toHexString(intf.getInterfaceSubclass()))
                        .append(" protocol=0x").append(Integer.toHexString(intf.getInterfaceProtocol()))
                        .append('\n');
                int endpoints = intf.getEndpointCount();
                sb.append("      endpoints=").append(endpoints).append('\n');
                for (int e = 0; e < endpoints; e++) {
                    UsbEndpoint endpoint = intf.getEndpoint(e);
                    sb.append("      ep[").append(e).append("] addr=0x")
                            .append(Integer.toHexString(endpoint.getAddress()))
                            .append(" dir=").append(endpoint.getDirection() == UsbConstants.USB_DIR_IN ? "IN" : "OUT")
                            .append(" type=").append(typeName(endpoint.getType()))
                            .append(" maxPacket=").append(endpoint.getMaxPacketSize())
                            .append(" interval=").append(endpoint.getInterval()).append('\n');
                }
            }
        }

        sb.append("\nsummary: canon_present=").append(canon).append('\n');
        if (!canon && !devices.isEmpty()) {
            sb.append("NOTE=USB devices are present but none has the Canon vendor id 0x04A9. "
                    + "The camera is likely in a non-PTP mode, connected through a hub, or the cable "
                    + "only carries power.\n");
        }
        sb.append("\n--- PTP DEBUG LOG (tail 400) ---\n");
        sb.append("ptp_log_path=").append(PtpLog.path()).append('\n');
        sb.append("ptp_log_bytes=").append(PtpLog.size()).append('\n');
        sb.append(PtpLog.dump(400));
        return sb.toString();
    }

    public static File save(Context context, String text) {
        try {
            File dir = context.getExternalFilesDir(null);
            if (dir == null) dir = context.getFilesDir();
            File file = new File(dir, "usb-diagnostics.txt");
            try (FileOutputStream out = new FileOutputStream(file, false)) {
                out.write(text.getBytes("UTF-8"));
            }
            return file;
        } catch (Exception error) {
            return null;
        }
    }

    public static Uri saveToDownloads(Context context, String text) {
        if (Build.VERSION.SDK_INT < 29) return null;
        try {
            ContentValues values = new ContentValues();
            values.put(MediaStore.Downloads.DISPLAY_NAME, "usb-diagnostics.txt");
            values.put(MediaStore.Downloads.MIME_TYPE, "text/plain");
            values.put(MediaStore.Downloads.IS_PENDING, 1);
            Uri uri = context.getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
            if (uri == null) return null;
            OutputStream out = context.getContentResolver().openOutputStream(uri);
            if (out == null) return null;
            try {
                out.write(text.getBytes("UTF-8"));
            } finally {
                out.close();
            }
            ContentValues done = new ContentValues();
            done.put(MediaStore.Downloads.IS_PENDING, 0);
            context.getContentResolver().update(uri, done, null, null);
            return uri;
        } catch (Exception error) {
            return null;
        }
    }

    public static String upload(Context context, String text) {
        String base = UploadService.prefs(context).getString("server", UploadService.DEFAULT_SERVER);
        String url = base.replaceAll("/+$", "") + "/diag";
        try {
            byte[] body = text.getBytes("UTF-8");
            HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
            connection.setConnectTimeout(8000);
            connection.setReadTimeout(15000);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "text/plain; charset=utf-8");
            connection.setRequestProperty("X-Diag-Name", "usb-diagnostics.txt");
            try (OutputStream out = connection.getOutputStream()) {
                out.write(body);
            }
            int code = connection.getResponseCode();
            InputStream stream = code >= 400 ? connection.getErrorStream() : connection.getInputStream();
            StringBuilder reply = new StringBuilder();
            if (stream != null) {
                try (BufferedReader reader = new BufferedReader(new InputStreamReader(stream))) {
                    String line;
                    while ((line = reader.readLine()) != null) reply.append(line);
                }
            }
            connection.disconnect();
            return "POST " + url + " -> " + code + " " + reply;
        } catch (Exception error) {
            return "upload failed: " + error;
        }
    }

    public static void share(Activity activity, String text) {
        Intent intent = new Intent(Intent.ACTION_SEND);
        intent.setType("text/plain");
        intent.putExtra(Intent.EXTRA_SUBJECT, "Pipeline Relay USB diagnostics");
        intent.putExtra(Intent.EXTRA_TEXT, text);
        activity.startActivity(Intent.createChooser(intent, "Share USB diagnostics"));
    }

    public static void runAndShow(final Activity activity, final boolean upload) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                String text = collect(activity);
                File saved = save(activity, text);
                Uri downloads = saveToDownloads(activity, text);
                String uploadResult = null;
                if (upload) uploadResult = upload(activity, text);

                StringBuilder body = new StringBuilder(text);
                body.append("\n---\n");
                if (saved != null) body.append("saved=").append(saved.getAbsolutePath()).append('\n');
                if (downloads != null) body.append("downloads=").append(downloads).append('\n');
                if (uploadResult != null) body.append("upload=").append(uploadResult).append('\n');
                final String message = body.toString();
                activity.runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        show(activity, message);
                    }
                });
            }
        }, "usb-diagnostics").start();
    }

    private static void show(final Activity activity, final String message) {
        TextView view = new TextView(activity);
        view.setText(message);
        view.setTextSize(11);
        view.setTypeface(android.graphics.Typeface.MONOSPACE);
        view.setTextIsSelectable(true);
        int pad = (int) (12 * activity.getResources().getDisplayMetrics().density);
        view.setPadding(pad, pad, pad, pad);
        ScrollView scroll = new ScrollView(activity);
        scroll.addView(view);
        new AlertDialog.Builder(activity)
                .setTitle("USB diagnostics")
                .setView(scroll)
                .setPositiveButton("Share", new android.content.DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(android.content.DialogInterface dialog, int which) {
                        share(activity, message);
                    }
                })
                .setNegativeButton("Close", null)
                .show();
    }

    private static String safeName(UsbDevice device, int field) {
        try {
            if (field == 0) return nullToDash(device.getManufacturerName());
            if (field == 1) return nullToDash(device.getProductName());
            return nullToDash(device.getSerialNumber());
        } catch (Exception error) {
            return "<denied>";
        }
    }

    private static String nullToDash(String value) {
        return value == null ? "-" : value;
    }

    private static String typeName(int type) {
        switch (type) {
            case UsbConstants.USB_ENDPOINT_XFER_BULK:
                return "BULK";
            case UsbConstants.USB_ENDPOINT_XFER_INT:
                return "INT";
            case UsbConstants.USB_ENDPOINT_XFER_ISOC:
                return "ISO";
            case UsbConstants.USB_ENDPOINT_XFER_CONTROL:
                return "CONTROL";
            default:
                return "?" + type;
        }
    }
}
