package com.watchtracker.tv

import android.content.Intent
import android.util.Log
import com.chaquo.python.Python
import org.json.JSONObject
import java.util.concurrent.Executors

/** Python -> Kotlin player commands (contract C1). Called from Python via `jclass`. */
object PlayerBridge {
    private const val TAG = "WT-Player"

    @JvmStatic
    fun open(json: String) {
        val req = JSONObject(json)
        Log.i(TAG, "open item=${req.optString("item_id")} start=${req.optDouble("start_s", 0.0).toInt()}s url=${req.optString("url").take(120)}")
        val a = PlayerActivity.current
        if (a != null) {
            a.runOnUiThread { a.replace(json) }
            return
        }
        val app = App.instance
        app.startActivity(
            Intent(app, PlayerActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(PlayerActivity.EXTRA_REQ, json)
        )
    }

    /** YouTube's sign-in page; what it gives is written to `out` (SignInActivity). */
    @JvmStatic
    fun signIn(out: String) {
        val app = App.instance
        app.startActivity(
            Intent(app, SignInActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(SignInActivity.EXTRA_OUT, out)
        )
    }

    @JvmStatic
    fun seek(itemId: String, seconds: Double) {
        PlayerActivity.current?.let { a -> a.runOnUiThread { a.seekTo(itemId, seconds) } }
    }

    @JvmStatic
    fun stop(itemId: String) {
        PlayerActivity.current?.let { a -> a.runOnUiThread { a.stopItem(itemId) } }
    }

    /** Whether the screen still holds this item (Python's host.reap: a screen that went away must not stay "Now playing"). */
    @JvmStatic
    fun isOpen(itemId: String): Boolean = PlayerActivity.current?.holds(itemId) == true

    /** Another episode follows this item: show Next and the "Up next" card. */
    @JvmStatic
    fun offerNext(itemId: String, label: String) {
        PlayerActivity.current?.let { a -> a.runOnUiThread { a.offerNext(itemId, label) } }
    }

    /** The answer to a "relink" event: {item_id, url, headers} or {item_id, failed: true}. */
    @JvmStatic
    fun relink(json: String) {
        val r = JSONObject(json)
        PlayerActivity.current?.let { a -> a.runOnUiThread { a.relinked(r) } }
    }

    /** What is being downloaded: [{title, done, size, note}]. */
    @JvmStatic
    fun downloads(json: String) = DownloadService.update(org.json.JSONArray(json))
}

/** Kotlin -> Python events. One thread so ordering is kept and the UI thread never waits for Python. */
object PyEvents {
    private const val TAG = "WT-Player"
    private val executor = Executors.newSingleThreadExecutor { r -> Thread(r, "wt-events").apply { isDaemon = true } }
    @Volatile private var missingLogged = false

    fun emit(ev: JSONObject) {
        val s = ev.toString()
        if (BuildConfig.DEBUG && ev.optString("ev") != "tick") Log.d(TAG, "event $s")
        executor.execute {
            try {
                if (!Python.isStarted()) return@execute
                Python.getInstance().getModule("watchweb.tvplayer").callAttr("on_player_event", s)
            } catch (t: Throwable) {
                if (!missingLogged) {
                    missingLogged = true
                    Log.w(TAG, "event delivery to Python failed (further failures not logged): $t")
                }
            }
        }
    }
}
