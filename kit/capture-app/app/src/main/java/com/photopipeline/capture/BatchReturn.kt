package com.photopipeline.capture

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.widget.Toast
import org.json.JSONObject
import java.io.File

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
        Thread({ run(app, workBase, workToken, homeBase, homeToken, name) }, "batch-return").apply {
            isDaemon = true
            start()
        }
    }

    /** Call on app start: resume a pending return, or heal one that was lost. */
    fun resumePending(context: Context) {
        val app = context.applicationContext
        val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val raw = prefs.getString(KEY_PENDING, "").orEmpty()
        if (raw.isNotBlank()) {
            try {
                val job = JSONObject(raw)
                Thread({
                    run(
                        app,
                        job.optString("workBase"),
                        job.optString("workToken"),
                        job.optString("homeBase"),
                        job.optString("homeToken"),
                        job.optString("name")
                    )
                }, "batch-return-resume").apply { isDaemon = true; start() }
                return
            } catch (_: Exception) {
                prefs.edit().remove(KEY_PENDING).apply()
            }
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

    private fun fetchAndPost(
        app: Context,
        workBase: String,
        workToken: String,
        homeBase: String,
        homeToken: String,
        name: String,
        resultsUrl: String
    ): JSONObject {
        val stem = name.removeSuffix(".zip")
        val url = resultsUrl.ifBlank { "/daily-batches/$stem/results.zip" }
        val zipFile = File(app.filesDir, "results-$stem.zip")
        val bytes = ServerClient.downloadFile(homeBase, url, homeToken, zipFile)
        AppLog.i("daily", "batch return: downloaded results $name (${bytes}B) from home")
        val response = ServerClient.uploadRawFile(
            base = workBase,
            path = "/api/batch/results",
            token = workToken,
            file = zipFile,
            filename = name,
            mime = "application/zip"
        )
        zipFile.delete()
        return response
    }

    private fun run(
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
            clearPending(app)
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
        onStatus: (String) -> Unit
    ) {
        val app = context.applicationContext
        Thread({
            try {
                onStatus("Looking for latest staged batch on home server...")
                val latest = findDoneBatch(homeBase, homeToken)
                if (latest == null) {
                    onStatus("No finished staged batch found on home server.")
                    return@Thread
                }
                val name = latest.optString("name")
                val resultsUrl = latest.optString("resultsUrl")
                onStatus("Posting $name to work server...")
                val response = fetchAndPost(app, workBase, workToken, homeBase, homeToken, name, resultsUrl)
                val applied = response.optInt("applied", 0)
                val skipped = response.optInt("skipped", 0)
                val errors = response.optInt("errors", 0)
                var msg = "Posted $name: applied=$applied skipped=$skipped errors=$errors"
                try {
                    val failed = ServerClient.getJson(workBase, "/api/batch/returns/failed", workToken)
                    val remaining = failed.optJSONObject("counts")?.optInt("failed", 0) ?: 0
                    msg += "\nStill failed on work server: $remaining"
                } catch (_: Exception) {
                }
                AppLog.i("daily", msg.replace("\n", " | "))
                onStatus(msg)
                toast(app, "Posted staged results: $applied applied")
            } catch (e: Exception) {
                AppLog.e("daily", "manual return failed: ${e.message}")
                onStatus("Return failed: ${e.message}")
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
