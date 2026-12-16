package com.watchtracker.tv

import android.annotation.SuppressLint
import android.net.Uri
import android.os.Bundle
import android.webkit.CookieManager
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import java.io.File

/**
 * Signing a spare YouTube account in on the phone, for age-restricted videos: Google's own page in a WebView. YouTube's
 * sign-in is written to the file Python named (empty when the viewer gave up) and then removed from the WebView, so it
 * is held in one place only.
 */
class SignInActivity : AppCompatActivity() {
    private lateinit var web: WebView
    private var out: File? = null
    private var written = false

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        out = intent.getStringExtra(EXTRA_OUT)?.let { File(it) }
        forget()                                   // a sign-in starts signed out
        web = WebView(this)
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView, url: String) {
                val host = Uri.parse(url).host ?: return
                if (host == "youtube.com" || host.endsWith(".youtube.com")) take()
            }
        }
        val root = FrameLayout(this)
        root.addView(web)
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val b = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.ime())
            v.setPadding(b.left, b.top, b.right, b.bottom)
            insets
        }
        setContentView(root)
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) web.goBack() else finish()
            }
        })
        web.loadUrl(SIGN_IN_URL)
    }

    /** The page reached YouTube: if it is signed in now, keep that and close. */
    private fun take() {
        val cookies = CookieManager.getInstance().getCookie(YOUTUBE) ?: return
        val pairs = cookies.split(";").mapNotNull {
            val name = it.substringBefore("=").trim()
            if (name.isEmpty() || !it.contains("=")) null else name to it.substringAfter("=").trim()
        }
        if (pairs.none { it.first == "LOGIN_INFO" }) return
        val until = System.currentTimeMillis() / 1000 + 365 * 24 * 3600
        write(pairs.joinToString("\n") { (n, v) -> ".youtube.com\tTRUE\t/\tTRUE\t$until\t$n\t$v" })
        finish()
    }

    private fun write(text: String) {
        val f = out ?: return
        if (written) return
        written = true
        f.parentFile?.mkdirs()
        val tmp = File(f.path + ".tmp")
        tmp.writeText(text)
        tmp.renameTo(f)
    }

    private fun forget() {
        val jar = CookieManager.getInstance()
        for ((url, domain) in listOf(YOUTUBE to ".youtube.com", "https://accounts.google.com" to ".google.com")) {
            for (cookie in (jar.getCookie(url) ?: continue).split(";")) {
                val gone = "${cookie.substringBefore("=").trim()}=; Max-Age=0; Path=/; Secure"
                jar.setCookie(url, gone)                              // the host's own
                jar.setCookie(url, "$gone; Domain=$domain")           // the whole site's
            }
        }
        jar.flush()
    }

    override fun onDestroy() {
        if (isFinishing) {
            write("")
            forget()
        }
        web.destroy()
        super.onDestroy()
    }

    companion object {
        const val EXTRA_OUT = "out"
        private const val YOUTUBE = "https://www.youtube.com"
        private const val SIGN_IN_URL = "https://accounts.google.com/ServiceLogin?service=youtube" +
            "&continue=https%3A%2F%2Fm.youtube.com%2F"
    }
}
