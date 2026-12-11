package com.photopipeline.capture

import android.app.Activity
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL

/**
 * Self-update: downloads the latest capture APK from the pipeline server and
 * installs it. Mirrors the relay app's Updater so both apps update the same way.
 */
object AppUpdater {
    private const val APK_PATH = "/capture-app.apk"
    const val DEFAULT_UPDATE_URL = "http://100.67.69.72:8789/capture-app.apk"

    fun currentVersionCode(context: Context): Int = try {
        val info = context.packageManager.getPackageInfo(context.packageName, 0)
        if (Build.VERSION.SDK_INT >= 28) info.longVersionCode.toInt() else info.versionCode
    } catch (e: Exception) {
        0
    }

    fun currentVersionName(context: Context): String = try {
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "?"
    } catch (e: Exception) {
        "?"
    }

    fun checkAndUpdate(activity: Activity, updateUrlOverride: String? = null, status: (String) -> Unit) {
        val app = activity.applicationContext
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !app.packageManager.canRequestPackageInstalls()
        ) {
            status("Allow \"Install unknown apps\" for this app, then tap Update again.")
            try {
                val intent = Intent(
                    Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + app.packageName)
                )
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                app.startActivity(intent)
            } catch (e: Exception) {
                status("Open Settings and allow Install unknown apps, then retry.")
            }
            return
        }

        val prefs = app.getSharedPreferences("capture", Context.MODE_PRIVATE)
        // Prefer the URL currently shown in the field (Settings passes it in);
        // fall back to the saved pref, then the built-in default. Previously the
        // button ignored the on-screen field unless Save had been pressed first.
        val configured = (updateUrlOverride?.trim().takeUnless { it.isNullOrBlank() }
            ?: (prefs.getString("update_url", "") ?: "").trim())
        val serverBase = (prefs.getString("server", DiagUploader.DEFAULT_SERVER)
            ?: DiagUploader.DEFAULT_SERVER).trim().trimEnd('/')
        val candidates = LinkedHashSet<String>()
        candidates.add(configured.ifBlank { DEFAULT_UPDATE_URL })
        if (serverBase.isNotBlank()) candidates.add(serverBase + APK_PATH)
        status("Checking " + candidates.first() + " ...")

        Thread {
            val file = File(app.cacheDir, "capture-app-update.apk")
            var result = "Update failed: no download URL"
            for (url in candidates) {
                result = try {
                    download(url, file)
                    val remote = app.packageManager.getPackageArchiveInfo(file.absolutePath, 0)
                    when {
                        remote == null ->
                            "Update failed: downloaded file is not a valid APK ($url)"
                        remote.packageName != app.packageName ->
                            "Update failed: server APK is ${remote.packageName}, not ${app.packageName} ($url)"
                        else -> {
                            val remoteCode = if (Build.VERSION.SDK_INT >= 28)
                                remote.longVersionCode.toInt() else remote.versionCode
                            if (remoteCode <= currentVersionCode(app)) {
                                "Already up to date (v${currentVersionName(app)})"
                            } else {
                                install(app, file)
                                "Installing update v${remote.versionName ?: remoteCode} ($remoteCode)"
                            }
                        }
                    }
                } catch (e: Exception) {
                    "Update failed: ${e.message} ($url)"
                }
                if (!result.startsWith("Update failed")) break
            }
            AppLog.i("update", result)
            activity.runOnUiThread { status(result) }
        }.start()
    }

    private fun download(url: String, file: File) {
        val connection = URL(url).openConnection() as HttpURLConnection
        connection.connectTimeout = 15000
        connection.readTimeout = 60000
        connection.requestMethod = "GET"
        try {
            val code = connection.responseCode
            if (code !in 200..299) throw Exception("HTTP $code")
            connection.inputStream.use { input ->
                FileOutputStream(file, false).use { output ->
                    val buffer = ByteArray(1 shl 15)
                    var count: Int
                    while (input.read(buffer).also { count = it } > 0) {
                        output.write(buffer, 0, count)
                    }
                }
            }
        } finally {
            connection.disconnect()
        }
    }

    private fun install(context: Context, file: File) {
        val installer = context.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        val sessionId = installer.createSession(params)
        val session = installer.openSession(sessionId)
        try {
            FileInputStream(file).use { input ->
                session.openWrite("capture-app.apk", 0, file.length()).use { output ->
                    val buffer = ByteArray(1 shl 15)
                    var count: Int
                    while (input.read(buffer).also { count = it } > 0) {
                        output.write(buffer, 0, count)
                    }
                    session.fsync(output)
                }
            }
            var flags = PendingIntent.FLAG_UPDATE_CURRENT
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                flags = flags or PendingIntent.FLAG_MUTABLE
            }
            val intent = Intent(context, AppUpdateReceiver::class.java)
                .setPackage(context.packageName)
            val pending = PendingIntent.getBroadcast(context, sessionId, intent, flags)
            session.commit(pending.intentSender)
        } finally {
            session.close()
        }
    }
}
