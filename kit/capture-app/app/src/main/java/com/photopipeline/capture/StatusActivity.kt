package com.photopipeline.capture

import android.app.Activity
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
    private val worker = Executors.newSingleThreadExecutor()

    private class FrameRow(
        val part: String,
        val title: String,
        val order: Int,
        val received: String,
        val stageStatus: String,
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

    private fun render(rows: List<FrameRow>) {
        list.removeAllViews()
        val pending = rows.count { !it.completed }
        status.text = when {
            rows.isEmpty() -> "No images yet."
            else -> "${rows.size} image(s) • $pending on incomplete items"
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

        val stageText = when (row.stageStatus) {
            "queued" -> "Queued for wash"
            "running" -> "Washing"
            "done" -> "Staged"
            "failed" -> "Stage failed"
            else -> "Waiting"
        }
        val extra = StringBuilder()
        if (row.decision.isNotBlank()) extra.append(" • ").append(row.decision)
        if (row.verdict.isNotBlank()) extra.append(" • ").append(row.verdict)

        val line = TextView(this)
        line.text = stageText + extra
        line.setTextColor(
            when (row.stageStatus) {
                "done" -> Color.rgb(150, 200, 255)
                "running" -> Color.rgb(150, 200, 255)
                "queued" -> Color.rgb(240, 190, 110)
                "failed" -> Color.rgb(255, 150, 150)
                else -> Color.rgb(180, 190, 205)
            }
        )
        line.textSize = 13f
        line.setPadding(0, dp(3), 0, 0)
        box.addView(line)

        return box
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()
}
