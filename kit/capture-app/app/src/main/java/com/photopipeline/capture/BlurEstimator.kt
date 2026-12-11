package com.photopipeline.capture

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import kotlin.math.max

/**
 * Fast on-device blur estimate so the camera can show a retake prompt the moment
 * a shot lands, without waiting for the upload round-trip.
 *
 * Score = variance of a 4-neighbour Laplacian on a downscaled grayscale copy.
 * Sharp, high-detail shots score high; out-of-focus shots score low. The number
 * is scaled for ~512px images, so it is not the same value the server's OpenCV
 * pass reports for the full-resolution frame - treat it as a fast pre-check.
 */
object BlurEstimator {

    // Tuned conservatively for ~512px previews: only clearly soft shots prompt.
    // Raise to be stricter, lower to be more forgiving.
    const val ALERT_THRESHOLD = 60.0
    private const val TARGET_SIDE = 512

    fun score(jpeg: ByteArray): Double {
        val bitmap = decode(jpeg, TARGET_SIDE) ?: return Double.MAX_VALUE
        return try {
            laplacianVariance(bitmap)
        } finally {
            bitmap.recycle()
        }
    }

    /** Decode a display-sized preview for the retake dialog. */
    fun preview(jpeg: ByteArray, maxSide: Int = 900): Bitmap? = decode(jpeg, maxSide)

    private fun decode(jpeg: ByteArray, maxSide: Int): Bitmap? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        runCatching { BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, bounds) }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
        var sample = 1
        while (max(bounds.outWidth, bounds.outHeight) / sample > maxSide && sample < 16) {
            sample *= 2
        }
        val options = BitmapFactory.Options().apply {
            inSampleSize = sample
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        return runCatching {
            BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, options)
        }.getOrNull()
    }

    private fun laplacianVariance(bitmap: Bitmap): Double {
        val width = bitmap.width
        val height = bitmap.height
        if (width < 3 || height < 3) return 0.0
        val pixels = IntArray(width * height)
        bitmap.getPixels(pixels, 0, width, 0, 0, width, height)
        val gray = DoubleArray(pixels.size)
        for (index in pixels.indices) {
            val pixel = pixels[index]
            val r = (pixel shr 16) and 0xFF
            val g = (pixel shr 8) and 0xFF
            val b = pixel and 0xFF
            gray[index] = 0.299 * r + 0.587 * g + 0.114 * b
        }
        var sum = 0.0
        var sumSq = 0.0
        var count = 0
        for (y in 1 until height - 1) {
            var index = y * width + 1
            for (x in 1 until width - 1) {
                val center = gray[index]
                val lap = 4.0 * center -
                    gray[index - 1] - gray[index + 1] -
                    gray[index - width] - gray[index + width]
                sum += lap
                sumSq += lap * lap
                count += 1
                index += 1
            }
        }
        if (count == 0) return 0.0
        val mean = sum / count
        val variance = sumSq / count - mean * mean
        return if (variance < 0.0) 0.0 else variance
    }
}
