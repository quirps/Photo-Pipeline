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

    private data class Entry(
        val id: String,
        val file: String,
        val barcode: String,
        val server: String,
        val token: String,
        val context: String,
        val stageServer: String = "",
        val stageToken: String = "",
        var attempts: Int = 0,
        var lastError: String? = null
    )

    private val dir = File(context.filesDir, "upload-queue").apply { mkdirs() }
    private val indexFile = File(context.filesDir, "upload-queue.json")
    private val lock = Any()
    private val entries = mutableListOf<Entry>()
    private val inFlight: MutableSet<String> = Collections.synchronizedSet(mutableSetOf())
    private val workers: ThreadPoolExecutor = Executors.newFixedThreadPool(2) as ThreadPoolExecutor
    private val retry: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor()
    private val main = Handler(Looper.getMainLooper())

    private var sent = 0
    private var lastMs = 0L
    private var lastServerMs = 0L
    private var closed = false

    init {
        load()
    }

    fun resume() {
        val snapshot = synchronized(lock) { entries.toList() }
        snapshot.forEach { schedule(it) }
        notifyChanged()
    }

    fun enqueue(
        jpeg: ByteArray,
        barcode: String,
        server: String,
        token: String,
        context: String,
        stageServer: String = "",
        stageToken: String = ""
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
            stageToken = stageToken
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

    fun shutdown() {
        closed = true
        workers.shutdownNow()
        retry.shutdownNow()
    }

    private fun schedule(entry: Entry) {
        if (closed) return
        if (!exists(entry.id)) return
        if (!inFlight.add(entry.id)) return
        workers.execute { attempt(entry) }
    }

    private fun attempt(entry: Entry) {
        val file = File(dir, entry.file)
        if (!exists(entry.id) || !file.isFile) {
            inFlight.remove(entry.id)
            return
        }
        val started = SystemClock.elapsedRealtime()
        try {
            val raw = file.readBytes()
            val relayed = entry.stageServer.isNotBlank()
            var payload = raw
            var stageInfo = ""
            if (relayed) {
                val staged = ServerClient.stage(
                    base = entry.stageServer,
                    token = entry.stageToken,
                    jpeg = raw,
                    mode = "clean"
                )
                payload = staged.bytes
                stageInfo = staged.info
            }
            val response = ServerClient.upload(
                base = entry.server,
                token = entry.token,
                barcode = entry.barcode,
                jpeg = payload,
                context = entry.context,
                fast = true,
                prestaged = relayed,
                original = if (relayed) raw else null,
                stageinfo = stageInfo
            )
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
            synchronized(lock) {
                entry.attempts += 1
                entry.lastError = message
                persistLocked()
            }
            main.post {
                listener.onUploadFailed("Upload retry ${entry.attempts}: $message")
                listener.onQueueChanged(state())
            }
            val delay = min(30L, 1L shl min(entry.attempts, 5))
            retry.schedule(
                { schedule(entry) },
                delay,
                TimeUnit.SECONDS
            )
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
                            attempts = item.optInt("attempts"),
                            lastError = item.optString("lastError").takeIf { it.isNotBlank() }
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
                        .put("attempts", entry.attempts)
                        .put("lastError", entry.lastError ?: "")
                )
            }
            indexFile.writeText(JSONObject().put("entries", array).toString())
        } catch (_: Exception) {
            // Best effort; the next successful change rewrites the index.
        }
    }
}

