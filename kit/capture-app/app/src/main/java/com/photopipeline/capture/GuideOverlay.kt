package com.photopipeline.capture

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.os.SystemClock
import android.view.View
import kotlin.math.min

/** Dims everything outside the centered 1:1 guide and shows focus feedback. */
class GuideOverlay(context: Context) : View(context) {

    private val shade = Paint().apply { color = Color.argb(118, 0, 0, 0) }
    private val border = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = dp(1.5f)
        color = Color.argb(215, 255, 255, 255)
    }
    private val corner = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = dp(4f)
        strokeCap = Paint.Cap.ROUND
        color = Color.WHITE
    }
    private val labelPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(233, 213, 255)
        textSize = dp(11f)
        isFakeBoldText = true
    }
    private val labelBg = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.argb(200, 18, 21, 26)
    }
    private val focusPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = dp(2.5f)
        color = Color.WHITE
    }

    private var focusX = -1f
    private var focusY = -1f
    private var focusVisible = false
    private var focusOk: Boolean? = null
    private var focusShownAt = 0L
    private var topInset = 0
    private var bottomInset = 0

    fun setInsets(top: Int, bottom: Int) {
        if (top == topInset && bottom == bottomInset) return
        topInset = top.coerceAtLeast(0)
        bottomInset = bottom.coerceAtLeast(0)
        invalidate()
    }

    fun guideRect(viewWidth: Int, viewHeight: Int): RectF {
        val availableTop = topInset.toFloat()
        val availableBottom = (viewHeight - bottomInset).toFloat()
        val availableHeight = (availableBottom - availableTop).coerceAtLeast(1f)
        val side = min(viewWidth * 0.96f, availableHeight * 0.98f).coerceAtLeast(64f)
        val left = (viewWidth - side) / 2f
        val top = availableTop + (availableHeight - side) / 2f
        return RectF(left, top, left + side, top + side)
    }

    fun showFocus(x: Float, y: Float) {
        focusX = x
        focusY = y
        focusVisible = true
        focusOk = null
        focusShownAt = SystemClock.elapsedRealtime()
        invalidate()
        postDelayed({ invalidate() }, 1400)
    }

    fun setFocusResult(ok: Boolean) {
        focusOk = ok
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val guide = guideRect(width, height)

        canvas.drawRect(0f, 0f, width.toFloat(), guide.top, shade)
        canvas.drawRect(0f, guide.bottom, width.toFloat(), height.toFloat(), shade)
        canvas.drawRect(0f, guide.top, guide.left, guide.bottom, shade)
        canvas.drawRect(guide.right, guide.top, width.toFloat(), guide.bottom, shade)

        val radius = dp(8f)
        canvas.drawRoundRect(guide, radius, radius, border)
        drawCorners(canvas, guide)

        val tag = "1:1"
        val pad = dp(6f)
        val textWidth = labelPaint.measureText(tag)
        val textHeight = labelPaint.descent() - labelPaint.ascent()
        val bx = guide.left + dp(8f)
        val by = guide.top + dp(8f)
        canvas.drawRoundRect(
            bx, by, bx + textWidth + pad * 2, by + textHeight + pad * 1.4f,
            dp(4f), dp(4f), labelBg
        )
        canvas.drawText(tag, bx + pad, by + pad * 0.8f - labelPaint.ascent(), labelPaint)

        if (focusVisible) {
            val elapsed = SystemClock.elapsedRealtime() - focusShownAt
            if (elapsed < 1200 || focusOk == null) {
                focusPaint.color = when (focusOk) {
                    true -> Color.rgb(120, 240, 170)
                    false -> Color.rgb(255, 150, 150)
                    null -> Color.WHITE
                }
                val radiusFocus = dp(34f)
                canvas.drawCircle(focusX, focusY, radiusFocus, focusPaint)
                canvas.drawCircle(focusX, focusY, dp(3f), focusPaint)
            }
        }
    }

    private fun drawCorners(canvas: Canvas, rect: RectF) {
        val length = dp(20f)
        val inset = dp(2f)
        val r = rect
        canvas.drawLine(r.left - inset, r.top + length, r.left - inset, r.top - inset, corner)
        canvas.drawLine(r.left - inset, r.top - inset, r.left + length, r.top - inset, corner)
        canvas.drawLine(r.right - length, r.top - inset, r.right + inset, r.top - inset, corner)
        canvas.drawLine(r.right + inset, r.top - inset, r.right + inset, r.top + length, corner)
        canvas.drawLine(r.left - inset, r.bottom - length, r.left - inset, r.bottom + inset, corner)
        canvas.drawLine(r.left - inset, r.bottom + inset, r.left + length, r.bottom + inset, corner)
        canvas.drawLine(r.right - length, r.bottom + inset, r.right + inset, r.bottom + inset, corner)
        canvas.drawLine(r.right + inset, r.bottom + inset, r.right + inset, r.bottom - length, corner)
    }

    private fun dp(value: Float): Float = value * resources.displayMetrics.density
}
