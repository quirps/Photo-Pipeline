package com.photopipeline.capture

import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.UUID

/** Minimal pipeline HTTP client. No third-party networking libraries. */
object ServerClient {

    fun normalize(base: String): String = base.trim().trimEnd('/')

    data class StageOutput(val bytes: ByteArray, val info: String)

    /** Send a raw JPEG to the home stage service; return cleaned bytes + its trace JSON. */
    fun stage(
        base: String,
        token: String,
        jpeg: ByteArray,
        mode: String = "wash",
        glass: Boolean = false,
        transparent: Boolean = false,
        message: String = "",
        hints: String = "",
        requestId: String = ""
    ): StageOutput {
        val boundary = "----Pipeline${UUID.randomUUID().toString().replace("-", "")}"
        val body = ByteArrayOutputStream()
        fun text(value: String) = body.write(value.toByteArray(Charsets.UTF_8))
        text("--$boundary\r\n")
        text("Content-Disposition: form-data; name=\"mode\"\r\n\r\n")
        text("$mode\r\n")
        text("--$boundary\r\n")
        text("Content-Disposition: form-data; name=\"glass\"\r\n\r\n")
        text(if (glass) "1\r\n" else "0\r\n")
        text("--$boundary\r\n")
        text("Content-Disposition: form-data; name=\"transparent\"\r\n\r\n")
        text(if (transparent) "1\r\n" else "0\r\n")
        if (message.isNotBlank()) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"message\"\r\n\r\n")
            text("$message\r\n")
        }
        if (hints.isNotBlank()) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"hints\"\r\n\r\n")
            text("$hints\r\n")
        }
        text("--$boundary\r\n")
        text("Content-Disposition: form-data; name=\"fast\"\r\n\r\n")
        text("1\r\n")
        text("--$boundary\r\n")
        text("Content-Disposition: form-data; name=\"file\"; filename=\"capture.jpg\"\r\n")
        text("Content-Type: image/jpeg\r\n\r\n")
        body.write(jpeg)
        text("\r\n--$boundary--\r\n")
        val payload = body.toByteArray()
        val connection = URL(normalize(base) + "/stage").openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 8000
            // rembg on a big frame can take well over a minute. Do not time out
            // early and silently degrade to a raw upload; wait generously.
            connection.readTimeout = 180000
            connection.doOutput = true
            connection.setFixedLengthStreamingMode(payload.size)
            connection.setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            connection.setRequestProperty("Accept", "application/json")
            if (token.isNotBlank()) connection.setRequestProperty("X-Stage-Token", token)
            if (requestId.isNotBlank()) connection.setRequestProperty("X-Pipeline-Request", requestId)
            connection.outputStream.use { it.write(payload) }
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val response = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("stage HTTP $code: ${response.take(300)}")
            val json = JSONObject(response)
            val image = json.optString("image")
            if (image.isBlank()) throw IOException("stage returned no image")
            json.remove("image")
            return StageOutput(java.util.Base64.getDecoder().decode(image), json.toString())
        } finally {
            connection.disconnect()
        }
    }

    fun getJson(base: String, path: String, token: String = ""): JSONObject {
        val url = URL(normalize(base) + path)
        val connection = url.openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "GET"
            connection.connectTimeout = 4000
            connection.readTimeout = 6000
            connection.setRequestProperty("Accept", "application/json")
            if (token.isNotBlank()) connection.setRequestProperty("X-Pipeline-Token", token)
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val body = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("HTTP $code: ${body.take(200)}")
            return JSONObject(body)
        } finally {
            connection.disconnect()
        }
    }

    fun delete(
        base: String,
        path: String,
        token: String = ""
    ): JSONObject {
        val connection = URL(normalize(base) + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "DELETE"
            connection.connectTimeout = 4000
            connection.readTimeout = 8000
            connection.setRequestProperty("Accept", "application/json")
            if (token.isNotBlank()) connection.setRequestProperty("X-Pipeline-Token", token)
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val body = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("HTTP $code: ${body.take(200)}")
            return if (body.isBlank()) JSONObject() else JSONObject(body)
        } finally {
            connection.disconnect()
        }
    }

    /** Fetch raw bytes (e.g. a cleaned preview thumbnail). */
    fun getBytes(base: String, path: String, token: String = ""): ByteArray {
        val connection = URL(normalize(base) + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "GET"
            connection.connectTimeout = 5000
            connection.readTimeout = 15000
            connection.setRequestProperty("Accept", "image/jpeg,image/png,*/*")
            if (token.isNotBlank()) connection.setRequestProperty("X-Pipeline-Token", token)
            val code = connection.responseCode
            if (code !in 200..299) throw IOException("HTTP $code")
            return connection.inputStream.use { it.readBytes() }
        } finally {
            connection.disconnect()
        }
    }

    /** Stream a large file (e.g. the daily zip) to [dest] without buffering it in memory. */
    fun downloadFile(
        base: String,
        path: String,
        token: String,
        dest: File,
        onProgress: ((Long, Long) -> Unit)? = null
    ): Long {
        val connection = URL(normalize(base) + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "GET"
            connection.connectTimeout = 10000
            connection.readTimeout = 1800000
            connection.setRequestProperty("Accept", "application/zip,*/*")
            if (token.isNotBlank()) connection.setRequestProperty("X-Pipeline-Token", token)
            val code = connection.responseCode
            if (code !in 200..299) {
                val body = connection.errorStream?.bufferedReader()?.use { it.readText() }.orEmpty()
                throw IOException("HTTP $code: ${body.take(200)}")
            }
            val contentLength = connection.contentLengthLong
            var total = 0L
            var lastReport = 0L
            connection.inputStream.use { input ->
                dest.parentFile?.mkdirs()
                FileOutputStream(dest, false).use { output ->
                    val buffer = ByteArray(1 shl 16)
                    while (true) {
                        val count = input.read(buffer)
                        if (count <= 0) break
                        output.write(buffer, 0, count)
                        total += count
                        if (total - lastReport >= (1L shl 20)) {
                            lastReport = total
                            onProgress?.invoke(total, contentLength)
                        }
                    }
                }
            }
            onProgress?.invoke(total, if (contentLength > 0) contentLength else total)
            return total
        } finally {
            connection.disconnect()
        }
    }

    /** Stream a local file as multipart form field [field] to [path]. */
    fun uploadFile(
        base: String,
        path: String,
        token: String,
        field: String,
        file: File,
        filename: String,
        mime: String = "application/zip",
        onProgress: ((Long, Long) -> Unit)? = null
    ): JSONObject {
        val boundary = "----Pipeline${UUID.randomUUID().toString().replace("-", "")}"
        val header = (
            "--$boundary\r\n" +
                "Content-Disposition: form-data; name=\"$field\"; filename=\"$filename\"\r\n" +
                "Content-Type: $mime\r\n\r\n"
            ).toByteArray(Charsets.UTF_8)
        val footer = "\r\n--$boundary--\r\n".toByteArray(Charsets.UTF_8)
        val total = header.size.toLong() + file.length() + footer.size.toLong()
        val connection = URL(normalize(base) + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 10000
            connection.readTimeout = 1800000
            connection.doOutput = true
            connection.setFixedLengthStreamingMode(total)
            connection.setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            connection.setRequestProperty("Accept", "application/json")
            if (token.isNotBlank()) connection.setRequestProperty("X-Stage-Token", token)
            var sent = header.size.toLong()
            var lastReport = 0L
            connection.outputStream.use { output ->
                output.write(header)
                onProgress?.invoke(sent, total)
                file.inputStream().use { input ->
                    val buffer = ByteArray(1 shl 16)
                    while (true) {
                        val count = input.read(buffer)
                        if (count <= 0) break
                        output.write(buffer, 0, count)
                        sent += count
                        if (sent - lastReport >= (1L shl 20)) {
                            lastReport = sent
                            onProgress?.invoke(sent, total)
                        }
                    }
                }
                output.write(footer)
                sent += footer.size
            }
            onProgress?.invoke(sent, total)
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val response = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("HTTP $code: ${response.take(300)}")
            return if (response.isBlank()) JSONObject() else JSONObject(response)
        } finally {
            connection.disconnect()
        }
    }

    /** Stream a local file as the raw request body (no multipart temp-file copy on the server). */
    fun uploadRawFile(
        base: String,
        path: String,
        token: String,
        file: File,
        filename: String,
        mime: String = "application/zip",
        onProgress: ((Long, Long) -> Unit)? = null
    ): JSONObject {
        val connection = URL(normalize(base) + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 10000
            connection.readTimeout = 1800000
            connection.doOutput = true
            val total = file.length()
            connection.setFixedLengthStreamingMode(total)
            connection.setRequestProperty("Content-Type", mime)
            connection.setRequestProperty("Accept", "application/json")
            connection.setRequestProperty("X-Batch-Name", filename)
            if (token.isNotBlank()) connection.setRequestProperty("X-Stage-Token", token)
            var sent = 0L
            var lastReport = 0L
            connection.outputStream.use { output ->
                file.inputStream().use { input ->
                    val buffer = ByteArray(1 shl 16)
                    while (true) {
                        val count = input.read(buffer)
                        if (count <= 0) break
                        output.write(buffer, 0, count)
                        sent += count
                        if (sent - lastReport >= (1L shl 20)) {
                            lastReport = sent
                            onProgress?.invoke(sent, total)
                        }
                    }
                }
            }
            onProgress?.invoke(sent, total)
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val response = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("HTTP $code: ${response.take(300)}")
            return if (response.isBlank()) JSONObject() else JSONObject(response)
        } finally {
            connection.disconnect()
        }
    }

    fun postJson(
        base: String,
        path: String,
        token: String = "",
        body: JSONObject = JSONObject()
    ): JSONObject {
        val payload = body.toString().toByteArray(Charsets.UTF_8)
        val connection = URL(normalize(base) + path).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 4000
            connection.readTimeout = 8000
            connection.doOutput = true
            connection.setFixedLengthStreamingMode(payload.size)
            connection.setRequestProperty("Content-Type", "application/json")
            connection.setRequestProperty("Accept", "application/json")
            if (token.isNotBlank()) connection.setRequestProperty("X-Pipeline-Token", token)
            connection.outputStream.use { it.write(payload) }
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val response = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("HTTP $code: ${response.take(200)}")
            return JSONObject(response)
        } finally {
            connection.disconnect()
        }
    }

    fun upload(
        base: String,
        token: String,
        barcode: String,
        jpeg: ByteArray,
        context: String = "",
        fast: Boolean = true,
        prestaged: Boolean = false,
        original: ByteArray? = null,
        stageinfo: String = "",
        stageMode: String = "",
        transparent: Boolean = false,
        uploadId: String = ""
    ): JSONObject {
        val boundary = "----Pipeline${UUID.randomUUID().toString().replace("-", "")}"
        val body = ByteArrayOutputStream()
        fun text(value: String) = body.write(value.toByteArray(Charsets.UTF_8))

        if (barcode.isNotBlank()) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"barcode\"\r\n\r\n")
            text("$barcode\r\n")
        }
        text("--$boundary\r\n")
        text("Content-Disposition: form-data; name=\"fast\"\r\n\r\n")
        text(if (fast) "1\r\n" else "0\r\n")
        if (prestaged) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"prestaged\"\r\n\r\n")
            text("1\r\n")
        }
        if (stageMode.isNotBlank()) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"stage_mode\"\r\n\r\n")
            text("$stageMode\r\n")
        }
        if (transparent) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"transparent\"\r\n\r\n")
            text("1\r\n")
        }
        if (context.isNotBlank()) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"context\"\r\n\r\n")
            text("$context\r\n")
        }
        if (stageinfo.isNotBlank()) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"stageinfo\"\r\n\r\n")
            text("$stageinfo\r\n")
        }
        // The staged payload is a cleaned PNG (stage_service writes cleaned.png);
        // send it as such so a strict parser does not reject it. Raw uploads stay JPEG.
        val fileExt = if (prestaged) "png" else "jpg"
        val mime = if (prestaged) "image/png" else "image/jpeg"
        text("--$boundary\r\n")
        text("Content-Disposition: form-data; name=\"file\"; filename=\"capture.$fileExt\"\r\n")
        text("Content-Type: $mime\r\n\r\n")
        body.write(jpeg)
        text("\r\n")
        if (original != null) {
            text("--$boundary\r\n")
            text("Content-Disposition: form-data; name=\"original\"; filename=\"original.jpg\"\r\n")
            text("Content-Type: image/jpeg\r\n\r\n")
            body.write(original)
            text("\r\n")
        }
        text("--$boundary--\r\n")
        val payload = body.toByteArray()

        val connection = URL(normalize(base) + "/upload").openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 8000
            connection.readTimeout = 30000
            connection.doOutput = true
            connection.setFixedLengthStreamingMode(payload.size)
            connection.setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            connection.setRequestProperty("Accept", "application/json")
            if (token.isNotBlank()) connection.setRequestProperty("X-Pipeline-Token", token)
            if (uploadId.isNotBlank()) {
                connection.setRequestProperty("X-Pipeline-Upload-Id", uploadId)
                connection.setRequestProperty("X-Pipeline-Request", uploadId)
            }
            connection.outputStream.use { it.write(payload) }
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val response = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) throw IOException("HTTP $code: ${response.take(300)}")
            return JSONObject(response)
        } finally {
            connection.disconnect()
        }
    }
}
