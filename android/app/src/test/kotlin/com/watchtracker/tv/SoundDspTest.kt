package com.watchtracker.tv

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.sin
import kotlin.math.sqrt
import org.junit.Test

/** Numeric checks of the sound profiles on synthetic film audio (48 kHz): quiet dialogue, constant music, loud effects. */
class SoundDspTest {
    private val fs = 48000
    private val secs = 6                    // 0-2 s dialogue + music, 2-3 s explosion + music, 3-6 s dialogue + music
    private fun db(x: Double) = 20 * log10(max(x, 1e-9))

    private fun noise(seed: Long): () -> Double { var s = seed; return { s = s * 6364136223846793005L + 1442695040888963407L; ((s ushr 11).toDouble() / (1L shl 53)) * 2 - 1 } }

    /** channels: stereo (2) or 5.1 (6; FL FR FC LFE BL BR). Dialogue is centred / in the centre channel. */
    private fun film(ch: Int): FloatArray {
        val n = fs * secs; val out = FloatArray(n * ch); val rnd = noise(7); val rnd2 = noise(99)
        for (i in 0 until n) {
            val t = i.toDouble() / fs
            val boom = if (t >= 2 && t < 3) 1.0 else 0.0
            val voice = 0.045 * (sin(2 * PI * 180 * t) + 0.6 * sin(2 * PI * 2400 * t)) * (0.5 + 0.5 * sin(2 * PI * 3.5 * t))
            val musL = 0.12 * sin(2 * PI * 330 * t); val musR = 0.12 * sin(2 * PI * 440 * t + 1)
            val fxL = 0.7 * boom * rnd(); val fxR = 0.7 * boom * rnd2()
            if (ch == 2) { out[i * 2] = (voice + musL + fxL).toFloat(); out[i * 2 + 1] = (voice + musR + fxR).toFloat() }
            else {
                out[i * 6] = (musL + fxL * 0.5).toFloat(); out[i * 6 + 1] = (musR + fxR * 0.5).toFloat()
                out[i * 6 + 2] = (voice * 1.4).toFloat()
                out[i * 6 + 3] = (boom * 0.8 * rnd()).toFloat()
                out[i * 6 + 4] = (fxL * 0.6).toFloat(); out[i * 6 + 5] = (fxR * 0.6).toFloat()
            }
        }
        return out
    }

    private class Run(val out: FloatArray, val ch: Int)

    private fun run(input: FloatArray, inCh: Int, p: SoundParams): Run {
        val d = SoundDsp(fs, inCh, p); val frames = input.size / inCh
        val dst = FloatArray(frames * d.outChannels); d.process(input, frames, dst); return Run(dst, d.outChannels)
    }

    private fun rms(r: Run, from: Double, to: Double, voiceOnly: Boolean = false): Double {
        var s = 0.0; var n = 0
        for (i in (from * fs).toInt() until (to * fs).toInt()) for (c in 0 until minOf(2, r.ch)) { val v = r.out[i * r.ch + c].toDouble(); s += v * v; n++ }
        return sqrt(s / n)
    }

    private fun peak(r: Run): Double = r.out.maxOf { abs(it) }.toDouble()

    private fun profile(sp: SoundProfile) = SoundParams.of(sp)

    @Test fun cinemaStereoIsTransparent() {
        val x = film(2); val r = run(x, 2, profile(SoundProfile.CINEMA))
        var maxDiff = 0f; for (i in x.indices) maxDiff = max(maxDiff, abs(x[i] - r.out[i]))
        assertTrue("cinema should not alter a stereo signal below the ceiling (diff $maxDiff)", maxDiff < 0.02f)
        assertEquals(2, r.ch)
    }

    @Test fun nightModeShrinksDynamicRangeStereo() {
        val x = film(2)
        val ref = run(x, 2, profile(SoundProfile.CINEMA)); val night = run(x, 2, profile(SoundProfile.NIGHT))
        val refRange = db(rms(ref, 2.1, 2.9)) - db(rms(ref, 0.5, 1.5))
        val nightRange = db(rms(night, 2.1, 2.9)) - db(rms(night, 0.5, 1.5))
        println("stereo: effects-minus-dialogue  original %.1f dB  night %.1f dB; dialogue window level %.1f -> %.1f dBFS"
            .format(refRange, nightRange, db(rms(ref, 0.5, 1.5)), db(rms(night, 0.5, 1.5))))
        assertTrue("night must reduce the loud-to-quiet gap by >= 8 dB ($refRange -> $nightRange)", refRange - nightRange >= 8)
        // Night trades loudness for evenness: the explosion drops a lot, the quiet part stays within a few dB
        assertTrue("night must cut the explosion window by >= 10 dB", db(rms(ref, 2.1, 2.9)) - db(rms(night, 2.1, 2.9)) >= 10)
        assertTrue("night must not bury the quiet part", db(rms(ref, 0.5, 1.5)) - db(rms(night, 0.5, 1.5)) <= 6)
        assertTrue("limiter ceiling -3 dBFS", db(peak(night)) <= -2.9)
    }

    @Test fun balancedIsBetweenOriginalAndNight() {
        val x = film(2)
        val ref = run(x, 2, profile(SoundProfile.CINEMA))
        fun gap(sp: SoundProfile) = run(x, 2, profile(sp)).let { db(rms(it, 2.1, 2.9)) - db(rms(it, 0.5, 1.5)) }
        println("gap original %.1f balanced %.1f dialogue %.1f night %.1f".format(gap(SoundProfile.CINEMA), gap(SoundProfile.BALANCED), gap(SoundProfile.DIALOGUE), gap(SoundProfile.NIGHT)))
        assertTrue(gap(SoundProfile.BALANCED) < gap(SoundProfile.CINEMA) - 2)
        assertTrue(gap(SoundProfile.NIGHT) < gap(SoundProfile.DIALOGUE))
        assertTrue(ref.out.isNotEmpty())
    }

    @Test fun dialogueBoostRaisesSpeechOverMusicStereo() {
        // voice is the centred part: mid level of the dialogue window vs. the side (music + effects) level
        val x = film(2)
        fun midSide(r: Run): Double { var m = 0.0; var s = 0.0; val n = fs
            for (i in (0.5 * fs).toInt() until (1.5 * fs).toInt()) { val l = r.out[i * 2].toDouble(); val rr = r.out[i * 2 + 1].toDouble(); m += (l + rr) * (l + rr) / 4; s += (l - rr) * (l - rr) / 4 }
            return db(sqrt(m / n)) - db(sqrt(s / n)) }
        val ref = midSide(run(x, 2, profile(SoundProfile.CINEMA))); val dlg = midSide(run(x, 2, profile(SoundProfile.DIALOGUE)))
        println("stereo mid-to-side ratio original %.1f dB, dialogue boost %.1f dB".format(ref, dlg))
        assertTrue("dialogue boost must raise the speech share by >= 4 dB ($ref -> $dlg)", dlg - ref >= 4)
    }

    @Test fun surroundDownmixKeepsCentreDialogue() {
        val x = film(6)
        fun voiceVsFx(sp: SoundProfile): Double { val r = run(x, 6, profile(sp)); return db(rms(r, 0.5, 1.5)) - db(rms(r, 2.1, 2.9)) }
        val bal = voiceVsFx(SoundProfile.BALANCED); val dlg = voiceVsFx(SoundProfile.DIALOGUE); val night = voiceVsFx(SoundProfile.NIGHT)
        val music = voiceVsFx(SoundProfile.MUSIC)
        println("5.1 -> stereo, dialogue-minus-effects: music %.1f balanced %.1f dialogue %.1f night %.1f dB".format(music, bal, dlg, night))
        assertTrue("the centre channel must survive the downmix: dialogue boost >> music profile", dlg - music >= 8)
        assertTrue(night > music + 8)
        assertEquals(2, run(x, 6, profile(SoundProfile.BALANCED)).ch)
    }

    @Test fun cinemaKeepsSixChannels() {
        val r = run(film(6), 6, profile(SoundProfile.CINEMA)); assertEquals(6, r.ch)
        assertTrue(db(peak(r)) <= -0.9)
    }

    @Test fun neverClipsOrNaNs() {
        for (ch in intArrayOf(1, 2, 6)) for (sp in SoundProfile.entries) {
            if (sp == SoundProfile.ORIGINAL) continue
            val loud = FloatArray(fs * ch) { i -> (if ((i / ch) % 50 < 25) 1f else -1f) }   // full-scale square wave
            val r = run(loud, ch, SoundParams.of(sp, CustomSound(9, 4, 4, 6, true)))
            assertTrue("$sp/$ch NaN", r.out.none { it.isNaN() })
            assertTrue("$sp/$ch clip", r.out.all { abs(it) <= 1.0f })
        }
    }

    @Test fun shapeTracksPipeline() {
        assertEquals("pass", SoundParams.of(SoundProfile.ORIGINAL).shape)
        assertEquals("pcm-multi", SoundParams.of(SoundProfile.CINEMA).shape)
        assertEquals("pcm-stereo", SoundParams.of(SoundProfile.NIGHT).shape)
        assertEquals("pcm-multi", SoundParams.of(SoundProfile.CUSTOM, CustomSound(stereo = false)).shape)
    }
}
