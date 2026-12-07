package com.photopipeline.capture

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.io.File
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class ProbeActivity : Activity() {

    private val executor: ExecutorService = Executors.newSingleThreadExecutor()
    private val prefs by lazy { getSharedPreferences("capture", Context.MODE_PRIVATE) }

    private lateinit var status: TextView
    private lateinit var output: TextView
    private lateinit var server: EditText
    private lateinit var probeButton: Button
    private lateinit var sendButton: Button
    private lateinit var saveButton: Button
    private lateinit var shareButton: Button

    private var json: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(buildUi())
        updateButtons()
        if (ensureCameraPermission()) {
            runProbe()
        } else {
            setStatus("Grant camera permission to probe the cameras.")
        }
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQ_CAMERA) return
        if (grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
            runProbe()
        } else {
            setStatus("Camera permission denied. The probe needs it for live focus checks.")
        }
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
        title.text = "Camera probe"
        title.setTextColor(Color.rgb(238, 242, 247))
        title.textSize = 24f
        title.typeface = Typeface.DEFAULT_BOLD
        root.addView(title)

        val subtitle = TextView(this)
        subtitle.text = "Camera capability probe. Run it on the S21, then send the JSON to the PC."
        subtitle.setTextColor(Color.rgb(154, 166, 178))
        subtitle.textSize = 13f
        subtitle.setPadding(0, dp(4), 0, dp(14))
        root.addView(subtitle)

        status = TextView(this)
        status.setTextColor(Color.rgb(201, 247, 225))
        status.textSize = 14f
        status.setPadding(0, 0, 0, dp(12))
        root.addView(status)

        root.addView(label("PC server"))
        server = EditText(this)
        server.setSingleLine(true)
        server.inputType = InputType.TYPE_TEXT_VARIATION_URI
        server.setTextColor(Color.rgb(238, 242, 247))
        server.setHintTextColor(Color.rgb(120, 130, 142))
        server.hint = DiagUploader.DEFAULT_SERVER
        server.setText(prefs.getString("server", DiagUploader.DEFAULT_SERVER))
        root.addView(server, matchWrap())

        val firstRow = LinearLayout(this)
        firstRow.orientation = LinearLayout.HORIZONTAL
        firstRow.setPadding(0, dp(10), 0, 0)
        probeButton = button("Probe") { runProbe() }
        sendButton = button("Send to PC") { sendToPc() }
        firstRow.addView(probeButton, weighted())
        firstRow.addView(sendButton, weighted())
        root.addView(firstRow)

        val secondRow = LinearLayout(this)
        secondRow.orientation = LinearLayout.HORIZONTAL
        secondRow.setPadding(0, dp(8), 0, dp(14))
        saveButton = button("Save JSON") { saveJson() }
        shareButton = button("Share") { shareJson() }
        secondRow.addView(saveButton, weighted())
        secondRow.addView(shareButton, weighted())
        root.addView(secondRow)

        root.addView(label("Probe output"))
        output = TextView(this)
        output.setTextColor(Color.rgb(185, 204, 247))
        output.textSize = 11f
        output.typeface = Typeface.MONOSPACE
        output.setTextIsSelectable(true)
        output.text = "No probe yet."
        output.setPadding(0, dp(6), 0, 0)
        root.addView(output, matchWrap())

        return scroll
    }

    private fun runProbe() {
        if (!ensureCameraPermission()) {
            setStatus("Waiting for camera permission...")
            return
        }
        setBusy(true)
        setStatus("Reading camera characteristics...")
        executor.execute {
            val result = runCatching { CameraProbe.collect(this, liveCheck = true) }
            runOnUiThread {
                setBusy(false)
                result.onSuccess { probe ->
                    val text = probe.toString(2)
                    json = text
                    output.text = text
                    val count = probe.optJSONArray("cameras")?.length() ?: 0
                    setStatus("Probe complete: $count camera(s). Send to PC or share.")
                }.onFailure { error ->
                    json = null
                    output.text = ""
                    setStatus("Probe failed: ${error.message ?: error.javaClass.simpleName}")
                }
                updateButtons()
            }
        }
    }

    private fun sendToPc() {
        val text = json ?: return
        val base = server.text.toString().trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
        server.setText(base)
        prefs.edit().putString("server", base).apply()
        setBusy(true)
        setStatus("POSTing to $base/diag ...")
        executor.execute {
            val result = runCatching { DiagUploader.post(base, text) }
            runOnUiThread {
                setBusy(false)
                result.onSuccess { body ->
                    setStatus("Sent. Server said: ${body.take(240)}")
                }.onFailure { error ->
                    setStatus("Send failed: ${error.message}")
                }
            }
        }
    }

    private fun saveJson() {
        val text = json ?: return
        runCatching {
            val dir = getExternalFilesDir(null) ?: filesDir
            dir.mkdirs()
            val file = File(dir, DiagUploader.DIAG_NAME)
            file.writeText(text)
            file
        }.onSuccess { file ->
            setStatus("Saved ${file.absolutePath}")
        }.onFailure { error ->
            setStatus("Save failed: ${error.message}")
        }
    }

    private fun shareJson() {
        val text = json ?: return
        val intent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_SUBJECT, "S21 camera capabilities")
            putExtra(Intent.EXTRA_TEXT, text)
        }
        startActivity(Intent.createChooser(intent, "Share camera probe"))
    }

    private fun ensureCameraPermission(): Boolean {
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            return true
        }
        requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA)
        return false
    }

    private fun setBusy(busy: Boolean) {
        probeButton.isEnabled = !busy
        sendButton.isEnabled = !busy && json != null
        saveButton.isEnabled = !busy && json != null
        shareButton.isEnabled = !busy && json != null
    }

    private fun updateButtons() {
        sendButton.isEnabled = json != null
        saveButton.isEnabled = json != null
        shareButton.isEnabled = json != null
    }

    private fun setStatus(text: String) {
        status.text = text
    }

    private fun label(text: String): TextView {
        val view = TextView(this)
        view.text = text
        view.setTextColor(Color.rgb(120, 130, 142))
        view.textSize = 12f
        view.setPadding(0, dp(10), 0, dp(2))
        return view
    }

    private fun button(text: String, onClick: () -> Unit): Button {
        val view = Button(this)
        view.text = text
        view.isAllCaps = false
        view.textSize = 14f
        view.gravity = Gravity.CENTER
        view.setOnClickListener { onClick() }
        return view
    }

    private fun weighted(): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            .apply { marginStart = dp(3); marginEnd = dp(3) }

    private fun matchWrap(): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        )

    private fun dp(value: Int): Int =
        (value * resources.displayMetrics.density).toInt()

    private companion object {
        const val REQ_CAMERA = 11
    }
}

