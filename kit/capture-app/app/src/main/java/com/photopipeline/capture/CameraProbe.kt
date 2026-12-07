package com.photopipeline.capture

import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.media.ImageReader
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.util.Size
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Reads static camera2 characteristics and, for cameras that advertise manual
 * focus, opens a short session to check that AF_MODE_OFF + LENS_FOCUS_DISTANCE
 * is actually accepted by the device.
 */
object CameraProbe {

    fun collect(context: Context, liveCheck: Boolean = true): JSONObject {
        val manager = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val root = JSONObject()
        root.put("device", deviceInfo())
        root.put("probedAt", java.time.Instant.now().toString())
        root.put("androidSdk", Build.VERSION.SDK_INT)

        val cameras = JSONArray()
        for (id in manager.cameraIdList) {
            val characteristics = try {
                manager.getCameraCharacteristics(id)
            } catch (error: Exception) {
                val failed = JSONObject()
                failed.put("id", id)
                failed.put("error", error.describe())
                cameras.put(failed)
                continue
            }
            val camera = describe(id, characteristics)
            if (liveCheck && camera.getJSONObject("focus").optBoolean("manualSupported")) {
                camera.put("liveFocusCheck", liveFocusCheck(context, id, characteristics))
            }
            cameras.put(camera)
        }
        root.put("cameras", cameras)
        return root
    }

    private fun deviceInfo(): JSONObject {
        val info = JSONObject()
        info.put("manufacturer", Build.MANUFACTURER)
        info.put("brand", Build.BRAND)
        info.put("model", Build.MODEL)
        info.put("device", Build.DEVICE)
        info.put("androidRelease", Build.VERSION.RELEASE)
        info.put("androidSdk", Build.VERSION.SDK_INT)
        info.put("build", Build.DISPLAY)
        return info
    }

    private fun describe(id: String, c: CameraCharacteristics): JSONObject {
        val camera = JSONObject()
        camera.put("id", id)
        camera.put("facing", facingName(c.get(CameraCharacteristics.LENS_FACING)))
        camera.put("hardwareLevel", hardwareLevelName(c.get(CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL)))
        camera.put("capabilities", names(c.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES), CAPABILITIES))

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            camera.put("physicalIds", strings(c.physicalCameraIds.sorted()))
        } else {
            camera.put("physicalIds", JSONArray())
        }

        camera.put("sensorPixels", size(c.get(CameraCharacteristics.SENSOR_INFO_PIXEL_ARRAY_SIZE)))
        val active = c.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE)
        camera.put(
            "activeArray",
            if (active == null) JSONObject.NULL else "${active.width()}x${active.height()}"
        )
        val physical = c.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE)
        camera.put(
            "sensorPhysicalMm",
            if (physical == null) JSONObject.NULL else JSONObject()
                .put("width", physical.width.toDouble())
                .put("height", physical.height.toDouble())
        )

        camera.put("focalLengthsMm", floats(c.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)))

        val map = c.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
        val jpegSizes = map?.getOutputSizes(ImageFormat.JPEG)?.toList().orEmpty()
        val largestJpeg = jpegSizes.maxByOrNull { it.width.toLong() * it.height.toLong() }
        camera.put("maxJpeg", size(largestJpeg))
        camera.put("jpegSizes", sizes(jpegSizes.sortedByDescending { it.width.toLong() * it.height.toLong() }))

        val zoom = JSONObject()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val ratioRange = c.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE)
            zoom.put("controlZoomRatioRange", floatRange(ratioRange))
        }
        val legacyZoom = c.get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM)
        putDouble(zoom, "maxDigitalZoomLegacy", legacyZoom?.toDouble())
        camera.put("zoom", zoom)

        val minFocus = c.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) ?: 0f
        val afModes = c.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES).orEmptyInts()
        val manualSupported = minFocus > 0f &&
            afModes.contains(CameraMetadata.CONTROL_AF_MODE_OFF)
        camera.put(
            "focus",
            JSONObject()
                .put("minFocusDistanceDiopters", minFocus.toDouble())
                .put("availableAfModes", names(afModes, AF_MODES))
                .put("manualSupported", manualSupported)
        )

        val aeRange = c.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_RANGE)
        val aeStep = c.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_STEP)
        camera.put(
            "ae",
            JSONObject()
                .put(
                    "compRange",
                    if (aeRange == null) JSONObject.NULL
                    else JSONObject().put("min", aeRange.lower).put("max", aeRange.upper)
                )
                .put(
                    "compStep",
                    if (aeStep == null) JSONObject.NULL
                    else JSONObject().put("value", aeStep.toDouble())
                        .put("fraction", "${aeStep.numerator}/${aeStep.denominator}")
                )
                .put(
                    "availableAeModes",
                    names(c.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_MODES), AE_MODES)
                )
        )

        camera.put(
            "awb",
            JSONObject().put(
                "availableModes",
                names(c.get(CameraCharacteristics.CONTROL_AWB_AVAILABLE_MODES), AWB_MODES)
            )
        )

        camera.put("flash", c.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) ?: false)
        camera.put(
            "fpsRanges",
            fpsRanges(c.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES))
        )
        return camera
    }

    @Suppress("DEPRECATION")
    private fun liveFocusCheck(
        context: Context,
        id: String,
        characteristics: CameraCharacteristics
    ): JSONObject {
        val out = JSONObject()
        val minFocus = characteristics.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) ?: 0f
        val distance = minFocus.coerceAtLeast(0.1f)
        out.put("requestedFocusDistanceDiopters", distance.toDouble())

        val manager = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val latch = CountDownLatch(1)
        val thread = HandlerThread("probe-live-$id")
        thread.start()
        val handler = Handler(thread.looper)

        var device: CameraDevice? = null
        var session: CameraCaptureSession? = null
        var reader: ImageReader? = null

        fun finish() {
            latch.countDown()
        }

        try {
            val map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            val yuvSizes = map?.getOutputSizes(ImageFormat.YUV_420_888)?.toList().orEmpty()
            val size = yuvSizes.minByOrNull { it.width.toLong() * it.height.toLong() } ?: Size(640, 480)
            reader = ImageReader.newInstance(size.width, size.height, ImageFormat.YUV_420_888, 2)
            val surface = reader.surface

            manager.openCamera(id, object : CameraDevice.StateCallback() {
                override fun onOpened(camera: CameraDevice) {
                    device = camera
                    try {
                        val request = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW)
                        request.addTarget(surface)
                        request.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_OFF)
                        request.set(CaptureRequest.LENS_FOCUS_DISTANCE, distance)
                        camera.createCaptureSession(
                            listOf(surface),
                            object : CameraCaptureSession.StateCallback() {
                                override fun onConfigured(configured: CameraCaptureSession) {
                                    session = configured
                                    try {
                                        configured.setRepeatingRequest(
                                            request.build(),
                                            object : CameraCaptureSession.CaptureCallback() {
                                                override fun onCaptureCompleted(
                                                    captureSession: CameraCaptureSession,
                                                    request: CaptureRequest,
                                                    result: TotalCaptureResult
                                                ) {
                                                    if (out.optBoolean("captureCompleted")) return
                                                    out.put("captureCompleted", true)
                                                    out.put("accepted", true)
                                                    out.put(
                                                        "resultAfMode",
                                                        afModeName(result.get(CaptureResult.CONTROL_AF_MODE))
                                                    )
                                                    val actual = result.get(CaptureResult.LENS_FOCUS_DISTANCE)
                                                    if (actual != null) {
                                                        out.put("resultFocusDistanceDiopters", actual.toDouble())
                                                    }
                                                    finish()
                                                }
                                            },
                                            handler
                                        )
                                    } catch (error: Exception) {
                                        out.put("accepted", false)
                                        out.put("error", "setRepeatingRequest: ${error.describe()}")
                                        finish()
                                    }
                                }

                                override fun onConfigureFailed(failed: CameraCaptureSession) {
                                    out.put("accepted", false)
                                    out.put("error", "capture session configure failed")
                                    finish()
                                }
                            },
                            handler
                        )
                    } catch (error: Exception) {
                        out.put("accepted", false)
                        out.put("error", "createCaptureSession: ${error.describe()}")
                        finish()
                    }
                }

                override fun onDisconnected(camera: CameraDevice) {
                    out.put("accepted", false)
                    out.put("error", "camera disconnected")
                    finish()
                }

                override fun onError(camera: CameraDevice, error: Int) {
                    out.put("accepted", false)
                    out.put("error", "camera open error $error")
                    finish()
                }
            }, handler)

            if (!latch.await(6, TimeUnit.SECONDS)) {
                out.put("accepted", false)
                out.put("error", "timeout after 6s")
            }
        } catch (error: SecurityException) {
            out.put("accepted", false)
            out.put("error", "camera permission denied")
        } catch (error: Exception) {
            out.put("accepted", false)
            out.put("error", error.describe())
        } finally {
            runCatching { session?.close() }
            runCatching { device?.close() }
            runCatching { reader?.close() }
            thread.quitSafely()
        }
        return out
    }

    private fun facingName(value: Int?): String = when (value) {
        CameraMetadata.LENS_FACING_FRONT -> "FRONT"
        CameraMetadata.LENS_FACING_BACK -> "BACK"
        CameraMetadata.LENS_FACING_EXTERNAL -> "EXTERNAL"
        else -> value?.toString() ?: "UNKNOWN"
    }

    private fun hardwareLevelName(value: Int?): String = when (value) {
        CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_LEGACY -> "LEGACY"
        CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_LIMITED -> "LIMITED"
        CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_FULL -> "FULL"
        CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_3 -> "LEVEL_3"
        CameraMetadata.INFO_SUPPORTED_HARDWARE_LEVEL_EXTERNAL -> "EXTERNAL"
        else -> value?.toString() ?: "UNKNOWN"
    }

    private fun afModeName(value: Int?): String =
        AF_MODES[value] ?: value?.toString() ?: "UNKNOWN"

    private fun names(values: IntArray?, map: Map<Int, String>): JSONArray {
        val array = JSONArray()
        for (value in values ?: intArrayOf()) {
            array.put(map[value] ?: "0x${Integer.toHexString(value)}")
        }
        return array
    }

    private fun strings(values: Collection<String>): JSONArray {
        val array = JSONArray()
        values.forEach { array.put(it) }
        return array
    }

    private fun floats(values: FloatArray?): JSONArray {
        val array = JSONArray()
        values?.forEach { array.put(it.toDouble()) }
        return array
    }

    private fun sizes(values: List<Size>): JSONArray {
        val array = JSONArray()
        values.forEach { array.put("${it.width}x${it.height}") }
        return array
    }

    private fun size(value: Size?): Any =
        if (value == null) JSONObject.NULL else "${value.width}x${value.height}"

    private fun floatRange(value: android.util.Range<Float>?): Any {
        if (value == null) return JSONObject.NULL
        return JSONObject().put("min", value.lower.toDouble()).put("max", value.upper.toDouble())
    }

    private fun fpsRanges(value: Array<android.util.Range<Int>>?): JSONArray {
        val array = JSONArray()
        value?.forEach { range ->
            array.put(JSONObject().put("min", range.lower).put("max", range.upper))
        }
        return array
    }

    private fun putDouble(target: JSONObject, key: String, value: Double?) {
        if (value == null || !value.isFinite()) {
            target.put(key, JSONObject.NULL)
        } else {
            target.put(key, value)
        }
    }

    private fun IntArray?.orEmptyInts(): IntArray = this ?: intArrayOf()

    private fun Throwable.describe(): String =
        message?.takeIf { it.isNotBlank() } ?: javaClass.simpleName

    private val AF_MODES = mapOf(
        CameraMetadata.CONTROL_AF_MODE_OFF to "OFF",
        CameraMetadata.CONTROL_AF_MODE_AUTO to "AUTO",
        CameraMetadata.CONTROL_AF_MODE_MACRO to "MACRO",
        CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_VIDEO to "CONTINUOUS_VIDEO",
        CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_PICTURE to "CONTINUOUS_PICTURE",
        CameraMetadata.CONTROL_AF_MODE_EDOF to "EDOF"
    )

    private val AE_MODES = mapOf(
        CameraMetadata.CONTROL_AE_MODE_OFF to "OFF",
        CameraMetadata.CONTROL_AE_MODE_ON to "ON",
        CameraMetadata.CONTROL_AE_MODE_ON_AUTO_FLASH to "ON_AUTO_FLASH",
        CameraMetadata.CONTROL_AE_MODE_ON_ALWAYS_FLASH to "ON_ALWAYS_FLASH",
        CameraMetadata.CONTROL_AE_MODE_ON_AUTO_FLASH_REDEYE to "ON_AUTO_FLASH_REDEYE"
    )

    private val AWB_MODES = mapOf(
        CameraMetadata.CONTROL_AWB_MODE_OFF to "OFF",
        CameraMetadata.CONTROL_AWB_MODE_AUTO to "AUTO",
        CameraMetadata.CONTROL_AWB_MODE_INCANDESCENT to "INCANDESCENT",
        CameraMetadata.CONTROL_AWB_MODE_FLUORESCENT to "FLUORESCENT",
        CameraMetadata.CONTROL_AWB_MODE_WARM_FLUORESCENT to "WARM_FLUORESCENT",
        CameraMetadata.CONTROL_AWB_MODE_DAYLIGHT to "DAYLIGHT",
        CameraMetadata.CONTROL_AWB_MODE_CLOUDY_DAYLIGHT to "CLOUDY_DAYLIGHT",
        CameraMetadata.CONTROL_AWB_MODE_TWILIGHT to "TWILIGHT",
        CameraMetadata.CONTROL_AWB_MODE_SHADE to "SHADE"
    )

    private val CAPABILITIES = mapOf(
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_BACKWARD_COMPATIBLE to "BACKWARD_COMPATIBLE",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_MANUAL_SENSOR to "MANUAL_SENSOR",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_MANUAL_POST_PROCESSING to "MANUAL_POST_PROCESSING",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_RAW to "RAW",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_PRIVATE_REPROCESSING to "PRIVATE_REPROCESSING",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_READ_SENSOR_SETTINGS to "READ_SENSOR_SETTINGS",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_BURST_CAPTURE to "BURST_CAPTURE",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_YUV_REPROCESSING to "YUV_REPROCESSING",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_DEPTH_OUTPUT to "DEPTH_OUTPUT",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_CONSTRAINED_HIGH_SPEED_VIDEO to "CONSTRAINED_HIGH_SPEED_VIDEO",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_MOTION_TRACKING to "MOTION_TRACKING",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_LOGICAL_MULTI_CAMERA to "LOGICAL_MULTI_CAMERA",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_MONOCHROME to "MONOCHROME",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_SECURE_IMAGE_DATA to "SECURE_IMAGE_DATA",
        CameraMetadata.REQUEST_AVAILABLE_CAPABILITIES_SYSTEM_CAMERA to "SYSTEM_CAMERA"
    )
}
