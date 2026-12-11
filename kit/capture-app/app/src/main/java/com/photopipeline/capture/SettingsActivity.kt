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

        root.addView(label("Stage mode (clean | heal | wash | light)"))
        stageMode = field(prefs.getString("stage_mode", "clean") ?: "clean")
        stageMode.hint = "heal keeps the real paper; clean cuts background out"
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
                .putString("stage_mode", stageMode.text.toString().trim().lowercase().ifBlank { "clean" })
                .putBoolean("transparent", transparent.isChecked)
                .putString("update_url", DiagUploader.updateUrl(updateUrl.text.toString()))
                .putString("barcode", barcode.text.toString().trim())
                .apply()
            finish()
        }
        root.addView(save, matchWrap())

        val test = button("Test server") { testServer() }
        root.addView(test, matchWrap())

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
        sb.append("stage_mode ").append(prefs.getString("stage_mode", "clean")).append("\n")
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
