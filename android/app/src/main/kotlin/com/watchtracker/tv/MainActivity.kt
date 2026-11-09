package com.watchtracker.tv

import android.annotation.SuppressLint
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
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

class MainActivity : AppCompatActivity() {

    private lateinit var root: FrameLayout
    private lateinit var splash: LinearLayout
    private lateinit var splashText: TextView
    private lateinit var errorView: LinearLayout
    private lateinit var errorText: TextView
    private lateinit var retry: Button
    private var web: WebView? = null
    private var ready: App.State.Ready? = null
    private var signingIn = false
    private var reloginCount = 0
    private val listener: (App.State) -> Unit = { onState(it) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_FULLSCREEN or
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
        buildViews()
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
        root = FrameLayout(this).apply { setBackgroundColor(Color.parseColor("#101418")) }

        splash = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(48), dp(24), dp(48), dp(24))
        }
        splash.addView(TextView(this).apply {
            text = "Watch Tracker"; setTextColor(Color.WHITE); setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(26f))
            typeface = Typeface.DEFAULT_BOLD; gravity = Gravity.CENTER
        })
        splash.addView(ProgressBar(this).apply { isIndeterminate = true })
        splashText = TextView(this).apply {
            text = "Starting..."; setTextColor(Color.LTGRAY); setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(14f))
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
            text = "Watch Tracker could not start"; setTextColor(Color.parseColor("#ff8a80"))
            setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(20f)); typeface = Typeface.DEFAULT_BOLD
        })
        errorText = TextView(this).apply {
            setTextColor(Color.WHITE); setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(9f)); typeface = Typeface.MONOSPACE
        }
        errorView.addView(ScrollView(this).apply { addView(errorText) },
            LinearLayout.LayoutParams(-1, 0, 1f))
        retry = Button(this).apply {
            text = "Retry"; setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(16f)); isFocusable = true
            setOnClickListener { reloginCount = 0; showSplash("Starting..."); App.instance.retry(); signIn() }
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
            is App.State.Starting -> showSplash("Starting...")
            is App.State.Failed -> showError(s.text)
            is App.State.Diag -> { showSplash(s.text); splashText.setTextSize(TypedValue.COMPLEX_UNIT_PX, sp(12f)) }
            is App.State.Ready -> { ready = s; if (web == null) signIn() }
        }
    }

    // ---------------------------------------------------------------- sign-in (same flow as the desktop launcher)
    private fun signIn() {
        val r = ready ?: return
        if (signingIn) return
        signingIn = true
        showSplash("Opening the library...")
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
                runOnUiThread { signingIn = false; showError("Sign-in to the local server failed:\n\n$t") }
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
            mediaPlaybackRequiresUserGesture = false
            userAgentString = userAgentString + " WatchTrackerTV/" + BuildConfig.VERSION_NAME
            allowFileAccess = false
            allowContentAccess = false
        }
        // One native call for the page: close the on-screen keyboard after a search is submitted (a field
        // turning read-only does not close it on Android TV). Nothing else is exposed; the WebView only ever
        // loads the local site (shouldOverrideUrlLoading below).
        w.addJavascriptInterface(object {
            @JavascriptInterface
            fun hideKeyboard() {
                runOnUiThread {
                    (getSystemService(INPUT_METHOD_SERVICE) as InputMethodManager).hideSoftInputFromWindow(w.windowToken, 0)
                }
            }
        }, "WTNative")
        if (App.webUpdated) { w.clearCache(true); App.webUpdated = false }
        w.setBackgroundColor(Color.parseColor("#101418"))
        w.isFocusable = true
        w.isFocusableInTouchMode = true
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(v: WebView, req: WebResourceRequest): Boolean {
                val h = req.url.host
                return !(h == "127.0.0.1" || h == "localhost")      // never navigate away from the local site
            }

            override fun onPageFinished(v: WebView, url: String?) {
                splash.visibility = View.GONE
                v.visibility = View.VISIBLE
                v.requestFocus()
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

    private fun relogin(why: String) {
        Log.w(TAG, "session lost: $why")
        if (++reloginCount > 3) {
            showError("The local server is not answering ($why).")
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

    private fun onBack() {
        val w = web
        if (w != null && w.visibility == View.VISIBLE && w.canGoBack()) {
            w.goBack()
            return
        }
        AlertDialog.Builder(this)
            .setTitle("Exit Watch Tracker?")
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

    override fun onPause() {
        web?.onPause()
        super.onPause()
    }

    companion object { const val TAG = "WT-Main" }
}
