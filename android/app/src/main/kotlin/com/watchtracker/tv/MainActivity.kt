package com.watchtracker.tv

import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.ActivityInfo
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.InputMethodManager
import android.webkit.JavascriptInterface
import android.webkit.ConsoleMessage
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

class MainActivity : AppCompatActivity() {

    private lateinit var root: FrameLayout
    private var full: View? = null                  // a trailer in full screen
    private var fullDone: WebChromeClient.CustomViewCallback? = null
    private lateinit var splash: LinearLayout
    private lateinit var splashText: TextView
    private lateinit var errorView: LinearLayout
    private lateinit var errorText: TextView
    private lateinit var retry: Button
    private var web: WebView? = null
    private val isTv get() = App.instance.isTv
    /** Reads the sync code shown by the PC (Settings > Sync); the page gets the text, or "" when cancelled. */
    private val scan = registerForActivityResult(ScanContract()) { r ->
        web?.evaluateJavascript("window.dispatchEvent(new CustomEvent('wt-scan', {detail: ${JSONObject.quote(r.contents ?: "")}}))", null)
    }
    private val notifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }
    private var ready: App.State.Ready? = null
    private var signingIn = false
    private var reloginCount = 0
    private val listener: (App.State) -> Unit = { onState(it) }
    /** TV: the field the app types into for the page (see startEntry). */
    private var entry: EntryField? = null
    private var imeShown = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (isTv) {
            window.addFlags(android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN)
            window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_FULLSCREEN or
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
        }
        buildViews()
        if (isTv) {
            // The keyboard covers the lower part of the screen; the page must not shrink under it (it would lay out again
            // and move the field being typed into). The page puts the field high enough before typing starts (nav.ts).
            window.setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_NOTHING)
            // The keyboard closed by any other way than Enter or Back (its own hide key): typing ends there too.
            ViewCompat.setOnApplyWindowInsetsListener(root) { _, insets ->
                val shown = insets.isVisible(WindowInsetsCompat.Type.ime())
                if (imeShown && !shown) endEntry(false)
                imeShown = shown
                insets
            }
        }
        // A phone keeps its status and navigation bars: the page stays clear of them, of the notch and of the keyboard.
        if (!isTv) ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val i = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout() or
                WindowInsetsCompat.Type.ime())
            v.setPadding(i.left, i.top, i.right, i.bottom)
            WindowInsetsCompat.CONSUMED
        }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() = onBack()
        })
        App.instance.addListener(listener)
    }

    override fun onDestroy() {
        App.instance.removeListener(listener)
        web?.destroy()
        web = null
        super.onDestroy()
    }

    private fun sp(v: Float) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, v, resources.displayMetrics)
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun buildViews() {
        root = FrameLayout(this).apply { setBackgroundColor(Color.parseColor("#0B0B0C")) }

        splash = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(48), dp(24), dp(48), dp(24))
        }
        splash.addView(ImageView(this).apply { setImageResource(R.drawable.mark) }, LinearLayout.LayoutParams(dp(72), dp(72)))
        splash.addView(TextView(this).apply {
            text = "matinee"; setTextColor(Color.parseColor("#F5F3EF")); setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(26f))
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL); gravity = Gravity.CENTER; letterSpacing = -0.02f
            setPadding(0, dp(10), 0, dp(22))
        })
        splash.addView(ProgressBar(this).apply { isIndeterminate = true })
        splashText = TextView(this).apply {
            text = "Loading…"; setTextColor(Color.LTGRAY); setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(14f))
            gravity = Gravity.CENTER
        }
        splash.addView(splashText)
        root.addView(splash, FrameLayout.LayoutParams(-1, -1))

        errorView = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(32), dp(16), dp(32), dp(16))
            visibility = View.GONE
        }
        errorView.addView(TextView(this).apply {
            text = "Something went wrong"; setTextColor(Color.parseColor("#F5F3EF"))
            setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(20f)); typeface = Typeface.DEFAULT_BOLD
        })
        errorText = TextView(this).apply {
            setTextColor(Color.WHITE); setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(14f))
        }
        errorView.addView(ScrollView(this).apply { addView(errorText) },
            LinearLayout.LayoutParams(-1, 0, 1f))
        retry = Button(this).apply {
            text = "Try again"; setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(16f)); isFocusable = true
            setOnClickListener { reloginCount = 0; showSplash("Loading…"); App.instance.retry(); signIn() }
        }
        errorView.addView(retry, LinearLayout.LayoutParams(-2, -2))
        root.addView(errorView, FrameLayout.LayoutParams(-1, -1))
        setContentView(root)
    }

    private fun showSplash(msg: String) {
        splashText.text = msg
        splash.visibility = View.VISIBLE
        errorView.visibility = View.GONE
        web?.visibility = View.GONE
    }

    private fun showError(text: String) {
        errorText.text = text
        splash.visibility = View.GONE
        web?.visibility = View.GONE
        errorView.visibility = View.VISIBLE
        retry.requestFocus()
    }

    private fun onState(s: App.State) {
        when (s) {
            is App.State.Starting -> showSplash("Loading…")
            is App.State.Failed -> { Log.e(TAG, s.text); showError(if (BuildConfig.DEBUG) s.text else "Matinee could not start. Please try again.") }
            is App.State.Diag -> { showSplash(s.text); splashText.setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(12f)) }
            is App.State.Ready -> { ready = s; if (web == null) signIn() }
        }
    }

    // ---------------------------------------------------------------- sign-in (same flow as the desktop launcher)
    private fun signIn() {
        val r = ready ?: return
        if (signingIn) return
        signingIn = true
        showSplash("Loading…")
        Thread({
            try {
                val c = URL("http://127.0.0.1:${r.port}/_launcher/token").openConnection() as HttpURLConnection
                c.requestMethod = "POST"
                c.connectTimeout = 5000; c.readTimeout = 10000
                c.doOutput = true
                c.setRequestProperty("X-WT-Launcher", r.secret)
                c.setRequestProperty("Content-Type", "application/json")
                c.outputStream.use { it.write("{}".toByteArray()) }
                val body = c.inputStream.bufferedReader().use { it.readText() }
                val token = JSONObject(body).getString("token")
                runOnUiThread { signingIn = false; loadSite("http://127.0.0.1:${r.port}/launch?t=$token") }
            } catch (t: Throwable) {
                Log.e(TAG, "sign-in failed", t)
                runOnUiThread { signingIn = false; showError("Something went wrong. Please try again.") }
            }
        }, "wt-signin").start()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun ensureWeb(): WebView {
        web?.let { return it }
        // Debug builds only: chrome://inspect / CDP over `adb forward ... localabstract:webview_devtools_remote_<pid>`.
        if (BuildConfig.DEBUG) WebView.setWebContentsDebuggingEnabled(true)
        val w = WebView(this)
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            setSupportMultipleWindows(false)
            mediaPlaybackRequiresUserGesture = false
            userAgentString = userAgentString + (if (isTv) " WatchTrackerTV/" else " WatchTrackerPhone/") + BuildConfig.VERSION_NAME
            allowFileAccess = false
            allowContentAccess = false
        }
        // Native calls for the page: typing into a field on the TV, and scanning the PC's sync code. Nothing else is exposed: the
        // WebView only loads the local site and, in a frame, YouTube trailers, and every call here only opens something
        // the viewer sees and confirms.
        w.addJavascriptInterface(object {
            /** TV: type into a page field (nav.ts): the app's own field over the page's, and the keyboard. */
            @JavascriptInterface
            fun editText(json: String) {
                val o = runCatching { JSONObject(json) }.getOrNull() ?: return
                runOnUiThread { startEntry(o) }
            }

            /** TV: the page stopped typing by itself (Back reached it, or it changed page). */
            @JavascriptInterface
            fun endText() {
                runOnUiThread { endEntry(false, tell = false) }
            }

            /** A download starts: its progress is shown as a notification (Android 13+ asks for that once). */
            @JavascriptInterface
            fun askNotifications() {
                if (android.os.Build.VERSION.SDK_INT >= 33) runOnUiThread { notifications.launch(android.Manifest.permission.POST_NOTIFICATIONS) }
            }

            /** The new version watchtracker.app_update downloaded and checked: Android asks, installs and offers Open. */
            @JavascriptInterface
            fun installUpdate() {
                val apk = java.io.File(filesDir, "wt/cache/update/WatchTracker.apk")
                if (!apk.isFile) return
                runOnUiThread {
                    val uri = androidx.core.content.FileProvider.getUriForFile(this@MainActivity, "$packageName.update", apk)
                    runCatching {
                        startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
                    }.onFailure { Log.e(TAG, "no installer", it) }
                }
            }

            /** The page's session is gone (the app's server was restarted): sign in again, as at start. */
            @JavascriptInterface
            fun signInAgain() {
                runOnUiThread { relogin("page: no session") }
            }

            @JavascriptInterface
            fun scanCode() {
                runOnUiThread {
                    scan.launch(ScanOptions().setDesiredBarcodeFormats(ScanOptions.QR_CODE).setBeepEnabled(false)
                        .setOrientationLocked(false).setPrompt("Scan the code shown in Settings on your computer"))
                }
            }
        }, "WTNative")
        if (App.webUpdated) { w.clearCache(true); App.webUpdated = false }
        w.setBackgroundColor(Color.parseColor("#0B0B0C"))
        w.isFocusable = true
        w.isFocusableInTouchMode = true
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(v: WebView, req: WebResourceRequest): Boolean {
                val h = req.url.host
                if (h == "127.0.0.1" || h == "localhost") return false
                if (!req.isForMainFrame && h == "www.youtube-nocookie.com") return false      // trailers
                // Never navigate away from the local site; a phone opens outside links in its browser.
                if (!isTv && req.isForMainFrame && req.hasGesture() && req.url.scheme in setOf("http", "https"))
                    runCatching { startActivity(Intent(Intent.ACTION_VIEW, req.url)) }
                return true
            }

            override fun onPageFinished(v: WebView, url: String?) {
                // Also called for the page's own address changes (search as you type rewrites it): focus is taken only
                // when the page first shows, or typing would lose its field and the page its focused control.
                val first = v.visibility != View.VISIBLE
                splash.visibility = View.GONE
                v.visibility = View.VISIBLE
                if (first) v.requestFocus()
                if (url != null && !url.contains("/launch")) reloginCount = 0
            }

            override fun onReceivedError(v: WebView, req: WebResourceRequest, err: WebResourceError) {
                if (req.isForMainFrame) relogin("load error ${err.errorCode} ${err.description}")
            }

            override fun onReceivedHttpError(v: WebView, req: WebResourceRequest, resp: WebResourceResponse) {
                if (req.isForMainFrame && (resp.statusCode == 401 || resp.statusCode == 403)) relogin("HTTP ${resp.statusCode}")
            }

            override fun onRenderProcessGone(v: WebView, d: RenderProcessGoneDetail): Boolean {
                Log.e(TAG, "WebView render process gone (crash=${d.didCrash()})")
                if (web === v) {
                    root.removeView(v); v.destroy(); web = null
                    relogin("renderer gone")
                }
                return true
            }
        }
        w.webChromeClient = object : WebChromeClient() {
            override fun onShowCustomView(v: View, cb: CustomViewCallback) {       // a trailer's own full-screen button
                if (full != null) { cb.onCustomViewHidden(); return }
                full = v; fullDone = cb
                v.setBackgroundColor(Color.BLACK)
                (window.decorView as ViewGroup).addView(v, ViewGroup.LayoutParams(-1, -1))
                if (!isTv) {
                    requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                    WindowInsetsControllerCompat(window, v).apply {
                        systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                        hide(WindowInsetsCompat.Type.systemBars())
                    }
                }
            }

            override fun onHideCustomView() = leaveFull()

            override fun onConsoleMessage(m: ConsoleMessage): Boolean {
                if (BuildConfig.DEBUG) Log.d("WT-Web", "${m.message()} [${m.sourceId()}:${m.lineNumber()}]")
                return true
            }
        }
        w.visibility = View.GONE
        root.addView(w, 0, ViewGroup.LayoutParams(-1, -1))
        web = w
        return w
    }

    private fun leaveFull() {
        val v = full ?: return
        full = null
        (v.parent as? ViewGroup)?.removeView(v)
        fullDone?.onCustomViewHidden(); fullDone = null
        if (!isTv) {
            requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            WindowInsetsControllerCompat(window, root).show(WindowInsetsCompat.Type.systemBars())
        }
    }

    private fun relogin(why: String) {
        Log.w(TAG, "session lost: $why")
        if (++reloginCount > 3) {
            showError("Matinee is taking longer than usual. Please try again.")
            return
        }
        signIn()
    }

    private fun loadSite(url: String) {
        val w = ensureWeb()
        w.loadUrl(url)
        w.clearHistory()
        w.requestFocus()
    }

    // ---------------------------------------------------------------- keys / back
    override fun dispatchKeyEvent(e: KeyEvent): Boolean {
        if (BuildConfig.DEBUG && e.action == KeyEvent.ACTION_DOWN)
            Log.d(TAG, "key ${KeyEvent.keyCodeToString(e.keyCode)} focus=${currentFocus?.javaClass?.simpleName}")
        return super.dispatchKeyEvent(e)
    }

    /** Back goes to the page first: Android never gives it the key, so an open menu, dialog or trailer would otherwise be
     *  skipped and the page under it left. The page answers true when it used Back (nav.ts `wtBack`). */
    private fun onBack() {
        if (full != null) { leaveFull(); return }
        if (entry?.visibility == View.VISIBLE) { endEntry(false); return }
        val w = web
        if (w == null || w.visibility != View.VISIBLE) { backInApp(); return }
        // true: the page used it; "exit": the top of the app (Home), where the TV asks before closing; false: back a page.
        w.evaluateJavascript("(function(){try{return window.wtBack?window.wtBack():false}catch(e){return false}})()") { r ->
            when (r) {
                "true" -> {}
                "\"exit\"" -> if (isTv) askExit() else moveTaskToBack(true)
                else -> backInApp()
            }
        }
    }

    private fun backInApp() {
        val w = web
        if (w != null && w.visibility == View.VISIBLE && w.canGoBack()) {
            w.goBack()
            return
        }
        if (!isTv) { moveTaskToBack(true); return }          // as every phone app: Back at the top leaves it
        askExit()
    }

    private fun askExit() {
        AlertDialog.Builder(this)
            .setTitle("Exit Matinee?")
            .setPositiveButton("Exit") { _, _ -> finishAndRemoveTask() }
            .setNegativeButton("Stay", null)
            .show()
            .getButton(AlertDialog.BUTTON_NEGATIVE)?.requestFocus()
    }

    override fun onResume() {
        super.onResume()
        web?.onResume()
        web?.requestFocus()
        // Back from the player (or Home): the page restores focus and re-fetches progress (web\src\tv\nav.ts).
        web?.evaluateJavascript("window.dispatchEvent(new Event('wt-resume'))", null)
    }

    override fun onStop() {
        super.onStop()
        SyncWorker.schedule(this)                            // leaving: publish what was watched, even if Android ends the app
    }

    override fun onPause() {
        endEntry(false)
        web?.onPause()
        super.onPause()
    }

    // ---------------------------------------------------------------- typing for the page (TV)
    // The WebView opened the keyboard whenever one of its fields got focus and closed it at its own moments, and the page
    // could only guess which (the old glitches: a keyboard popping up while passing a field, staying up after a search,
    // OK needing two presses). On the TV the page's fields are read-only and the app types for them instead: its own
    // field sits exactly over the page's, the keyboard belongs to it, every change goes to the page at once, and typing
    // ends in one place (Enter, Back, or the keyboard closing), which the page is told about.

    /** Back reaches the app before the keyboard, so the first Back ends typing instead of only closing the keyboard. */
    inner class EntryField : EditText(this@MainActivity) {
        var quiet = false
        override fun onKeyPreIme(keyCode: Int, event: KeyEvent): Boolean {
            if (keyCode == KeyEvent.KEYCODE_BACK) {
                if (event.action == KeyEvent.ACTION_UP) endEntry(false)
                return true
            }
            return super.onKeyPreIme(keyCode, event)
        }
    }

    private fun js(code: String) = web?.evaluateJavascript(code, null)

    private fun startEntry(o: JSONObject) {
        val w = web ?: return
        val f = entry ?: EntryField().also { f ->
            f.background = null
            f.isSingleLine = true
            f.setTextColor(Color.parseColor("#F5F3EF"))
            f.setHintTextColor(Color.parseColor("#6E6C68"))
            f.highlightColor = Color.parseColor("#55F5F3EF")
            f.addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: Editable?) {
                    if (!f.quiet && f.visibility == View.VISIBLE) js("window.wtEntry&&wtEntry.input(${JSONObject.quote(s.toString())})")
                }
            })
            f.setOnEditorActionListener { _, _, _ -> endEntry(true); true }
            f.setOnFocusChangeListener { _, has -> if (!has) endEntry(false) }
            f.visibility = View.GONE
            root.addView(f)
            entry = f
        }
        // Page CSS px -> screen px: the WebView fills the screen, the page is `vw` CSS px wide.
        val k = w.width / o.optDouble("vw", 960.0).coerceAtLeast(1.0)
        val px = { v: Double -> (v * k).toInt() }
        f.layoutParams = FrameLayout.LayoutParams(px(o.optDouble("w")).coerceAtLeast(dp(80)), px(o.optDouble("h")).coerceAtLeast(dp(24))).apply {
            leftMargin = px(o.optDouble("x")); topMargin = px(o.optDouble("y"))
        }
        f.setTextSize(TypedValue.COMPLEX_UNIT_PX, (o.optDouble("font", 18.0) * k).toFloat())
        f.typeface = Typeface.create(if (o.optInt("weight", 400) >= 600) "sans-serif-medium" else "sans-serif", Typeface.NORMAL)
        f.setPadding(px(o.optDouble("pad")), 0, px(o.optDouble("pad")), 0)
        f.gravity = Gravity.CENTER_VERTICAL or Gravity.START
        f.hint = o.optString("hint")
        f.inputType = when (o.optString("kind")) {
            "number" -> InputType.TYPE_CLASS_NUMBER
            "password" -> InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            "url" -> InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            "email" -> InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS
            else -> InputType.TYPE_CLASS_TEXT
        }
        f.imeOptions = (when (o.optString("action")) {
            "search" -> EditorInfo.IME_ACTION_SEARCH
            "go" -> EditorInfo.IME_ACTION_GO
            "next" -> EditorInfo.IME_ACTION_NEXT
            else -> EditorInfo.IME_ACTION_DONE
        }) or EditorInfo.IME_FLAG_NO_EXTRACT_UI or EditorInfo.IME_FLAG_NO_FULLSCREEN
        f.quiet = true
        f.setText(o.optString("value"))
        f.setSelection(f.text.length)
        f.quiet = false
        f.visibility = View.VISIBLE
        f.bringToFront()
        f.requestFocus()
        (getSystemService(INPUT_METHOD_SERVICE) as InputMethodManager).showSoftInput(f, InputMethodManager.SHOW_IMPLICIT)
    }

    /** Typing ends: the keyboard closes, the page gets its focus back and is told (unless it asked for the end itself). */
    private fun endEntry(submit: Boolean, tell: Boolean = true) {
        val f = entry ?: return
        if (f.visibility != View.VISIBLE) return
        val text = f.text.toString()
        f.visibility = View.GONE                                 // first: the focus change below must not end it twice
        (getSystemService(INPUT_METHOD_SERVICE) as InputMethodManager).hideSoftInputFromWindow(f.windowToken, 0)
        web?.requestFocus()
        if (tell) js("window.wtEntry&&wtEntry.done(${JSONObject.quote(text)}, $submit)")
    }

    companion object { const val TAG = "WT-Main" }
}
