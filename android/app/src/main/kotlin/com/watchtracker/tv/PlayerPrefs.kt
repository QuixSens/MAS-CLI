package com.watchtracker.tv

import android.content.Context
import android.content.SharedPreferences
import android.graphics.Color
import androidx.media3.ui.CaptionStyleCompat

/** Subtitle looks. [styleOn] decides whether the file's own ASS/SSA styling (fonts, colours, italics, positions) is kept. */
enum class SubPreset(val id: String, val title: String, val fg: Int, val edge: Int, val edgeType: Int, val bg: Int) {
    STREAMING("streaming", "Streaming", Color.parseColor("#F5F5F5"), Color.BLACK, CaptionStyleCompat.EDGE_TYPE_OUTLINE, Color.TRANSPARENT),
    SHADOW("shadow", "Soft shadow", Color.WHITE, Color.parseColor("#CC000000"), CaptionStyleCompat.EDGE_TYPE_DROP_SHADOW, Color.TRANSPARENT),
    YELLOW("yellow", "Yellow", Color.parseColor("#FFE066"), Color.BLACK, CaptionStyleCompat.EDGE_TYPE_OUTLINE, Color.TRANSPARENT),
    BOXED("boxed", "Boxed", Color.WHITE, Color.TRANSPARENT, CaptionStyleCompat.EDGE_TYPE_NONE, Color.parseColor("#99000000"));

    fun style() = CaptionStyleCompat(fg, bg, Color.TRANSPARENT, edgeType, edge, null)

    companion object { fun of(id: String?) = entries.firstOrNull { it.id == id } ?: STREAMING }
}

/** Persisted player settings (SharedPreferences `wt_player`, survives app updates; never read by Python). */
class PlayerPrefs(ctx: Context) {
    private val sp: SharedPreferences = ctx.getSharedPreferences("wt_player", Context.MODE_PRIVATE)

    var sound: SoundProfile
        get() = SoundProfile.of(sp.getString("sound", null)); set(v) = sp.edit().putString("sound", v.id).apply()
    var custom: CustomSound
        get() = CustomSound(sp.getInt("c_dialogue", 3), sp.getInt("c_dyn", 1), sp.getInt("c_bass", 0),
            sp.getInt("c_clarity", 0), sp.getBoolean("c_stereo", true))
        set(v) = sp.edit().putInt("c_dialogue", v.dialogueDb).putInt("c_dyn", v.dynamics).putInt("c_bass", v.bassDb)
            .putInt("c_clarity", v.clarityDb).putBoolean("c_stereo", v.stereo).apply()
    var subPreset: SubPreset
        get() = SubPreset.of(sp.getString("sub_preset", null)); set(v) = sp.edit().putString("sub_preset", v.id).apply()
    /** 0..4 -> fractions in [SIZES] */
    var subSize: Int
        get() = sp.getInt("sub_size", 2).coerceIn(0, SIZES.size - 1); set(v) = sp.edit().putInt("sub_size", v).apply()
    var subPosition: Int
        get() = sp.getInt("sub_pos", 1).coerceIn(0, POSITIONS.size - 1); set(v) = sp.edit().putInt("sub_pos", v).apply()
    /** true: keep the subtitle file's own look (ASS/SSA fonts, colours, positions) minus opaque boxes; false: always our preset */
    var subKeepStyling: Boolean
        get() = sp.getBoolean("sub_styled", true); set(v) = sp.edit().putBoolean("sub_styled", v).apply()
    /** 0 fit, 1 fill (stretch), 2 zoom (crop) */
    var resize: Int
        get() = sp.getInt("resize", 0); set(v) = sp.edit().putInt("resize", v).apply()
    var autoplayNext: Boolean
        get() = sp.getBoolean("autoplay_next", true); set(v) = sp.edit().putBoolean("autoplay_next", v).apply()

    /**
     * Track languages the viewer picked: for the show (key from Python's `show`, or the title) and as the default for
     * everything else, like the desktop player (wt-player `remember_lang`). Subtitles: a language, or "off".
     */
    fun audioFor(show: String): String? = langFor("audio", show, global = true)
    fun subsFor(show: String): String? = langFor("subs", show, global = false)     // "off" for one film is not "off" for anime
    fun rememberAudio(show: String, lang: String) = remember("audio", show, lang)
    fun rememberSubs(show: String, lang: String) = remember("subs", show, lang)

    private fun langFor(kind: String, show: String, global: Boolean): String? =
        runCatching { org.json.JSONObject(sp.getString("${kind}_by_show", "{}")!!).optString(show) }.getOrNull()?.takeIf { it.isNotEmpty() }
            ?: if (global) sp.getString("${kind}_lang", null) else null

    private fun remember(kind: String, show: String, lang: String) {
        val map = runCatching { org.json.JSONObject(sp.getString("${kind}_by_show", "{}")!!) }.getOrDefault(org.json.JSONObject())
        if (show.isNotEmpty()) {
            map.remove(show); map.put(show, lang)                 // newest last
            while (map.length() > 400) map.remove(map.keys().next())
        }
        sp.edit().putString("${kind}_by_show", map.toString()).putString("${kind}_lang", lang).apply()
    }

    companion object {
        val SIZES = floatArrayOf(0.045f, 0.052f, 0.06f, 0.07f, 0.082f)
        val SIZE_NAMES = arrayOf("Small", "Medium-small", "Medium", "Large", "Extra large")
        val POSITIONS = floatArrayOf(0.02f, 0.06f, 0.11f, 0.17f)
        val POSITION_NAMES = arrayOf("Lowest", "Low", "Raised", "High")
    }
}
