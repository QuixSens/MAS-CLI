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

    /** A short turn in the arrow's direction and back (the skip buttons), or a soft press for the others. */
    fun nudge() {
        val turn = when (icon) { Icon.BACK10 -> -38f; Icon.FWD10 -> 38f; else -> 0f }
        animate().cancel()
        if (turn != 0f) {
            rotation = 0f
            animate().rotation(turn).setDuration(110).setInterpolator(android.view.animation.DecelerateInterpolator())
                .withEndAction { animate().rotation(0f).setDuration(260).setInterpolator(android.view.animation.OvershootInterpolator(2.2f)).start() }.start()
        } else {
            animate().scaleX(0.88f).scaleY(0.88f).setDuration(80)
                .withEndAction { animate().scaleX(1f).scaleY(1f).setDuration(220).setInterpolator(android.view.animation.OvershootInterpolator(2.5f)).start() }.start()
        }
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
        p.color = fg; p.style = Paint.Style.FILL; p.strokeWidth = r * 0.12f; p.strokeCap = Paint.Cap.ROUND; p.strokeJoin = Paint.Join.MITER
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
                // a thin circular arrow, open at the top, with a small chevron head and "10" inside
                val dir = if (icon == Icon.BACK10) -1f else 1f
                val rr = u * 1.15f
                p.style = Paint.Style.STROKE; p.strokeWidth = max(Ui.dp(context, 1.6f), r * 0.075f); p.strokeJoin = Paint.Join.ROUND
                val rect = RectF(cx - rr, cy - rr, cx + rr, cy + rr)
                // 0 deg = 3 o'clock, positive = clockwise on screen. Forward: from the gap at the top right, round
                // the bottom, up the left, ending just left of 12 o'clock where the head points right. Back: mirrored.
                if (dir > 0) c.drawArc(rect, -40f, 300f, false, p) else c.drawArc(rect, -140f, -300f, false, p)
                val hx = cx - dir * rr * 0.17f; val hy = cy - rr * 0.985f      // the arc's end
                val k = u * 0.34f
                path.moveTo(hx - dir * k * 0.9f, hy - k); path.lineTo(hx + dir * k * 0.15f, hy); path.lineTo(hx - dir * k * 0.9f, hy + k)
                c.drawPath(path, p)
                p.style = Paint.Style.FILL
                p.textSize = u * 0.82f; p.textAlign = Paint.Align.CENTER; p.typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
                c.drawText("10", cx, cy + u * 0.3f, p)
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

/** The mark beside a choice: a ring, filled with an animated dot when it is the one in use. */
class ChoiceMark(ctx: Context) : View(ctx) {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private var fill = 0f
    var color = Ui.ACCENT; set(v) { field = v; invalidate() }
    var hollow = Color.parseColor("#66F5F3EF"); set(v) { field = v; invalidate() }
    var checked = false
        private set

    fun set(on: Boolean, animate: Boolean) {
        if (on == checked && (fill == (if (on) 1f else 0f))) return
        checked = on
        if (!animate) { fill = if (on) 1f else 0f; invalidate(); return }
        android.animation.ValueAnimator.ofFloat(fill, if (on) 1f else 0f).apply {
            duration = if (on) 240 else 140
            interpolator = if (on) android.view.animation.OvershootInterpolator(2f) else android.view.animation.AccelerateInterpolator()
            addUpdateListener { fill = it.animatedValue as Float; invalidate() }
        }.start()
    }

    override fun onMeasure(w: Int, h: Int) { val s = Ui.dpi(context, 18f); setMeasuredDimension(s, s) }

    override fun onDraw(c: Canvas) {
        val cx = width / 2f; val cy = height / 2f; val r = min(width, height) / 2f - Ui.dp(context, 1.5f)
        p.style = Paint.Style.STROKE; p.strokeWidth = Ui.dp(context, 1.6f)
        p.color = if (checked) color else hollow
        c.drawCircle(cx, cy, r, p)
        if (fill > 0.01f) { p.style = Paint.Style.FILL; p.color = color; c.drawCircle(cx, cy, r * 0.52f * fill, p) }
    }
}

/** One selectable line of the settings panel. Focus = light bar with dark text; the one in use has a filled mark. */
class MenuRow(ctx: Context, val title: String, var value: String? = null, var checked: Boolean = false,
              var chevron: Boolean = false, var active: Boolean = true, private val choice: Boolean = false) : LinearLayout(ctx) {
    private val mark = ChoiceMark(ctx)
    private val t = TextView(ctx)
    private val v = TextView(ctx)
    var onLeftRight: ((Int) -> Boolean)? = null     // adjustable rows (-1 / +1)

    init {
        orientation = HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
        isFocusable = active; isClickable = active
        val pad = Ui.dpi(ctx, 14f)
        setPadding(pad, Ui.dpi(ctx, 10f), pad, Ui.dpi(ctx, 10f))
        t.apply { setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f); text = title; setSingleLine(); ellipsize = android.text.TextUtils.TruncateAt.END }
        v.apply { setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f); setSingleLine(); ellipsize = android.text.TextUtils.TruncateAt.END; maxWidth = Ui.dpi(ctx, 120f); gravity = Gravity.END; setPadding(Ui.dpi(ctx, 10f), 0, 0, 0) }
        // a choice (one of several) has a mark; plain rows and headings line up with its text
        if (choice || checked) addView(mark, LayoutParams(-2, -2).apply { rightMargin = Ui.dpi(ctx, 12f) })
        addView(t, LayoutParams(0, -2, 1f)); addView(v, LayoutParams(-2, -2))
        mark.set(checked, animate = false)
        setOnFocusChangeListener { _, _ -> paint() }
        setOnKeyListener { _, k, e ->
            if (e.action == KeyEvent.ACTION_DOWN && (k == KeyEvent.KEYCODE_DPAD_LEFT || k == KeyEvent.KEYCODE_DPAD_RIGHT))
                onLeftRight?.invoke(if (k == KeyEvent.KEYCODE_DPAD_LEFT) -1 else 1) ?: false
            else false
        }
        if (!active && !choice && title == title.uppercase()) {          // a heading ("AUDIO"); "No subtitles available" is not one
            t.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f); t.letterSpacing = 0.12f
            setPadding(pad, Ui.dpi(ctx, 14f), pad, Ui.dpi(ctx, 4f))
        }
        refresh()
    }

    /** The one in use changed while the page is open: move the mark without rebuilding the page. */
    fun mark(on: Boolean) { if (on != checked) { checked = on; mark.set(on, animate = true); paint() } }

    fun refresh() {
        mark.set(checked, animate = false)
        v.text = (value ?: "") + if (chevron) "  ›" else ""
        paint()
    }

    private fun paint() {
        val f = isFocused
        background = when {
            f -> Ui.round(Ui.FOCUS_BG, Ui.dp(context, 10f))
            checked && choice -> Ui.round(Color.parseColor("#1AF5F3EF"), Ui.dp(context, 10f))
            else -> null
        }
        val fg = when { f -> Ui.FOCUS_FG; !active -> Ui.DIM; else -> Ui.TEXT }
        mark.color = if (f) Ui.FOCUS_FG else Ui.ACCENT
        mark.hollow = if (f) Color.parseColor("#660B0B0C") else Color.parseColor("#66F5F3EF")
        t.setTextColor(fg); v.setTextColor(if (f) Ui.FOCUS_FG else Ui.DIM)
        t.typeface = if (checked && choice) Typeface.create("sans-serif-medium", Typeface.NORMAL) else Typeface.DEFAULT
        alpha = if (active) 1f else 0.6f
    }
}

/**
 * The answer to a skip by double tap or button: a soft half-disc on that side of the picture, three chevrons
 * that light up one after the other, and the total ("10 seconds", "20 seconds", ...). Fades in and out.
 */
class SeekPulse(ctx: Context) : View(ctx) {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Ui.TEXT; textAlign = Paint.Align.CENTER; typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setShadowLayer(8f, 0f, 1f, Color.parseColor("#99000000"))
    }
    private val chevron = Path()
    private var forward = true
    private var label = ""
    private var phase = 0f                    // 0..1, loops while shown: which chevron is lit
    private var wave = 0f                     // 0..1: the ripple from the tap
    private val loop = android.animation.ValueAnimator.ofFloat(0f, 1f).apply {
        duration = 720; repeatCount = android.animation.ValueAnimator.INFINITE
        addUpdateListener { phase = it.animatedValue as Float; invalidate() }
    }
    private var ripple: android.animation.ValueAnimator? = null
    private val hide = Runnable { animate().alpha(0f).setDuration(260).withEndAction { visibility = GONE; loop.cancel() }.start() }

    init { visibility = GONE; alpha = 0f; isClickable = false; isFocusable = false }

    fun show(forward: Boolean, seconds: Long) {
        val sideChanged = forward != this.forward
        this.forward = forward
        label = "$seconds seconds"
        removeCallbacks(hide)
        if (visibility != VISIBLE || sideChanged) { visibility = VISIBLE; alpha = 0f }
        animate().cancel(); animate().alpha(1f).setDuration(140).start()
        if (!loop.isStarted) loop.start()
        ripple?.cancel()
        ripple = android.animation.ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 420; interpolator = android.view.animation.DecelerateInterpolator()
            addUpdateListener { wave = it.animatedValue as Float; invalidate() }
            start()
        }
        postDelayed(hide, 650)
    }

    override fun onDetachedFromWindow() { loop.cancel(); ripple?.cancel(); super.onDetachedFromWindow() }

    override fun onDraw(c: Canvas) {
        val w = width.toFloat(); val h = height.toFloat()
        val side = w * 0.36f
        // the half-disc: centre off screen, so its edge is a gentle curve
        val ccx = if (forward) w + h * 0.55f - side else side - h * 0.55f
        val rad = h * 0.55f + side * 0.2f
        p.style = Paint.Style.FILL
        p.color = Color.parseColor("#1FFFFFFF"); c.drawCircle(ccx, h / 2, rad, p)
        if (wave in 0.01f..0.99f) {                      // ripple
            p.color = Color.argb((60 * (1 - wave)).toInt(), 255, 255, 255)
            c.drawCircle(ccx, h / 2, rad * (0.55f + 0.45f * wave), p)
        }
        // chevrons + label, centred in the visible part
        val mid = if (forward) w - side * 0.5f else side * 0.5f
        val s = Ui.dp(context, 9f); val gap = Ui.dp(context, 13f)
        p.style = Paint.Style.STROKE; p.strokeWidth = Ui.dp(context, 2.2f); p.strokeCap = Paint.Cap.ROUND; p.strokeJoin = Paint.Join.ROUND
        for (i in 0..2) {
            val lit = ((if (forward) i else 2 - i) / 3f)
            val d = ((phase - lit + 1f) % 1f)
            val a = (255 * (0.3f + 0.7f * (1f - (d * 3f).coerceAtMost(1f)))).toInt()
            p.color = Color.argb(a, 245, 243, 239)
            val x = mid + (i - 1) * gap
            val dir = if (forward) 1f else -1f
            chevron.reset()
            chevron.moveTo(x - dir * s * 0.45f, h / 2 - s * 0.8f - Ui.dp(context, 10f))
            chevron.lineTo(x + dir * s * 0.45f, h / 2 - Ui.dp(context, 10f))
            chevron.lineTo(x - dir * s * 0.45f, h / 2 + s * 0.8f - Ui.dp(context, 10f))
            c.drawPath(chevron, p)
        }
        text.textSize = Ui.dp(context, 13f)
        c.drawText(label, mid, h / 2 + Ui.dp(context, 22f), text)
    }
}
