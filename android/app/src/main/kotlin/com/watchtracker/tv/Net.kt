package com.watchtracker.tv

import android.util.Log
import okhttp3.Dns
import okhttp3.OkHttpClient
import org.json.JSONObject
import java.net.Inet4Address
import java.net.InetAddress
import java.net.URL
import java.net.UnknownHostException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import javax.net.ssl.HttpsURLConnection

/** The host sends files only from their start: what it serves can be played, not seeked or resumed. */
class NoRangesException : java.io.IOException("the host cannot seek in this file")

/**
 * The player's HTTP: one client for every film, so a seek goes out on a connection that is already open (a new TLS
 * connection costs three round trips on a mobile network), and names the ISP's DNS filters are asked from public
 * DNS, as the rest of the app does (watchtracker/dnsfallback.py, MovieBox-Tui src/net.rs).
 */
object Net {
    private const val TAG = "WT-Net"
    private val FILTER = setOf("13.127.247.216", "202.56.230.30", "49.44.79.236")       // hubdomains.FILTER_ADDRESSES
    private val DOH = listOf("https://1.1.1.1/dns-query?type=A&name=", "https://8.8.8.8/resolve?type=A&name=")
    private const val MAX_SKIP = 1L shl 20
    private const val KEEP_MS = 10 * 60_000L
    private val cache = ConcurrentHashMap<String, Pair<Long, List<InetAddress>>>()

    val client: OkHttpClient by lazy {
        OkHttpClient.Builder().dns(dns)
            .connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true).addInterceptor { chain ->
                // Some hosts (Google's download addresses behind the hub sites) ignore "Range" and send the whole file:
                // a seek would silently read a gigabyte to get there. Say so at once instead.
                val from = chain.request().header("Range")?.removePrefix("bytes=")?.substringBefore('-')?.toLongOrNull() ?: 0L
                val r = chain.proceed(chain.request())
                if (from > MAX_SKIP && r.code == 200) { r.close(); throw NoRangesException() }
                r
            }.build()
    }

    /** The network changed (Wi-Fi to mobile): the open connections belong to the old one and would only time out. */
    fun networkChanged() { Thread({ client.connectionPool.evictAll() }, "wt-net").start() }

    private val dns = object : Dns {
        override fun lookup(hostname: String): List<InetAddress> {
            var failed: UnknownHostException? = null
            try {
                val good = Dns.SYSTEM.lookup(hostname).filterNot(::blocked)
                if (good.isNotEmpty()) return good
            } catch (e: UnknownHostException) { failed = e }
            val public = publicLookup(hostname)
            if (public.isNotEmpty()) return public
            throw failed ?: UnknownHostException("$hostname is blocked by the network's DNS")
        }
    }

    /** A filter's address, also as an IPv6-only mobile network writes it (64:ff9b::/96). */
    internal fun blocked(a: InetAddress): Boolean {
        val b = a.address
        val v4 = when {
            a is Inet4Address -> b
            b.size == 16 && b[0] == 0.toByte() && b[1] == 0x64.toByte() && b[2] == 0xff.toByte() && b[3] == 0x9b.toByte() -> b.copyOfRange(12, 16)
            else -> return false
        }
        return v4.joinToString(".") { (it.toInt() and 0xff).toString() } in FILTER
    }

    private fun publicLookup(host: String): List<InetAddress> {
        cache[host]?.let { (until, ips) -> if (System.currentTimeMillis() < until) return ips }
        for (base in DOH) {
            try {
                val c = URL(base + host).openConnection() as HttpsURLConnection
                c.connectTimeout = 4000; c.readTimeout = 4000
                c.setRequestProperty("Accept", "application/dns-json")
                val answers = JSONObject(c.inputStream.bufferedReader().use { it.readText() }).optJSONArray("Answer")
                val ips = (0 until (answers?.length() ?: 0)).map { answers!!.getJSONObject(it) }.filter { it.optInt("type") == 1 }
                    .map { InetAddress.getByName(it.getString("data")) }.filterNot(::blocked)
                if (ips.isNotEmpty()) {
                    Log.i(TAG, "$host: from public DNS")
                    cache[host] = (System.currentTimeMillis() + KEEP_MS) to ips
                }
                return ips
            } catch (e: Exception) { Log.w(TAG, "public DNS: $e") }
        }
        return emptyList()
    }
}
