package com.photopipeline.capture

import java.text.SimpleDateFormat
import java.util.ArrayDeque
import java.util.Date
import java.util.Locale

/** Small in-memory ring buffer so the user can copy recent errors from Settings. */
object AppLog {
    private const val MAX = 500
    private val lines = ArrayDeque<String>()
    private val lock = Any()
    private val stamp = SimpleDateFormat("HH:mm:ss", Locale.US)

    fun add(tag: String, message: String) {
        val line = stamp.format(Date()) + "  " + tag + "  " + message
        synchronized(lock) {
            lines.addLast(line)
            while (lines.size > MAX) lines.removeFirst()
        }
        android.util.Log.i("PipelineCapture", "$tag $message")
    }

    fun i(tag: String, message: String) = add(tag, message)
    fun e(tag: String, message: String) = add(tag, message)

    fun snapshot(): String = synchronized(lock) {
        if (lines.isEmpty()) "(no log lines yet)" else lines.joinToString("\n")
    }

    fun clear() = synchronized(lock) { lines.clear() }
}
