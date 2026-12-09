package com.photopipeline.capture

import android.app.Activity
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.Executors

/** Lists every imaged item: incomplete first, with its current stage status. */
class StatusActivity : Activity() {

    private lateinit var prefs: android.content.SharedPreferences
    private lateinit var list: LinearLayout
    private lateinit var status: TextView
    private val worker = Executors.newSingleThreadExecutor()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences("capture", Context.MODE_PRIVATE)

        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Color.rgb(18, 21, 26))
        root.setPadding(dp(16), dp(18), dp(16), dp(12))

        val title = TextView(this)
        title.text = "Items imaged"
        title.setTextColor(Color.rgb(235, 238, 245))
        title.textSize = 22f
        title.setTypeface(Typeface.DEFAULT_BOLD)
        root.addView(title)

        val subtitle = TextView(this)
        subtitle.text = "Incomplete first, newest on top"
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
            val result = try {
                val json = ServerClient.getJson(server, "/api/items", token)
                val items = json.optJSONArray("items") ?: JSONArray()
                val active = json.optString("active")
                val rows = ArrayList<JSONObject>()
                for (i in 0 until items.length()) {
                    val item = items.optJSONObject(i) ?: continue
                    if (item.optString("barcode").isBlank() && item.optString("partNumber").isBlank()) continue
                    rows.add(item)
                }
                rows.sortWith(
                    compareBy<JSONObject> { if (it.optBoolean("completed", false)) 1 else 0 }
                        .thenByDescending { it.optString("updated") }
                )
                Pair(true, Pair(rows, active))
            } catch (e: Exception) {
                AppLog.e("status", "load failed: ${e.message}")
                Pair(false, Pair(ArrayList<JSONObject>(), ""))
            }
            runOnUiThread {
                if (result.first) render(result.second.first, result.second.second)
                else status.text = "Could not reach $server. Check Server URL in Settings."
            }
        }
    }

    private fun render(rows: List<JSONObject>, active: String) {
        list.removeAllViews()
        status.text = when {
            rows.isEmpty() -> "No items yet."
            else -> "${rows.size} item(s)"
        }
        for (item in rows) {
            list.addView(row(item, active), LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, 0, 0, dp(8)) })
        }
    }

    private fun row(item: JSONObject, active: String): LinearLayout {
        val completed = item.optBoolean("completed", false)
        val barcode = item.optString("barcode")
        val part = item.optString("partNumber").ifBlank { barcode }
        val title = item.optString("title")
        val isActive = active.isNotBlank() && active == barcode

        val frames = item.optJSONArray("frames") ?: JSONArray()
        var done = 0
        var queued = 0
        var staging = 0
        for (i in 0 until frames.length()) {
            val st = frames.optJSONObject(i)?.optJSONObject("stage")?.optString("status") ?: ""
            when (st) {
                "done" -> done++
                "queued" -> queued++
                "running" -> staging++
            }
        }
        val need = item.optJSONObject("photoTarget")?.optInt("need", 0) ?: 0
        val state = when {
            completed -> "Completed"
            queued > 0 -> "Queued for wash"
            staging > 0 -> "Washing"
            frames.length() > 0 && done == frames.length() -> "Staged, not completed"
            else -> "In progress"
        }

        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(dp(12), dp(10), dp(12), dp(10))
        val bg = android.graphics.drawable.GradientDrawable()
        bg.cornerRadius = dp(10).toFloat()
        bg.setColor(if (completed) Color.rgb(26, 30, 38) else Color.rgb(34, 30, 48))
        if (isActive) bg.setStroke(dp(2), Color.rgb(150, 120, 240))
        box.background = bg

        val head = TextView(this)
        head.text = (if (isActive) "● " else "") + part + if (title.isNotBlank()) "  $title" else ""
        head.setTextColor(Color.rgb(240, 242, 248))
        head.textSize = 16f
        head.setTypeface(Typeface.DEFAULT_BOLD)
        box.addView(head)

        val line = TextView(this)
        val detail = StringBuilder()
        detail.append(state)
        detail.append("  •  ").append(frames.length()).append(" shot")
        if (frames.length() != 1) detail.append("s")
        detail.append("  •  ").append(done).append(" staged")
        if (!completed && need > 0) detail.append("  •  needs ").append(need).append(" more")
        if (queued > 0) detail.append("  •  ").append(queued).append(" queued")
        line.text = detail.toString()
        line.setTextColor(
            when {
                completed -> Color.rgb(140, 160, 150)
                queued > 0 -> Color.rgb(240, 190, 110)
                staging > 0 -> Color.rgb(150, 200, 255)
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
