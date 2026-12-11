package com.photopipeline.capture

import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** Posts the capability JSON to the pipeline server's /diag endpoint. */
object DiagUploader {
    const val DEFAULT_SERVER = "http://100.67.69.72:8787"
    const val DIAG_NAME = "s21-camera-capabilities.json"

    // The rembg stage service runs on the home PC and is only reachable over
    // Tailscale. A blank or LAN/localhost stage URL silently degrades every
    // upload to raw (the main server then leaves it "waiting to stage"
    // forever), so always resolve to the Tailscale host.
    const val DEFAULT_STAGE_SERVER = "http://100.67.69.72:8789"

    fun stageServer(raw: String?): String {
        val value = (raw ?: "").trim().trimEnd('/')
        if (value.isEmpty()) return DEFAULT_STAGE_SERVER
        val host = try {
            java.net.URI(if (value.contains("://")) value else "http://$value").host ?: ""
        } catch (_: Exception) {
            ""
        }
        val octets = host.split('.')
        val tailscale = host.endsWith(".ts.net") ||
            (octets.size == 4 && octets[0] == "100" && (octets[1].toIntOrNull() ?: -1) in 64..127)
        return if (tailscale) value else DEFAULT_STAGE_SERVER
    }

    fun normalize(server: String): String = server.trim().trimEnd('/')

    fun post(server: String, json: String): String {
        val base = normalize(server).ifEmpty { DEFAULT_SERVER }
        val connection = URL("$base/diag").openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 8000
            connection.readTimeout = 15000
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            connection.setRequestProperty("X-Diag-Name", DIAG_NAME)
            connection.outputStream.use { it.write(json.toByteArray(Charsets.UTF_8)) }

            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val body = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("HTTP $code: ${body.take(300)}")
            return body
        } finally {
            connection.disconnect()
        }
    }
}
