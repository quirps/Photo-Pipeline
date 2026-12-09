package com.photopipeline.capture

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.ImageFormat
import android.graphics.Matrix
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.SurfaceTexture
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.hardware.camera2.params.ColorSpaceTransform
import android.hardware.camera2.params.MeteringRectangle
import android.hardware.camera2.params.RggbChannelVector
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import android.util.Rational
import android.util.Size
import android.view.Surface
import android.view.TextureView
import android.view.WindowManager
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/**
 * Pure camera2 capture controller. Owns one back camera, a TextureView preview,
 * and a JPEG ImageReader. Manual focus is a real repeat-request control:
 * CONTROL_AF_MODE_OFF + LENS_FOCUS_DISTANCE.
 */
class CaptureController(
    private val context: Context,
    private val textureView: TextureView,
    private val listener: Listener
) : TextureView.SurfaceTextureListener {

    interface Listener {
        fun onCameraReady(info: CameraInfo)
        fun onCameraError(message: String)
        fun onJpegCaptured(jpeg: ByteArray, raw: JSONObject)
    }

    data class CameraInfo(
        val cameraId: String,
        val minFocusDiopters: Float,
        val maxZoom: Float,
        val evMin: Int,
        val evMax: Int,
        val evStep: Double,
        val torchAvailable: Boolean,
        val jpegSize: Size,
        val previewSize: Size,
        val sensorOrientation: Int
    )

    private enum class FocusMode { AUTO, LOCKED, MANUAL }

    private val manager = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    private val windowManager = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager

    private var handlerThread: HandlerThread? = null
    private var handler: Handler? = null

    private var cameraId: String? = null
    private var characteristics: CameraCharacteristics? = null
    private var cameraDevice: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var previewSurface: Surface? = null
    private var reader: ImageReader? = null
    private var previewBuilder: CaptureRequest.Builder? = null

    private var previewSize: Size = Size(1280, 960)
    private var jpegSize: Size = Size(4032, 3024)
    private var activeArray: Rect = Rect(0, 0, 1, 1)
    private var sensorOrientation = 0
    private var minFocus = 0f
    private var maxZoom = 1f
    private var evMin = 0
    private var evMax = 0
    private var evStep = 0.1
    private var torchAvailable = false

    private var zoom = 1f
    private var evIndex = 0
    private var aeLock = false
    private var wbLock = false
    private var torchOn = false
    private var focusMode = FocusMode.AUTO
    private var manualFocus = 0f
    private var lastFocusDistance = 0f
    private var tapRegion: MeteringRectangle? = null
    private var tapFocusUntil = 0L

    private var running = false
    private var opened = false
    private var previewFrames = 0
    private val pendingResults = ConcurrentHashMap<Long, TotalCaptureResult>()

    fun start() {
        if (context.checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            listener.onCameraError("Camera permission not granted")
            return
        }
        running = true
        textureView.surfaceTextureListener = this
        if (textureView.isAvailable) {
            openCamera()
        }
    }

    fun stop() {
        running = false
        closeCamera()
    }

    fun currentFocusModeLabel(): String = when (focusMode) {
        FocusMode.AUTO -> "AF Auto"
        FocusMode.LOCKED -> "AF Lock"
        FocusMode.MANUAL -> "AF Manual"
    }

    fun focusModeName(): String = when (focusMode) {
        FocusMode.AUTO -> "AUTO"
        FocusMode.LOCKED -> "LOCK"
        FocusMode.MANUAL -> "MANUAL"
    }

    fun setFocusLock() {
        focusMode = FocusMode.LOCKED
        manualFocus = lockDistance()
        tapRegion = null
        updateRepeating()
    }

    fun cycleFocusMode(): String {
        focusMode = when (focusMode) {
            FocusMode.AUTO -> FocusMode.LOCKED
            FocusMode.LOCKED -> FocusMode.MANUAL
            FocusMode.MANUAL -> FocusMode.AUTO
        }
        if (focusMode == FocusMode.LOCKED) {
            manualFocus = lockDistance()
        }
        if (focusMode == FocusMode.MANUAL && manualFocus <= 0f) {
            manualFocus = (minFocus * 0.5f).coerceAtLeast(0.5f)
        }
        updateRepeating()
        return currentFocusModeLabel()
    }

    fun setAutoFocus() {
        focusMode = FocusMode.AUTO
        tapRegion = null
        updateRepeating()
    }

    fun setManualFocus(diopter: Float) {
        focusMode = FocusMode.MANUAL
        manualFocus = diopter.coerceIn(0f, minFocus)
        updateRepeating()
    }

    fun manualFocusValue(): Float = manualFocus

    fun setZoom(ratio: Float) {
        zoom = ratio.coerceIn(1f, maxZoom)
        updateRepeating()
    }

    fun zoomValue(): Float = zoom

    fun setEvIndex(index: Int) {
        evIndex = index.coerceIn(evMin, evMax)
        updateRepeating()
    }

    fun evIndexValue(): Int = evIndex

    fun evValue(): Double = evIndex * evStep

    fun setAeLock(lock: Boolean) {
        aeLock = lock
        updateRepeating()
    }

    fun setWbLock(lock: Boolean) {
        wbLock = lock
        updateRepeating()
    }

    fun setTorch(on: Boolean) {
        if (!torchAvailable) return
        torchOn = on
        updateRepeating()
    }

    fun takePicture(): Boolean {
        val device = cameraDevice ?: return false
        val captureSession = session ?: return false
        val jpegReader = reader ?: return false
        val targetPreview = previewSurface
        try {
            val builder = device.createCaptureRequest(CameraDevice.TEMPLATE_STILL_CAPTURE)
            builder.addTarget(jpegReader.surface)
            if (targetPreview != null) builder.addTarget(targetPreview)
            applyControls(builder)
            builder.set(CaptureRequest.JPEG_ORIENTATION, jpegOrientation())
            builder.set(CaptureRequest.JPEG_QUALITY, 95.toByte())
            captureSession.capture(builder.build(), captureCallback, handler)
            return true
        } catch (error: Exception) {
            listener.onCameraError("Capture failed: ${error.describe()}")
            return false
        }
    }

    fun tapToFocus(viewX: Float, viewY: Float) {
        val preview = previewSize
        val viewW = textureView.width.toFloat()
        val viewH = textureView.height.toFloat()
        if (viewW <= 0f || viewH <= 0f) return
        val dispW = preview.height.toFloat()
        val dispH = preview.width.toFloat()
        val scale = min(viewW / dispW, viewH / dispH)
        val offsetX = (viewW - dispW * scale) / 2f
        val offsetY = (viewH - dispH * scale) / 2f
        val contentX = (viewX - offsetX) / scale
        val contentY = (viewY - offsetY) / scale
        val nx = (contentX / dispW).coerceIn(0f, 1f)
        val ny = (contentY / dispH).coerceIn(0f, 1f)

        val crop = cropRect()
        val regionW = (crop.width() * 0.18f).toInt().coerceAtLeast(1)
        val regionH = (crop.height() * 0.18f).toInt().coerceAtLeast(1)
        val cx = (crop.left + nx * crop.width()).toInt()
        val cy = (crop.top + ny * crop.height()).toInt()
        val left = (cx - regionW / 2).coerceIn(crop.left, crop.right - regionW)
        val top = (cy - regionH / 2).coerceIn(crop.top, crop.bottom - regionH)
        tapRegion = MeteringRectangle(left, top, regionW, regionH, MeteringRectangle.METERING_WEIGHT_MAX)
        tapFocusUntil = SystemClock.elapsedRealtime() + 1800
        updateRepeating()
        handler?.postDelayed({
            if (SystemClock.elapsedRealtime() >= tapFocusUntil) {
                tapRegion = null
                updateRepeating()
            }
        }, 1900)
    }

    override fun onSurfaceTextureAvailable(surface: SurfaceTexture, width: Int, height: Int) {
        if (running) openCamera()
    }

    override fun onSurfaceTextureSizeChanged(surface: SurfaceTexture, width: Int, height: Int) {
        configureTransform(width, height)
    }

    override fun onSurfaceTextureDestroyed(surface: SurfaceTexture): Boolean {
        closeCamera()
        return true
    }

    override fun onSurfaceTextureUpdated(surface: SurfaceTexture) {
        previewFrames += 1
        if (previewFrames == 1 || previewFrames % 120 == 0) {
            Log.i(TAG, "preview frames=$previewFrames size=$previewSize")
        }
    }

    private fun openCamera() {
        if (opened) return
        val thread = HandlerThread("capture-camera").also { it.start() }
        handlerThread = thread
        val cameraHandler = Handler(thread.looper)
        handler = cameraHandler

        try {
            val id = chooseCameraId()
            val chars = manager.getCameraCharacteristics(id)
            cameraId = id
            characteristics = chars
            readCharacteristics(chars)
            createImageReader()
            opened = true
            previewFrames = 0
            Log.i(TAG, "opening camera id=$id preview=$previewSize jpeg=$jpegSize")
            manager.openCamera(id, stateCallback, cameraHandler)
        } catch (error: Exception) {
            listener.onCameraError("Camera open failed: ${error.describe()}")
            closeCamera()
        }
    }

    private fun chooseCameraId(): String {
        val ids = manager.cameraIdList
        var best: String? = null
        var bestRank = -1
        for (id in ids) {
            val chars = manager.getCameraCharacteristics(id)
            if (chars.get(CameraCharacteristics.LENS_FACING) != CameraMetadata.LENS_FACING_BACK) continue
            val rank = when (chars.get(CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL)) {
                CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_3 -> 3
                CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_FULL -> 2
                CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_LIMITED -> 1
                else -> 0
            }
            if (rank > bestRank) {
                bestRank = rank
                best = id
            }
        }
        return best ?: ids.firstOrNull() ?: throw IllegalStateException("No camera on this device")
    }

    private fun readCharacteristics(chars: CameraCharacteristics) {
        val config = chars.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            ?: throw IllegalStateException("No stream configuration map")
        activeArray = chars.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE)
            ?: Rect(0, 0, 1, 1)
        sensorOrientation = chars.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 0
        minFocus = chars.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) ?: 0f
        maxZoom = (chars.get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM) ?: 1f)
            .coerceAtLeast(1f)
        val evRange = chars.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_RANGE)
        evMin = evRange?.lower ?: 0
        evMax = evRange?.upper ?: 0
        val step = chars.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_STEP)
        evStep = if (step == null) 0.1 else step.toDouble()
        torchAvailable = chars.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) ?: false

        val jpegSizes = config.getOutputSizes(ImageFormat.JPEG)?.toList().orEmpty()
        jpegSize = pickJpegSize(jpegSizes)
        val previewSizes = config.getOutputSizes(SurfaceTexture::class.java)?.toList().orEmpty()
        previewSize = pickPreviewSize(previewSizes, jpegSize.width.toFloat() / jpegSize.height)
    }

    private fun pickPreviewSize(sizes: List<Size>, targetAspect: Float): Size {
        if (sizes.isEmpty()) return Size(1280, 960)
        val matchingAspect = sizes.filter {
            kotlin.math.abs(it.width.toFloat() / it.height - targetAspect) < 0.01f
        }
        val candidates = if (matchingAspect.isNotEmpty()) matchingAspect else sizes
        val smallEnough = candidates.filter { it.width <= 1920 && it.height <= 1440 }
        return (if (smallEnough.isNotEmpty()) smallEnough else candidates)
            .maxByOrNull { it.width.toLong() * it.height.toLong() } ?: Size(1280, 960)
    }

    private fun pickJpegSize(sizes: List<Size>): Size {
        if (sizes.isEmpty()) return Size(4032, 3024)
        val fourThree = sizes.filter {
            kotlin.math.abs(it.width.toFloat() / it.height - 4f / 3f) < 0.01f
        }
        return (if (fourThree.isNotEmpty()) fourThree else sizes)
            .maxByOrNull { it.width.toLong() * it.height.toLong() } ?: sizes.first()
    }

    private fun createImageReader() {
        val newReader = ImageReader.newInstance(jpegSize.width, jpegSize.height, ImageFormat.JPEG, 4)
        newReader.setOnImageAvailableListener({ source ->
            val image = try {
                source.acquireNextImage()
            } catch (error: Exception) {
                null
            } ?: return@setOnImageAvailableListener
            try {
                val buffer = image.planes[0].buffer
                val bytes = ByteArray(buffer.remaining())
                buffer.get(bytes)
                val stamp = image.timestamp
                val best = pendingResults.entries
                    .minByOrNull { abs(it.key - stamp) }
                    ?.value
                if (best != null) {
                    pendingResults.remove(best.get(CaptureResult.SENSOR_TIMESTAMP))
                }
                listener.onJpegCaptured(bytes, serializeResult(best))
            } finally {
                image.close()
            }
        }, handler)
        reader?.close()
        reader = newReader
    }

    private val stateCallback = object : CameraDevice.StateCallback() {
        override fun onOpened(camera: CameraDevice) {
            Log.i(TAG, "camera opened")
            cameraDevice = camera
            createPreviewSession(camera)
        }

        override fun onDisconnected(camera: CameraDevice) {
            camera.close()
            cameraDevice = null
            listener.onCameraError("Camera disconnected")
        }

        override fun onError(camera: CameraDevice, error: Int) {
            camera.close()
            cameraDevice = null
            listener.onCameraError("Camera error $error")
        }
    }

    @Suppress("DEPRECATION")
    private fun createPreviewSession(camera: CameraDevice) {
        val texture = textureView.surfaceTexture
        val imageReader = reader
        if (texture == null || imageReader == null) {
            listener.onCameraError("Preview surface not ready")
            return
        }
        try {
            texture.setDefaultBufferSize(previewSize.width, previewSize.height)
            val surface = Surface(texture)
            previewSurface?.release()
            previewSurface = surface
            camera.createCaptureSession(
                listOf(surface, imageReader.surface),
                object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(configured: CameraCaptureSession) {
                        session = configured
                        try {
                            val builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW)
                            builder.addTarget(surface)
                            previewBuilder = builder
                            applyControls(builder)
                            configured.setRepeatingRequest(builder.build(), captureCallback, handler)
                            Log.i(TAG, "preview session configured, repeating request set")
                            configureTransform(textureView.width, textureView.height)
                            listener.onCameraReady(
                                CameraInfo(
                                    cameraId = cameraId ?: "?",
                                    minFocusDiopters = minFocus,
                                    maxZoom = maxZoom,
                                    evMin = evMin,
                                    evMax = evMax,
                                    evStep = evStep,
                                    torchAvailable = torchAvailable,
                                    jpegSize = jpegSize,
                                    previewSize = previewSize,
                                    sensorOrientation = sensorOrientation
                                )
                            )
                        } catch (error: Exception) {
                            listener.onCameraError("Preview start failed: ${error.describe()}")
                        }
                    }

                    override fun onConfigureFailed(failed: CameraCaptureSession) {
                        listener.onCameraError("Preview session failed")
                    }
                },
                handler
            )
        } catch (error: Exception) {
            listener.onCameraError("Preview session error: ${error.describe()}")
        }
    }

    private val captureCallback = object : CameraCaptureSession.CaptureCallback() {
        override fun onCaptureCompleted(
            session: CameraCaptureSession,
            request: CaptureRequest,
            result: TotalCaptureResult
        ) {
            result.get(CaptureResult.LENS_FOCUS_DISTANCE)?.let { lastFocusDistance = it }
            val stamp = result.get(CaptureResult.SENSOR_TIMESTAMP)
            if (stamp != null) {
                pendingResults[stamp] = result
                while (pendingResults.size > 64) {
                    val oldest = pendingResults.keys.minOrNull()
                    if (oldest != null) pendingResults.remove(oldest) else break
                }
            }
        }
    }

    private fun applyControls(builder: CaptureRequest.Builder) {
        builder.set(CaptureRequest.CONTROL_MODE, CameraMetadata.CONTROL_MODE_AUTO)
        builder.set(CaptureRequest.CONTROL_AE_MODE, CameraMetadata.CONTROL_AE_MODE_ON)
        builder.set(CaptureRequest.CONTROL_AE_EXPOSURE_COMPENSATION, evIndex)
        builder.set(CaptureRequest.CONTROL_AE_LOCK, aeLock)
        builder.set(CaptureRequest.CONTROL_AWB_MODE, CameraMetadata.CONTROL_AWB_MODE_AUTO)
        builder.set(CaptureRequest.CONTROL_AWB_LOCK, wbLock)
        builder.set(CaptureRequest.SCALER_CROP_REGION, cropRect())
        builder.set(CaptureRequest.CONTROL_AF_TRIGGER, CameraMetadata.CONTROL_AF_TRIGGER_IDLE)

        when (focusMode) {
            FocusMode.AUTO -> {
                builder.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_PICTURE)
            }
            FocusMode.LOCKED, FocusMode.MANUAL -> {
                builder.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_OFF)
                builder.set(CaptureRequest.LENS_FOCUS_DISTANCE, manualFocus)
            }
        }

        val region = tapRegion
        if (region != null && SystemClock.elapsedRealtime() < tapFocusUntil) {
            builder.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_AUTO)
            builder.set(CaptureRequest.CONTROL_AF_REGIONS, arrayOf(region))
            builder.set(CaptureRequest.CONTROL_AE_REGIONS, arrayOf(region))
            builder.set(CaptureRequest.CONTROL_AF_TRIGGER, CameraMetadata.CONTROL_AF_TRIGGER_START)
        }

        if (torchOn && torchAvailable) {
            builder.set(CaptureRequest.FLASH_MODE, CameraMetadata.FLASH_MODE_TORCH)
        } else {
            builder.set(CaptureRequest.FLASH_MODE, CameraMetadata.FLASH_MODE_OFF)
        }
    }

    private fun updateRepeating() {
        val builder = previewBuilder ?: return
        val captureSession = session ?: return
        try {
            applyControls(builder)
            captureSession.setRepeatingRequest(builder.build(), captureCallback, handler)
        } catch (error: Exception) {
            listener.onCameraError("Preview update failed: ${error.describe()}")
        }
    }

    private fun cropRect(): Rect {
        val width = (activeArray.width() / zoom).toInt().coerceAtLeast(1)
        val height = (activeArray.height() / zoom).toInt().coerceAtLeast(1)
        val cx = activeArray.centerX()
        val cy = activeArray.centerY()
        val left = (cx - width / 2).coerceIn(activeArray.left, activeArray.right - width)
        val top = (cy - height / 2).coerceIn(activeArray.top, activeArray.bottom - height)
        return Rect(left, top, left + width, top + height)
    }

    private fun jpegOrientation(): Int {
        val deviceRotation = when (windowManager.defaultDisplay.rotation) {
            Surface.ROTATION_90 -> 90
            Surface.ROTATION_180 -> 180
            Surface.ROTATION_270 -> 270
            else -> 0
        }
        val facing = characteristics?.get(CameraCharacteristics.LENS_FACING)
        return if (facing == CameraMetadata.LENS_FACING_FRONT) {
            (sensorOrientation + deviceRotation) % 360
        } else {
            (sensorOrientation - deviceRotation + 360) % 360
        }
    }

    private fun configureTransform(viewWidth: Int, viewHeight: Int) {
        if (viewWidth <= 0 || viewHeight <= 0) return
        val rotation = windowManager.defaultDisplay.rotation
        val matrix = Matrix()
        val viewRect = RectF(0f, 0f, viewWidth.toFloat(), viewHeight.toFloat())
        val bufferRect = RectF(0f, 0f, previewSize.height.toFloat(), previewSize.width.toFloat())
        val centerX = viewRect.centerX()
        val centerY = viewRect.centerY()
        if (rotation == Surface.ROTATION_90 || rotation == Surface.ROTATION_270) {
            bufferRect.offset(centerX - bufferRect.centerX(), centerY - bufferRect.centerY())
            matrix.setRectToRect(viewRect, bufferRect, Matrix.ScaleToFit.FILL)
            val scale = max(
                viewHeight.toFloat() / previewSize.height,
                viewWidth.toFloat() / previewSize.width
            )
            matrix.postScale(scale, scale, centerX, centerY)
            matrix.postRotate((90 * (rotation - 2)).toFloat(), centerX, centerY)
        } else {
            // Option A: fit the whole frame (letterbox) instead of cover-cropping it.
            val dispW = previewSize.height.toFloat()
            val dispH = previewSize.width.toFloat()
            val scale = min(viewWidth.toFloat() / dispW, viewHeight.toFloat() / dispH)
            val fitW = dispW * scale
            val fitH = dispH * scale
            val placement = RectF(
                centerX - fitW / 2f,
                centerY - fitH / 2f,
                centerX + fitW / 2f,
                centerY + fitH / 2f
            )
            matrix.setRectToRect(viewRect, placement, Matrix.ScaleToFit.FILL)
            if (rotation == Surface.ROTATION_180) {
                matrix.postRotate(180f, centerX, centerY)
            }
        }
        textureView.setTransform(matrix)
    }

    private fun lockDistance(): Float {
        if (lastFocusDistance > 0f) return lastFocusDistance.coerceIn(0f, minFocus)
        if (manualFocus > 0f) return manualFocus
        return (minFocus * 0.5f).coerceAtLeast(0.5f)
    }

    private fun closeCamera() {
        opened = false
        runCatching { session?.close() }
        runCatching { cameraDevice?.close() }
        runCatching { reader?.close() }
        runCatching { previewSurface?.release() }
        session = null
        cameraDevice = null
        previewBuilder = null
        reader = null
        previewSurface = null
        handlerThread?.quitSafely()
        handlerThread = null
        handler = null
    }

    private fun serializeResult(result: TotalCaptureResult?): JSONObject {
        val raw = JSONObject()
        if (result == null) return raw
        raw.putValue("sensorTimestamp", result.get(CaptureResult.SENSOR_TIMESTAMP))
        raw.putValue("exposureTimeNs", result.get(CaptureResult.SENSOR_EXPOSURE_TIME))
        raw.putValue("sensorSensitivity", result.get(CaptureResult.SENSOR_SENSITIVITY))
        raw.putValue("frameDurationNs", result.get(CaptureResult.SENSOR_FRAME_DURATION))
        raw.putValue("rollingShutterSkewNs", result.get(CaptureResult.SENSOR_ROLLING_SHUTTER_SKEW))
        raw.putValue("lensFocusDistance", result.get(CaptureResult.LENS_FOCUS_DISTANCE))
        raw.putValue("lensState", result.get(CaptureResult.LENS_STATE))
        raw.putValue("lensStateName", lensStateName(result.get(CaptureResult.LENS_STATE)))
        raw.putValue("afState", result.get(CaptureResult.CONTROL_AF_STATE))
        raw.putValue("afStateName", afStateName(result.get(CaptureResult.CONTROL_AF_STATE)))
        raw.putValue("aeState", result.get(CaptureResult.CONTROL_AE_STATE))
        raw.putValue("aeStateName", aeStateName(result.get(CaptureResult.CONTROL_AE_STATE)))
        raw.putValue("awbState", result.get(CaptureResult.CONTROL_AWB_STATE))
        raw.putValue("awbStateName", awbStateName(result.get(CaptureResult.CONTROL_AWB_STATE)))
        raw.putValue("flashState", result.get(CaptureResult.FLASH_STATE))
        raw.putValue("flashStateName", flashStateName(result.get(CaptureResult.FLASH_STATE)))
        raw.putValue("controlMode", result.get(CaptureResult.CONTROL_MODE))
        raw.putValue("afMode", result.get(CaptureResult.CONTROL_AF_MODE))
        raw.putValue("aeMode", result.get(CaptureResult.CONTROL_AE_MODE))
        raw.putValue("awbMode", result.get(CaptureResult.CONTROL_AWB_MODE))
        raw.putValue("aeExposureCompensation", result.get(CaptureResult.CONTROL_AE_EXPOSURE_COMPENSATION))
        raw.putValue("aeLock", result.get(CaptureResult.CONTROL_AE_LOCK))
        raw.putValue("awbLock", result.get(CaptureResult.CONTROL_AWB_LOCK))
        raw.putValue("flashMode", result.get(CaptureResult.FLASH_MODE))
        raw.putValue("sceneFlicker", result.get(CaptureResult.STATISTICS_SCENE_FLICKER))
        val fps = result.get(CaptureResult.CONTROL_AE_TARGET_FPS_RANGE)
        if (fps != null) {
            raw.put("fpsRange", JSONObject().put("min", fps.lower).put("max", fps.upper))
        }
        val gains = result.get(CaptureResult.COLOR_CORRECTION_GAINS)
        if (gains != null) {
            raw.put(
                "colorCorrectionGains",
                JSONObject()
                    .put("r", gains.red.toDouble())
                    .put("gEven", gains.greenEven.toDouble())
                    .put("gOdd", gains.greenOdd.toDouble())
                    .put("b", gains.blue.toDouble())
            )
        }
        val transform = result.get(CaptureResult.COLOR_CORRECTION_TRANSFORM)
        if (transform != null) {
            val elements = Array(9) { Rational(1, 1) }
            transform.copyElements(elements, 0)
            val array = JSONArray()
            elements.forEach { array.put(it.numerator.toDouble() / it.denominator.toDouble()) }
            raw.put("colorCorrectionTransform", array)
        }
        val crop = result.get(CaptureResult.SCALER_CROP_REGION)
        if (crop != null) {
            raw.put(
                "cropRegion",
                JSONObject()
                    .put("left", crop.left)
                    .put("top", crop.top)
                    .put("right", crop.right)
                    .put("bottom", crop.bottom)
            )
        }
        raw.put("jpegOrientation", jpegOrientation())
        return raw
    }

    private fun JSONObject.putValue(key: String, value: Any?) {
        put(key, value ?: JSONObject.NULL)
    }

    private fun afStateName(value: Int?): String = when (value) {
        CameraMetadata.CONTROL_AF_STATE_INACTIVE -> "INACTIVE"
        CameraMetadata.CONTROL_AF_STATE_PASSIVE_SCAN -> "PASSIVE_SCAN"
        CameraMetadata.CONTROL_AF_STATE_PASSIVE_FOCUSED -> "PASSIVE_FOCUSED"
        CameraMetadata.CONTROL_AF_STATE_ACTIVE_SCAN -> "ACTIVE_SCAN"
        CameraMetadata.CONTROL_AF_STATE_FOCUSED_LOCKED -> "FOCUSED_LOCKED"
        CameraMetadata.CONTROL_AF_STATE_NOT_FOCUSED_LOCKED -> "NOT_FOCUSED_LOCKED"
        CameraMetadata.CONTROL_AF_STATE_PASSIVE_UNFOCUSED -> "PASSIVE_UNFOCUSED"
        else -> value?.toString() ?: "UNKNOWN"
    }

    private fun aeStateName(value: Int?): String = when (value) {
        CameraMetadata.CONTROL_AE_STATE_INACTIVE -> "INACTIVE"
        CameraMetadata.CONTROL_AE_STATE_SEARCHING -> "SEARCHING"
        CameraMetadata.CONTROL_AE_STATE_CONVERGED -> "CONVERGED"
        CameraMetadata.CONTROL_AE_STATE_LOCKED -> "LOCKED"
        CameraMetadata.CONTROL_AE_STATE_FLASH_REQUIRED -> "FLASH_REQUIRED"
        CameraMetadata.CONTROL_AE_STATE_PRECAPTURE -> "PRECAPTURE"
        else -> value?.toString() ?: "UNKNOWN"
    }

    private fun awbStateName(value: Int?): String = when (value) {
        CameraMetadata.CONTROL_AWB_STATE_INACTIVE -> "INACTIVE"
        CameraMetadata.CONTROL_AWB_STATE_SEARCHING -> "SEARCHING"
        CameraMetadata.CONTROL_AWB_STATE_CONVERGED -> "CONVERGED"
        CameraMetadata.CONTROL_AWB_STATE_LOCKED -> "LOCKED"
        else -> value?.toString() ?: "UNKNOWN"
    }

    private fun lensStateName(value: Int?): String = when (value) {
        CameraMetadata.LENS_STATE_STATIONARY -> "STATIONARY"
        CameraMetadata.LENS_STATE_MOVING -> "MOVING"
        else -> value?.toString() ?: "UNKNOWN"
    }

    private fun flashStateName(value: Int?): String = when (value) {
        CameraMetadata.FLASH_STATE_UNAVAILABLE -> "UNAVAILABLE"
        CameraMetadata.FLASH_STATE_CHARGING -> "CHARGING"
        CameraMetadata.FLASH_STATE_READY -> "READY"
        CameraMetadata.FLASH_STATE_FIRED -> "FIRED"
        CameraMetadata.FLASH_STATE_PARTIAL -> "PARTIAL"
        else -> value?.toString() ?: "UNKNOWN"
    }

    private fun Throwable.describe(): String =
        message?.takeIf { it.isNotBlank() } ?: javaClass.simpleName

    private companion object {
        const val TAG = "CaptureController"
    }
}

