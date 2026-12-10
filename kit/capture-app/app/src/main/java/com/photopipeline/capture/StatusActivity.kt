package com.photopipeline.capture

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.Executors

/**
 * Live job board. Every part is a section; every photo is its own card, whether
 * it is still on the phone upload queue or already on the server being staged.
 * The board polls, so status updates itself. Each photo can be retried, or
 * cancelled/removed, and the whole phone queue can be cleared in one tap.
 */
class StatusActivity : Activity() {

    private lateinit var prefs: android.content.SharedPreferences
    private lateinit var list: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var summary: TextView
    private lateinit var queueLine: TextView
    private lateinit var errorLine: TextView
    private val worker = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    @Volatile
    private var loading = false
    @Volatile
    private var showOlder = false
    private var lastSignature = ""

    private data class Card(
        val key: String,
        val part: String,
        val title: String,
        val label: String,
        val statusText: String,
        val statusColor: Int,
        val error: String,
        val meta: String,
        val journey: String,
        val kind: String,      // "server" | "queue"
        val pending: Boolean,
        val order: Int = 0,
        val barcode: String = "",
        val frameId: String = "",
        val queueId: String = ""
    )

    private data class Board(
        val cards: List<Card>,
        val summary: String,
        val queueLine: String,
        val signature: String
    )

    private val poll = object : Runnable {
        override fun run() {
            load()
            main.postDelayed(this, POLL_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences("capture", Context.MODE_PRIVATE)

        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Color.rgb(18, 21, 26))
        root.setPadding(dp(16), dp(18), dp(16), dp(12))

        val title = TextView(this)
        title.text = "Jobs"
        title.setTextColor(Color.rgb(235, 238, 245))
        title.textSize = 22f
        title.setTypeface(Typeface.DEFAULT_BOLD)
        root.addView(title)

        val subtitle = TextView(this)
        subtitle.text = "Every photo on its own card, grouped by part. Live."
        subtitle.setTextColor(Color.rgb(140, 150, 165))
        subtitle.textSize = 12f
        subtitle.setPadding(0, dp(2), 0, dp(10))
        root.addView(subtitle)

        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        val refresh = smallButton("Refresh", Color.rgb(36, 42, 54), Color.rgb(235, 238, 245))
        refresh.setOnClickListener { load() }
        row.addView(refresh, LinearLayout.LayoutParams(0, dp(44), 1f).apply { marginEnd = dp(8) })
        val resend = smallButton("Resend", Color.rgb(44, 52, 66), Color.rgb(235, 238, 245))
        resend.setOnClickListener { resendQueue() }
        row.addView(resend, LinearLayout.LayoutParams(0, dp(44), 1f).apply { marginEnd = dp(8) })
        val older = smallButton("Show old", Color.rgb(36, 42, 54), Color.rgb(235, 238, 245))
        older.setOnClickListener {
            showOlder = !showOlder
            older.text = if (showOlder) "Recent only" else "Show old"
            lastSignature = ""
            load()
        }
        row.addView(older, LinearLayout.LayoutParams(0, dp(44), 1f))
        root.addView(row, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ))

        val clear = smallButton("Clear phone queue", Color.rgb(58, 34, 40), Color.rgb(240, 200, 205))
        clear.setOnClickListener { confirmClearQueue() }
        root.addView(clear, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(46)
        ).apply { setMargins(0, dp(8), 0, dp(10)) })

        summary = TextView(this)
        summary.setTextColor(Color.rgb(150, 160, 175))
        summary.textSize = 12f
        summary.setPadding(0, 0, 0, dp(4))
        root.addView(summary)

        queueLine = TextView(this)
        queueLine.setTextColor(Color.rgb(180, 190, 205))
        queueLine.textSize = 12f
        queueLine.setPadding(0, 0, 0, dp(6))
        root.addView(queueLine)

        errorLine = TextView(this)
        errorLine.setTextColor(Color.rgb(255, 160, 160))
        errorLine.textSize = 12f
        errorLine.setPadding(0, 0, 0, dp(8))
        root.addView(errorLine)

        scroll = ScrollView(this)
        list = LinearLayout(this)
        list.orientation = LinearLayout.VERTICAL
        scroll.addView(list, ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ))
        root.addView(scroll, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f
        ))
        setContentView(root)
    }

    override fun onResume() {
        super.onResume()
        main.post(poll)
    }

    override fun onPause() {
        main.removeCallbacks(poll)
        super.onPause()
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        worker.shutdownNow()
        super.onDestroy()
    }

    private fun load() {
        if (loading) return
        loading = true
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        worker.execute {
            val board = try {
                fetchBoard(server, token)
            } catch (e: Exception) {
                AppLog.e("status", "load failed: ${e.message}")
                null
            }
            runOnUiThread {
                loading = false
                if (board == null) {
                    errorLine.text = "Can't reach $server. Check Server URL in Settings."
                } else {
                    errorLine.text = ""
                    render(board)
                }
            }
        }
    }

    private fun fetchBoard(server: String, token: String): Board {
        val cards = ArrayList<Card>()
        val json = ServerClient.getJson(server, "/api/items", token)
        val items = json.optJSONArray("items") ?: JSONArray()
        val activeBarcode = json.optString("active")
        val nowMs = System.currentTimeMillis()
        val includeOlder = showOlder
        for (i in 0 until items.length()) {
            val item = items.optJSONObject(i) ?: continue
            val barcode = item.optString("barcode")
            val part = item.optString("partNumber").ifBlank { barcode }
            if (part.isBlank()) continue
            val isActive = barcode.isNotBlank() && barcode.equals(activeBarcode, true)
            if (!includeOlder && !isActive) {
                val updatedMs = parseIsoMs(item.optString("updated"))
                if (updatedMs > 0 && nowMs - updatedMs > RECENT_WINDOW_MS) continue
            }
            val title = item.optString("title")
            val frames = item.optJSONArray("frames") ?: JSONArray()
            for (j in 0 until frames.length()) {
                val frame = frames.optJSONObject(j) ?: continue
                val stage = frame.optJSONObject("stage") ?: JSONObject()
                val status = stage.optString("status").lowercase()
                val mode = stage.optString("mode")
                val requested = stage.optString("requestedMode")
                val fallback = stage.optBoolean("fallback", false)
                val order = frame.optInt("order", j + 1)
                val statusText = when (status) {
                    "done" -> "Staged" +
                        (if (mode.isNotBlank()) " · $mode" else "") +
                        (if (requested.isNotBlank() && requested != mode) " (asked $requested)" else "") +
                        (if (fallback) " · fallback" else "")
                    "running" -> "Staging now…"
                    "queued" -> "Waiting for the staging worker (queued)"
                    "error", "failed" -> "STAGE FAILED"
                    "" -> "Not staged yet"
                    else -> status
                }
                val statusColor = when (status) {
                    "done" -> Color.rgb(150, 220, 170)
                    "running" -> Color.rgb(150, 200, 255)
                    "queued", "" -> Color.rgb(240, 190, 110)
                    "error", "failed" -> Color.rgb(255, 150, 150)
                    else -> Color.rgb(180, 190, 205)
                }
                val step = when (status) {
                    "done" -> "staged"
                    "running" -> "staging now"
                    "queued", "" -> "uploaded · waiting to stage"
                    "error", "failed" -> "stage failed"
                    else -> status
                }
                val journey = "Captured ▸ Uploaded ▸ " + step
                val metaParts = ArrayList<String>()
                if (frame.optString("verdict").isNotBlank()) metaParts.add("verdict " + frame.optString("verdict"))
                if (frame.optString("decision").isNotBlank()) metaParts.add("decision " + frame.optString("decision"))
                if (frame.optString("received").isNotBlank()) metaParts.add(frame.optString("received"))
                val frameId = frame.optString("frameId")
                cards.add(
                    Card(
                        key = "srv|$barcode|$frameId",
                        part = part,
                        title = title,
                        label = "Photo $order",
                        statusText = statusText,
                        statusColor = statusColor,
                        error = stage.optString("error"),
                        meta = metaParts.joinToString(" · "),
                        journey = journey,
                        kind = "server",
                        pending = status != "done",
                        order = order,
                        barcode = barcode,
                        frameId = frameId
                    )
                )
            }
        }
        // Photos still on the phone (never uploaded, or failed) get their own cards.
        var queueIndex = 0
        for (item in UploadQueue.queueItems(this)) {
            queueIndex += 1
            val part = item.barcode.ifBlank { "(no part)" }
            val statusText = when {
                item.permanent -> "Upload FAILED — will not retry"
                item.attempts > 0 -> "Upload retrying (attempt ${item.attempts})"
                else -> "On phone — waiting to upload"
            }
            val statusColor = when {
                item.permanent -> Color.rgb(255, 150, 150)
                item.attempts > 0 -> Color.rgb(240, 190, 110)
                else -> Color.rgb(180, 190, 205)
            }
            val journey = "Captured ▸ On phone #" + queueIndex + " in upload queue ▸ " + when {
                item.permanent -> "failed"
                item.attempts > 0 -> "retrying"
                else -> "waiting to upload"
            }
            cards.add(
                Card(
                    key = "q|${item.id}",
                    part = part,
                    title = "",
                    label = "Queued photo · " + item.id.take(6),
                    statusText = statusText,
                    statusColor = statusColor,
                    error = item.lastError,
                    meta = if (item.attempts > 0) "${item.attempts} failed attempt(s)" else "",
                    journey = journey,
                    kind = "queue",
                    pending = true,
                    barcode = item.barcode,
                    queueId = item.id
                )
            )
        }

        val staged = cards.count { it.kind == "server" && !it.pending }
        val running = cards.count { it.kind == "server" && it.statusText.startsWith("Staging") }
        val queued = cards.count { it.kind == "server" && it.statusText.contains("queued", true) }
        val failed = cards.count { it.statusText.contains("FAILED", true) }
        val phone = cards.count { it.kind == "queue" }
        val summaryText = "${cards.size} photo(s) · $staged staged · $running staging · " +
            "$queued queued · $failed failed · $phone on phone"
        val queueText = if (phone == 0) {
            "Phone upload queue is empty."
        } else {
            "$phone photo(s) on the phone upload queue."
        }
        val signature = buildString {
            for (card in cards) {
                append(card.key).append('|').append(card.label).append('|')
                    .append(card.statusText).append('|').append(card.error).append('|')
                    .append(card.meta).append('|').append(card.journey).append('\n')
            }
            append(summaryText).append('\n').append(queueText)
        }
        return Board(cards, summaryText, queueText, signature)
    }

    private fun render(board: Board) {
        summary.text = board.summary
        queueLine.text = board.queueLine
        if (board.signature == lastSignature) return
        lastSignature = board.signature

        val y = scroll.scrollY
        list.removeAllViews()
        if (board.cards.isEmpty()) {
            val empty = TextView(this)
            empty.text = "No images captured and nothing queued."
            empty.setTextColor(Color.rgb(150, 160, 175))
            empty.textSize = 13f
            empty.setPadding(dp(2), dp(8), dp(2), dp(8))
            list.addView(empty)
            return
        }

        val groups = board.cards.groupBy { it.part }.toList().sortedWith(
            compareBy<Pair<String, List<Card>>> { if (it.second.any { c -> c.pending }) 0 else 1 }
                .thenBy { it.first.lowercase() }
        )
        for ((part, partCards) in groups) {
            addGroupHeader(part, partCards.firstOrNull { it.title.isNotBlank() }?.title ?: "")
            val ordered = partCards.sortedWith(
                compareBy<Card>({ if (it.kind == "server") 0 else 1 }, { it.order })
            )
            for (card in ordered) {
                list.addView(cardView(card), LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
                ).apply { setMargins(0, 0, 0, dp(8)) })
            }
        }
        scroll.post { scroll.scrollTo(0, y) }
    }

    private fun addGroupHeader(part: String, title: String) {
        val head = TextView(this)
        head.text = part + if (title.isNotBlank()) "  ·  $title" else ""
        head.setTextColor(Color.rgb(200, 210, 230))
        head.textSize = 16f
        head.setTypeface(Typeface.DEFAULT_BOLD)
        head.setPadding(dp(2), dp(8), dp(2), dp(4))
        list.addView(head)
    }

    private fun cardView(card: Card): LinearLayout {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(dp(12), dp(10), dp(12), dp(10))
        val bg = GradientDrawable()
        bg.cornerRadius = dp(10).toFloat()
        bg.setColor(if (card.statusText.startsWith("Staged")) Color.rgb(24, 34, 28) else Color.rgb(30, 33, 42))
        box.background = bg

        val head = TextView(this)
        head.text = card.label
        head.setTextColor(Color.rgb(240, 242, 248))
        head.textSize = 15f
        head.setTypeface(Typeface.DEFAULT_BOLD)
        box.addView(head)

        val stateView = TextView(this)
        stateView.text = card.statusText
        stateView.setTextColor(card.statusColor)
        stateView.textSize = 13f
        stateView.setTypeface(Typeface.DEFAULT_BOLD)
        stateView.setPadding(0, dp(3), 0, 0)
        box.addView(stateView)

        if (card.journey.isNotBlank()) {
            val journeyView = TextView(this)
            journeyView.text = card.journey
            journeyView.setTextColor(Color.rgb(120, 170, 210))
            journeyView.textSize = 11f
            journeyView.setPadding(0, dp(2), 0, 0)
            box.addView(journeyView)
        }

        if (card.error.isNotBlank()) {
            val errView = TextView(this)
            errView.text = card.error
            errView.setTextColor(Color.rgb(255, 150, 150))
            errView.textSize = 11f
            errView.setPadding(0, dp(2), 0, 0)
            box.addView(errView)
        }

        if (card.meta.isNotBlank()) {
            val metaView = TextView(this)
            metaView.text = card.meta
            metaView.setTextColor(Color.rgb(150, 160, 175))
            metaView.textSize = 11f
            metaView.setPadding(0, dp(2), 0, 0)
            box.addView(metaView)
        }

        val actions = LinearLayout(this)
        actions.orientation = LinearLayout.HORIZONTAL
        actions.setPadding(0, dp(8), 0, 0)
        if (card.kind == "server") {
            val restage = smallButton("Restage", Color.rgb(44, 52, 66), Color.rgb(235, 238, 245))
            restage.setOnClickListener { doRestage(card) }
            actions.addView(restage, LinearLayout.LayoutParams(0, dp(40), 1f).apply { marginEnd = dp(8) })
            val remove = smallButton("Remove", Color.rgb(58, 34, 40), Color.rgb(240, 200, 205))
            remove.setOnClickListener { confirmRemove(card) }
            actions.addView(remove, LinearLayout.LayoutParams(0, dp(40), 1f))
        } else {
            val retry = smallButton("Retry", Color.rgb(44, 62, 52), Color.rgb(200, 240, 210))
            retry.setOnClickListener {
                UploadQueue.retryQueued(this, card.queueId)
                lastSignature = ""
                load()
            }
            actions.addView(retry, LinearLayout.LayoutParams(0, dp(40), 1f).apply { marginEnd = dp(8) })
            val cancel = smallButton("Cancel", Color.rgb(58, 34, 40), Color.rgb(240, 200, 205))
            cancel.setOnClickListener {
                UploadQueue.cancelQueued(this, card.queueId)
                lastSignature = ""
                load()
            }
            actions.addView(cancel, LinearLayout.LayoutParams(0, dp(40), 1f))
        }
        box.addView(actions)
        return box
    }

    private fun confirmRemove(card: Card) {
        AlertDialog.Builder(this)
            .setTitle("Remove this photo?")
            .setMessage("Delete ${card.label.lowercase()} on ${card.part} from the server (source and staged files). Cannot be undone.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Remove") { _, _ -> doRemove(card) }
            .show()
    }

    private fun doRemove(card: Card) {
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        Toast.makeText(this@StatusActivity, "Removing…", Toast.LENGTH_SHORT).show()
        worker.execute {
            try {
                ServerClient.delete(
                    server,
                    "/api/stage/${enc(card.barcode)}/frames/${enc(card.frameId)}",
                    token
                )
                runOnUiThread { lastSignature = ""; load() }
            } catch (e: Exception) {
                runOnUiThread {
                    Toast.makeText(this@StatusActivity, "Remove failed: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun doRestage(card: Card) {
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        Toast.makeText(this@StatusActivity, "Restaging…", Toast.LENGTH_SHORT).show()
        worker.execute {
            try {
                ServerClient.postJson(
                    server,
                    "/api/items/${enc(card.barcode)}/frames/${enc(card.frameId)}/restage",
                    token,
                    JSONObject()
                )
                runOnUiThread { lastSignature = ""; load() }
            } catch (e: Exception) {
                runOnUiThread {
                    Toast.makeText(this@StatusActivity, "Restage failed: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun confirmClearQueue() {
        val count = UploadQueue.queueItems(this).size
        AlertDialog.Builder(this)
            .setTitle("Clear phone queue?")
            .setMessage("Delete $count photo(s) still on the phone (waiting and failed) and their files. Cannot be undone.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Clear") { _, _ ->
                val removed = UploadQueue.deleteAll(this)
                lastSignature = ""
                load()
                Toast.makeText(this@StatusActivity, "Cleared $removed photo(s).", Toast.LENGTH_SHORT).show()
            }
            .show()
    }

    private fun resendQueue() {
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        val stageServer = (prefs.getString("stage_server", "") ?: "").trim()
        val stageToken = prefs.getString("stage_token", "") ?: ""
        val count = UploadQueue.resendWithConfig(this, server, token, stageServer, stageToken)
        lastSignature = ""
        val text = if (count == 0) "Nothing queued to resend." else "Re-queued $count photo(s) to $server."
        Toast.makeText(this@StatusActivity, text, Toast.LENGTH_SHORT).show()
        load()
    }

    private fun smallButton(text: String, bgColor: Int, fg: Int): Button {
        val button = Button(this)
        button.text = text
        button.textSize = 13f
        button.setBackgroundColor(bgColor)
        button.setTextColor(fg)
        button.isAllCaps = false
        return button
    }

    private fun serverUrl(): String =
        (prefs.getString("server", DiagUploader.DEFAULT_SERVER) ?: DiagUploader.DEFAULT_SERVER).trim()

    private fun parseIsoMs(value: String): Long {
        if (value.isBlank()) return 0L
        return try {
            java.time.OffsetDateTime.parse(value).toInstant().toEpochMilli()
        } catch (e: Exception) {
            0L
        }
    }

    private fun enc(value: String): String = Uri.encode(value)

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        private const val POLL_MS = 2000L
        private const val RECENT_WINDOW_MS = 6L * 60 * 60 * 1000
    }
}
