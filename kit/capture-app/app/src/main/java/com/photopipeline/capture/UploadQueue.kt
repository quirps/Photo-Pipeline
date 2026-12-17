package com.photopipeline.capture

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.Collections
import java.util.UUID
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import kotlin.math.min

/**
 * File-backed upload queue. JPEGs stay on disk until the server accepts them,
 * so an app kill or Wi-Fi drop does not lose frames. Two uploads run at once.
 */
class UploadQueue(context: Context, private val listener: Listener) {

    interface Listener {
        fun onQueueChanged(state: State)
        fun onUploaded(response: JSONObject, elapsedMs: Long)
        fun onUploadFailed(message: String)
    }

    data class State(
        val queued: Int,
        val failed: Int,
        val sent: Int,
        val lastMs: Long,
        val lastServerMs: Long
    )

    /** One queued photo as shown in the Status screen. */
    data class Item(
        val id: String,
        val barcode: String,
        val attempts: Int,
        val lastError: String,
        val permanent: Boolean,
        val createdMs: Long
    )

    private data class Entry(
        val id: String,
        val file: String,
        val barcode: String,
        var server: String,
        var token: String,
        val context: String,
        var stageServer: String = "",
        var stageToken: String = "",
        var stageMode: String = "wash_heal",
        var transparent: Boolean = false,
        var directUpload: Boolean = false,
        var attempts: Int = 0,
        var lastError: String? = null,
        // Set when the server rejects the upload with a client error (4xx) that
        // retrying cannot fix (bad token, invalid barcode). The file is kept so
        // the photo is visible and recoverable, but it is not retried forever.
        var permanent: Boolean = false,
        // When the photo was captured/queued on the phone. Used to order the
        // Status list by scan time (newest first), not by upload activity.
        var createdMs: Long = 0L
    )

    private val dir = File(context.filesDir, "upload-queue").apply { mkdirs() }
    private val indexFile = File(context.filesDir, "upload-queue.json")
    private val lock = Any()
    private val entries = mutableListOf<Entry>()
    private val inFlight: MutableSet<String> = Collections.synchronizedSet(mutableSetOf())
    private val workers: ThreadPoolExecutor = Executors.newFixedThreadPool(1) as ThreadPoolExecutor
    private val retry: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor()
    private val main = Handler(Looper.getMainLooper())

    private var sent = 0
    private var lastMs = 0L
    private var lastServerMs = 0L
    private var closed = false

    init {
        load()
        active = this
    }

    fun resume() {
        val snapshot = synchronized(lock) { entries.toList() }
        snapshot.filter { !it.permanent }.forEach { schedule(it) }
        notifyChanged()
    }

    fun enqueue(
        jpeg: ByteArray,
        barcode: String,
        server: String,
        token: String,
        context: String,
        stageServer: String = "",
        stageToken: String = "",
        stageMode: String = "wash_heal",
        transparent: Boolean = false,
        directUpload: Boolean = false
    ) {
        if (closed) return
        val id = UUID.randomUUID().toString()
        val file = File(dir, "$id.jpg")
        try {
            file.writeBytes(jpeg)
        } catch (error: Exception) {
            main.post { listener.onUploadFailed("Could not save capture: ${error.message}") }
            return
        }
        val entry = Entry(
            id = id,
            file = file.name,
            barcode = barcode,
            server = server,
            token = token,
            context = context,
            stageServer = stageServer,
            stageToken = stageToken,
            stageMode = stageMode,
            transparent = transparent,
            directUpload = directUpload,
            createdMs = System.currentTimeMillis()
        )
        synchronized(lock) {
            entries.add(entry)
            persistLocked()
        }
        notifyChanged()
        schedule(entry)
    }

    fun clear() {
        synchronized(lock) {
            entries.clear()
            persistLocked()
        }
        dir.listFiles()?.forEach { it.delete() }
        notifyChanged()
    }

    /** Photos currently waiting or failed, for the Status screen. */
    fun snapshot(): List<Item> = synchronized(lock) {
        entries.map {
            Item(
                id = it.id,
                barcode = it.barcode,
                attempts = it.attempts,
                lastError = it.lastError ?: "",
                permanent = it.permanent,
                createdMs = it.createdMs
            )
        }
    }

    /** Drop one queued photo and its file. Returns true if it was present. */
    fun cancel(id: String): Boolean {
        val found = synchronized(lock) {
            val present = entries.any { it.id == id }
            if (present) {
                entries.removeAll { it.id == id }
                persistLocked()
            }
            present
        }
        File(dir, "$id.jpg").delete()
        if (found) notifyChanged()
        return found
    }

    /** Reset retry state for one photo and try it again immediately. */
    fun retry(id: String) {
        val entry = synchronized(lock) {
            entries.firstOrNull { it.id == id }?.also {
                it.attempts = 0
                it.lastError = null
                it.permanent = false
                persistLocked()
            }
        } ?: return
        schedule(entry)
        notifyChanged()
    }

    fun shutdown() {
        closed = true
        workers.shutdownNow()
        retry.shutdownNow()
        if (active === this) active = null
    }

    private fun schedule(entry: Entry) {
        if (closed) return
        if (entry.permanent) return
        if (!exists(entry.id)) return
        if (!inFlight.add(entry.id)) return
        workers.execute { attempt(entry) }
    }

    // A client error (bad token / invalid barcode / rejected prestaged) will
    // not fix itself by retrying; 408 and 429 stay transient.
    private fun isPermanent(error: Exception): Boolean {
        val text = error.message ?: return false
        val code = Regex("HTTP (\\d{3})").find(text)?.groupValues?.get(1)?.toIntOrNull() ?: return false
        return code == 400 || code == 401 || code == 403 || code == 404 || code == 409 || code == 422
    }

    /** Record a permanently failed upload on the server so it is not a mystery. */
    private fun logToServer(entry: Entry, message: String) {
        if (entry.server.isBlank()) return
        val attempts = entry.attempts
        try {
            retry.schedule({
                try {
                    ServerClient.postJson(
                        base = entry.server,
                        path = "/api/log",
                        token = entry.token,
                        body = JSONObject()
                            .put("stage", "capture")
                            .put("event", "upload-failed")
                            .put("level", "error")
                            .put("barcode", entry.barcode)
                            .put("uploadId", entry.id)
                            .put("attempts", attempts)
                            .put("error", message.take(400))
                    )
                } catch (_: Exception) {
                }
            }, 0, TimeUnit.SECONDS)
        } catch (_: Exception) {
        }
    }

    private fun attempt(entry: Entry) {
        val file = File(dir, entry.file)
        if (!exists(entry.id) || !file.isFile) {
            // The JPEG is gone; drop the phantom entry instead of leaving it
            // counted forever (A8).
            synchronized(lock) {
                entries.removeAll { it.id == entry.id }
                persistLocked()
            }
            inFlight.remove(entry.id)
            notifyChanged()
            return
        }
        val started = SystemClock.elapsedRealtime()
        try {
            val raw = file.readBytes()
            val label = entry.barcode.ifBlank { entry.id }
            // Resolve the stage host every attempt: blank/LAN values fall back
            // to the home Tailscale URL, so old queued entries (saved before the
            // default existed) still relay instead of uploading raw.
            val stageBase = DiagUploader.stageServer(entry.stageServer)
            var relayed = stageBase.isNotBlank() && !entry.directUpload
            var payload = raw
            var stageInfo = ""
            var stageError: String? = null
            if (entry.directUpload) {
                AppLog.i("stage", "$label: direct raw upload to work server (stage later)")
            } else if (!relayed) {
                // Blank "Stage server" URL (even with a token set) silently
                // produces a raw upload; log it so a stuck queue is explainable.
                AppLog.i("stage", "$label: not relayed (stage_server blank) -> raw upload")
            } else {
                val stageMode = if (entry.transparent) "heal" else entry.stageMode.ifBlank { "wash_heal" }
                try {
                    val staged = ServerClient.stage(
                        base = stageBase,
                        token = entry.stageToken,
                        jpeg = raw,
                        mode = stageMode,
                        transparent = entry.transparent,
                        requestId = entry.id
                    )
                    payload = staged.bytes
                    stageInfo = staged.info
                    AppLog.i("stage", "$label: staged ok (mode=$stageMode, ${staged.bytes.size}B)")
                } catch (error: Exception) {
                    // Stage service down/refused/timed out/bad token: the photo
                    // is NOT lost, but it degrades to a raw upload the work
                    // server leaves queued. Record WHY instead of swallowing it.
                    relayed = false
                    payload = raw
                    stageInfo = ""
                    stageError = error.message ?: error.javaClass.simpleName
                    AppLog.e(
                        "stage",
                        "$label: stage FAILED ($stageError) -> RAW fallback (queued on work server)"
                    )
                }
            }
            var response: JSONObject
            try {
                response = ServerClient.upload(
                    base = entry.server,
                    token = entry.token,
                    barcode = entry.barcode,
                    jpeg = payload,
                    context = entry.context,
                    fast = true,
                    prestaged = relayed,
                    original = if (relayed) raw else null,
                    stageinfo = stageInfo,
                    stageMode = entry.stageMode,
                    transparent = entry.transparent,
                    uploadId = entry.id
                )
            } catch (error: Exception) {
                // A rejected cleaned upload can still succeed as a raw upload
                // (e.g. the main server is fine but the staged payload is bad).
                // Do not fall back for auth errors (same token would fail too).
                val code = Regex("HTTP (\\d{3})").find(error.message ?: "")
                    ?.groupValues?.get(1)?.toIntOrNull()
                if (relayed && code != null && code != 401 && code != 403) {
                    AppLog.e(
                        "upload",
                        "$label: prestaged upload rejected (HTTP $code: ${error.message}) -> retrying as RAW"
                    )
                    relayed = false
                    stageInfo = ""
                    response = ServerClient.upload(
                        base = entry.server,
                        token = entry.token,
                        barcode = entry.barcode,
                        jpeg = raw,
                        context = entry.context,
                        fast = true,
                        prestaged = false,
                        original = null,
                        stageinfo = "",
                        stageMode = entry.stageMode,
                        transparent = entry.transparent,
                        uploadId = entry.id
                    )
                } else {
                    throw error
                }
            }
            val prestagedFlag = response.optBoolean("prestaged", relayed)
            val stageStatus = response.optString("stageStatus")
            if (relayed) {
                AppLog.i(
                    "upload",
                    "$label: prestaged upload ok (prestaged=$prestagedFlag, stageStatus=$stageStatus)"
                )
            } else {
                val why = when {
                    entry.directUpload -> "direct upload"
                    stageError != null -> "stage failed: $stageError"
                    else -> "stage_server blank"
                }
                AppLog.e(
                    "upload",
                    "$label: RAW upload ok (prestaged=$prestagedFlag, stageStatus=$stageStatus) - $why"
                )
            }
            file.delete()
            synchronized(lock) {
                entries.removeAll { it.id == entry.id }
                persistLocked()
            }
            val elapsed = SystemClock.elapsedRealtime() - started
            val serverMs = response.optJSONObject("timings")?.optDouble("totalMs", 0.0)?.toLong() ?: 0L
            main.post {
                sent += 1
                lastMs = elapsed
                lastServerMs = serverMs
                listener.onUploaded(response, elapsed)
                listener.onQueueChanged(state())
            }
        } catch (error: Exception) {
            val message = error.message ?: error.javaClass.simpleName
            val clientError = isPermanent(error)
            var permanent = false
            synchronized(lock) {
                entry.attempts += 1
                entry.lastError = message
                // Never delete a photo we failed to upload. After the retry
                // budget (or a client error retrying cannot fix) stop retrying
                // but keep it in the queue so the Status screen shows the exact
                // error; the operator can Retry or Cancel it by hand.
                if (clientError || entry.attempts >= MAX_ATTEMPTS) {
                    entry.permanent = true
                    permanent = true
                }
                persistLocked()
            }
            if (permanent) {
                AppLog.e("upload", "gave up on ${entry.barcode.ifBlank { entry.id }}: $message")
                logToServer(entry, message)
            }
            main.post {
                val text = when {
                    permanent && clientError -> "Upload stopped (will not retry): $message"
                    permanent -> "Upload failed ${entry.attempts}� � kept in Status to Retry/Remove: $message"
                    else -> "Upload retry ${entry.attempts}/$MAX_ATTEMPTS: $message"
                }
                listener.onUploadFailed(text)
                listener.onQueueChanged(state())
            }
            if (!permanent) {
                val delay = min(30L, 1L shl min(entry.attempts, 5))
                retry.schedule(
                    { schedule(entry) },
                    delay,
                    TimeUnit.SECONDS
                )
            }
        } finally {
            inFlight.remove(entry.id)
        }
    }

    private fun exists(id: String): Boolean = synchronized(lock) {
        entries.any { it.id == id }
    }

    private fun state(): State = synchronized(lock) {
        State(
            queued = entries.size,
            failed = entries.count { it.attempts > 0 },
            sent = sent,
            lastMs = lastMs,
            lastServerMs = lastServerMs
        )
    }

    fun queueState(): State = state()

    /**
     * Re-point every queued upload to the given settings, reset the retry
     * counters, and schedule them again. This is the fix for a stuck backlog
     * left pointing at an old stage/main port. Returns how many were re-queued.
     */
    fun rebaseAndResend(server: String, token: String, stageServer: String, stageToken: String): Int {
        if (closed) return 0
        val snapshot: List<Entry>
        synchronized(lock) {
            for (entry in entries) {
                entry.server = server
                entry.token = token
                entry.stageServer = stageServer
                entry.stageToken = stageToken
                entry.attempts = 0
                entry.lastError = null
                entry.permanent = false
            }
            persistLocked()
            snapshot = entries.toList()
        }
        // Stagger the resend so the PC stages one photo at a time instead of
        // getting a burst that loads several rembg sessions and runs it OOM.
        snapshot.forEachIndexed { index, entry ->
            val delay = index * RESEND_SPACING_SECONDS
            if (delay <= 0L) {
                schedule(entry)
            } else {
                retry.schedule({ schedule(entry) }, delay, TimeUnit.SECONDS)
            }
        }
        notifyChanged()
        return snapshot.size
    }

    /** Delete every queued photo and its file. Returns how many were removed. */
    fun clearAndCount(): Int {
        val count: Int
        synchronized(lock) {
            count = entries.size
            entries.clear()
            persistLocked()
        }
        dir.listFiles()?.forEach { it.delete() }
        notifyChanged()
        return count
    }

    private fun notifyChanged() {
        val snapshot = state()
        main.post { listener.onQueueChanged(snapshot) }
    }

    private fun load() {
        if (!indexFile.isFile) return
        try {
            val root = JSONObject(indexFile.readText())
            val array = root.optJSONArray("entries") ?: JSONArray()
            synchronized(lock) {
                for (i in 0 until array.length()) {
                    val item = array.optJSONObject(i) ?: continue
                    val id = item.optString("id")
                    val file = item.optString("file")
                    if (id.isBlank() || file.isBlank()) continue
                    if (!File(dir, file).isFile) continue
                    entries.add(
                        Entry(
                            id = id,
                            file = file,
                            barcode = item.optString("barcode"),
                            server = item.optString("server"),
                            token = item.optString("token"),
                            context = item.optString("context"),
                            stageServer = item.optString("stage_server"),
                            stageToken = item.optString("stage_token"),
                            stageMode = item.optString("stage_mode", "wash_heal").ifBlank { "wash_heal" },
                            transparent = item.optBoolean("transparent", false),
                            directUpload = item.optBoolean("direct_upload", false),
                            attempts = item.optInt("attempts"),
                            lastError = item.optString("lastError").takeIf { it.isNotBlank() },
                            permanent = item.optBoolean("permanent", false),
                            createdMs = item.optLong("createdMs", 0L)
                        )
                    )
                }
            }
        } catch (_: Exception) {
            // A corrupt index should not stop the app; pending files stay on disk.
        }
    }

    private fun persistLocked() {
        try {
            val array = JSONArray()
            entries.forEach { entry ->
                array.put(
                    JSONObject()
                        .put("id", entry.id)
                        .put("file", entry.file)
                        .put("barcode", entry.barcode)
                        .put("server", entry.server)
                        .put("token", entry.token)
                        .put("context", entry.context)
                        .put("stage_server", entry.stageServer)
                        .put("stage_token", entry.stageToken)
                        .put("stage_mode", entry.stageMode)
                        .put("transparent", entry.transparent)
                        .put("direct_upload", entry.directUpload)
                        .put("attempts", entry.attempts)
                        .put("lastError", entry.lastError ?: "")
                        .put("permanent", entry.permanent)
                        .put("createdMs", entry.createdMs)
                )
            }
            indexFile.writeText(JSONObject().put("entries", array).toString())
        } catch (_: Exception) {
            // Best effort; the next successful change rewrites the index.
        }
    }

    companion object {
        // Transient failures (connection refused, timeout) retry a few times,
        // then stop instead of looping forever and blocking the queue.
        private const val MAX_ATTEMPTS = 3
        // Seconds between photos during a resend so the PC is not flooded.
        private const val RESEND_SPACING_SECONDS = 4L

        @Volatile
        private var active: UploadQueue? = null

        fun hasLiveQueue(): Boolean = active != null

        /** Number of photos currently waiting on the phone. */
        fun pendingCount(context: Context): Int {
            active?.let { return it.queueState().queued }
            return readIndex(context).optJSONArray("entries")?.length() ?: 0
        }

        /**
         * Re-point queued uploads to [server]/[stageServer] and retry them.
         * Works on the live queue when the camera screen is open, otherwise it
         * rewrites the saved index so the next launch picks up the new settings.
         */
        fun resendWithConfig(
            context: Context,
            server: String,
            token: String,
            stageServer: String,
            stageToken: String
        ): Int {
            active?.let { return it.rebaseAndResend(server, token, stageServer, stageToken) }
            return rewriteIndex(context, server, token, stageServer, stageToken)
        }

        /** Delete the whole upload queue (files included). Returns the count. */
        fun deleteAll(context: Context): Int {
            active?.let { return it.clearAndCount() }
            val dir = File(context.filesDir, "upload-queue")
            val count = readIndex(context).optJSONArray("entries")?.length() ?: 0
            dir.listFiles()?.forEach { it.delete() }
            indexFile(context).delete()
            return count
        }

        /** Photos waiting/failed on the phone, whether or not the camera is open. */
        fun queueItems(context: Context): List<Item> {
            active?.let { return it.snapshot() }
            val array = readIndex(context).optJSONArray("entries") ?: return emptyList()
            val out = ArrayList<Item>()
            for (i in 0 until array.length()) {
                val item = array.optJSONObject(i) ?: continue
                val id = item.optString("id")
                if (id.isBlank()) continue
                out.add(
                    Item(
                        id = id,
                        barcode = item.optString("barcode"),
                        attempts = item.optInt("attempts"),
                        lastError = item.optString("lastError"),
                        permanent = item.optBoolean("permanent", false),
                        createdMs = item.optLong("createdMs", 0L)
                    )
                )
            }
            return out
        }

        /** Cancel one queued photo by id (live queue or saved index). */
        fun cancelQueued(context: Context, id: String): Boolean {
            active?.let { return it.cancel(id) }
            val image = File(File(context.filesDir, "upload-queue"), "$id.jpg")
            val file = indexFile(context)
            if (!file.isFile) {
                image.delete()
                return false
            }
            return try {
                val root = JSONObject(file.readText())
                val array = root.optJSONArray("entries") ?: return false
                val kept = JSONArray()
                var removed = false
                for (i in 0 until array.length()) {
                    val item = array.optJSONObject(i) ?: continue
                    if (item.optString("id") == id) {
                        removed = true
                        continue
                    }
                    kept.put(item)
                }
                if (removed) {
                    root.put("entries", kept)
                    file.writeText(root.toString())
                    image.delete()
                }
                removed
            } catch (_: Exception) {
                false
            }
        }

        /** Reset one queued photo so it retries (now if live, else next launch). */
        fun retryQueued(context: Context, id: String) {
            active?.let { it.retry(id); return }
            val file = indexFile(context)
            if (!file.isFile) return
            try {
                val root = JSONObject(file.readText())
                val array = root.optJSONArray("entries") ?: return
                for (i in 0 until array.length()) {
                    val item = array.optJSONObject(i) ?: continue
                    if (item.optString("id") == id) {
                        item.put("attempts", 0)
                        item.put("lastError", "")
                        item.put("permanent", false)
                    }
                }
                file.writeText(root.toString())
            } catch (_: Exception) {
            }
        }

        private fun indexFile(context: Context) = File(context.filesDir, "upload-queue.json")

        private fun readIndex(context: Context): JSONObject = try {
            indexFile(context).takeIf { it.isFile }?.let { JSONObject(it.readText()) } ?: JSONObject()
        } catch (_: Exception) {
            JSONObject()
        }

        private fun rewriteIndex(
            context: Context,
            server: String,
            token: String,
            stageServer: String,
            stageToken: String
        ): Int {
            val file = indexFile(context)
            if (!file.isFile) return 0
            return try {
                val root = JSONObject(file.readText())
                val array = root.optJSONArray("entries") ?: return 0
                for (i in 0 until array.length()) {
                    val item = array.optJSONObject(i) ?: continue
                    item.put("server", server)
                    item.put("token", token)
                    item.put("stage_server", stageServer)
                    item.put("stage_token", stageToken)
                    item.put("attempts", 0)
                    item.put("lastError", "")
                    item.put("permanent", false)
                }
                file.writeText(root.toString())
                array.length()
            } catch (_: Exception) {
                0
            }
        }
    }
}


