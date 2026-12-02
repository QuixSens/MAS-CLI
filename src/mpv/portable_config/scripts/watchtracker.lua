--[[
watchtracker.lua - playback observer for the portable watch tracker.

Runs inside every bundled mpv process, whichever way it was started (directly,
through watch.ps1, anime-sh or MovieBox-TUI), and appends one JSON object per
line to a spool file that belongs to this mpv instance alone:

    <project>\data\spool\<instance-id>.jsonl

The Python tracker ingests those lines into SQLite. This script never touches
the database, never opens a network socket, and shares no endpoint with other
mpv processes, so concurrent players cannot interfere with each other.

What it measures, per played file ("session"):
  * position checkpoints, at most one per checkpoint_interval while playing
    and immediately on pause/seek/speed/end/shutdown;
  * active viewing time: wall time that passes while the file is actually
    playing (not paused, not stalled on the cache, not seeking);
  * natural-playback segments: media-time intervals traversed by playback
    itself. A seek closes the current segment, so skipped content is never
    part of any segment.

Each line carries the instance id, the session id and a per-instance sequence
number, which is what makes ingestion idempotent.
--]]

local mp = require 'mp'
local utils = require 'mp.utils'
local options = require 'mp.options'
local msg = require 'mp.msg'

local FORMAT = 1

local o = {
    enabled = true,
    spool_dir = "",
    checkpoint_interval = 1.0,
    autostart = true,
    identity = "",   -- base64url(JSON) supplied by a launcher (anime-sh, watch.ps1)
    source = "",     -- launcher label, e.g. "cli"
}
options.read_options(o, "watchtracker")
if not o.enabled then
    msg.info("disabled by watchtracker-enabled=no")
    return
end

---------------------------------------------------------------------------
-- paths

local function strip_sep(p)
    return (p:gsub("[/\\]+$", ""))
end

local function parent(p)
    local dir = utils.split_path(strip_sep(p))
    return strip_sep(dir)
end

local function join(a, b)
    return utils.join_path(a, b)
end

-- portable_config -> mpv -> vendor -> project root
local cfgdir = strip_sep(mp.command_native({"expand-path", "~~/"}) or "")
local root = parent(parent(parent(cfgdir)))
local root_ok = utils.file_info(join(root, "src/watchtracker_main.py")) ~= nil

-- Environment overrides (used by the test suite to isolate a run without
-- changing the command line it is testing). Explicit script-opts win.
local env_spool = os.getenv("WATCHTRACKER_SPOOL_DIR")
local env_autostart = os.getenv("WATCHTRACKER_AUTOSTART")
if env_autostart == "0" or env_autostart == "no" then o.autostart = false end
if os.getenv("WATCHTRACKER_TEST_HEADLESS") == "1" then
    mp.set_property("vo", "null")
    mp.set_property("ao", "null")
end

local spool_dir = o.spool_dir
if spool_dir == "" and env_spool and env_spool ~= "" then
    spool_dir = env_spool
end
if spool_dir == "" then
    if root_ok then
        spool_dir = join(root, "data/spool")
    else
        spool_dir = join(cfgdir, "watchtracker-spool")
    end
end

---------------------------------------------------------------------------
-- wall clock with millisecond resolution
--
-- os.time() has one-second resolution and mp.get_time() is monotonic with an
-- arbitrary origin. Anchor the monotonic clock to the instant os.time() ticks
-- over, which pins wall time to within the polling period (~20 ms).

--
-- Every event records the monotonic time it was captured and is stamped with
-- wall time when written, so events captured before the anchor exists (the
-- first second of a process) still get accurate timestamps: the writer holds
-- them until the anchor is set, for at most ANCHOR_WAIT seconds.

local wall0 = os.time()
local mono0 = mp.get_time()
local script_start = mono0
local anchored = false
local anchor_timer
local ANCHOR_WAIT = 1.2
local flush_pending   -- defined with the writer below

local function wall_ms_at(mono)
    return math.floor((wall0 + (mono - mono0)) * 1000 + 0.5)
end

local function start_anchor()
    local seen = os.time()
    if anchor_timer then anchor_timer:kill() end
    anchor_timer = mp.add_periodic_timer(0.02, function()
        local now = os.time()
        if now ~= seen then
            wall0 = now
            mono0 = mp.get_time()
            anchored = true
            anchor_timer:kill()
            if flush_pending then flush_pending() end
        elseif not anchored and mp.get_time() - script_start > ANCHOR_WAIT then
            -- Timer starved (should not happen): stop waiting, write as is.
            if flush_pending then flush_pending() end
        end
    end)
end
start_anchor()
-- Re-anchor occasionally so clock adjustments do not accumulate over a long
-- session.
mp.add_periodic_timer(600, start_anchor)

---------------------------------------------------------------------------
-- identifiers

local pid = utils.getpid()
math.randomseed(os.time() + pid * 7919 + math.floor((mp.get_time() % 1) * 1000000))

local function rand_hex(n)
    local t = {}
    for i = 1, n do
        t[i] = string.format("%x", math.random(0, 15))
    end
    return table.concat(t)
end

local iid = os.date("!%Y%m%dT%H%M%SZ") .. "-" .. pid .. "-" .. rand_hex(8)
local spool_path = join(spool_dir, iid .. ".jsonl")

---------------------------------------------------------------------------
-- spool writer

local fh = nil
local pending = {}
local seq = 0
local made_dir = false
local MAX_PENDING = 20000

local function finite(x)
    if type(x) ~= "number" then return x end
    if x ~= x or x == math.huge or x == -math.huge then return nil end
    return x
end

flush_pending = function(force)
    if #pending == 0 then return true end
    if not anchored and not force and mp.get_time() - script_start < ANCHOR_WAIT then
        return false   -- hold the first events until wall time is anchored
    end
    if not fh then
        fh = io.open(spool_path, "ab")
        if not fh and not made_dir then
            made_dir = true
            mp.command_native({
                name = "subprocess", playback_only = false,
                args = {"cmd.exe", "/d", "/c", "mkdir", (spool_dir:gsub("/", "\\"))},
            })
            fh = io.open(spool_path, "ab")
        end
        if not fh then
            msg.warn("cannot open spool file " .. spool_path .. "; keeping events in memory")
            return false
        end
    end
    local lines = {}
    for i, item in ipairs(pending) do
        item.fields.w = wall_ms_at(item.mono)
        item.fields.wa = anchored
        local line, err = utils.format_json(item.fields)
        if line then
            lines[#lines + 1] = line
        else
            msg.warn("could not encode event " .. tostring(item.fields.t) .. ": " .. tostring(err))
        end
    end
    local ok = fh:write(table.concat(lines, "\n") .. "\n")
    if ok then
        fh:flush()
        pending = {}
        return true
    end
    fh:close()
    fh = nil
    return false
end

local function emit(kind, fields)
    seq = seq + 1
    fields.fmt = FORMAT
    fields.t = kind
    fields.seq = seq
    fields.iid = iid
    for k, v in pairs(fields) do fields[k] = finite(v) end
    pending[#pending + 1] = { fields = fields, mono = mp.get_time() }
    if #pending > MAX_PENDING then
        table.remove(pending, 1)
    end
    flush_pending()
end

---------------------------------------------------------------------------
-- small helpers

local b64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
local b64map = {}
for i = 1, 64 do b64map[b64:sub(i, i)] = i - 1 end
b64map["+"] = 62
b64map["/"] = 63

local function b64decode(s)
    s = s:gsub("[=%s]", "")
    local out, bits, nbits = {}, 0, 0
    for i = 1, #s do
        local v = b64map[s:sub(i, i)]
        if v == nil then return nil end
        bits = bits * 64 + v
        nbits = nbits + 6
        if nbits >= 8 then
            nbits = nbits - 8
            local p = 2 ^ nbits
            out[#out + 1] = string.char(math.floor(bits / p) % 256)
            bits = bits % p
        end
    end
    return table.concat(out)
end

local function clip(s, n)
    if type(s) ~= "string" then return s end
    if #s > n then return s:sub(1, n) end
    return s
end

-- Keep only the parts of a URL that identify content; drop credentials,
-- signed tokens and every query parameter not on a short allowlist. The
-- tracker sanitizes again on ingest; this keeps secrets out of the spool too.
local URL_KEEP = { v = true, list = true, index = true, id = true, ep = true,
                   episode = true, season = true, s = true, e = true }

local function sanitize_locator(p)
    if type(p) ~= "string" then return nil, false end
    local scheme, rest = p:match("^(%a[%w+.-]*)://(.*)$")
    if not scheme then return p, false end
    scheme = scheme:lower()
    if scheme ~= "http" and scheme ~= "https" and scheme ~= "rtmp" and scheme ~= "rtsp"
        and scheme ~= "ytdl" then
        return p, false
    end
    local dropped = rest:find("#", 1, true) ~= nil
    rest = (rest:gsub("#.*$", ""))
    local authority, path_q = rest:match("^([^/?]*)(.*)$")
    if authority:find("@", 1, true) then
        dropped = true
        authority = (authority:gsub("^.*@", ""))   -- user:password@
    end
    local path, query = path_q:match("^([^?]*)%??(.*)$")
    local kept = {}
    if query and query ~= "" then
        for pair in query:gmatch("[^&]+") do
            local k = pair:match("^([^=]*)")
            if k and URL_KEEP[k:lower()] then
                kept[#kept + 1] = pair
            else
                dropped = true
            end
        end
    end
    local out = scheme .. "://" .. authority:lower() .. (path or "")
    if #kept > 0 then out = out .. "?" .. table.concat(kept, "&") end
    return out, dropped
end

---------------------------------------------------------------------------
-- launcher-supplied identity

local identity = nil
local identity_raw = nil
if o.identity ~= "" then
    local decoded = b64decode(o.identity)
    if decoded then
        identity = utils.parse_json(decoded)
    end
    if type(identity) ~= "table" then
        identity = nil
        identity_raw = clip(o.identity, 2000)
        msg.warn("watchtracker-identity could not be decoded")
    end
end

local mb = nil
local mb_state_file = mp.get_opt("moviebox-state_file")
if mp.get_opt("moviebox-subject_id") then
    mb = {
        src = "moviebox",
        provider = mp.get_opt("moviebox-provider") or "",
        subject_id = mp.get_opt("moviebox-subject_id") or "",
        season = tonumber(mp.get_opt("moviebox-season") or "0") or 0,
        episode = tonumber(mp.get_opt("moviebox-episode") or "0") or 0,
    }
end

local source, launcher
if mb then
    source, launcher = "moviebox", "moviebox"
elseif identity and type(identity.src) == "string" then
    source, launcher = identity.src, identity.src
elseif o.source ~= "" then
    source, launcher = "mpv", o.source
else
    source, launcher = "mpv", "direct"
end

-- The launcher identity describes the file it asked mpv to open. It is used
-- for sessions until the first one that actually loaded media has ended, so a
-- playlist redirect still gets it but a later, unrelated file does not.
local identity_consumed = false
-- The source it was asked to open: reopening that very source (wt-player reconnecting a stalled stream) is the same item.
local identity_path = nil

---------------------------------------------------------------------------
-- playback state

local paused = false
local pfc = false          -- paused-for-cache
local speed = 1.0
local S = nil              -- current session

local function playing()
    return S ~= nil and S.loaded and S.restarted and not paused and not pfc
        and not S.in_seek and not S.eof_reached
end

local function mark_dirty()
    if S and S.seg then
        S.dirty[S.seg[1]] = true
    end
end

local function close_segment()
    if S and S.seg then
        mark_dirty()
        S.closed[S.seg[1]] = { S.seg[1], S.seg[2], S.seg[3] }
        S.seg = nil
    end
end

local function extend_segment(a, b)
    if not S.seg then
        S.segidx = S.segidx + 1
        S.seg = { S.segidx, a, b }
    else
        S.seg[3] = b
    end
    mark_dirty()
end

-- Re-arm the active-time clock from the current position (after a pause,
-- stall or seek) without crediting the time that passed in between.
local function rearm()
    if not S then return end
    S.last_pos = mp.get_property_number("time-pos")
    S.last_t = mp.get_time()
end

local function disarm()
    if not S then return end
    S.last_t = nil
end

local function on_time_pos(_, v)
    if not S or v == nil then return end
    local now = mp.get_time()
    if playing() and S.last_t ~= nil and S.last_pos ~= nil then
        local dt = now - S.last_t
        local adv = v - S.last_pos
        local expected = dt * speed
        if dt >= 0 and dt < 5 and adv >= -0.05 and adv <= expected * 1.5 + 0.25 then
            S.active = S.active + dt
            if adv > 0 then
                S.media = S.media + adv
                extend_segment(S.last_pos, v)
            end
        else
            -- A jump the seek events did not explain (e.g. a stalled decoder
            -- or a backend-side skip): not natural playback.
            close_segment()
        end
    end
    S.pos = v
    if playing() then
        S.last_pos = v
        S.last_t = now
    end
end

local function segments_payload()
    local list = {}
    for idx, _ in pairs(S.dirty) do
        local seg = S.closed[idx]
        if not seg and S.seg and S.seg[1] == idx then
            seg = { S.seg[1], S.seg[2], S.seg[3] }
        end
        if seg then
            list[#list + 1] = { seg[1], finite(seg[2]), finite(seg[3]) }
        end
    end
    table.sort(list, function(a, b) return a[1] < b[1] end)
    S.dirty = {}
    S.closed = {}
    return list
end

local function checkpoint(force, kind)
    if not S or not S.loaded then return end
    local pos = mp.get_property_number("time-pos")
    if pos == nil then pos = S.pos end
    local dirty = next(S.dirty) ~= nil
    if not force and pos == S.w_pos and paused == S.w_paused and pfc == S.w_pfc
        and speed == S.w_speed and S.dur == S.w_dur and not dirty then
        return
    end
    local sg = segments_payload()
    local ev = {
        sid = S.sid, pos = pos, dur = S.dur, spd = speed, p = paused,
        pfc = pfc, act = S.active, med = S.media,
    }
    if #sg > 0 then ev.sg = sg end
    emit(kind or "cp", ev)
    S.w_pos, S.w_paused, S.w_pfc, S.w_speed, S.w_dur = pos, paused, pfc, speed, S.dur
end

---------------------------------------------------------------------------
-- MovieBox-TUI seed metadata
--
-- MovieBox writes the title/type/year of what it launched into its state file
-- (in parallel with spawning mpv), so it is read lazily and retried.

local mb_meta_tries = 0
local mb_meta_done = (mb == nil or not mb_state_file)

local function try_moviebox_meta()
    if mb_meta_done or not S then return end
    mb_meta_tries = mb_meta_tries + 1
    if mb_meta_tries > 120 then mb_meta_done = true return end
    local f = io.open(mb_state_file, "rb")
    if not f then return end
    local content = f:read("*a")
    f:close()
    local data = content and utils.parse_json(content)
    if type(data) ~= "table" or type(data.title) ~= "string" or data.title == "" then
        return
    end
    mb_meta_done = true
    emit("meta", {
        sid = S.sid, src = "moviebox", title = clip(data.title, 500),
        stype = tonumber(data.stype), release_year = clip(tostring(data.release_year or ""), 16),
    })
end

---------------------------------------------------------------------------
-- events

local function new_session()
    S = {
        sid = iid .. "-" .. rand_hex(6),
        loaded = false, restarted = false, in_seek = false, eof_reached = false,
        active = 0, media = 0, segidx = 0, seg = nil, dirty = {}, closed = {},
        pos = nil, last_pos = nil, last_t = nil, dur = nil, title = nil,
    }
end

mp.register_event("start-file", function()
    if S then
        -- start-file without end-file should not happen, but never lose one.
        checkpoint(true)
        emit("end", { sid = S.sid, reason = "replaced", pos = S.pos, dur = S.dur })
    end
    new_session()
    local raw = mp.get_property("path")
    local locator, stripped = sanitize_locator(raw)
    S.network = type(raw) == "string" and raw:match("^%a[%w+.-]*://") ~= nil
        and not raw:match("^av://") and not raw:match("^file://")
    local ev = {
        sid = S.sid, src = source, launcher = launcher,
        path = clip(locator, 4000), stripped = stripped,
        playlist_pos = mp.get_property_number("playlist-pos"),
        playlist_count = mp.get_property_number("playlist-count"),
        wd = clip(mp.get_property("working-directory"), 4000),
    }
    if not identity_consumed or (raw ~= nil and raw == identity_path) then
        identity_path = raw
        if mb then ev.ident = mb end
        if identity then ev.ident = identity end
        if identity_raw then ev.ident_raw = identity_raw end
    end
    emit("start", ev)
end)

local META_KEYS = { "title", "date", "year", "show", "season_number", "episode_sort",
                    "episode_id", "album", "artist", "comment" }

-- For network media, mpv derives media-title/filename from the URL, query
-- string included; that is where signed tokens live.
local function safe_name(s)
    if type(s) ~= "string" then return s end
    if S and S.network then
        s = s:gsub("[?#].*$", "")
        if s:match("^%a[%w+.-]*://") then s = (sanitize_locator(s)) end
    end
    return s
end

mp.register_event("file-loaded", function()
    if not S then new_session() end
    S.loaded = true
    S.dur = mp.get_property_number("duration")
    S.title = safe_name(mp.get_property("media-title"))
    local md = mp.get_property_native("metadata") or {}
    local tags = {}
    for k, v in pairs(md) do
        local lk = tostring(k):lower()
        for _, want in ipairs(META_KEYS) do
            if lk == want then tags[lk] = clip(tostring(v), 300) end
        end
    end
    emit("load", {
        sid = S.sid, dur = S.dur, title = clip(S.title, 1000),
        filename = clip(safe_name(mp.get_property("filename")), 1000),
        size = mp.get_property_number("file-size"),
        fmt_name = clip(mp.get_property("file-format"), 100),
        seekable = mp.get_property_native("seekable"),
        net = mp.get_property_native("demuxer-via-network"),
        vw = mp.get_property_number("width"), vh = mp.get_property_number("height"),
        tags = tags,
    })
    try_moviebox_meta()
end)

mp.register_event("seek", function()
    if not S then return end
    if S.loaded and not S.in_seek then
        S.seek_from = S.pos
    end
    close_segment()
    S.in_seek = true
    disarm()
end)

mp.register_event("playback-restart", function()
    if not S then return end
    local first = not S.restarted
    S.restarted = true
    S.in_seek = false
    S.eof_reached = false
    rearm()
    local pos = mp.get_property_number("time-pos")
    S.pos = pos or S.pos
    if not first and S.seek_from ~= nil then
        emit("seek", { sid = S.sid, from = S.seek_from, to = pos })
        -- a jump to (within 2.5 s of) the end: if the file then finishes, that was a seek, not playing it out
        S.sought_end = (pos and S.dur and S.dur > 0 and pos >= S.dur - 2.5) and true or false
        checkpoint(true)
    elseif first then
        emit("play", { sid = S.sid, pos = pos })
        checkpoint(true)
    end
    S.seek_from = nil
end)

mp.observe_property("pause", "bool", function(_, v)
    local was = paused
    paused = (v == true)
    if not S or not S.loaded then return end
    if paused == was then return end
    if paused then
        disarm()
        emit("pause", { sid = S.sid, pos = S.pos })
    else
        rearm()
        emit("unpause", { sid = S.sid, pos = S.pos })
    end
    checkpoint(true)
end)

mp.observe_property("paused-for-cache", "bool", function(_, v)
    local was = pfc
    pfc = (v == true)
    if not S or not S.loaded or pfc == was then return end
    if pfc then disarm() else rearm() end
    emit(pfc and "stall" or "unstall", { sid = S.sid, pos = S.pos })
end)

mp.observe_property("speed", "number", function(_, v)
    if v == nil then return end
    local old = speed
    speed = v
    if S and S.loaded and old ~= v then
        emit("speed", { sid = S.sid, from = old, to = v, pos = S.pos })
        checkpoint(true)
    end
end)

mp.observe_property("duration", "number", function(_, v)
    if S and v ~= nil then S.dur = v end
end)

mp.observe_property("media-title", "string", function(_, v)
    v = safe_name(v)
    if S and S.loaded and v and v ~= S.title then
        S.title = v
        emit("title", { sid = S.sid, title = clip(v, 1000) })
    end
end)

mp.observe_property("eof-reached", "bool", function(_, v)
    if S and S.loaded and v == true and not S.eof_reached then
        S.eof_reached = true
        close_segment()
        disarm()
        emit("eofr", { sid = S.sid, pos = S.pos, dur = S.dur })
        checkpoint(true)
    end
end)

mp.observe_property("time-pos", "number", on_time_pos)

-- Why the session ended (see migration 0004_end_cause): natural | next | seek_end | closed | error.
-- "next" is announced by the player interface (wt-player) through the user-data property before it jumps to the end.
-- Remembered when it is announced: reading the property at shutdown is too late to be reliable.
local nav_skipped = false
mp.observe_property("user-data/wt/skipped", "native", function(_, v) if v == "next" then nav_skipped = true end end)
mp.register_event("start-file", function() nav_skipped = false end)

local function end_cause(reason)
    -- the interface announces a navigation away (next / previous / another episode) before it asks the launcher
    if (reason == "eof" or reason == "quit" or reason == "stop" or reason == "redirect")
            and nav_skipped then
        return "next"
    end
    if reason == "eof" then
        if S and S.sought_end then return "seek_end" end
        return "natural"
    elseif reason == "error" then
        return "error"
    elseif reason == "quit" or reason == "stop" or reason == "redirect" then
        return "closed"
    end
    return nil
end

mp.register_event("end-file", function(ev)
    if not S then return end
    local reason = ev and ev.reason or "unknown"
    close_segment()
    disarm()
    -- With keep-open=no the player can leave before an eof-reached change is delivered to this script (it depends on how
    -- much else is loaded: with mpv's stock OSC the notification used to win the race, a lighter setup loses it).
    -- end-file with reason eof IS the end of the file, so record it exactly as the observer would have.
    if reason == "eof" and S.loaded and not S.eof_reached then
        S.eof_reached = true
        emit("eofr", { sid = S.sid, pos = S.pos, dur = S.dur })
    end
    if S.loaded then checkpoint(true) end
    emit("end", {
        sid = S.sid, reason = reason, err = ev and ev.error and clip(tostring(ev.error), 300),
        pos = S.pos, dur = S.dur, loaded = S.loaded, cause = end_cause(reason),
    })
    if S.loaded then identity_consumed = true end
    S = nil
end)

mp.register_event("shutdown", function()
    if S then
        close_segment()
        if S.loaded then checkpoint(true) end
        emit("end", { sid = S.sid, reason = "quit", pos = S.pos, dur = S.dur, loaded = S.loaded, cause = end_cause("quit") })
        S = nil
    end
    emit("bye", {})
    flush_pending(true)   -- nothing may stay in memory past shutdown
    if fh then fh:close() fh = nil end
end)

mp.add_periodic_timer(math.max(0.2, tonumber(o.checkpoint_interval) or 1.0), function()
    if #pending > 0 then flush_pending() end
    if S and S.loaded then
        if not mb_meta_done then try_moviebox_meta() end
        checkpoint(false)
    end
end)

---------------------------------------------------------------------------
-- instance record and ingester autostart

emit("instance", {
    pid = pid, mpv = mp.get_property("mpv-version"), src = source, launcher = launcher,
    cfg = clip(cfgdir, 2000), spool = clip(spool_path, 2000),
    interval = tonumber(o.checkpoint_interval),
    owner = clip(os.getenv("WATCHTRACKER_OWNER"), 40),     -- "web": started for the website (see player_ctl.py)
})

-- Where this player can be reached (the pipe wt-player or the launcher opened), recorded once it is known.
local ipc_told
mp.observe_property("input-ipc-server", "string", function(_, v)
    if v and v ~= "" and v ~= ipc_told then
        ipc_told = v
        emit("ipc", { path = clip(v, 200) })
    end
end)

if o.autostart and root_ok then
    local hb = utils.file_info(join(root, "data/run/daemon.heartbeat"))
    local fresh = hb and hb.mtime and (os.time() - hb.mtime) < 20
    local pyw = join(root, "vendor/python/pythonw.exe")
    if not fresh and utils.file_info(pyw) then
        mp.command_native_async({
            name = "subprocess", playback_only = false, detach = true,
            capture_stdout = false, capture_stderr = false,
            args = { pyw, "-s", "-E", join(root, "src/watchtracker_main.py"), "daemon", "--if-not-running" },
        }, function() end)
    end
end
