package com.watchtracker.tv

import android.net.Uri
import android.util.Log
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.TransferListener

/**
 * Makes Matroska files seekable whose index ("Cues") is only listed in a second SeekHead at the end of the file.
 *
 * Tools that retag a file (mkvpropedit; most hub-site releases) leave a first SeekHead that says nothing but "there
 * is another SeekHead over there". mpv follows it. ExoPlayer reads the first one only, takes the file for
 * unseekable and silently starts at 0:00 whatever position it was given. Here that one entry is rewritten, while the
 * start of the file is read, to name the Cues directly: same entry, same length, so nothing in the file moves.
 */
class MkvIndexDataSource(private val up: DataSource, private val side: DataSource) : DataSource {
    class Factory(private val f: DataSource.Factory) : DataSource.Factory {
        override fun createDataSource() = MkvIndexDataSource(f.createDataSource(), f.createDataSource())
    }

    private var head = ByteArray(0)
    private var served = 0

    override fun open(spec: DataSpec): Long {
        head = ByteArray(0); served = 0
        val len = up.open(spec)
        if (spec.position == 0L && (spec.length < 0 || spec.length >= HEAD)) {
            head = fill(up)
            try {
                patch(head) { at -> side.open(DataSpec.Builder().setUri(spec.uri).setHttpRequestHeaders(spec.httpRequestHeaders).setPosition(at).build()); try { fill(side) } finally { side.close() } }
            } catch (e: java.io.IOException) {
                Log.w("WT-Player", "second index not read: $e")        // plays, only not from the middle
            }
        }
        return len
    }

    private fun fill(s: DataSource): ByteArray {
        val b = ByteArray(HEAD); var n = 0
        while (n < HEAD) { val r = s.read(b, n, HEAD - n); if (r < 0) break; n += r }
        return b.copyOf(n)
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (served < head.size && length > 0) {
            val n = minOf(length, head.size - served)
            System.arraycopy(head, served, buffer, offset, n)
            served += n
            return n
        }
        return up.read(buffer, offset, length)
    }

    override fun addTransferListener(l: TransferListener) = up.addTransferListener(l)
    override fun getUri(): Uri? = up.uri
    override fun getResponseHeaders(): Map<String, List<String>> = up.responseHeaders
    override fun close() = up.close()

    companion object {
        private const val HEAD = 4096
        private const val EBML = 0x1A45DFA3L
        private const val SEGMENT = 0x18538067L
        private const val SEEK_HEAD = 0x114D9B74L
        private const val SEEK = 0x4DBBL
        private const val SEEK_ID = 0x53ABL
        private const val SEEK_POS = 0x53ACL
        private const val CUES = 0x1C53BB6BL

        /** An element: its id, where its content starts and ends (clipped to the buffer). */
        private class El(val id: Long, val from: Int, val to: Int)

        private fun element(b: ByteArray, at: Int, end: Int): El? {
            if (at >= end) return null
            val idLen = Integer.numberOfLeadingZeros(b[at].toInt() and 0xFF) - 23
            if (idLen > 4 || at + idLen >= end) return null
            var id = 0L
            for (i in 0 until idLen) id = (id shl 8) or (b[at + i].toLong() and 0xFF)
            val s = at + idLen
            val n = Integer.numberOfLeadingZeros(b[s].toInt() and 0xFF) - 23
            if (n > 8 || s + n > end) return null
            var size = (b[s].toLong() and 0xFF) and ((1L shl (8 - n)) - 1)
            var unknown = size == (1L shl (8 - n)) - 1
            for (i in 1 until n) { val v = b[s + i].toLong() and 0xFF; size = (size shl 8) or v; unknown = unknown && v == 0xFFL }
            val from = s + n
            return El(id, from, if (unknown || size > end - from) end else from + size.toInt())
        }

        private fun number(b: ByteArray, e: El): Long { var v = 0L; for (i in e.from until e.to) v = (v shl 8) or (b[i].toLong() and 0xFF); return v }

        /** The entries of a SeekHead: (what, where its id is, where its position is). */
        private fun entries(b: ByteArray, sh: El): List<Triple<Long, El, El>> {
            val out = ArrayList<Triple<Long, El, El>>()
            var at = sh.from
            while (true) {
                val e = element(b, at, sh.to) ?: break
                if (e.id == SEEK) {
                    val a = element(b, e.from, e.to); val c = a?.let { element(b, it.to, e.to) }
                    if (a != null && c != null) {
                        if (a.id == SEEK_ID && c.id == SEEK_POS) out.add(Triple(number(b, a), a, c))
                        else if (a.id == SEEK_POS && c.id == SEEK_ID) out.add(Triple(number(b, c), c, a))
                    }
                }
                at = e.to
            }
            return out
        }

        /** Rewrites `b` (the first bytes of a file) when needed; `readAt` gives the bytes at a file position. */
        fun patch(b: ByteArray, readAt: (Long) -> ByteArray): Boolean {
            val ebml = element(b, 0, b.size) ?: return false
            if (ebml.id != EBML) return false
            val seg = element(b, ebml.to, b.size) ?: return false
            if (seg.id != SEGMENT) return false
            val sh = element(b, seg.from, b.size) ?: return false
            if (sh.id != SEEK_HEAD) return false
            val first = entries(b, sh)
            if (first.any { it.first == CUES }) return false
            val (_, idAt, posAt) = first.firstOrNull { it.first == SEEK_HEAD } ?: return false
            val tail = readAt(seg.from + number(b, posAt))
            val sh2 = element(tail, 0, tail.size) ?: return false
            if (sh2.id != SEEK_HEAD) return false
            val cues = entries(tail, sh2).firstOrNull { it.first == CUES } ?: return false
            var pos = number(tail, cues.third)
            val n = posAt.to - posAt.from
            if (idAt.to - idAt.from != 4 || (n < 8 && pos ushr (8 * n) != 0L)) return false
            for (i in 3 downTo 0) b[idAt.from + i] = (CUES shr (8 * (3 - i))).toByte()
            for (i in n - 1 downTo 0) { b[posAt.from + i] = pos.toByte(); pos = pos ushr 8 }
            Log.i("WT-Player", "index found through the second SeekHead")
            return true
        }
    }
}
