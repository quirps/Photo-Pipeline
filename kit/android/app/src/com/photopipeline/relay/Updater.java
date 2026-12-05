package com.photopipeline.relay;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.widget.Toast;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

public final class Updater {
    private Updater() {
    }

    public static void checkAndUpdate(final Activity activity) {
        final Context app = activity.getApplicationContext();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                && !app.getPackageManager().canRequestPackageInstalls()) {
            UploadService.prefs(app).edit()
                    .putString("status", "Allow installs for Pipeline Relay, then tap Update again.")
                    .apply();
            try {
                Intent intent = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + app.getPackageName()));
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                app.startActivity(intent);
            } catch (Exception error) {
                toast(activity, "Open Settings, allow Install unknown apps for Pipeline Relay.");
            }
            return;
        }
        UploadService.prefs(app).edit().putString("status", "Checking for app update...").apply();
        new Thread(new Runnable() {
            @Override
            public void run() {
                String base = UploadService.prefs(app).getString("server", UploadService.DEFAULT_SERVER).trim();
                String url = base.replaceAll("/+$", "") + "/app";
                File file = new File(app.getCacheDir(), "pipeline-relay-update.apk");
                String result;
                try {
                    download(url, file);
                    PackageInfo remote = app.getPackageManager()
                            .getPackageArchiveInfo(file.getAbsolutePath(), 0);
                    if (remote == null) {
                        result = "Update failed: downloaded file is not a valid APK";
                    } else if (!app.getPackageName().equals(remote.packageName)) {
                        result = "Update failed: server APK is " + remote.packageName
                                + ", not " + app.getPackageName() + " (wrong server?)";
                    } else {
                        int current = currentVersion(app);
                        int remoteCode = Build.VERSION.SDK_INT >= 28
                                ? (int) remote.getLongVersionCode()
                                : remote.versionCode;
                        if (remoteCode <= current) {
                            result = "Already up to date (v" + versionName(app) + ")";
                        } else {
                            install(app, file);
                            String name = remote.versionName == null ? String.valueOf(remoteCode) : remote.versionName;
                            result = "Installing update v" + name + " (" + remoteCode + ")";
                        }
                    }
                } catch (Exception error) {
                    result = "Update failed: " + error.getMessage() + " (" + url + ")";
                }
                UploadService.prefs(app).edit().putString("status", result).apply();
                final String message = result;
                activity.runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        toast(activity, message);
                    }
                });
            }
        }, "app-update").start();
    }

    private static void download(String url, File file) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(60000);
        connection.setRequestMethod("GET");
        try {
            int code = connection.getResponseCode();
            if (code < 200 || code >= 300) throw new Exception("HTTP " + code);
            try (InputStream input = connection.getInputStream();
                 OutputStream output = new FileOutputStream(file, false)) {
                byte[] buffer = new byte[1 << 15];
                int count;
                while ((count = input.read(buffer)) > 0) {
                    output.write(buffer, 0, count);
                }
            }
        } finally {
            connection.disconnect();
        }
    }

    private static void install(Context context, File file) throws Exception {
        PackageInstaller installer = context.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params =
                new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        int sessionId = installer.createSession(params);
        PackageInstaller.Session session = installer.openSession(sessionId);
        try {
            try (InputStream input = new FileInputStream(file);
                 OutputStream output = session.openWrite("pipeline-relay.apk", 0, file.length())) {
                byte[] buffer = new byte[1 << 15];
                int count;
                while ((count = input.read(buffer)) > 0) {
                    output.write(buffer, 0, count);
                }
                session.fsync(output);
            }
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) flags |= PendingIntent.FLAG_MUTABLE;
            Intent intent = new Intent(context, UpdateReceiver.class).setPackage(context.getPackageName());
            PendingIntent pending = PendingIntent.getBroadcast(context, sessionId, intent, flags);
            session.commit(pending.getIntentSender());
        } finally {
            session.close();
        }
    }

    private static int currentVersion(Context context) {
        try {
            PackageInfo info = context.getPackageManager().getPackageInfo(context.getPackageName(), 0);
            return Build.VERSION.SDK_INT >= 28 ? (int) info.getLongVersionCode() : info.versionCode;
        } catch (Exception error) {
            return 0;
        }
    }

    private static String versionName(Context context) {
        try {
            PackageInfo info = context.getPackageManager().getPackageInfo(context.getPackageName(), 0);
            return info.versionName == null ? "?" : info.versionName;
        } catch (Exception error) {
            return "?";
        }
    }

    private static void toast(final Activity activity, final String text) {
        Toast.makeText(activity, text, Toast.LENGTH_LONG).show();
    }
}
