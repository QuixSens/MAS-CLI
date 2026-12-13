package com.watchtracker.tv

import android.content.Context
import android.os.SystemClock
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import com.chaquo.python.Python
import java.util.concurrent.TimeUnit

/**
 * Publishes the watch history after the app was left. While the app is open the tracker syncs by itself
 * (watchtracker.sync.loop), but Android freezes or ends a phone app soon after it leaves the screen. This runs once
 * there is a network, also when the process had to be started again for it (App starts the tracker).
 */
class SyncWorker(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
    override fun doWork(): Result {
        val end = SystemClock.elapsedRealtime() + 60_000
        while (App.instance.state !is App.State.Ready) {
            if (isStopped || App.instance.state is App.State.Failed || SystemClock.elapsedRealtime() > end) return Result.failure()
            Thread.sleep(250)
        }
        val ok = Python.getInstance().getModule("watchweb.android_host").callAttr("sync_now").toBoolean()
        return if (ok) Result.success() else if (runAttemptCount < 8) Result.retry() else Result.failure()
    }

    companion object {
        fun schedule(ctx: Context) {
            WorkManager.getInstance(ctx).enqueueUniqueWork("history-sync", ExistingWorkPolicy.REPLACE,
                OneTimeWorkRequestBuilder<SyncWorker>()
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                    .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
                    .apply { if (android.os.Build.VERSION.SDK_INT >= 31) setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST) }
                    .build())
        }
    }
}
