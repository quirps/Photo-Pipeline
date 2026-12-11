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
        val host: String
        val port: Int
        try {
            val uri = java.net.URI(if (value.contains("://")) value else "http://$value")
            host = uri.host ?: ""
            port = if (uri.port > 0) uri.port else 80
        } catch (_: Exception) {
            return DEFAULT_STAGE_SERVER
        }
        val parts = host.split('.')
        val tailscale = host.endsWith(".ts.net") ||
            (parts.size == 4 && parts[0] == "100" && (parts[1].toIntOrNull() ?: -1) in 64..127)
        // The stage service is the home rembg service on :8789. A stale port such
        // as :8790 (the bgremover UI, which has no /stage) must never be used, so
        // only keep a Tailscale host that actually points at :8789.
        return if (tailscale && port == 8789) "http://$host:8789" else DEFAULT_STAGE_SERVER
    }

    // The capture APK is served by the home stage service (:8789). A LAN/work
    // server URL (e.g. 192.168.1.145:8787/capture-app.apk) returns 404 and a
    // browser saves that HTML page as a .apk, which Android reports as an
    // invalid package. Resolve any non-home value to the canonical endpoint.
    const val DEFAULT_UPDATE_URL = "http://100.67.69.72:8789/capture-app.apk"

    fun updateUrl(raw: String?): String {
        val value = (raw ?: "").trim()
        val host: String
        val port: Int
        try {
            val uri = java.net.URI(if (value.contains("://")) value else "http://$value")
            host = uri.host ?: ""
            port = if (uri.port > 0) uri.port else 80
        } catch (_: Exception) {
            return DEFAULT_UPDATE_URL
        }
        val parts = host.split('.')
        val tailscale = host.endsWith(".ts.net") ||
            (parts.size == 4 && parts[0] == "100" && (parts[1].toIntOrNull() ?: -1) in 64..127)
        return if (tailscale && port == 8789) "http://$host:8789/capture-app.apk" else DEFAULT_UPDATE_URL
    }

    // The main pipeline server runs on the home PC and is reached over Tailscale.
    // A LAN address (e.g. 192.168.1.145) only works while the phone is on that
    // same LAN and then times out elsewhere, so resolve it to the Tailscale host.
    fun server(raw: String?): String {
        val value = (raw ?: "").trim()
        val host: String
        val port: Int
        try {
            val uri = java.net.URI(if (value.contains("://")) value else "http://$value")
            host = uri.host ?: ""
            port = if (uri.port > 0) uri.port else 80
        } catch (_: Exception) {
            return DEFAULT_SERVER
        }
        val parts = host.split('.')
        val tailscale = host.endsWith(".ts.net") ||
            (parts.size == 4 && parts[0] == "100" && (parts[1].toIntOrNull() ?: -1) in 64..127)
        return if (tailscale && port == 8787) "http://$host:8787" else DEFAULT_SERVER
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
