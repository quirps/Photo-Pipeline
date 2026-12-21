package com.photopipeline.capture

import android.app.Activity
import android.app.AlertDialog
import android.app.Dialog
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors

/**
 * Pipeline status board. One image card per part (all of that part's photos
 * inside), newest part first. Tap a card to expand each photo's status. A card
 * turns green and shows COMPLETE when every photo in it has been staged.
 */
class StatusActivity : Activity() {

    private lateinit var prefs: android.content.SharedPreferences
    private lateinit var list: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var summary: TextView
    private lateinit var errorLine: TextView

    private val worker = Executors.newSingleThreadExecutor()
    private val imgWorker = Executors.newFixedThreadPool(3)
    private val main = Handler(Looper.getMainLooper())

    @Volatile private var loading = false
    @Volatile private var showOlder = false
    private var lastSignature = ""
    private var lastBoard: Board? = null
    private val expanded = HashSet<String>()
    private val thumbCache = HashMap<String, Bitmap>()

    private data class Photo(
        val key: String,
        val label: String,
        val kind: String,          // "server" | "queue"
        val statusText: String,
        val statusColor: Int,
        val journey: String,
        val error: String,
        val pending: Boolean,
        val previewUrl: String,
        val localFile: String,
        val barcode: String,
        val frameId: String,
        val queueId: String,
        val order: Int,
        val receivedMs: Long
    )

    private data class PartCard(
        val key: String,
        val part: String,
        val title: String,
        val complete: Boolean,
        val latestMs: Long,
        val photos: List<Photo>
    )

    private data class Board(val parts: List<PartCard>, val summary: String)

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
        root.setPadding(dp(14), dp(16), dp(14), dp(10))

        val title = TextView(this)
        title.text = "Pipeline status"
        title.setTextColor(Color.rgb(235, 238, 245))
        title.textSize = 22f
        title.setTypeface(Typeface.DEFAULT_BOLD)
        root.addView(title)

        val subtitle = TextView(this)
        subtitle.text = "Newest part first · tap a part to see each photo"
        subtitle.setTextColor(Color.rgb(140, 150, 165))
        subtitle.textSize = 12f
        subtitle.setPadding(0, dp(2), 0, dp(10))
        root.addView(subtitle)

        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        val refresh = smallButton("Refresh", Color.rgb(36, 42, 54), Color.rgb(235, 238, 245))
        refresh.setOnClickListener { lastSignature = ""; load() }
        row.addView(refresh, LinearLayout.LayoutParams(0, dp(42), 1f).apply { marginEnd = dp(8) })
        val older = smallButton("Show old", Color.rgb(36, 42, 54), Color.rgb(235, 238, 245))
        older.setOnClickListener {
            showOlder = !showOlder
            older.text = if (showOlder) "Recent only" else "Show old"
            lastSignature = ""
            load()
        }
        row.addView(older, LinearLayout.LayoutParams(0, dp(42), 1f))
        root.addView(row, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ))

        val clear = smallButton("Clear phone queue", Color.rgb(58, 34, 40), Color.rgb(240, 200, 205))
        clear.setOnClickListener { confirmClearQueue() }
        root.addView(clear, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(44)
        ).apply { setMargins(0, dp(8), 0, dp(8)) })

        summary = TextView(this)
        summary.setTextColor(Color.rgb(170, 180, 195))
        summary.textSize = 12f
        summary.setPadding(0, 0, 0, dp(6))
        root.addView(summary)

        errorLine = TextView(this)
        errorLine.setTextColor(Color.rgb(255, 160, 160))
        errorLine.textSize = 12f
        errorLine.setPadding(0, 0, 0, dp(6))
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
        imgWorker.shutdownNow()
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
        val json = ServerClient.getJson(server, "/api/items", token)
        val items = json.optJSONArray("items") ?: JSONArray()
        val activeBarcode = json.optString("active")
        val nowMs = System.currentTimeMillis()
        val includeOlder = showOlder

        val groups = HashMap<String, MutableList<Photo>>()
        val meta = HashMap<String, Pair<String, String>>() // key -> (part, title)
        val latest = HashMap<String, Long>()

        fun bucket(key: String, part: String, title: String): MutableList<Photo> {
            if (!meta.containsKey(key)) meta[key] = part to title
            return groups.getOrPut(key) { ArrayList() }
        }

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
            val key = part.lowercase()
            // Order by when the part was SCANNED (item.created), not by when a
            // photo happened to finish uploading. Otherwise a freshly scanned
            // part with no photos yet falls to the bottom while hours-old parts
            // stay on top.
            val scanMs = parseIsoMs(item.optString("created")).takeIf { it > 0 }
                ?: parseIsoMs(item.optString("updated"))
            val photos = bucket(key, part, title)
            val frames = item.optJSONArray("frames") ?: JSONArray()
            for (j in 0 until frames.length()) {
                val frame = frames.optJSONObject(j) ?: continue
                val stage = frame.optJSONObject("stage") ?: JSONObject()
                val status = stage.optString("status").lowercase()
                val mode = stage.optString("mode")
                val requested = stage.optString("requestedMode")
                val fallback = stage.optBoolean("fallback", false)
                val order = frame.optInt("order", j + 1)
                val stageId = stage.optString("id")
                val receivedMs = parseIsoMs(frame.optString("received"))
                val statusText = when (status) {
                    "done" -> "Staged" +
                        (if (mode.isNotBlank()) " · $mode" else "") +
                        (if (requested.isNotBlank() && requested != mode) " (asked $requested)" else "") +
                        (if (fallback) " · fallback" else "")
                    "running" -> "Staging now…"
                    "queued" -> "Uploaded · waiting to stage"
                    "error", "failed" -> "Stage failed"
                    "" -> "Not staged yet"
                    else -> status
                }
                val statusColor = when (status) {
                    "done" -> Color.rgb(120, 220, 150)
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
                val metaParts = ArrayList<String>()
                if (frame.optString("verdict").isNotBlank()) metaParts.add("verdict " + frame.optString("verdict"))
                if (frame.optString("decision").isNotBlank()) metaParts.add("decision " + frame.optString("decision"))
                photos.add(
                    Photo(
                        key = "srv|$barcode|${frame.optString("frameId")}",
                        label = "Photo $order",
                        kind = "server",
                        statusText = statusText,
                        statusColor = statusColor,
                        journey = "Captured ▸ Uploaded ▸ $step",
                        error = stage.optString("error"),
                        pending = status != "done",
                        previewUrl = if (stageId.isNotBlank()) "/cleanup/$stageId/cleaned-preview.jpg" else "",
                        localFile = "",
                        barcode = barcode,
                        frameId = frame.optString("frameId"),
                        queueId = "",
                        order = order,
                        receivedMs = receivedMs
                    )
                )
                latest[key] = maxOf(latest[key] ?: 0L, scanMs)
            }
        }

        // Photos still on the phone (waiting or failed) join their part's card.
        var queueIndex = 0
        for (item in UploadQueue.queueItems(this)) {
            queueIndex += 1
            val part = item.barcode.ifBlank { "(no part)" }
            val key = part.lowercase()
            val photos = bucket(key, part, "")
            val statusText = when {
                item.permanent -> "Upload failed — will not retry"
                item.attempts > 0 -> "Upload retrying (attempt ${item.attempts})"
                else -> "On phone — waiting to upload"
            }
            val statusColor = when {
                item.permanent -> Color.rgb(255, 150, 150)
                item.attempts > 0 -> Color.rgb(240, 190, 110)
                else -> Color.rgb(180, 190, 205)
            }
            val file = File(filesDir, "upload-queue/${item.id}.jpg")
            val qMs = item.createdMs
            photos.add(
                Photo(
                    key = "q|${item.id}",
                    label = "Queued photo",
                    kind = "queue",
                    statusText = statusText,
                    statusColor = statusColor,
                    journey = "Captured ▸ On phone #$queueIndex in upload queue ▸ " + when {
                        item.permanent -> "failed"
                        item.attempts > 0 -> "retrying"
                        else -> "waiting to upload"
                    },
                    error = item.lastError,
                    pending = true,
                    previewUrl = "",
                    localFile = if (file.isFile) file.absolutePath else "",
                    barcode = item.barcode,
                    frameId = "",
                    queueId = item.id,
                    order = 0,
                    receivedMs = qMs
                )
            )
            // Use the photo's capture time, never "now": pinning every queued
            // photo to the current time kept old stuck uploads glued to the top.
            if (qMs > 0L) latest[key] = maxOf(latest[key] ?: 0L, qMs)
        }

        val parts = meta.keys.map { key ->
            val photos = (groups[key] ?: ArrayList()).sortedWith(
                compareBy<Photo>({ if (it.kind == "server") 0 else 1 }, { it.order })
            )
            val pair = meta[key] ?: (key to "")
            val complete = photos.isNotEmpty() && photos.all { it.kind == "server" && !it.pending }
            PartCard(
                key = key,
                part = pair.first,
                title = pair.second,
                complete = complete,
                latestMs = latest[key] ?: 0L,
                photos = photos
            )
        }.sortedByDescending { it.latestMs }

        val totalPhotos = parts.map { it.photos.size }.sum()
        val completeParts = parts.count { it.complete }
        val staged = parts.map { part -> part.photos.count { it.kind == "server" && !it.pending } }.sum()
        val phone = parts.map { part -> part.photos.count { it.kind == "queue" } }.sum()
        val summaryText = "${parts.size} part(s) · $completeParts complete · " +
            "$staged staged · $phone on phone · $totalPhotos photo(s)"
        return Board(parts, summaryText)
    }

    private fun render(board: Board) {
        lastBoard = board
        summary.text = board.summary
        val signature = buildString {
            append(showOlder).append('\n')
            for (part in board.parts) {
                append(part.key).append('|').append(part.complete).append('|')
                    .append(expanded.contains(part.key)).append('\n')
                for (photo in part.photos) {
                    append(photo.key).append('|').append(photo.statusText).append('|')
                        .append(photo.journey).append('|').append(photo.error)
                        .append('|').append(relTime(photo.receivedMs)).append('\n')
                }
            }
        }
        if (signature == lastSignature) return
        lastSignature = signature

        val y = scroll.scrollY
        list.removeAllViews()
        if (board.parts.isEmpty()) {
            val empty = TextView(this)
            empty.text = "Nothing in the pipeline yet."
            empty.setTextColor(Color.rgb(150, 160, 175))
            empty.textSize = 13f
            empty.setPadding(dp(2), dp(10), dp(2), dp(10))
            list.addView(empty)
            return
        }
        for (part in board.parts) {
            list.addView(partView(part), LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, 0, 0, dp(10)) })
        }
        scroll.post { scroll.scrollTo(0, y) }
    }

    private fun partView(part: PartCard): LinearLayout {
        val card = LinearLayout(this)
        card.orientation = LinearLayout.VERTICAL
        card.setPadding(dp(12), dp(10), dp(12), dp(12))
        val bg = GradientDrawable()
        bg.cornerRadius = dp(14).toFloat()
        if (part.complete) {
            bg.setColor(Color.rgb(18, 42, 27))
            bg.setStroke(dp(2), Color.rgb(70, 200, 120))
        } else {
            bg.setColor(Color.rgb(30, 33, 42))
            bg.setStroke(dp(1), Color.rgb(48, 54, 66))
        }
        card.background = bg

        val done = part.photos.count { it.kind == "server" && !it.pending }
        val header = LinearLayout(this)
        header.orientation = LinearLayout.HORIZONTAL
        header.gravity = Gravity.CENTER_VERTICAL

        val names = LinearLayout(this)
        names.orientation = LinearLayout.VERTICAL
        val name = TextView(this)
        name.setTextColor(Color.rgb(240, 242, 248))
        name.textSize = 18f
        name.setTypeface(Typeface.DEFAULT_BOLD)
        name.text = part.part
        names.addView(name)
        if (part.title.isNotBlank()) {
            val t = TextView(this)
            t.text = part.title
            t.setTextColor(Color.rgb(150, 160, 175))
            t.textSize = 12f
            names.addView(t)
        }
        header.addView(names, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))

        val badge = TextView(this)
        badge.textSize = 13f
        badge.setTypeface(Typeface.DEFAULT_BOLD)
        if (part.complete) {
            badge.text = "✓ COMPLETE"
            badge.setTextColor(Color.rgb(120, 240, 160))
        } else {
            badge.text = "$done/${part.photos.size}"
            badge.setTextColor(Color.rgb(200, 210, 225))
        }
        header.addView(badge)

        val chevron = TextView(this)
        chevron.text = if (expanded.contains(part.key)) "▾" else "▸"
        chevron.setTextColor(Color.rgb(160, 170, 185))
        chevron.textSize = 18f
        chevron.setPadding(dp(8), 0, 0, 0)
        header.addView(chevron)

        header.setOnClickListener { toggleExpand(part.key) }
        card.addView(header)

        if (part.photos.isNotEmpty()) {
            val stripScroll = HorizontalScrollView(this)
            stripScroll.isHorizontalScrollBarEnabled = false
            stripScroll.isFillViewport = false
            val strip = LinearLayout(this)
            strip.orientation = LinearLayout.HORIZONTAL
            for (photo in part.photos) {
                strip.addView(thumbnailView(photo), LinearLayout.LayoutParams(dp(92), dp(92)).apply {
                    marginEnd = dp(6)
                })
            }
            stripScroll.addView(strip)
            card.addView(stripScroll, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(98)
            ).apply { setMargins(0, dp(8), 0, 0) })
        }

        if (expanded.contains(part.key)) {
            for (photo in part.photos) {
                card.addView(photoRow(photo), LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
                ).apply { setMargins(0, dp(8), 0, 0) })
            }
        }
        return card
    }

    private fun thumbnailView(photo: Photo): LinearLayout {
        val holder = LinearLayout(this)
        holder.orientation = LinearLayout.VERTICAL
        val bg = GradientDrawable()
        bg.cornerRadius = dp(9).toFloat()
        bg.setColor(Color.rgb(20, 22, 28))
        bg.setStroke(dp(2), photo.statusColor)
        holder.background = bg
        holder.setPadding(dp(2), dp(2), dp(2), dp(2))
        val image = ImageView(this)
        image.scaleType = ImageView.ScaleType.CENTER_CROP
        image.setBackgroundColor(Color.rgb(40, 44, 52))
        holder.addView(image, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))
        loadThumb(photo, image)
        holder.isClickable = true
        holder.contentDescription = "Open ${photo.label}"
        holder.setOnClickListener { showPhotoViewer(photo) }
        return holder
    }

    /** Full-screen viewer for a status image; tap anywhere to close. */
    private fun showPhotoViewer(photo: Photo) {
        val dialog = Dialog(this, android.R.style.Theme_Black_NoTitleBar_Fullscreen)
        val rootView = FrameLayout(this)
        rootView.setBackgroundColor(Color.rgb(6, 8, 12))

        val image = ImageView(this)
        image.scaleType = ImageView.ScaleType.FIT_CENTER
        rootView.addView(image, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))

        val caption = TextView(this)
        caption.setTextColor(Color.rgb(235, 238, 245))
        caption.textSize = 13f
        caption.setPadding(dp(14), dp(14), dp(14), dp(6))
        caption.text = "${photo.barcode}  ${photo.label}  ${photo.statusText}"
        rootView.addView(caption, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.TOP
        ))

        val hint = TextView(this)
        hint.setTextColor(Color.rgb(150, 160, 175))
        hint.textSize = 12f
        hint.gravity = Gravity.CENTER
        hint.setPadding(0, dp(8), 0, dp(16))
        hint.text = "Tap to close"
        rootView.addView(hint, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM
        ))

        val loading = TextView(this)
        loading.setTextColor(Color.rgb(180, 190, 205))
        loading.textSize = 13f
        loading.gravity = Gravity.CENTER
        loading.text = "Loading image..."
        rootView.addView(loading, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER
        ))

        rootView.setOnClickListener { dialog.dismiss() }
        dialog.setContentView(rootView)
        dialog.show()

        if (photo.previewUrl.isBlank() && photo.localFile.isBlank()) {
            loading.text = "No image available for this photo."
            return
        }
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        imgWorker.execute {
            val bitmap = try {
                if (photo.previewUrl.isNotBlank()) {
                    decodeBytes(ServerClient.getBytes(server, photo.previewUrl, token), VIEW_PX)
                } else {
                    decodeFile(photo.localFile, VIEW_PX)
                }
            } catch (e: Exception) {
                null
            }
            runOnUiThread {
                if (!dialog.isShowing) return@runOnUiThread
                if (bitmap != null) {
                    loading.visibility = android.view.View.GONE
                    image.setImageBitmap(bitmap)
                } else {
                    loading.text = "Could not load image.\nCheck Server URL / connection."
                }
            }
        }
    }

    private fun loadThumb(photo: Photo, target: ImageView, px: Int = THUMB_PX) {
        val cacheKey = if (photo.previewUrl.isNotBlank()) photo.previewUrl else photo.localFile
        if (cacheKey.isBlank()) return
        val memoKey = "$px|$cacheKey"
        val cached = synchronized(thumbCache) { thumbCache[memoKey] }
        if (cached != null) {
            target.setImageBitmap(cached)
            return
        }
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        imgWorker.execute {
            val bitmap = try {
                if (photo.previewUrl.isNotBlank()) {
                    decodeBytes(ServerClient.getBytes(server, photo.previewUrl, token), px)
                } else {
                    decodeFile(photo.localFile, px)
                }
            } catch (e: Exception) {
                null
            }
            if (bitmap != null) {
                synchronized(thumbCache) {
                    if (thumbCache.size > 160) thumbCache.clear()
                    thumbCache[memoKey] = bitmap
                }
                runOnUiThread { target.setImageBitmap(bitmap) }
            }
        }
    }

    private fun decodeBytes(bytes: ByteArray, px: Int): Bitmap? {
        if (bytes.isEmpty()) return null
        val bounds = BitmapFactory.Options()
        bounds.inJustDecodeBounds = true
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        val opts = BitmapFactory.Options()
        opts.inSampleSize = sampleSize(bounds.outWidth, bounds.outHeight, px)
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
    }

    private fun decodeFile(path: String, px: Int): Bitmap? {
        if (path.isBlank()) return null
        val bounds = BitmapFactory.Options()
        bounds.inJustDecodeBounds = true
        BitmapFactory.decodeFile(path, bounds)
        val opts = BitmapFactory.Options()
        opts.inSampleSize = sampleSize(bounds.outWidth, bounds.outHeight, px)
        return BitmapFactory.decodeFile(path, opts)
    }

    private fun sampleSize(width: Int, height: Int, px: Int): Int {
        if (width <= 0 || height <= 0) return 1
        var sample = 1
        while (width / sample > px * 2 || height / sample > px * 2) sample *= 2
        return sample
    }

    private fun photoRow(photo: Photo): LinearLayout {
        val row = LinearLayout(this)
        row.orientation = LinearLayout.VERTICAL
        row.setPadding(dp(10), dp(8), dp(10), dp(8))
        val bg = GradientDrawable()
        bg.cornerRadius = dp(10).toFloat()
        bg.setColor(Color.rgb(24, 27, 34))
        bg.setStroke(dp(1), Color.rgb(44, 50, 60))
        row.background = bg

        val head = TextView(this)
        head.text = photo.label
        head.setTextColor(Color.rgb(235, 238, 245))
        head.textSize = 14f
        head.setTypeface(Typeface.DEFAULT_BOLD)
        row.addView(head)

        if (photo.previewUrl.isNotBlank() || photo.localFile.isNotBlank()) {
            val preview = ImageView(this)
            preview.scaleType = ImageView.ScaleType.FIT_CENTER
            preview.setBackgroundColor(Color.rgb(18, 20, 26))
            preview.isClickable = true
            preview.contentDescription = "Open ${photo.label}"
            preview.setOnClickListener { showPhotoViewer(photo) }
            row.addView(preview, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(150)
            ).apply { setMargins(0, dp(8), 0, dp(4)) })
            loadThumb(photo, preview, ROW_PX)
        }

        val status = TextView(this)
        status.text = photo.statusText
        status.setTextColor(photo.statusColor)
        status.textSize = 13f
        status.setTypeface(Typeface.DEFAULT_BOLD)
        status.setPadding(0, dp(2), 0, 0)
        row.addView(status)

        val journey = TextView(this)
        journey.text = photo.journey
        journey.setTextColor(Color.rgb(120, 170, 210))
        journey.textSize = 11f
        journey.setPadding(0, dp(2), 0, 0)
        row.addView(journey)

        if (photo.receivedMs > 0L) {
            val snapped = TextView(this)
            snapped.text = "snapped " + relTime(photo.receivedMs)
            snapped.setTextColor(Color.rgb(150, 160, 175))
            snapped.textSize = 11f
            snapped.setPadding(0, dp(2), 0, 0)
            row.addView(snapped)
        }

        if (photo.error.isNotBlank()) {
            val err = TextView(this)
            err.text = photo.error
            err.setTextColor(Color.rgb(255, 150, 150))
            err.textSize = 11f
            err.setPadding(0, dp(2), 0, 0)
            row.addView(err)
        }

        val actions = LinearLayout(this)
        actions.orientation = LinearLayout.HORIZONTAL
        actions.setPadding(0, dp(6), 0, 0)
        if (photo.kind == "server") {
            val restage = smallButton("Restage", Color.rgb(44, 52, 66), Color.rgb(235, 238, 245))
            restage.setOnClickListener { doRestage(photo) }
            actions.addView(restage, LinearLayout.LayoutParams(0, dp(38), 1f).apply { marginEnd = dp(8) })
            val remove = smallButton("Remove", Color.rgb(58, 34, 40), Color.rgb(240, 200, 205))
            remove.setOnClickListener { confirmRemove(photo) }
            actions.addView(remove, LinearLayout.LayoutParams(0, dp(38), 1f))
        } else {
            val retry = smallButton("Retry", Color.rgb(44, 62, 52), Color.rgb(200, 240, 210))
            retry.setOnClickListener {
                UploadQueue.retryQueued(this, photo.queueId)
                lastSignature = ""
                load()
            }
            actions.addView(retry, LinearLayout.LayoutParams(0, dp(38), 1f).apply { marginEnd = dp(8) })
            val cancel = smallButton("Cancel", Color.rgb(58, 34, 40), Color.rgb(240, 200, 205))
            cancel.setOnClickListener {
                UploadQueue.cancelQueued(this, photo.queueId)
                lastSignature = ""
                load()
            }
            actions.addView(cancel, LinearLayout.LayoutParams(0, dp(38), 1f))
        }
        row.addView(actions)
        return row
    }

    private fun toggleExpand(key: String) {
        if (expanded.contains(key)) expanded.remove(key) else expanded.add(key)
        lastSignature = ""
        lastBoard?.let { render(it) }
    }

    private fun confirmRemove(photo: Photo) {
        AlertDialog.Builder(this)
            .setTitle("Remove this photo?")
            .setMessage("Delete ${photo.label.lowercase()} on ${photo.barcode} from the server (source and staged files). Cannot be undone.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Remove") { _, _ -> doRemove(photo) }
            .show()
    }

    private fun doRemove(photo: Photo) {
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        Toast.makeText(this@StatusActivity, "Removing…", Toast.LENGTH_SHORT).show()
        worker.execute {
            try {
                ServerClient.delete(server, "/api/stage/${enc(photo.barcode)}/frames/${enc(photo.frameId)}", token)
                runOnUiThread { lastSignature = ""; load() }
            } catch (e: Exception) {
                runOnUiThread {
                    Toast.makeText(this@StatusActivity, "Remove failed: ${e.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun doRestage(photo: Photo) {
        val server = serverUrl()
        val token = prefs.getString("token", "") ?: ""
        Toast.makeText(this@StatusActivity, "Restaging…", Toast.LENGTH_SHORT).show()
        worker.execute {
            try {
                ServerClient.postJson(
                    server,
                    "/api/items/${enc(photo.barcode)}/frames/${enc(photo.frameId)}/restage",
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

    /** Short relative time ("3m ago") from a snap timestamp in ms. */
    private fun relTime(ms: Long): String {
        if (ms <= 0L) return ""
        val diff = System.currentTimeMillis() - ms
        if (diff < 0L) return "just now"
        val s = diff / 1000L
        if (s < 10L) return "just now"
        if (s < 60L) return "${s}s ago"
        val m = s / 60L
        if (m < 60L) return "${m}m ago"
        val h = m / 60L
        if (h < 24L) return "${h}h ago"
        return "${h / 24L}d ago"
    }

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
        private const val THUMB_PX = 220
        private const val ROW_PX = 640
        private const val VIEW_PX = 1600
    }
}
