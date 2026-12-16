--[[
wt-player - the Matinee playback UI for the bundled mpv (replaces mpv's stock OSC).

Everything on screen is drawn as one ASS overlay (vector icons, text, menus) and every control calls straight into mpv,
so there is nothing decorative: the seek bar, buttons, menus and keys all act on the same properties the player uses.

Layout:   title (top left) ................................ close (top right)
          [elapsed] ======seek bar with buffered ranges and chapter ticks====== [-remaining]
          play  -10  +10  prev  next  volume              speed  audio  subtitles  sound  settings  fullscreen

Menus:    audio tracks / delay, subtitles (tracks, delay, look), sound profiles (the TV player's set), speed, settings
          (aspect, sleep timer, chapters, stats, screenshot, keep on top).
State:    volume, mute, fullscreen, sound profile, subtitle look and preferred languages persist between players (so the
          next episode opens exactly the way the last one was left): <data>\mpv\wt-player.json.

Sibling script watchtracker.lua does the playback tracking; the two share nothing but the player.
--]]

local mp = require 'mp'
local utils = require 'mp.utils'
local msg = require 'mp.msg'

local ass = require 'ass'
local icons = require 'icons'
local sound = require 'sound'
local nav = require 'nav'
local thumbs = require 'thumbs'
local diag = require 'diag'
local recover = require 'recover'
local ytdirect = require 'ytdirect'

local floor, max, min, abs = math.floor, math.max, math.min, math.abs

-- Every mpv command and property write goes through diag: a refusal is logged (once) instead of vanishing.
local function cmd(...) return diag.command("ui", ...) end
local function setp(name, value) return diag.set("ui", name, value) end

-- ================================================================================================ theme

local C = {
    text = "F5F3EF", dim = "A9A7A3", faint = "73716E",
    accent = "F5F3EF", accent_ink = "0B0B0C",       -- black and white, as web/src/styles.css
    panel = "141415", panel_hi = "1F1F21",
    scrim = "000000", good = "F5F3EF", warn = "DCCBA2",
}

-- ================================================================================================ persisted settings

local function strip(p) return (p:gsub("[/\\]+$", "")) end
local cfgdir = strip(mp.command_native({ "expand-path", "~~/" }) or "")
local function parent(p) local d = utils.split_path(strip(p)) return strip(d) end
local root = parent(parent(parent(cfgdir)))
local data_dir = os.getenv("WATCHTRACKER_DATA_DIR")
if not data_dir or data_dir == "" then data_dir = utils.join_path(root, "data") end
local state_dir = utils.join_path(data_dir, "mpv")
local state_file = utils.join_path(state_dir, "wt-player.json")
diag.init(root)

local prefs = {
    volume = 100, mute = false, fullscreen = false,
    sound = sound.default, custom = {},
    sub = { preset = "streaming", size = 2, pos = 1, keep = true },
    alang = nil, slang = nil, remaining = true,
    skip = 10,             -- seconds for the skip buttons and J / L (5, 10, 15, 30)
    graphics = "auto",     -- "auto" (the graphics card when plugged in) or "builtin"; picture.lua reads it when a player starts
    autonext = true,       -- let the next episode follow on by itself (anime-sh does; off holds the player at the end)
    sleep = nil,           -- { until = wall-clock epoch, label } a timed sleep timer outlives the player (anime-sh starts a new one per episode)
    series = {},           -- per show: { alang, slang, speed, autoskip, intro = { s, e } }, keyed by series_key()
    yt_quality = nil,      -- YouTube: the quality chosen last (1080 for "1080p"); the website opens the next video at it
}
for k, v in pairs(sound.custom_default) do prefs.custom[k] = v end

local function load_prefs()
    local fh = io.open(state_file, "rb")
    if not fh then return end
    local txt = fh:read("*a")
    fh:close()
    local t = utils.parse_json(txt or "")
    if type(t) ~= "table" then return end
    for _, k in ipairs({ "volume", "mute", "fullscreen", "sound", "alang", "slang", "remaining", "skip", "autonext", "sleep", "graphics", "yt_quality", "yt_auto" }) do
        if t[k] ~= nil then prefs[k] = t[k] end
    end
    if type(t.series) == "table" then prefs.series = t.series end
    if type(t.custom) == "table" then for k, v in pairs(t.custom) do if prefs.custom[k] ~= nil then prefs.custom[k] = v end end end
    if type(t.sub) == "table" then for k, v in pairs(t.sub) do if prefs.sub[k] ~= nil then prefs.sub[k] = v end end end
end

local save_timer
local made_dir = false
local function save_now()
    if save_timer then save_timer:kill() save_timer = nil end
    local json = utils.format_json(prefs)
    local fh = io.open(state_file, "wb")
    if not fh and not made_dir then
        made_dir = true
        mp.command_native({ name = "subprocess", playback_only = false, args = { "cmd.exe", "/d", "/c", "mkdir", (state_dir:gsub("/", "\\")) } })
        fh = io.open(state_file, "wb")
    end
    if fh then fh:write(json) fh:close() else msg.warn("cannot write " .. state_file) end
end
local function save_soon()
    if save_timer then save_timer:kill() end
    save_timer = mp.add_timeout(0.6, save_now)
end

load_prefs()

-- ================================================================================================ small helpers

local function now() return mp.get_time() end
local function clamp(v, a, b) return max(a, min(b, v)) end
local function prop(name) return mp.get_property_native(name) end

local function fmt_time(t, force_h)
    if not t or t ~= t then return "--:--" end
    t = max(0, floor(t + 0.0001))
    local h, m, s = floor(t / 3600), floor(t / 60) % 60, t % 60
    if h > 0 or force_h then return string.format("%d:%02d:%02d", h, m, s) end
    return string.format("%d:%02d", m, s)
end

local LANGS = {
    eng = "English", jpn = "Japanese", spa = "Spanish", fre = "French", fra = "French", ger = "German", deu = "German",
    ita = "Italian", por = "Portuguese", rus = "Russian", kor = "Korean", chi = "Chinese", zho = "Chinese", ara = "Arabic",
    hin = "Hindi", tha = "Thai", vie = "Vietnamese", ind = "Indonesian", tur = "Turkish", pol = "Polish", dut = "Dutch",
    nld = "Dutch", swe = "Swedish", nor = "Norwegian", dan = "Danish", fin = "Finnish", heb = "Hebrew", cze = "Czech",
    ces = "Czech", hun = "Hungarian", rum = "Romanian", ron = "Romanian", ukr = "Ukrainian", gre = "Greek", ell = "Greek",
    may = "Malay", msa = "Malay", tgl = "Filipino", fil = "Filipino", ben = "Bengali", tam = "Tamil", tel = "Telugu",
    en = "English", ja = "Japanese", es = "Spanish", fr = "French", de = "German", it = "Italian", pt = "Portuguese",
    ru = "Russian", ko = "Korean", zh = "Chinese", ar = "Arabic", hi = "Hindi", ["pt-br"] = "Portuguese (Brazil)",
    und = "Unknown",
}

local function track_label(t, kind)
    local parts = {}
    local name = t.lang and LANGS[t.lang:lower()] or t.lang
    local title = t.title
    if name then parts[#parts + 1] = name end
    if title and title ~= "" and (not name or title:lower() ~= name:lower()) then parts[#parts + 1] = title end
    if #parts == 0 then parts[1] = (kind == "audio" and "Audio " or "Subtitle ") .. t.id end
    local extra = {}
    if kind == "audio" and t["demux-channel-count"] then
        local ch = t["demux-channel-count"]
        extra[#extra + 1] = ch == 1 and "Mono" or ch == 2 and "Stereo" or ch == 6 and "5.1" or ch == 8 and "7.1" or (ch .. " ch")
    end
    if kind == "audio" and t.codec then extra[#extra + 1] = t.codec:upper() end
    if kind == "sub" then
        if t.forced then extra[#extra + 1] = "Forced" end
        if t.external then extra[#extra + 1] = "External" end
    end
    return table.concat(parts, " - "), table.concat(extra, " . ")
end

-- ---------------------------------------------------------------------------------------------- identity (from the launcher)

local function b64decode(s)
    s = s:gsub("-", "+"):gsub("_", "/")
    s = s .. string.rep("=", (4 - #s % 4) % 4)
    local chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    local map = {}
    for i = 1, #chars do map[chars:sub(i, i)] = i - 1 end
    local out, bits, nb = {}, 0, 0
    for i = 1, #s do
        local c = s:sub(i, i)
        if c ~= "=" and map[c] then
            bits = bits * 64 + map[c]
            nb = nb + 6
            if nb >= 8 then
                nb = nb - 8
                local byte = floor(bits / 2 ^ nb)
                bits = bits - byte * 2 ^ nb
                out[#out + 1] = string.char(byte)
            end
        end
    end
    return table.concat(out)
end

local ident
do
    local tok = mp.get_opt("watchtracker-identity")
    if tok and tok ~= "" then
        local ok, parsed = pcall(function() return utils.parse_json(b64decode(tok)) end)
        if ok and type(parsed) == "table" then ident = parsed end
    end
end

local function headline()
    local title = ident and ident.title or prop("media-title") or ""
    local sub
    if ident and ident.subtitle and ident.subtitle ~= "" then
        sub = ident.subtitle
    elseif ident and ident.episode then
        sub = "Episode " .. tostring(floor(ident.episode))
        if ident.episodes and ident.episodes > 0 then sub = sub .. " of " .. tostring(floor(ident.episodes)) end
    else
        local mt = prop("media-title") or ""
        local s, e = mt:match("[Ss](%d+)[%s%._-]*[Ee](%d+)")
        if s then
            sub = string.format("Season %d, episode %d", tonumber(s), tonumber(e))
            local cleaned = mt:gsub("[%s%._-]*[Ss]%d+[%s%._-]*[Ee]%d+.*$", "")
            if cleaned ~= "" then title = cleaned:gsub("[%._]", " ") end
        end
    end
    return title, sub
end

-- Is there something to jump to? "eof": anime-sh rolls on to the next episode when mpv reaches the end of the file.
-- Navigation context (nav.lua): one shape for anime-sh episodes and mpv playlists. Rebuilt whenever a file loads.
local ctx
local function rebuild_nav() ctx = nav.build(ident) end
rebuild_nav()


local function next_target()
    local n = ctx and nav.next_item(ctx)
    if n then return { label = n.label, n = n.n } end
end

local function prev_target()
    local n = ctx and nav.prev_item(ctx)
    if n then return { label = n.label, n = n.n } end
end

-- Per-show preferences. The key is the AniList id when the launcher knows it, else the lower-cased title.
local function series_key()
    if not ident then return nil end
    if ident.anilist then return "anilist:" .. tostring(ident.anilist) end
    if ident.title and ident.title ~= "" then return "title:" .. ident.title:lower() end
end

local function series_prefs(create)
    local k = series_key()
    if not k then return nil end
    local sp = prefs.series[k]
    if not sp and create then sp = {} prefs.series[k] = sp end
    return sp, k
end

local function skip_s() return prefs.skip or 10 end

-- Remember a track language: for this show when the launcher identifies one, otherwise as the global default.
local function remember_lang(kind, lang)
    if not lang then return end
    local sp = series_prefs(true)
    local field = kind == "audio" and "alang" or "slang"
    if sp then sp[field] = lang else prefs[field] = lang end
    save_soon()
end

-- ================================================================================================ state

local S = {
    w = 1280, h = 720, k = 1,                 -- window size and UI scale
    mx = -1, my = -1, inside = false,         -- mouse
    last_move = -100,                         -- time of the last mouse movement / interaction
    ui = 0,                                   -- eased visibility of the control bars (0..1)
    bar_h = 0,                                -- eased hover state of the seek bar
    vol_open = 0,                             -- eased width of the volume slider
    vol = { op = 0, v = nil, till = -1 },     -- the volume indicator: opacity, displayed value (eases to mpv's), shown until
    menu_op = 0,                              -- eased visibility of the open menu
    drag = nil,                               -- "seek" | "vol"
    drag_t = nil,                             -- seek position being dragged to
    pressed = nil,                            -- hit id under the mouse button
    toast = nil, flash = nil, seekflash = nil,
    menu = nil,                               -- stack of { build = fn, scroll = n, focus = idx }
    info = false,
    hits = {},
    tip_id = nil, tip_since = 0,
    buffering_since = nil,
    switching = nil,                          -- { label, t0, line, heard }: another episode asked of the launcher
    last_pos_change = 0, last_pos = nil,
    dirty = true,
    sleep = nil,                              -- { at = monotonic, eoe = bool, label }
    ready = false,
    ontop = false,
    last_seek_cmd = 0,
}

local overlay = mp.create_osd_overlay("ass-events")
local timer
local request

-- A message replacing one that is still on screen takes its place without fading in again.
local function toast(text, opts)
    opts = opts or {}
    local t = now()
    local cur = S.toast
    local showing = cur and t - cur.t0 > 0.12 and cur.till - t > 0.3
    local t0 = showing and cur.t0 or t
    S.toast = { text = text, t0 = t0, till = t + (opts.dur or 1.8) }
    request()
end

-- ================================================================================================ sound + subtitle application

local applied_af
local function apply_sound()
    local layout = prop("audio-params") and prop("audio-params")["hr-channels"] or nil
    local chain = sound.chain(prefs.sound, prefs.custom, prop("audio-params") and prop("audio-params").channels or nil)
    local want = chain and ("lavfi=[" .. chain .. "]") or ""
    if want == applied_af then return end
    applied_af = want
    if want == "" then
        cmd("af", "clr", "")
    else
        local ok = cmd("af", "set", "@wtsound:" .. want)
        if not ok then
            -- mpv refused the graph: leave the audio untouched rather than silent, and say so once
            diag.warn("sound", "profile '" .. tostring(prefs.sound) .. "' rejected for audio layout " .. tostring(prop("audio-params") and prop("audio-params").channels))
            cmd("af", "clr", "")
            if not S.sound_warned then S.sound_warned = true toast("This sound profile is not available for this title", { dur = 3.5 }) end
        else
            -- mpv accepts a graph before the audio output has run it: look again shortly and report a filter that did not survive
            if S.sound_check then S.sound_check:kill() end
            S.sound_check = mp.add_timeout(1.5, diag.guard("sound", function()
                local found = false
                for _, f in ipairs(prop("af") or {}) do if f.label == "wtsound" and f.enabled then found = true end end
                if not found and applied_af and applied_af ~= "" then
                    diag.warn("sound", "filter is not active after being applied (profile " .. tostring(prefs.sound) .. ")")
                end
            end))
        end
    end
    -- "Cinema" keeps the layout; every other profile except Original downmixes inside the graph itself.
end

local PRESETS = {
    streaming = { title = "Streaming", color = "#F5F5F5", outline = "#FF000000", osize = 1.9, shadow = 0.6, shadowc = "#99000000", style = "outline-and-shadow", back = "#00000000" },
    shadow = { title = "Soft shadow", color = "#FFFFFF", outline = "#FF000000", osize = 0.5, shadow = 2.4, shadowc = "#CC000000", style = "outline-and-shadow", back = "#00000000" },
    yellow = { title = "Yellow", color = "#FFE066", outline = "#FF000000", osize = 1.9, shadow = 0.6, shadowc = "#99000000", style = "outline-and-shadow", back = "#00000000" },
    boxed = { title = "Boxed", color = "#FFFFFF", outline = "#FF000000", osize = 0.9, shadow = 0, shadowc = "#99000000", style = "background-box", back = "#B3000000" },
}
local PRESET_ORDER = { "streaming", "shadow", "yellow", "boxed" }
local SIZES = { 0.75, 0.875, 1.0, 1.17, 1.37 }
local SIZE_NAMES = { "Small", "Medium-small", "Medium", "Large", "Extra large" }
local POS = { 98, 94, 89, 83 }
local POS_NAMES = { "Lowest", "Low", "Raised", "High" }

local lift_applied
local function apply_sub_style()
    local p = PRESETS[prefs.sub.preset] or PRESETS.streaming
    setp("sub-font", "Segoe UI Semibold")
    setp("sub-font-size", "44")
    setp("sub-color", p.color)
    setp("sub-outline-color", p.outline)
    setp("sub-outline-size", p.osize)
    setp("sub-shadow-offset", p.shadow)
    setp("sub-border-style", p.style)
    setp("sub-back-color", p.style == "background-box" and p.back or p.shadowc)
    setp("sub-scale", SIZES[clamp(prefs.sub.size + 1, 1, #SIZES)])
    setp("sub-pos", POS[clamp(prefs.sub.pos + 1, 1, #POS)])
    setp("sub-ass-override", prefs.sub.keep and "scale" or "force")
end

-- ================================================================================================ actions

local function duration() return prop("duration") end

local function seek_by(sec)
    if S.can_seek == false then toast("Skipping is not available for this video") return end
    cmd("seek", tostring(sec), "relative+exact")
    -- presses in a row add up ("20 seconds", "30 seconds"); turning around starts again
    local dir, t = sec < 0 and -1 or 1, now()
    local sf = S.seekflash
    local total = (sf and sf.dir == dir and t - sf.t0 < 0.9) and sf.total + abs(sec) or abs(sec)
    S.seekflash = { t0 = t, born = (sf and sf.dir == dir and t - sf.t0 < 0.9) and sf.born or t, dir = dir, total = total,
                    text = string.format("%d seconds", total) }
    S.last_move = now()
    request()
end

local function toggle_pause()
    cmd("cycle", "pause")
end

-- The volume indicator is ONE element that stays up while the volume keeps changing: every change only extends its time, and
-- the bar glides to whatever mpv's volume is (it used to be a new message per step, which faded in again on every key press).
local VOL_MAX = 130
local function show_volume()
    S.vol.till = now() + 1.3
    request()
end

local function set_volume(v)
    v = clamp(floor(v + 0.5), 0, VOL_MAX)
    setp("volume", v)
    if v > 0 and prop("mute") then setp("mute", false) end
    show_volume()              -- also at the ends of the range, where nothing changes
end

local function toggle_mute()
    cmd("cycle", "mute")
    show_volume()
end

local function toggle_fullscreen() cmd("cycle", "fullscreen") end

-- "1.25x", "0.95x", "2x": %.2g cut 1.25 to "1.2x" and 1.75 to "1.8x".
local function speed_text(v) return string.format("%gx", floor(v * 100 + 0.5) / 100) end
local function set_speed(v)
    v = clamp(floor(v * 100 + 0.5) / 100, 0.25, 4)
    setp("speed", v)
    toast("Speed " .. speed_text(v), { dur = 1.2 })
end

local function go_next()
    local nt = next_target()
    if not nt then toast("No next episode") return end
    toast("Next: " .. nt.label, { dur = 2.5 })
    ctx.go(nt.n)
end

-- Previous: restart when well into the item (like a music player), otherwise the one before it.
local function go_prev()
    local pt = prev_target()
    if pt and (prop("time-pos") or 0) <= 10 then
        toast("Previous: " .. pt.label, { dur = 2.5 })
        ctx.go(pt.n)
    else
        cmd("seek", "0", "absolute+exact")
        toast("Back to start")
    end
end

local function cycle_track(kind)
    local tl = prop("track-list") or {}
    local list = {}
    for _, t in ipairs(tl) do if t.type == kind then list[#list + 1] = t end end
    if #list == 0 then toast(kind == "audio" and "No audio tracks" or "No subtitles available") return end
    local cur = 0
    for i, t in ipairs(list) do if t.selected then cur = i end end
    local nxt = cur + 1
    if nxt > #list then nxt = (kind == "sub") and 0 or 1 end
    local prop_name = kind == "audio" and "aid" or "sid"
    if nxt == 0 then
        setp(prop_name, "no")
        toast("Subtitles off")
    else
        setp(prop_name, tostring(list[nxt].id))
        local l = track_label(list[nxt], kind)
        toast((kind == "audio" and "Audio: " or "Subtitles: ") .. l)
        local lang = list[nxt].lang
        remember_lang(kind, lang)
    end
end

local function screenshot()
    toast(cmd("screenshot", "video") and "Screenshot saved" or "The screenshot could not be saved")
end

local function set_ontop(v)
    S.ontop = v
    setp("ontop", v)
    toast(v and "Keeping the player on top" or "Not on top")
end

local function sleep_unit()
    local _, sub = headline()
    if sub or (ctx and ctx.kind == "series") then return "episode" end
    return "movie"
end

local function set_sleep(minutes)
    if S.sleep and S.sleep.vol0 then setp("volume", S.sleep.vol0) end   -- undo a fade in progress
    if minutes == nil then S.sleep = nil prefs.sleep = nil save_soon() toast("Sleep timer off") return end
    if minutes == "eoe" then
        S.sleep = { eoe = true, label = "end of " .. sleep_unit() }
        prefs.sleep = nil save_soon()
        toast("The player will pause at the end of this " .. sleep_unit())
    else
        S.sleep = { at = now() + minutes * 60, label = minutes .. " min" }
        prefs.sleep = { ["until"] = os.time() + minutes * 60, label = minutes .. " min" } save_soon()
        toast("Sleep timer: fading out and pausing in " .. minutes .. " min")
    end
end

local function set_aspect(mode)
    setp("keepaspect", mode ~= "stretch")
    setp("panscan", mode == "zoom" and 1 or 0)
    S.aspect = mode
    toast(({ fit = "Fit to window", zoom = "Zoom to fill", stretch = "Stretch" })[mode])
end

local function chapters() return prop("chapter-list") or {} end

local CH_SKIP = {
    { "^op$", "Skip intro" }, { "opening", "Skip intro" }, { "^intro", "Skip intro" }, { "^recap", "Skip recap" },
    { "^previously", "Skip recap" }, { "^prologue", "Skip intro" },
    { "^ed$", "Skip credits" }, { "ending", "Skip credits" }, { "credits", "Skip credits" }, { "^outro", "Skip credits" },
}

-- The skip button when the current chapter is an intro/recap/credits chapter (needs chapter metadata in the file).
local function skip_offer()
    local pos = prop("time-pos")
    local chs = chapters()
    local cur = prop("chapter")
    if cur and cur >= 0 and chs[cur + 1] then
        local title = (chs[cur + 1].title or ""):lower():gsub("^%s+", ""):gsub("%s+$", "")
        for _, rule in ipairs(CH_SKIP) do
            if title:find(rule[1]) then
                local ends = chs[cur + 2] and chs[cur + 2].time or duration()
                return { label = rule[2], to = ends, t0 = chs[cur + 1].time, credits = rule[2] == "Skip credits" }
            end
        end
    end
    -- No chapter says so: the intro range remembered for this show (set in Settings > This show).
    local sp = series_prefs(false)
    if sp and sp.intro and sp.intro.s and sp.intro.e and pos and pos >= sp.intro.s - 1 and pos < sp.intro.e - 1 then
        return { label = "Skip intro", to = sp.intro.e, t0 = sp.intro.s, mark = true }
    end
end

local function do_skip(offer)
    if offer.credits and next_target() and offer.to and duration() and offer.to >= duration() - 1 then
        go_next()
    elseif offer.to then
        cmd("seek", tostring(offer.to), "absolute+exact")
    end
end

-- ================================================================================================ menus

local menu_refresh

-- `id` names the control that opens the menu: using it again while its menu (or one of its pages) is up closes it, and
-- opening another replaces it, so there is never more than one panel. The help page and a menu exclude each other.
local function open_menu(build, id)
    S.last_move = now()
    S.help = false
    if S.menu and id and S.menu.id == id then
        S.menu = nil
        request()
        return false
    end
    if not S.menu then S.menu_op = 0 end
    S.menu = { { build = build, scroll = 0, focus = 1 }, id = id }
    request()
    return true
end

local function push_menu(build)
    table.insert(S.menu, { build = build, scroll = 0, focus = 1 })
    request()
end

local function close_menu() S.menu = nil request() end
local function pop_menu()
    if S.menu and #S.menu > 1 then table.remove(S.menu) else S.menu = nil end
    request()
end

local function tracks(kind)
    local out = {}
    for _, t in ipairs(prop("track-list") or {}) do if t.type == kind then out[#out + 1] = t end end
    return out
end

local function fmt_delay(v) return string.format("%+.1f s", v or 0) end

local build_settings, build_sound

local function menu_audio()
    local items = { { t = "title", label = "Audio" } }
    local list = tracks("audio")
    if #list == 0 then items[#items + 1] = { t = "note", label = "No audio available." } end
    for _, t in ipairs(list) do
        local label, extra = track_label(t, "audio")
        items[#items + 1] = { t = "item", label = label, hint = extra, sel = t.selected, fn = function()
            setp("aid", tostring(t.id))
            remember_lang("audio", t.lang)
        end }
    end
    items[#items + 1] = { t = "sep" }
    items[#items + 1] = { t = "step", label = "Audio timing", val = fmt_delay(prop("audio-delay")),
        dec = function() cmd("add", "audio-delay", "-0.1") end,
        inc = function() cmd("add", "audio-delay", "0.1") end,
        reset = function() setp("audio-delay", 0) end }
    items[#items + 1] = { t = "sub", label = "Sound profile", hint = (function()
        for _, p in ipairs(sound.profiles) do if p.id == prefs.sound then return p.title end end
    end)(), menu = build_sound }
    return items
end

local function menu_sub_style()
    local items = { { t = "title", label = "Caption style", back = true } }
    for _, id in ipairs(PRESET_ORDER) do
        items[#items + 1] = { t = "item", label = PRESETS[id].title, sel = prefs.sub.preset == id, keep = true, fn = function()
            prefs.sub.preset = id apply_sub_style() save_soon() end, preview = id }
    end
    items[#items + 1] = { t = "sep" }
    items[#items + 1] = { t = "step", label = "Size", val = SIZE_NAMES[prefs.sub.size + 1],
        dec = function() prefs.sub.size = clamp(prefs.sub.size - 1, 0, #SIZES - 1) apply_sub_style() save_soon() end,
        inc = function() prefs.sub.size = clamp(prefs.sub.size + 1, 0, #SIZES - 1) apply_sub_style() save_soon() end }
    items[#items + 1] = { t = "step", label = "Position", val = POS_NAMES[prefs.sub.pos + 1],
        dec = function() prefs.sub.pos = clamp(prefs.sub.pos - 1, 0, #POS - 1) apply_sub_style() save_soon() end,
        inc = function() prefs.sub.pos = clamp(prefs.sub.pos + 1, 0, #POS - 1) apply_sub_style() save_soon() end }
    items[#items + 1] = { t = "toggle", label = "Use original styling", on = prefs.sub.keep, fn = function()
        prefs.sub.keep = not prefs.sub.keep apply_sub_style() save_soon() end }
    return items
end

local function menu_subs()
    local items = { { t = "title", label = "Subtitles" } }
    local list = tracks("sub")
    local any = false
    items[#items + 1] = { t = "item", label = "Off", sel = (prop("sid") == false or prop("sid") == nil), fn = function() setp("sid", "no") end }
    for _, t in ipairs(list) do
        any = true
        local label, extra = track_label(t, "sub")
        items[#items + 1] = { t = "item", label = label, hint = extra, sel = t.selected, fn = function()
            setp("sid", tostring(t.id))
            remember_lang("sub", t.lang)
        end }
    end
    if not any then items[#items + 1] = { t = "note", label = "No subtitles available." } end
    items[#items + 1] = { t = "sep" }
    items[#items + 1] = { t = "step", label = "Subtitle timing", val = fmt_delay(prop("sub-delay")),
        dec = function() cmd("add", "sub-delay", "-0.1") end,
        inc = function() cmd("add", "sub-delay", "0.1") end,
        reset = function() setp("sub-delay", 0) end }
    items[#items + 1] = { t = "sub", label = "Caption style", hint = (PRESETS[prefs.sub.preset] or {}).title, menu = menu_sub_style }
    return items
end

build_sound = function()
    local items = { { t = "title", label = "Sound profile", back = S.menu and #S.menu > 1 } }
    for _, p in ipairs(sound.profiles) do
        items[#items + 1] = { t = "item", label = p.title, sel = prefs.sound == p.id, keep = true, blurb = p.blurb, fn = function()
            prefs.sound = p.id applied_af = nil apply_sound() save_soon()
            toast("Sound: " .. p.title, { dur = 1.4 })
        end }
    end
    local cur
    for _, p in ipairs(sound.profiles) do if p.id == prefs.sound then cur = p end end
    items[#items + 1] = { t = "note", label = cur and cur.blurb or "" }
    if prefs.sound == "custom" then
        local c = prefs.custom
        local function step(key, lo, hi, d)
            return function() c[key] = clamp(c[key] + d, lo, hi) applied_af = nil apply_sound() save_soon() end
        end
        items[#items + 1] = { t = "sep" }
        items[#items + 1] = { t = "step", label = "Dialogue", val = string.format("+%d", c.dialogue), dec = step("dialogue", 0, 9, -1), inc = step("dialogue", 0, 9, 1) }
        items[#items + 1] = { t = "step", label = "Volume levelling", val = sound.dynamics_names[c.dynamics], dec = step("dynamics", 0, 4, -1), inc = step("dynamics", 0, 4, 1) }
        items[#items + 1] = { t = "step", label = "Bass", val = string.format("%+d", c.bass), dec = step("bass", -6, 4, -1), inc = step("bass", -6, 4, 1) }
        items[#items + 1] = { t = "step", label = "Voice clarity", val = string.format("+%d", c.clarity), dec = step("clarity", 0, 6, -1), inc = step("clarity", 0, 6, 1) }
        items[#items + 1] = { t = "toggle", label = "Stereo sound", on = c.stereo, fn = function()
            c.stereo = not c.stereo applied_af = nil apply_sound() save_soon() end }
    end
    return items
end

local SPEEDS = { 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2 }
local function menu_speed()
    local items = { { t = "title", label = "Playback speed" } }
    local cur = prop("speed") or 1
    for _, v in ipairs(SPEEDS) do
        items[#items + 1] = { t = "item", label = v == 1 and "Normal" or speed_text(v), sel = abs(cur - v) < 0.001, fn = function() setp("speed", v) end }
    end
    items[#items + 1] = { t = "sep" }
    items[#items + 1] = { t = "step", label = "Fine tune", val = speed_text(cur),
        dec = function() set_speed(cur - 0.05) end, inc = function() set_speed(cur + 0.05) end, reset = function() setp("speed", 1) end }
    return items
end

local function menu_aspect()
    local items = { { t = "title", label = "Picture", back = true } }
    for _, m in ipairs({ { "fit", "Fit to window" }, { "zoom", "Zoom to fill (crops)" }, { "stretch", "Stretch" } }) do
        items[#items + 1] = { t = "item", label = m[2], sel = (S.aspect or "fit") == m[1], fn = function() set_aspect(m[1]) end }
    end
    return items
end

local function menu_graphics()
    local items = { { t = "title", label = "Graphics", back = true } }
    for _, m in ipairs({ { "auto", "Best picture", "Graphics card" }, { "builtin", "Power saver", "Integrated" } }) do
        items[#items + 1] = { t = "item", label = m[2], hint = m[3], sel = prefs.graphics == m[1], fn = function()
            if prefs.graphics ~= m[1] then prefs.graphics = m[1] save_now() toast("Applies to the next video") end
        end }
    end
    items[#items + 1] = { t = "note", label = "Best picture uses the graphics card while plugged in." }
    return items
end

local function menu_sleep()
    local items = { { t = "title", label = "Sleep timer", back = true } }
    items[#items + 1] = { t = "item", label = "Off", sel = S.sleep == nil, fn = function() set_sleep(nil) end }
    for _, m in ipairs({ 15, 30, 45, 60 }) do
        items[#items + 1] = { t = "item", label = m .. " minutes", sel = S.sleep and S.sleep.label == (m .. " min"), fn = function() set_sleep(m) end }
    end
    items[#items + 1] = { t = "item", label = "End of this " .. sleep_unit(), sel = S.sleep and S.sleep.eoe, fn = function() set_sleep("eoe") end }
    return items
end

local function menu_episodes()
    local items = { { t = "title", label = ctx and ctx.kind == "playlist" and "Playlist" or "Episodes", back = S.menu and #S.menu > 1 } }
    if not ctx then return items end
    if ctx.season then items[#items + 1] = { t = "note", label = (ctx.title and (ctx.title .. " - ") or "") .. "Season " .. ctx.season } end
    for _, e in ipairs(ctx.list) do
        local hint
        if e.n == ctx.current then hint = "Playing"
        elseif ctx.kind == "series" and e.n == ctx.current + 1 then hint = "Next" end
        items[#items + 1] = { t = "item", label = e.label, hint = hint, sel = e.n == ctx.current, close = true,
            fn = function() if e.n ~= ctx.current then toast(e.label, { dur = 2 }) ctx.go(e.n) end end }
    end
    return items
end

local function open_episodes()
    if not ctx then return end
    if not open_menu(menu_episodes, "episodes") then return end
    local idx = nav.index_of(ctx, ctx.current) or 1
    S.menu[1].focus = idx
    S.menu[1].scroll = max(0, (idx - 4) * 38 * S.k)
end

local function menu_skip_interval()
    local items = { { t = "title", label = "Skip interval", back = true } }
    for _, v in ipairs({ 5, 10, 15, 30 }) do
        items[#items + 1] = { t = "item", label = v .. " seconds", sel = skip_s() == v, fn = function() prefs.skip = v save_soon() end }
    end
    items[#items + 1] = { t = "note", label = "For the back and forward buttons and the J and L keys." }
    return items
end

local function menu_series()
    local sp, k = series_prefs(false)
    local items = { { t = "title", label = "This show", back = true } }
    if not k then
        items[#items + 1] = { t = "note", label = "Available while watching a series." }
        return items
    end
    sp = sp or {}
    items[#items + 1] = { t = "note", label = (ident and ident.title or "") .. ": language, speed and intro are remembered for this show." }
    local function lang(v) return v and (LANGS[v:lower()] or v) or "Default" end
    -- read-outs, not buttons: they are set by choosing a track / speed while watching this show ("info" rows take no click)
    items[#items + 1] = { t = "info", label = "Audio language", hint = lang(sp.alang) }
    items[#items + 1] = { t = "info", label = "Subtitle language", hint = lang(sp.slang) }
    items[#items + 1] = { t = "info", label = "Playback speed", hint = sp.speed and speed_text(sp.speed) or "Normal" }
    items[#items + 1] = { t = "sep" }
    local intro = sp.intro
    items[#items + 1] = { t = "item", label = "Intro starts here", hint = intro and intro.s and fmt_time(intro.s) or "not set", keep = true, fn = function()
        local sp2 = series_prefs(true)
        sp2.intro = { s = prop("time-pos") or 0 }
        save_soon() toast("Intro start: " .. fmt_time(sp2.intro.s))
    end }
    items[#items + 1] = { t = "item", label = "Intro ends here", hint = intro and intro.e and fmt_time(intro.e) or "not set", keep = true, fn = function()
        local sp2 = series_prefs(true)
        local p = prop("time-pos") or 0
        if not (sp2.intro and sp2.intro.s) or p <= sp2.intro.s + 3 then toast("Mark the start first, then a later end") return end
        sp2.intro.e = p
        save_soon() toast("Intro saved: " .. fmt_time(sp2.intro.s) .. " - " .. fmt_time(p) .. " for every episode")
    end }
    items[#items + 1] = { t = "toggle", label = "Skip the intro automatically", on = sp.autoskip and true or false, fn = function()
        local sp2 = series_prefs(true)
        sp2.autoskip = not sp2.autoskip save_soon()
    end }
    items[#items + 1] = { t = "sep" }
    items[#items + 1] = { t = "item", label = "Reset this show", keep = true, fn = function()
        prefs.series[k] = nil save_soon() toast("Show settings reset")
    end }
    return items
end

local function menu_chapters()
    local items = { { t = "title", label = "Chapters", back = true } }
    local cur = prop("chapter") or -1
    for i, ch in ipairs(chapters()) do
        items[#items + 1] = { t = "item", label = (ch.title and ch.title ~= "") and ch.title or ("Chapter " .. i), hint = fmt_time(ch.time),
            sel = (i - 1) == cur, fn = function() cmd("seek", tostring(ch.time), "absolute+exact") end }
    end
    return items
end

local function toggle_help_page() S.help = true end

-- ------------------------------------------------------------------ YouTube (played through yt-dlp)
-- mpv keeps yt-dlp's answer for the open video: its formats give the qualities and audio languages to offer, like
-- YouTube's own settings. A choice opens the video again at the same moment with exactly that format.
local yt_cache = { path = nil }
local yt_manual = {}          -- videos whose quality the viewer picked: not stepped down for a slow connection
local CODEC_RANK = { vp09 = 3, vp9 = 3, avc1 = 2, av01 = 1 }

local function youtube_info()
    local path = mp.get_property("path") or ""
    if not path:match("^https://www%.youtube%.com/") then return nil end
    local raw = mp.get_property("user-data/mpv/ytdl/json-subprocess-result")
    local j = ytdirect.info(path)     -- opened from an answer already at hand: mpv's ytdl hook has none for it
    local raw_len = j and ("direct " .. tostring(j.requested_formats[1].format_id) .. " " .. tostring(j.requested_formats[2].format_id))
        or (raw and #raw)
    if yt_cache.path == path and yt_cache.raw_len == raw_len then return yt_cache.info end
    if not j then
        local r = raw and utils.parse_json(raw)
        j = r and r.stdout and utils.parse_json(r.stdout)
    end
    local info = nil
    if type(j) == "table" and type(j.formats) == "table" then
        info = { qualities = {}, langs = {}, video = nil, lang = nil, json = j }
        local best = {}                 -- nominal height -> { id, rank, tbr, label }
        for _, f in ipairs(j.formats) do
            local note = type(f.format_note) == "string" and f.format_note or ""
            local nominal, label = note:match("^((%d+)p%d*)")
            if f.vcodec and f.vcodec ~= "none" and f.format_id and label then
                local h = tonumber(label)
                local rank = CODEC_RANK[tostring(f.vcodec):sub(1, 4)] or 0
                local b = best[h]
                if not b or rank > b.rank or (rank == b.rank and (f.tbr or 0) > b.tbr) then
                    best[h] = { id = f.format_id, rank = rank, tbr = f.tbr or 0, label = nominal }
                end
            end
            if f.acodec and f.acodec ~= "none" and (not f.vcodec or f.vcodec == "none") and type(f.language) == "string" then
                info.langs[f.language] = true
            end
        end
        for h, b in pairs(best) do info.qualities[#info.qualities + 1] = { h = h, id = b.id, label = b.label, tbr = b.tbr } end
        table.sort(info.qualities, function(a, b) return a.h > b.h end)
        local req = type(j.requested_formats) == "table" and j.requested_formats or { j }
        for _, f in ipairs(req) do
            if f.vcodec and f.vcodec ~= "none" then info.video = f.format_id info.height = tonumber(tostring(f.format_note or ""):match("^(%d+)p")) end
            if f.acodec and f.acodec ~= "none" and type(f.language) == "string" then info.lang = f.language end
        end
        local n = 0
        for _ in pairs(info.langs) do n = n + 1 end
        info.lang_count = n
    end
    yt_cache = { path = path, raw_len = raw_len, info = info }
    return info
end

local function yt_open(video_id, lang)
    local a = lang and ("+ba[language=" .. lang .. "]/" .. video_id .. "+ba") or "+ba"
    setp("ytdl-format", video_id .. a .. "/b")        -- also what a second try asks yt-dlp for
    local pos = prop("time-pos") or 0
    local yt = youtube_info()
    if yt then ytdirect.request(prop("path"), yt.json, video_id, lang) end
    cmd("loadfile", prop("path"), "replace", "-1", string.format("start=%.2f", pos))
end

local function quality_name(q)            -- as YouTube writes it: "1080p60" with "HD", "2160p" with "4K"
    return q.label, (q.h >= 2160 and "4K") or (q.h >= 720 and "HD") or nil
end

local function menu_quality()
    local yt = youtube_info()
    local items = { { t = "title", label = "Quality" } }
    for _, q in ipairs(yt and yt.qualities or {}) do
        local label, hint = quality_name(q)
        items[#items + 1] = { t = "item", label = label, hint = hint, sel = yt.height == q.h, close = true, fn = function()
            prefs.yt_quality, prefs.yt_auto = q.h, nil
            yt_manual[prop("path") or ""] = true
            save_soon()
            if yt.height ~= q.h then yt_open(q.id, yt.lang_count > 1 and yt.lang or nil) toast(label, { dur = 1.2 }) end
        end }
    end
    items[#items + 1] = { t = "note", label = "Your choice is kept for the next videos." }
    return items
end

local function menu_yt_audio()
    local yt = youtube_info()
    local items = { { t = "title", label = "Audio language" } }
    local list = {}
    for l in pairs(yt and yt.langs or {}) do list[#list + 1] = l end
    table.sort(list, function(a, b) return (LANGS[a:lower()] or a) < (LANGS[b:lower()] or b) end)
    for _, l in ipairs(list) do
        local base = l:lower():match("^(%a+)")
        items[#items + 1] = { t = "item", label = LANGS[l:lower()] or LANGS[base or ""] or l, sel = yt.lang == l, close = true, fn = function()
            if yt.lang ~= l and yt.video then remember_lang("audio", base) yt_open(yt.video, l) end
        end }
    end
    return items
end

build_settings = function()
    local items = { { t = "title", label = "Settings" } }
    local spd = prop("speed") or 1
    local yt = youtube_info()
    if yt and #yt.qualities > 0 then
        local cur
        for _, q in ipairs(yt.qualities) do if q.h == yt.height then cur = quality_name(q) end end
        items[#items + 1] = { t = "sub", label = "Quality", hint = cur, menu = function() local m = menu_quality() m[1].back = true return m end }
    end
    items[#items + 1] = { t = "sub", label = "Playback speed", hint = spd == 1 and "Normal" or speed_text(spd), menu = function() local m = menu_speed() m[1].back = true return m end }
    if yt and yt.lang_count > 1 then
        items[#items + 1] = { t = "sub", label = "Audio language", hint = yt.lang and (LANGS[yt.lang:lower()] or yt.lang), menu = function() local m = menu_yt_audio() m[1].back = true return m end }
    end
    items[#items + 1] = { t = "sub", label = "Audio", hint = (function() for _, t in ipairs(tracks("audio")) do if t.selected then return (track_label(t, "audio")) end end end)(),
        menu = function() local m = menu_audio() m[1].back = true return m end }
    items[#items + 1] = { t = "sub", label = "Subtitles", hint = (function() for _, t in ipairs(tracks("sub")) do if t.selected then return (track_label(t, "sub")) end end return "Off" end)(),
        menu = function() local m = menu_subs() m[1].back = true return m end }
    items[#items + 1] = { t = "sub", label = "Sound profile", hint = (function() for _, p in ipairs(sound.profiles) do if p.id == prefs.sound then return p.title end end end)(), menu = build_sound }
    items[#items + 1] = { t = "sep" }
    items[#items + 1] = { t = "sub", label = "Picture", hint = ({ fit = "Fit", zoom = "Zoom", stretch = "Stretch" })[S.aspect or "fit"], menu = menu_aspect }
    items[#items + 1] = { t = "sub", label = "Graphics", hint = prefs.graphics == "builtin" and "Power saver" or "Best picture", menu = menu_graphics }
    if #chapters() > 0 then items[#items + 1] = { t = "sub", label = "Chapters", hint = tostring(#chapters()), menu = menu_chapters } end
    items[#items + 1] = { t = "sub", label = "Sleep timer", hint = S.sleep and S.sleep.label or "Off", menu = menu_sleep }
    items[#items + 1] = { t = "sep" }
    if ctx then items[#items + 1] = { t = "sub", label = ctx.kind == "playlist" and "Playlist" or "Episodes", hint = tostring(#ctx.list), menu = menu_episodes } end
    items[#items + 1] = { t = "sub", label = "Skip interval", hint = skip_s() .. " s", menu = menu_skip_interval }
    if next_target() then items[#items + 1] = { t = "toggle", label = "Autoplay the next episode", on = prefs.autonext, fn = function() prefs.autonext = not prefs.autonext save_soon() end } end
    if series_key() then items[#items + 1] = { t = "sub", label = "This show", hint = (prefs.series[series_key()] and "customised" or nil), menu = menu_series } end
    items[#items + 1] = { t = "sep" }
    items[#items + 1] = { t = "toggle", label = "Keep on top", on = S.ontop, fn = function() set_ontop(not S.ontop) end }
    items[#items + 1] = { t = "toggle", label = "Show remaining time", on = prefs.remaining, fn = function() prefs.remaining = not prefs.remaining save_soon() end }
    items[#items + 1] = { t = "toggle", label = "Playback information", on = S.info, fn = function() S.info = not S.info end }
    items[#items + 1] = { t = "item", label = "Take screenshot", hint = "S", fn = function() screenshot() end, close = true }
    items[#items + 1] = { t = "item", label = "Keyboard shortcuts", hint = "?", fn = toggle_help_page, close = true }
    return items
end

-- ================================================================================================ drawing

local function eased(cur, target, dt, rate)
    local d = target - cur
    if abs(d) < 0.003 then return target end
    return cur + d * min(1, dt * rate)
end

local last_frame = now()

local function inside(r, x, y) return x >= r[1] and x <= r[2] and y >= r[3] and y <= r[4] end

local function hover_id()
    for i = #S.hits, 1, -1 do
        local h = S.hits[i]
        if inside({ h.x0, h.x1, h.y0, h.y1 }, S.mx, S.my) then return h end
    end
end

local function add_hit(id, x0, y0, x1, y1, fn, extra)
    local h = { id = id, x0 = x0, y0 = y0, x1 = x1, y1 = y1, fn = fn }
    if extra then for k, v in pairs(extra) do h[k] = v end end
    S.hits[#S.hits + 1] = h
    return h
end

local function over(x0, y0, x1, y1) return S.inside and S.mx >= x0 and S.mx <= x1 and S.my >= y0 and S.my <= y1 end

-- Icon button: returns its right edge. cx,cy centre; box = hit size.
local function icon_button(cv, id, name, cx, cy, box, size, fn, tip, op, opts)
    opts = opts or {}
    local hov = over(cx - box / 2, cy - box / 2, cx + box / 2, cy + box / 2) and not S.menu_cover
    local pressed = S.pressed == id and hov
    if hov then cv:circle(cx, cy, box / 2 * (pressed and 0.92 or 1), "FFFFFF", (pressed and 0.2 or 0.12) * op) end
    cv:path(icons.path(name, cx, cy, size * (pressed and 0.94 or 1)), "FFFFFF", op * (hov and 1 or 0.92))
    if opts.active then cv:circle(cx, cy + size / 2 + 5 * S.k, 2 * S.k, C.accent, op) end      -- in use: a dot, not a colour
    add_hit(id, cx - box / 2, cy - box / 2, cx + box / 2, cy + box / 2, fn, { tip = tip, cx = cx, top = cy - box / 2 })
end

local function text_button(cv, id, label, x1, cy, h, size, fn, tip, op, opts)
    opts = opts or {}
    local tw = ass.measure(label, size, true)
    local pad = h * 0.42
    local x0 = x1 - tw - pad * 2
    local hov = over(x0, cy - h / 2, x1, cy + h / 2) and not S.menu_cover
    local pressed = S.pressed == id and hov
    if hov or opts.active then cv:rect(x0, cy - h / 2, x1, cy + h / 2, "FFFFFF", (hov and (pressed and 0.2 or 0.14) or 0.08) * op, h / 2) end
    cv:text((x0 + x1) / 2, cy, label, size, "FFFFFF", op * (hov and 1 or 0.92), 5, { bold = true })
    add_hit(id, x0, cy - h / 2, x1, cy + h / 2, fn, { tip = tip, cx = (x0 + x1) / 2, top = cy - h / 2 })
    return x0
end

local function draw_tooltip(cv, h, op)
    if not h or not h.tip or now() - S.tip_since < 0.4 then return end
    local k = S.k
    local size = 13 * k
    local tw = ass.measure(h.tip, size, false)
    local padx, pady = 10 * k, 6 * k
    local x = clamp(h.cx, tw / 2 + padx + 8, S.w - tw / 2 - padx - 8)
    local y1 = h.top - 8 * k
    if y1 - size - pady * 2 < 4 then y1 = (h.y1 or h.top) + 8 * k + size + pady * 2 end      -- a control at the top edge: below it
    cv:rect(x - tw / 2 - padx, y1 - size - pady * 2, x + tw / 2 + padx, y1, "0B0B0C", 0.92 * op, 6 * k)
    cv:text(x, y1 - pady - size / 2 + 1, h.tip, size, C.text, op, 5)
end

local function spinner(cv, cx, cy, r, op)
    local a = (now() * 330) % 360
    cv:path(ass.poly(ass.arc(cx, cy, r, r * 0.2, a, a + 250, 10)), "FFFFFF", op)
    cv:path(ass.poly(ass.arc(cx, cy, r, r * 0.2, a - 110, a, 10)), "FFFFFF", op * 0.25)
end

local function pill(cv, cx, cy, text, size, op)
    local k = S.k
    local w = ass.measure(text, size, true) + 34 * k
    local h = size * 2.3
    cv:rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, "0A0B10", 0.88 * op, h / 2)
    cv:text(cx, cy, text, size, C.text, op, 5, { bold = true })
end

-- The volume indicator: fixed size, so nothing moves but the bar.
local function volume_pill(cv, cx, cy, op)
    local k = S.k
    local size, vol, muted = 15 * k, prop("volume") or 0, prop("mute")
    local w, h = 250 * k, size * 2.3
    local x0, x1 = cx - w / 2, cx + w / 2
    cv:rect(x0, cy - h / 2, x1, cy + h / 2, "0A0B10", 0.88 * op, h / 2)
    cv:path(icons.path((muted or vol <= 0) and "volume_mute" or (vol < 50 and "volume_low" or "volume_high"), x0 + 26 * k, cy, 20 * k), "FFFFFF", op)
    local bx0, bx1 = x0 + 46 * k, x1 - 68 * k
    cv:rect(bx0, cy - 2.5 * k, bx1, cy + 2.5 * k, "FFFFFF", 0.22 * op, 3 * k)
    local fx = bx0 + (bx1 - bx0) * clamp(S.vol.v or vol, 0, VOL_MAX) / VOL_MAX
    if fx - bx0 >= 1 then cv:rect(bx0, cy - 2.5 * k, fx, cy + 2.5 * k, muted and C.faint or C.accent, op, 3 * k) end
    local tick = bx0 + (bx1 - bx0) * 100 / VOL_MAX        -- 100 %
    cv:rect(tick - 0.5 * k, cy - 6 * k, tick + 0.5 * k, cy + 6 * k, "FFFFFF", 0.35 * op, 0)
    cv:text(x1 - 18 * k, cy, muted and "Muted" or (floor(vol + 0.5) .. "%"), size, muted and C.dim or C.text, op, 6, { bold = true })
end

-- Word-wrap by measured width (ASS would wrap at the window edge, not at the panel edge).
local wrap_cache, wrap_n = {}, 0
local function wrap(text, size, maxw)
    local key = size .. "|" .. maxw .. "|" .. text
    if wrap_cache[key] then return wrap_cache[key] end
    local lines, cur = {}, ""
    for word in text:gmatch("%S+") do
        local try = cur == "" and word or (cur .. " " .. word)
        if cur ~= "" and ass.measure(try, size, false) > maxw then
            lines[#lines + 1] = cur
            cur = word
        else
            cur = try
        end
    end
    if cur ~= "" then lines[#lines + 1] = cur end
    if #lines == 0 then lines[1] = "" end
    wrap_n = wrap_n + 1
    if wrap_n > 200 then wrap_cache, wrap_n = {}, 0 end
    wrap_cache[key] = lines
    return lines
end

-- Choosing a row, by click or by Enter. Pages and switches stay; "Take screenshot" and the like close the panel (close); a
-- choice (a track, a speed, ...) stays open so the next one can be tried, and choosing the ticked row again closes the panel.
local function activate_row(it)
    if it.t == "sub" then push_menu(it.menu) return end
    local again = it.t == "item" and it.sel and not it.keep
    if it.fn and not again then it.fn() end
    if it.close or again then close_menu() end
end

-- Shorten a text to a width ("Hindi - Dolby Dig..."): labels come from files and can be any length.
local fit_cache, fit_n = {}, 0
local function fit(text, size, maxw, bold)
    text = tostring(text or "")
    if text == "" or ass.measure(text, size, bold) <= maxw then return text end
    local key = size .. "|" .. floor(maxw) .. "|" .. (bold and 1 or 0) .. "|" .. text
    if fit_cache[key] then return fit_cache[key] end
    local ends = {}                                      -- byte ends of the UTF-8 characters
    for i = 1, #text do
        local nb = text:byte(i + 1)
        if not nb or nb < 0x80 or nb >= 0xC0 then ends[#ends + 1] = i end
    end
    local lo, hi = 0, #ends
    while lo < hi do
        local mid = math.ceil((lo + hi) / 2)
        if ass.measure((mid > 0 and text:sub(1, ends[mid]) or "") .. "...", size, bold) <= maxw then lo = mid else hi = mid - 1 end
    end
    local out = (lo > 0 and text:sub(1, ends[lo]):gsub("%s+$", "") or "") .. "..."
    fit_n = fit_n + 1
    if fit_n > 300 then fit_cache, fit_n = {}, 0 end
    fit_cache[key] = out
    return out
end

local function render_menu(cv, y_bottom, op)
    local k = S.k
    local top = S.menu[#S.menu]
    local items = top.build()
    local pw = min(360 * k, S.w - 32 * k)
    local x1 = S.w - max(20 * k, 28 * k)
    local x0 = x1 - pw
    local row_h = 38 * k
    local title_h = 50 * k
    local pad = 6 * k

    -- measure content
    local heights, total = {}, 0
    for i, it in ipairs(items) do
        local hgt = row_h
        if it.t == "sep" then hgt = 11 * k
        elseif it.t == "title" then hgt = 0
        elseif it.t == "note" then
            it.lines = wrap(it.label, 12.5 * k, pw - 2 * 14 * k)
            hgt = #it.lines * 17 * k + 12 * k
        end
        if it.blurb then hgt = row_h end
        heights[i] = hgt
        total = total + hgt
    end
    local max_h = max(120 * k, y_bottom - 30 * k - title_h - pad * 2)
    local body_h = min(total, max_h)
    local panel_h = title_h + body_h + pad * 2
    local y0 = y_bottom - panel_h
    S.menu_rect = { x0, x1, y0, y_bottom }
    S.menu_cover = true

    cv:rect(x0 - 1, y0 - 1, x1 + 1, y_bottom + 1, "FFFFFF", 0.09 * op, 13 * k)
    cv:rect(x0, y0, x1, y_bottom, C.panel, 0.97 * op, 12 * k)

    -- title row
    local tt
    for _, it in ipairs(items) do if it.t == "title" then tt = it end end
    local tx = x0 + 18 * k
    if tt and tt.back then
        local bx = x0 + 22 * k
        local hov = over(x0 + 6 * k, y0 + 6 * k, x0 + 38 * k, y0 + title_h - 6 * k)
        if hov then cv:circle(bx, y0 + title_h / 2, 15 * k, "FFFFFF", 0.1 * op) end
        cv:path(icons.path("back", bx, y0 + title_h / 2, 20 * k), "FFFFFF", op)
        add_hit("menu-back", x0 + 6 * k, y0 + 6 * k, x0 + 38 * k, y0 + title_h - 6 * k, pop_menu, { menu_item = true })
        tx = x0 + 44 * k
    end
    cv:text(tx, y0 + title_h / 2, fit(tt and tt.label or "", 16 * k, x1 - 16 * k - tx, true), 16 * k, C.text, op, 4, { bold = true })
    cv:rect(x0 + 14 * k, y0 + title_h - 1, x1 - 14 * k, y0 + title_h, "FFFFFF", 0.08 * op, 0)

    -- scroll clamp
    local max_scroll = max(0, total - body_h)
    top.scroll = clamp(top.scroll, 0, max_scroll)
    local by0, by1 = y0 + title_h + pad, y_bottom - pad
    local y = by0 - top.scroll
    local selectable = {}
    for i, it in ipairs(items) do if it.t == "item" or it.t == "sub" or it.t == "step" or it.t == "toggle" then selectable[#selectable + 1] = i end end
    top.focus = clamp(top.focus, 1, max(1, #selectable))
    local kb_idx = selectable[top.focus]

    for i, it in ipairs(items) do
        local hgt = heights[i]
        local ry0, ry1 = y, y + hgt
        if it.t ~= "title" and ry1 > by0 and ry0 < by1 then
            local vis0, vis1 = max(ry0, by0), min(ry1, by1)
            if it.t == "sep" then
                cv:rect(x0 + 14 * k, (ry0 + ry1) / 2, x1 - 14 * k, (ry0 + ry1) / 2 + 1, "FFFFFF", 0.08 * op, 0)
            elseif it.t == "note" then
                for li, line in ipairs(it.lines or { it.label }) do
                    cv:text(x0 + 14 * k, ry0 + 6 * k + (li - 1) * 17 * k, line, 12.5 * k, C.faint, op, 7)
                end
            else
                local hov = it.t ~= "info" and S.inside and S.mx >= x0 + pad and S.mx <= x1 - pad and S.my >= vis0 and S.my <= vis1
                if hov and S.kb_nav == false then top.focus = 1 for n, idx in ipairs(selectable) do if idx == i then top.focus = n end end kb_idx = i end
                local focused = (kb_idx == i) and (S.kb_nav or hov)
                if focused then cv:rect(x0 + pad, vis0, x1 - pad, vis1, "FFFFFF", 0.08 * op, 8 * k) end
                local cy = (ry0 + ry1) / 2
                local left = x0 + 18 * k
                if it.sel ~= nil then
                    if it.sel then cv:path(icons.path("check", x0 + 28 * k, cy, 18 * k), C.accent, op) end
                    left = x0 + 46 * k
                end
                local right = x1 - 16 * k
                if it.t == "sub" then
                    cv:path(icons.path("chevron", x1 - 24 * k, cy, 18 * k), C.dim, op)
                    right = x1 - 38 * k
                end
                if it.t == "toggle" then
                    local sw, sh = 36 * k, 20 * k
                    local sx1 = x1 - 18 * k
                    cv:rect(sx1 - sw, cy - sh / 2, sx1, cy + sh / 2, it.on and C.accent or "FFFFFF", it.on and op or 0.22 * op, sh / 2)
                    local kx = it.on and (sx1 - sh / 2) or (sx1 - sw + sh / 2)
                    cv:circle(kx, cy, sh / 2 - 3 * k, it.on and C.accent_ink or "FFFFFF", op)
                    right = sx1 - sw - 10 * k
                end
                if it.t == "step" then
                    local bw = 26 * k
                    local px1 = x1 - 14 * k
                    local plus = { px1 - bw, cy - bw / 2, px1, cy + bw / 2 }
                    local vw = max(ass.measure(it.val or "", 13.5 * k, true), 52 * k)
                    local minus = { px1 - bw - vw - 8 * k - bw, cy - bw / 2, px1 - bw - vw - 8 * k, cy + bw / 2 }
                    for n, r in ipairs({ minus, plus }) do
                        local bh = over(r[1], r[2], r[3], r[4])
                        cv:circle((r[1] + r[3]) / 2, cy, bw / 2, "FFFFFF", (bh and 0.2 or 0.09) * op)
                        cv:path(icons.path(n == 1 and "minus" or "plus", (r[1] + r[3]) / 2, cy, 16 * k), "FFFFFF", op)
                        add_hit("step-" .. i .. "-" .. n, r[1], r[2], r[3], r[4], n == 1 and it.dec or it.inc, { menu_item = true, keep = true, item = { label = it.label } })
                    end
                    local vx = (minus[3] + plus[1]) / 2
                    -- clicking the value resets, when the item says so
                    cv:text(vx, cy, it.val or "", 13.5 * k, C.text, op, 5, { bold = true })
                    if it.reset then add_hit("step-reset-" .. i, minus[3], ry0, plus[1], ry1, it.reset, { menu_item = true, keep = true, item = { label = it.label } }) end
                    right = minus[1] - 8 * k
                end
                if it.hint and it.t ~= "step" then
                    -- the label first, the hint gets what is left (at least a third of the row)
                    local lw = ass.measure(it.label, 15 * k, it.sel)
                    local hint = fit(it.hint, 13 * k, max((right - left) * 0.34, right - left - lw - 12 * k), false)
                    cv:text(right, cy, hint, 13 * k, C.dim, op, 6)
                    right = right - ass.measure(hint, 13 * k, false) - 12 * k
                end
                cv:text(left, cy, fit(it.label, 15 * k, right - left, it.sel), 15 * k, C.text, op, 4, { bold = it.sel })
                if it.t == "item" or it.t == "sub" or it.t == "toggle" then
                    add_hit("menu-" .. i, x0 + pad, vis0, x1 - pad, vis1, function() activate_row(it) end, { menu_item = true, item = it, idx = i })
                end
            end
        end
        y = y + hgt
    end
    -- scrollbar
    if max_scroll > 0 then
        local tr = by1 - by0
        local th = max(24 * k, tr * body_h / total)
        local ty = by0 + (tr - th) * (top.scroll / max_scroll)
        cv:rect(x1 - 6 * k, ty, x1 - 3.5 * k, ty + th, "FFFFFF", 0.25 * op, 2 * k)
    end
    S.menu_items, S.menu_selectable, S.menu_heights, S.menu_view = items, selectable, heights, body_h
    top.max_scroll = max_scroll
end

local function draw_help(cv, op)
    local k = S.k
    local rows = {
        { "Space / K", "Play or pause" }, { "Hold Space", "Play at 2x" }, { "Left / Right", "Seek 5 s" }, { "J / L", "Seek 10 s" }, { "Shift + Left / Right", "Seek 30 s" },
        { "Up / Down, wheel", "Volume" }, { "M", "Mute" }, { "F, double-click", "Fullscreen" }, { "Esc", "Close menu / leave fullscreen" },
        { "N / P", "Next / previous" }, { "[ ]  Backspace", "Slower / faster / normal speed" }, { ", .", "Step one frame (paused)" },
        { "A / C", "Cycle audio / subtitles" }, { "Z / X", "Subtitle delay -/+ 0.1 s" }, { "E", "Sound profile" },
        { "Tab / I", "Menu / information" }, { "G", "Episodes / playlist" }, { "S", "Screenshot" }, { "T", "Keep on top" }, { "Q", "Close the player" },
    }
    local pw, rh = 460 * k, 27 * k
    local ph = #rows * rh + 74 * k
    local x0, y0 = (S.w - pw) / 2, max(20 * k, (S.h - ph) / 2)
    cv:rect(x0, y0, x0 + pw, y0 + ph, C.panel, 0.98 * op, 14 * k)
    cv:text(x0 + 24 * k, y0 + 30 * k, "Keyboard shortcuts", 17 * k, C.text, op, 4, { bold = true })
    for i, r in ipairs(rows) do
        local y = y0 + 58 * k + (i - 0.5) * rh
        cv:text(x0 + 24 * k, y, r[1], 13.5 * k, C.text, op, 4, { bold = true })
        cv:text(x0 + pw - 24 * k, y, r[2], 13.5 * k, C.dim, op, 6)
    end
    S.hits[#S.hits + 1] = { id = "help-bg", x0 = 0, y0 = 0, x1 = S.w, y1 = S.h, fn = function() S.help = false end }
end

local function draw_info(cv, op)
    local k = S.k
    local lines = {}
    local vp = prop("video-params") or {}
    local ap = prop("audio-params") or {}
    local od = prop("osd-dimensions") or {}
    -- Only rows that have a real value are shown: an unknown figure is left out, never guessed.
    local function add(a, b) if b and b ~= "" then lines[#lines + 1] = { a, tostring(b) } end end
    local vcodec = prop("video-codec")
    if vp.w and vp.h then
        local fps = prop("container-fps")
        add("Video", string.format("%s  %dx%d%s", vcodec and vcodec:gsub(" %b()", "") or "?", vp.w, vp.h, fps and string.format("  %.3g fps", fps) or ""))
        local shown_w = (od.w and od.ml and od.mr) and (od.w - od.ml - od.mr) or nil
        if shown_w and vp.dw and vp.dw > 0 then
            add("Display", string.format("%dx%d window, video shown at %.0f%%", S.w, S.h, shown_w / vp.dw * 100))
        end
    end
    local vb, ab = prop("video-bitrate"), prop("audio-bitrate")
    if vb and vb > 0 then add("Bitrate", string.format("%.1f Mbit/s video%s", vb / 1e6, (ab and ab > 0) and string.format(", %d kbit/s audio", ab / 1000) or "")) end
    local hw = prop("hwdec-current")
    add("Decoder", (hw and hw ~= "no" and hw ~= "") and ("hardware (" .. hw .. ")") or "software")
    if ap.samplerate then
        local cur
        for _, t in ipairs(tracks("audio")) do if t.selected then cur = (track_label(t, "audio")) end end
        add("Audio", string.format("%s  %s  %d Hz%s", (prop("audio-codec-name") or "?"):upper(), ap["hr-channels"] or ap.channels or "?", ap.samplerate, cur and ("  " .. cur) or ""))
    end
    for _, p in ipairs(sound.profiles) do if p.id == prefs.sound then add("Sound", p.title) end end
    local spd = prop("speed")
    if spd and abs(spd - 1) > 0.001 then add("Speed", string.format("%.2fx", spd)) end
    local cs = prop("demuxer-cache-state")
    if cs and cs["cache-duration"] then
        local net = prop("demuxer-via-network")
        local parts = { string.format("%.0f s ahead", cs["cache-duration"]) }
        if cs["fw-bytes"] then parts[#parts + 1] = string.format("%.1f MB", cs["fw-bytes"] / 1048576) end
        local sp = prop("cache-speed")
        if net and sp and sp > 0 then parts[#parts + 1] = string.format("%.0f KB/s in", sp / 1024) end
        if cs.underrun then parts[#parts + 1] = "underrun" end
        add(net and "Network" or "Buffer", table.concat(parts, "  "))
    end
    local vo_drops, dec_drops = prop("frame-drop-count"), prop("decoder-frame-drop-count")
    if vo_drops or dec_drops then add("Dropped", string.format("%d display, %d decoder", vo_drops or 0, dec_drops or 0)) end
    add("Container", prop("file-format"))
    local st = thumbs.status()
    add("Previews", ({ ready = "ready", building = "building...", failed = "could not be made", unavailable = "not for this source" })[st])
    local pw = 340 * k
    local x1 = S.w - 24 * k
    local x0 = x1 - pw
    local y0 = 96 * k
    local rh = 22 * k
    cv:rect(x0, y0, x1, y0 + #lines * rh + 38 * k, "0A0B10", 0.86 * op, 10 * k)
    cv:text(x0 + 16 * k, y0 + 18 * k, "Playback information", 12 * k, C.faint, op, 4, { bold = true })
    for i, l in ipairs(lines) do
        local y = y0 + 34 * k + (i - 0.5) * rh
        cv:text(x0 + 16 * k, y, l[1], 12.5 * k, C.dim, op, 4)
        cv:text(x0 + 88 * k, y, l[2], 12.5 * k, C.text, op, 4)
    end
end

-- Behaviour that must not depend on the interface being on screen (the frame timer stops when it fades):
-- sleep timer, holding at the end when autoplay is off, auto-skipping a remembered intro. Runs 5 times a second.
local function background_logic()
    local t = now()
    local pos, dur = prop("time-pos"), duration()
    local sl = S.sleep
    if sl and sl.at then
        local left = sl.at - t
        if left <= 20 and left > 0 then
            sl.vol0 = sl.vol0 or (prop("volume") or 100)
            setp("volume", max(0, floor(sl.vol0 * left / 20)))
        elseif left <= 0 then
            if sl.vol0 then setp("volume", sl.vol0) end
            S.sleep = nil
            prefs.sleep = nil save_soon()
            setp("pause", true)
            toast("Sleep timer: paused. Good night!", { dur = 6 })
        end
    elseif sl and sl.eoe and dur and pos and pos >= dur - 1.2 then
        S.sleep = nil
        setp("pause", true)
        toast("Paused at the end (sleep timer)", { dur = 8 })
    end
    if S.held and dur and pos and pos < dur - 6 then S.held = false end     -- seeked back: hold again at the next end
    local nt = next_target()
    if nt and dur and pos and dur > 60 and pos >= dur - 1.5 and not S.held and (not prefs.autonext or S.autonext_off) then
        S.held = true
        setp("pause", true)
        toast("Autoplay is off - press Next (N) for " .. (nt.label or "the next episode"), { dur = 8 })
    end
    local sp = series_prefs(false)
    if sp and sp.autoskip and pos and not S.autoskipped then
        local o = skip_offer()
        if o and o.mark then S.autoskipped = true do_skip(o) toast("Skipped intro", { dur = 1.6 }) end
    end
end
mp.add_periodic_timer(0.2, diag.guard("background", background_logic))

-- The darkening behind the controls, drawn in mpv's OWN message layer (osd-msg1), which lies under this overlay and has its own
-- texture. mpv uploads a layer's bitmaps again whenever anything in that layer changes; as part of this overlay the two
-- full-width gradients were re-uploaded with every frame of every animation - several GB of pending uploads on a 3200x2000
-- screen (measured), which is enough to make a 16 GB machine, and the player, stop responding. Here they are uploaded only
-- while they fade. mpv lays that layer out in a 288-line coordinate space.
local scrim_now = ""
local function scrim(level, dim)
    local key = ""
    if level > 0 or dim then key = string.format("%d|%s|%d|%d", level, dim and "d" or "", S.w, S.h) end
    if key == scrim_now then return end
    scrim_now = key
    if key == "" then
        setp("osd-level", "0")
        setp("osd-msg1", "")
        return
    end
    local u = 288 / S.h
    local W, k = S.w * u + 60, S.k * u
    local function n(v) return string.format("%.1f", v) end
    local d
    if dim then
        d = string.format("m -60 -60 l %s -60 l %s 360 l -60 360", n(W), n(W))
    else
        d = string.format("m -60 -60 l %s -60 l %s %s l -60 %s m -60 %s l %s %s l %s 360 l -60 360",
            n(W), n(W), n(46 * k), n(46 * k), n(288 - 108 * k), n(W), n(288 - 108 * k), n(W))
    end
    local alpha = dim and 0.55 or 0.66 * level / 10
    -- \\ : osd-msg1 understands escape sequences, so a backslash is written twice
    local tags = string.format("{\\\\an7\\\\pos(0,0)\\\\bord0\\\\shad0\\\\blur%s\\\\1c&H000000&\\\\1a%s\\\\p1}", dim and "0" or n(30 * k), ass.alpha(alpha))
    setp("osd-msg1", "${osd-ass-cc/0}" .. tags .. d)
    setp("osd-level", "1")
end

local function render()
    local t = now()
    local dt = clamp(t - last_frame, 0.001, 0.2)
    last_frame = t
    S.w, S.h = prop("osd-width") or S.w, prop("osd-height") or S.h
    if S.w < 2 or S.h < 2 then return end
    local k = clamp(S.h / 760, 0.9, 2.8)
    S.k = k
    local w, h = S.w, S.h

    local paused = prop("pause")
    local seeking = prop("seeking")
    local pfc = prop("paused-for-cache")
    local pos = prop("time-pos")
    local dur = duration()
    local idle = t - S.last_move

    -- visibility of the control bars
    local want = (S.menu ~= nil) or S.drag ~= nil or paused or idle < 2.6 or S.help
    if S.mx >= 0 and S.inside and S.my > h - 150 * k and idle < 6 then want = true end
    if pos == nil then want = false end
    S.ui = eased(S.ui, want and 1 or 0, dt, want and 16 or 7)
    S.bar_h = eased(S.bar_h, (S.drag == "seek" or (S.inside and over(0, h - 110 * k, w, h - 54 * k))) and 1 or 0, dt, 18)
    -- the displayed volume glides to mpv's; nothing is kept that could go stale
    local toast_anim = false
    local vol_now = prop("volume") or 0
    local vol_shown = t < S.vol.till and not (S.vol_open > 0.5)      -- the open slider already shows it
    if vol_shown and S.vol.op < 0.02 then S.vol.fades = (S.vol.fades or 0) + 1 end
    S.vol.op = eased(S.vol.op, vol_shown and 1 or 0, dt, vol_shown and 22 or 9)
    if S.vol.v == nil or (S.vol.op < 0.02 and S.vol_open < 0.02) then S.vol.v = vol_now
    else S.vol.v = abs(S.vol.v - vol_now) < 0.2 and vol_now or S.vol.v + (vol_now - S.vol.v) * min(1, dt * 18) end
    local vol_want = (S.drag == "vol") or (S.vol_zone and S.inside and over(S.vol_zone[1], S.vol_zone[3], S.vol_zone[2], S.vol_zone[4]))
    S.vol_open = eased(S.vol_open, vol_want and 1 or 0, dt, 14)

    -- keep subtitles above the bar while it is showing
    local base = POS[clamp(prefs.sub.pos + 1, 1, #POS)]
    local ceiling = 100 - (132 * k) / h * 100            -- just above the controls
    local want_pos = floor((base - S.ui * max(0, base - min(base, ceiling))) * 2 + 0.5) / 2
    if want_pos ~= lift_applied then lift_applied = want_pos setp("sub-pos", want_pos) end

    S.hits = {}
    S.menu_cover = false
    local cv = ass.canvas()
    local ui = S.ui
    local mouse_h = hover_id()

    -- (1) menu geometry needs to exist before buttons test hover, so work out the cover rectangle first
    local ctrl_y = h - 42 * k
    local bar_y = h - 82 * k
    local gutter = clamp(w * 0.03, 16 * k, 36 * k)
    if S.menu and S.menu_rect and S.inside and inside({ S.menu_rect[1], S.menu_rect[2], S.menu_rect[3], S.menu_rect[4] }, S.mx, S.my) then S.menu_cover = true end

    -- (2) scrims
    scrim(floor(ui * 10 + 0.5), S.help)

    -- (3) title block + close button
    if ui > 0.01 then
        local title, sub = headline()
        local maxw = w - gutter * 2 - 90 * k
        cv:text(gutter, 30 * k, fit(title, 22 * k, maxw, true), 22 * k, C.text, ui, 7, { bold = true })
        if sub then cv:text(gutter, 30 * k + 30 * k, fit(sub, 14.5 * k, maxw, false), 14.5 * k, C.dim, ui, 7) end
        icon_button(cv, "close", "close", w - gutter - 18 * k, 38 * k, 40 * k, 22 * k, function() cmd("quit") end, "Close player (Q)", ui)
    end

    -- (4) seek bar
    local buffering = false
    if pos ~= nil and ui > 0.01 or S.drag == "seek" then
        local tw = ass.measure("0:00:00", 14 * k, true) + 2
        local lx0 = gutter
        local bx0, bx1 = gutter + tw + 14 * k, w - gutter - tw - 14 * k
        local shown = (S.drag == "seek" and S.drag_t) or pos or 0
        local frac = (dur and dur > 0) and clamp(shown / dur, 0, 1) or 0
        local thick = (4 + 3 * S.bar_h) * k
        local y0, y1 = bar_y - thick / 2, bar_y + thick / 2
        local force_h = (dur or 0) >= 3600
        cv:text(lx0, bar_y, fmt_time(shown, force_h), 14 * k, C.text, ui, 4, { bold = true })
        local rtext
        if dur then
            rtext = prefs.remaining and ("-" .. fmt_time(max(0, dur - shown), force_h)) or fmt_time(dur, force_h)
        else
            rtext = "live"
        end
        cv:text(w - gutter, bar_y, rtext, 14 * k, C.dim, ui, 6, { bold = true })
        add_hit("time-right", w - gutter - tw - 4 * k, bar_y - 14 * k, w - gutter, bar_y + 14 * k, function() prefs.remaining = not prefs.remaining save_soon() end,
            { tip = prefs.remaining and "Show total length" or "Show remaining time", cx = w - gutter - tw / 2, top = bar_y - 14 * k })
        -- track
        cv:rect(bx0, y0, bx1, y1, "FFFFFF", 0.22 * ui, thick / 2)
        -- buffered ranges
        local cs = prop("demuxer-cache-state")
        if cs and dur and dur > 0 and cs["seekable-ranges"] then
            for _, r in ipairs(cs["seekable-ranges"]) do
                local a, b = clamp(r.start / dur, 0, 1), clamp(r["end"] / dur, 0, 1)
                if b > a then cv:rect(bx0 + (bx1 - bx0) * a, y0, bx0 + (bx1 - bx0) * b, y1, "FFFFFF", 0.26 * ui, thick / 2) end
            end
        end
        -- progress
        local px = bx0 + (bx1 - bx0) * frac
        cv:rect(bx0, y0, max(px, bx0 + thick), y1, C.accent, ui, thick / 2)
        -- chapter ticks
        if dur and dur > 0 then
            for i, ch in ipairs(chapters()) do
                if i > 1 and ch.time > 0 and ch.time < dur then
                    local cx = bx0 + (bx1 - bx0) * ch.time / dur
                    cv:rect(cx - 1 * k, y0 - 1, cx + 1 * k, y1 + 1, "000000", 0.65 * ui, 0)
                end
            end
        end
        -- knob
        local kr = 7.5 * k * (0.35 + 0.65 * S.bar_h)
        if S.bar_h > 0.02 or S.drag == "seek" then cv:circle(px, bar_y, kr, "FFFFFF", ui) end
        S.bar = { x0 = bx0, x1 = bx1, y = bar_y }
        if S.can_seek ~= false then add_hit("seek", bx0 - 8 * k, bar_y - 16 * k, bx1 + 8 * k, bar_y + 16 * k, nil, { seek = true }) end
        -- hover / drag preview (a thumbnail when one can be had, always the time and the chapter)
        local hov_seek = S.can_seek ~= false and (S.drag == "seek") or (S.can_seek ~= false and not S.menu_cover and over(bx0 - 8 * k, bar_y - 16 * k, bx1 + 8 * k, bar_y + 16 * k))
        local thumb_wanted = false
        if hov_seek and dur and dur > 0 then
            thumbs.ensure(dur)
            local mx = clamp(S.mx, bx0, bx1)
            local tt = dur * (mx - bx0) / (bx1 - bx0)
            if S.drag == "seek" and S.drag_t then tt = S.drag_t end
            local label = fmt_time(tt, force_h)
            local ctitle
            local chs = chapters()
            for i = #chs, 1, -1 do if chs[i].time <= tt then ctitle = chs[i].title break end end
            local px2 = bx0 + (bx1 - bx0) * tt / dur
            local file, offset = thumbs.frame_at(tt, dur)
            local fw = max(ass.measure(label, 14 * k, true), ctitle and ass.measure(ctitle, 12 * k, false) or 0)
            local pw2, ph2 = fw + 22 * k, (ctitle and ctitle ~= "") and 46 * k or 30 * k
            local py1 = bar_y - 20 * k
            if file then
                local tw_, th_ = floor(thumbs.W * 1.2 * k), floor(thumbs.H * 1.2 * k)
                local bw = max(tw_, pw2)
                local cx2 = clamp(px2, bw / 2 + 6 * k, w - bw / 2 - 6 * k)
                local ty = floor(py1 - ph2 - 6 * k - th_)
                local tx = floor(clamp(cx2 - tw_ / 2, 6 * k, w - tw_ - 6 * k))
                local key_ = file .. "|" .. offset .. "|" .. tx .. "|" .. ty .. "|" .. tw_
                if S.thumb_key ~= key_ then
                    S.thumb_key = key_
                    mp.command_native({ name = "overlay-add", id = 1, x = tx, y = ty, file = file, offset = offset, fmt = "bgra",
                                        w = thumbs.W, h = thumbs.H, stride = thumbs.W * 4, dw = tw_, dh = th_ })
                end
                thumb_wanted = true
                -- the picture is drawn under the interface layer: a frame around it, the label below it
                local b = 1.5 * k
                cv:rect(tx - b, ty - b, tx + tw_ + b, ty, "FFFFFF", 0.9 * ui, 0)
                cv:rect(tx - b, ty + th_, tx + tw_ + b, ty + th_ + b, "FFFFFF", 0.9 * ui, 0)
                cv:rect(tx - b, ty, tx, ty + th_, "FFFFFF", 0.9 * ui, 0)
                cv:rect(tx + tw_, ty, tx + tw_ + b, ty + th_, "FFFFFF", 0.9 * ui, 0)
                local lx = clamp(px2, pw2 / 2 + 6 * k, w - pw2 / 2 - 6 * k)
                cv:rect(lx - pw2 / 2, py1 - ph2, lx + pw2 / 2, py1, "0A0B10", 0.92 * ui, 7 * k)
                if ctitle and ctitle ~= "" then
                    cv:text(lx, py1 - ph2 + 14 * k, label, 14 * k, C.text, ui, 5, { bold = true })
                    cv:text(lx, py1 - ph2 + 32 * k, ctitle, 12 * k, C.dim, ui, 5)
                else
                    cv:text(lx, py1 - ph2 / 2, label, 14 * k, C.text, ui, 5, { bold = true })
                end
            else
                local cx2 = clamp(px2, pw2 / 2 + 6 * k, w - pw2 / 2 - 6 * k)
                local building = thumbs.status() == "building"
                local extra = building and 16 * k or 0
                cv:rect(cx2 - max(pw2, building and 118 * k or 0) / 2, py1 - ph2 - extra, cx2 + max(pw2, building and 118 * k or 0) / 2, py1, "0A0B10", 0.92 * ui, 7 * k)
                if ctitle and ctitle ~= "" then
                    cv:text(cx2, py1 - ph2 + 14 * k - extra, label, 14 * k, C.text, ui, 5, { bold = true })
                    cv:text(cx2, py1 - ph2 + 32 * k - extra, ctitle, 12 * k, C.dim, ui, 5)
                else
                    cv:text(cx2, py1 - ph2 / 2 - extra, label, 14 * k, C.text, ui, 5, { bold = true })
                end
                if building then cv:text(cx2, py1 - 9 * k, "Preparing preview...", 11 * k, C.faint, ui, 5) end
            end
        end
        if not thumb_wanted and S.thumb_key then
            S.thumb_key = nil
            mp.command_native({ name = "overlay-remove", id = 1 })
        end
    end

    -- (5) control row
    local compact = w < 760
    local tiny = w < 560
    if ui > 0.01 and pos ~= nil then
        local box = 44 * k
        local ico = 24 * k
        local x = gutter + box / 2 - 6 * k
        icon_button(cv, "play", paused and "play" or "pause", x, ctrl_y, box, ico, toggle_pause, paused and "Play (Space)" or "Pause (Space)", ui)
        x = x + box
        if not tiny and S.can_seek ~= false then
            icon_button(cv, "back10", "back10", x, ctrl_y, box, ico, function() seek_by(-skip_s()) end, "Back " .. skip_s() .. " s (J)", ui)
            cv:text(x, ctrl_y + 1.5 * k, tostring(skip_s()), 7.5 * k, "FFFFFF", ui * 0.95, 5, { bold = true })
            x = x + box
            icon_button(cv, "fwd10", "fwd10", x, ctrl_y, box, ico, function() seek_by(skip_s()) end, "Forward " .. skip_s() .. " s (L)", ui)
            cv:text(x, ctrl_y + 1.5 * k, tostring(skip_s()), 7.5 * k, "FFFFFF", ui * 0.95, 5, { bold = true })
            x = x + box
        end
        if prev_target() then icon_button(cv, "prev", "prev", x, ctrl_y, box, ico, go_prev, "Previous (P)", ui) x = x + box end
        local nt = next_target()
        if nt then icon_button(cv, "next", "next", x, ctrl_y, box, ico, go_next, "Next: " .. (nt.label ~= "" and nt.label or "next item") .. " (N)", ui) x = x + box end
        -- volume: icon + slider that unfolds on hover
        local vol, muted = prop("volume") or 0, prop("mute")
        local vname = (muted or vol <= 0) and "volume_mute" or (vol < 50 and "volume_low" or "volume_high")
        icon_button(cv, "mute", vname, x, ctrl_y, box, ico, toggle_mute, muted and "Unmute (M)" or "Mute (M)", ui)
        local sx0 = x + box / 2 + 2 * k
        local sw = 96 * k * S.vol_open
        if not compact then
            S.vol_zone = { x - box / 2, sx0 + 96 * k + 10 * k, ctrl_y - box / 2, ctrl_y + box / 2 }
            if sw > 4 * k then
                local f = clamp(((S.drag == "vol" and S.drag_v) or (muted and 0 or S.vol.v or vol)) / VOL_MAX, 0, 1)
                local ty0, ty1 = ctrl_y - 2 * k, ctrl_y + 2 * k
                cv:rect(sx0, ty0, sx0 + sw, ty1, "FFFFFF", 0.25 * ui * S.vol_open, 2 * k)
                cv:rect(sx0, ty0, sx0 + sw * f, ty1, "FFFFFF", ui * S.vol_open, 2 * k)
                cv:circle(sx0 + sw * f, ctrl_y, 6 * k, "FFFFFF", ui * S.vol_open)
                -- a tick at 100 %
                cv:rect(sx0 + sw * (100 / 130) - 0.5 * k, ctrl_y - 6 * k, sx0 + sw * (100 / 130) + 0.5 * k, ctrl_y - 3 * k, "FFFFFF", 0.4 * ui * S.vol_open, 0)
            end
            S.vol_slider = { sx0, sx0 + 96 * k, ctrl_y }
            add_hit("vol-slider", sx0 - 6 * k, ctrl_y - 16 * k, sx0 + 96 * k + 6 * k, ctrl_y + 16 * k, nil, { vol = true })
        else
            S.vol_zone, S.vol_slider = nil, nil
        end

        -- right group, from the edge inwards
        local rx = w - gutter + 2 * k
        local function rbtn(id, name, fn, tip, active)
            icon_button(cv, id, name, rx - box / 2, ctrl_y, box, ico, fn, tip, ui, { active = active })
            rx = rx - box
        end
        rbtn("fs", prop("fullscreen") and "fullscreen_exit" or "fullscreen", toggle_fullscreen, "Fullscreen (F)")
        rbtn("settings", "settings", function() open_menu(build_settings, "settings") end, "Settings (Tab)", S.menu and S.menu.id == "settings")
        if not compact then rbtn("sound", "sound", function() open_menu(build_sound, "sound") end, "Sound profile (E)", prefs.sound ~= "original") end
        rbtn("subs", "subtitles", function() open_menu(menu_subs, "subs") end, "Subtitles (C)", prop("sid") ~= false and prop("sid") ~= nil)
        if ctx and #ctx.list > 1 and not tiny then rbtn("episodes", "episodes", open_episodes, (ctx.kind == "playlist" and "Playlist" or "Episodes") .. " (G)") end
        if #tracks("audio") > 1 or compact == false then rbtn("audio", "audio", function() open_menu(menu_audio, "audio") end, "Audio (A)", S.menu and S.menu.id == "audio") end
        if not compact then
            local spd = prop("speed") or 1
            text_button(cv, "speed", spd == 1 and "1x" or speed_text(spd), rx - 4 * k, ctrl_y, 30 * k, 14 * k, function() open_menu(menu_speed, "speed") end, "Playback speed ([ ])", ui, { active = spd ~= 1 })
        end
    end

    -- (6) skip chapter / up next cards
    if pos ~= nil and not S.menu then
        local offer = skip_offer()
        local y = bar_y - 38 * k - (ui > 0.5 and 0 or -30 * k)
        local right = w - gutter
        local sh = 40 * k
        local op_card = (offer and offer.t0 and (pos - offer.t0) < 8) and 1 or ui
        local ycard = ui > 0.05 and (bar_y - 30 * k) or (h - 60 * k)
        if offer and op_card > 0.02 and not S.help then
            local label = offer.label
            local tw = ass.measure(label, 15 * k, true)
            local bw = tw + 40 * k
            local x0b = right - bw
            local hov = over(x0b, ycard - sh, right, ycard)
            cv:rect(x0b, ycard - sh, right, ycard, hov and "FFFFFF" or "F2F4F8", op_card * 0.96, 6 * k)
            cv:text((x0b + right) / 2, ycard - sh / 2, label, 15 * k, "0B0C10", op_card, 5, { bold = true })
            add_hit("skip", x0b, ycard - sh, right, ycard, function() do_skip(offer) end, { tip = nil })
            ycard = ycard - sh - 12 * k
        end
        local nt = next_target()
        if nt and dur and dur > 90 and pos > dur - 30 and not S.help then
            local auto = prefs.autonext and not S.autonext_off
            local cw, ch = 316 * k, 90 * k
            local x0b = right - cw
            cv:rect(x0b, ycard - ch, right, ycard, "0A0B10", 0.92, 8 * k)
            cv:text(x0b + 16 * k, ycard - ch + 18 * k, "UP NEXT", 11 * k, C.accent, 1, 4, { bold = true })
            cv:text(x0b + 16 * k, ycard - ch + 40 * k, nt.label ~= "" and nt.label or "Next", 15 * k, C.text, 1, 4, { bold = true })
            local status = auto and string.format("Starts in %d s", max(0, math.ceil(dur - pos))) or "Autoplay is off"
            cv:text(x0b + 16 * k, ycard - 20 * k, status, 12 * k, C.dim, 1, 4)
            -- buttons, right to left: Play now, then Cancel while a countdown runs
            local function btn(id, label, x_right, primary, fn)
                local bw = ass.measure(label, 13 * k, true) + 24 * k
                local bx0, by0, by1 = x_right - bw, ycard - 34 * k, ycard - 8 * k
                local hov = over(bx0, by0, x_right, by1)
                cv:rect(bx0, by0, x_right, by1, primary and (hov and "FFFFFF" or "F2F4F8") or "FFFFFF", primary and 1 or (hov and 0.2 or 0.1), 5 * k)
                cv:text((bx0 + x_right) / 2, (by0 + by1) / 2, label, 13 * k, primary and "0B0C10" or C.text, 1, 5, { bold = true })
                add_hit(id, bx0, by0, x_right, by1, fn, {})
                return bx0
            end
            local nx = btn("upnext", "Play now", right - 12 * k, true, go_next)
            if auto then btn("upnext-cancel", "Stay", nx - 8 * k, false, function() S.autonext_off = true toast("Autoplay cancelled for this episode") end) end
        end
    end

    -- (7) menu
    S.menu_op = S.menu and eased(S.menu_op, 1, dt, 20) or 0
    if S.menu then
        local under = #S.hits
        render_menu(cv, bar_y - 28 * k, S.menu_op)
        -- The panel swallows clicks that miss every row. Hit-testing walks the list from the END: the panel goes below its own
        -- rows (above them no row could be clicked) and above everything drawn before it (the close button lies under a tall panel).
        local panel = add_hit("menu-panel", S.menu_rect[1], S.menu_rect[3], S.menu_rect[2], S.menu_rect[4], nil, { menu_item = true })
        table.remove(S.hits)
        table.insert(S.hits, under + 1, panel)
    else
        S.menu_rect = nil
    end

    -- (8) centre feedback: buffering, flash, seek flash
    local stalled = false
    if pos ~= nil then
        if S.last_pos ~= pos then S.last_pos, S.last_pos_change = pos, t end
        stalled = (not paused) and (pfc or seeking or (t - S.last_pos_change > 0.7 and (dur or 1) > 0))
    end
    if S.switching then
        -- Another episode was asked for: the launcher finds a source and opens it in a new window, which can take
        -- a while. Say so for as long as it takes, with the launcher's own progress when it sends it.
        local sw = S.switching
        cv:rect(0, 0, w, h, "000000", 0.7)
        spinner(cv, w / 2, h / 2 - 10 * k, 24 * k, 0.95)
        cv:text(w / 2, h / 2 + 44 * k, "Loading " .. sw.label, 17 * k, C.text, 0.98, 5, { bold = true })
        local line = sw.line or "Finding a source..."
        if not sw.heard and t - sw.t0 > 20 then
            line = "Still working on it. Close this window to give up."
        end
        cv:text(w / 2, h / 2 + 72 * k, line, 14 * k, C.dim, 0.95, 5)
        cv:text(w / 2, h / 2 + 96 * k, string.format("%ds", floor(t - sw.t0)), 13 * k, C.dim, 0.8, 5)
        buffering = true
    elseif pos == nil then
        -- opening: nothing decoded yet
        spinner(cv, w / 2, h / 2, 22 * k, 0.9)
        cv:text(w / 2, h / 2 + 52 * k, "Opening...", 15 * k, C.dim, 0.9, 5)
        if S.opening_since and t - S.opening_since > 8 then
            cv:text(w / 2, h / 2 + 78 * k, "The source is slow to answer. Press Q or close the window to give up.", 13 * k, C.dim, 0.9, 5)
        end
        buffering = true
    elseif stalled then
        S.buffering_since = S.buffering_since or t
        if t - S.buffering_since > 0.35 then
            buffering = true
            spinner(cv, w / 2, h / 2, 24 * k, 0.95)
            local cs = prop("cache-buffering-state")
            local line = S.recovering or (cs and cs < 100 and ("Buffering " .. floor(cs) .. "%") or "Buffering...")
            cv:text(w / 2, h / 2 + 54 * k, line, 15 * k, C.text, 0.95, 5, { bold = true })
            if t - S.buffering_since > 10 then
                cv:text(w / 2, h / 2 + 80 * k, "Your connection seems slow. Still loading...", 13 * k, C.dim, 0.9, 5)
            end
        end
    else
        S.buffering_since = nil
    end

    if S.flash then
        local a = (t - S.flash.t0) / 0.55
        if a >= 1 then S.flash = nil else
            local op = (1 - a) * 0.95
            local r = 36 * k * (1 + a * 0.35)
            cv:circle(w / 2, h / 2, r, "0A0B10", op * 0.7)
            cv:path(icons.path(S.flash.icon, w / 2, h / 2, 34 * k * (1 + a * 0.2)), "FFFFFF", op)
        end
    end
    if S.seekflash then
        -- a soft disc on that side, three chevrons lit one after the other, the total below; fades in and out
        local sf = S.seekflash
        local a = (t - sf.t0) / 0.9
        if a >= 1 then S.seekflash = nil else
            local fade_in = math.min(1, (t - sf.born) / 0.12)
            local op = fade_in * (a < 0.6 and 1 or (1 - (a - 0.6) / 0.4) ^ 1.4)
            local cx, cy = sf.dir < 0 and w * 0.2 or w * 0.8, h / 2
            local grow = 1 + 0.08 * math.min(1, (t - sf.t0) / 0.25)
            cv:circle(cx, cy, 58 * k * grow, "0A0B10", 0.42 * op)
            local ring = math.min(1, (t - sf.t0) / 0.4)                      -- the press itself: a ring that widens and fades
            if ring < 1 then cv:circle(cx, cy, 58 * k * (0.6 + 0.5 * ring), "FFFFFF", 0.1 * (1 - ring) * op) end
            local sz, gap = 8 * k, 13 * k
            for i = 0, 2 do
                local order = sf.dir > 0 and i or 2 - i
                local phase = ((t - sf.born) / 0.6 - order / 3) % 1
                local lit = 0.3 + 0.7 * math.max(0, 1 - phase * 3)
                local x = cx + (i - 1) * gap
                local d = sf.dir
                local pts = { { x - d * sz * 0.45, cy - 12 * k - sz * 0.8 }, { x + d * sz * 0.45, cy - 12 * k }, { x - d * sz * 0.45, cy - 12 * k + sz * 0.8 } }
                cv:path(ass.stroke(pts, 2.4 * k), "F5F3EF", op * lit)
            end
            cv:text(cx, cy + 16 * k, sf.text, 14 * k, C.text, op, 5, { bold = true })
        end
    end

    -- (9) toast (top centre)
    if S.hold then pill(cv, w / 2, (54 + 44 * S.vol.op) * k, speed_text(S.hold.fast) .. " speed", 15 * k, 1)
    elseif S.toast then
        local a, left = t - S.toast.t0, S.toast.till - t
        if left <= 0 then S.toast = nil else
            local op = min(1, a / 0.12, left / 0.3)
            pill(cv, w / 2, (54 + 44 * S.vol.op) * k + (1 - op) * -6 * k, S.toast.text, 15 * k, op)
            toast_anim = a < 0.12 or left < 0.35
        end
    end
    if S.vol.op > 0.004 then volume_pill(cv, w / 2, 54 * k + (1 - S.vol.op) * -6 * k, S.vol.op) end

    -- (10) overlays: stats, help
    if S.info and not S.menu then draw_info(cv, 1) end
    if S.help then draw_help(cv, 1) end

    -- (11) tooltip
    local hh = hover_id()
    local tip_id = hh and hh.tip and hh.id or nil
    if tip_id ~= S.tip_id then S.tip_id, S.tip_since = tip_id, t end
    if hh and hh.tip and not S.drag and not S.menu_cover then draw_tooltip(cv, hh, ui) end

    if S.sleep and ui > 0.01 then
        local txt = S.sleep.at and string.format("Sleep timer  %s", fmt_time(max(0, S.sleep.at - t))) or ("Sleep timer  end of " .. sleep_unit())
        cv:text(w - gutter, 72 * k, txt, 12.5 * k, C.dim, ui, 6, { bold = true })
    end

    local data = cv:data()
    if data ~= S.drawn or overlay.res_x ~= w or overlay.res_y ~= h then
        overlay.res_x, overlay.res_y, overlay.data = w, h, data
        overlay:update()
        S.drawn = data
        S.updates = (S.updates or 0) + 1
    end
    S.dirty = false

    -- Is anything still moving? (30 frames a second only then; a panel or a page at rest is redrawn when something changes
    -- and five times a second for its read-outs.)
    local function moving(v, to) return abs(v - to) > 0.004 end
    S.animating = moving(S.ui, want and 1 or 0) or toast_anim or S.flash or S.seekflash or buffering or S.drag
        or (S.bar_h > 0.004 and S.bar_h < 0.996) or (S.menu and moving(S.menu_op, 1))
        or (S.vol_open > 0.004 and S.vol_open < 0.996) or (S.vol.op > 0.004 and S.vol.op < 0.996) or (S.vol.op > 0 and S.vol.v ~= vol_now)
        or (tip_id and t - S.tip_since < 0.5)
    S.visible = ui > 0.01 or S.switching or S.menu or S.toast or S.hold or S.flash or S.seekflash or buffering or S.info or S.help or S.vol.op > 0.004 or t < S.vol.till
end

-- ================================================================================================ frame scheduling

local last_render = 0
local function tick()
    local t = now()
    if S.dirty or S.animating or (S.visible and t - last_render > 0.2) then
        last_render = t
        render()
    end
    if not S.visible and not S.animating then
        timer:stop()
        overlay:remove()
        S.drawn = nil
        scrim(0, false)
        if S.thumb_key then S.thumb_key = nil mp.command_native({ name = "overlay-remove", id = 1 }) end
        lift_applied = nil
        setp("sub-pos", POS[clamp(prefs.sub.pos + 1, 1, #POS)])
    end
end

request = function()
    S.dirty = true
    if timer and not timer:is_enabled() then
        last_frame = now() - 1 / 30            -- the first frame after a rest must not count the rest as elapsed time
        timer:resume()
    end
end

timer = mp.add_periodic_timer(1 / 30, diag.guard("frame", tick))

-- ================================================================================================ input

local function note_activity()
    S.last_move = now()
end

local function on_mouse_pos(_, mp_)
    if type(mp_) ~= "table" then return end
    local px, py = mp_.x, mp_.y
    local moved = (px ~= S.mx or py ~= S.my)
    S.mx, S.my, S.inside = px, py, mp_.hover ~= false
    if moved then
        note_activity()
        S.kb_nav = false
        if S.drag == "seek" and S.bar then
            local dur = duration()
            if dur then
                local f = clamp((S.mx - S.bar.x0) / (S.bar.x1 - S.bar.x0), 0, 1)
                S.drag_t = f * dur
                if now() - S.last_seek_cmd > 0.12 then
                    S.last_seek_cmd = now()
                    cmd("seek", tostring(S.drag_t), "absolute+keyframes")
                end
            end
        elseif S.drag == "vol" and S.vol_slider then
            local f = clamp((S.mx - S.vol_slider[1]) / (S.vol_slider[2] - S.vol_slider[1]), 0, 1)
            S.drag_v = f * VOL_MAX
            S.vol.v = S.drag_v
            set_volume(S.drag_v)
        end
    end
    request()
end

mp.observe_property("mouse-pos", "native", diag.guard("mouse-pos", on_mouse_pos))

local function point_hit()
    S.hits = S.hits or {}
    return hover_id()
end

local MENU_BUTTONS = { settings = true, sound = true, subs = true, audio = true, speed = true, episodes = true }

local mouse_button
mouse_button = function(e)
    if diag.debug_enabled() then
        local h0 = hover_id()
        diag.debug("mouse", string.format("%s at %.0f,%.0f over=%s pressed=%s menu=%s", tostring(e.event), S.mx, S.my, h0 and h0.id or "-", tostring(S.pressed), tostring(S.menu ~= nil)))
    end
    if e.event == "press" then      -- scripted clicks (the `mouse` command) arrive as one event
        mouse_button({ event = "down" })
        mouse_button({ event = "up" })
        return
    end
    if e.event == "down" or e.event == "up" then
        -- the observer may lag a click that follows a move immediately: read the position itself
        local mpos = prop("mouse-pos")
        if type(mpos) == "table" then S.mx, S.my, S.inside = mpos.x, mpos.y, mpos.hover ~= false end
    end
    if e.event == "down" then
        S.pressed = nil
        note_activity()
        local h = point_hit()
        if S.help then S.help = false request() return end
        if h then
            S.pressed = h.id
            if h.seek then
                S.drag = "seek"
                local dur = duration()
                if dur and S.bar then
                    S.drag_t = clamp((S.mx - S.bar.x0) / (S.bar.x1 - S.bar.x0), 0, 1) * dur
                    S.last_seek_cmd = now()
                    cmd("seek", tostring(S.drag_t), "absolute+keyframes")
                end
            elseif h.vol and S.vol_slider then
                S.drag = "vol"
                local f = clamp((S.mx - S.vol_slider[1]) / (S.vol_slider[2] - S.vol_slider[1]), 0, 1)
                S.drag_v = f * VOL_MAX
                S.vol.v = S.drag_v
                set_volume(S.drag_v)
            end
            -- any control that is not part of the menu closes it (the buttons that open menus decide for themselves)
            if S.menu and not h.menu_item and not MENU_BUTTONS[h.id] then close_menu() end
        elseif S.menu then
            S.pressed = "menu-outside"
        else
            S.pressed = "video"
        end
        request()
    elseif e.event == "up" then
        local h = point_hit()
        local pressed = S.pressed
        S.pressed = nil
        if S.drag == "seek" then
            local t = S.drag_t
            S.drag, S.drag_t = nil, nil
            if t and not e.canceled then cmd("seek", tostring(t), "absolute+exact") end
        elseif S.drag == "vol" then
            S.drag, S.drag_v = nil, nil
        elseif pressed == "menu-outside" then
            close_menu()
        elseif pressed == "video" then
            -- a click on the picture; the sound of a double click is handled by MBTN_LEFT_DBL
            if not S.menu then
                -- remember the state before the FIRST click of a possible double click: a real double click delivers two clicks
                -- AND a double-click event, so "undo one toggle" is not enough to leave playback as it was
                local t = now()
                if not S.last_video_click or t - S.last_video_click > 0.6 then S.first_pause = prop("pause") end
                S.last_video_click = t
                toggle_pause()
                S.flash = { t0 = now(), icon = prop("pause") and "play" or "pause" }
            end
        elseif h and h.id == pressed and h.fn and not e.canceled then
            h.fn()
        end
        request()
    end
end

mp.add_forced_key_binding("MBTN_LEFT", "wt-click", diag.guard("mouse", mouse_button), { complex = true })
mp.add_forced_key_binding("MBTN_LEFT_DBL", "wt-dblclick", diag.guard("mouse", function()
    local mpos = prop("mouse-pos")
    if type(mpos) == "table" then S.mx, S.my, S.inside = mpos.x, mpos.y, mpos.hover ~= false end
    local h = point_hit()
    if h or S.menu then
        -- mpv reports a quick second click as a double click: on a control it is simply another click (-10 s, -10 s ...)
        mouse_button({ event = "press" })
    else
        toggle_fullscreen()
        -- the clicks of the pair paused/resumed: put playback back the way it was before the pair
        -- (after a beat: the second click's own press/release may arrive before or after the double-click event)
        local want = S.first_pause
        if want ~= nil and now() - (S.last_video_click or -10) < 1.0 then
            mp.add_timeout(0.4, function() setp("pause", want and true or false) end)
        end
    end
end))
mp.add_forced_key_binding("MBTN_RIGHT", "wt-context", diag.guard("mouse", function()
    if S.menu then close_menu() else open_menu(build_settings, "settings") end
end))

local function wheel(dir)
    return function()
        note_activity()
        if S.menu and S.menu_rect and over(S.menu_rect[1], S.menu_rect[3], S.menu_rect[2], S.menu_rect[4]) then
            local top = S.menu[#S.menu]
            top.scroll = clamp(top.scroll - dir * 56 * S.k, 0, top.max_scroll or 0)
        else
            set_volume((prop("volume") or 0) + dir * 5)
        end
        request()
    end
end
mp.add_forced_key_binding("WHEEL_UP", "wt-wheel-up", diag.guard("wheel", wheel(1)), { repeatable = true })
mp.add_forced_key_binding("WHEEL_DOWN", "wt-wheel-down", diag.guard("wheel", wheel(-1)), { repeatable = true })

-- Menu keyboard navigation: arrows/enter while a menu is open, otherwise the normal player keys.
local function menu_key(name)
    return function()
        local top = S.menu and S.menu[#S.menu]
        if not top then return false end
        S.kb_nav = true
        note_activity()
        local sel = S.menu_selectable or {}
        local items = S.menu_items or {}
        local it = items[sel[top.focus]]
        if name == "up" then top.focus = clamp(top.focus - 1, 1, max(1, #sel))
        elseif name == "down" then top.focus = clamp(top.focus + 1, 1, max(1, #sel))
        elseif name == "enter" then
            if it then
                if it.t == "sub" then push_menu(it.menu)
                elseif it.t == "step" then if it.inc then it.inc() end
                else activate_row(it) end
            end
        elseif name == "left" then
            if it and it.t == "step" and it.dec then it.dec() else pop_menu() end
        elseif name == "right" then
            if it and it.t == "step" and it.inc then it.inc() elseif it and it.t == "sub" then push_menu(it.menu) end
        elseif name == "back" then pop_menu() end
        -- keep the focused row visible
        local hh = 38 * S.k
        local row_y = 0
        for i = 1, #items do
            if i == sel[top.focus] then break end
            row_y = row_y + ((S.menu_heights or {})[i] or hh)
        end
        local view = S.menu_view or 300
        if row_y < top.scroll then top.scroll = row_y elseif row_y + hh > top.scroll + view then top.scroll = row_y + hh - view end
        request()
        return true
    end
end

-- Keys that must act differently with a menu open are bound once and dispatch on state.
-- Custom shortcuts: <data>\mpv\wt-keys.json, { "wt-pause": "p", "wt-fs": ["f", "F11"], ... } (action names in docs\PLAYER.md).
local user_keys = {}
do
    local fh = io.open(utils.join_path(state_dir, "wt-keys.json"), "rb")
    if fh then
        local t = utils.parse_json(fh:read("*a") or "")
        fh:close()
        if type(t) == "table" then user_keys = t else msg.warn("wt-keys.json is not a JSON object; ignored") end
    end
end

local function key(name, fn_menu, fn_play, opts)
    local chosen = user_keys[name[2]] or name[1]
    local list = type(chosen) == "table" and chosen or { chosen }
    for i, kname in ipairs(list) do
        if type(kname) == "string" then
            mp.add_forced_key_binding(kname, i == 1 and name[2] or (name[2] .. "#" .. i), diag.guard("key " .. name[2], function()
                note_activity()
                if diag.debug_enabled() then diag.debug("key", name[2] .. (S.menu and " (menu open)" or "")) end
                if S.help and kname ~= "?" and kname ~= "h" then S.help = false request() return end
                if S.menu and fn_menu then fn_menu() else fn_play() end
                request()
            end), opts or {})
        end
    end
end

local rep = { repeatable = true }
-- Holding Space plays at double speed until it is let go (a paused video plays meanwhile); a tap is play / pause. The
-- tap acts on release, so that a hold never pauses first. This speed is not the show's remembered one (see S.hold below).
local HOLD_AFTER_S = 0.3
local hold_timer
local function hold_begin()
    hold_timer = nil
    S.hold = { speed = prop("speed") or 1, paused = prop("pause") }
    S.hold.fast = S.hold.speed < 2 and 2 or min(4, S.hold.speed * 1.5)
    setp("speed", S.hold.fast)
    if S.hold.paused then setp("pause", false) end
    request()
end

local function hold_end()
    local h = S.hold
    S.hold = nil
    setp("speed", h.speed)
    if h.paused then setp("pause", true) end
    request()
end

local function space_key(e)
    if e.event == "repeat" then return end
    note_activity()
    if hold_timer then
        hold_timer:kill()
        hold_timer = nil
        if e.event == "up" and not e.canceled then toggle_pause() end
    elseif S.hold then
        hold_end()
    end
    if e.event == "up" then request() return end
    if S.help then S.help = false
    elseif e.event == "press" then toggle_pause()
    elseif e.event == "down" then hold_timer = mp.add_timeout(HOLD_AFTER_S, diag.guard("hold", hold_begin)) end
    request()
end

mp.add_forced_key_binding("SPACE", "wt-pause", diag.guard("key wt-pause", space_key), { complex = true })
key({ "k", "wt-pause-k" }, nil, toggle_pause)
key({ "PLAYPAUSE", "wt-mediapp" }, nil, toggle_pause)
key({ "LEFT", "wt-left" }, menu_key("left"), function() seek_by(-5) end, rep)
key({ "RIGHT", "wt-right" }, menu_key("right"), function() seek_by(5) end, rep)
key({ "UP", "wt-up" }, menu_key("up"), function() set_volume((prop("volume") or 0) + 5) end, rep)
key({ "DOWN", "wt-down" }, menu_key("down"), function() set_volume((prop("volume") or 0) - 5) end, rep)
key({ "ENTER", "wt-enter" }, menu_key("enter"), toggle_fullscreen)
key({ "KP_ENTER", "wt-kpenter" }, menu_key("enter"), toggle_fullscreen)
key({ "BS", "wt-backspace" }, menu_key("back"), function() setp("speed", 1) toast("Normal speed", { dur = 1.2 }) end)
key({ "ESC", "wt-esc" }, function() if #S.menu > 1 then pop_menu() else close_menu() end end, function()
    if S.info then S.info = false
    elseif prop("fullscreen") then setp("fullscreen", false) end
end)
key({ "j", "wt-j" }, nil, function() seek_by(-skip_s()) end, rep)
key({ "l", "wt-l" }, nil, function() seek_by(skip_s()) end, rep)
key({ "Shift+LEFT", "wt-sleft" }, nil, function() seek_by(-30) end, rep)
key({ "Shift+RIGHT", "wt-sright" }, nil, function() seek_by(30) end, rep)
key({ "m", "wt-mute" }, nil, toggle_mute)
key({ "f", "wt-fs" }, nil, toggle_fullscreen)
key({ "n", "wt-next" }, nil, go_next)
key({ "p", "wt-prev" }, nil, go_prev)
local function chapter_step(d)
    return function()
        if #chapters() == 0 then toast("No chapters") else cmd("add", "chapter", tostring(d)) end
    end
end
key({ "PGDWN", "wt-chnext" }, nil, chapter_step(1))
key({ "PGUP", "wt-chprev" }, nil, chapter_step(-1))
key({ "[", "wt-slower" }, nil, function() set_speed((prop("speed") or 1) - 0.25) end, rep)
key({ "]", "wt-faster" }, nil, function() set_speed((prop("speed") or 1) + 0.25) end, rep)
key({ ",", "wt-framestep-back" }, nil, function() cmd("frame-back-step") end, rep)
key({ ".", "wt-framestep" }, nil, function() cmd("frame-step") end, rep)
key({ "a", "wt-audio" }, nil, function() cycle_track("audio") end)
key({ "c", "wt-subs" }, nil, function() cycle_track("sub") end)
key({ "z", "wt-subdelay-" }, nil, function() cmd("add", "sub-delay", "-0.1") toast(fmt_delay(prop("sub-delay")) .. " subtitle delay", { dur = 1.2 }) end, rep)
key({ "x", "wt-subdelay+" }, nil, function() cmd("add", "sub-delay", "0.1") toast(fmt_delay(prop("sub-delay")) .. " subtitle delay", { dur = 1.2 }) end, rep)
key({ "e", "wt-sound" }, nil, function()
    local order = {}
    for i, p in ipairs(sound.profiles) do order[i] = p.id end
    local idx = 1
    for i, id in ipairs(order) do if id == prefs.sound then idx = i end end
    local nxt = order[idx % #order + 1]
    prefs.sound = nxt applied_af = nil apply_sound() save_soon()
    for _, p in ipairs(sound.profiles) do if p.id == nxt then toast("Sound: " .. p.title) end end
end)
key({ "TAB", "wt-menu" }, close_menu, function() open_menu(build_settings, "settings") end)
key({ "i", "wt-info" }, nil, function() S.info = not S.info end)
key({ "g", "wt-episodes" }, nil, open_episodes)
key({ "I", "wt-info2" }, nil, function() S.info = not S.info end)
key({ "s", "wt-shot" }, nil, screenshot)
key({ "t", "wt-top" }, nil, function() set_ontop(not S.ontop) end)
local function toggle_help()
    S.help = not S.help
    if S.help then S.menu = nil end
end
key({ "?", "wt-help" }, nil, toggle_help)
key({ "h", "wt-help2" }, nil, toggle_help)
key({ "NEXT", "wt-medianext" }, nil, go_next)
key({ "PREV", "wt-mediaprev" }, nil, go_prev)
key({ "F11", "wt-f11" }, nil, toggle_fullscreen)
key({ "VOLUME_UP", "wt-volup" }, nil, function() set_volume((prop("volume") or 0) + 5) end, rep)
key({ "VOLUME_DOWN", "wt-voldown" }, nil, function() set_volume((prop("volume") or 0) - 5) end, rep)
key({ "MUTE", "wt-mutekey" }, nil, toggle_mute)
-- Closing (Q, the window's close button, Alt+F4) is bound in input.conf, not here: mpv then quits by itself even if this script
-- is busy or has failed. Only a custom key for it (wt-keys.json) is bound here.
if user_keys["wt-quit"] then key({ "q", "wt-quit" }, nil, function() cmd("quit") end) end

-- ================================================================================================ lifecycle

local function on_window_change()
    request()
end
mp.observe_property("osd-width", "native", on_window_change)
mp.observe_property("osd-height", "native", on_window_change)
mp.observe_property("pause", "bool", function(_, v)
    if v ~= nil and S.ready then S.last_move = now() end
    request()
end)
mp.observe_property("fullscreen", "bool", function(_, v)
    if v ~= nil and S.ready then prefs.fullscreen = v save_soon() end
    request()
end)
-- (not while the sleep timer is fading the sound out: the player may end during the fade and the next one must not start quiet)
-- Any change of volume or mute shows the indicator, whoever made it; the first value reported after start is not a change.
local vol_seen, mute_seen
mp.observe_property("volume", "number", function(_, v)
    if v == nil then return end
    if S.ready and not (S.sleep and S.sleep.vol0) then
        if vol_seen ~= nil and vol_seen ~= v then
            prefs.volume = v
            save_soon()
            show_volume()
        end
    end
    vol_seen = v
    request()
end)
mp.observe_property("speed", "number", function(_, v)
    if diag.debug_enabled() then diag.debug("speed", string.format("observed %s ready=%s armed=%s show=%s", tostring(v), tostring(S.ready), tostring(S.speed_armed), tostring(series_key()))) end
    if v and S.ready and S.speed_armed and not S.hold and series_key() then     -- not the initial value, not before the saved one is applied
        local sp = series_prefs(true)
        local nv = abs(v - 1) > 0.001 and v or nil
        if sp.speed ~= nv then sp.speed = nv save_soon() end
    end
    request()
end)
mp.observe_property("mute", "bool", function(_, v)
    if v == nil then return end
    if S.ready and mute_seen ~= nil and mute_seen ~= v then
        prefs.mute = v
        save_soon()
        show_volume()
    end
    mute_seen = v
    request()
end)
mp.observe_property("audio-params", "native", function() apply_sound() end)
mp.observe_property("track-list", "native", function() request() end)
mp.observe_property("chapter", "number", function() request() end)
mp.observe_property("seeking", "bool", function() request() end)
mp.observe_property("paused-for-cache", "bool", function() request() end)

local function seen_on_command_line(name)
    -- true when the launcher (anime-sh, a user's local.conf, watch.ps1) already chose this option
    local v = mp.get_property_native("options/" .. name)
    return v ~= nil and v ~= "" and v ~= "auto" and not (type(v) == "table" and #v == 0)
end

-- A stream can take long to open, and mpv has no window until it is open: nothing to see and nothing to close, so a stalled
-- open could only be ended from Task Manager. After a moment the window comes up with "Opening...", and an open that never
-- finishes ends the player with mpv's own "could not be opened" exit code, so a launcher can try another source.
local OPEN_WINDOW_S, OPEN_LIMIT_S = 0.8, tonumber(mp.get_opt("wt_player-open_limit")) or 60
local open_window, open_limit
local function stop_open_timers()
    if open_window then open_window:kill() open_window = nil end
    if open_limit then open_limit:kill() open_limit = nil end
end

mp.register_event("start-file", diag.guard("start-file", function()
    stop_open_timers()
    S.opening_since = now()
    S.menu, S.help, S.drag, S.drag_t, S.drag_v, S.pressed, S.recovering = nil, false, nil, nil, nil, nil, nil
    open_window = mp.add_timeout(OPEN_WINDOW_S, diag.guard("open", function()
        if S.opening_since and not prop("vo-configured") then
            setp("force-window", "immediate")
            request()
        end
    end))
    open_limit = mp.add_timeout(OPEN_LIMIT_S, diag.guard("open", function()
        if not S.opening_since then return end
        diag.warn("player", string.format("the source did not open within %d s", OPEN_LIMIT_S))
        if (mp.get_property_number("playlist-count", 1) or 1) > 1 then cmd("playlist-next", "force") else cmd("quit", "2") end
    end))
    request()
end))
mp.register_event("end-file", function() stop_open_timers() S.opening_since = nil end)

-- YouTube now and then refuses (403) a stream address yt-dlp has just handed out; asking again gets a good one. So a
-- YouTube video that fails to open (at the start, after a quality change, or mid-way) is opened again once at the same
-- moment before the player gives up. The hook holds the player until then, so it does not quit in between.
local yt_again = { path = nil, pos = 0, failed = false, tries = 0, at = 0 }
mp.observe_property("time-pos", "number", function(_, v) if v and v > 0 then yt_again.pos = v end end)
mp.register_event("start-file", function()
    local path = mp.get_property("path") or ""
    if path ~= yt_again.path then yt_again = { path = path, pos = 0, failed = false, tries = 0, at = 0 } end
end)
mp.register_event("end-file", function(e) yt_again.failed = e.reason == "error" end)
mp.add_hook("on_after_end_file", 50, function()
    local path = yt_again.path or ""
    if not yt_again.failed or not path:match("^https://www%.youtube%.com/") then return end
    if now() - yt_again.at > 120 then yt_again.tries = 0 end
    if yt_again.tries >= 1 then return end
    yt_again.tries, yt_again.at, yt_again.failed = yt_again.tries + 1, now(), false
    local js = mp.get_opt("wt-ytjs")               -- the first try ran without the JS engine (faster): this one has it
    if js and js ~= "" then mp.commandv("change-list", "ytdl-raw-options", "append", "js-runtimes=" .. js) end
    msg.info("YouTube video did not open; asking again at " .. string.format("%.1f", yt_again.pos))
    mp.commandv("loadfile", path, "replace", "-1", string.format("start=%.2f", yt_again.pos))
end)

-- A connection too slow for the quality: like YouTube's "Auto", go down to one it can keep up with. Judged by one long
-- wait for data or several short ones; a wait right after a seek is expected and does not count.
local yt_slow = { stalls = {}, seeked = 0, stepped = 0, timer = nil }
local function yt_step_down()
    local path = mp.get_property("path") or ""
    local yt = youtube_info()
    if not yt or not yt.height or yt_manual[path] or now() - yt_slow.stepped < 20 then return end
    local speed = mp.get_property_number("cache-speed", 0)      -- bytes a second, while it fills as fast as it can
    local pick
    for _, q in ipairs(yt.qualities) do                          -- best first
        if q.h < yt.height and q.h >= 360 then
            pick = q                                             -- the lowest allowed, unless one fits
            if q.tbr > 0 and q.tbr * 125 <= speed * 0.7 then break end
        end
    end
    if not pick then return end
    yt_slow.stepped, yt_slow.stalls = now(), {}
    prefs.yt_auto = { h = pick.h, t = os.time() }
    save_soon()
    msg.info(string.format("slow connection (%d KB/s): %dp -> %dp", speed / 1024, yt.height, pick.h))
    yt_open(pick.id, yt.lang_count > 1 and yt.lang or nil)
    toast("Slow connection: now " .. pick.h .. "p", { dur = 2.5 })
end
mp.register_event("seek", function() yt_slow.seeked = now() end)
mp.observe_property("paused-for-cache", "bool", function(_, waiting)
    if yt_slow.timer then yt_slow.timer:kill() yt_slow.timer = nil end
    if not waiting or not (mp.get_property("path") or ""):match("^https://www%.youtube%.com/") then return end
    yt_slow.timer = mp.add_timeout(6, diag.guard("slow", yt_step_down))
    if now() - yt_slow.seeked < 4 then return end
    local recent = { now() }
    for _, t in ipairs(yt_slow.stalls) do if now() - t < 60 then recent[#recent + 1] = t end end
    yt_slow.stalls = recent
    if #recent >= 3 then yt_step_down() end
end)

-- SponsorBlock: parts of a YouTube video to pass over (sponsor messages, self-promotion, "subscribe" reminders), from
-- the website as script-opts wt-skips="start/end/label;...". Each is passed once per opening: going back shows it.
local skips = {}
for part in (mp.get_opt("wt-skips") or ""):gmatch("[^;]+") do
    local a, b, label = part:match("^([%d.]+)/([%d.]+)/(.+)$")
    if a then skips[#skips + 1] = { a = tonumber(a), b = tonumber(b), label = label } end
end
if #skips > 0 then
    mp.register_event("start-file", function() for _, k in ipairs(skips) do k.done = false end end)
    mp.observe_property("time-pos", "number", function(_, v)
        if not v or mp.get_property_bool("seeking") then return end
        for _, k in ipairs(skips) do
            if not k.done and v >= k.a and v < k.b - 1 then
                k.done = true
                msg.info(string.format("skipping %s %.1f-%.1f", k.label, k.a, k.b))
                mp.commandv("seek", string.format("%.2f", k.b), "absolute")
                toast(k.label .. " skipped")
                return
            end
        end
    end)
end

-- What this source offers, written once per file: the first thing to read when a control "does nothing".
local function describe_capabilities()
    local kind, host = diag.describe_source()
    diag.set_context({ src = kind })
    local n_a, n_s = #tracks("audio"), #tracks("sub")
    local seekable, partial = prop("seekable"), prop("partially-seekable")
    S.can_seek = (seekable or partial) and true or false
    diag.info("player", string.format("loaded: source=%s%s format=%s duration=%s seekable=%s chapters=%d audio=%d subtitles=%d nav=%s mpv=%s",
        kind, host and (" host=" .. host) or "", tostring(prop("file-format")), prop("duration") and string.format("%.0f", prop("duration")) or "unknown",
        tostring(S.can_seek), #chapters(), n_a, n_s, ctx and ctx.kind or "none", tostring(prop("mpv-version"))))
    if not S.can_seek then diag.cap("seek", "source is not seekable: seek bar and skip buttons are disabled") end
    if not prop("duration") then diag.cap("seek", "source has no duration: progress shows 'live', remaining time is unavailable") end
    if #chapters() == 0 then diag.cap("chapters", "no chapter metadata: chapter ticks and chapter skip are unavailable") end
    if n_a == 0 then diag.cap("audio", "no audio track: sound profiles and audio menu have nothing to act on") end
    if not ctx then diag.cap("nav", "no episode navigation (the launcher did not offer it and there is no playlist)") end
    if kind == "hls" or kind == "dash" then diag.cap("thumbs", "seek-bar previews: not for adaptive streams") end
    if not thumbs.available() then diag.cap("thumbs", "seek-bar previews: no ffmpeg") end
    -- validate the playback context a launcher supplied
    if ident and ident.nav == "goto" and not ctx then diag.warn("nav", "the launcher offered episode navigation but the episode range is unusable (episode/last/episodes)") end
end

mp.register_event("file-loaded", diag.guard("file-loaded", function()
    stop_open_timers()
    S.opening_since = nil
    S.last_move = now()
    S.last_pos, S.last_pos_change = nil, now()
    applied_af = nil
    rebuild_nav()
    describe_capabilities()
    apply_sound()
    S.autonext_off, S.held, S.autoskipped = false, false, false
    local sp = series_prefs(false)
    if diag.debug_enabled() then diag.debug("prefs", string.format("this show: key=%s speed=%s options/speed=%s", tostring(series_key()), tostring(sp and sp.speed), tostring(mp.get_property_native("options/speed")))) end
    if sp and sp.speed and (mp.get_property_native("options/speed") or 1) == 1 then setp("speed", sp.speed) end
    S.speed_armed = true
    local pos = prop("time-pos")
    local asked = tonumber((mp.get_property("options/start") or ""):match("^%+?(%d+%.?%d*)$") or "")
    if asked and asked > 30 and S.can_seek == false then toast("Playing from the beginning", { dur = 6 })
    elseif pos and pos > 5 and not recover.reloading() then toast("Resumed at " .. fmt_time(pos), { dur = 2.6 }) end
    request()
end))

-- Playback that has stopped for lack of data and gets none: reopen the source where it was (recover.lua).
recover.start({
    log = diag, guard = diag.guard,
    status = function(text) S.recovering = text request() end,
    notify = function(text) toast(text, { dur = 5 }) end,
})

mp.register_event("shutdown", function()
    thumbs.stop()
    if save_timer then save_now() end          -- only what is still unsaved: two players closing must not overwrite each other
    if diag.counts.warn > 0 or diag.counts.error > 0 then
        diag.info("player", string.format("closing: %d warning(s), %d error(s) in this session", diag.counts.warn, diag.counts.error))
    end
end)

-- Initial state. Order matters: window options first, then audio/subtitle defaults (launcher choices always win).
setp("osc", "no")
setp("osd-bar", "no")
setp("osd-level", "0")
-- A control channel for the tracker's process management (player_ctl.py): one pipe per player, named after its pid, only when
-- the launcher did not open one of its own (anime-sh does).
if (mp.get_property("input-ipc-server") or "") == "" then
    setp("input-ipc-server", "\\\\.\\pipe\\watchtracker-mpv-" .. tostring(utils.getpid()))
end
setp("cursor-autohide", "2400")
setp("volume", clamp(prefs.volume or 100, 0, 130))
setp("mute", prefs.mute and true or false)
if prefs.fullscreen then setp("fullscreen", true) end
do   -- this show's remembered languages first, then the global ones; launcher choices (command line) always win
    local sp = series_prefs(false) or {}
    local alang, slang = sp.alang or prefs.alang, sp.slang or prefs.slang
    if alang and not seen_on_command_line("alang") then setp("alang", alang) end
    if slang and not seen_on_command_line("slang") then setp("slang", slang) end
end
thumbs.init(root, os.getenv("WATCHTRACKER_DATA_DIR") and utils.join_path(state_dir, "thumbs") or utils.join_path(utils.join_path(root, "cache"), "mpv/thumbs"))
apply_sub_style()
do   -- a timed sleep timer set in an earlier player (the previous episode) carries on
    local sl = prefs.sleep
    if type(sl) == "table" and tonumber(sl["until"]) and sl["until"] > os.time() then
        S.sleep = { at = now() + (sl["until"] - os.time()), label = sl.label or "timer" }
        diag.info("sleep", string.format("sleep timer carried over from the previous player: %d s left", sl["until"] - os.time()))
    elseif sl ~= nil then
        prefs.sleep = nil
    end
end
S.ready = true
diag.info("init", string.format("wt-player ready (config %s, mpv %s, log %s)", "portable_config", tostring(mp.get_property("mpv-version")),
    diag.debug_enabled() and "debug" or "normal"))
request()

-- A launcher that starts mpv through someone else (the website's MovieBox / hub-site player: the bridge launches it) hands
-- its episode list over IPC instead of the command line: user-data/wt/nav = { nav = "goto", items, current, title, subtitle }.
-- A launcher's own command-line navigation (anime-sh) is never replaced.
local launcher_nav = ident and ident.nav == "goto"
mp.observe_property("user-data/wt/nav", "native", function(_, v)
    if type(v) ~= "table" or launcher_nav then return end
    ident = ident or {}
    for k, val in pairs(v) do ident[k] = val end
    rebuild_nav()
    diag.info("nav", string.format("episode list from the launcher: %d item(s), current %s", ctx and #ctx.list or 0, tostring(v.current)))
    if request then request() end
end)

-- Feedback for Next / Previous / an episode picked in the menu while the launcher swaps the episode: user-data/wt/goto
-- is the request (nav.lua), user-data/wt/switch the launcher's progress ("Finding a source...", or "failed:<why>").
nav.on_ask = function(n)
    local item = ctx and ctx.list and ctx.list[nav.index_of(ctx, n) or 0]
    S.switching = { label = item and item.label or ("episode " .. floor(n)), t0 = now() }
    S.toast = nil
    diag.info("nav", "asked the launcher for item " .. tostring(n))
    if request then request() end
end
mp.observe_property("user-data/wt/goto", "native", function(_, v)
    -- Withdrawn by the launcher (it could not open that one, or it was this one): no more loading card.
    if (v == nil or v == "") and S.switching then S.switching = nil if request then request() end end
end)
mp.observe_property("user-data/wt/switch", "native", function(_, v)
    if type(v) ~= "string" then return end
    if not v or v == "" or not S.switching then return end
    if v:sub(1, 7) == "failed:" then
        S.switching = nil
        mp.set_property("user-data/wt/goto", "")
        toast("This episode could not be played. Please try again.", { dur = 7 })
        diag.warn("nav", "the launcher could not open it: " .. v:sub(8))
    else
        S.switching.line, S.switching.heard = v, true
    end
    if request then request() end
end)

-- Test hook: `script-message-to wt_player wt-state` logs the interface state (used by tests/mpvui).
mp.register_script_message("wt-state", function()
    msg.info(string.format("STATE switching=%s switch_line=%s", tostring(S.switching ~= nil), (tostring(S.switching and S.switching.line or nil):gsub(" ", "_"))))
    msg.info(string.format("STATE thumb=%s thumb_key=%s sleep=%s held=%s autonext_off=%s", tostring(thumbs.status()), tostring(S.thumb_key), tostring(S.sleep and (S.sleep.at and "timed" or "eoe")), tostring(S.held), tostring(S.autonext_off)))
    msg.info(string.format("STATE ui=%.2f visible=%s animating=%s buffering_since=%s menu=%s pfc=%s pause=%s hits=%d w=%d h=%d k=%.2f info=%s help=%s aspect=%s ontop=%s can_seek=%s sleep_left=%s menu_depth=%d warns=%d errors=%d",
        S.ui, tostring(S.visible), tostring(S.animating), tostring(S.buffering_since), tostring(S.menu ~= nil),
        tostring(prop("paused-for-cache")), tostring(prop("pause")), #S.hits, S.w, S.h, S.k,
        tostring(S.info and true or false), tostring(S.help and true or false), tostring(S.aspect or "fit"), tostring(S.ontop), tostring(S.can_seek),
        S.sleep and S.sleep.at and string.format("%.0f", S.sleep.at - now()) or "none", S.menu and #S.menu or 0, diag.counts.warn, diag.counts.error))
    msg.info(string.format("STATE menu_id=%s vol_op=%.2f vol_v=%.1f vol_fades=%d toast=%s updates=%d recovering=%s", tostring(S.menu and S.menu.id), S.vol.op, S.vol.v or -1,
        S.vol.fades or 0, tostring(S.toast ~= nil), S.updates or 0, tostring(S.recovering ~= nil)))
end)

-- Test/diagnostic hook: `script-message-to wt_player wt-hits` logs every clickable rectangle of the last frame as one JSON
-- line ("HITS {...}"), so a test can click a control by name at its real position instead of guessing coordinates.
mp.register_script_message("wt-hits", function()
    local out = {}
    for _, h in ipairs(S.hits or {}) do
        out[#out + 1] = { id = h.id, x0 = floor(h.x0), x1 = floor(h.x1), y0 = floor(h.y0), y1 = floor(h.y1), tip = h.tip,
                          label = h.item and h.item.label or nil }
    end
    msg.info("HITS " .. utils.format_json({ w = S.w, h = S.h, k = S.k, hits = out }))
end)

-- Test hook: `script-message-to wt_player wt-sleep <seconds>` starts a timed sleep timer of that length.
mp.register_script_message("wt-sleep", function(sec)
    S.sleep = { at = now() + (tonumber(sec) or 30), label = "test" }
    request()
end)
