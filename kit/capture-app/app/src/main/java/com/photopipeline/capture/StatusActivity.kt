package com.photopipeline.capture

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.Executors

/** Lists every captured image across all items: incomplete first, newest on top. */
class StatusActivity : Activity() {

    private lateinit var prefs: android.content.SharedPreferences
    private lateinit var list: LinearLayout
    private lateinit var status: TextView
    private lateinit var queueStatus: TextView
    private val worker = Executors.newSingleThreadExecutor()

    private class FrameRow(
        val part: String,
        val title: String,
        val order: Int,
        val received: String,
        val stageStatus: String,
        val stageMode: String,
        val requestedMode: String,
        val fallback: Boolean,
        val stageError: String,
        val decision: String,
        val verdict: String,
        val completed: Boolean
    )

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences("capture", Context.MODE_PRIVATE)

        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Color.rgb(18, 21, 26))
        root.setPadding(dp(16), dp(18), dp(16), dp(12))

        val title = TextView(this)
        title.text = "Images"
        title.setTextColor(Color.rgb(235, 238, 245))
        title.textSize = 22f
        title.setTypeface(Typeface.DEFAULT_BOLD)
        root.addView(title)

        val subtitle = TextView(this)
        subtitle.text = "Every shot, incomplete items first, newest on top"
        subtitle.setTextColor(Color.rgb(140, 150, 165))
        subtitle.textSize = 12f
        subtitle.setPadding(0, dp(2), 0, dp(10))
        root.addView(subtitle)

        val refresh = Button(this)
        refresh.text = "Refresh"
        refresh.textSize = 14f
        refresh.setBackgroundColor(Color.rgb(36, 42, 54))
        refresh.setTextColor(Color.rgb(235, 238, 245))
        refresh.setOnClickListener { load() }
        root.addView(refresh, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(46)
        ).apply { setMargins(0, 0, 0, dp(10)) })

        status = TextView(this)
        status.setTextColor(Color.rgb(150, 160, 175))
        status.textSize = 12f
        status.setPadding(0, 0, 0, dp(8))
        root.addView(status)

        root.addView(buildQueueBox(), LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, 0, 0, dp(10)) })

        val scroll = ScrollView(this)
        list = LinearLayout(this)
        list.orientation = LinearLayout.VERTICAL
        scroll.addView(list, ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ))
        root.addView(scroll, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f
        ))
        setContentView(root)

        load()
    }

    override fun onDestroy() {
        worker.shutdownNow()
        super.onDestroy()
    }

    private fun load() {
        val server = (prefs.getString("server", DiagUploader.DEFAULT_SERVER)
            ?: DiagUploader.DEFAULT_SERVER).trim()
        val token = prefs.getString("token", "") ?: ""
        status.text = "Loading from $server ..."
        refreshQueueStatus()
        worker.execute {
            val outcome = try {
                val json = ServerClient.getJson(server, "/api/items", token)
                val items = json.optJSONArray("items") ?: JSONArray()
                val rows = ArrayList<FrameRow>()
                for (i in 0 until items.length()) {
                    val item = items.optJSONObject(i) ?: continue
                    val barcode = item.optString("barcode")
                    val part = item.optString("partNumber").ifBlank { barcode }
                    if (part.isBlank()) continue
                    val title = item.optString("title")
                    val completed = item.optBoolean("completed", false)
                    val frames = item.optJSONArray("frames") ?: JSONArray()
                    for (j in 0 until frames.length()) {
                        val frame = frames.optJSONObject(j) ?: continue
                        val stage = frame.optJSONObject("stage") ?: JSONObject()
                        rows.add(
                            FrameRow(
                                part = part,
                                title = title,
                                order = frame.optInt("order", j + 1),
                                received = frame.optString("received"),
                                stageStatus = stage.optString("status"),
                                stageMode = stage.optString("mode"),
                                requestedMode = stage.optString("requestedMode"),
                                fallback = stage.optBoolean("fallback", false),
                                stageError = stage.optString("error"),
                                decision = frame.optString("decision"),
                                verdict = frame.optString("verdict"),
                                completed = completed
                            )
                        )
                    }
                }
                rows.sortWith(
                    compareBy<FrameRow> { if (it.completed) 1 else 0 }
                        .thenBy { if (it.stageStatus == "done") 1 else 0 }
                        .thenByDescending { it.received }
                )
                Pair(true, rows)
            } catch (e: Exception) {
                AppLog.e("status", "load failed: ${e.message}")
                Pair(false, ArrayList<FrameRow>())
            }
            runOnUiThread {
                if (outcome.first) render(outcome.second)
                else status.text = "Could not reach $server. Check Server URL in Settings."
            }
        }
    }

    private fun buildQueueBox(): LinearLayout {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        val bg = android.graphics.drawable.GradientDrawable()
        bg.cornerRadius = dp(10).toFloat()
        bg.setColor(Color.rgb(24, 28, 36))
        box.background = bg
        box.setPadding(dp(12), dp(10), dp(12), dp(10))

        val head = TextView(this)
        head.text = "Phone upload queue"
        head.setTextColor(Color.rgb(235, 238, 245))
        head.textSize = 14f
        head.setTypeface(Typeface.DEFAULT_BOLD)
        box.addView(head)

        queueStatus = TextView(this)
        queueStatus.setTextColor(Color.rgb(180, 190, 205))
        queueStatus.textSize = 12f
        queueStatus.setPadding(0, dp(3), 0, dp(4))
        box.addView(queueStatus)

        val resend = Button(this)
        resend.text = "Resend with current settings"
        resend.textSize = 14f
        resend.setBackgroundColor(Color.rgb(44, 52, 66))
        resend.setTextColor(Color.rgb(235, 238, 245))
        resend.setOnClickListener { resendQueue() }
        box.addView(resend, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(46)
        ))

        val delete = Button(this)
        delete.text = "Delete queue (files too)"
        delete.textSize = 14f
        delete.setBackgroundColor(Color.rgb(58, 34, 40))
        delete.setTextColor(Color.rgb(240, 200, 205))
        delete.setOnClickListener { confirmDelete() }
        box.addView(delete, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(46)
        ).apply { setMargins(0, dp(6), 0, 0) })
        return box
    }

    private fun confirmDelete() {
        val count = UploadQueue.pendingCount(this)
        AlertDialog.Builder(this)
            .setTitle("Delete upload queue?")
            .setMessage("Remove $count photo(s) from the phone queue and delete their files. This cannot be undone.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Delete") { _, _ ->
                val removed = UploadQueue.deleteAll(this)
                refreshQueueStatus()
                status.text = "Deleted $removed photo(s) from the queue."
            }
            .show()
    }

    private fun refreshQueueStatus() {
        val server = (prefs.getString("server", DiagUploader.DEFAULT_SERVER)
            ?: DiagUploader.DEFAULT_SERVER).trim()
        val stage = (prefs.getString("stage_server", "") ?: "").trim()
        val count = UploadQueue.pendingCount(this)
        val target = if (stage.isNotBlank()) "stage $stage" else "no stage"
        queueStatus.text = if (count == 0) {
            "Nothing queued • target $server ($target)"
        } else {
            "$count photo(s) queued • resend sends to $server ($target)"
        }
    }

    private fun resendQueue() {
        val server = (prefs.getString("server", DiagUploader.DEFAULT_SERVER)
            ?: DiagUploader.DEFAULT_SERVER).trim()
        val token = prefs.getString("token", "") ?: ""
        val stageServer = (prefs.getString("stage_server", "") ?: "").trim()
        val stageToken = prefs.getString("stage_token", "") ?: ""
        val live = UploadQueue.hasLiveQueue()
        val count = UploadQueue.resendWithConfig(this, server, token, stageServer, stageToken)
        refreshQueueStatus()
        status.text = when {
            count == 0 -> "Nothing queued to resend."
            live -> "Re-queued $count photo(s) to $server."
            else -> "Re-pointed $count photo(s) to $server; they send when the camera screen opens."
        }
    }

    private fun render(rows: List<FrameRow>) {
        list.removeAllViews()
        val staged = rows.count { it.stageStatus.equals("done", true) }
        val running = rows.count { it.stageStatus.equals("running", true) }
        val queued = rows.count { it.stageStatus.isBlank() || it.stageStatus.equals("queued", true) }
        val failed = rows.count { it.stageStatus.equals("failed", true) || it.stageStatus.equals("error", true) }
        status.text = when {
            rows.isEmpty() -> "No images yet."
            else -> "${rows.size} image(s) • $staged staged • $running staging • $queued queued • $failed failed"
        }
        for (row in rows) {
            list.addView(rowView(row), LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, 0, 0, dp(8)) })
        }
    }

    private fun rowView(row: FrameRow): LinearLayout {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(dp(12), dp(10), dp(12), dp(10))
        val bg = android.graphics.drawable.GradientDrawable()
        bg.cornerRadius = dp(10).toFloat()
        bg.setColor(if (row.completed) Color.rgb(26, 30, 38) else Color.rgb(34, 30, 48))
        box.background = bg

        val head = TextView(this)
        val label = row.part + if (row.title.isNotBlank()) "  " + row.title else ""
        head.text = "#" + row.order + "  " + label + if (row.completed) "  ✓" else ""
        head.setTextColor(Color.rgb(240, 242, 248))
        head.textSize = 15f
        head.setTypeface(Typeface.DEFAULT_BOLD)
        box.addView(head)

        val st = row.stageStatus.lowercase()
        val mode = row.stageMode.ifBlank { "(null)" }
        val asked = if (row.requestedMode.isNotBlank() && row.requestedMode != row.stageMode) {
            " / asked ${row.requestedMode}"
        } else ""
        val stateText = when (st) {
            "done" -> "STAGED · mode $mode$asked" + (if (row.fallback) " (fallback)" else "")
            "running" -> "Staging now…"
            "queued" -> "Queued for stage"
            "error", "failed" -> "STAGE FAILED"
            "" -> "Not staged yet (null)"
            else -> st
        }
        val stateColor = when (st) {
            "done", "running" -> Color.rgb(150, 200, 255)
            "queued", "" -> Color.rgb(240, 190, 110)
            "error", "failed" -> Color.rgb(255, 150, 150)
            else -> Color.rgb(180, 190, 205)
        }
        val stateView = TextView(this)
        stateView.text = stateText
        stateView.setTextColor(stateColor)
        stateView.textSize = 13f
        stateView.setTypeface(Typeface.DEFAULT_BOLD)
        stateView.setPadding(0, dp(3), 0, 0)
        box.addView(stateView)

        if (row.stageError.isNotBlank()) {
            val errView = TextView(this)
            errView.text = row.stageError
            errView.setTextColor(Color.rgb(255, 150, 150))
            errView.textSize = 11f
            errView.setPadding(0, dp(2), 0, 0)
            box.addView(errView)
        }

        val meta = StringBuilder()
        if (row.verdict.isNotBlank()) meta.append("verdict ").append(row.verdict)
        if (row.decision.isNotBlank()) {
            if (meta.isNotEmpty()) meta.append(" · ")
            meta.append("decision ").append(row.decision)
        }
        if (row.received.isNotBlank()) {
            if (meta.isNotEmpty()) meta.append(" · ")
            meta.append(row.received)
        }
        if (meta.isNotEmpty()) {
            val metaView = TextView(this)
            metaView.text = meta.toString()
            metaView.setTextColor(Color.rgb(150, 160, 175))
            metaView.textSize = 11f
            metaView.setPadding(0, dp(2), 0, 0)
            box.addView(metaView)
        }

        return box
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()
}
