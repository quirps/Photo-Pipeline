package com.photopipeline.relay;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.IBinder;
import android.provider.MediaStore;
import android.provider.OpenableColumns;

import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

public class UploadService extends Service {
    public static final String PREFS = "relay";
    public static final String ACTION_ENQUEUE = "com.photopipeline.relay.ENQUEUE";
    public static final String ACTION_SCAN = "com.photopipeline.relay.SCAN";
    public static final String ACTION_STOP = "com.photopipeline.relay.STOP";
    public static final String EXTRA_URIS = "uris";
    public static final String DEFAULT_SERVER = "http://100.67.69.72:8787";
    private static final String CHANNEL = "relay";
    private static final int NOTIFICATION_ID = 7;
    private static final String BOUNDARY = "----PipelineRelayBoundary";

    private ScheduledExecutorService executor;
    private ScheduledFuture<?> loop;
    private final Object uploadLock = new Object();
    private volatile boolean cameraRun;
    private Thread cameraThread;

    public static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public static void start(Context context) {
        Intent intent = new Intent(context, UploadService.class);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.startForegroundService(intent);
        } else {
            context.startService(intent);
        }
    }

    public static void stop(Context context) {
        Intent intent = new Intent(context, UploadService.class);
        intent.setAction(ACTION_STOP);
        context.startService(intent);
    }

    public static void enqueue(Context context, ArrayList<Uri> uris) {
        if (uris == null || uris.isEmpty()) return;
        Intent intent = new Intent(context, UploadService.class);
        intent.setAction(ACTION_ENQUEUE);
        intent.putParcelableArrayListExtra(EXTRA_URIS, uris);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.startForegroundService(intent);
        } else {
            context.startService(intent);
        }
    }

    public static void scan(Context context) {
        Intent intent = new Intent(context, UploadService.class);
        intent.setAction(ACTION_SCAN);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.startForegroundService(intent);
        } else {
            context.startService(intent);
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        File dir = getExternalFilesDir(null);
        if (dir == null) dir = getFilesDir();
        PtpLog.init(new File(dir, "ptp-debug.log"));
        PtpLog.d("service: onCreate, log=" + PtpLog.path());
        executor = Executors.newSingleThreadScheduledExecutor();
        createChannel();
        startForegroundCompat(buildNotification("Watching for new photos", "Pipeline Relay is starting"));
        startCameraWatch();
    }

    private void startCameraWatch() {
        if (cameraThread != null && cameraThread.isAlive()) return;
        cameraRun = true;
        cameraThread = new Thread(new Runnable() {
            @Override
            public void run() {
                CanonCamera.captureLoop(UploadService.this, new CanonCamera.Stop() {
                    @Override
                    public boolean stopped() {
                        return !cameraRun;
                    }
                });
            }
        }, "canon-camera");
        cameraThread.setDaemon(true);
        cameraThread.start();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? null : intent.getAction();
        if (ACTION_STOP.equals(action)) {
            prefs(this).edit().putBoolean("auto", false).apply();
            stopSelf();
            return START_NOT_STICKY;
        }
        if (ACTION_ENQUEUE.equals(action)) {
            ArrayList<Uri> uris = intent.getParcelableArrayListExtra(EXTRA_URIS);
            submitUpload(uris);
            ensureLoop();
            return START_STICKY;
        }
        if (ACTION_SCAN.equals(action)) {
            executor.execute(this::scanOnce);
            ensureLoop();
            return START_STICKY;
        }
        ensureLoop();
        if (prefs(this).getBoolean("auto", true)) {
            executor.execute(this::scanOnce);
        }
        return START_STICKY;
    }

    private void ensureLoop() {
        if (loop == null || loop.isCancelled()) {
            loop = executor.scheduleAtFixedRate(() -> {
                if (prefs(this).getBoolean("auto", true)) {
                    scanOnce();
                }
            }, 5, 6, TimeUnit.SECONDS);
        }
    }

    private void submitUpload(ArrayList<Uri> uris) {
        if (uris == null) return;
        for (Uri uri : uris) {
            executor.execute(() -> uploadUri(uri, null));
        }
    }

    private void uploadUri(Uri uri, String knownName) {
        synchronized (uploadLock) {
            String name = knownName != null ? knownName : displayName(uri);
            String barcode = prefs(this).getString("barcode", "").trim();
            String server = prefs(this).getString("server", DEFAULT_SERVER).trim();
            Result result = upload(server, uri, name, barcode);
            long now = System.currentTimeMillis();
            SharedPreferences.Editor edit = prefs(this).edit()
                    .putString("status", (result.ok ? "Sent " : "Failed ") + name + (result.message.isEmpty() ? "" : ": " + result.message))
                    .putLong("last_attempt", now);
            if (result.ok) {
                edit.putLong("last_ok", now);
                Set<String> ids = new HashSet<>(prefs(this).getStringSet("uploaded", new HashSet<String>()));
                ids.add(uri.toString());
                edit.putStringSet("uploaded", ids);
            }
            edit.apply();
            updateNotification(result.ok ? "Uploaded " + name : "Upload failed", result.message);
        }
    }

    private void scanOnce() {
        synchronized (uploadLock) {
            ContentResolver resolver = getContentResolver();
            SharedPreferences prefs = prefs(this);
            long lastId = prefs.getLong("last_scan_id", 0);
            if (lastId == 0) {
                long max = maxImageId(resolver);
                prefs.edit().putLong("last_scan_id", max).apply();
                prefs.edit().putString("status", "Watching for new photos. " + max + " existing images skipped. Use Upload recent for older shots.").apply();
                return;
            }
            String[] projection = {
                    MediaStore.Images.Media._ID,
                    MediaStore.Images.Media.DISPLAY_NAME,
                    MediaStore.Images.Media.MIME_TYPE
            };
            String selection = MediaStore.Images.Media._ID + " > ?";
            String[] args = {String.valueOf(lastId)};
            List<Uri> found = new ArrayList<>();
            List<String> names = new ArrayList<>();
            List<Long> ids = new ArrayList<>();
            try (Cursor cursor = resolver.query(
                    MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                    projection,
                    selection,
                    args,
                    MediaStore.Images.Media._ID + " ASC")) {
                if (cursor != null) {
                    int idColumn = cursor.getColumnIndexOrThrow(MediaStore.Images.Media._ID);
                    int nameColumn = cursor.getColumnIndexOrThrow(MediaStore.Images.Media.DISPLAY_NAME);
                    while (cursor.moveToNext() && found.size() < 40) {
                        long id = cursor.getLong(idColumn);
                        String name = cursor.getString(nameColumn);
                        found.add(Uri.withAppendedPath(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, String.valueOf(id)));
                        names.add(name);
                        ids.add(id);
                    }
                }
            } catch (Exception error) {
                prefs.edit().putString("status", "Cannot read the photo library: " + error.getMessage()).apply();
                return;
            }
            if (found.isEmpty()) return;
            Set<String> uploaded = new HashSet<>(prefs.getStringSet("uploaded", new HashSet<String>()));
            int sent = 0;
            int failed = 0;
            long advanceTo = lastId;
            for (int index = 0; index < found.size(); index++) {
                Uri uri = found.get(index);
                if (uploaded.contains(uri.toString())) {
                    advanceTo = ids.get(index);
                    continue;
                }
                Result result = upload(
                        prefs.getString("server", DEFAULT_SERVER).trim(),
                        uri,
                        names.get(index),
                        prefs.getString("barcode", "").trim());
                if (result.ok) {
                    uploaded.add(uri.toString());
                    sent++;
                    advanceTo = ids.get(index);
                } else {
                    failed++;
                    prefs.edit().putString("status", "Upload failed: " + names.get(index) + ": " + result.message).apply();
                    break;
                }
            }
            prefs.edit().putLong("last_scan_id", advanceTo).apply();
            prefs.edit().putStringSet("uploaded", uploaded).apply();
            if (sent > 0) {
                prefs.edit().putString("status", "Auto-uploaded " + sent + " photo" + (sent == 1 ? "" : "s") + ".").apply();
                prefs.edit().putLong("last_ok", System.currentTimeMillis()).apply();
            } else if (failed == 0) {
                prefs.edit().putString("status", "Watching for new photos. " + uploaded.size() + " already sent.").apply();
            }
            updateNotification("Auto-upload", sent > 0 ? sent + " sent this cycle" : "Watching for new photos");
        }
    }

    private long maxImageId(ContentResolver resolver) {
        try (Cursor cursor = resolver.query(
                MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                new String[]{MediaStore.Images.Media._ID},
                null, null,
                MediaStore.Images.Media._ID + " DESC")) {
            if (cursor != null && cursor.moveToFirst()) {
                return cursor.getLong(0);
            }
        } catch (Exception ignored) {
        }
        return 0;
    }

    private Result upload(String server, Uri uri, String name, String barcode) {
        if (server == null || server.isEmpty()) return new Result(false, "server URL is empty");
        String safeName = (name == null || name.isEmpty()) ? "photo.jpg" : name.replace("\"", "");
        HttpURLConnection connection = null;
        try {
            URL url = new URL(server.replaceAll("/+$", "") + "/upload");
            connection = (HttpURLConnection) url.openConnection();
            connection.setConnectTimeout(15000);
            connection.setReadTimeout(90000);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + BOUNDARY);
            connection.setRequestProperty("Connection", "close");
            // Stable id so a retry after an ambiguous success does not create a
            // duplicate frame on the server (it returns the existing frame).
            String uploadId = (barcode == null ? "" : barcode) + "|" + uri.toString();
            connection.setRequestProperty("X-Pipeline-Upload-Id", uploadId);
            connection.setRequestProperty("X-Pipeline-Request", uploadId);
            try (OutputStream out = connection.getOutputStream()) {
                if (barcode != null && !barcode.isEmpty()) {
                    write(out, "--" + BOUNDARY + "\r\n");
                    write(out, "Content-Disposition: form-data; name=\"barcode\"\r\n\r\n");
                    write(out, barcode + "\r\n");
                }
                write(out, "--" + BOUNDARY + "\r\n");
                write(out, "Content-Disposition: form-data; name=\"file\"; filename=\"" + safeName + "\"\r\n");
                write(out, "Content-Type: image/jpeg\r\n\r\n");
                try (InputStream input = getContentResolver().openInputStream(uri)) {
                    if (input == null) return new Result(false, "cannot open the image");
                    byte[] buffer = new byte[1 << 16];
                    int count;
                    while ((count = input.read(buffer)) > 0) {
                        out.write(buffer, 0, count);
                    }
                }
                write(out, "\r\n--" + BOUNDARY + "--\r\n");
            }
            int code = connection.getResponseCode();
            InputStream stream = code >= 400 ? connection.getErrorStream() : connection.getInputStream();
            String body = readAll(stream);
            if (code < 200 || code >= 300) {
                return new Result(false, "HTTP " + code + " " + shorten(body));
            }
            JSONObject json = new JSONObject(body);
            String active = json.optString("barcode", "");
            String verdict = json.optString("verdict", "");
            if (active.isEmpty()) {
                // No active barcode: the server stored the bytes with no frame,
                // so this photo is NOT attached to an item. Report failure so the
                // library scan does not advance last_scan_id and the shot is
                // retried once a part is selected (never silently lost).
                return new Result(false, "no active barcode on the PC; scan a part and retry");
            }
            return new Result(true, "active " + active + (verdict.isEmpty() ? "" : ", " + verdict));
        } catch (Exception error) {
            return new Result(false, String.valueOf(error.getMessage()));
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static void write(OutputStream out, String text) throws Exception {
        out.write(text.getBytes(StandardCharsets.UTF_8));
    }

    private static String readAll(InputStream stream) {
        if (stream == null) return "";
        try (InputStream input = new BufferedInputStream(stream);
             ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[8192];
            int count;
            while ((count = input.read(buffer)) > 0) {
                output.write(buffer, 0, count);
            }
            return output.toString("UTF-8");
        } catch (Exception error) {
            return "";
        }
    }

    private static String shorten(String text) {
        if (text == null) return "";
        return text.length() > 220 ? text.substring(0, 220) : text;
    }

    private String displayName(Uri uri) {
        try (Cursor cursor = getContentResolver().query(uri, null, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (index >= 0) return cursor.getString(index);
            }
        } catch (Exception ignored) {
        }
        String last = uri.getLastPathSegment();
        return last == null ? "photo.jpg" : last;
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;
        NotificationChannel channel = new NotificationChannel(CHANNEL, "Photo relay", NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("Uploads new camera photos to the pipeline");
        manager.createNotificationChannel(channel);
    }

    private Notification buildNotification(String title, String text) {
        Intent open = new Intent(this, MainActivity.class);
        PendingIntent pending = PendingIntent.getActivity(
                this, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL)
                : new Notification.Builder(this);
        return builder
                .setContentTitle(title)
                .setContentText(text)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentIntent(pending)
                .setOngoing(true)
                .build();
    }

    private void startForegroundCompat(Notification notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notification, android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private void updateNotification(String title, String text) {
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_ID, buildNotification(title, text == null ? "" : text));
    }

    @Override
    public void onDestroy() {
        cameraRun = false;
        if (cameraThread != null) cameraThread.interrupt();
        if (loop != null) loop.cancel(true);
        if (executor != null) executor.shutdownNow();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private static final class Result {
        final boolean ok;
        final String message;

        Result(boolean ok, String message) {
            this.ok = ok;
            this.message = message == null ? "" : message;
        }
    }
}
