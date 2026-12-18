package com.watchtracker.tv

import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.TransferListener

/**
 * What the connection carries while a video loads, for the server to choose versions that stream here (a 56 Mbit/s
 * 4K remux stalled after 11 s on a 12 Mbit/s home line, 2026-12-18).
 *
 * A progressive stream keeps its connection open while the player's buffer is full and nothing arrives, so the time a
 * transfer is open says nothing; only the time between reads that follow each other closely counts (a pause longer
 * than [GAP_NS] is the buffer being full, not the line being slow).
 */
object LineMeter : TransferListener {
    private const val GAP_NS = 400_000_000L
    private var bytes = 0L
    private var activeNs = 0L
    private var lastNs = 0L

    @Synchronized fun reset() { bytes = 0; activeNs = 0; lastNs = 0 }

    /** Bits per second over the reading measured so far; null until there is enough to say. */
    @Synchronized fun bps(): Long? =
        if (activeNs < 4_000_000_000L || bytes < 4_000_000L) null else bytes * 8 * 1_000_000_000L / activeNs

    override fun onTransferInitializing(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {}
    override fun onTransferStart(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {}

    @Synchronized
    override fun onBytesTransferred(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean, bytesTransferred: Int) {
        if (!isNetwork) return
        val now = System.nanoTime()
        if (lastNs != 0L && now - lastNs < GAP_NS) { activeNs += now - lastNs; bytes += bytesTransferred }
        lastNs = now
    }

    override fun onTransferEnd(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {}
}
