package com.watchtracker.tv

import androidx.media3.common.C
import androidx.media3.common.audio.AudioProcessor
import androidx.media3.common.audio.BaseAudioProcessor
import java.nio.ByteBuffer
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Sound profiles: what each one does and why (also in docs\TV-PLAYER.md).
 *
 * The TV plays through Media3, which has no mpv `--af` chain, so the processing is a small DSP of our own in
 * ExoPlayer's audio pipeline (PCM only: it is skipped when the stream is passed through to the TV/receiver, which is
 * exactly what the "Original" profile does).
 *
 *   downmix  5.1/7.1 -> stereo with ITU-style coefficients, but WITH an explicit centre gain: the centre channel is
 *            where film dialogue lives, so Dialogue Boost lifts it relative to music/effects instead of lifting
 *            everything. A stereo-only source has no centre, so there the mid (L+R) signal plays that role.
 *   EQ       a peaking filter around 2.4 kHz (consonants / intelligibility), applied to the dialogue path only
 *            (centre or mid, before mixing), plus a low shelf (bass) and an optional high-pass (rumble).
 *   comp     linked feed-forward compressor, soft knee, dB-domain: lowers loud effects towards dialogue level.
 *   limiter  instant-attack peak limiter + hard clip as the last stage: nothing clips, whatever the gains.
 */
enum class SoundProfile(val id: String, val title: String, val blurb: String) {
    ORIGINAL("original", "Original", "No processing. Audio is passed to the TV unchanged (surround stays surround)."),
    BALANCED("balanced", "Balanced", "Stereo mix, dialogue +2 dB, light compression. Good default."),
    DIALOGUE("dialogue", "Dialogue boost", "Dialogue +6 dB with a speech-clarity lift and 3:1 compression."),
    NIGHT("night", "Night mode", "Strong compression and trimmed bass: explosions stay close to speech level."),
    CINEMA("cinema", "Cinema", "Full dynamic range, surround kept. Only a safety limiter."),
    MUSIC("music", "Music", "Stereo, no compression, bass kept. Highest fidelity."),
    CUSTOM("custom", "Custom", "Your own dialogue, dynamics, bass and clarity settings.");

    companion object {
        fun of(id: String?) = entries.firstOrNull { it.id == id } ?: BALANCED
    }
}

/** User controls of the Custom profile. */
data class CustomSound(
    val dialogueDb: Int = 3,      // 0..9: centre / mid lift
    val dynamics: Int = 1,        // 0 off, 1 light, 2 medium, 3 strong, 4 night
    val bassDb: Int = 0,          // -6..+4
    val clarityDb: Int = 0,       // 0..6: 2.4 kHz peak
    val stereo: Boolean = true,   // downmix surround to stereo
)

/** Everything the DSP needs. dB values; ratio 1 = compressor off. */
data class SoundParams(
    val pcm: Boolean,                // false -> allow passthrough, no processing at all
    val downmix: Boolean = true,
    val centerDb: Float = -3f,       // multichannel downmix: centre gain (ITU = -3)
    val surroundDb: Float = -3f,
    val lfeDb: Float = -120f,        // off (-120) by default in downmix
    val midDb: Float = 0f,           // stereo sources / downmix result: mid-side balance
    val sideDb: Float = 0f,
    val dialogueDb: Float = 0f,      // peaking EQ on the dialogue path
    val dialogueHz: Float = 2400f,
    val dialogueQ: Float = 0.9f,
    val bassDb: Float = 0f,          // low shelf at 140 Hz
    val highPassHz: Float = 0f,
    val thresholdDb: Float = -24f,
    val ratio: Float = 1f,
    val kneeDb: Float = 8f,
    val attackMs: Float = 10f,
    val releaseMs: Float = 250f,
    val makeupDb: Float = 0f,
    val ceilingDb: Float = -1f,
) {
    /** The pipeline "shape": a change here needs a new player (passthrough or not, channel count). */
    val shape get() = if (!pcm) "pass" else if (downmix) "pcm-stereo" else "pcm-multi"

    companion object {
        fun of(profile: SoundProfile, custom: CustomSound = CustomSound()): SoundParams = when (profile) {
            SoundProfile.ORIGINAL -> SoundParams(pcm = false)
            SoundProfile.BALANCED -> SoundParams(
                pcm = true, centerDb = -1f, surroundDb = -4f, midDb = 0.5f, dialogueDb = 1.5f,
                thresholdDb = -24f, ratio = 2f, kneeDb = 10f, attackMs = 15f, releaseMs = 250f, makeupDb = 2.5f)
            SoundProfile.DIALOGUE -> SoundParams(
                pcm = true, centerDb = 3f, surroundDb = -6f, midDb = 2.5f, sideDb = -3f, dialogueDb = 3.5f,
                dialogueHz = 2800f, bassDb = -2f, highPassHz = 90f,
                thresholdDb = -26f, ratio = 3f, kneeDb = 8f, attackMs = 8f, releaseMs = 200f, makeupDb = 4.5f)
            SoundProfile.NIGHT -> SoundParams(
                pcm = true, centerDb = 1f, surroundDb = -8f, midDb = 1.5f, sideDb = -3f, dialogueDb = 2.5f,
                bassDb = -6f, highPassHz = 70f,
                thresholdDb = -34f, ratio = 6f, kneeDb = 8f, attackMs = 3f, releaseMs = 150f, makeupDb = 11f,
                ceilingDb = -3f)
            SoundProfile.CINEMA -> SoundParams(pcm = true, downmix = false, ceilingDb = -1f)
            SoundProfile.MUSIC -> SoundParams(
                pcm = true, centerDb = -3f, surroundDb = -3f, lfeDb = -6f, ceilingDb = -0.5f)
            SoundProfile.CUSTOM -> {
                val d = custom.dynamics.coerceIn(0, 4)
                val thr = floatArrayOf(0f, -22f, -26f, -30f, -34f)[d]
                val ratio = floatArrayOf(1f, 1.8f, 2.8f, 4f, 6f)[d]
                val makeup = floatArrayOf(0f, 2f, 4f, 7f, 11f)[d]
                SoundParams(
                    pcm = true, downmix = custom.stereo,
                    centerDb = -3f + custom.dialogueDb, surroundDb = -3f - custom.dialogueDb / 2f,
                    midDb = custom.dialogueDb * 0.5f, sideDb = -custom.dialogueDb * 0.4f,
                    dialogueDb = custom.clarityDb.toFloat(), bassDb = custom.bassDb.toFloat(),
                    thresholdDb = thr, ratio = ratio, kneeDb = 8f, attackMs = if (d >= 3) 4f else 12f,
                    releaseMs = 200f, makeupDb = makeup, ceilingDb = if (d == 4) -3f else -1f)
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------ DSP core (pure)

private fun db2lin(db: Float) = 10f.pow(db / 20f)

/** RBJ biquad, direct form I, one channel of state. */
private class Biquad {
    var b0 = 1f; var b1 = 0f; var b2 = 0f; var a1 = 0f; var a2 = 0f
    var identity = true
    private var x1 = 0f; private var x2 = 0f; private var y1 = 0f; private var y2 = 0f

    fun reset() { x1 = 0f; x2 = 0f; y1 = 0f; y2 = 0f }

    private fun set(nb0: Float, nb1: Float, nb2: Float, na0: Float, na1: Float, na2: Float) {
        b0 = nb0 / na0; b1 = nb1 / na0; b2 = nb2 / na0; a1 = na1 / na0; a2 = na2 / na0; identity = false
    }

    fun off() { b0 = 1f; b1 = 0f; b2 = 0f; a1 = 0f; a2 = 0f; identity = true }

    fun peaking(fs: Float, f: Float, q: Float, gainDb: Float) {
        if (abs(gainDb) < 0.05f) { off(); return }
        val a = 10f.pow(gainDb / 40f); val w = 2f * PI.toFloat() * f / fs
        val al = sin(w) / (2f * q); val c = cos(w)
        set(1f + al * a, -2f * c, 1f - al * a, 1f + al / a, -2f * c, 1f - al / a)
    }

    fun lowShelf(fs: Float, f: Float, gainDb: Float) {
        if (abs(gainDb) < 0.05f) { off(); return }
        val a = 10f.pow(gainDb / 40f); val w = 2f * PI.toFloat() * f / fs
        val c = cos(w); val s = sin(w); val al = s / 2f * sqrt(2f); val k = 2f * sqrt(a) * al
        set(a * ((a + 1f) - (a - 1f) * c + k), 2f * a * ((a - 1f) - (a + 1f) * c), a * ((a + 1f) - (a - 1f) * c - k),
            (a + 1f) + (a - 1f) * c + k, -2f * ((a - 1f) + (a + 1f) * c), (a + 1f) + (a - 1f) * c - k)
    }

    fun highPass(fs: Float, f: Float) {
        if (f <= 0f) { off(); return }
        val w = 2f * PI.toFloat() * f / fs; val c = cos(w); val al = sin(w) / (2f * 0.7071f)
        set((1f + c) / 2f, -(1f + c), (1f + c) / 2f, 1f + al, -2f * c, 1f - al)
    }

    fun process(x: Float): Float {
        if (identity) return x
        val y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2 = x1; x1 = x; y2 = y1; y1 = y
        return y
    }
}

/**
 * The processing itself on interleaved float frames. No Android types, so it is unit-tested on the JVM
 * (src/test: dialogue-to-effects ratios per profile).
 */
class SoundDsp(private val sampleRate: Int, private val inChannels: Int, params: SoundParams) {
    var params: SoundParams = params
        set(v) { field = v; configure() }
    val outChannels: Int get() = if (params.downmix && inChannels > 2) 2 else inChannels

    private val dialogue = Biquad()                      // centre / mid path
    private val shelf = Array(8) { Biquad() }            // per output channel
    private val hp = Array(8) { Biquad() }
    private var env = 0f
    private var limGain = 1f
    private var attC = 0f; private var relC = 0f; private var limRel = 0f
    private var gCenter = 0.707f; private var gSur = 0.707f; private var gLfe = 0f
    private var gMid = 1f; private var gSide = 1f; private var makeup = 1f; private var ceil = 0.89f
    private val frameIn = FloatArray(8)
    private val mc = FloatArray(8)

    init { configure() }

    private fun configure() {
        val p = params; val fs = sampleRate.toFloat()
        dialogue.peaking(fs, p.dialogueHz, p.dialogueQ, p.dialogueDb)
        for (c in 0 until 8) { shelf[c].lowShelf(fs, 140f, p.bassDb); hp[c].highPass(fs, p.highPassHz) }
        attC = exp1(p.attackMs, fs); relC = exp1(p.releaseMs, fs); limRel = exp1(60f, fs)
        gCenter = db2lin(p.centerDb); gSur = db2lin(p.surroundDb); gLfe = if (p.lfeDb <= -100f) 0f else db2lin(p.lfeDb)
        gMid = db2lin(p.midDb); gSide = db2lin(p.sideDb); makeup = db2lin(p.makeupDb); ceil = db2lin(p.ceilingDb)
    }

    private fun exp1(ms: Float, fs: Float) = kotlin.math.exp(-1f / max(1f, ms * 0.001f * fs))

    fun reset() { dialogue.reset(); shelf.forEach { it.reset() }; hp.forEach { it.reset() }; env = 0f; limGain = 1f }

    /** @param src interleaved input frames (inChannels each); @param dst receives outChannels per frame. */
    fun process(src: FloatArray, frames: Int, dst: FloatArray) {
        val p = params
        val nin = inChannels
        val multi = nin > 2
        val comp = p.ratio > 1.001f
        for (f in 0 until frames) {
            for (c in 0 until nin) frameIn[c] = src[f * nin + c]
            var l: Float; var r: Float
            if (nin == 1) {
                l = dialogue.process(frameIn[0]) ; r = l
            } else if (!multi) {
                // stereo: dialogue lives in the mid signal
                val m = (frameIn[0] + frameIn[1]) * 0.5f; val s = (frameIn[0] - frameIn[1]) * 0.5f
                val md = dialogue.process(m) * gMid
                l = md + s * gSide; r = md - s * gSide
            } else {
                val fl = frameIn[0]; val fr = frameIn[1]
                val hasC = nin == 3 || nin >= 5
                val cen = if (hasC) frameIn[2] else 0f
                val lfeI = if (nin >= 6) 3 else -1
                val lfe = if (lfeI >= 0) frameIn[lfeI] else 0f
                val sIdx = when (nin) { 3 -> -1; 4 -> 2; 5 -> 3; else -> 4 }
                val sl = if (sIdx >= 0) frameIn[sIdx] else 0f
                val sr = if (sIdx >= 0) frameIn[sIdx + 1] else 0f
                val sideL = if (nin == 8) frameIn[6] else 0f
                val sideR = if (nin == 8) frameIn[7] else 0f
                val bc = if (nin == 7) frameIn[6] else 0f
                val cd = dialogue.process(cen)
                if (p.downmix) {
                    val sur = gSur
                    l = fl + cd * gCenter + (sl + sideL + bc * 0.707f) * sur + lfe * gLfe
                    r = fr + cd * gCenter + (sr + sideR + bc * 0.707f) * sur + lfe * gLfe
                    // ITU headroom: a loud 5.1 sum can exceed full scale; scale the sum, the limiter does the rest
                    val h = 0.75f
                    l *= h; r *= h
                    // stereo balance of the dialogue vs. the rest was done through the centre gain already
                } else {
                    // channel layout kept (Cinema): everything passes, the centre keeps its optional lift
                    for (c in 0 until nin) mc[c] = frameIn[c]
                    if (hasC) mc[2] = cd * db2lin(p.centerDb + 3f)
                    l = fl; r = fr
                }
            }
            // output: channel set
            val no = outChannels
            val out0: Float; val out1: Float
            if (no == 1) { out0 = l; out1 = 0f } else { out0 = l; out1 = r }
            // per-channel shelf / high-pass
            var a = hp[0].process(shelf[0].process(out0))
            var b = if (no >= 2) hp[1].process(shelf[1].process(out1)) else 0f
            // compression (linked): detector over everything that leaves
            var pk = max(abs(a), abs(b))
            for (c in 2 until no) pk = max(pk, abs(mc[c]))
            var g = 1f
            if (comp) {
                env = if (pk > env) attC * env + (1f - attC) * pk else relC * env + (1f - relC) * pk
                val lvl = 20f * ln(max(env, 1e-6f)) / LN10
                val over = lvl - p.thresholdDb
                val k = p.kneeDb
                val gr = when {
                    2f * over < -k -> 0f
                    2f * abs(over) <= k -> (1f / p.ratio - 1f) * (over + k / 2f).let { it * it } / (2f * k)
                    else -> (1f / p.ratio - 1f) * over
                }
                g = db2lin(gr) * makeup
            } else if (p.makeupDb != 0f) g = makeup
            a *= g; b *= g
            for (c in 2 until no) mc[c] *= g
            // limiter
            var peak = max(abs(a), abs(b))
            for (c in 2 until no) peak = max(peak, abs(mc[c]))
            val need = if (peak > ceil) ceil / peak else 1f
            limGain = if (need < limGain) need else limGain + (1f - limGain) * (1f - limRel)
            val lg = min(limGain, need)
            val base = f * no
            dst[base] = (a * lg).coerceIn(-1f, 1f)
            if (no >= 2) dst[base + 1] = (b * lg).coerceIn(-1f, 1f)
            for (c in 2 until no) dst[base + c] = (mc[c] * lg).coerceIn(-1f, 1f)
        }
    }

    private companion object { const val LN10 = 2.302585f }
}

// ------------------------------------------------------------------------------------------------ ExoPlayer wrapper

/** AudioProcessor around [SoundDsp]. Handles 16-bit and float PCM; any other format is left alone (inactive). */
class SoundProcessor(@Volatile var params: SoundParams) : BaseAudioProcessor() {
    private var dsp: SoundDsp? = null
    private var floatIn = false
    private var scratchIn = FloatArray(0)
    private var scratchOut = FloatArray(0)
    private var appliedParams: SoundParams? = null

    /** Live change within the same pipeline shape (no reconfigure needed). */
    fun update(p: SoundParams) { params = p }

    override fun onConfigure(inputAudioFormat: AudioProcessor.AudioFormat): AudioProcessor.AudioFormat {
        val p = params
        if (!p.pcm) return AudioProcessor.AudioFormat.NOT_SET
        val enc = inputAudioFormat.encoding
        if (enc != C.ENCODING_PCM_16BIT && enc != C.ENCODING_PCM_FLOAT) return AudioProcessor.AudioFormat.NOT_SET
        val ch = inputAudioFormat.channelCount
        if (ch < 1 || ch > 8) return AudioProcessor.AudioFormat.NOT_SET
        floatIn = enc == C.ENCODING_PCM_FLOAT
        val d = SoundDsp(inputAudioFormat.sampleRate, ch, p)
        dsp = d; appliedParams = p
        return AudioProcessor.AudioFormat(inputAudioFormat.sampleRate, d.outChannels, enc)
    }

    override fun queueInput(inputBuffer: ByteBuffer) {
        val d = dsp ?: run { replaceOutputBuffer(inputBuffer.remaining()).put(inputBuffer).flip(); return }
        val p = params
        if (p !== appliedParams) { d.params = p; appliedParams = p }
        val inCh = inputAudioFormat.channelCount
        val bytesPer = if (floatIn) 4 else 2
        val frames = inputBuffer.remaining() / (bytesPer * inCh)
        if (frames <= 0) { inputBuffer.position(inputBuffer.limit()); return }
        if (scratchIn.size < frames * inCh) scratchIn = FloatArray(frames * inCh)
        val outCh = d.outChannels
        if (scratchOut.size < frames * outCh) scratchOut = FloatArray(frames * outCh)
        val bb = inputBuffer
        if (floatIn) for (i in 0 until frames * inCh) scratchIn[i] = bb.getFloat()
        else for (i in 0 until frames * inCh) scratchIn[i] = bb.getShort() / 32768f
        d.process(scratchIn, frames, scratchOut)
        val out = replaceOutputBuffer(frames * outCh * bytesPer)
        if (floatIn) for (i in 0 until frames * outCh) out.putFloat(scratchOut[i])
        else for (i in 0 until frames * outCh) out.putShort((scratchOut[i] * 32767f).toInt().toShort())
        out.flip()
    }

    override fun onFlush() { dsp?.reset() }
    override fun onReset() { dsp = null }
}
