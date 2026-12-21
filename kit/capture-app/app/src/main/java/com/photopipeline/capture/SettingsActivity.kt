package com.photopipeline.capture

import android.app.Activity
import android.app.Dialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.ViewGroup
import android.view.Window
import android.view.WindowManager
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

class SettingsActivity : Activity() {

    private val executor = Executors.newSingleThreadExecutor()
    private val prefs by lazy { getSharedPreferences("capture", Context.MODE_PRIVATE) }
    private lateinit var server: EditText
    private lateinit var token: EditText
    private lateinit var stageServer: EditText
    private lateinit var stageToken: EditText
    private lateinit var stageMode: EditText
    private lateinit var transparent: CheckBox
    private lateinit var directUpload: CheckBox
    private lateinit var updateUrl: EditText
    private lateinit var barcode: EditText
    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(buildUi())
        BatchReturn.resumePending(applicationContext)
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }

    private fun buildUi(): ScrollView {
        val scroll = ScrollView(this)
        scroll.setBackgroundColor(Color.rgb(11, 13, 16))
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        val pad = dp(18)
        root.setPadding(pad, pad, pad, pad)
        scroll.addView(root)

        val title = TextView(this)
        title.text = "Settings"
        title.setTextColor(Color.rgb(238, 242, 247))
        title.textSize = 24f
        title.typeface = Typeface.DEFAULT_BOLD
        root.addView(title)

        val subtitle = TextView(this)
        subtitle.text = "The phone talks to the pipeline server on your PC."
        subtitle.setTextColor(Color.rgb(154, 166, 178))
        subtitle.textSize = 13f
        subtitle.setPadding(0, dp(4), 0, dp(14))
        root.addView(subtitle)

        val versionInfo = TextView(this)
        versionInfo.text = "Installed v${AppUpdater.currentVersionName(this)} (${AppUpdater.currentVersionCode(this)})"
        versionInfo.setTextColor(Color.rgb(120, 130, 142))
        versionInfo.textSize = 12f
        versionInfo.setPadding(0, 0, 0, dp(6))
        root.addView(versionInfo)

        status = TextView(this)
        status.setTextColor(Color.rgb(201, 247, 225))
        status.textSize = 13f
        status.setPadding(0, dp(8), 0, dp(10))
        root.addView(status)

        root.addView(label("Server URL"))
        server = field(prefs.getString("server", DiagUploader.DEFAULT_SERVER) ?: DiagUploader.DEFAULT_SERVER)
        root.addView(server)

        root.addView(label("Pipeline token, optional"))
        token = field(prefs.getString("token", "") ?: "")
        token.hint = "Only when PIPELINE_TOKEN is set"
        root.addView(token)

        root.addView(label("Stage server (home PC, Tailscale)"))
        stageServer = field(DiagUploader.stageServer(prefs.getString("stage_server", "")))
        stageServer.hint = DiagUploader.DEFAULT_STAGE_SERVER + " (Tailscale; any other value is ignored)"
        root.addView(stageServer)

        root.addView(label("Stage token, optional"))
        stageToken = field(prefs.getString("stage_token", "") ?: "")
        stageToken.hint = "Matches the stage service --token"
        root.addView(stageToken)

        root.addView(label("Stage mode (wash_heal | heal | wash | clean | light)"))
        stageMode = field(prefs.getString("stage_mode", "wash_heal") ?: "wash_heal")
        stageMode.hint = "wash_heal blends the paper background and heals/clones blemishes; heal keeps real paper; clean cuts out"
        root.addView(stageMode)

        transparent = CheckBox(this).apply {
            text = "Transparent item (never cut out; route to heal)"
            setTextColor(Color.rgb(238, 242, 247))
            isChecked = prefs.getBoolean("transparent", false)
        }
        root.addView(transparent)

        directUpload = CheckBox(this).apply {
            text = "Direct raw upload to work PC (skip home stage; stage later)"
            setTextColor(Color.rgb(238, 242, 247))
            isChecked = prefs.getBoolean("direct_upload", false)
        }
        root.addView(directUpload)

        root.addView(label("App update URL (home Tailscale)"))
        updateUrl = field(DiagUploader.updateUrl(prefs.getString("update_url", "")))
        updateUrl.hint = DiagUploader.DEFAULT_UPDATE_URL + " (any other value is ignored)"
        root.addView(updateUrl)

        root.addView(label("Barcode override, optional"))
        barcode = field(prefs.getString("barcode", "") ?: "")
        barcode.hint = "Use this when the PC selection is unavailable"
        root.addView(barcode)

        val save = button("Save") {
            val base = server.text.toString().trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
            prefs.edit()
                .putString("server", base)
                .putString("token", token.text.toString().trim())
                .putString("stage_server", DiagUploader.stageServer(stageServer.text.toString()))
                .putString("stage_token", stageToken.text.toString().trim())
                .putString("stage_mode", stageMode.text.toString().trim().lowercase().ifBlank { "wash_heal" })
                .putBoolean("transparent", transparent.isChecked)
                .putBoolean("direct_upload", directUpload.isChecked)
                .putString("update_url", DiagUploader.updateUrl(updateUrl.text.toString()))
                .putString("barcode", barcode.text.toString().trim())
                .apply()
            finish()
        }
        root.addView(save, matchWrap())

        val test = button("Test server") { testServer() }
        root.addView(test, matchWrap())

        val testHome = button("Test home server") { testHomeServer() }
        root.addView(testHome, matchWrap())

        val testZip = button("Send test zip to home") { sendTestZip() }
        root.addView(testZip, matchWrap())

        val sendBatch = button("Send batch staging to home") { sendBatchToHome() }
        root.addView(sendBatch, matchWrap())

        val returnResults = button("Post staged results to work server") { returnStagedResults() }
        root.addView(returnResults, matchWrap())

        val sendDaily = button("Send today's batch to home") { sendDailyBatch() }
        root.addView(sendDaily, matchWrap())

        val probe = button("Open camera probe") {
            startActivity(Intent(this, ProbeActivity::class.java))
        }
        root.addView(probe, matchWrap())

        val update = button("Check for app update") {
            val url = DiagUploader.updateUrl(updateUrl.text.toString())
            prefs.edit().putString("update_url", url).apply()
            updateUrl.setText(url)
            status.text = "Checking for update..."
            AppUpdater.checkAndUpdate(this, url) { message -> status.text = message }
        }
        root.addView(update, matchWrap())

        val copyLog = button("Copy log") { copyLog() }
        root.addView(copyLog, matchWrap())

        val shareLog = button("Share log") { shareLog() }
        root.addView(shareLog, matchWrap())

        return scroll
    }

    private fun buildLog(): String {
        val sb = StringBuilder()
        sb.append("Pipeline Capture ")
        sb.append(AppUpdater.currentVersionName(this))
        sb.append(" (")
        sb.append(AppUpdater.currentVersionCode(this))
        sb.append(")\n")
        sb.append("android ").append(Build.VERSION.RELEASE).append(" ").append(Build.MODEL).append("\n")
        sb.append("server ").append(prefs.getString("server", "")).append("\n")
        sb.append("stage_server ").append(DiagUploader.stageServer(prefs.getString("stage_server", ""))).append("\n")
        sb.append("stage_mode ").append(prefs.getString("stage_mode", "wash_heal")).append("\n")
        sb.append("transparent ").append(prefs.getBoolean("transparent", false)).append("\n")
        sb.append("direct_upload ").append(prefs.getBoolean("direct_upload", false)).append("\n")
        sb.append("stage_token ").append(if ((prefs.getString("stage_token", "") ?: "").isBlank()) "blank" else "set").append("\n")
        sb.append("barcode ").append(prefs.getString("barcode", "")).append("\n")
        sb.append("---- log ----\n")
        sb.append(AppLog.snapshot())
        return sb.toString()
    }

    private fun copyLog() {
        val text = buildLog()
        val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        clipboard.setPrimaryClip(ClipData.newPlainText("Pipeline log", text))
        Toast.makeText(this, "Log copied to clipboard", Toast.LENGTH_SHORT).show()
        status.text = "Log copied."
    }

    private fun shareLog() {
        val intent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_SUBJECT, "Pipeline Capture log")
            putExtra(Intent.EXTRA_TEXT, buildLog())
        }
        startActivity(Intent.createChooser(intent, "Share log"))
    }

    private fun formatMb(bytes: Long): String = "%.1f".format(bytes / (1024.0 * 1024.0))

    private fun showTransferDialog(title: String): Triple<Dialog, TextView, ProgressBar> {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(dp(22), dp(18), dp(22), dp(14))
        val message = TextView(this)
        message.setTextColor(Color.rgb(238, 242, 247))
        message.textSize = 14f
        message.text = "Starting..."
        box.addView(message)
        val bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal)
        bar.isIndeterminate = true
        bar.max = 1000
        val lp = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(14)
        box.addView(bar, lp)
        val dialog = Dialog(this)
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        dialog.setContentView(box)
        dialog.setCancelable(false)
        dialog.setCanceledOnTouchOutside(false)
        dialog.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        dialog.show()
        return Triple(dialog, message, bar)
    }

    private fun finishTransfer(
        dialog: Dialog,
        message: TextView,
        bar: ProgressBar,
        text: String,
        ok: Boolean,
        indeterminate: Boolean = false
    ) {
        runOnUiThread {
            message.text = "$text\n\nTap outside to close"
            bar.isIndeterminate = indeterminate
            if (ok && !indeterminate) bar.progress = bar.max
            dialog.setCancelable(true)
            dialog.setCanceledOnTouchOutside(true)
            dialog.window?.decorView?.setOnClickListener { dialog.dismiss() }
        }
    }

    private fun returnStagedResults() {
        val workBase = server.text.toString().trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
        val workToken = token.text.toString().trim()
        val homeBase = DiagUploader.stageServer(stageServer.text.toString())
        val homeToken = stageToken.text.toString().trim()
        val (dialog, message, bar) = showTransferDialog("Post staged results to work server")
        message.text = "Checking home server for the latest staged batch..."
        status.text = message.text
        bar.isIndeterminate = true
        var lastPercent = -1
        val progress: (String, Long, Long) -> Unit = { label, sent, total ->
            val pct = if (total > 0) ((sent * 1000L) / total).toInt().coerceIn(0, 1000) else -1
            if (pct != lastPercent) {
                lastPercent = pct
                runOnUiThread {
                    if (pct > 0) {
                        bar.isIndeterminate = false
                        bar.max = 1000
                        bar.progress = pct
                        val pctText = "%.0f".format(pct / 10.0)
                        message.text = "$label ${formatMb(sent)} / ${formatMb(total)} MB ($pctText%)"
                    } else {
                        bar.isIndeterminate = true
                        message.text = if (total > 0) {
                            "$label ${formatMb(sent)} / ${formatMb(total)} MB"
                        } else {
                            label
                        }
                    }
                    status.text = message.text
                }
            }
        }
        BatchReturn.postLatest(
            applicationContext,
            workBase,
            workToken,
            homeBase,
            homeToken,
            onStatus = { msg -> runOnUiThread { status.text = msg } },
            onProgress = progress,
            onDone = { ok, msg ->
                finishTransfer(dialog, message, bar, msg, ok = ok, indeterminate = !ok)
            }
        )
    }

    private fun sendBatchToHome() {
        val workBase = server.text.toString().trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
        val workToken = token.text.toString().trim()
        val homeBase = DiagUploader.stageServer(stageServer.text.toString())
        val homeToken = stageToken.text.toString().trim()
        val date = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())
        val name = "batch-staging-$date.zip"
        val (dialog, message, bar) = showTransferDialog("Send batch staging to home")
        executor.execute {
            val dest = File(filesDir, name)
            var phase = "download batch staging from work server"
            var lastPercent = -1
            fun progress(label: String): (Long, Long) -> Unit = { sent, total ->
                val pct = if (total > 0) ((sent * 1000L) / total).toInt().coerceIn(0, 1000) else -1
                if (pct != lastPercent) {
                    lastPercent = pct
                    runOnUiThread {
                        if (pct >= 0) {
                            bar.isIndeterminate = false
                            bar.max = 1000
                            bar.progress = pct
                            val pctText = "%.0f".format(pct / 10.0)
                            message.text = "$label ${formatMb(sent)} / ${formatMb(total)} MB ($pctText%)"
                        } else {
                            bar.isIndeterminate = true
                            message.text = "$label ${formatMb(sent)} MB"
                        }
                        status.text = message.text
                    }
                }
            }
            try {
                runOnUiThread {
                    message.text = "Downloading batch staging package from work server..."
                    status.text = message.text
                    bar.isIndeterminate = true
                }
                val bytes = ServerClient.downloadFile(
                    workBase,
                    "/api/batch/package.zip",
                    workToken,
                    dest,
                    progress("Downloading batch")
                )
                AppLog.i("daily", "downloaded batch staging zip ${bytes}B from work server")
                phase = "upload batch staging to home server $homeBase"
                lastPercent = -1
                val uploadProgress = progress("Uploading batch")
                runOnUiThread {
                    message.text = "Uploading batch staging (${formatMb(bytes)} MB) to home server..."
                    status.text = message.text
                    bar.isIndeterminate = true
                }
                val response = try {
                    ServerClient.uploadRawFile(
                        base = homeBase,
                        path = "/daily-batch/raw",
                        token = homeToken,
                        file = dest,
                        filename = name,
                        mime = "application/zip",
                        onProgress = uploadProgress
                    )
                } catch (error: Exception) {
                    if ((error.message ?: "").contains("HTTP 404")) {
                        AppLog.i("daily", "raw endpoint unavailable; falling back to multipart (batch)")
                        lastPercent = -1
                        ServerClient.uploadFile(
                            base = homeBase,
                            path = "/daily-batch",
                            token = homeToken,
                            field = "file",
                            file = dest,
                            filename = name,
                            mime = "application/zip",
                            onProgress = uploadProgress
                        )
                    } else {
                        throw error
                    }
                }
                val saved = response.optString("name").ifBlank { name }
                val done = "Batch sent: $saved (${formatMb(bytes)} MB) to home server"
                AppLog.i("daily", "sent batch staging $saved to $homeBase")
                runOnUiThread { status.text = done }
                finishTransfer(dialog, message, bar, done, ok = true)
                BatchReturn.start(
                    applicationContext, workBase, workToken, homeBase, homeToken, saved
                )
            } catch (error: Exception) {
                AppLog.e("daily", "batch staging relay failed during $phase: ${error.message}")
                val failed = "Batch staging failed ($phase): ${error.message}"
                runOnUiThread { status.text = failed }
                finishTransfer(dialog, message, bar, failed, ok = false, indeterminate = true)
            } finally {
                try { dest.delete() } catch (ignored: Exception) { }
            }
        }
    }

    private fun sendDailyBatch() {
        val workBase = server.text.toString().trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
        val workToken = token.text.toString().trim()
        val homeBase = DiagUploader.stageServer(stageServer.text.toString())
        val homeToken = stageToken.text.toString().trim()
        val (dialog, message, bar) = showTransferDialog("Send today's batch to home")
        status.text = "Checking work server for today's batch..."
        executor.execute {
            val dest = File(filesDir, "daily-batch.zip")
            var phase = "work server status"
            var lastPercent = -1
            fun progress(label: String): (Long, Long) -> Unit = { sent, total ->
                val pct = if (total > 0) ((sent * 1000L) / total).toInt().coerceIn(0, 1000) else -1
                if (pct != lastPercent) {
                    lastPercent = pct
                    runOnUiThread {
                        if (pct >= 0) {
                            bar.isIndeterminate = false
                            bar.max = 1000
                            bar.progress = pct
                            val pctText = "%.0f".format(pct / 10.0)
                            message.text = "$label ${formatMb(sent)} / ${formatMb(total)} MB ($pctText%)"
                        } else {
                            bar.isIndeterminate = true
                            message.text = "$label ${formatMb(sent)} MB"
                        }
                        status.text = message.text
                    }
                }
            }
            try {
                runOnUiThread { message.text = "Checking work server for today's batch..." }
                val info = ServerClient.getJson(workBase, "/api/daily/status", workToken)
                val date = info.optString("date").ifBlank { "today" }
                val count = info.optInt("files", 0)
                if (count <= 0) {
                    val text = "No daily batch on work server yet ($date)"
                    runOnUiThread { status.text = text }
                    finishTransfer(dialog, message, bar, text, ok = false, indeterminate = true)
                    return@execute
                }
                phase = "download from work server"
                runOnUiThread {
                    message.text = "Downloading $date ($count images)..."
                    status.text = message.text
                    bar.isIndeterminate = true
                }
                val bytes = ServerClient.downloadFile(
                    workBase,
                    "/api/daily/latest.zip",
                    workToken,
                    dest,
                    progress("Downloading $date")
                )
                AppLog.i("daily", "downloaded $date zip ${bytes}B from work server")
                phase = "upload to home server $homeBase"
                val uploadProgress = progress("Uploading to home")
                runOnUiThread {
                    message.text = "Sending ${formatMb(bytes)} MB to home server..."
                    status.text = message.text
                    bar.isIndeterminate = true
                }
                lastPercent = -1
                val name = "daily-$date.zip"
                val response = try {
                    ServerClient.uploadRawFile(
                        base = homeBase,
                        path = "/daily-batch/raw",
                        token = homeToken,
                        file = dest,
                        filename = name,
                        mime = "application/zip",
                        onProgress = uploadProgress
                    )
                } catch (error: Exception) {
                    // Older home stage services only have the multipart route.
                    if ((error.message ?: "").contains("HTTP 404")) {
                        AppLog.i("daily", "raw endpoint unavailable; falling back to multipart")
                        lastPercent = -1
                        ServerClient.uploadFile(
                            base = homeBase,
                            path = "/daily-batch",
                            token = homeToken,
                            field = "file",
                            file = dest,
                            filename = name,
                            mime = "application/zip",
                            onProgress = uploadProgress
                        )
                    } else {
                        throw error
                    }
                }
                val saved = response.optString("name").ifBlank { name }
                val done = "Sent $saved (${formatMb(bytes)} MB) to home server"
                AppLog.i("daily", "sent $saved (${response.optLong("bytes", bytes)}B) to $homeBase")
                runOnUiThread { status.text = done }
                finishTransfer(dialog, message, bar, done, ok = true)
            } catch (error: Exception) {
                AppLog.e("daily", "batch relay failed during $phase: ${error.message}")
                val failed = "Batch relay failed ($phase): ${error.message}"
                runOnUiThread { status.text = failed }
                finishTransfer(dialog, message, bar, failed, ok = false, indeterminate = true)
            } finally {
                try { dest.delete() } catch (ignored: Exception) { }
            }
        }
    }

    private fun shaHex(algorithm: String, data: ByteArray): String =
        MessageDigest.getInstance(algorithm).digest(data).joinToString("") {
            "%02x".format(it.toInt() and 0xff)
        }

    private fun putZipEntry(zos: ZipOutputStream, name: String, data: ByteArray) {
        zos.putNextEntry(ZipEntry(name))
        zos.write(data)
        zos.closeEntry()
    }

    private fun buildPhoneProbeZip(file: File, date: String, partNumber: String): Pair<String, String> {
        val payload = "photo-pipeline phone upload probe $date".toByteArray(Charsets.UTF_8)
        val sha1 = shaHex("SHA-1", payload)
        val sha256 = shaHex("SHA-256", payload)
        val createdAt = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())
        val entry = "$date/probe.txt"
        val csv = "name,originalName,source,sourceKey,size,mtime,importedAt,sha256,sha1,partNumber\n" +
            "probe.txt,probe.txt,phone,probe.txt,${payload.size},$createdAt,$createdAt,$sha256,$sha1,$partNumber\n"
        val manifest = "{\n" +
            "  \"schemaVersion\": 1,\n" +
            "  \"kind\": \"photo-pipeline-phone-probe\",\n" +
            "  \"createdAt\": \"$createdAt\",\n" +
            "  \"batchDate\": \"$date\",\n" +
            "  \"images\": [\n" +
            "    {\n" +
            "      \"name\": \"probe.txt\",\n" +
            "      \"zipEntry\": \"$entry\",\n" +
            "      \"originalName\": \"probe.txt\",\n" +
            "      \"sha1\": \"$sha1\",\n" +
            "      \"sha256\": \"$sha256\",\n" +
            "      \"bytes\": ${payload.size},\n" +
            "      \"partNumber\": \"$partNumber\",\n" +
            "      \"item\": {\"partNumber\": \"$partNumber\", \"title\": \"\", \"specifications\": {}},\n" +
            "      \"note\": \"phone connectivity/token upload probe (no photo)\"\n" +
            "    }\n" +
            "  ]\n" +
            "}\n"
        ZipOutputStream(FileOutputStream(file)).use { zos ->
            putZipEntry(zos, entry, payload)
            putZipEntry(zos, "$date/manifest.csv", csv.toByteArray(Charsets.UTF_8))
            putZipEntry(zos, "$date/manifest.json", manifest.toByteArray(Charsets.UTF_8))
        }
        return Pair(sha1, sha256)
    }

    private fun sendTestZip() {
        val homeBase = DiagUploader.stageServer(stageServer.text.toString())
        val homeToken = stageToken.text.toString().trim()
        val date = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())
        val name = "phone-probe-$date.zip"
        val (dialog, message, bar) = showTransferDialog("Send test zip to home")
        executor.execute {
            val dest = File(filesDir, name)
            var lastPercent = -1
            val uploadProgress: (Long, Long) -> Unit = { sent, total ->
                val pct = if (total > 0) ((sent * 1000L) / total).toInt().coerceIn(0, 1000) else -1
                if (pct != lastPercent) {
                    lastPercent = pct
                    runOnUiThread {
                        if (pct >= 0) {
                            bar.isIndeterminate = false
                            bar.max = 1000
                            bar.progress = pct
                            val pctText = "%.0f".format(pct / 10.0)
                            message.text = "Uploading test zip ${formatMb(sent)} / ${formatMb(total)} MB ($pctText%)"
                        } else {
                            bar.isIndeterminate = true
                            message.text = "Uploading test zip ${formatMb(sent)} MB"
                        }
                        status.text = message.text
                    }
                }
            }
            try {
                runOnUiThread { message.text = "Building test zip..." }
                val partNumber = (prefs.getString("barcode", "") ?: "").trim().replace("\"", "")
                val hashes = buildPhoneProbeZip(dest, date, partNumber)
                AppLog.i("daily", "built test zip $name ${dest.length()}B sha1=${hashes.first} sha256=${hashes.second}")
                runOnUiThread {
                    message.text = "Uploading test zip $name (${dest.length()}B)..."
                    status.text = message.text
                    bar.isIndeterminate = true
                }
                val response = try {
                    ServerClient.uploadRawFile(
                        base = homeBase,
                        path = "/daily-batch/raw",
                        token = homeToken,
                        file = dest,
                        filename = name,
                        mime = "application/zip",
                        onProgress = uploadProgress
                    )
                } catch (error: Exception) {
                    if ((error.message ?: "").contains("HTTP 404")) {
                        AppLog.i("daily", "raw endpoint unavailable; falling back to multipart (test)")
                        lastPercent = -1
                        ServerClient.uploadFile(
                            base = homeBase,
                            path = "/daily-batch",
                            token = homeToken,
                            field = "file",
                            file = dest,
                            filename = name,
                            mime = "application/zip",
                            onProgress = uploadProgress
                        )
                    } else {
                        throw error
                    }
                }
                val saved = response.optString("name").ifBlank { name }
                val done = "Test zip sent: $saved (${response.optLong("bytes", dest.length())}B)"
                AppLog.i("daily", "sent test zip $saved to $homeBase")
                runOnUiThread { status.text = done }
                finishTransfer(dialog, message, bar, done, ok = true)
            } catch (error: Exception) {
                AppLog.e("daily", "test zip failed: ${error.message}")
                val failed = "Test zip failed: ${error.message}"
                runOnUiThread { status.text = failed }
                finishTransfer(dialog, message, bar, failed, ok = false, indeterminate = true)
            } finally {
                try { dest.delete() } catch (ignored: Exception) { }
            }
        }
    }

    private fun testHomeServer() {
        val homeBase = DiagUploader.stageServer(stageServer.text.toString())
        val homeToken = stageToken.text.toString().trim()
        status.text = "Testing $homeBase ..."
        executor.execute {
            val result = runCatching {
                val health = ServerClient.getJson(homeBase, "/health", homeToken)
                val batches = ServerClient.getJson(homeBase, "/daily-batches", homeToken)
                val items = batches.optJSONArray("items")
                val count = items?.length() ?: 0
                val folder = batches.optString("folder")
                val latest = if (items != null && items.length() > 0) {
                    items.optJSONObject(items.length() - 1)?.optString("name").orEmpty()
                } else ""
                var text = "OK: stage ${health.optString("version", "?")} incoming=$count zip(s)"
                if (folder.isNotBlank()) text += "\n$folder"
                if (latest.isNotBlank()) text += "\nlatest: $latest"
                text
            }
            val text = result.getOrElse { "Failed: ${it.message}" }
            AppLog.i("home", "test home: $text")
            runOnUiThread {
                status.text = text
                Toast.makeText(this, text, Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun testServer() {        val base = server.text.toString().trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
        val secret = token.text.toString().trim()
        status.text = "Testing $base ..."
        executor.execute {
            val result = runCatching {
                val health = ServerClient.getJson(base, "/health", secret)
                val info = runCatching { ServerClient.getJson(base, "/api/info", secret) }.getOrNull()
                val ip = info?.optString("lan_ip").orEmpty()
                "OK: ${health.optString("status", "reachable")}${if (ip.isNotBlank()) " at $ip" else ""}"
            }
            val text = result.getOrElse { "Failed: ${it.message}" }
            runOnUiThread {
                status.text = text
                Toast.makeText(this, text, Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun label(text: String): TextView = TextView(this).apply {
        this.text = text
        setTextColor(Color.rgb(120, 130, 142))
        textSize = 12f
        setPadding(0, dp(12), 0, dp(2))
    }

    private fun field(value: String): EditText = EditText(this).apply {
        setSingleLine(true)
        inputType = InputType.TYPE_TEXT_VARIATION_URI
        setTextColor(Color.rgb(238, 242, 247))
        setHintTextColor(Color.rgb(120, 130, 142))
        setText(value)
    }

    private fun button(text: String, onClick: () -> Unit): Button = Button(this).apply {
        this.text = text
        isAllCaps = false
        textSize = 14f
        setOnClickListener { onClick() }
    }

    private fun matchWrap(): LinearLayout.LayoutParams = LinearLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT,
        ViewGroup.LayoutParams.WRAP_CONTENT
    ).apply { topMargin = dp(8) }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()
}
