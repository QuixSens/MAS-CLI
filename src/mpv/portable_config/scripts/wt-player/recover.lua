-- recover.lua - bring back playback that has silently stopped.
--
-- A network read that never answers leaves mpv waiting for ever: ffmpeg's DASH reader opens its segments without mpv's
-- network-timeout, and a reconnecting HTTP read can keep retrying a dead server. Nothing fails, so nothing is reported:
-- the picture stands still and stays still. This module watches for exactly that - playback that should be running, is
-- starved (seeking, waiting for the cache, or not advancing) and receives no data at all - and reopens the same source at
-- the same position, at most MAX_TRIES times per file. A slow stream that does receive data is left alone.
--
-- The tracker recognises the reopened source as the same item (watchtracker.lua keeps the launcher's identity for it).

local mp = require 'mp'

local M = {}

local CHECK_S = 1
local STALL_S = tonumber(mp.get_opt("wt_player-stall_limit")) or 25
local MAX_TRIES = 2

local cb
local st = { since = nil, key = nil, tries = 0, path = nil, reloading = false, told = false }

function M.reloading() return st.reloading end

local function clear()
    if st.since and cb then cb.status(nil) end
    st.since = nil
end

-- Everything that moves when data arrives. (raw-input-rate alone keeps its last value while the reader is blocked.)
local function progress_key(pos)
    local cs = mp.get_property_native("demuxer-cache-state") or {}
    return string.format("%s|%s|%s|%s", tostring(pos), tostring(cs["total-bytes"]), tostring(cs["cache-end"]), tostring(cs["raw-input-rate"]))
end

local function check()
    local path = mp.get_property("path")
    if not path or not path:match("^https?://") then return clear() end
    local pos = mp.get_property_number("time-pos")
    if pos == nil then return clear() end                                  -- still opening: the open limit handles that
    if mp.get_property_native("eof-reached") then return clear() end
    local seeking, starved = mp.get_property_native("seeking"), mp.get_property_native("paused-for-cache")
    local paused = mp.get_property_native("pause")
    local idle = mp.get_property_native("core-idle")
    local waiting = seeking or starved or (idle and not paused)
    if paused and not seeking then waiting = false end                     -- the viewer's pause is not a stall
    local key = progress_key(pos)
    local now = mp.get_time()
    if not waiting or key ~= st.key then
        st.key = key
        return clear()
    end
    st.since = st.since or now
    local waited = now - st.since
    if waited < STALL_S then return end
    if st.tries >= MAX_TRIES then
        if not st.told then
            st.told = true
            cb.log.warn("recover", "the stream is still not answering after " .. MAX_TRIES .. " reconnects")
            cb.notify("The source has stopped answering. Close the player and try another release.")
        end
        return
    end
    st.tries = st.tries + 1
    st.since = nil
    st.reloading = true
    cb.log.warn("recover", string.format("no data for %d s: reopening the source (attempt %d)", STALL_S, st.tries))
    cb.status("Reconnecting...")
    cb.notify("The stream stopped; reconnecting")
    -- the position is the seek target while seeking; tracks are chosen again by the options in force
    local opts = { start = string.format("%.3f", math.max(0, pos)) }
    local aid, sid = mp.get_property("aid"), mp.get_property("sid")
    if aid and aid ~= "auto" then opts.aid = aid end
    if sid and sid ~= "auto" then opts.sid = sid end
    mp.commandv("loadfile", path, "replace", "-1", string.format("start=%s,aid=%s,sid=%s", opts.start, opts.aid or "auto", opts.sid or "auto"))
end

function M.start(callbacks)
    cb = callbacks
    mp.register_event("start-file", function()
        local path = mp.get_property("path")
        if path ~= st.path then st.path, st.tries, st.told = path, 0, false end
        st.since, st.key = nil, nil
    end)
    mp.register_event("playback-restart", function()
        if st.reloading then
            st.reloading = false
            cb.status(nil)
        end
    end)
    mp.register_event("end-file", function() st.since = nil end)
    mp.add_periodic_timer(CHECK_S, cb.guard("recover", check))
    -- data flowing again for a good while: a later stall gets its own attempts
    mp.add_periodic_timer(60, cb.guard("recover", function()
        if not st.since and not st.reloading and (mp.get_property_number("time-pos") or 0) > 0 and not mp.get_property_native("core-idle") then st.tries, st.told = 0, false end
    end))
end

return M
