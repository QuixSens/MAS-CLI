-- sound.lua - sound profiles for the desktop player (the same set as the Android TV player, see docs/TV-PLAYER.md),
-- expressed as an ffmpeg filter graph for mpv's --af:
--
--   downmix   5.1/7.1 -> stereo with an explicit centre gain (dialogue lives in the centre channel)
--   highpass  rumble filter, bass shelf and a 2.4-2.8 kHz peak for speech clarity
--   acompressor  soft-knee compressor that pulls loud effects towards dialogue level
--   alimiter  last stage: nothing clips whatever the gains
--
-- "Original" removes the chain entirely (mpv passes the source channel layout to the device untouched).

local M = {}

M.profiles = {
    { id = "original", title = "Original", blurb = "No processing; surround stays surround." },
    { id = "balanced", title = "Balanced", blurb = "Stereo mix, dialogue +2 dB, light compression." },
    { id = "dialogue", title = "Dialogue boost", blurb = "Dialogue +6 dB with a clarity lift and 3:1 compression." },
    { id = "night", title = "Night mode", blurb = "Strong compression and trimmed bass for quiet hours." },
    { id = "cinema", title = "Cinema", blurb = "Full dynamic range, surround kept; safety limiter only." },
    { id = "music", title = "Music", blurb = "Stereo, no compression, bass kept." },
    { id = "custom", title = "Custom", blurb = "Your own dialogue, dynamics, bass and clarity." },
}

M.default = "balanced"

M.custom_default = { dialogue = 3, dynamics = 1, bass = 0, clarity = 0, stereo = true }
M.dynamics_names = { [0] = "Off", "Light", "Medium", "Strong", "Night" }

local function lin(db) return 10 ^ (db / 20) end
local function n(x) return string.format("%.4g", x) end

local DYN = {
    thr = { [0] = 0, -22, -26, -30, -34 },
    ratio = { [0] = 1, 1.8, 2.8, 4, 6 },
    makeup = { [0] = 0, 2, 4, 7, 11 },
}

-- Parameters per profile, all in dB / ms (same numbers as SoundParams on the TV).
local function params(id, c)
    if id == "balanced" then
        return { downmix = true, center = -1, surround = -4, dialogue = 1.5, thr = -24, ratio = 2, knee = 10, att = 15, rel = 250, makeup = 2.5, ceil = -1 }
    elseif id == "dialogue" then
        return { downmix = true, center = 3, surround = -6, dialogue = 3.5, hz = 2800, bass = -2, hp = 90, thr = -26, ratio = 3, knee = 8, att = 8, rel = 200, makeup = 4.5, ceil = -1 }
    elseif id == "night" then
        return { downmix = true, center = 1, surround = -8, dialogue = 2.5, bass = -6, hp = 70, thr = -34, ratio = 6, knee = 8, att = 3, rel = 150, makeup = 11, ceil = -3 }
    elseif id == "cinema" then
        return { downmix = false, ceil = -1 }
    elseif id == "music" then
        return { downmix = true, center = -3, surround = -3, ceil = -0.5 }
    elseif id == "custom" then
        local d = math.max(0, math.min(4, c.dynamics))
        return { downmix = c.stereo, center = -3 + c.dialogue, surround = -3 - c.dialogue / 2, dialogue = c.clarity, bass = c.bass,
                 thr = DYN.thr[d], ratio = DYN.ratio[d], knee = 8, att = d >= 3 and 4 or 12, rel = 200, makeup = DYN.makeup[d], ceil = d == 4 and -3 or -1 }
    end
end

-- Channel names of the surround pair per layout, for the centre-lifting downmix (nil: use the plain downmix).
local SURROUNDS = {
    ["5.1"] = { "BL", "BR" }, ["5.1(side)"] = { "SL", "SR" },
    ["7.1"] = { "BL", "BR", "SL", "SR" },
}

-- layout: mpv's audio-params/channels of the playing file, e.g. "stereo", "5.1(side)".
-- Returns the lavfi graph, or nil when the profile means "no processing".
function M.chain(id, custom, layout)
    if id == "original" then return nil end
    local p = params(id, custom or M.custom_default)
    if not p then return nil end
    local f = {}
    layout = layout or ""
    if p.downmix then
        local sur = SURROUNDS[layout]
        if sur and p.center then
            local c, s, fr = lin(p.center), lin(p.surround), 0.9
            local l = { string.format("FL=%s*FL+%s*FC", n(fr), n(c)) }
            local r = { string.format("FR=%s*FR+%s*FC", n(fr), n(c)) }
            for i, name in ipairs(sur) do
                local side = (name:sub(2, 2) == "L") and l or r
                side[#side + 1] = string.format("%s*%s", n(s / (#sur / 2)), name)
            end
            f[#f + 1] = "pan=stereo|" .. table.concat(l, "+") .. "|" .. table.concat(r, "+")
        else
            f[#f + 1] = "aformat=channel_layouts=stereo"
        end
    end
    if p.hp then f[#f + 1] = "highpass=f=" .. n(p.hp) end
    if p.bass and p.bass ~= 0 then f[#f + 1] = "bass=g=" .. n(p.bass) .. ":f=140" end
    if p.dialogue and p.dialogue >= 0.05 then
        f[#f + 1] = string.format("equalizer=f=%s:t=q:w=0.9:g=%s", n(p.hz or 2400), n(p.dialogue))
    end
    if p.ratio and p.ratio > 1 then
        f[#f + 1] = string.format("acompressor=threshold=%s:ratio=%s:knee=%s:attack=%s:release=%s:makeup=%s",
            n(lin(p.thr)), n(p.ratio), n(math.max(1, math.min(8, lin(p.knee)))), n(p.att), n(p.rel), n(math.max(1, math.min(64, lin(p.makeup)))))
    end
    f[#f + 1] = string.format("alimiter=limit=%s:attack=2:release=60:level=0", n(math.max(0.0625, lin(p.ceil))))
    return table.concat(f, ",")
end

return M
