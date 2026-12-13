package com.watchtracker.tv

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import kotlin.math.max
import kotlin.math.min

/** Visual language of the player: one place for colours and sizes (TV: 1 dp = 2 px at the BRAVIA's 1080p/320 dpi). */
object Ui {
    val ACCENT = Color.parseColor("#F5F3EF")          // the same as the pages
    val PANEL = Color.parseColor("#F0141415")
    val SCRIM = Color.parseColor("#CC000000")
    val FOCUS_BG = Color.parseColor("#F5F3EF")
    val FOCUS_FG = Color.parseColor("#0B0B0C")
    val TEXT = Color.parseColor("#F5F3EF")
    val DIM = Color.parseColor("#A9A7A3")

    fun dp(c: Context, v: Float) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, c.resources.displayMetrics)
    fun dpi(c: Context, v: Float) = dp(c, v).toInt()
    fun round(color: Int, radiusPx: Float) = GradientDrawable().apply { setColor(color); cornerRadius = radiusPx }
}

enum class Icon { PLAY, PAUSE, BACK10, FWD10, NEXT, SUBS, SPEED, SETTINGS, CLOSE, LEAVE }

/** A focusable round icon button; focus = filled light disc with a dark glyph, slightly enlarged. */
class IconButton(ctx: Context, var icon: Icon, val label: String, private val big: Boolean = false,
                 private val sizeDp: Float = if (big) 52f else 44f) : View(ctx) {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    var idle = Color.TRANSPARENT            // the disc while not focused
    private val path = Path()
    private val disc = Paint(Paint.ANTI_ALIAS_FLAG)

    init {
        isFocusable = true; isClickable = true; isFocusableInTouchMode = false
        contentDescription = label
        val s = Ui.dpi(ctx, sizeDp)
        minimumWidth = s; minimumHeight = s
        setOnFocusChangeListener { _, f -> animate().scaleX(if (f) 1.12f else 1f).scaleY(if (f) 1.12f else 1f).setDuration(120).start(); invalidate() }
    }

    override fun onMeasure(w: Int, h: Int) {
        val s = Ui.dpi(context, sizeDp)
        setMeasuredDimension(s, s)
    }

    override fun onDraw(c: Canvas) {
        val w = width.toFloat(); val h = height.toFloat(); val cx = w / 2; val cy = h / 2; val r = min(w, h) / 2
        val on = isFocused
        disc.color = if (on) Ui.FOCUS_BG else idle
        c.drawCircle(cx, cy, r, disc)
        val fg = if (on) Ui.FOCUS_FG else Ui.TEXT
        p.color = fg; p.style = Paint.Style.FILL; p.strokeWidth = r * 0.12f; p.strokeCap = Paint.Cap.ROUND
        val u = r * 0.5f   // glyph half-size
        path.reset()
        when (icon) {
            Icon.PLAY -> { path.moveTo(cx - u * 0.6f, cy - u); path.lineTo(cx + u * 0.95f, cy); path.lineTo(cx - u * 0.6f, cy + u); path.close(); c.drawPath(path, p) }
            Icon.PAUSE -> { c.drawRoundRect(cx - u * 0.8f, cy - u, cx - u * 0.2f, cy + u, 3f, 3f, p); c.drawRoundRect(cx + u * 0.2f, cy - u, cx + u * 0.8f, cy + u, 3f, 3f, p) }
            Icon.NEXT -> {
                path.moveTo(cx - u * 0.9f, cy - u); path.lineTo(cx + u * 0.5f, cy); path.lineTo(cx - u * 0.9f, cy + u); path.close(); c.drawPath(path, p)
                c.drawRoundRect(cx + u * 0.6f, cy - u, cx + u, cy + u, 3f, 3f, p)
            }
            Icon.BACK10, Icon.FWD10 -> {
                val dir = if (icon == Icon.BACK10) -1f else 1f
                p.style = Paint.Style.STROKE
                val rect = RectF(cx - u * 1.1f, cy - u * 1.1f, cx + u * 1.1f, cy + u * 1.1f)
                c.drawArc(rect, if (dir < 0) -60f else 240f, if (dir < 0) -290f else 290f, false, p)
                // arrow head at the open end (top)
                p.style = Paint.Style.FILL
                val hx = cx + dir * u * 0.0f; val hy = cy - u * 1.1f
                path.moveTo(hx, hy - u * 0.45f); path.lineTo(hx + dir * u * 0.55f, hy); path.lineTo(hx, hy + u * 0.45f); path.close()
                c.drawPath(path, p)
                p.textSize = u * 1.0f; p.textAlign = Paint.Align.CENTER; p.typeface = Typeface.DEFAULT_BOLD
                c.drawText("10", cx, cy + u * 0.38f, p)
            }
            Icon.SUBS -> {
                p.style = Paint.Style.STROKE
                c.drawRoundRect(cx - u * 1.3f, cy - u * 0.95f, cx + u * 1.3f, cy + u * 0.95f, u * 0.3f, u * 0.3f, p)
                p.style = Paint.Style.FILL
                c.drawRoundRect(cx - u * 0.85f, cy - u * 0.1f, cx - u * 0.1f, cy + u * 0.18f, 2f, 2f, p)
                c.drawRoundRect(cx + u * 0.15f, cy - u * 0.1f, cx + u * 0.85f, cy + u * 0.18f, 2f, 2f, p)
                c.drawRoundRect(cx - u * 0.85f, cy + u * 0.38f, cx + u * 0.3f, cy + u * 0.64f, 2f, 2f, p)
            }
            Icon.SPEED -> {
                p.style = Paint.Style.STROKE
                val rect = RectF(cx - u * 1.2f, cy - u * 1.2f, cx + u * 1.2f, cy + u * 1.2f)
                c.drawArc(rect, 150f, 240f, false, p)
                c.drawLine(cx, cy, cx + u * 0.7f, cy - u * 0.65f, p)
                p.style = Paint.Style.FILL; c.drawCircle(cx, cy, u * 0.16f, p)
            }
            Icon.SETTINGS -> {
                p.style = Paint.Style.STROKE
                for ((i, k) in floatArrayOf(-0.8f, 0f, 0.8f).withIndex()) {
                    c.drawLine(cx - u * 1.2f, cy + u * k, cx + u * 1.2f, cy + u * k, p)
                    val kx = cx + u * floatArrayOf(-0.4f, 0.5f, -0.1f)[i]
                    p.style = Paint.Style.FILL; c.drawCircle(kx, cy + u * k, u * 0.3f, p); p.style = Paint.Style.STROKE
                }
            }
            Icon.LEAVE -> {
                p.style = Paint.Style.STROKE
                c.drawLine(cx - u * 0.9f, cy, cx + u * 0.9f, cy, p)
                c.drawLine(cx - u * 0.9f, cy, cx - u * 0.15f, cy - u * 0.75f, p); c.drawLine(cx - u * 0.9f, cy, cx - u * 0.15f, cy + u * 0.75f, p)
            }
            Icon.CLOSE -> { p.style = Paint.Style.STROKE; c.drawLine(cx - u, cy - u, cx + u, cy + u, p); c.drawLine(cx + u, cy - u, cx - u, cy + u, p) }
        }
    }
}

/** Progress / buffered / scrub position. Focusable: Left/Right is handled by the activity (accelerating, debounced commit). */
class TvSeekBar(ctx: Context) : View(ctx) {
    var durationMs = 0L; var positionMs = 0L; var bufferedMs = 0L
    var scrubMs = -1L                       // >= 0 while the user is scrubbing
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private val bubble = Paint(Paint.ANTI_ALIAS_FLAG)
    /** Touch: the position under the finger, and whether it was lifted (then it is the choice). */
    var onDrag: ((Long, Boolean) -> Unit)? = null

    @android.annotation.SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(e: android.view.MotionEvent): Boolean {
        val go = onDrag ?: return super.onTouchEvent(e)
        if (durationMs <= 0 || width <= 0) return true
        val pad = Ui.dp(context, THUMB)
        val at = (durationMs * ((e.x - pad) / (width - 2 * pad)).coerceIn(0f, 1f)).toLong()
        when (e.actionMasked) {
            android.view.MotionEvent.ACTION_DOWN -> { parent?.requestDisallowInterceptTouchEvent(true); go(at, false) }
            android.view.MotionEvent.ACTION_MOVE -> go(at, false)
            android.view.MotionEvent.ACTION_UP, android.view.MotionEvent.ACTION_CANCEL -> go(at, true)
        }
        return true
    }

    init {
        isFocusable = true; isClickable = true
        setOnFocusChangeListener { _, _ -> invalidate() }
        minimumHeight = Ui.dpi(ctx, 34f)
    }

    override fun onMeasure(w: Int, h: Int) = setMeasuredDimension(MeasureSpec.getSize(w), Ui.dpi(context, 34f))

    override fun onDraw(c: Canvas) {
        // the line ends half a thumb before the view does: at 0:00 the thumb is still whole
        val x0 = Ui.dp(context, THUMB); val w = width - 2 * x0; val cy = height / 2f
        val th = Ui.dp(context, if (isFocused) 5f else 3.5f)
        val d = max(1L, durationMs).toFloat()
        val shown = if (scrubMs >= 0) scrubMs else positionMs
        p.style = Paint.Style.FILL
        p.color = Color.parseColor("#4DFFFFFF")
        c.drawRoundRect(x0, cy - th / 2, x0 + w, cy + th / 2, th, th, p)
        p.color = Color.parseColor("#80FFFFFF")
        c.drawRoundRect(x0, cy - th / 2, x0 + w * (bufferedMs / d).coerceIn(0f, 1f), cy + th / 2, th, th, p)
        val x = x0 + w * (shown / d).coerceIn(0f, 1f)
        p.color = Ui.ACCENT
        c.drawRoundRect(x0, cy - th / 2, x, cy + th / 2, th, th, p)
        val r = Ui.dp(context, if (isFocused || onDrag != null) THUMB else 0f)
        if (r > 0) { p.color = Color.WHITE; c.drawCircle(x, cy, r, p) }
        if (scrubMs >= 0) {   // time bubble above the thumb
            val t = fmtTime(scrubMs)
            bubble.textSize = Ui.dp(context, 13f); bubble.color = Ui.FOCUS_FG; bubble.typeface = Typeface.DEFAULT_BOLD; bubble.textAlign = Paint.Align.CENTER
            val tw = bubble.measureText(t) + Ui.dp(context, 14f)
            val bx = x.coerceIn(tw / 2, width - tw / 2)
            p.color = Ui.FOCUS_BG
            c.drawRoundRect(bx - tw / 2, -Ui.dp(context, 28f), bx + tw / 2, -Ui.dp(context, 4f), 12f, 12f, p)
            c.drawText(t, bx, -Ui.dp(context, 10f), bubble)
        }
    }

    override fun onKeyDown(k: Int, e: KeyEvent?) = false

    private companion object { const val THUMB = 8f }      // radius, dp
}

fun fmtTime(ms: Long): String {
    val s = (ms.coerceAtLeast(0) / 1000)
    val h = s / 3600; val m = (s % 3600) / 60; val sec = s % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, sec) else "%d:%02d".format(m, sec)
}

/** One selectable line of the settings panel. Focus = light bar with dark text. */
class MenuRow(ctx: Context, val title: String, var value: String? = null, var checked: Boolean = false,
              var chevron: Boolean = false, var active: Boolean = true) : LinearLayout(ctx) {
    private val check = TextView(ctx)
    private val t = TextView(ctx)
    private val v = TextView(ctx)
    var onLeftRight: ((Int) -> Boolean)? = null     // adjustable rows (-1 / +1)

    init {
        orientation = HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
        isFocusable = active; isClickable = active
        val pad = Ui.dpi(ctx, 14f)
        setPadding(pad, Ui.dpi(ctx, 9f), pad, Ui.dpi(ctx, 9f))
        check.apply { setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f); width = Ui.dpi(ctx, 22f); text = if (checked) "✓" else "" }
        t.apply { setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f); text = title; setSingleLine(); ellipsize = android.text.TextUtils.TruncateAt.END }
        v.apply { setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f); setSingleLine(); ellipsize = android.text.TextUtils.TruncateAt.END; maxWidth = Ui.dpi(ctx, 120f); gravity = Gravity.END; setPadding(Ui.dpi(ctx, 10f), 0, 0, 0) }
        addView(check); addView(t, LayoutParams(0, -2, 1f)); addView(v, LayoutParams(-2, -2))
        setOnFocusChangeListener { _, _ -> paint() }
        setOnKeyListener { _, k, e ->
            if (e.action == KeyEvent.ACTION_DOWN && (k == KeyEvent.KEYCODE_DPAD_LEFT || k == KeyEvent.KEYCODE_DPAD_RIGHT))
                onLeftRight?.invoke(if (k == KeyEvent.KEYCODE_DPAD_LEFT) -1 else 1) ?: false
            else false
        }
        refresh()
    }

    fun refresh() {
        check.text = if (checked) "✓" else ""
        v.text = (value ?: "") + if (chevron) "  ›" else ""
        paint()
    }

    private fun paint() {
        val f = isFocused
        background = if (f) Ui.round(Ui.FOCUS_BG, Ui.dp(context, 10f)) else null
        val fg = when { f -> Ui.FOCUS_FG; !active -> Ui.DIM; else -> Ui.TEXT }
        check.setTextColor(if (f) Ui.FOCUS_FG else Ui.ACCENT); t.setTextColor(fg); v.setTextColor(if (f) Ui.FOCUS_FG else Ui.DIM)
        alpha = if (active) 1f else 0.6f
    }
}
