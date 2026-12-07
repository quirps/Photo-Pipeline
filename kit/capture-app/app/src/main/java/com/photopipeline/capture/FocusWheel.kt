package com.photopipeline.capture

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.view.HapticFeedbackConstants
import android.view.MotionEvent
import android.view.View
import java.util.Locale
import kotlin.math.roundToInt

/**
 * Large, deliberately slow focus wheel. A full track swipe covers the whole
 * diopter range over 1.6 screen widths, which makes fine focus easy with
 * clumsy fingers. Dragging it always means manual focus.
 */
class FocusWheel(context: Context) : View(context) {

    var onChange: ((Float) -> Unit)? = null
    var onStart: (() -> Unit)? = null
    var onEnd: (() -> Unit)? = null

    private var minDiopters = 0f
    private var progress = 0f
    private var dragging = false
    private var downX = 0f
    private var startProgress = 0f
    private var lastTick = -1

    private val track = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.argb(110, 120, 130, 142)
    }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(120, 200, 255)
    }
    private val tick = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.argb(160, 220, 230, 240)
        strokeWidth = dp(1f)
    }
    private val knob = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(245, 247, 250)
    }
    private val knobRing = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = dp(2f)
        color = Color.rgb(120, 200, 255)
    }
    private val valuePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(238, 242, 247)
        textAlign = Paint.Align.CENTER
        isFakeBoldText = true
    }
    private val endPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(154, 166, 178)
        textAlign = Paint.Align.CENTER
    }

    fun setRange(minDiopters: Float) {
        this.minDiopters = minDiopters.coerceAtLeast(0f)
        invalidate()
    }

    fun setProgress(value: Float) {
        progress = value.coerceIn(0f, 1f)
        invalidate()
    }

    fun progress(): Float = progress

    fun diopter(): Float = progress * minDiopters

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val left = trackLeft()
        val right = trackRight()
        val centerY = height * 0.62f
        val radius = dp(9f)

        valuePaint.textSize = dp(21f)
        endPaint.textSize = dp(11f)

        endPaint.textAlign = Paint.Align.LEFT
        canvas.drawText("FOCUS", left, dp(12f), endPaint)
        endPaint.textAlign = Paint.Align.RIGHT
        canvas.drawText("SLOW DRAG", right, dp(12f), endPaint)

        val distance = if (minDiopters <= 0f) {
            "fixed focus"
        } else if (progress <= 0.005f) {
            "∞"
        } else {
            String.format(Locale.US, "%.0f cm", 100f / (progress * minDiopters))
        }
        canvas.drawText(distance, width / 2f, height * 0.34f, valuePaint)

        val trackRect = RectF(left, centerY - radius, right, centerY + radius)
        canvas.drawRoundRect(trackRect, radius, radius, track)
        val fillRight = left + (right - left) * progress
        if (fillRight > left) {
            canvas.drawRoundRect(RectF(left, centerY - radius, fillRight, centerY + radius), radius, radius, fill)
        }

        for (i in 0..10) {
            val x = left + (right - left) * (i / 10f)
            val tall = i % 5 == 0
            canvas.drawLine(
                x, centerY + radius + dp(6f),
                x, centerY + radius + dp(if (tall) 14f else 9f),
                tick
            )
        }

        val knobX = left + (right - left) * progress
        canvas.drawCircle(knobX, centerY, dp(19f), knob)
        canvas.drawCircle(knobX, centerY, dp(19f), knobRing)

        endPaint.textAlign = Paint.Align.LEFT
        canvas.drawText("∞", left, height - dp(2f), endPaint)
        endPaint.textAlign = Paint.Align.RIGHT
        val closest = if (minDiopters > 0f) {
            String.format(Locale.US, "%.0f cm", 100f / minDiopters)
        } else {
            "closest"
        }
        canvas.drawText(closest, right, height - dp(2f), endPaint)

        if (!isEnabled) {
            canvas.drawColor(Color.argb(90, 0, 0, 0))
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (!isEnabled) return false
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                parent?.requestDisallowInterceptTouchEvent(true)
                dragging = true
                downX = event.x
                startProgress = progress
                onStart?.invoke()
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                if (!dragging) return false
                val span = (trackRight() - trackLeft()) * SENSITIVITY
                if (span > 1f) {
                    progress = (startProgress + (event.x - downX) / span).coerceIn(0f, 1f)
                    val tickNow = (progress * 20f).roundToInt()
                    if (tickNow != lastTick) {
                        lastTick = tickNow
                        performHapticFeedback(HapticFeedbackConstants.CLOCK_TICK)
                    }
                    invalidate()
                    onChange?.invoke(progress)
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                if (!dragging) return false
                dragging = false
                onEnd?.invoke()
                performClick()
                return true
            }
        }
        return super.onTouchEvent(event)
    }

    override fun performClick(): Boolean {
        super.performClick()
        return true
    }

    private fun trackLeft(): Float = paddingLeft + dp(6f)

    private fun trackRight(): Float = width - paddingRight - dp(6f)

    private fun dp(value: Float): Float = value * resources.displayMetrics.density

    private companion object {
        const val SENSITIVITY = 1.6f
    }
}
