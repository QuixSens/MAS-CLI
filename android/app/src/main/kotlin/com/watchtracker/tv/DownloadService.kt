package com.watchtracker.tv

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject

/**
 * Keeps the app alive while Python downloads films (watchweb/downloads.py does the work) and shows how far they are.
 * Python says what is running through PlayerBridge.downloads: the service starts with the first and ends after the last.
 */
class DownloadService : Service() {
    private var wake: PowerManager.WakeLock? = null
    private var wifi: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        running = this
        val type = if (Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC else 0
        try {
            ServiceCompat.startForeground(this, ID, notification(this, latest), type)
        } catch (e: Exception) {                 // Android's daily limit for this kind of service is used up
            Log.w(TAG, "cannot stay in the foreground: $e")
            stopSelf(); return START_NOT_STICKY
        }
        if (latest.length() == 0) { stopSelf(); return START_NOT_STICKY }
        if (wake == null) {
            wake = (getSystemService(POWER_SERVICE) as PowerManager).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "wt:download")
                .apply { acquire(6 * 60 * 60 * 1000L) }
            @Suppress("DEPRECATION")
            wifi = (applicationContext.getSystemService(WIFI_SERVICE) as? WifiManager)
                ?.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "wt:download")?.apply { acquire() }
        }
        return START_NOT_STICKY
    }

    /** Android 15+: six hours a day are used up. The downloads go on while the app is open and at its next start. */
    override fun onTimeout(startId: Int, fgsType: Int) { Log.w(TAG, "time limit"); stopSelf() }

    override fun onDestroy() {
        running = null
        runCatching { if (wake?.isHeld == true) wake?.release() }
        runCatching { if (wifi?.isHeld == true) wifi?.release() }
        super.onDestroy()
    }

    companion object {
        private const val TAG = "WT-Download"
        private const val ID = 7
        private const val CHANNEL = "downloads"
        @Volatile private var running: DownloadService? = null
        @Volatile private var latest = JSONArray()

        /** [{title, done, size, note}] of everything being downloaded now; empty: nothing is. */
        fun update(items: JSONArray) {
            val app = App.instance
            latest = items
            val s = running
            if (items.length() == 0) { s?.stopSelf(); return }
            if (s != null) { app.getSystemService(NotificationManager::class.java).notify(ID, notification(app, items)); return }
            // Refused while the app is in the background: asked again with the next progress report.
            runCatching { ContextCompat.startForegroundService(app, Intent(app, DownloadService::class.java)) }
                .onFailure { Log.i(TAG, "not started: $it") }
        }

        private fun notification(c: Context, items: JSONArray): Notification {
            if (Build.VERSION.SDK_INT >= 26) c.getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(CHANNEL, "Downloads", NotificationManager.IMPORTANCE_LOW))
            val all = (0 until items.length()).map { items.getJSONObject(it) }
            fun sum(key: String) = all.sumOf { it.optLong(key) }
            val size = sum("size"); val done = sum("done")
            val first = all.firstOrNull() ?: JSONObject()
            val gb = { b: Long -> if (b >= 1L shl 30) "%.1f GB".format(b / 1073741824.0) else "${b shr 20} MB" }
            return NotificationCompat.Builder(c, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle(if (all.size > 1) "Downloading ${all.size} videos" else first.optString("title").ifEmpty { "Downloading" })
                .setContentText(first.optString("note").replaceFirstChar { it.uppercase() }.ifEmpty { if (size > 0) "${gb(done)} of ${gb(size)}" else "Starting" })
                .setProgress(100, if (size > 0) (done * 100 / size).toInt() else 0, size == 0L)
                .setOngoing(true).setOnlyAlertOnce(true).setSilent(true)
                .setContentIntent(PendingIntent.getActivity(c, 0, Intent(c, MainActivity::class.java)
                    .setAction(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), PendingIntent.FLAG_IMMUTABLE))
                .build()
        }
    }
}
