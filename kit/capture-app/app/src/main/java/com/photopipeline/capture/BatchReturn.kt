package com.photopipeline.capture

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.widget.Toast
import org.json.JSONObject
import java.io.File

/**
 * Implicit return leg for batch staging: after the phone uploads a batch to the
 * home stage service, this waits for staging to finish, downloads the processed
 * images zip, and posts it back to the work server so the frames become staged
 * without any operator action.
 */
object BatchReturn {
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
        Thread({ run(app, workBase, workToken, homeBase, homeToken, name) }, "batch-return").apply {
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

    private fun run(
        app: Context,
        workBase: String,
        workToken: String,
        homeBase: String,
        homeToken: String,
        name: String
    ) {
        val stem = name.removeSuffix(".zip")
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
            if (resultsUrl.isBlank()) resultsUrl = "/daily-batches/$stem/results.zip"
            val zipFile = File(app.filesDir, "results-$stem.zip")
            val bytes = ServerClient.downloadFile(homeBase, resultsUrl, homeToken, zipFile)
            AppLog.i("daily", "batch return: downloaded results $name (${bytes}B) from home")
            val response = ServerClient.uploadRawFile(
                base = workBase,
                path = "/api/batch/results",
                token = workToken,
                file = zipFile,
                filename = name,
                mime = "application/zip"
            )
            val applied = response.optInt("applied", 0)
            val skipped = response.optInt("skipped", 0)
            val errors = response.optInt("errors", 0)
            AppLog.i(
                "daily",
                "batch return: work server ingested $name applied=$applied skipped=$skipped errors=$errors"
            )
            val suffix = if (errors > 0) ", $errors error(s)" else ""
            toast(app, "Batch staged & returned: $applied image(s) applied$suffix")
            zipFile.delete()
        } catch (e: Exception) {
            AppLog.e("daily", "batch return failed for $name: ${e.message}")
            toast(app, "Batch return failed: ${e.message}")
        }
    }
}
