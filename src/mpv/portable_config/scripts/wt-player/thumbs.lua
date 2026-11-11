-- thumbs.lua - seek-bar thumbnails, generated on demand with the project's ffmpeg and cached on disk.
--
-- When it runs: the first time the pointer is over the seek bar of a file (never for files you do not scrub).
-- What it makes: ONE raw BGRA strip per file, thumbs of 160x90 at a fixed interval, written by a single ffmpeg process
-- that decodes keyframes only (-skip_frame nokey) with two threads - cheap enough to run while you watch. mpv's
-- overlay-add reads one frame out of the strip when the pointer is over that time, so nothing is decoded or held in memory
-- by the player. The strip is usable while it is still being written: frame i is ready as soon as the file holds i+1 frames.
--
-- Where: <cache>\mpv\thumbs\<key>.bgra   key = hash(path, size, mtime, interval)  - a changed file is a new key, an old
--        strip is simply never read again. On start the folder is trimmed: strips older than MAX_AGE_DAYS go, then the
--        oldest until the folder is under MAX_BYTES.
-- Which sources: local files, and plain http(s) files (mp4/mkv...) that ffmpeg can range-read. Not HLS/DASH playlists:
--        keyframe-only decoding is not possible without downloading the stream. There the bar simply shows the time.

local mp = require 'mp'
local utils = require 'mp.utils'
local msg = require 'mp.msg'

local M = {}

M.W, M.H = 160, 90
local FRAME_BYTES = M.W * M.H * 4
local MAX_THUMBS = 240
local MIN_INTERVAL = 4
local MAX_BYTES = 400 * 1024 * 1024
local MAX_AGE_DAYS = 45

local state = { cache_dir = nil, ffmpeg = nil, job = nil, strip = nil }

local function djb2(s)
    local h = 5381
    for i = 1, #s do h = (h * 33 + s:byte(i)) % 4294967296 end
    return string.format("%08x", h)
end

function M.init(root, cache_dir)
    local ff = utils.join_path(utils.join_path(root, "vendor/ffmpeg"), "ffmpeg.exe")
    if utils.file_info(ff) then state.ffmpeg = ff end
    state.cache_dir = cache_dir
    if not state.ffmpeg then msg.info("no ffmpeg at " .. ff .. ": seek-bar thumbnails are off") end
end

function M.available() return state.ffmpeg ~= nil end

-- Trim the cache folder (called once per player, after the first thumbnail strip is requested).
local function trim()
    local files = utils.readdir(state.cache_dir, "files") or {}
    local list, total = {}, 0
    local now = os.time()
    for _, name in ipairs(files) do
        local p = utils.join_path(state.cache_dir, name)
        local fi = utils.file_info(p)
        if fi then
            if name:match("%.part$") and now - fi.mtime > 3600 then os.remove(p)
            elseif now - fi.mtime > MAX_AGE_DAYS * 86400 then os.remove(p)
            else list[#list + 1] = { p = p, t = fi.mtime, s = fi.size } total = total + fi.size end
        end
    end
    table.sort(list, function(a, b) return a.t < b.t end)
    local i = 1
    while total > MAX_BYTES and list[i] do os.remove(list[i].p) total = total - list[i].s i = i + 1 end
end

-- Describe what can be thumbnailed: returns { src, key, headers } or nil, reason.
local function describe(duration)
    local path = mp.get_property("stream-open-filename") or mp.get_property("path") or ""
    if not duration or duration < 60 then return nil, "too short" end
    local is_url = path:match("^https?://")
    if is_url then
        if path:lower():match("%.m3u8") or path:lower():match("%.mpd") or path:lower():match("/manifest") then return nil, "playlist stream" end
        -- A keyframe-only decode still has to READ the whole file, and over the internet that means downloading the film a second
        -- time next to the one being watched (a MovieBox 2160p movie: it competes with playback for bandwidth, and ffmpeg's own TLS
        -- rejected the CDN's certificate anyway). So: files on this disk, or served from this machine (loopback), only.
        local host = path:match("^https?://([^/:?#]+)")
        host = host and host:lower() or ""
        if host ~= "127.0.0.1" and host ~= "localhost" and host ~= "[::1]" then
            return nil, "network source: previews would download the whole file"
        end
        local base = path:gsub("%?.*$", "")
        local hdr = {}
        local ua = mp.get_property("user-agent")
        if ua and ua ~= "" then hdr[#hdr + 1] = { "-user_agent", ua } end
        local ref = mp.get_property("referrer")
        if ref and ref ~= "" then hdr[#hdr + 1] = { "-referer", ref } end
        return { src = path, key = djb2(base .. "|" .. math.floor(duration)), headers = hdr, remote = true }
    end
    local fi = utils.file_info(path)
    if not fi or not fi.is_file then return nil, "not a file" end
    return { src = path, key = djb2(path:lower() .. "|" .. fi.size .. "|" .. fi.mtime), headers = {} }
end

-- Start (or find) the strip for the playing file. Safe to call repeatedly; does nothing after the first call.
function M.ensure(duration)
    if state.strip or state.failed then return end
    if not state.ffmpeg or not state.cache_dir then state.failed = "no ffmpeg" return end
    local info, why = describe(duration)
    if not info then state.failed = why return end
    local interval = math.max(MIN_INTERVAL, math.ceil(duration / MAX_THUMBS))
    local count = math.ceil(duration / interval)
    local name = info.key .. "-" .. interval
    local final = utils.join_path(state.cache_dir, name .. ".bgra")
    local part = final .. ".part"
    local strip = { interval = interval, count = count, final = final, part = part, done = false }
    state.strip = strip
    if not utils.file_info(state.cache_dir) then
        mp.command_native({ name = "subprocess", playback_only = false, args = { "cmd.exe", "/d", "/c", "mkdir", (state.cache_dir:gsub("/", "\\")) } })
    end
    trim()
    local fi = utils.file_info(final)
    -- a finished strip may be one frame short of ceil(duration / interval): the stream ends before the last slot
    if fi and fi.size >= (count - 1) * FRAME_BYTES and fi.size > 0 then strip.done = true return end   -- cache hit
    os.remove(part)
    local args = { state.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2", "-skip_frame", "nokey" }
    for _, h in ipairs(info.headers) do args[#args + 1] = h[1] args[#args + 1] = h[2] end
    local vf = string.format("fps=1/%d,scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2:black,format=bgra",
        interval, M.W, M.H, M.W, M.H)
    for _, a in ipairs({ "-i", info.src, "-an", "-sn", "-dn", "-vf", vf, "-frames:v", tostring(count), "-f", "rawvideo", "-y", part }) do args[#args + 1] = a end
    state.job = mp.command_native_async({ name = "subprocess", playback_only = false, args = args, capture_stderr = true }, function(ok, res)
        state.job = nil
        local f = utils.file_info(part)
        if ok and res and res.status == 0 and f and f.size >= FRAME_BYTES then
            -- a file that ended early (shorter than its header said) still serves the frames it has
            os.remove(final)
            if os.rename(part, final) then strip.part = final end
            strip.done = true
        else
            msg.warn("thumbnail strip failed: " .. tostring(res and res.stderr or "?"))
            strip.failed = true
        end
    end)
end

-- The strip entry for time t, or nil when that frame is not there (yet).
-- Returns file, byte offset, thumb index, and whether it is the exact frame for t (it always is once present).
function M.frame_at(t, duration)
    local s = state.strip
    if not s or s.failed then return nil end
    local idx = math.min(s.count - 1, math.max(0, math.floor(t / s.interval)))
    local file = s.done and s.final or s.part
    local fi = utils.file_info(file)
    if not fi then return nil end
    -- the newest frame may still be mid-write: only offer frames fully on disk
    local have = math.floor(fi.size / FRAME_BYTES)
    if idx >= have then
        if s.done and have > 0 then idx = have - 1 else return nil end
    end
    return file, idx * FRAME_BYTES, idx
end

function M.status()
    local s = state.strip
    if state.failed then return "unavailable", state.failed end
    if not s then return "idle" end
    if s.failed then return "failed" end
    return s.done and "ready" or "building"
end

function M.stop()
    if state.job then mp.abort_async_command(state.job) state.job = nil end
end

return M
