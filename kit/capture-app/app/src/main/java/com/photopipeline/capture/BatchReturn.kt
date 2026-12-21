package com.photopipeline.capture

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.widget.Toast
import org.json.JSONObject
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Implicit return leg for batch staging, with persistence + healing:
 *  - after the phone uploads a batch to home it waits for staging, downloads the
 *    processed images zip, and posts it back to the work server;
 *  - the pending job is saved in SharedPreferences so a killed/backgrounded app
 *    resumes it on next launch;
 *  - if nothing is pending, it asks the work server `/api/batch/returns/failed`
 *    whether any batch images never came back and re-posts the latest finished
 *    home results to heal them.
 */
object BatchReturn {
    private const val PREFS = "capture"
    private const val KEY_PENDING = "batch_return_pending"
    private const val POLL_MS = 5000L
    private const val DEADLINE_MS = 30 * 60 * 1000L
    private val posting = AtomicBoolean(false)

    fun start(
        context: Context,
        workBase: String,
        workToken: String,
        homeBase: String,
        homeToken: String,
        name: String
    ) {
        if (homeBase.isBlank() || workBase.isBlank() || name.isBlank()) return
        val app = context.applicationContext
        val job = JSONObject()
            .put("workBase", workBase)
            .put("workToken", workToken)
            .put("homeBase", homeBase)
            .put("homeToken", homeToken)
            .put("name", name)
        app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(KEY_PENDING, job.toString())
            .apply()
        BatchReturnService.begin(app)
    }

    internal fun pendingJob(context: Context): JSONObject? {
        val raw = context.applicationContext
            .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getString(KEY_PENDING, "")
            .orEmpty()
        if (raw.isBlank()) return null
        return try {
            JSONObject(raw)
        } catch (_: Exception) {
            null
        }
    }

    /** Call on app start: resume a pending return, or heal one that was lost. */
    fun resumePending(context: Context) {
        val app = context.applicationContext
        val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val raw = prefs.getString(KEY_PENDING, "").orEmpty()
        if (raw.isNotBlank()) {
            val job = pendingJob(app)
            if (job != null) {
                BatchReturnService.begin(app)
                return
            }
            prefs.edit().remove(KEY_PENDING).apply()
        }
        val workBase = prefs.getString("server", "")?.trim().orEmpty()
            .ifEmpty { DiagUploader.DEFAULT_SERVER }
        val workToken = prefs.getString("token", "").orEmpty()
        val homeBase = DiagUploader.stageServer(prefs.getString("stage_server", "") ?: "")
        val homeToken = prefs.getString("stage_token", "").orEmpty()
        if (workBase.isBlank() || homeBase.isBlank()) return
        Thread({ healMissing(app, workBase, workToken, homeBase, homeToken) }, "batch-heal").apply {
            isDaemon = true
            start()
        }
    }

    private fun toast(app: Context, text: String) {
        Handler(Looper.getMainLooper()).post {
            try {
                Toast.makeText(app, text, Toast.LENGTH_LONG).show()
            } catch (_: Exception) {
            }
        }
    }

    private fun clearPending(app: Context) {
        app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .remove(KEY_PENDING)
            .apply()
    }

    private fun findDoneBatch(homeBase: String, homeToken: String, wantName: String = ""): JSONObject? {
        val listing = ServerClient.getJson(homeBase, "/daily-batches", homeToken)
        val items = listing.optJSONArray("items") ?: return null
        var latest: JSONObject? = null
        for (i in 0 until items.length()) {
            val it = items.optJSONObject(i) ?: continue
            val stage = it.optJSONObject("stage") ?: continue
            if (stage.optString("state") != "done") continue
            val name = it.optString("name")
            if (wantName.isNotBlank() && name == wantName) return it
            if (wantName.isBlank() && name.startsWith("batch-staging-")) latest = it
        }
        return latest
    }

    private fun isUsableZip(file: File): Boolean {
        if (!file.isFile || file.length() < 1024) return false
        return try {
            java.util.zip.ZipFile(file).use { zf -> zf.size() > 0 }
        } catch (_: Exception) {
            false
        }
    }

    private fun fetchAndPost(
        app: Context,
        workBase: String,
        workToken: String,
        homeBase: String,
        homeToken: String,
        name: String,
        resultsUrl: String,
        onProgress: ((String, Long, Long) -> Unit)? = null
    ): JSONObject {
        val stem = name.removeSuffix(".zip")
        val url = resultsUrl.ifBlank { "/daily-batches/$stem/results.zip" }
        val zipFile = File(app.filesDir, "results-$stem.zip")
        val bytes: Long
        if (isUsableZip(zipFile)) {
            bytes = zipFile.length()
            AppLog.i("daily", "batch return: reusing cached results $name (${bytes}B)")
            onProgress?.invoke("Using cached results $name", bytes, bytes)
        } else {
            zipFile.delete()
            onProgress?.invoke("Downloading staged results from home", 0L, 0L)
            bytes = try {
                ServerClient.downloadFile(homeBase, url, homeToken, zipFile) { sent, total ->
                    onProgress?.invoke("Downloading staged results", sent, total)
                }
            } catch (e: Exception) {
                zipFile.delete()
                throw e
            }
            if (!isUsableZip(zipFile)) {
                zipFile.delete()
                throw IllegalStateException("home returned an invalid results zip ($bytes bytes)")
            }
            AppLog.i("daily", "batch return: downloaded results $name (${bytes}B) from home")
        }
        onProgress?.invoke("Posting $name to work server", 0L, bytes)
        val response = ServerClient.uploadRawFile(
            base = workBase,
            path = "/api/batch/results",
            token = workToken,
            file = zipFile,
            filename = name,
            mime = "application/zip"
        ) { sent, total ->
            onProgress?.invoke("Posting staged results to work server", sent, total)
        }
        zipFile.delete()
        return response
    }

    internal fun run(
        app: Context,
        workBase: String,
        workToken: String,
        homeBase: String,
        homeToken: String,
        name: String
    ) {
        try {
            AppLog.i("daily", "batch return: waiting for home staging of $name")
            val deadline = System.currentTimeMillis() + DEADLINE_MS
            var lastState = ""
            var done = false
            var resultsUrl = ""
            while (System.currentTimeMillis() < deadline && !done) {
                try {
                    val listing = ServerClient.getJson(homeBase, "/daily-batches", homeToken)
                    val items = listing.optJSONArray("items")
                    var entry: JSONObject? = null
                    if (items != null) {
                        for (i in 0 until items.length()) {
                            val it = items.optJSONObject(i) ?: continue
                            if (it.optString("name") == name) entry = it
                        }
                    }
                    val stage = entry?.optJSONObject("stage")
                    val state = stage?.optString("state").orEmpty()
                    val doneCount = stage?.optInt("done", 0) ?: 0
                    val total = stage?.optInt("total", 0) ?: 0
                    val progress = "$state $doneCount/$total"
                    if (progress != lastState) {
                        lastState = progress
                        AppLog.i("daily", "batch return: home staging $name -> $progress")
                    }
                    if (state == "done") {
                        resultsUrl = entry?.optString("resultsUrl").orEmpty()
                        done = true
                    } else if (state == "failed" || state == "skipped") {
                        throw IllegalStateException(
                            "home staging $state: " + (stage?.optString("error").orEmpty())
                        )
                    }
                } catch (e: IllegalStateException) {
                    throw e
                } catch (e: Exception) {
                    AppLog.e("daily", "batch return: status poll failed: ${e.message}")
                }
                if (!done) Thread.sleep(POLL_MS)
            }
            if (!done) throw IllegalStateException("timed out waiting for staging")
            val response = fetchAndPost(app, workBase, workToken, homeBase, homeToken, name, resultsUrl)
            val applied = response.optInt("applied", 0)
            val skipped = response.optInt("skipped", 0)
            val errors = response.optInt("errors", 0)
            AppLog.i(
                "daily",
                "batch return: work server ingested $name applied=$applied skipped=$skipped errors=$errors"
            )
            if (applied > 0) {
                clearPending(app)
            }
            val suffix = if (errors > 0) ", $errors error(s)" else ""
            toast(app, "Batch staged & returned: $applied image(s) applied$suffix")
            reportRemaining(app, workBase, workToken)
        } catch (e: Exception) {
            AppLog.e("daily", "batch return failed for $name: ${e.message}")
            toast(app, "Batch return failed: ${e.message}")
        }
    }

    private fun reportRemaining(app: Context, workBase: String, workToken: String) {
        try {
            val failed = ServerClient.getJson(workBase, "/api/batch/returns/failed", workToken)
            val counts = failed.optJSONObject("counts") ?: return
            val remaining = counts.optInt("failed", 0)
            if (remaining > 0) {
                AppLog.i("daily", "batch heal: $remaining image(s) still pending on work server")
                toast(app, "$remaining image(s) still pending; see /api/batch/returns/failed")
            }
        } catch (_: Exception) {
            // Work server may not have the failed-returns endpoint yet.
        }
    }

    /**
     * Explicit Settings action: post the latest finished home results.zip to the
     * work server right now (no dependency on the failed-returns endpoint).
     */
    fun postLatest(
        context: Context,
        workBase: String,
        workToken: String,
        homeBase: String,
        homeToken: String,
        onStatus: (String) -> Unit,
        onProgress: ((String, Long, Long) -> Unit)? = null,
        onDone: ((Boolean, String) -> Unit)? = null
    ) {
        val app = context.applicationContext
        if (!posting.compareAndSet(false, true)) {
            val busy = "Already posting the staged results; wait for the current attempt."
            onStatus(busy)
            onDone?.invoke(false, busy)
            return
        }
        Thread({
            try {
                onStatus("Looking for latest staged batch on home server...")
                onProgress?.invoke("Checking home server for the latest staged batch", 0L, 0L)
                val latest = findDoneBatch(homeBase, homeToken)
                if (latest == null) {
                    val msg = "No finished staged batch found on home server."
                    onStatus(msg)
                    onDone?.invoke(false, msg)
                    return@Thread
                }
                val name = latest.optString("name")
                val resultsUrl = latest.optString("resultsUrl")
                onStatus("Posting $name to work server...")
                val response = fetchAndPost(
                    app, workBase, workToken, homeBase, homeToken, name, resultsUrl, onProgress
                )
                val applied = response.optInt("applied", 0)
                val skipped = response.optInt("skipped", 0)
                val errors = response.optInt("errors", 0)
                var msg = "Posted $name: applied=$applied skipped=$skipped errors=$errors"
                val firstError = response.optJSONArray("errorDetail")
                    ?.optJSONObject(0)?.optString("error").orEmpty()
                val firstSkipped = response.optJSONArray("skippedDetail")
                    ?.optJSONObject(0)?.optString("reason").orEmpty()
                if (errors > 0 && firstError.isNotBlank()) msg += "\nFirst error: $firstError"
                if (skipped > 0 && firstSkipped.isNotBlank()) msg += "\nFirst skipped: $firstSkipped"
                try {
                    val failed = ServerClient.getJson(workBase, "/api/batch/returns/failed", workToken)
                    val remaining = failed.optJSONObject("counts")?.optInt("failed", 0) ?: 0
                    msg += "\nStill failed on work server: $remaining"
                } catch (_: Exception) {
                }
                AppLog.i("daily", msg.replace("\n", " | "))
                onStatus(msg)
                val ok = applied > 0
                toast(
                    app,
                    if (ok && errors == 0) "Posted staged results: $applied applied"
                    else "Posted with issues: applied=$applied errors=$errors"
                )
                onDone?.invoke(ok, msg)
            } catch (e: Exception) {
                val raw = e.message ?: e.javaClass.simpleName
                val msg = when {
                    raw.contains("HTTP 404") ->
                        "Work PC server has no /api/batch/results (HTTP 404).\n" +
                            "Update the work PC server code and restart it, then tap Post again.\n" +
                            "The results zip is cached on the phone."
                    raw.contains("HTTP 401") ->
                        "Work PC rejected the token (HTTP 401). Check Pipeline token in Settings."
                    raw.contains("HTTP 422") ->
                        "Work PC rejected the results zip (HTTP 422): $raw"
                    else -> "Return failed: $raw"
                }
                AppLog.e("daily", "manual return failed: $raw")
                onStatus(msg)
                toast(app, msg.lineSequence().first().take(160))
                onDone?.invoke(false, msg)
            } finally {
                posting.set(false)
            }
        }, "batch-return-manual").apply {
            isDaemon = true
            start()
        }
    }

    private fun healMissing(
        app: Context,
        workBase: String,
        workToken: String,
        homeBase: String,
        homeToken: String
    ) {
        try {
            val failed = ServerClient.getJson(workBase, "/api/batch/returns/failed", workToken)
            val counts = failed.optJSONObject("counts") ?: return
            val missing = counts.optInt("failed", 0)
            if (missing <= 0) return
            AppLog.i("daily", "batch heal: work server reports $missing unreturned image(s)")
            val latest = findDoneBatch(homeBase, homeToken) ?: return
            val name = latest.optString("name")
            val resultsUrl = latest.optString("resultsUrl")
            if (name.isBlank()) return
            val response = fetchAndPost(app, workBase, workToken, homeBase, homeToken, name, resultsUrl)
            val applied = response.optInt("applied", 0)
            val errors = response.optInt("errors", 0)
            AppLog.i("daily", "batch heal: reposted $name applied=$applied errors=$errors")
            toast(app, "Healed batch return: $applied image(s) applied")
        } catch (e: Exception) {
            AppLog.e("daily", "batch heal check failed: ${e.message}")
        }
    }
}
