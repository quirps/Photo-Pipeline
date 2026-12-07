package com.photopipeline.capture

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.media.ExifInterface
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/** Applies EXIF rotation and crops the captured JPEG to the on-screen 1:1 guide. */
object ImageProcessor {

    fun process(
        jpeg: ByteArray,
        viewWidth: Int,
        viewHeight: Int,
        guideLeft: Float,
        guideTop: Float,
        guideSide: Float
    ): ByteArray {
        val decoded = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) ?: return jpeg
        val upright = applyExif(decoded, jpeg)
        if (upright !== decoded) decoded.recycle()

        val width = upright.width
        val height = upright.height
        if (width <= 0 || height <= 0) {
            upright.recycle()
            return jpeg
        }

        var left: Int
        var top: Int
        var side: Int
        if (viewWidth > 0 && viewHeight > 0 && guideSide > 0f) {
            val scale = max(viewWidth.toFloat() / width, viewHeight.toFloat() / height)
            val offsetX = (width * scale - viewWidth) / 2f
            val offsetY = (height * scale - viewHeight) / 2f
            left = ((guideLeft + offsetX) / scale).roundToInt().coerceIn(0, width - 1)
            top = ((guideTop + offsetY) / scale).roundToInt().coerceIn(0, height - 1)
            val maxSide = min(width - left, height - top)
            if (maxSide < 64) {
                side = min(width, height) * 9 / 10
                left = (width - side) / 2
                top = (height - side) / 2
            } else {
                side = (guideSide / scale).roundToInt().coerceIn(64, maxSide)
            }
        } else {
            side = min(width, height) * 9 / 10
            left = (width - side) / 2
            top = (height - side) / 2
        }

        val cropped = Bitmap.createBitmap(upright, left, top, side, side)
        if (cropped !== upright) upright.recycle()

        val out = ByteArrayOutputStream()
        cropped.compress(Bitmap.CompressFormat.JPEG, 95, out)
        cropped.recycle()
        return out.toByteArray()
    }

    private fun applyExif(bitmap: Bitmap, jpeg: ByteArray): Bitmap {
        val orientation = try {
            val exif = ExifInterface(ByteArrayInputStream(jpeg))
            exif.getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
        } catch (_: Exception) {
            ExifInterface.ORIENTATION_NORMAL
        }
        val matrix = Matrix()
        when (orientation) {
            ExifInterface.ORIENTATION_ROTATE_90 -> matrix.postRotate(90f)
            ExifInterface.ORIENTATION_ROTATE_180 -> matrix.postRotate(180f)
            ExifInterface.ORIENTATION_ROTATE_270 -> matrix.postRotate(270f)
            ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> matrix.postScale(-1f, 1f)
            ExifInterface.ORIENTATION_FLIP_VERTICAL -> matrix.postScale(1f, -1f)
            ExifInterface.ORIENTATION_TRANSPOSE -> {
                matrix.postRotate(90f)
                matrix.postScale(-1f, 1f)
            }
            ExifInterface.ORIENTATION_TRANSVERSE -> {
                matrix.postRotate(270f)
                matrix.postScale(-1f, 1f)
            }
        }
        if (matrix.isIdentity) return bitmap
        return Bitmap.createBitmap(bitmap, 0, 0, bitmap.width, bitmap.height, matrix, true)
    }
}
