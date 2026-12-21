package com.photopipeline.capture

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.TextUtils
import android.view.Gravity
import android.view.HapticFeedbackConstants
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.PixelCopy
import android.view.ScaleGestureDetector
import android.view.TextureView
import android.view.View
import android.view.ViewConfiguration
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.PopupMenu
import android.widget.ProgressBar
import android.widget.SeekBar
import android.widget.TextView
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.ArrayDeque
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.roundToInt

class MainActivity : Activity() {

    private val handler = Handler(Looper.getMainLooper())
    private val processor = Executors.newFixedThreadPool(2)
    private val pollExecutor = Executors.newSingleThreadExecutor()
    private val pollInFlight = AtomicBoolean(false)
    private val prefs by lazy { getSharedPreferences("capture", Context.MODE_PRIVATE) }

    private lateinit var controller: CaptureController
    private lateinit var queue: UploadQueue
    private lateinit var root: FrameLayout
    private lateinit var textureView: TextureView
    private lateinit var guide: GuideOverlay
    private lateinit var flashView: View
    private lateinit var topPanel: View
    private lateinit var bottomPanel: View

    private lateinit var targetView: TextView
    private lateinit var metaView: TextView
    private lateinit var serverView: TextView
    private lateinit var countsView: TextView
    private lateinit var toastView: TextView

    private lateinit var focusWheel: FocusWheel
    private lateinit var focusAuto: Button
    private lateinit var focusLock: Button
    private lateinit var focusManual: Button

    private lateinit var zoomLabel: TextView
    private lateinit var zoomBar: SeekBar
    private lateinit var evLabel: TextView
    private lateinit var evBar: SeekBar
    private lateinit var aeLockButton: Button
    private lateinit var wbLockButton: Button
    private lateinit var torchButton: Button
    private lateinit var presetButton: Button
    private lateinit var transparentButton: Button
    private lateinit var shutter: View

    private lateinit var scaleDetector: ScaleGestureDetector
    private var touchSlop = 0
    private var touchDownX = 0f
    private var touchDownY = 0f
    private var touchMoved = false

    private var server = DiagUploader.DEFAULT_SERVER
    private var token = ""
    private var barcodeOverride = ""
    private var stageServer = ""
    private var stageToken = ""
    private var stageMode = "wash_heal"
    private var transparentItem = false
    private var directUpload = false

    private var cameraReady = false
    private var cameraError: String? = null
    private var cameraInfo: CaptureController.CameraInfo? = null
    private var resumed = false
    private var online: Boolean? = null

    private var activeBarcode = ""
    private var activeAt = ""
    private var targetMin = 5
    private var targetMax = 7
    private var targetDistinct = 0
    private var targetReady = false
    private var targetFull = false

    private var aeLock = false
    private var wbLock = false
    private var torchOn = false
    private var currentPreset = "auto"
    private var burstShots = 0
    private var lastFocusSent = -1f

    private data class Preset(
        val id: String,
        val label: String,
        val ev: Double,
        val aeLock: Boolean,
        val wbLock: Boolean,
        val torch: Boolean,
        val glass: Boolean
    )

    // Capture presets pin the phone's auto behavior for hard subjects. Glass is
    // the important one: brighten and lock so the paper stays white instead of
    // going grey, add light, and flag the part so the server stages with a
    // generous glass margin. Toggle torch off if it reflects in the glass.
    private val presets = listOf(
        Preset("auto", "Auto", 0.0, false, false, false, false),
        Preset("glass", "Glass", 0.3, true, true, true, true),
        Preset("bright", "Bright paper", 0.6, true, true, true, false),
        Preset("shiny", "Shiny", -0.3, true, true, false, false)
    )

    private fun preset(id: String): Preset? = presets.firstOrNull { it.id == id }

    private data class PendingCapture(
        val barcode: String,
        val viewWidth: Int,
        val viewHeight: Int,
        val guideLeft: Float,
        val guideTop: Float,
        val guideSide: Float,
        val context: String
    )

    private val pendingCaptures = ArrayDeque<PendingCapture>()

    private data class PendingShot(
        val jpeg: ByteArray,
        val score: Double,
        val blurry: Boolean,
        val barcode: String,
        val context: String,
        val preview: Bitmap?
    )

    private var cornerShot: PendingShot? = null
    private var cornerDeadline = 0L
    private var shotDialog: AlertDialog? = null
    private lateinit var cornerPreview: FrameLayout
    private lateinit var cornerImage: ImageView
    private lateinit var cornerBar: ProgressBar
    private val pendingShotReviews = ArrayDeque<PendingShot>()
    private val blurAlertsEnabled: Boolean by lazy { prefs.getBoolean("blur_alert", true) }
    private var lastUploadErrorAt = 0L

    // Countdown tick for the transient corner preview (2s, removes it from sight).
    private val cornerTick = object : Runnable {
        override fun run() {
            if (cornerShot == null) return
            val remain = cornerDeadline - SystemClock.uptimeMillis()
            if (remain <= 0L) {
                cornerBar.progress = 0
                onCornerTimeout()
                return
            }
            val frac = remain.toFloat() / CORNER_PREVIEW_MS.toFloat()
            cornerBar.progress = (frac * cornerBar.max).roundToInt().coerceIn(0, cornerBar.max)
            handler.postDelayed(this, 30)
        }
    }

    private val hideToast = Runnable { toastView.visibility = View.GONE }
    private val pollRunnable = Runnable { pollOnce() }
    private val burstRunnable = object : Runnable {
        override fun run() {
            if (burstShots in 1..8) {
                takePhoto()
                burstShots += 1
                handler.postDelayed(this, 430)
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(buildUi())
        hideSystemBars()

        scaleDetector = ScaleGestureDetector(this, scaleListener)
        touchSlop = ViewConfiguration.get(this).scaledTouchSlop

        queue = UploadQueue(this, queueListener)
        controller = CaptureController(this, textureView, cameraListener)
        queue.resume()
        BatchReturn.resumePending(applicationContext)

        if (hasCameraPermission()) {
            startCamera()
        } else {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA)
        }
        if (intent?.getBooleanExtra("save_preview", false) == true) {
            handler.postDelayed({ savePreview() }, 4000)
        }
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        hideSystemBars()
        loadSettings()
        if (hasCameraPermission()) startCamera()
        startPolling()
        updateTargetUi()
        BatchReturn.resumePending(applicationContext)
    }

    override fun onPause() {
        resumed = false
        handler.removeCallbacks(pollRunnable)
        handler.removeCallbacks(burstRunnable)
        handler.removeCallbacks(cornerTick)
        cornerShot?.let { shot ->
            cornerShot = null
            hideCornerPreview()
            autoAcceptShot(shot)
        }
        controller.stop()
        cameraReady = false
        super.onPause()
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        controller.stop()
        queue.shutdown()
        processor.shutdownNow()
        pollExecutor.shutdownNow()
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
            startCamera()
        } else {
            showToast("Camera permission is required.")
        }
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (keyCode == KeyEvent.KEYCODE_VOLUME_DOWN || keyCode == KeyEvent.KEYCODE_VOLUME_UP) {
            takePhoto()
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun onKeyUp(keyCode: Int, event: KeyEvent?): Boolean {
        if (keyCode == KeyEvent.KEYCODE_VOLUME_DOWN || keyCode == KeyEvent.KEYCODE_VOLUME_UP) {
            return true
        }
        return super.onKeyUp(keyCode, event)
    }

    private fun buildUi(): FrameLayout {
        root = FrameLayout(this)
        root.setBackgroundColor(Color.BLACK)

        textureView = TextureView(this)
        textureView.isClickable = true
        textureView.setOnTouchListener(previewTouchListener)
        root.addView(textureView, match())

        guide = GuideOverlay(this)
        guide.isClickable = false
        guide.isFocusable = false
        root.addView(guide, match())

        flashView = View(this)
        flashView.setBackgroundColor(Color.WHITE)
        flashView.alpha = 0f
        flashView.isClickable = false
        root.addView(flashView, match())

        topPanel = buildTopPanel().also { it.isClickable = true }
        root.addView(topPanel, topParams())

        bottomPanel = buildBottomPanel().also { it.isClickable = true }
        root.addView(bottomPanel, bottomParams())

        toastView = TextView(this)
        toastView.setTextColor(Color.rgb(220, 235, 250))
        toastView.textSize = 12f
        toastView.gravity = Gravity.CENTER
        toastView.setPadding(dp(14), dp(10), dp(14), dp(10))
        toastView.background = panel(Color.argb(230, 18, 30, 42), dp(12).toFloat())
        toastView.visibility = View.GONE
        root.addView(toastView, toastParams())

        cornerPreview = FrameLayout(this)
        cornerPreview.background = GradientDrawable().apply {
            cornerRadius = dp(12).toFloat()
            setColor(Color.rgb(16, 20, 26))
            setStroke(dp(2), Color.rgb(235, 238, 245))
        }
        cornerPreview.clipToOutline = true
        cornerPreview.isClickable = true
        cornerPreview.contentDescription = "Last photo preview"
        cornerPreview.visibility = View.GONE
        cornerImage = ImageView(this)
        cornerImage.scaleType = ImageView.ScaleType.CENTER_CROP
        cornerPreview.addView(cornerImage, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))
        cornerBar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal)
        cornerBar.max = 1000
        cornerBar.progressTintList = ColorStateList.valueOf(Color.rgb(120, 220, 150))
        cornerBar.progressBackgroundTintList = ColorStateList.valueOf(Color.argb(170, 255, 255, 255))
        cornerPreview.addView(cornerBar, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(6), Gravity.BOTTOM
        ))
        cornerPreview.setOnClickListener { openCornerShot() }
        root.addView(cornerPreview, cornerParams())

        root.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> updateLayoutInsets() }
        root.post { updateLayoutInsets() }
        return root
    }

    private fun buildTopPanel(): View {
        val panel = LinearLayout(this)
        panel.orientation = LinearLayout.VERTICAL
        panel.setPadding(dp(12), dp(8), dp(12), dp(8))
        panel.background = panel(Color.argb(200, 8, 11, 15), dp(16).toFloat())

        targetView = TextView(this)
        targetView.setTextColor(Color.rgb(238, 242, 247))
        targetView.textSize = 18f
        targetView.typeface = Typeface.DEFAULT_BOLD
        targetView.text = "No part selected"
        targetView.maxLines = 1
        targetView.ellipsize = TextUtils.TruncateAt.END
        panel.addView(targetView)

        metaView = TextView(this)
        metaView.setTextColor(Color.rgb(185, 204, 247))
        metaView.textSize = 12f
        metaView.text = "Click a part on the PC"
        metaView.maxLines = 1
        metaView.ellipsize = TextUtils.TruncateAt.END
        panel.addView(metaView)

        val statusRow = LinearLayout(this)
        statusRow.orientation = LinearLayout.HORIZONTAL
        statusRow.gravity = Gravity.CENTER_VERTICAL
        serverView = TextView(this)
        serverView.setTextColor(Color.rgb(154, 166, 178))
        serverView.textSize = 10f
        serverView.text = "Connecting"
        serverView.maxLines = 1
        serverView.ellipsize = TextUtils.TruncateAt.END
        statusRow.addView(serverView, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        countsView = TextView(this)
        countsView.setTextColor(Color.rgb(154, 166, 178))
        countsView.textSize = 10f
        countsView.text = "Sent 0 • Queued 0 • Failed 0"
        countsView.maxLines = 1
        statusRow.addView(countsView)
        panel.addView(statusRow)

        val presetRow = LinearLayout(this)
        presetRow.orientation = LinearLayout.HORIZONTAL
        presetRow.setPadding(0, dp(6), 0, 0)
        presetButton = chip("Preset: Auto", false) { showPresetMenu() }
        presetButton.textSize = 12f
        presetRow.addView(presetButton, weightedHeight(40))
        transparentButton = chip("Transparent", false) { toggleTransparent() }
        transparentButton.textSize = 12f
        presetRow.addView(transparentButton, weightedHeight(40))
        panel.addView(presetRow)

        val modeRow = LinearLayout(this)
        modeRow.orientation = LinearLayout.HORIZONTAL
        modeRow.setPadding(0, dp(4), 0, dp(4))
        focusAuto = segButton("AUTO") { controller.setAutoFocus(); updateModeButtons() }
        focusLock = segButton("LOCK") { controller.setFocusLock(); syncFocusUi() }
        focusManual = segButton("MANUAL") {
            controller.setManualFocus(focusWheel.diopter())
            lastFocusSent = focusWheel.diopter()
            updateModeButtons()
        }
        modeRow.addView(focusAuto, weightedHeight(44))
        modeRow.addView(focusLock, weightedHeight(44))
        modeRow.addView(focusManual, weightedHeight(44))
        panel.addView(modeRow)

        focusWheel = FocusWheel(this)
        focusWheel.layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            dp(104)
        )
        focusWheel.onStart = { switchToManualFromWheel() }
        focusWheel.onChange = { progress -> applyWheelFocus(progress, false) }
        focusWheel.onEnd = { applyWheelFocus(focusWheel.progress(), true) }
        panel.addView(focusWheel)

        return panel
    }

    private fun buildBottomPanel(): View {
        val panel = LinearLayout(this)
        panel.orientation = LinearLayout.VERTICAL
        panel.setPadding(dp(12), dp(6), dp(12), dp(6))
        panel.background = panel(Color.argb(215, 8, 11, 15), dp(16).toFloat())

        val zoomRow = LinearLayout(this)
        zoomRow.orientation = LinearLayout.HORIZONTAL
        zoomRow.gravity = Gravity.CENTER_VERTICAL
        zoomLabel = TextView(this)
        zoomLabel.setTextColor(Color.rgb(238, 242, 247))
        zoomLabel.textSize = 16f
        zoomLabel.typeface = Typeface.DEFAULT_BOLD
        zoomLabel.text = "1.0x"
        zoomLabel.width = dp(64)
        zoomRow.addView(zoomLabel)
        zoomBar = seekBar()
        zoomBar.max = 1000
        zoomRow.addView(zoomBar, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        val resetZoom = chip("1x", false) { resetZoom() }
        zoomRow.addView(resetZoom, LinearLayout.LayoutParams(dp(48), dp(38)))
        panel.addView(zoomRow)

        val evRow = LinearLayout(this)
        evRow.orientation = LinearLayout.HORIZONTAL
        evRow.gravity = Gravity.CENTER_VERTICAL
        evLabel = TextView(this)
        evLabel.setTextColor(Color.rgb(185, 204, 247))
        evLabel.textSize = 12f
        evLabel.text = "+0.0 EV"
        evLabel.width = dp(66)
        evRow.addView(evLabel)
        evBar = seekBar()
        evBar.max = 1
        evRow.addView(evBar, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        panel.addView(evRow)

        val toggleRow = LinearLayout(this)
        toggleRow.orientation = LinearLayout.HORIZONTAL
        toggleRow.setPadding(0, dp(6), 0, dp(6))
        aeLockButton = chip("AE-L", false) { toggleAeLock() }
        wbLockButton = chip("WB-L", false) { toggleWbLock() }
        torchButton = chip("Torch", false) { toggleTorch() }
        toggleRow.addView(aeLockButton, weightedHeight(40))
        toggleRow.addView(wbLockButton, weightedHeight(40))
        toggleRow.addView(torchButton, weightedHeight(40))
        panel.addView(toggleRow)

        val shutterRow = FrameLayout(this)
        val settings = chip("Settings", false) {
            startActivity(Intent(this, SettingsActivity::class.java))
        }
        val settingsParams = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            dp(44),
            Gravity.START or Gravity.CENTER_VERTICAL
        )
        settingsParams.marginStart = dp(8)
        shutterRow.addView(settings, settingsParams)

        val statusChip = chip("Status", false) {
            startActivity(Intent(this, StatusActivity::class.java))
        }
        val statusParams = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            dp(44),
            Gravity.END or Gravity.CENTER_VERTICAL
        )
        statusParams.marginEnd = dp(8)
        shutterRow.addView(statusChip, statusParams)

        shutter = View(this)
        shutter.background = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(Color.rgb(245, 247, 250))
            setStroke(dp(3), Color.argb(220, 30, 36, 44))
        }
        shutter.contentDescription = "Shutter"
        shutter.isClickable = true
        shutter.setOnTouchListener(shutterListener)
        val shutterParams = FrameLayout.LayoutParams(dp(84), dp(84), Gravity.CENTER)
        shutterRow.addView(shutter, shutterParams)
        panel.addView(shutterRow, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            dp(88)
        ))

        zoomBar.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(bar: SeekBar, progress: Int, fromUser: Boolean) {
                val info = cameraInfo ?: return
                if (!fromUser || info.maxZoom <= 1.001f) return
                val value = 1f + (progress / 1000f) * (info.maxZoom - 1f)
                controller.setZoom(value)
                updateZoomUi()
            }

            override fun onStartTrackingTouch(bar: SeekBar) = Unit
            override fun onStopTrackingTouch(bar: SeekBar) = Unit
        })

        evBar.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(bar: SeekBar, progress: Int, fromUser: Boolean) {
                val info = cameraInfo ?: return
                if (!fromUser) return
                controller.setEvIndex(info.evMin + progress)
                updateEvLabel()
                markCustom()
            }

            override fun onStartTrackingTouch(bar: SeekBar) = Unit
            override fun onStopTrackingTouch(bar: SeekBar) = Unit
        })

        return panel
    }

    private val scaleListener = object : ScaleGestureDetector.SimpleOnScaleGestureListener() {
        override fun onScale(detector: ScaleGestureDetector): Boolean {
            val info = cameraInfo ?: return true
            if (info.maxZoom <= 1.001f) return true
            val next = (controller.zoomValue() * detector.scaleFactor).coerceIn(1f, info.maxZoom)
            controller.setZoom(next)
            updateZoomUi()
            return true
        }
    }

    private val previewTouchListener = View.OnTouchListener { _, event ->
        scaleDetector.onTouchEvent(event)
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                touchDownX = event.x
                touchDownY = event.y
                touchMoved = false
            }
            MotionEvent.ACTION_POINTER_DOWN -> touchMoved = true
            MotionEvent.ACTION_MOVE -> {
                if (abs(event.x - touchDownX) > touchSlop || abs(event.y - touchDownY) > touchSlop) {
                    touchMoved = true
                }
            }
            MotionEvent.ACTION_UP -> {
                if (!touchMoved && !scaleDetector.isInProgress) {
                    guide.showFocus(event.x, event.y)
                    controller.tapToFocus(event.x, event.y)
                    textureView.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY)
                }
            }
        }
        true
    }

    private val shutterListener = View.OnTouchListener { view, event ->
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                view.alpha = 0.72f
                if (activeBarcode.isBlank() || !cameraReady) {
                    takePhoto()
                    burstShots = 0
                    return@OnTouchListener true
                }
                burstShots = 1
                takePhoto()
                handler.postDelayed(burstRunnable, 430)
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                view.alpha = 1f
                burstShots = 0
                handler.removeCallbacks(burstRunnable)
            }
        }
        true
    }

    private val cameraListener = object : CaptureController.Listener {
        override fun onCameraReady(info: CaptureController.CameraInfo) {
            runOnUiThread {
                cameraReady = true
                cameraError = null
                cameraInfo = info
                AppLog.i(
                    "camera",
                    "ready id=${info.cameraId} preview=${info.previewSize} jpeg=${info.jpegSize} " +
                        "sensor=${info.sensorOrientation} maxZoom=${info.maxZoom}"
                )
                applyCameraInfo(info)
            }
        }

        override fun onCameraError(message: String) {
            runOnUiThread {
                cameraReady = false
                cameraError = message
                AppLog.e("camera", message)
                showToast(message)
                updateTargetUi()
            }
        }

        override fun onJpegCaptured(jpeg: ByteArray, raw: JSONObject) {
            val pending = synchronized(pendingCaptures) {
                if (pendingCaptures.isEmpty()) null else pendingCaptures.removeFirst()
            } ?: currentPendingCapture()
            // Use the barcode that was latched at shutter press. The live
            // activeBarcode can already be the NEXT part the operator scanned
            // (scan poll + JPEG delivery latency), which would mis-tag this shot.
            // Only fall back to the live value when the latched one is blank.
            val barcode = (pending.barcode.ifBlank { activeBarcode }).trim()
            if (barcode.isBlank()) {
                runOnUiThread { showToast("Frame dropped: no barcode") }
                return
            }
            val context = runCatching {
                JSONObject(pending.context).put("raw", raw).toString()
            }.getOrDefault(pending.context)
            processor.execute {
                val processed = runCatching {
                    ImageProcessor.process(
                        jpeg,
                        pending.viewWidth,
                        pending.viewHeight,
                        pending.guideLeft,
                        pending.guideTop,
                        pending.guideSide
                    )
                }.getOrElse { jpeg }
                // Instant local blur check: a soft shot must not silently upload.
                val blurScore = if (blurAlertsEnabled) {
                    runCatching { BlurEstimator.score(processed) }.getOrDefault(Double.MAX_VALUE)
                } else {
                    Double.MAX_VALUE
                }
                val blurry = blurScore < BlurEstimator.ALERT_THRESHOLD
                val preview = runCatching { BlurEstimator.preview(processed) }.getOrNull()
                val shot = PendingShot(processed, blurScore, blurry, barcode, context, preview)
                runOnUiThread { presentShot(shot) }
            }
        }
    }

    private val queueListener = object : UploadQueue.Listener {
        override fun onQueueChanged(state: UploadQueue.State) {
            updateCounts(state)
        }

        override fun onUploaded(response: JSONObject, elapsedMs: Long) {
            val frame = response.optString("frameId").ifBlank { "frame" }
            val quality = response.optJSONObject("quality")
            val verdict = quality?.optString("verdict").orEmpty()
            val score = quality?.optDouble("sharpness", -1.0) ?: -1.0
            val suffix = when {
                verdict.isBlank() -> ""
                score >= 0 -> String.format(Locale.US, " • %s %.0f", verdict, score)
                else -> " • $verdict"
            }
            showToast("Sent $frame in ${elapsedMs}ms$suffix", warn = verdict == "retake")
            AppLog.i("upload", "sent frame=$frame in ${elapsedMs}ms$suffix")
        }

        override fun onUploadFailed(message: String) {
            AppLog.e("upload", message)
            val now = SystemClock.elapsedRealtime()
            if (now - lastUploadErrorAt > 4000) {
                lastUploadErrorAt = now
                showToast(message)
            }
        }
    }

    private fun applyCameraInfo(info: CaptureController.CameraInfo) {
        focusWheel.setRange(info.minFocusDiopters)
        val currentFocus = controller.manualFocusValue()
        val initialProgress = if (info.minFocusDiopters > 0f && currentFocus > 0f) {
            (currentFocus / info.minFocusDiopters).coerceIn(0f, 1f)
        } else {
            0.2f
        }
        focusWheel.setProgress(initialProgress)
        lastFocusSent = currentFocus
        updateModeButtons()

        zoomBar.isEnabled = info.maxZoom > 1.001f
        zoomBar.progress = 0
        updateZoomUi()

        evBar.isEnabled = true
        evBar.max = (info.evMax - info.evMin).coerceAtLeast(1)
        evBar.progress = (controller.evIndexValue() - info.evMin).coerceIn(0, evBar.max)
        updateEvLabel()

        torchButton.isEnabled = info.torchAvailable
        torchButton.alpha = if (info.torchAvailable) 1f else 0.4f

        preset(currentPreset)?.let { applyPreset(it, announce = false) }

        updateTargetUi()
    }

    private fun startCamera() {
        if (!hasCameraPermission()) return
        cameraReady = false
        cameraError = null
        updateTargetUi()
        controller.start()
    }

    private fun loadSettings() {
        server = (prefs.getString("server", DiagUploader.DEFAULT_SERVER) ?: DiagUploader.DEFAULT_SERVER)
            .trim().ifEmpty { DiagUploader.DEFAULT_SERVER }
        token = prefs.getString("token", "") ?: ""
        stageServer = DiagUploader.stageServer(prefs.getString("stage_server", ""))
        stageToken = prefs.getString("stage_token", "") ?: ""
        stageMode = (prefs.getString("stage_mode", "wash_heal") ?: "wash_heal").trim().ifBlank { "wash_heal" }
        transparentItem = prefs.getBoolean("transparent", false)
        directUpload = prefs.getBoolean("direct_upload", false)
        barcodeOverride = prefs.getString("barcode", "") ?: ""
        if (barcodeOverride.isNotBlank()) {
            activeBarcode = barcodeOverride
            activeAt = ""
            targetMin = 0
            targetMax = 0
            targetDistinct = 0
            targetReady = false
            targetFull = false
        }
        currentPreset = prefs.getString("preset", "auto") ?: "auto"
        val savedPreset = preset(currentPreset)
        if (savedPreset != null) {
            presetButton.text = "Preset: ${savedPreset.label}"
            styleToggle(presetButton, savedPreset.id != "auto")
        } else {
            presetButton.text = "Preset: Custom"
            styleToggle(presetButton, true)
        }
        updateServerView()
        updateTargetUi()
        updateToggleUi()
    }

    private fun startPolling() {
        handler.removeCallbacks(pollRunnable)
        handler.post(pollRunnable)
    }

    private fun pollOnce() {
        if (!resumed) return
        if (!pollInFlight.compareAndSet(false, true)) return
        val base = server
        val secret = token
        pollExecutor.execute {
            val result = runCatching {
                val selection = ServerClient.getJson(base, "/api/selection", secret)
                val items = ServerClient.getJson(base, "/api/items", secret)
                parseTarget(selection, items)
            }
            runOnUiThread {
                pollInFlight.set(false)
                if (!resumed) return@runOnUiThread
                result.onSuccess {
                    online = true
                    applyTarget(it)
                }.onFailure {
                    online = false
                    updateServerView()
                }
                updateTargetUi()
                if (resumed) handler.postDelayed(pollRunnable, 700)
            }
        }
    }

    private data class TargetState(
        val active: String,
        val activeAt: String,
        val min: Int,
        val max: Int,
        val distinct: Int,
        val ready: Boolean,
        val full: Boolean
    )

    private fun parseTarget(selection: JSONObject, items: JSONObject): TargetState {
        val active = selection.optString("active").ifBlank { items.optString("active") }
        val activeAt = selection.optString("activeAt").ifBlank { items.optString("activeAt") }
        var min = 5
        var maxPhotos = 7
        var distinct = 0
        var ready = false
        var full = false
        if (active.isNotBlank()) {
            val array = items.optJSONArray("items")
            if (array != null) {
                for (i in 0 until array.length()) {
                    val item = array.optJSONObject(i) ?: continue
                    if (item.optString("barcode") != active) continue
                    val target = item.optJSONObject("photoTarget")
                    if (target != null) {
                        min = target.optInt("min", 5)
                        maxPhotos = target.optInt("max", 7)
                        distinct = target.optInt("distinct", 0)
                        ready = target.optBoolean("ready", false)
                        full = target.optBoolean("full", false)
                    } else {
                        distinct = item.optJSONArray("frames")?.length() ?: 0
                    }
                    break
                }
            }
        }
        return TargetState(active, activeAt, min, maxPhotos, distinct, ready, full)
    }

    private fun applyTarget(target: TargetState) {
        val serverActive = target.active
        activeBarcode = barcodeOverride.ifBlank { serverActive }
        val statsApply = barcodeOverride.isBlank() || barcodeOverride == serverActive
        if (statsApply) {
            activeAt = target.activeAt
            targetMin = target.min
            targetMax = target.max
            targetDistinct = target.distinct
            targetReady = target.ready
            targetFull = target.full
        } else {
            activeAt = ""
            targetMin = 0
            targetMax = 0
            targetDistinct = 0
            targetReady = false
            targetFull = false
        }
        updateServerView()
    }

    private fun updateServerView() {
        val host = ServerClient.normalize(server)
        val state = when (online) {
            true -> "● Online"
            false -> "● Offline"
            null -> "● Connecting"
        }
        val color = when (online) {
            true -> Color.rgb(120, 240, 170)
            false -> Color.rgb(255, 150, 150)
            null -> Color.rgb(154, 166, 178)
        }
        serverView.text = "$state • $host"
        serverView.setTextColor(color)
    }

    private fun updateTargetUi() {
        val hasTarget = activeBarcode.isNotBlank()
        targetView.text = if (hasTarget) activeBarcode else "No part selected"
        val error = cameraError
        if (error != null) {
            metaView.text = error
            metaView.setTextColor(Color.rgb(255, 150, 150))
        } else {
            metaView.setTextColor(Color.rgb(185, 204, 247))
            if (!hasTarget) {
                metaView.text = "Click a part on the PC"
            } else if (targetMax == 0 && targetMin == 0) {
                metaView.text = "barcode override • ${ago(activeAt)}"
            } else {
                val progress = "$targetDistinct/$targetMax photos"
                val hint = when {
                    targetReady -> "ready"
                    targetFull -> "full"
                    targetDistinct < targetMin -> "need ${targetMin - targetDistinct} more"
                    else -> "over"
                }
                metaView.text = "$progress • $hint • ${ago(activeAt)}"
            }
        }
        shutter.isEnabled = hasTarget && cameraReady
        shutter.alpha = if (shutter.isEnabled) 1f else 0.5f

        val focusCapable = cameraReady && (cameraInfo?.minFocusDiopters ?: 0f) > 0f
        focusWheel.isEnabled = focusCapable
        focusAuto.isEnabled = cameraReady
        focusLock.isEnabled = focusCapable
        focusManual.isEnabled = focusCapable
        if (!cameraReady) {
            zoomBar.isEnabled = false
            evBar.isEnabled = false
        }
    }

    private fun updateCounts(state: UploadQueue.State) {
        val parts = mutableListOf(
            "Sent ${state.sent}",
            "Queued ${state.queued}",
            "Failed ${state.failed}"
        )
        if (state.lastMs > 0) {
            parts.add("${state.lastMs}ms/srv ${state.lastServerMs}ms")
        }
        countsView.text = parts.joinToString(" • ")
    }

    private fun updateZoomUi() {
        val info = cameraInfo ?: return
        zoomLabel.text = String.format(Locale.US, "%.1fx", controller.zoomValue())
        val max = info.maxZoom
        if (max > 1.001f) {
            val progress = ((controller.zoomValue() - 1f) / (max - 1f) * 1000f).roundToInt()
            zoomBar.progress = progress.coerceIn(0, 1000)
        }
    }

    private fun updateEvLabel() {
        evLabel.text = String.format(Locale.US, "%+.1f EV", controller.evValue())
    }

    private fun resetZoom() {
        controller.setZoom(1f)
        updateZoomUi()
    }

    private fun switchToManualFromWheel() {
        val info = cameraInfo ?: return
        if (info.minFocusDiopters <= 0f) return
        if (controller.focusModeName() != "MANUAL") {
            controller.setManualFocus(focusWheel.diopter())
            lastFocusSent = focusWheel.diopter()
            updateModeButtons()
        }
    }

    private fun applyWheelFocus(progress: Float, force: Boolean) {
        val info = cameraInfo ?: return
        if (info.minFocusDiopters <= 0f) return
        val diopters = progress * info.minFocusDiopters
        val threshold = (info.minFocusDiopters * 0.002f).coerceAtLeast(0.001f)
        if (!force && abs(diopters - lastFocusSent) < threshold) return
        lastFocusSent = diopters
        controller.setManualFocus(diopters)
        updateModeButtons()
    }

    private fun syncFocusUi() {
        val info = cameraInfo
        if (info != null && info.minFocusDiopters > 0f) {
            val fraction = (controller.manualFocusValue() / info.minFocusDiopters).coerceIn(0f, 1f)
            focusWheel.setProgress(fraction)
            lastFocusSent = controller.manualFocusValue()
        }
        updateModeButtons()
    }

    private fun updateModeButtons() {
        val mode = runCatching { controller.focusModeName() }.getOrDefault("AUTO")
        val capable = cameraReady && (cameraInfo?.minFocusDiopters ?: 0f) > 0f
        styleSeg(focusAuto, mode == "AUTO")
        styleSeg(focusLock, mode == "LOCK")
        styleSeg(focusManual, mode == "MANUAL")
        focusAuto.isEnabled = cameraReady
        focusLock.isEnabled = capable
        focusManual.isEnabled = capable
    }

    private fun showPresetMenu() {
        val popup = PopupMenu(this, presetButton)
        presets.forEachIndexed { index, preset ->
            popup.menu.add(0, index, index, preset.label).apply {
                isCheckable = true
                isChecked = preset.id == currentPreset
            }
        }
        popup.setOnMenuItemClickListener { item ->
            applyPreset(presets[item.itemId])
            true
        }
        popup.show()
    }

    private fun applyPreset(preset: Preset, announce: Boolean = true) {
        currentPreset = preset.id
        aeLock = preset.aeLock
        wbLock = preset.wbLock
        torchOn = preset.torch && (cameraInfo?.torchAvailable ?: false)
        controller.setAeLock(aeLock)
        controller.setWbLock(wbLock)
        controller.setTorch(torchOn)
        controller.setAutoFocus()
        cameraInfo?.let { info ->
            val step = if (info.evStep > 0.0) info.evStep else 0.1
            controller.setEvIndex((preset.ev / step).roundToInt())
            evBar.progress = (controller.evIndexValue() - info.evMin).coerceIn(0, evBar.max)
        }
        updateEvLabel()
        updateToggleUi()
        updateModeButtons()
        presetButton.text = "Preset: ${preset.label}"
        styleToggle(presetButton, preset.id != "auto")
        prefs.edit().putString("preset", preset.id).apply()
        if (preset.glass) flagItemGlass(true)
        if (announce) showToast("Preset: ${preset.label}")
    }

    /** A manual tweak no longer matches a named preset. */
    private fun markCustom() {
        if (currentPreset == "manual") return
        currentPreset = "manual"
        presetButton.text = "Preset: Custom"
        styleToggle(presetButton, true)
        prefs.edit().putString("preset", "manual").apply()
    }

    private fun updateToggleUi() {
        aeLockButton.text = if (aeLock) "AE-L ON" else "AE-L"
        wbLockButton.text = if (wbLock) "WB-L ON" else "WB-L"
        torchButton.text = if (torchOn) "Torch ON" else "Torch"
        transparentButton.text = if (transparentItem) "Transparent ON" else "Transparent"
        styleToggle(aeLockButton, aeLock)
        styleToggle(wbLockButton, wbLock)
        styleToggle(torchButton, torchOn)
        styleToggle(transparentButton, transparentItem)
    }

    /** Transparent items stage with heal/clone, never a cut-out. */
    private fun toggleTransparent() {
        transparentItem = !transparentItem
        prefs.edit().putBoolean("transparent", transparentItem).apply()
        updateToggleUi()
        flagItemTransparent(transparentItem)
        showToast(if (transparentItem) "Transparent: keeps the real background" else "Transparent off")
    }

    private fun flagItemTransparent(transparent: Boolean) {
        val barcode = activeBarcode.trim()
        if (barcode.isEmpty()) return
        val base = server
        val secret = token
        val path = "/api/items/${java.net.URLEncoder.encode(barcode, "UTF-8")}/transparent"
        val body = JSONObject().put("transparent", transparent).put("restage", false)
        pollExecutor.execute {
            runCatching { ServerClient.postJson(base, path, secret, body) }
        }
    }

    /** Best-effort: tell the server this part is glass so it stages gently. */
    private fun flagItemGlass(glass: Boolean) {
        val barcode = activeBarcode.trim()
        if (barcode.isEmpty()) return
        val base = server
        val secret = token
        val path = "/api/items/${java.net.URLEncoder.encode(barcode, "UTF-8")}/glass"
        pollExecutor.execute {
            runCatching { ServerClient.postJson(base, path, secret, JSONObject().put("glass", glass)) }
        }
    }

    private fun toggleAeLock() {
        aeLock = !aeLock
        controller.setAeLock(aeLock)
        updateToggleUi()
        markCustom()
    }

    private fun toggleWbLock() {
        wbLock = !wbLock
        controller.setWbLock(wbLock)
        updateToggleUi()
        markCustom()
    }

    private fun toggleTorch() {
        torchOn = !torchOn
        controller.setTorch(torchOn)
        updateToggleUi()
        markCustom()
    }

    private fun currentPendingCapture(): PendingCapture {
        val rect = guide.guideRect(textureView.width, textureView.height)
        return PendingCapture(
            activeBarcode,
            textureView.width,
            textureView.height,
            rect.left,
            rect.top,
            rect.width(),
            captureContextJson()
        )
    }

    private fun captureContextJson(): String {
        val info = cameraInfo
        val context = JSONObject()
        context.put("schemaVersion", 1)
        context.put("capturedAt", java.time.Instant.now().toString())
        context.put("appVersion", "0.1.0")
        context.put(
            "device",
            JSONObject()
                .put("manufacturer", Build.MANUFACTURER)
                .put("brand", Build.BRAND)
                .put("model", Build.MODEL)
                .put("device", Build.DEVICE)
                .put("androidSdk", Build.VERSION.SDK_INT)
                .put("androidRelease", Build.VERSION.RELEASE)
        )
        val camera = JSONObject()
            .put("id", info?.cameraId ?: "")
            .put("sensorOrientation", info?.sensorOrientation ?: 0)
        info?.let {
            camera.put("preview", "${it.previewSize.width}x${it.previewSize.height}")
            camera.put("jpeg", "${it.jpegSize.width}x${it.jpegSize.height}")
            camera.put("maxZoom", it.maxZoom.toDouble())
            camera.put("minFocusDiopters", it.minFocusDiopters.toDouble())
        }
        context.put("camera", camera)
        context.put(
            "settings",
            JSONObject()
                .put("zoom", controller.zoomValue().toDouble())
                .put("focusDiopters", controller.manualFocusValue().toDouble())
                .put("focusMode", controller.focusModeName())
                .put("evIndex", controller.evIndexValue())
                .put("evValue", controller.evValue())
                .put("aeLock", aeLock)
                .put("wbLock", wbLock)
                .put("torch", torchOn)
        )
        val activePreset = preset(currentPreset)
        context.put(
            "preset",
            JSONObject()
                .put("source", currentPreset)
                .put("label", activePreset?.label ?: "Custom")
                .put("version", 1)
                .put("evTarget", activePreset?.ev ?: controller.evValue())
                .put("aeLock", aeLock)
                .put("wbLock", wbLock)
                .put("torch", torchOn)
                .put("glass", currentPreset == "glass")
        )
        val rect = guide.guideRect(textureView.width, textureView.height)
        context.put(
            "framing",
            JSONObject()
                .put("viewWidth", textureView.width)
                .put("viewHeight", textureView.height)
                .put("guideLeft", rect.left.toDouble())
                .put("guideTop", rect.top.toDouble())
                .put("guideSide", rect.width().toDouble())
        )
        context.put("overrides", org.json.JSONArray())
        return context.toString()
    }

    private fun takePhoto() {
        val barcode = activeBarcode.trim()
        if (barcode.isEmpty()) {
            showToast("No part selected. Click a part on the PC first.")
            return
        }
        if (!cameraReady) {
            showToast("Camera is not ready yet.")
            return
        }
        val rect = guide.guideRect(textureView.width, textureView.height)
        val context = captureContextJson()
        synchronized(pendingCaptures) {
            pendingCaptures.addLast(
                PendingCapture(
                    barcode,
                    textureView.width,
                    textureView.height,
                    rect.left,
                    rect.top,
                    rect.width(),
                    context
                )
            )
        }
        if (!controller.takePicture()) {
            synchronized(pendingCaptures) {
                if (pendingCaptures.isNotEmpty()) pendingCaptures.removeLast()
            }
            showToast("Capture failed.")
            return
        }
        flashView.animate().cancel()
        flashView.alpha = 0.55f
        flashView.animate().alpha(0f).setDuration(220).start()
        textureView.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY)
    }

    private fun showToast(text: String, warn: Boolean = false) {
        toastView.text = text
        toastView.setTextColor(if (warn) Color.rgb(255, 190, 190) else Color.rgb(220, 235, 250))
        toastView.background = panel(
            if (warn) Color.argb(235, 58, 22, 26) else Color.argb(230, 18, 30, 42),
            dp(12).toFloat()
        )
        toastView.visibility = View.VISIBLE
        handler.removeCallbacks(hideToast)
        handler.postDelayed(hideToast, 2600)
    }

    private fun enqueueCapture(jpeg: ByteArray, barcode: String, context: String) {
        queue.enqueue(
            jpeg, barcode, server, token, context, stageServer, stageToken,
            stageMode, transparentItem, directUpload
        )
        runOnUiThread { showToast("Queued ${jpeg.size / 1024} KB") }
    }

    /**
     * Show a new shot as a small corner thumbnail with a 2s countdown bar.
     * When the bar empties the thumbnail disappears from sight; a clear shot is
     * auto-accepted, a blurry shot opens the Retake/Accept review instead.
     */
    private fun presentShot(shot: PendingShot) {
        cornerShot?.let { previous ->
            if (previous.blurry) pendingShotReviews.addLast(previous)
            else autoAcceptShot(previous)
        }
        cornerShot = shot
        cornerImage.setImageBitmap(shot.preview)
        cornerBar.max = 1000
        cornerBar.progress = 1000
        cornerPreview.visibility = View.VISIBLE
        cornerDeadline = SystemClock.uptimeMillis() + CORNER_PREVIEW_MS
        handler.removeCallbacks(cornerTick)
        handler.post(cornerTick)
    }

    private fun hideCornerPreview() {
        handler.removeCallbacks(cornerTick)
        cornerPreview.visibility = View.GONE
        cornerImage.setImageDrawable(null)
    }

    private fun autoAcceptShot(shot: PendingShot) {
        processor.execute { enqueueCapture(shot.jpeg, shot.barcode, shot.context) }
    }

    private fun onCornerTimeout() {
        val shot = cornerShot ?: return
        cornerShot = null
        hideCornerPreview()
        if (shot.blurry) openShotReview(shot) else autoAcceptShot(shot)
    }

    private fun openCornerShot() {
        val shot = cornerShot ?: return
        cornerShot = null
        hideCornerPreview()
        openShotReview(shot)
    }

    private fun openShotReview(shot: PendingShot) {
        if (shotDialog != null) {
            pendingShotReviews.addLast(shot)
            return
        }
        showShotReviewDialog(shot)
    }

    /** Large preview with Retake / Accept for a shot held in the corner popup. */
    private fun showShotReviewDialog(shot: PendingShot) {
        val density = resources.displayMetrics.density
        val pad = (16 * density).roundToInt()
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        val image = ImageView(this).apply {
            setImageBitmap(shot.preview)
            adjustViewBounds = true
            scaleType = ImageView.ScaleType.FIT_CENTER
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                (360 * density).roundToInt()
            )
        }
        val note = TextView(this).apply {
            text = if (shot.blurry) {
                String.format(
                    Locale.US,
                    "Sharpness %.0f (alert below %.0f). Retake this shot?",
                    shot.score,
                    BlurEstimator.ALERT_THRESHOLD
                )
            } else {
                "Retake this shot or accept it to upload."
            }
            textSize = 13f
            setPadding(0, (10 * density).roundToInt(), 0, 0)
        }
        column.addView(image)
        column.addView(note)
        val dialog = AlertDialog.Builder(this)
            .setTitle((if (shot.blurry) "Blurry shot - " else "Review shot - ") + shot.barcode)
            .setView(column)
            .setCancelable(false)
            .setPositiveButton("Accept") { _, _ ->
                processor.execute { enqueueCapture(shot.jpeg, shot.barcode, shot.context) }
            }
            .setNegativeButton("Retake") { _, _ ->
                showToast("Retake - adjust and shoot again", warn = true)
            }
            .create()
        dialog.setOnDismissListener {
            if (shotDialog === dialog) shotDialog = null
            if (pendingShotReviews.isNotEmpty() && shotDialog == null) {
                val next = pendingShotReviews.removeFirst()
                handler.post { openShotReview(next) }
            }
        }
        shotDialog = dialog
        dialog.show()
    }

    private fun updateLayoutInsets() {
        if (topPanel.height == 0 || bottomPanel.height == 0 || root.height == 0) return
        val top = topPanel.bottom + dp(10)
        val bottom = (root.height - bottomPanel.top) + dp(10)
        guide.setInsets(top, bottom)
        val params = toastView.layoutParams as? FrameLayout.LayoutParams ?: return
        val wanted = bottomPanel.height + dp(12)
        if (params.bottomMargin != wanted) {
            params.bottomMargin = wanted
            toastView.layoutParams = params
        }
        val cornerParams = cornerPreview.layoutParams as? FrameLayout.LayoutParams
        if (cornerParams != null && cornerParams.topMargin != top) {
            cornerParams.topMargin = top
            cornerParams.marginEnd = dp(12)
            cornerPreview.layoutParams = cornerParams
        }
    }

    private fun hasCameraPermission(): Boolean =
        checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun hideSystemBars() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
            window.insetsController?.let { controller ->
                controller.hide(WindowInsets.Type.systemBars())
                controller.systemBarsBehavior =
                    WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                    or View.SYSTEM_UI_FLAG_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                )
        }
    }

    @Suppress("DEPRECATION")
    private fun savePreview() {
        val width = textureView.width
        val height = textureView.height
        if (width <= 0 || height <= 0) return
        runCatching {
            textureView.bitmap?.let { texture ->
                val textureFile = File(getExternalFilesDir(null), "preview-texture.png")
                FileOutputStream(textureFile).use { texture.compress(Bitmap.CompressFormat.PNG, 100, it) }
            }
        }
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        PixelCopy.request(window, bitmap, { result ->
            if (result == PixelCopy.SUCCESS) {
                val file = File(getExternalFilesDir(null), "preview.png")
                FileOutputStream(file).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
                showToast("Saved preview")
            } else {
                showToast("PixelCopy failed: $result")
            }
        }, handler)
    }

    private fun ago(iso: String): String {
        if (iso.isBlank()) return "changed time unknown"
        val then = try {
            java.time.Instant.parse(iso).toEpochMilli()
        } catch (_: Exception) {
            return "changed time unknown"
        }
        val secs = max(0, ((System.currentTimeMillis() - then) / 1000).toInt())
        return when {
            secs < 2 -> "changed just now"
            secs < 60 -> "changed ${secs}s ago"
            secs < 3600 -> "changed ${secs / 60}m ago"
            secs < 86400 -> "changed ${secs / 3600}h ago"
            else -> "changed ${secs / 86400}d ago"
        }
    }

    private fun segButton(text: String, onClick: () -> Unit): Button = Button(this).apply {
        this.text = text
        isAllCaps = false
        textSize = 11f
        setTextColor(Color.rgb(238, 242, 247))
        background = segBackground(false)
        minWidth = 0
        minimumWidth = 0
        minHeight = 0
        minimumHeight = 0
        setPadding(dp(4), dp(6), dp(4), dp(6))
        setOnClickListener { onClick() }
    }

    private fun chip(text: String, active: Boolean, onClick: () -> Unit): Button = Button(this).apply {
        this.text = text
        isAllCaps = false
        textSize = 11f
        setTextColor(Color.rgb(238, 242, 247))
        background = toggleBackground(active)
        minWidth = 0
        minimumWidth = 0
        minHeight = 0
        minimumHeight = 0
        setPadding(dp(6), dp(4), dp(6), dp(4))
        setOnClickListener { onClick() }
    }

    private fun styleSeg(button: Button, active: Boolean) {
        button.background = segBackground(active)
    }

    private fun styleToggle(button: Button, active: Boolean) {
        button.background = toggleBackground(active)
    }

    private fun segBackground(active: Boolean): GradientDrawable = GradientDrawable().apply {
        cornerRadius = dp(10).toFloat()
        setColor(if (active) Color.rgb(47, 122, 85) else Color.argb(120, 36, 42, 50))
        setStroke(dp(1), Color.argb(if (active) 160 else 80, 200, 210, 220))
    }

    private fun toggleBackground(active: Boolean): GradientDrawable = GradientDrawable().apply {
        cornerRadius = dp(8).toFloat()
        setColor(if (active) Color.rgb(47, 122, 85) else Color.argb(130, 36, 42, 50))
        setStroke(dp(1), Color.argb(90, 200, 210, 220))
    }

    private fun seekBar(): SeekBar = SeekBar(this).apply {
        progressTintList = ColorStateList.valueOf(Color.rgb(120, 200, 255))
        thumbTintList = ColorStateList.valueOf(Color.rgb(220, 235, 250))
        progressBackgroundTintList = ColorStateList.valueOf(Color.argb(120, 120, 130, 142))
    }

    private fun panel(color: Int, radius: Float): GradientDrawable = GradientDrawable().apply {
        cornerRadius = radius
        setColor(color)
    }

    private fun match(): FrameLayout.LayoutParams = FrameLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT,
        ViewGroup.LayoutParams.MATCH_PARENT
    )

    private fun topParams(): FrameLayout.LayoutParams = FrameLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT,
        ViewGroup.LayoutParams.WRAP_CONTENT,
        Gravity.TOP
    ).apply {
        leftMargin = dp(10)
        rightMargin = dp(10)
        topMargin = dp(10)
    }

    private fun bottomParams(): FrameLayout.LayoutParams = FrameLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT,
        ViewGroup.LayoutParams.WRAP_CONTENT,
        Gravity.BOTTOM
    ).apply {
        leftMargin = dp(10)
        rightMargin = dp(10)
        bottomMargin = dp(10)
    }

    private fun cornerParams(): FrameLayout.LayoutParams = FrameLayout.LayoutParams(
        dp(96), dp(96), Gravity.END or Gravity.TOP
    ).apply { topMargin = dp(190); marginEnd = dp(12) }

    private fun toastParams(): FrameLayout.LayoutParams = FrameLayout.LayoutParams(
        ViewGroup.LayoutParams.WRAP_CONTENT,
        ViewGroup.LayoutParams.WRAP_CONTENT,
        Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL
    ).apply { bottomMargin = dp(280) }

    private fun weightedHeight(height: Int): LinearLayout.LayoutParams = LinearLayout.LayoutParams(
        0,
        dp(height),
        1f
    ).apply {
        marginStart = dp(2)
        marginEnd = dp(2)
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private companion object {
        const val REQ_CAMERA = 11
        const val CORNER_PREVIEW_MS = 2000L
    }
}
