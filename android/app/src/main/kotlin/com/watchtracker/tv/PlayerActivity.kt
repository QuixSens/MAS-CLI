package com.watchtracker.tv

import android.content.Context
import android.content.pm.ActivityInfo
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.SpannableStringBuilder
import android.text.style.BackgroundColorSpan
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.GestureDetector
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.common.Format
import androidx.media3.common.text.Cue
import androidx.media3.common.text.CueGroup
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.SeekParameters
import androidx.media3.exoplayer.audio.AudioSink
import androidx.media3.exoplayer.audio.DefaultAudioSink
import androidx.media3.exoplayer.audio.ForwardingAudioSink
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import androidx.media3.ui.SubtitleView
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.Locale

/**
 * Native playback screen (contract C1 in docs\TV.md; UI and behaviour in docs\TV-PLAYER.md).
 * One instance; a new open() replaces the item. Controls, settings panel, subtitle styling, sound profiles,
 * recovery and the "next episode" flow live here; Python only ever sees the C1 events.
 */
class PlayerActivity : AppCompatActivity() {

    private class Skip(val start: Double, val end: Double, val label: String) { var done = false }

    private class Item(val id: String, val title: String, val show: String = "") {
        var opened = false
        var closed = false
        var errorEmitted = false
        var startMs = 0L
        var fromZero = false             // the viewer agreed to start a file that cannot be resumed from 0
        var mayContinue = false          // Python will open the next episode after `ended`
        var nextLabel = ""
        var skips: List<Skip> = emptyList()      // YouTube: parts to pass over (SponsorBlock), each once
        var local = false                // a downloaded file
        var relinks = 0                  // fresh addresses asked for
        var startedAt = System.currentTimeMillis()
    }

    private val ui = Handler(Looper.getMainLooper())
    private lateinit var prefs: PlayerPrefs
    private lateinit var root: FrameLayout
    private lateinit var playerView: PlayerView
    private lateinit var subView: SubtitleView
    private lateinit var topBar: LinearLayout
    private lateinit var titleView: TextView
    private lateinit var statusLine: TextView
    private lateinit var bottomBar: LinearLayout
    private lateinit var seekBar: TvSeekBar
    private lateinit var timeNow: TextView
    private lateinit var timeTotal: TextView
    private lateinit var btnPlay: IconButton
    private lateinit var btnBack: IconButton
    private lateinit var btnFwd: IconButton
    private lateinit var btnNext: IconButton
    private lateinit var btnSubs: IconButton
    private lateinit var btnSpeed: IconButton
    private lateinit var btnSettings: IconButton
    private var centerBar: LinearLayout? = null      // phone: transport buttons in the middle of the picture
    private lateinit var hint: TextView              // phone: brightness / volume while swiping
    private lateinit var speedPill: TextView         // phone: double speed (held or being locked), high above the picture
    private lateinit var pulse: SeekPulse            // the answer to a skip
    private lateinit var loading: LinearLayout
    private lateinit var loadingText: TextView
    private lateinit var panel: LinearLayout
    private lateinit var panelTitle: TextView
    private lateinit var panelList: LinearLayout
    private lateinit var panelScroll: ScrollView
    private lateinit var panelFoot: TextView
    private lateinit var card: LinearLayout          // error / up-next card
    private lateinit var cardTitle: TextView
    private lateinit var cardBody: TextView
    private lateinit var cardButtons: LinearLayout

    private var player: ExoPlayer? = null
    @Volatile private var item: Item? = null
    private var mediaItem: MediaItem? = null
    private var httpFactory: DataSourceFactoryHolder? = null
    private var pendingSeekFrom = -1.0
    private var lastPos = 0.0
    private var lastDur: Double? = null

    // controls
    private var controlsVisible = false
    private var scrubTarget = -1L
    private var scrubHeld = 0
    private var stallS = 0
    private var bufferingSince = 0L
    private var quietUntil = 0L                    // programmatic play/pause (rebuilds) must not look like user actions

    // sound
    private val soundProc = SoundProcessor(SoundParams.of(SoundProfile.BALANCED))
    private var builtShape = ""
    private var forcePassthrough = false

    // recovery
    private var retries = 0
    private var failedAt = -1.0                      // where the last automatic retry began (s); retries reset after playing past it
    private var retryScheduled = false
    private var waitingId = ""                      // the item that did not open, while Python looks for another source
    private var relinkAsked = 0L                    // when Python was asked for a fresh address; 0: it was not
    private var cardKind = ""                        // "", "error", "next", "waiting"
    private var cardRetryable = false
    private var cardTick: Runnable? = null
    private var netCallback: ConnectivityManager.NetworkCallback? = null

    // panel
    private var panelOpen = false
    private var focusBeforePanel: View? = null
    private val pageStack = ArrayList<Pair<String, () -> Unit>>()
    private var lastCues: CueGroup? = null
    private var previewSubs = false

    /** Refuses encoded (passthrough) input so decoders produce PCM for the sound processor. */
    private class PcmOnlySink(d: AudioSink) : ForwardingAudioSink(d) {
        override fun supportsFormat(format: Format) = format.sampleMimeType == MimeTypes.AUDIO_RAW && super.supportsFormat(format)
        override fun getFormatSupport(format: Format) =
            if (format.sampleMimeType == MimeTypes.AUDIO_RAW) super.getFormatSupport(format) else AudioSink.SINK_FORMAT_UNSUPPORTED
    }

    private class DataSourceFactoryHolder(val factory: DefaultDataSource.Factory)

    /** The usual sources; an item tagged with a sound address is played as that sound joined to its picture. */
    private class JoiningSources(private val usual: DefaultMediaSourceFactory) : MediaSource.Factory by usual {
        override fun createMediaSource(mediaItem: MediaItem): MediaSource {
            val picture = usual.createMediaSource(mediaItem)
            val sound = mediaItem.localConfiguration?.tag as? String ?: return picture
            return MergingMediaSource(picture, usual.createMediaSource(MediaItem.fromUri(sound)))
        }
    }

    // ------------------------------------------------------------------------------------------------ ticks
    private val tick = object : Runnable {
        override fun run() {
            val p = player
            val it = item
            if (p != null && it != null && it.opened) {
                if (retries > 0 && p.isPlaying && posS(p) > failedAt + 60) { retries = 0; failedAt = -1.0 }
                emit("tick") {
                    put("position_s", posS(p)); put("duration_s", durS(p) ?: JSONObject.NULL)
                    put("paused", !p.playWhenReady); put("buffering", p.playbackState == Player.STATE_BUFFERING)
                    put("speed", p.playbackParameters.speed.toDouble())
                    LineMeter.bps()?.let { b -> put("net_bps", b) }
                }
            }
            watchdog()
            ui.postDelayed(this, 1000)
        }
    }

    private val uiTick = object : Runnable {
        override fun run() { refreshProgress(); passSkips(); ui.postDelayed(this, 250) }
    }

    private val hideControls = Runnable { if (canAutoHide()) setControls(false) }

    /** SponsorBlock: playing into a part to pass over jumps to its end, once (going back to it shows it). */
    private fun passSkips() {
        val p = player ?: return
        val it = item ?: return
        if (!it.opened || it.skips.isEmpty() || !p.isPlaying) return
        val pos = posS(p)
        val k = it.skips.firstOrNull { k -> !k.done && pos >= k.start && pos < k.end - 1 } ?: return
        k.done = true
        p.seekTo((k.end * 1000).toLong())
        flash("${k.label} skipped")
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        current = this
        prefs = PlayerPrefs(this)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        // Android 16+ sends the Back gesture here, not as a key (dispatchKeyEvent still gets a remote's Back key).
        onBackPressedDispatcher.addCallback(this, object : androidx.activity.OnBackPressedCallback(true) {
            override fun handleOnBackPressed() = onBack()
        })
        if (!App.instance.isTv) requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_FULLSCREEN or
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
        buildViews()
        applySubtitleStyle()
        setContentView(root)
        if (!App.instance.isTv) touchControls()
        ui.postDelayed(tick, 1000)
        ui.post(uiTick)
        registerNetwork()
        handleIntent(intent)
    }

    // ------------------------------------------------------------------------------------------------ views
    private val isTv get() = App.instance.isTv
    private fun sp(v: Float) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, v, resources.displayMetrics)
    private fun dp(v: Float) = Ui.dpi(this, v)

    private fun label(size: Float, color: Int = Ui.TEXT, bold: Boolean = false) = TextView(this).apply {
        setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(size)); setTextColor(color)
        if (bold) typeface = Typeface.DEFAULT_BOLD
    }

    private fun gradient(top: Int, bottom: Int) = GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM, intArrayOf(top, bottom))

    private fun buildViews() {
        root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        playerView = PlayerView(this).apply {
            useController = false
            setShowBuffering(PlayerView.SHOW_BUFFERING_NEVER)
            isFocusable = false
            subtitleView?.visibility = View.GONE          // we draw subtitles ourselves (own styling pipeline)
            resizeMode = resizeFor(prefs.resize)
            setKeepContentOnPlayerReset(true)
        }
        root.addView(playerView, FrameLayout.LayoutParams(-1, -1))
        subView = SubtitleView(this).apply { isFocusable = false }
        root.addView(subView, FrameLayout.LayoutParams(-1, -1))
        pulse = SeekPulse(this)
        root.addView(pulse, FrameLayout.LayoutParams(-1, -1))

        // top bar
        topBar = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; background = gradient(Color.parseColor("#CC000000"), Color.TRANSPARENT)
            setPadding(dp(32f), dp(20f), dp(32f), dp(44f)); visibility = View.GONE; alpha = 0f
        }
        titleView = label(15f, Ui.TEXT, true).apply { setShadowLayer(8f, 0f, 2f, Color.BLACK); setSingleLine(); ellipsize = android.text.TextUtils.TruncateAt.END }
        statusLine = label(11f, Ui.DIM).apply { setSingleLine(); setPadding(0, dp(4f), 0, 0) }
        if (isTv) { topBar.addView(titleView); topBar.addView(statusLine) }
        root.addView(topBar, FrameLayout.LayoutParams(-1, -2, Gravity.TOP))

        // bottom bar
        bottomBar = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; background = gradient(Color.TRANSPARENT, Color.parseColor("#E6000000"))
            setPadding(dp(32f), dp(60f), dp(32f), dp(18f)); visibility = View.GONE; alpha = 0f
            clipChildren = false; clipToPadding = false
        }
        val seekRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        timeNow = label(12f, Ui.TEXT, true).apply { minWidth = dp(54f); text = "0:00" }
        timeTotal = label(12f, Ui.DIM).apply { minWidth = dp(54f); gravity = Gravity.END; text = "0:00" }
        seekBar = TvSeekBar(this)
        seekRow.addView(timeNow); seekRow.addView(seekBar, LinearLayout.LayoutParams(0, -2, 1f).apply { setMargins(dp(10f), 0, dp(10f), 0) }); seekRow.addView(timeTotal)
        val btnRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL; setPadding(0, dp(6f), 0, 0); clipChildren = false; clipToPadding = false }
        btnPlay = IconButton(this, Icon.PAUSE, "Play / pause", big = true, sizeDp = if (isTv) 52f else 66f)
        btnBack = IconButton(this, Icon.BACK10, "Back 10 seconds", sizeDp = if (isTv) 44f else 50f)
        btnFwd = IconButton(this, Icon.FWD10, "Forward 10 seconds", sizeDp = if (isTv) 44f else 50f)
        btnNext = IconButton(this, Icon.NEXT, "Next episode").apply { visibility = View.GONE }
        btnSubs = IconButton(this, Icon.SUBS, "Audio and subtitles")
        btnSpeed = IconButton(this, Icon.SPEED, "Playback speed")
        btnSettings = IconButton(this, Icon.SETTINGS, "Settings")
        val gap = dp(8f)
        if (isTv) {
            for (b in listOf(btnPlay, btnBack, btnFwd, btnNext)) btnRow.addView(b, LinearLayout.LayoutParams(-2, -2).apply { rightMargin = gap })
            btnRow.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
            for (b in listOf(btnSubs, btnSpeed, btnSettings)) btnRow.addView(b, LinearLayout.LayoutParams(-2, -2).apply { leftMargin = gap })
            bottomBar.addView(seekRow); bottomBar.addView(btnRow)
        } else {
            // phone: leaving, the title and the menus on top; play and skips in the middle; only the seek bar below
            val names = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(8f), 0, dp(12f), 0) }
            names.addView(titleView); names.addView(statusLine)
            statusLine.ellipsize = android.text.TextUtils.TruncateAt.END
            topBar.orientation = LinearLayout.HORIZONTAL; topBar.gravity = Gravity.CENTER_VERTICAL
            topBar.addView(IconButton(this, Icon.LEAVE, "Back").apply { setOnClickListener { closeItem("quit", finishScreen = true) } })
            topBar.addView(names, LinearLayout.LayoutParams(0, -2, 1f))
            for (b in listOf(btnNext, btnSubs, btnSpeed, btnSettings)) topBar.addView(b, LinearLayout.LayoutParams(-2, -2).apply { leftMargin = gap })
            bottomBar.addView(seekRow)
            centerBar = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER; visibility = View.GONE; alpha = 0f
                btnPlay.idle = Color.parseColor("#66000000")
                for (b in listOf(btnBack, btnPlay, btnFwd)) addView(b, LinearLayout.LayoutParams(-2, -2).apply { setMargins(dp(30f), 0, dp(30f), 0) })
            }
            root.addView(centerBar, FrameLayout.LayoutParams(-2, -2, Gravity.CENTER))
        }
        root.addView(bottomBar, FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM))

        btnBack.setOnClickListener { btnBack.nudge(); skipBy(-10_000, quiet = false) }
        btnFwd.setOnClickListener { btnFwd.nudge(); skipBy(10_000, quiet = false) }
        btnPlay.setOnClickListener { btnPlay.nudge(); player?.let { togglePlay(it) } }
        btnNext.setOnClickListener { skipToNext() }
        btnSubs.setOnClickListener { openPanel(btnSubs) { pageAudioSubs() } }
        btnSpeed.setOnClickListener { openPanel(btnSpeed) { pageSpeed(root = true) } }
        btnSettings.setOnClickListener { openPanel(btnSettings) { pageRoot() } }
        seekBar.setOnClickListener { player?.let { togglePlay(it) } }
        // nothing but our own keys moves focus off the bar's row in a surprising way
        seekBar.nextFocusUpId = seekBar.id

        hint = label(14f, Ui.TEXT, true).apply {
            background = Ui.round(Ui.SCRIM, dp(18f).toFloat()); setPadding(dp(16f), dp(8f), dp(16f), dp(8f)); visibility = View.GONE; alpha = 0f
        }
        root.addView(hint, FrameLayout.LayoutParams(-2, -2, Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply { topMargin = dp(72f) })

        speedPill = label(13f, Ui.TEXT, true).apply {
            background = Ui.round(Ui.SCRIM, dp(16f).toFloat()); setPadding(dp(14f), dp(6f), dp(14f), dp(6f)); visibility = View.GONE; alpha = 0f
        }
        root.addView(speedPill, FrameLayout.LayoutParams(-2, -2, Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply { topMargin = dp(14f) })

        // loading
        loading = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER; visibility = View.VISIBLE }
        loading.addView(ProgressBar(this).apply { isIndeterminate = true; indeterminateTintList = android.content.res.ColorStateList.valueOf(Ui.ACCENT) }, LinearLayout.LayoutParams(dp(44f), dp(44f)))
        loadingText = label(13f, Ui.TEXT).apply { setPadding(0, dp(12f), 0, 0); gravity = Gravity.CENTER; setShadowLayer(6f, 0f, 1f, Color.BLACK); text = "Opening…" }
        loading.addView(loadingText)
        root.addView(loading, FrameLayout.LayoutParams(-1, -1, Gravity.CENTER))

        // card (errors, next episode)
        card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; background = Ui.round(Color.parseColor("#F2141415"), dp(16f).toFloat())
            setPadding(dp(28f), dp(22f), dp(28f), dp(20f)); visibility = View.GONE; gravity = Gravity.START
        }
        cardTitle = label(17f, Ui.TEXT, true); cardBody = label(13f, Ui.DIM).apply { setPadding(0, dp(8f), 0, dp(16f)) }
        cardButtons = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        card.addView(cardTitle); card.addView(cardBody); card.addView(cardButtons)
        root.addView(card, FrameLayout.LayoutParams(dp(420f), -2, Gravity.CENTER))

        // settings panel (right drawer)
        panel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; setBackgroundColor(Ui.PANEL); visibility = View.GONE
            setPadding(dp(18f), dp(22f), dp(18f), dp(14f))
        }
        panelTitle = label(16f, Ui.TEXT, true).apply { setPadding(dp(14f), 0, 0, dp(12f)) }
        panelList = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        panelScroll = ScrollView(this).apply { isVerticalScrollBarEnabled = false; isFocusable = false; addView(panelList) }
        panelFoot = label(11f, Ui.DIM).apply { setPadding(dp(14f), dp(10f), dp(10f), 0); minLines = 2 }
        panel.addView(panelTitle); panel.addView(panelScroll, LinearLayout.LayoutParams(-1, 0, 1f)); panel.addView(panelFoot)
        root.addView(panel, FrameLayout.LayoutParams(dp(300f), -1, Gravity.END))
    }

    /**
     * A phone: tap shows or hides the controls, double tap on the left / right third skips 10 s (again and again
     * adds up), in the middle pauses; the bar can be dragged. Buttons and the panel are the same as with a remote.
     */
    @android.annotation.SuppressLint("ClickableViewAccessibility")
    private fun touchControls() {
        val g = GestureDetector(this, object : GestureDetector.SimpleOnGestureListener() {
            override fun onDown(e: MotionEvent): Boolean { swipe = 0; pressed = false; downX = e.x; downY = e.y; return true }
            /** Up / down: brightness on the left half, volume on the right. Not from the edges: those are Android's. */
            override fun onScroll(e1: MotionEvent?, e2: MotionEvent, dx: Float, dy: Float): Boolean {
                if (e1 == null || panelOpen || cardKind.isNotEmpty() || e2.pointerCount > 1) return true
                if (swipe == 0 && locked && e2.y > e1.y) swipe = 4      // locked at double speed: a swipe down lets go
                if (swipe == 4) {
                    if (pulledDown(e2)) { unlockSpeed(); swipe = 3 }
                    return true
                }
                if (swipe == 0) {
                    val steep = kotlin.math.abs(e2.y - e1.y) > 1.5f * kotlin.math.abs(e2.x - e1.x)
                    swipe = if (!steep || e1.y < dp(48f) || e1.y > root.height - dp(48f)) 3 else if (e1.x < root.width / 2f) 1 else 2
                    swipeLevel = if (swipe == 1) brightness() else volume()
                }
                if (swipe == 3) return true
                swipeLevel = (swipeLevel + dy / (root.height * 0.7f)).coerceIn(0f, 1f)
                if (swipe == 1) window.attributes = window.attributes.apply { screenBrightness = swipeLevel.coerceAtLeast(0.01f) }
                else audio.setStreamVolume(android.media.AudioManager.STREAM_MUSIC,
                    Math.round(swipeLevel * audio.getStreamMaxVolume(android.media.AudioManager.STREAM_MUSIC)), 0)
                showHint((if (swipe == 1) "Brightness " else "Volume ") + "${Math.round(swipeLevel * 100)}%")
                ui.removeCallbacks(hideHint); ui.postDelayed(hideHint, 700)
                return true
            }
            override fun onLongPress(e: MotionEvent) { pressed = true; hold(true) }
            override fun onSingleTapConfirmed(e: MotionEvent): Boolean {
                if (panelOpen) closePanel(restoreFocus = false) else if (cardKind.isEmpty()) setControls(!controlsVisible)
                return true
            }
            override fun onDoubleTap(e: MotionEvent): Boolean {
                val p = player ?: return true
                if (panelOpen || cardKind.isNotEmpty()) return true
                when { e.x < root.width / 3f -> skip(-10_000); e.x > root.width * 2 / 3f -> skip(10_000); else -> togglePlay(p) }
                return true
            }
        })
        // two fingers apart: the picture fills the screen; together: the whole picture again
        val pinch = android.view.ScaleGestureDetector(this, object : android.view.ScaleGestureDetector.SimpleOnScaleGestureListener() {
            private var total = 1f
            override fun onScaleBegin(d: android.view.ScaleGestureDetector): Boolean { total = 1f; return !panelOpen && cardKind.isEmpty() && !holding }
            override fun onScale(d: android.view.ScaleGestureDetector): Boolean { total *= d.scaleFactor; return true }
            override fun onScaleEnd(d: android.view.ScaleGestureDetector) {
                val to = if (total > 1.08f) 2 else if (total < 0.93f) 0 else return
                prefs.resize = to; playerView.resizeMode = resizeFor(to)
                flash(if (to == 2) "Zoomed to fill" else "Original size")
            }
        }).apply { isQuickScaleEnabled = false }             // a double tap skips; it is not the start of a zoom
        root.setOnTouchListener { _, e ->
            pinch.onTouchEvent(e)
            g.onTouchEvent(e)
            // After a long press the detector reports no movement: the pull down that locks (or unlocks) is read here.
            if (e.actionMasked == MotionEvent.ACTION_MOVE && pressed && e.pointerCount == 1) {
                if (holding) {
                    speedPill.translationY = ((e.y - downY) * 0.25f).coerceIn(0f, dp(14f).toFloat())     // follows the finger
                    if (pulledDown(e)) { lockSpeed(); pressed = false }
                } else if (locked && pulledDown(e)) { unlockSpeed(); pressed = false }
            }
            if (e.actionMasked == MotionEvent.ACTION_UP || e.actionMasked == MotionEvent.ACTION_CANCEL) hold(false)
            true
        }
        panel.isClickable = true                       // a tap between two rows is not a tap beside the panel
        bottomBar.setOnTouchListener { _, e -> e.y > dp(60f) }        // nor one between two buttons
        seekBar.onDrag = { at, done ->
            ui.removeCallbacks(commitScrub); ui.removeCallbacks(hideControls)
            scrubTarget = at.coerceAtMost((seekBar.durationMs - 1000).coerceAtLeast(0))
            refreshProgress()
            if (done) commitScrub.run()
        }
        // keep clear of rounded corners and the camera cutout
        androidx.core.view.ViewCompat.setOnApplyWindowInsetsListener(root) { _, insets ->
            val c = insets.getInsets(androidx.core.view.WindowInsetsCompat.Type.displayCutout())
            topBar.setPadding(dp(16f) + c.left, dp(10f), dp(16f) + c.right, dp(36f))
            bottomBar.setPadding(dp(24f) + c.left, dp(60f), dp(24f) + c.right, dp(22f))
            panel.setPadding(dp(18f), dp(22f), dp(18f) + c.right, dp(14f))
            insets
        }
    }

    /** Held on the picture: double speed until the finger is lifted. Pulled down while held, it stays (as in Shorts and
     * Reels) with nothing over the picture, until the next swipe down. */
    private var speed = 1f                          // the viewer's chosen speed, which holding does not change
    private var holding = false
    private var locked = false
    private var pressed = false                     // this finger is down since a long press
    private var downX = 0f
    private var downY = 0f
    private fun fast() = maxOf(2f, speed * 1.5f).coerceAtMost(3f)
    private fun pulledDown(e: MotionEvent) = e.y - downY > dp(56f) && e.y - downY > 1.5f * kotlin.math.abs(e.x - downX)

    private fun hold(on: Boolean) {
        if (on == holding || (on && locked)) return
        val p = player ?: return
        if (on && (!p.isPlaying || panelOpen || cardKind.isNotEmpty())) return
        holding = on
        p.setPlaybackSpeed(if (on) fast() else speed)
        if (on) {
            root.performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS)
            setControls(false)
            showSpeed("${speedName(fast())}  \u25B6\u25B6   Swipe down to lock")
        } else hideSpeed.run()
    }

    private fun lockSpeed() {
        holding = false; locked = true
        root.performHapticFeedback(android.view.HapticFeedbackConstants.CONFIRM)
        showSpeed("Locked at ${speedName(fast())}   Swipe down to unlock")
        ui.postDelayed(hideSpeed, 1200)                  // said once, then the picture is left alone
    }

    private fun unlockSpeed() {
        locked = false
        player?.setPlaybackSpeed(speed)
        root.performHapticFeedback(android.view.HapticFeedbackConstants.CONFIRM)
        showSpeed(if (speed == 1f) "Normal speed" else speedName(speed))
        ui.postDelayed(hideSpeed, 800)
    }

    private fun showSpeed(text: String) {
        ui.removeCallbacks(hideSpeed)
        speedPill.text = text
        speedPill.animate().cancel()
        if (speedPill.visibility != View.VISIBLE) {
            speedPill.visibility = View.VISIBLE; speedPill.alpha = 0f; speedPill.translationY = -dp(10f).toFloat()
            speedPill.scaleX = 0.92f; speedPill.scaleY = 0.92f
        }
        speedPill.animate().alpha(1f).translationY(0f).scaleX(1f).scaleY(1f).setDuration(180)
            .setInterpolator(android.view.animation.DecelerateInterpolator()).start()
    }

    private val hideSpeed: Runnable = Runnable {
        speedPill.animate().cancel()
        speedPill.animate().alpha(0f).translationY(-dp(10f).toFloat()).scaleX(0.92f).scaleY(0.92f).setDuration(200)
            .withEndAction { speedPill.visibility = View.GONE }.start()
    }

    /** Double tap: skips without bringing every control over the picture. */
    private fun skip(ms: Long) = skipBy(ms, quiet = !controlsVisible)

    /** One skip (it adds up while presses follow each other), answered by the pulse on that side. */
    private fun skipBy(ms: Long, quiet: Boolean) {
        val p = player ?: return
        val before = if (scrubTarget >= 0) scrubTarget else p.currentPosition
        if (scrubTarget >= 0 && (scrubTarget - p.currentPosition) * ms < 0) scrubTarget = p.currentPosition   // turned around: start over
        scrubBy(ms, quiet = quiet)
        if (before == scrubTarget) return                   // at the start or the end already
        val by = (scrubTarget - p.currentPosition) / 1000.0
        pulse.show(ms > 0, Math.round(kotlin.math.abs(by) / 10) * 10L)
    }

    private fun flash(text: String) { showHint(text); ui.removeCallbacks(hideHint); ui.postDelayed(hideHint, 900) }

    private fun showHint(text: String) {
        hint.text = text
        if (hint.visibility != View.VISIBLE) { hint.visibility = View.VISIBLE; hint.alpha = 0f; hint.translationY = -dp(6f).toFloat() }
        hint.animate().cancel(); hint.animate().alpha(1f).translationY(0f).setDuration(140).start()
    }

    private var swipe = 0                           // 0 undecided, 1 brightness, 2 volume, 3 neither
    private var swipeLevel = 0f
    private val hideHint = Runnable { hint.animate().cancel(); hint.animate().alpha(0f).setDuration(220).withEndAction { hint.visibility = View.GONE }.start() }
    private val audio by lazy { getSystemService(Context.AUDIO_SERVICE) as android.media.AudioManager }
    private fun volume() = audio.getStreamVolume(android.media.AudioManager.STREAM_MUSIC).toFloat() /
        audio.getStreamMaxVolume(android.media.AudioManager.STREAM_MUSIC)
    private fun brightness() = window.attributes.screenBrightness.takeIf { it >= 0 } ?: runCatching {
        android.provider.Settings.System.getInt(contentResolver, android.provider.Settings.System.SCREEN_BRIGHTNESS) / 255f }.getOrDefault(0.5f)

    private fun resizeFor(m: Int) = when (m) {
        1 -> AspectRatioFrameLayout.RESIZE_MODE_FILL
        2 -> AspectRatioFrameLayout.RESIZE_MODE_ZOOM
        else -> AspectRatioFrameLayout.RESIZE_MODE_FIT
    }

    // ------------------------------------------------------------------------------------------------ intent / item lifecycle
    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIntent(intent)
    }

    private fun handleIntent(i: android.content.Intent) {
        val json = i.getStringExtra(EXTRA_REQ)
        if (json != null) { replace(json); return }
        if (BuildConfig.DEBUG && i.getStringExtra("debug_dead_link") == "1") {      // as when the address has expired
            handleError(PlaybackException("debug", null, PlaybackException.ERROR_CODE_IO_FILE_NOT_FOUND)); return
        }
        val dbg = i.getStringExtra("debug_url")
        if (BuildConfig.DEBUG && dbg != null) {
            val subs = JSONArray()
            i.getStringExtra("debug_sub")?.let {
                subs.put(JSONObject().put(if (it.startsWith("http")) "url" else "path", it).put("lang", "en").put("label", "Debug").put("default", true))
            }
            val req = JSONObject()
                .put("item_id", "debug-" + System.currentTimeMillis())
                .put("url", dbg).put("headers", JSONObject())
                .put("title", (i.getStringExtra("debug_title") ?: dbg.substringAfterLast('/')).replace('_', ' '))
                .put("start_s", i.getStringExtra("debug_start")?.toDoubleOrNull() ?: 0.0)
                .put("subtitles", subs).put("audio_lang", i.getStringExtra("debug_audio") ?: JSONObject.NULL)
                .put("may_continue", i.getStringExtra("debug_continue") == "1")
                .put("mime", JSONObject.NULL)
            replace(req.toString())
        }
    }

    fun replace(json: String) {
        if (item != null) closeItem("replaced", finishScreen = false)
        try {
            start(JSONObject(json))
        } catch (t: Throwable) {
            Log.e(TAG, "cannot start item", t)
            val id = runCatching { JSONObject(json).optString("item_id") }.getOrDefault("")
            item = Item(id, "")
            emit("error") { put("code", "ERROR_OPEN"); put("message", t.toString()); put("position_s", 0.0) }
            closeItem("error", finishScreen = true)
        }
    }

    private fun start(req: JSONObject) {
        val id = req.getString("item_id")
        val title = req.optString("title", "")
        // what the remembered languages belong to: Python names the show; else the title without " · S01E02"
        val show = req.optString("show").takeIf { it.isNotEmpty() && it != "null" } ?: title.substringBefore(" · ").trim().lowercase()
        item = Item(id, title, show).also {
            it.mayContinue = req.optBoolean("may_continue", false)
            val sk = req.optJSONArray("skips")
            it.skips = if (sk == null) emptyList() else (0 until sk.length()).mapNotNull { i ->
                sk.optJSONObject(i)?.let { o -> Skip(o.optDouble("start"), o.optDouble("end"), o.optString("label", "Sponsor")) }
                    ?.takeIf { k -> !k.start.isNaN() && !k.end.isNaN() && k.end > k.start }
            }
        }
        if (locked) { locked = false; player?.setPlaybackSpeed(speed) }
        lastPos = 0.0; lastDur = null; pendingSeekFrom = -1.0; retries = 0; failedAt = -1.0; retryScheduled = false; relinkAsked = 0L
        stallS = 0; bufferingSince = 0; scrubTarget = -1; forcePassthrough = false
        closePanel(restoreFocus = false); hideCard()
        titleView.text = title
        btnNext.visibility = if (item?.mayContinue == true) View.VISIBLE else View.GONE
        showLoading("Opening…")
        setControls(true)

        httpFactory = sourceFor(req.optJSONObject("headers"))
        LineMeter.reset()                                    // each version's host measured on its own

        val mi = MediaItem.Builder().setUri(Uri.parse(req.getString("url")))
            .setMediaMetadata(MediaMetadata.Builder().setTitle(title).build())
        req.optString("mime").takeIf { it.isNotEmpty() && it != "null" }?.let { mi.setMimeType(it) }
        val subs = req.optJSONArray("subtitles")
        if (subs != null && subs.length() > 0) {
            val list = ArrayList<MediaItem.SubtitleConfiguration>()
            for (n in 0 until subs.length()) {
                val s = subs.getJSONObject(n)
                val ref = s.optString("url").ifEmpty { s.optString("path") }
                if (ref.isEmpty()) continue
                val uri = if (s.optString("url").isNotEmpty()) Uri.parse(ref) else Uri.fromFile(File(ref))
                // "format": when the address does not end in it (YouTube's captions: .../timedtext?...&fmt=vtt)
                val b = MediaItem.SubtitleConfiguration.Builder(uri).setMimeType(subMime(s.optString("format").takeIf { it.isNotEmpty() && it != "null" }?.let { "x.$it" } ?: ref))
                s.optString("lang").takeIf { it.isNotEmpty() && it != "null" }?.let { b.setLanguage(it) }
                s.optString("label").takeIf { it.isNotEmpty() }?.let { b.setLabel(it) }
                var flags = if (s.optBoolean("default", false)) C.SELECTION_FLAG_DEFAULT else 0
                if (s.optBoolean("forced", false)) flags = flags or C.SELECTION_FLAG_FORCED
                b.setSelectionFlags(flags)
                list.add(b.build())
            }
            mi.setSubtitleConfigurations(list)
        }
        // Picture and sound as two files (a signed-in YouTube video): the source factory joins them.
        req.optString("audio_url").takeIf { it.isNotEmpty() && it != "null" }?.let { mi.setTag(it) }
        mediaItem = mi.build()

        // the launcher's choice (anime: the dub picked for the show) wins; otherwise what the viewer picked last time
        val audioLang = req.optString("audio_lang").takeIf { it.isNotEmpty() && it != "null" } ?: prefs.audioFor(show)
        val subsPref = prefs.subsFor(show)
        val subsOn = req.optBoolean("subtitles_on", true) && subsPref != "off"
        val subsLang = subsPref?.takeIf { it != "off" }
        val startMs = (req.optDouble("start_s", 0.0).coerceAtLeast(0.0) * 1000).toLong()
        item?.startMs = startMs
        waitingId = ""
        item?.local = req.getString("url").startsWith("file:")
        buildPlayer(mediaItem!!, startMs, setup = { p ->
            var tp = p.trackSelectionParameters.buildUpon()
            if (audioLang != null) tp = tp.setPreferredAudioLanguage(audioLang)
            if (!subsOn) tp = tp.setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true)
            else if (subsLang != null) tp = tp.setPreferredTextLanguage(subsLang)
            p.trackSelectionParameters = tp.build()
        })
    }

    private fun sourceFor(wanted: JSONObject?): DataSourceFactoryHolder {
        val headers = HashMap<String, String>()
        val http = OkHttpDataSource.Factory(Net.client).setTransferListener(LineMeter)
        wanted?.let { h ->
            for (k in h.keys()) {
                val v = h.optString(k)
                if (k.equals("user-agent", true)) http.setUserAgent(v) else headers[k] = v
            }
        }
        return DataSourceFactoryHolder(DefaultDataSource.Factory(this, http.setDefaultRequestProperties(headers)))
    }

    private fun currentSoundParams(): SoundParams {
        val base = SoundParams.of(prefs.sound, prefs.custom)
        return if (forcePassthrough) base.copy(pcm = false) else base
    }

    /** One place that creates an ExoPlayer: also used to apply a sound profile that changes the pipeline shape. */
    private fun buildPlayer(mi: MediaItem, startMs: Long, setup: ((ExoPlayer) -> Unit)? = null, carry: ExoPlayer? = null) {
        val params = currentSoundParams()
        soundProc.update(params)
        builtShape = params.shape
        quietUntil = System.currentTimeMillis() + 1500
        val renderers = object : DefaultRenderersFactory(this) {
            override fun buildAudioSink(context: Context, enableFloatOutput: Boolean, enableAudioOutputPlaybackParams: Boolean): AudioSink {
                val b = DefaultAudioSink.Builder(context)
                    .setEnableFloatOutput(enableFloatOutput)
                    .setEnableAudioOutputPlaybackParameters(enableAudioOutputPlaybackParams)
                    .setAudioProcessorChain(DefaultAudioSink.DefaultAudioProcessorChain(soundProc))
                // Processing needs PCM: while a profile is on the sink refuses encoded formats (AC3/DTS/...), so the
                // renderer uses a real decoder instead of passthrough. (setAudioCapabilities() does not do this on Media3 1.11.)
                val sink = b.build()
                return if (params.pcm) PcmOnlySink(sink) else sink
            }
            // Ask the decoder for every channel (it would otherwise downmix 5.1 itself): our DSP needs the centre channel.
            override fun buildAudioRenderers(context: Context, extensionRendererMode: Int,
                mediaCodecSelector: androidx.media3.exoplayer.mediacodec.MediaCodecSelector, enableDecoderFallback: Boolean,
                audioSink: AudioSink, eventHandler: Handler, eventListener: androidx.media3.exoplayer.audio.AudioRendererEventListener,
                out: ArrayList<androidx.media3.exoplayer.Renderer>) {
                if (!params.pcm) { super.buildAudioRenderers(context, extensionRendererMode, mediaCodecSelector, enableDecoderFallback, audioSink, eventHandler, eventListener, out); return }
                out.add(object : androidx.media3.exoplayer.audio.MediaCodecAudioRenderer(context, mediaCodecSelector, enableDecoderFallback, eventHandler, eventListener, audioSink) {
                    override fun getMediaFormat(format: Format, codecMimeType: String, codecMaxInputSize: Int, codecOperatingRate: Float): android.media.MediaFormat {
                        val mf = super.getMediaFormat(format, codecMimeType, codecMaxInputSize, codecOperatingRate)
                        mf.setInteger("max-output-channel-count", 8)
                        mf.setInteger("aac-max-output-channel-count", 8)
                        return mf
                    }
                })
                if (androidx.media3.decoder.ffmpeg.FfmpegLibrary.isAvailable())
                    out.add(androidx.media3.decoder.ffmpeg.FfmpegAudioRenderer(eventHandler, eventListener, audioSink))
            }
        }.setEnableDecoderFallback(true)
            .setExtensionRendererMode(DefaultRenderersFactory.EXTENSION_RENDERER_MODE_ON)     // the FFmpeg audio decoder, after the device's own
        // A phone moves between networks and has the memory: a longer reserve, and the last seconds kept so that going
        // back 10 s is instant. The size limit counts both, so the part behind stays short.
        val load = DefaultLoadControl.Builder().apply {
            if (isTv) setBufferDurationsMs(15_000, 50_000, 1_500, 4_000)
            else {
                val heapMb = (getSystemService(Context.ACTIVITY_SERVICE) as android.app.ActivityManager).largeMemoryClass
                setBufferDurationsMs(50_000, 120_000, 1_500, 3_000)
                setBackBuffer(12_000, true)
                setTargetBufferBytes((heapMb * 2 / 5).coerceIn(96, 256) * 1024 * 1024)
            }
        }.setPrioritizeTimeOverSizeThresholds(false).build()
        val p = ExoPlayer.Builder(this)
            .setRenderersFactory(renderers)
            .setMediaSourceFactory(JoiningSources(DefaultMediaSourceFactory(MkvIndexDataSource.Factory(httpFactory!!.factory))))
            .setLoadControl(load)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build(), true)
            .setHandleAudioBecomingNoisy(!isTv)              // headphones unplugged: pause, not the loudspeaker
            .setSeekBackIncrementMs(10_000).setSeekForwardIncrementMs(10_000)
            .build()
        if (carry != null) p.trackSelectionParameters = carry.trackSelectionParameters
        holding = false; hint.visibility = View.GONE; speedPill.visibility = View.GONE
        if (locked) p.setPlaybackSpeed(fast())
        else if (speed != 1f) p.setPlaybackSpeed(speed)     // also after a reconnect, and for the next episode
        setup?.invoke(p)
        p.addListener(listener)
        p.addAnalyticsListener(object : androidx.media3.exoplayer.analytics.AnalyticsListener {
            override fun onVideoDisabled(t: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime, c: androidx.media3.exoplayer.DecoderCounters) {
                Log.i(TAG, "picture: ${c.renderedOutputBufferCount} frames shown, ${c.droppedBufferCount} dropped (at most ${c.maxConsecutiveDroppedBufferCount} in a row)")
            }
            override fun onVideoDecoderInitialized(t: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime, name: String, at: Long, ms: Long) { Log.i(TAG, "picture decoder: $name") }
            override fun onAudioTrackInitialized(t: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime, cfg: AudioSink.AudioTrackConfig) {
                val enc = when (cfg.encoding) { C.ENCODING_PCM_16BIT -> "PCM16"; C.ENCODING_PCM_FLOAT -> "PCMfloat"; C.ENCODING_AC3 -> "AC3 passthrough"
                    C.ENCODING_E_AC3, C.ENCODING_E_AC3_JOC -> "E-AC3 passthrough"; C.ENCODING_DTS -> "DTS passthrough"; else -> "enc ${cfg.encoding}" }
                Log.i(TAG, "audio sink: $enc, ${Integer.bitCount(cfg.channelConfig)} ch, ${cfg.sampleRate} Hz, profile=${prefs.sound.id}${if (forcePassthrough) " (forced passthrough)" else ""}")
            }
        })
        player = p
        playerView.player = p
        p.setMediaItem(mi, startMs)
        p.playWhenReady = true
        p.prepare()
        applySubtitleStyle()
    }

    /** Sound profile changed. Same pipeline shape: live. Otherwise a new player at the current position. */
    private fun applySound() {
        val params = currentSoundParams()
        val p = player ?: return
        if (params.shape == builtShape) { soundProc.update(params); updateStatus(); return }
        val mi = mediaItem ?: return
        val pos = p.currentPosition.coerceAtLeast(0)
        val wasPlaying = p.playWhenReady
        showLoading("Changing the sound…")
        p.removeListener(listener); p.release(); player = null; playerView.player = null
        buildPlayer(mi, pos, null, carry = p)
        player?.playWhenReady = wasPlaying
    }

    private fun subMime(ref: String): String {
        val ext = ref.substringBefore('?').substringAfterLast('.', "").lowercase()
        return when (ext) {
            "vtt" -> MimeTypes.TEXT_VTT
            "ass", "ssa" -> MimeTypes.TEXT_SSA
            "ttml", "xml", "dfxp" -> MimeTypes.APPLICATION_TTML
            else -> MimeTypes.APPLICATION_SUBRIP
        }
    }

    private fun closeItem(reason: String, finishScreen: Boolean) {
        val it = item
        val p = player
        if (p != null) { lastPos = posS(p); lastDur = durS(p) }
        flushSeek()
        if (it != null && !it.closed) {
            it.closed = true
            emit("closed") {
                put("reason", reason); put("position_s", lastPos); put("duration_s", lastDur ?: JSONObject.NULL)
            }
        }
        item = null
        player = null
        playerView.player = null
        p?.removeListener(listener)
        p?.release()
        ui.removeCallbacks(retryRunnable); ui.removeCallbacks(commitScrub)
        if (finishScreen) finish()
    }

    fun seekTo(itemId: String, seconds: Double) {
        val p = player ?: return
        if (item?.id != itemId) return
        p.seekTo((seconds.coerceAtLeast(0.0) * 1000).toLong())
    }

    /** Python asks whether this screen still has the item (PlayerBridge.isOpen): a closed screen must not stay "Now playing". */
    fun holds(itemId: String) = item?.id == itemId || waitingId == itemId

    fun stopItem(itemId: String) {
        if (item?.id == itemId) closeItem("quit", finishScreen = true)
        else if (item == null && waitingId == itemId) finish()
    }

    /**
     * Home / screen off / another app on top: the screen is gone, so playback must stop. Without this ExoPlayer kept
     * decoding and the audio kept playing invisibly (verified on the BRAVIA with dumpsys audio: AudioTrack
     * state:started 20 s after Home), and the tracker kept counting that as watched time. Pause (emits "pause");
     * coming back shows the paused frame with the controls up.
     */
    override fun onStop() {
        player?.let { if (it.playWhenReady) it.playWhenReady = false }
        super.onStop()
        SyncWorker.schedule(this)
    }

    override fun onDestroy() {
        ui.removeCallbacksAndMessages(null)
        unregisterNetwork()
        if (item != null) closeItem("quit", finishScreen = false)
        if (current === this) current = null
        super.onDestroy()
    }

    // ------------------------------------------------------------------------------------------------ player events
    private fun posS(p: Player) = p.currentPosition.coerceAtLeast(0) / 1000.0
    private fun durS(p: Player): Double? = p.duration.takeIf { it != C.TIME_UNSET && it > 0 }?.let { it / 1000.0 }

    private fun emit(ev: String, fill: JSONObject.() -> Unit) {
        val it = item ?: return
        PyEvents.emit(JSONObject().put("ev", ev).put("item_id", it.id).apply(fill))
    }

    private fun flushSeek() {
        if (pendingSeekFrom < 0) return
        val p = player
        val to = if (p != null) posS(p) else lastPos
        emit("seek") { put("from_s", pendingSeekFrom); put("to_s", to) }
        pendingSeekFrom = -1.0
    }

    private val flushSeekRunnable = Runnable { flushSeek() }

    private val listener = object : Player.Listener {
        override fun onPlaybackStateChanged(state: Int) {
            val p = player ?: return
            val it = item ?: return
            when (state) {
                Player.STATE_READY -> {
                    // retries are NOT reset here: a fault that comes back at the same place (the end of a file
                    // that cannot be read to its last byte) would otherwise reconnect for ever. tick() resets them.
                    hideLoading(); stallS = 0; bufferingSince = 0
                    if (!it.opened) {
                        if (!p.isCurrentMediaItemSeekable) {
                            if (!it.local) { failOver(it, "not_seekable", "Skipping is not available for this video."); return }
                            if (it.startMs >= 60_000 && !it.fromZero) { cannotResume(p, it); return }
                        }
                        it.opened = true
                        emit("opened") { put("duration_s", durS(p) ?: JSONObject.NULL); put("tracks", tracksJson(p)) }
                        updateStatus()
                        showControlsBriefly()
                    }
                }
                Player.STATE_BUFFERING -> { if (bufferingSince == 0L) bufferingSince = System.currentTimeMillis()
                    ui.postDelayed({ if (player?.playbackState == Player.STATE_BUFFERING && item?.opened == true) showLoading("") }, 600) }
                Player.STATE_ENDED -> onEnded(p)
            }
            if (state != Player.STATE_BUFFERING) bufferingSince = 0
            refreshButtons()
        }

        override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
            val p = player ?: return
            refreshButtons()
            if (!playWhenReady) setControls(true) else scheduleHide()
            if (item?.opened != true || System.currentTimeMillis() < quietUntil) return
            if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST) {
                emit(if (playWhenReady) "resume" else "pause") { put("position_s", posS(p)) }
            }
        }

        override fun onPositionDiscontinuity(old: Player.PositionInfo, new: Player.PositionInfo, reason: Int) {
            if (reason != Player.DISCONTINUITY_REASON_SEEK || item?.opened != true) return
            if (pendingSeekFrom < 0) pendingSeekFrom = old.positionMs / 1000.0
            ui.removeCallbacks(flushSeekRunnable)
            ui.postDelayed(flushSeekRunnable, 400)
        }

        override fun onPlaybackParametersChanged(pp: PlaybackParameters) {
            if (item?.opened == true) emit("speed") { put("speed", pp.speed.toDouble()) }
        }

        override fun onTracksChanged(tracks: androidx.media3.common.Tracks) {
            updateStatus()
            // the panel was drawn before the player switched tracks: draw it again from what is really playing
            if (panelOpen && pageStack.lastOrNull()?.first in setOf("audio", "quality", "root")) ui.post { refreshPage() }
            // Sound profile on, audio present, but this TV has no decoder for it: use the original audio (passthrough).
            val audio = tracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
            if (audio.isNotEmpty() && audio.none { it.isSupported(false) } && currentSoundParams().pcm && !forcePassthrough) {
                Log.w(TAG, "no PCM decoder for the audio on this device; using the original audio")
                forcePassthrough = true
                rebuildAt(lastPos.coerceAtLeast(posS(player ?: return)))
            }
        }

        override fun onCues(cueGroup: CueGroup) { lastCues = cueGroup; if (!previewSubs) showCues(cueGroup) }

        override fun onPlayerError(error: PlaybackException) { handleError(error) }
    }

    /** The file could not be played to its last second (see handleError): what onEnded does, from the last position. */
    private fun endedEarly(it: Item, dur: Double) {
        ui.removeCallbacks(retryRunnable); retryScheduled = false
        hideLoading()
        if (it.mayContinue && prefs.autoplayNext) { showUpNext(); return }
        if (it.mayContinue) { closeItem("quit", finishScreen = true); return }
        emit("ended") { put("position_s", lastPos); put("duration_s", dur) }
        closeItem("quit", finishScreen = true)
    }

    private fun onEnded(p: ExoPlayer) {
        val it = item ?: return
        if (it.mayContinue && prefs.autoplayNext) { showUpNext(); return }
        if (it.mayContinue) {            // autoplay off: stop here, the next episode is not opened
            closeItem("quit", finishScreen = true); return
        }
        emit("ended") { put("position_s", posS(p)); put("duration_s", durS(p) ?: JSONObject.NULL) }
        closeItem("quit", finishScreen = true)
    }

    private fun tracksJson(p: Player): JSONArray {
        val a = JSONArray()
        for (g in p.currentTracks.groups) {
            val type = when (g.type) { C.TRACK_TYPE_AUDIO -> "audio"; C.TRACK_TYPE_TEXT -> "text"; C.TRACK_TYPE_VIDEO -> "video"; else -> continue }
            for (i in 0 until g.length) {
                val f = g.getTrackFormat(i)
                a.put(JSONObject().put("type", type).put("lang", f.language ?: JSONObject.NULL).put("label", f.label ?: JSONObject.NULL)
                    .put("codec", f.sampleMimeType ?: JSONObject.NULL).put("selected", g.isTrackSelected(i)))
            }
        }
        return a
    }

    // ------------------------------------------------------------------------------------------------ errors and recovery
    private enum class Kind { NETWORK, TEMPORARY, EXPIRED, MISSING, FORMAT, AUDIO_PCM, OTHER }

    private fun classify(e: PlaybackException): Kind {
        val http = generateSequence<Throwable>(e) { it.cause }.filterIsInstance<HttpDataSource.InvalidResponseCodeException>().firstOrNull()
        return when (e.errorCode) {
            PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED, PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT,
            PlaybackException.ERROR_CODE_IO_UNSPECIFIED, PlaybackException.ERROR_CODE_TIMEOUT -> Kind.NETWORK
            PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS -> when (http?.responseCode) {
                401, 403, 410 -> Kind.EXPIRED
                404 -> Kind.MISSING
                else -> Kind.TEMPORARY
            }
            PlaybackException.ERROR_CODE_IO_FILE_NOT_FOUND, PlaybackException.ERROR_CODE_IO_NO_PERMISSION -> Kind.MISSING
            PlaybackException.ERROR_CODE_AUDIO_TRACK_INIT_FAILED, PlaybackException.ERROR_CODE_AUDIO_TRACK_WRITE_FAILED,
            PlaybackException.ERROR_CODE_AUDIO_TRACK_OFFLOAD_INIT_FAILED -> Kind.AUDIO_PCM
            PlaybackException.ERROR_CODE_DECODER_INIT_FAILED, PlaybackException.ERROR_CODE_DECODING_FAILED,
            PlaybackException.ERROR_CODE_DECODING_FORMAT_EXCEEDS_CAPABILITIES, PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED,
            PlaybackException.ERROR_CODE_PARSING_CONTAINER_MALFORMED, PlaybackException.ERROR_CODE_PARSING_CONTAINER_UNSUPPORTED,
            PlaybackException.ERROR_CODE_PARSING_MANIFEST_MALFORMED, PlaybackException.ERROR_CODE_PARSING_MANIFEST_UNSUPPORTED -> Kind.FORMAT
            else -> Kind.OTHER
        }
    }

    private fun handleError(error: PlaybackException) {
        val it = item ?: return
        val p = player
        val kind = classify(error)
        Log.e(TAG, "player error ${error.errorCodeName} ($kind): ${error.message}", error)
        if (p != null && p.currentPosition > 0) lastPos = posS(p)
        val sound = currentSoundParams()
        // A sound profile needs PCM: if the device cannot decode/play this audio as PCM, fall back to passthrough once.
        if ((kind == Kind.AUDIO_PCM || (kind == Kind.FORMAT && error.errorCode == PlaybackException.ERROR_CODE_DECODER_INIT_FAILED))
            && sound.pcm && !forcePassthrough) {
            Log.w(TAG, "audio cannot be processed as PCM; falling back to the original audio")
            forcePassthrough = true
            rebuildAt(lastPos)
            return
        }
        if (!it.opened && generateSequence<Throwable>(error) { it.cause }.any { it is NoRangesException }) {
            failOver(it, "not_seekable", "Skipping is not available for this video.")
            return
        }
        // The last minutes of a file: some hosts cannot send its very end (a range past the last byte, a connection
        // cut before it). Playing it again only fails again at the same place, so a second failure there is the end.
        val dur = (p?.let { durS(it) } ?: lastDur)?.also { d -> lastDur = d }
        if (it.opened && dur != null && kind != Kind.AUDIO_PCM && retries > 0 && kotlin.math.abs(lastPos - failedAt) < 45 &&
            dur - lastPos < (dur * 0.04).coerceIn(20.0, 300.0)) {
            Log.w(TAG, "the end of the file cannot be read (${error.errorCodeName} at ${lastPos.toInt()} of ${dur.toInt()} s); treating it as the end")
            endedEarly(it, dur)
            return
        }
        val auto = kind == Kind.NETWORK || kind == Kind.TEMPORARY || (kind == Kind.OTHER && it.opened)
        val limit = if (it.opened) MAX_RETRIES else 1
        if (auto && retries < limit) {
            retries++
            if (failedAt < 0 || kotlin.math.abs(lastPos - failedAt) >= 45) failedAt = lastPos
            val delay = 1500L * retries
            showLoading(if (it.opened) "Reconnecting…" else "Opening…")
            retryScheduled = true
            ui.removeCallbacks(retryRunnable); ui.postDelayed(retryRunnable, delay)
            return
        }
        // The address stopped working while it played (they live for some hours; a film paused overnight outlives them):
        // Python looks for a new one, or for another release, and this goes on where it was.
        if (it.opened && kind != Kind.FORMAT && kind != Kind.AUDIO_PCM && it.relinks < MAX_RELINKS && !it.local && online()) {
            it.relinks++
            askForLink(it, error.errorCodeName)
            return
        }
        val msg = when (kind) {
            Kind.NETWORK -> "Please check your internet connection and try again."
            Kind.TEMPORARY -> "This video is temporarily unavailable. Please try again."
            Kind.EXPIRED -> "This video is no longer available here. Go back and start it again."
            Kind.MISSING -> "This version is no longer available. Please choose another."
            Kind.FORMAT, Kind.AUDIO_PCM -> "This version can't be played on this device. Please choose another."
            Kind.OTHER -> "Something went wrong. Please try again."
        }
        val retryable = kind == Kind.NETWORK || kind == Kind.TEMPORARY || kind == Kind.EXPIRED || kind == Kind.OTHER
        if (!it.opened) {                 // never started: report at once so the caller can try another source
            failOver(it, error.errorCodeName, msg)
            return
        }
        showErrorCard(msg, retryable)
    }

    /** It never started: report it and keep the screen while Python tries another source (replace() or stopItem() follows). */
    private fun failOver(it: Item, code: String, message: String) {
        emit("error") { put("code", code); put("message", message); put("position_s", 0.0) }
        it.errorEmitted = true
        closeItem("error", finishScreen = false)
        setControls(false); hideCard()
        waitingId = it.id
        showLoading("Finding another version…")
        ui.postDelayed({ if (waitingId == it.id && item == null) finish() }, NEXT_TIMEOUT_MS)
    }

    private fun online(): Boolean = (getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager)?.activeNetwork != null

    private fun askForLink(it: Item, code: String) {
        player?.let { p -> quietUntil = System.currentTimeMillis() + 1000; p.playWhenReady = false }
        relinkAsked = System.currentTimeMillis()
        showLoading("Reconnecting…")
        emit("relink") { put("position_s", lastPos); put("code", code) }
        val asked = relinkAsked
        ui.postDelayed({ if (item === it && relinkAsked == asked) relinked(JSONObject().put("item_id", it.id).put("failed", true)) }, RELINK_TIMEOUT_MS)
    }

    fun relinked(r: JSONObject) {
        val it = item ?: return
        if (it.id != r.optString("item_id") || relinkAsked == 0L || r.optBoolean("replaced")) return
        relinkAsked = 0L
        val url = r.optString("url")
        if (url.isEmpty()) {
            showErrorCard("This video is temporarily unavailable. Your place is saved.", retryable = true)
            return
        }
        Log.i(TAG, "fresh link; going on at $lastPos")
        httpFactory = sourceFor(r.optJSONObject("headers"))
        mediaItem = mediaItem?.buildUpon()?.setUri(Uri.parse(url))?.build()
        retries = 0
        rebuildAt(lastPos)
        showLoading("Reconnecting…")
    }

    /** Python found an episode after this one (a series from the movie sources; anime says so when it opens). */
    fun offerNext(itemId: String, label: String) {
        val it = item ?: return
        if (it.id != itemId) return
        it.mayContinue = true; it.nextLabel = label
        btnNext.visibility = View.VISIBLE
    }

    /** A file on this device that cannot seek, so it stands at 0:00 and not where the viewer left off: ask, instead of quietly losing the place. */
    private fun cannotResume(p: ExoPlayer, it: Item) {
        quietUntil = System.currentTimeMillis() + 1000
        p.playWhenReady = false
        showCard("error", "Play from the beginning?", "This version can't continue from ${fmtTime(it.startMs)}.",
            listOf(cardButton("Go back", true) { closeItem("quit", finishScreen = true) },
                cardButton("Play from the start", false) { it.fromZero = true; hideCard(); listener.onPlaybackStateChanged(p.playbackState); p.playWhenReady = true }))
    }

    private val retryRunnable = Runnable { retryScheduled = false; rebuildAt(lastPos) }

    /** Re-open the same item at a position (after an error, a network return or a pipeline change). */
    private fun rebuildAt(posS: Double) {
        val mi = mediaItem ?: return
        val old = player
        old?.removeListener(listener); old?.release(); player = null; playerView.player = null
        hideCard()
        buildPlayer(mi, (posS * 1000).toLong(), null, carry = old)
    }

    private fun failAndClose() {
        val it = item ?: return
        if (!it.closed && !it.errorEmitted) { it.errorEmitted = true; emit("error") { put("code", "playback"); put("message", cardBody.text.toString()); put("position_s", lastPos) } }
        closeItem("error", finishScreen = true)
    }

    /** Stalled load: buffering for too long, or never opened. */
    private fun watchdog() {
        val p = player ?: return
        val it = item ?: return
        if (cardKind.isNotEmpty() || retryScheduled || relinkAsked != 0L) return
        if (!it.opened) {
            if (System.currentTimeMillis() - it.startedAt > OPEN_TIMEOUT_MS) {
                failOver(it, "timeout", "This video took too long to start.")
            }
            return
        }
        if (p.playbackState == Player.STATE_BUFFERING && p.playWhenReady) {
            if (++stallS >= STALL_LIMIT_S) {
                stallS = 0
                handleError(PlaybackException("stalled", null, PlaybackException.ERROR_CODE_TIMEOUT))
            }
        } else stallS = 0
    }

    private fun registerNetwork() {
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                Net.networkChanged()
                ui.post { if (cardKind == "error" && cardRetryable) { rebuildAt(lastPos); } else if (retryScheduled) { ui.removeCallbacks(retryRunnable); retryRunnable.run() } }
            }
        }
        runCatching { cm.registerDefaultNetworkCallback(cb); netCallback = cb }
    }

    private fun unregisterNetwork() {
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        netCallback?.let { runCatching { cm?.unregisterNetworkCallback(it) } }
        netCallback = null
    }

    // ------------------------------------------------------------------------------------------------ cards (error / next episode)
    private fun cardButton(text: String, primary: Boolean, action: () -> Unit): TextView = TextView(this).apply {
        setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(13f)); this.text = text; isFocusable = true; isClickable = true
        gravity = Gravity.CENTER; setPadding(dp(22f), dp(10f), dp(22f), dp(10f))
        fun paint() { val f = isFocused
            background = Ui.round(if (f) Ui.FOCUS_BG else if (primary) Color.parseColor("#3A3A3D") else Color.parseColor("#232325"), dp(10f).toFloat())
            setTextColor(if (f) Ui.FOCUS_FG else Ui.TEXT) }
        setOnFocusChangeListener { _, _ -> paint() }; paint()
        setOnClickListener { action() }
        layoutParams = LinearLayout.LayoutParams(-2, -2).apply { rightMargin = dp(10f) }
    }

    private fun showCard(kind: String, title: String, body: String, buttons: List<TextView>) {
        cardKind = kind
        cardTitle.text = title; cardBody.text = body
        cardButtons.removeAllViews(); buttons.forEach { cardButtons.addView(it) }
        card.visibility = View.VISIBLE
        hideLoading(); setControls(false)
        buttons.firstOrNull()?.requestFocus()
    }

    private fun hideCard() {
        cardKind = ""; card.visibility = View.GONE
        cardTick?.let { ui.removeCallbacks(it) }; cardTick = null
    }

    private fun showErrorCard(msg: String, retryable: Boolean, closeNow: Boolean = false) {
        cardRetryable = retryable
        val b = ArrayList<TextView>()
        if (retryable) b.add(cardButton("Try again", true) {
            retries = 0; item?.relinks = 0; hideCard()
            rebuildAt(lastPos); showLoading("Reconnecting…")
        })
        b.add(cardButton(if (retryable) "Close" else "OK", false) { failAndClose() })
        showCard("error", "Can't play this video", msg, b)
        if (closeNow) { ui.postDelayed({ if (cardKind == "error") failAndClose() }, 6000) }
    }

    /** Autoplay: a short countdown with Play now / Cancel, then `ended` lets the next episode open. */
    private fun showUpNext() {
        var left = 5
        val what = item?.nextLabel.orEmpty().let { if (it.isEmpty()) "Starting" else "$it starts" }
        val update = { cardBody.text = "$what in $left s. Press Back to stay here." }
        showCard("next", "Up next", "", listOf(
            cardButton("Play now", true) { proceedToNext() },
            cardButton("Cancel", false) { cancelNext() }))
        update()
        val r = object : Runnable { override fun run() {
            if (cardKind != "next") return
            if (--left <= 0) { proceedToNext(); return }
            update(); ui.postDelayed(this, 1000) } }
        cardTick = r; ui.postDelayed(r, 1000)
    }

    private fun proceedToNext() {
        val p = player; val it = item ?: return
        hideCard()
        val pos = if (p != null) posS(p) else lastPos; val dur = if (p != null) durS(p) else lastDur
        emit("ended") { put("position_s", pos); put("duration_s", dur ?: JSONObject.NULL) }
        cardKind = "waiting"
        p?.let { quietUntil = System.currentTimeMillis() + 1000; it.playWhenReady = false }
        showLoading("Starting the next episode…")
        ui.postDelayed({ if (item === it && cardKind == "waiting") closeItem("quit", finishScreen = true) }, NEXT_TIMEOUT_MS)
    }

    private fun cancelNext() { hideCard(); closeItem("quit", finishScreen = true) }

    private fun skipToNext() { if (item?.mayContinue == true) { setControls(false); proceedToNext() } }

    // ------------------------------------------------------------------------------------------------ loading / status
    private fun showLoading(text: String) {
        loadingText.text = text; loadingText.visibility = if (text.isEmpty()) View.GONE else View.VISIBLE; loading.visibility = View.VISIBLE
        if (!isTv) btnPlay.visibility = View.INVISIBLE           // the spinner is in its place
    }
    private fun hideLoading() { loading.visibility = View.GONE; btnPlay.visibility = View.VISIBLE }

    private fun updateStatus() {
        val p = player ?: return
        val a = selectedFormat(p, C.TRACK_TYPE_AUDIO)
        val s = selectedFormat(p, C.TRACK_TYPE_TEXT)
        val parts = ArrayList<String>()
        a?.let { f -> (langName(f.language) ?: f.label?.takeIf { it.isNotBlank() })?.let { parts.add(it) } }
        s?.let { f -> parts.add(langName(f.language)?.let { "$it subtitles" } ?: "Subtitles on") }
        statusLine.text = parts.joinToString("   ·   ")
    }

    private fun selectedFormat(p: Player, type: Int): Format? {
        for (g in p.currentTracks.groups) if (g.type == type) for (i in 0 until g.length) if (g.isTrackSelected(i)) return g.getTrackFormat(i)
        return null
    }

    // ------------------------------------------------------------------------------------------------ controls visibility
    private fun canAutoHide() = player?.let { it.playWhenReady && it.playbackState == Player.STATE_READY } == true &&
        !panelOpen && cardKind.isEmpty() && scrubTarget < 0

    private fun scheduleHide() { ui.removeCallbacks(hideControls); if (controlsVisible) ui.postDelayed(hideControls, HIDE_MS) }

    private fun showControlsBriefly() { setControls(true) }

    private fun setControls(show: Boolean) {
        ui.removeCallbacks(hideControls)
        if (show == controlsVisible) { if (show) scheduleHide(); return }
        controlsVisible = show
        val views = listOfNotNull(topBar, bottomBar, centerBar)
        val shift = dp(10f).toFloat()
        fun offset(v: View) = when (v) { topBar -> -shift; bottomBar -> shift; else -> 0f }
        if (show) {
            views.forEach {
                if (it.visibility != View.VISIBLE) { it.translationY = offset(it); if (it === centerBar) { it.scaleX = 0.94f; it.scaleY = 0.94f } }
                it.visibility = View.VISIBLE; it.animate().cancel()
                it.animate().alpha(1f).translationY(0f).scaleX(1f).scaleY(1f).setDuration(200)
                    .setInterpolator(android.view.animation.DecelerateInterpolator(1.6f)).start()
            }
            scheduleHide()
        } else {
            views.forEach { v -> v.animate().cancel(); v.animate().alpha(0f).translationY(offset(v)).setDuration(240)
                .setInterpolator(android.view.animation.AccelerateInterpolator()).withEndAction { if (!controlsVisible) v.visibility = View.GONE }.start() }
            if (root.findFocus() != null && !panelOpen && cardKind.isEmpty()) root.requestFocus()
        }
        // keep subtitles clear of the bar while it is up
        applySubtitleStyle()
        if (show) refreshButtons()
    }

    private fun refreshButtons() { btnPlay.icon = if (player?.playWhenReady == true && player?.playbackState != Player.STATE_ENDED) Icon.PAUSE else Icon.PLAY; btnPlay.invalidate() }

    private fun refreshProgress() {
        val p = player ?: return
        if (!controlsVisible && scrubTarget < 0) return
        val d = p.duration.takeIf { it != C.TIME_UNSET } ?: 0L
        seekBar.durationMs = d; seekBar.positionMs = p.currentPosition.coerceAtLeast(0); seekBar.bufferedMs = p.bufferedPosition
        seekBar.scrubMs = scrubTarget
        seekBar.invalidate()
        timeNow.text = fmtTime(if (scrubTarget >= 0) scrubTarget else seekBar.positionMs)
        timeTotal.text = if (d > 0) fmtTime(d) else "--:--"
    }

    // ------------------------------------------------------------------------------------------------ seeking
    private val commitScrub = Runnable {
        val p = player ?: return@Runnable
        if (scrubTarget >= 0) {
            val far = kotlin.math.abs(scrubTarget - p.currentPosition) > 90_000
            p.setSeekParameters(if (far) SeekParameters.CLOSEST_SYNC else SeekParameters.EXACT)
            p.seekTo(scrubTarget)
            scrubTarget = -1; scrubHeld = 0
            refreshProgress(); scheduleHide()
        }
    }

    /** Accumulates presses (and key repeats) into one seek that is committed after a short pause. */
    private fun scrubBy(deltaMs: Long, quiet: Boolean = false) {
        val p = player ?: return
        val d = p.duration.takeIf { it != C.TIME_UNSET } ?: Long.MAX_VALUE
        if (scrubTarget < 0) scrubTarget = p.currentPosition
        scrubTarget = (scrubTarget + deltaMs).coerceIn(0, if (d == Long.MAX_VALUE) Long.MAX_VALUE else (d - 1000).coerceAtLeast(0))
        if (!quiet) setControls(true)
        refreshProgress()
        ui.removeCallbacks(commitScrub); ui.postDelayed(commitScrub, 550)
        ui.removeCallbacks(hideControls)
    }

    private fun stepFor(repeat: Int) = when { repeat < 3 -> 10_000L; repeat < 10 -> 30_000L; else -> 60_000L }

    private fun togglePlay(p: Player) { if (p.playWhenReady && p.playbackState != Player.STATE_ENDED) p.pause() else p.play() }

    // ------------------------------------------------------------------------------------------------ subtitles
    private fun applySubtitleStyle() {
        if (!::subView.isInitialized) return
        val pr = prefs.subPreset
        subView.setStyle(pr.style())
        subView.setApplyEmbeddedStyles(prefs.subKeepStyling)
        subView.setApplyEmbeddedFontSizes(false)               // one size for every file: the user's choice
        subView.setFractionalTextSize(PlayerPrefs.SIZES[prefs.subSize])
        subView.setBottomPaddingFraction(PlayerPrefs.POSITIONS[prefs.subPosition] + if (controlsVisible) 0.15f else 0f)
        lastCues?.let { if (!previewSubs) showCues(it) }
    }

    /**
     * Where the black box came from (baseline, 2026-11-09): PlayerView drew subtitles with the TV's system caption
     * style (opaque black window), and ASS styles with BorderStyle 3 add an opaque box through a background span.
     * Both are removed here: our own style (outline, no window) and no BackgroundColorSpan on cues. Fonts, colours,
     * italics and positions of ASS/SSA files stay when "keep file styling" is on.
     */
    private fun showCues(group: CueGroup) {
        val out = ArrayList<Cue>(group.cues.size)
        if (BuildConfig.DEBUG) for (c in group.cues) Log.d(TAG, "cue '${c.text?.toString()?.take(40)}' line=${c.line} lineType=${c.lineType} lineAnchor=${c.lineAnchor} pos=${c.position} anchor=${c.positionAnchor} size=${c.size} spans=${(c.text as? android.text.Spanned)?.getSpans(0, c.text!!.length, Any::class.java)?.joinToString { it.javaClass.simpleName }}")
        // YouTube's caption files put every line at the left edge and move it about: centred at the bottom instead, as
        // the YouTube app shows them, whatever "keep file styling" says.
        if (item?.show?.startsWith("youtube:") == true) {
            val text = group.cues.mapNotNull { it.text?.toString()?.trim() }.filter { it.isNotEmpty() }.distinct()
            subView.setCues(if (text.isEmpty()) emptyList() else listOf(Cue.Builder().setText(text.joinToString("\n")).build()))
            return
        }
        for (c in group.cues) {
            val t = c.text
            if (t == null) { out.add(c); continue }                    // bitmap subtitle (PGS/DVB): untouched
            if (prefs.subKeepStyling) {
                val sb = SpannableStringBuilder(t)
                for (s in sb.getSpans(0, sb.length, BackgroundColorSpan::class.java)) sb.removeSpan(s)
                val b = c.buildUpon().setText(sb)
                // a file-placed line near the bottom would sit under the control bar: lift it while the bar is up
                if (controlsVisible && c.line != Cue.DIMEN_UNSET && c.lineType == Cue.LINE_TYPE_FRACTION && c.line > 0.6f) b.setLine(c.line - 0.17f, Cue.LINE_TYPE_FRACTION)
                // (WebVTT: "last line of the picture" knows nothing of the raised margin, the default placement does)
                if (controlsVisible && c.lineType == Cue.LINE_TYPE_NUMBER && c.line < 0) b.setLine(Cue.DIMEN_UNSET, Cue.TYPE_UNSET)
                out.add(b.build())
            } else {
                out.add(Cue.Builder().setText(t.toString()).build())    // plain text, default placement
            }
        }
        subView.setCues(out)
    }

    private fun showPreviewCue() {
        previewSubs = true
        subView.setCues(listOf(Cue.Builder().setText("Sample subtitle: the quick brown fox\njumps over the lazy dog.").build()))
    }

    private fun endPreviewCue() { previewSubs = false; subView.setCues(emptyList()); lastCues?.let { showCues(it) } }

    // ------------------------------------------------------------------------------------------------ settings panel
    private fun openPanel(from: View?, page: () -> Unit) {
        focusBeforePanel = from ?: root.findFocus()
        pageStack.clear()
        panelOpen = true
        panel.animate().cancel()
        if (panel.visibility != View.VISIBLE) { panel.translationX = dp(48f).toFloat(); panel.alpha = 0f }
        panel.visibility = View.VISIBLE
        panel.animate().translationX(0f).alpha(1f).setDuration(220).setInterpolator(android.view.animation.DecelerateInterpolator(1.8f)).start()
        setControls(true); ui.removeCallbacks(hideControls)
        page()
    }

    private fun closePanel(restoreFocus: Boolean = true) {
        if (!panelOpen) return
        panelOpen = false
        panel.animate().cancel()
        panel.animate().translationX(dp(48f).toFloat()).alpha(0f).setDuration(180).setInterpolator(android.view.animation.AccelerateInterpolator())
            .withEndAction { if (!panelOpen) panel.visibility = View.GONE }.start()
        pageStack.clear()
        endPreviewCue()
        if (restoreFocus) { (focusBeforePanel ?: btnSettings).requestFocus() }
        focusBeforePanel = null
        scheduleHide(); updateStatus()
    }

    /** Draws the open page again from the player's state, keeping the focused row. */
    private fun refreshPage() {
        if (!panelOpen) return
        val focused = (panelList.findFocus() as? MenuRow)?.title
        val entry = pageStack.lastOrNull() ?: return
        pendingFocus = focused
        entry.second.invoke()
        pendingFocus = null
    }
    private var pendingFocus: String? = null

    /** A choice was made: move the mark at once (the player reports the change a moment later, refreshPage then confirms it). */
    private fun pick(group: List<MenuRow>, chosen: MenuRow) { for (r in group) r.mark(r === chosen) }

    /** Back inside the panel: one level up, or close. */
    private fun panelBack() {
        if (pageStack.size > 1) { pageStack.removeAt(pageStack.size - 1); pageStack[pageStack.size - 1].second.invoke() } else closePanel()
    }

    private fun page(key: String, title: String, foot: String = "", focusTitle: String? = null, rebuild: () -> Unit, rows: List<MenuRow>) {
        val entry = key to rebuild
        if (pageStack.isNotEmpty() && pageStack[pageStack.size - 1].first == key) pageStack[pageStack.size - 1] = entry else pageStack.add(entry)
        panelTitle.text = title; panelFoot.text = foot
        panelList.removeAllViews()
        for (r in rows) panelList.addView(r, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(3f) })
        val want = pendingFocus ?: focusTitle
        val target = rows.firstOrNull { it.title == want && it.active } ?: rows.firstOrNull { it.checked && it.active } ?: rows.firstOrNull { it.active }
        target?.post { target.requestFocus() }
    }

    /** `selected` given: one of several choices (it gets the round mark). */
    private fun row(title: String, value: String? = null, selected: Boolean? = null, chevron: Boolean = false,
                    enabled: Boolean = true, foot: String? = null, onClick: () -> Unit = {}) =
        MenuRow(this, title, value, selected == true, chevron, enabled, choice = selected != null).apply {
            setOnClickListener { if (enabled) onClick() }
            if (foot != null) setOnFocusChangeListener { _, f -> if (f) panelFoot.text = foot; refresh() }
        }

    /** A value row: Left / Right on the remote; by touch its left half lowers and its right half raises it. */
    @android.annotation.SuppressLint("ClickableViewAccessibility")
    private fun adjustable(r: MenuRow, go: (Int) -> Boolean) {
        r.onLeftRight = go
        var right = true
        r.setOnTouchListener { v, e -> if (e.actionMasked == MotionEvent.ACTION_DOWN) right = e.x > v.width / 2f; false }
        r.setOnClickListener { go(if (right) 1 else -1) }
        if (!App.instance.isTv) { r.value = "−   ${r.value}   +"; r.refresh() }
    }

    private fun pageRoot(focus: String? = null) {
        val p = player ?: return
        val rows = ArrayList<MenuRow>()
        rows.add(row("Audio and subtitles", selectedFormat(p, C.TRACK_TYPE_AUDIO)?.let { langName(it.language) ?: "On" }, chevron = true) { pageAudioSubs() })
        rows.add(row("Sound profile", prefs.sound.title, chevron = true) { pageSound() })
        rows.add(row("Subtitle style", prefs.subPreset.title.substringBefore(" ("), chevron = true) { pageSubStyle() })
        rows.add(row("Playback speed", speedName(p.playbackParameters.speed), chevron = true) { pageSpeed() })
        if (videoGroups(p).sumOf { it.length } > 1) rows.add(row("Video quality", currentQuality(p), chevron = true) { pageQuality() })
        rows.add(row("Display", listOf("Fit", "Fill", "Zoom")[prefs.resize], chevron = true) { pageDisplay() })
        if (item?.mayContinue == true) rows.add(row("Autoplay next episode", if (prefs.autoplayNext) "On" else "Off") {
            prefs.autoplayNext = !prefs.autoplayNext; pageRoot("Autoplay next episode") })
        page("root", "Settings", "", focus, { pageRoot() }, rows)
    }

    private fun pageAudioSubs(focus: String? = null) {
        val p = player ?: return
        val show = item?.show.orEmpty()
        val rows = ArrayList<MenuRow>()
        val audio = p.currentTracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
        rows.add(row("AUDIO", enabled = false))
        if (audio.isEmpty()) rows.add(row("No audio available", enabled = false))
        val audioRows = ArrayList<MenuRow>()
        for (g in audio) for (i in 0 until g.length) {
            val f = g.getTrackFormat(i)
            lateinit var r: MenuRow
            r = row(audioName(f), selected = g.isTrackSelected(i), enabled = g.isTrackSupported(i)) {
                var tp = p.trackSelectionParameters.buildUpon().setOverrideForType(TrackSelectionOverride(g.mediaTrackGroup, listOf(i)))
                // also as the preferred language: a reconnect or the next episode picks the same one
                f.language?.takeIf { it.isNotEmpty() && it != "und" }?.let { lang -> tp = tp.setPreferredAudioLanguage(lang); prefs.rememberAudio(show, lang) }
                p.trackSelectionParameters = tp.build()
                pick(audioRows, r)
            }
            audioRows.add(r); rows.add(r)
        }
        rows.add(row("SUBTITLES", enabled = false))
        val subs = p.currentTracks.groups.filter { it.type == C.TRACK_TYPE_TEXT }
        val off = p.trackSelectionParameters.disabledTrackTypes.contains(C.TRACK_TYPE_TEXT) || subs.none { g -> (0 until g.length).any { g.isTrackSelected(it) } }
        val subRows = ArrayList<MenuRow>()
        lateinit var offRow: MenuRow
        offRow = row("Off", selected = off) {
            p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true).build()
            prefs.rememberSubs(show, "off"); pick(subRows, offRow) }
        subRows.add(offRow); rows.add(offRow)
        if (subs.isEmpty()) rows.add(row("No subtitles available", enabled = false))
        for (g in subs) for (i in 0 until g.length) {
            val f = g.getTrackFormat(i)
            lateinit var r: MenuRow
            r = row(subName(f), selected = !off && g.isTrackSelected(i)) {
                var tp = p.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, false)
                    .setOverrideForType(TrackSelectionOverride(g.mediaTrackGroup, listOf(i)))
                val lang = f.language?.takeIf { it.isNotEmpty() && it != "und" }
                if (lang != null) tp = tp.setPreferredTextLanguage(lang)
                p.trackSelectionParameters = tp.build()
                prefs.rememberSubs(show, lang ?: "on")
                pick(subRows, r) }
            subRows.add(r); rows.add(r)
        }
        rows.add(row("Subtitle style", chevron = true) { pageSubStyle() })
        page("audio", "Audio and subtitles", "", focus, { pageAudioSubs() }, rows)
    }

    private fun pageSound(focus: String? = null) {
        val rows = SoundProfile.entries.map { sp ->
            row(sp.title, selected = prefs.sound == sp && !forcePassthrough || (forcePassthrough && sp == SoundProfile.ORIGINAL),
                chevron = sp == SoundProfile.CUSTOM, foot = sp.blurb) {
                prefs.sound = sp
                if (sp == SoundProfile.CUSTOM) { forcePassthrough = false; applySound(); pageCustom() }
                else { forcePassthrough = false; applySound(); pageSound(sp.title) }
            }
        }
        page("sound", "Sound profile", prefs.sound.blurb, focus ?: prefs.sound.title, { pageSound() }, rows)
    }

    private fun pageCustom(focus: String? = null) {
        val c = prefs.custom
        fun adj(title: String, value: String, change: (Int) -> CustomSound?) = row(title, value, foot = if (App.instance.isTv) "Press left or right to change" else "Tap − or + to change").apply {
            fun go(d: Int): Boolean { change(d)?.let { prefs.custom = it; if (prefs.sound == SoundProfile.CUSTOM) applySound(); pageCustom(title) }; return true }
            adjustable(this) { go(it) }
        }
        val dyn = arrayOf("Off", "Light", "Medium", "Strong", "Night")
        val rows = listOf(
            adj("Dialogue", "+${c.dialogueDb}") { d -> c.copy(dialogueDb = (c.dialogueDb + d * 1).coerceIn(0, 9)) },
            adj("Volume levelling", dyn[c.dynamics]) { d -> c.copy(dynamics = (c.dynamics + d).coerceIn(0, 4)) },
            adj("Bass", "%+d".format(c.bassDb)) { d -> c.copy(bassDb = (c.bassDb + d * 2).coerceIn(-6, 4)) },
            adj("Voice clarity", "+${c.clarityDb}") { d -> c.copy(clarityDb = (c.clarityDb + d).coerceIn(0, 6)) },
            adj("Stereo sound", if (c.stereo) "On" else "Off") { _ -> c.copy(stereo = !c.stereo) })
        page("custom", "Custom sound", "", focus, { pageCustom() }, rows)
    }

    private fun pageSubStyle(focus: String? = null) {
        showPreviewCue()
        val rows = ArrayList<MenuRow>()
        for (pr in SubPreset.entries) rows.add(row(pr.title, selected = prefs.subPreset == pr) { prefs.subPreset = pr; applySubtitleStyle(); pageSubStyle(pr.title) })
        fun adj(title: String, value: String, get: () -> Int, set: (Int) -> Unit, max: Int) = row(title, value, foot = if (App.instance.isTv) "Press left or right to change" else "Tap − or + to change").apply {
            fun go(d: Int): Boolean { set((get() + d).coerceIn(0, max)); applySubtitleStyle(); pageSubStyle(title); return true }
            adjustable(this) { go(it) }
        }
        rows.add(adj("Size", PlayerPrefs.SIZE_NAMES[prefs.subSize], { prefs.subSize }, { prefs.subSize = it }, PlayerPrefs.SIZES.size - 1))
        rows.add(adj("Position", PlayerPrefs.POSITION_NAMES[prefs.subPosition], { prefs.subPosition }, { prefs.subPosition = it }, PlayerPrefs.POSITIONS.size - 1))
        rows.add(row("Use original styling", if (prefs.subKeepStyling) "On" else "Off",
            foot = "Keeps the colours and placement the subtitles came with.") {
            prefs.subKeepStyling = !prefs.subKeepStyling; applySubtitleStyle(); pageSubStyle("Use original styling") })
        page("substyle", "Subtitle style", "", focus, { pageSubStyle() }, rows)
    }

    private fun speedName(s: Float) = if (s == 1f) "Normal" else "${"%.2f".format(Locale.US, s).trimEnd('0').trimEnd('.')}x"

    private fun pageSpeed(root: Boolean = false, focus: String? = null) {
        val p = player ?: return
        val rows = ArrayList<MenuRow>()
        for (s in floatArrayOf(0.5f, 0.75f, 1f, 1.25f, 1.5f, 2f)) {
            lateinit var r: MenuRow
            r = row(speedName(s), selected = p.playbackParameters.speed == s) { speed = s; locked = false; p.setPlaybackSpeed(s); pick(rows, r) }
            rows.add(r)
        }
        page("speed", "Playback speed", "", focus, { pageSpeed(root) }, rows)
    }

    private fun videoGroups(p: Player) = p.currentTracks.groups.filter { it.type == C.TRACK_TYPE_VIDEO }

    private fun currentQuality(p: Player): String {
        val ov = p.trackSelectionParameters.overrides.values.firstOrNull { it.type == C.TRACK_TYPE_VIDEO }
        return if (ov == null) "Auto" else "${(p as? ExoPlayer)?.videoFormat?.height ?: ""}p"
    }

    private fun pageQuality(focus: String? = null) {
        val p = player ?: return
        val rows = ArrayList<MenuRow>()
        val auto = p.trackSelectionParameters.overrides.values.none { it.type == C.TRACK_TYPE_VIDEO }
        rows.add(row("Auto", selected = auto) {
            p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().clearOverridesOfType(C.TRACK_TYPE_VIDEO).build(); pick(rows, rows[0]) })
        // One row per picture height, highest first: streams such as YouTube's offer each height in several codecs,
        // so keep the playable one with the most detail and leave the rest out.
        val tracks = videoGroups(p).flatMap { g -> (0 until g.length).map { Triple(g, it, g.getTrackFormat(it)) } }
        val best = tracks.withIndex().groupBy { (k, t) -> if (t.third.height > 0) t.third.height else -1 - k }
            .values.map { same -> same.map { it.value }.maxWith(compareBy({ (g, i, _) -> g.isTrackSupported(i) }, { (g, i, _) -> g.isTrackSelected(i) }, { it.third.bitrate })) }
            .sortedByDescending { it.third.height }
        best.forEachIndexed { n, (g, i, f) ->
            val name = if (f.height <= 0) "Video ${n + 1}" else "${f.height}p" + when { f.height >= 2160 -> "  4K"; f.height >= 720 -> "  HD"; else -> "" }
            lateinit var r: MenuRow
            r = row(name, selected = g.isTrackSelected(i) && !auto, enabled = g.isTrackSupported(i)) {
                p.trackSelectionParameters = p.trackSelectionParameters.buildUpon().setOverrideForType(TrackSelectionOverride(g.mediaTrackGroup, listOf(i))).build(); pick(rows, r) }
            rows.add(r)
        }
        page("quality", "Video quality", "", focus, { pageQuality() }, rows)
    }

    private fun pageDisplay(focus: String? = null) {
        val names = listOf("Fit" to "Shows the whole picture", "Fill" to "Stretches the picture to the screen", "Zoom" to "Fills the screen and trims the edges")
        val rows = ArrayList<MenuRow>()
        names.forEachIndexed { i, (n, d) -> rows.add(row(n, selected = prefs.resize == i, foot = d) {
            prefs.resize = i; playerView.resizeMode = resizeFor(i); pick(rows, rows[i]) }) }
        page("display", "Display", "", focus, { pageDisplay() }, rows)
    }

    // ------------------------------------------------------------------------------------------------ track names
    private fun langName(code: String?): String? {
        if (code.isNullOrEmpty() || code == "und") return null
        val l = Locale.forLanguageTag(code)
        return l.getDisplayLanguage(Locale.ENGLISH).takeIf { it.isNotEmpty() && !it.equals(code, true) } ?: code
    }

    private fun codecName(mime: String?): String? = when {
        mime == null -> null
        mime.contains("eac3") -> "Dolby Digital Plus"; mime.contains("ac3") -> "Dolby Digital"
        mime.contains("true-hd") || mime.contains("truehd") -> "TrueHD"
        mime.contains("vnd.dts.hd") -> "DTS-HD"; mime.contains("dts") -> "DTS"
        mime.contains("mp4a") || mime.contains("aac") -> "AAC"; mime.contains("opus") -> "Opus"
        mime.contains("mpeg") -> "MP3"; mime.contains("flac") -> "FLAC"; mime.contains("vorbis") -> "Vorbis"
        else -> null
    }

    private fun channelsName(n: Int) = when (n) { 1 -> "Mono"; 2 -> "Stereo"; 6 -> "5.1"; 8 -> "7.1"; else -> if (n > 0) "${n}ch" else null }

    private fun audioName(f: Format): String {
        val parts = listOfNotNull(langName(f.language) ?: f.label?.takeIf { it.isNotBlank() }, codecName(f.sampleMimeType), channelsName(f.channelCount))
        return parts.joinToString(" · ").ifEmpty { "Audio track" }
    }

    private fun subName(f: Format): String {
        val lang = langName(f.language)
        val label = f.label?.takeIf { it.isNotBlank() && !it.equals(lang, true) }
        val forced = if (f.selectionFlags and C.SELECTION_FLAG_FORCED != 0) "Forced" else null
        return listOfNotNull(lang ?: label.also { }, if (lang != null) label else null, forced).joinToString(" · ").ifEmpty { "Subtitles" }
    }

    /** Back while another source or the next episode is being looked for: Python must not open it any more. */
    private fun giveUp() {
        PyEvents.emit(JSONObject().put("ev", "giveup").put("item_id", item?.id ?: waitingId))
        closeItem("quit", finishScreen = true)
    }

    private fun onBack() = when {
        panelOpen -> panelBack()
        cardKind == "waiting" || (item == null && waitingId.isNotEmpty()) -> giveUp()
        cardKind == "next" -> cancelNext()
        cardKind == "error" -> failAndClose()
        else -> closeItem("quit", finishScreen = true)
    }

    // ------------------------------------------------------------------------------------------------ remote control
    override fun dispatchKeyEvent(e: KeyEvent): Boolean {
        val p = player
        val down = e.action == KeyEvent.ACTION_DOWN
        if (BuildConfig.DEBUG && down && e.repeatCount == 0) Log.d(TAG, "key ${KeyEvent.keyCodeToString(e.keyCode)}")
        val k = e.keyCode
        if (down) { if (controlsVisible && !panelOpen) scheduleHide() }

        if (k == KeyEvent.KEYCODE_BACK || k == KeyEvent.KEYCODE_ESCAPE) {
            if (down) onBack()
            return true
        }
        if (p == null) return super.dispatchKeyEvent(e)
        // dialogs/cards/panel use normal focus navigation
        if (panelOpen || cardKind == "error" || cardKind == "next") return super.dispatchKeyEvent(e)
        if (cardKind == "waiting") return true

        when (k) {
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE -> { if (down && e.repeatCount == 0) { togglePlay(p); setControls(true) }; return true }
            KeyEvent.KEYCODE_MEDIA_PLAY -> { if (down) { p.play(); setControls(true) }; return true }
            KeyEvent.KEYCODE_MEDIA_PAUSE -> { if (down) { p.pause(); setControls(true) }; return true }
            KeyEvent.KEYCODE_MEDIA_REWIND -> { if (down) scrubBy(-stepFor(e.repeatCount)); return true }
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> { if (down) scrubBy(stepFor(e.repeatCount)); return true }
            KeyEvent.KEYCODE_MEDIA_NEXT -> { if (down) skipToNext(); return true }
            KeyEvent.KEYCODE_MENU, KeyEvent.KEYCODE_SETTINGS -> { if (down && e.repeatCount == 0) openPanel(null) { pageRoot() }; return true }
            KeyEvent.KEYCODE_CAPTIONS -> { if (down && e.repeatCount == 0) openPanel(null) { pageAudioSubs() }; return true }
            KeyEvent.KEYCODE_VOLUME_UP, KeyEvent.KEYCODE_VOLUME_DOWN, KeyEvent.KEYCODE_VOLUME_MUTE -> return super.dispatchKeyEvent(e)
        }
        if (!controlsVisible) {
            // controls hidden: the whole remote works as shortcuts
            when (k) {
                KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER -> {
                    if (down && e.repeatCount == 0) { togglePlay(p); setControls(true); btnPlay.requestFocus() }; return true }
                KeyEvent.KEYCODE_DPAD_LEFT -> { if (down) { seekBar.requestFocus(); scrubBy(-stepFor(e.repeatCount)) }; return true }
                KeyEvent.KEYCODE_DPAD_RIGHT -> { if (down) { seekBar.requestFocus(); scrubBy(stepFor(e.repeatCount)) }; return true }
                KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN -> {
                    if (down && e.repeatCount == 0) { setControls(true); (if (k == KeyEvent.KEYCODE_DPAD_UP) seekBar else btnPlay).requestFocus() }; return true }
            }
            return super.dispatchKeyEvent(e)
        }
        // controls visible
        val f = root.findFocus()
        when (k) {
            KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_RIGHT -> if (f === seekBar || f == null) {
                if (down) scrubBy((if (k == KeyEvent.KEYCODE_DPAD_LEFT) -1 else 1) * stepFor(e.repeatCount))
                return true
            }
            KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER -> if (f == null) {
                if (down && e.repeatCount == 0) togglePlay(p); return true }
        }
        if (f == null && down && (k == KeyEvent.KEYCODE_DPAD_UP || k == KeyEvent.KEYCODE_DPAD_DOWN)) { btnPlay.requestFocus(); return true }
        return super.dispatchKeyEvent(e)
    }

    companion object {
        const val TAG = "WT-Player"
        const val EXTRA_REQ = "req"
        const val HIDE_MS = 4500L
        const val MAX_RETRIES = 3
        const val MAX_RELINKS = 4
        const val RELINK_TIMEOUT_MS = 100_000L       // a fresh address takes seconds, another release up to a minute
        const val NEXT_TIMEOUT_MS = 60_000L
        const val STALL_LIMIT_S = 30
        const val OPEN_TIMEOUT_MS = 60_000L
        @Volatile var current: PlayerActivity? = null
    }
}
