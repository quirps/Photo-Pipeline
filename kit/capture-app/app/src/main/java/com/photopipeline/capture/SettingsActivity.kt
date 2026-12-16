package com.photopipeline.capture

import android.app.Activity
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
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.io.File
import java.util.concurrent.Executors

class SettingsActivity : Activity() {

    private val executor = Executors.newSingleThreadExecutor()
    private val prefs by lazy { getSharedPreferences("capture", Context.MODE_PRIVATE) }
    private lateinit var server: EditText
    private lateinit var token: EditText
    private lateinit var stageServer: EditText
    private lateinit var stageToken: EditText
    private lateinit var stageMode: EditText
    private lateinit var transparent: CheckBox
    private lateinit var updateUrl: EditText
    private lateinit var barcode: EditText
    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(buildUi())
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

        status = TextView(this)
        status.setTextColor(Color.rgb(201, 247, 225))
        status.textSize = 13f
        status.setPadding(0, dp(14), 0, 0)
        root.addView(status)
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

    private fun sendDailyBatch() {
        val workBase = server.text.toString().trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
        val workToken = token.text.toString().trim()
        val homeBase = DiagUploader.stageServer(stageServer.text.toString())
        val homeToken = stageToken.text.toString().trim()
        status.text = "Checking work server for today's batch..."
        executor.execute {
            val dest = File(filesDir, "daily-batch.zip")
            var phase = "work server status"
            try {
                val info = ServerClient.getJson(workBase, "/api/daily/status", workToken)
                val date = info.optString("date").ifBlank { "today" }
                val count = info.optInt("files", 0)
                if (count <= 0) {
                    runOnUiThread { status.text = "No daily batch on work server yet ($date)" }
                    return@execute
                }
                phase = "download from work server"
                runOnUiThread { status.text = "Downloading $date ($count images)..." }
                val bytes = ServerClient.downloadFile(workBase, "/api/daily/latest.zip", workToken, dest)
                AppLog.i("daily", "downloaded $date zip ${bytes}B from work server")
                phase = "upload to home server $homeBase"
                runOnUiThread {
                    status.text = "Sending ${"%.1f".format(bytes / (1024.0 * 1024.0))} MB to home server..."
                }
                val name = "daily-$date.zip"
                val response = try {
                    ServerClient.uploadRawFile(
                        base = homeBase,
                        path = "/daily-batch/raw",
                        token = homeToken,
                        file = dest,
                        filename = name,
                        mime = "application/zip"
                    )
                } catch (error: Exception) {
                    // Older home stage services only have the multipart route.
                    if ((error.message ?: "").contains("HTTP 404")) {
                        AppLog.i("daily", "raw endpoint unavailable; falling back to multipart")
                        ServerClient.uploadFile(
                            base = homeBase,
                            path = "/daily-batch",
                            token = homeToken,
                            field = "file",
                            file = dest,
                            filename = name,
                            mime = "application/zip"
                        )
                    } else {
                        throw error
                    }
                }
                val saved = response.optString("name").ifBlank { name }
                AppLog.i("daily", "sent $saved (${response.optLong("bytes", bytes)}B) to $homeBase")
                runOnUiThread {
                    status.text = "Sent $saved (${"%.1f".format(bytes / (1024.0 * 1024.0))} MB) to home server"
                }
            } catch (error: Exception) {
                AppLog.e("daily", "batch relay failed during $phase: ${error.message}")
                runOnUiThread { status.text = "Batch relay failed ($phase): ${error.message}" }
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
                val count = batches.optJSONArray("items")?.length() ?: 0
                "OK: stage ${health.optString("version", "?")} incoming=$count zip(s)"
            }
            runOnUiThread {
                status.text = result.getOrElse { "Failed: ${it.message}" }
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
            runOnUiThread {
                status.text = result.getOrElse { "Failed: ${it.message}" }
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
