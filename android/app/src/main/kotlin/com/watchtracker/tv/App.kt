package com.watchtracker.tv

import android.app.Application
import android.app.UiModeManager
import android.content.Context
import android.content.res.Configuration
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.os.SystemClock
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.io.File
import java.io.PrintWriter
import java.io.StringWriter
import java.util.concurrent.CopyOnWriteArrayList

/** Starts Chaquopy + the embedded backend (watchweb.android_host.start) on a background thread. */
class App : Application() {

    sealed class State {
        object Starting : State()
        data class Ready(val port: Int, val secret: String, val root: String?) : State()
        /** Debug builds only: android_host is missing, Python itself works (shows sys.version on the splash). */
        data class Diag(val text: String) : State()
        data class Failed(val text: String) : State()
    }

    @Volatile
    var state: State = State.Starting
        private set

    private val listeners = CopyOnWriteArrayList<(State) -> Unit>()
    private val main = Handler(Looper.getMainLooper())
    private var starting = false

    /** A television (D-pad, 10-foot layout) or a phone / tablet (touch). One app, decided once per process. */
    val isTv: Boolean by lazy {
        (getSystemService(Context.UI_MODE_SERVICE) as UiModeManager).currentModeType == Configuration.UI_MODE_TYPE_TELEVISION ||
            packageManager.hasSystemFeature("android.software.leanback")
    }

    /** ms since the process was forked (Application.onCreate is late in that), for the report. */
    @Volatile var timingText: String = ""
        private set

    override fun onCreate() {
        super.onCreate()
        instance = this
        bootElapsed = SystemClock.elapsedRealtime()
        Log.i(TAG, "Application.onCreate; ${bootElapsed - Process.getStartElapsedRealtime()} ms after process start")
        startBackend()
    }

    fun addListener(l: (State) -> Unit) {
        listeners.add(l)
        l(state)
    }

    fun removeListener(l: (State) -> Unit) {
        listeners.remove(l)
    }

    private fun publish(s: State) {
        state = s
        main.post { listeners.forEach { it(s) } }
    }

    fun retry() {
        if (state is State.Failed) startBackend()
    }

    @Synchronized
    private fun startBackend() {
        if (starting) return
        starting = true
        publish(State.Starting)
        Thread({ boot() }, "wt-boot").start()
    }

    private fun boot() {
        try {
            val t0 = SystemClock.elapsedRealtime()
            prepareFiles()
            val t1 = SystemClock.elapsedRealtime()
            if (!Python.isStarted()) Python.start(AndroidPlatform(this))
            val py = Python.getInstance()
            val t2 = SystemClock.elapsedRealtime()
            Log.i(TAG, "files ${t1 - t0} ms, Python.start ${t2 - t1} ms")

            val info = try {
                getExternalFilesDir(null)       // exists before a computer leaves a sign-in there (Send-SignInToPhone.ps1)
                py.getModule("watchweb.android_host")
                    .callAttr("start", filesDir.path, applicationInfo.nativeLibraryDir, BuildConfig.VERSION_NAME,
                        if (isTv) "android-tv" else "android-phone", "${Build.MANUFACTURER} ${Build.MODEL}".trim(), BuildConfig.VERSION_CODE)
                    .toString()
            } catch (e: com.chaquo.python.PyException) {
                if (BuildConfig.DEBUG && (e.message ?: "").contains("No module named")) {
                    val d = py.getModule("wt_diag")
                        .callAttr("start", filesDir.path, applicationInfo.nativeLibraryDir, BuildConfig.VERSION_NAME)
                        .toString()
                    val t3 = SystemClock.elapsedRealtime()
                    val j = JSONObject(d)
                    timingText = "Application.onCreate -> Python ready: ${t2 - bootElapsed} ms (files ${t1 - t0}, " +
                        "Python.start ${t2 - t1}); process start -> ready: ${t3 - Process.getStartElapsedRealtime()} ms"
                    Log.i(TAG, timingText)
                    publish(State.Diag(
                        "watchweb.android_host not in this build (debug stub)\n\n" +
                            "Python: ${j.getString("python")}\nmachine: ${j.getString("machine")}\n" +
                            "bridge present: ${j.getBoolean("bridge_exists")}\n\n$timingText"))
                    return
                }
                throw e
            }
            val t3 = SystemClock.elapsedRealtime()
            val j = JSONObject(info)
            timingText = "Application.onCreate -> server ready: ${t3 - bootElapsed} ms (files ${t1 - t0}, " +
                "Python.start ${t2 - t1}, android_host.start ${t3 - t2}); process start -> ready: " +
                "${t3 - Process.getStartElapsedRealtime()} ms"
            Log.i(TAG, timingText)
            publish(State.Ready(j.getInt("port"), j.getString("launcher_secret"), j.optString("root")))
            if (BuildConfig.DEBUG) runCatching {
                Log.i(TAG, "selftest " + py.getModule("wt_diag").callAttr("selftest").toString())
            }.onFailure { Log.w(TAG, "selftest failed: $it") }
        } catch (t: Throwable) {
            val sw = StringWriter()
            t.printStackTrace(PrintWriter(sw))
            Log.e(TAG, "backend start failed", t)
            publish(State.Failed(sw.toString()))
        } finally {
            synchronized(this) { starting = false }
        }
    }

    // ---------------------------------------------------------------- assets -> filesDir/wt
    private fun prepareFiles() {
        val wt = File(filesDir, "wt").apply { mkdirs() }
        val pi = packageManager.getPackageInfo(packageName, 0)
        @Suppress("DEPRECATION")
        val stamp = "${pi.longVersionCode}:${pi.lastUpdateTime}"
        val stampFile = File(wt, ".assets-stamp")
        val dist = File(wt, "web/dist")
        val old = runCatching { stampFile.readText() }.getOrNull()
        if (old != stamp || !dist.isDirectory) {
            dist.deleteRecursively()
            if (assets.list("wt/web")?.contains("dist") == true) copyTree("wt/web/dist", dist, true)
            webUpdated = true   // MainActivity clears the WebView's HTTP cache once: no stale index.html after an update
            // programs the app brings (yt-dlp's archive: watchtracker.ytdlp.baseline); newer ones it fetches live elsewhere
            if (assets.list("wt")?.contains("vendor") == true) {
                File(wt, "vendor").deleteRecursively()
                copyTree("wt/vendor", File(wt, "vendor"), true)
            }
        }
        if (assets.list("wt")?.contains("config") == true) copyTree("wt/config", File(wt, "config"), false)
        stampFile.writeText(stamp)
    }

    private fun copyTree(assetPath: String, dest: File, overwrite: Boolean) {
        val children = assets.list(assetPath) ?: emptyArray()
        if (children.isEmpty()) {
            if (dest.exists() && !overwrite) return
            dest.parentFile?.mkdirs()
            assets.open(assetPath).use { i -> dest.outputStream().use { o -> i.copyTo(o, 64 * 1024) } }
        } else {
            dest.mkdirs()
            for (c in children) copyTree("$assetPath/$c", File(dest, c), overwrite)
        }
    }

    companion object {
        const val TAG = "WT-App"
        lateinit var instance: App
            private set
        @Volatile var bootElapsed = 0L
            private set
        /** The website files were (re)copied by this process start: the WebView's cache may hold old ones. */
        @Volatile var webUpdated = false
    }
}
