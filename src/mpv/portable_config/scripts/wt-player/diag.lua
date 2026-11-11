-- diag.lua - the player's local diagnostics.
--
-- Why: launchers start mpv with --no-terminal and its output discarded (anime-sh does exactly that), so a Lua error, a
-- command mpv refused or a feature that quietly could not work left no trace anywhere. This module writes one line per
-- noteworthy event to a local file, with enough context to tell sources apart:
--
--   2026-11-10 19:22:01.123  pid=4412 s=7f3a  src=hls  warn  nav  command failed: seek (invalid parameter)
--
-- What is recorded: start-up summary (player version, scripts, the source type, what the source offers), every refused mpv
-- command or property write, every Lua error in a handler (with traceback), capability notes ("no chapters", "thumbnails:
-- playlist stream"), and, with debug on, every input event and action. Never recorded: URLs, query strings, tokens, headers.
-- A source is described by type and host only (e.g. "hls cdn.example.net").
--
-- Where: <root>\logs\mpv\wt-player.log (data dir override: <WATCHTRACKER_LOG_DIR>). One file, rotated to .1 at 1 MB. Debug: set
-- WATCHTRACKER_PLAYER_DEBUG=1 or script-opt wt_player-debug=yes. Cost: a line is an append + close, and only events are logged
-- (a few per minute at most without debug); nothing runs per frame.

local mp = require 'mp'
local utils = require 'mp.utils'
local msg = require 'mp.msg'

local M = {}

local MAX_BYTES = 1024 * 1024
local session = string.format("%04x", math.floor(mp.get_time() * 1000) % 65536)
local pid = mp.get_property_native("pid") or 0
local file_path, enabled = nil, true
local debug_on = (os.getenv("WATCHTRACKER_PLAYER_DEBUG") == "1") or (mp.get_opt("wt_player-debug") == "yes")
local seen = {}          -- de-duplicated warnings: key -> count
local ctx = { src = "?" }
local counts = { warn = 0, error = 0 }
M.counts = counts

local function strip(p) return (p:gsub("[/\\]+$", "")) end

function M.init(root)
    local dir = os.getenv("WATCHTRACKER_LOG_DIR")
    if not dir or dir == "" then dir = utils.join_path(utils.join_path(root, "logs"), "mpv") end
    file_path = utils.join_path(dir, "wt-player.log")
    local fi = utils.file_info(file_path)
    if not utils.file_info(dir) then
        mp.command_native({ name = "subprocess", playback_only = false, args = { "cmd.exe", "/d", "/c", "mkdir", (dir:gsub("/", "\\")) } })
    end
    if fi and fi.size > MAX_BYTES then
        os.remove(file_path .. ".1")
        os.rename(file_path, file_path .. ".1")
    end
end

-- "hls" | "dash" | "http" | "local" | "playlist" | "other", plus a host for network sources. No path, no query.
function M.describe_source()
    local path = mp.get_property("stream-open-filename") or mp.get_property("path") or ""
    local fmt = mp.get_property("file-format") or ""
    local kind, host = "local", nil
    local p = path:lower()
    if p:match("^https?://") then
        host = path:match("^https?://([^/:?#]+)")
        if fmt:find("hls") or p:match("%.m3u8") then kind = "hls"
        elseif fmt:find("dash") or p:match("%.mpd") then kind = "dash"
        else kind = "http" end
        local h = host and host:lower() or ""
        if h == "127.0.0.1" or h == "localhost" then host = "local-proxy" end
    elseif p:match("^%a[%w+.-]*://") then
        kind = "other"
        host = p:match("^(%a[%w+.-]*)://")
    elseif path == "" then
        kind = "none"
    end
    return kind, host
end

function M.set_context(c)
    for k, v in pairs(c) do ctx[k] = v end
end

local function line(level, comp, text)
    return string.format("%s  pid=%s s=%s src=%s  %-5s  %-8s  %s\n", os.date("%Y-%m-%d %H:%M:%S"), tostring(pid), session, ctx.src, level, comp, text)
end

local function write(level, comp, text)
    if not enabled or not file_path then return end
    local fh = io.open(file_path, "ab")
    if not fh then enabled = false return end    -- unwritable: stop trying, mpv's own log still gets the line
    fh:write(line(level, comp, text))
    fh:close()
end

-- A URL or a path never goes into a log line.
local function clean(text)
    text = tostring(text)
    text = text:gsub("https?://[^%s\"']+", "<url>")
    text = text:gsub("[A-Za-z]:[\\/][^%s\"']+", "<path>")
    return text
end

function M.info(comp, text) write("info", comp, clean(text)) msg.info(clean(text)) end

function M.debug(comp, text)
    if debug_on then write("debug", comp, clean(text)) end
end

-- A warning is written once per distinct text (a refused command repeated on every frame must not flood the file).
function M.warn(comp, text)
    text = clean(text)
    local key = comp .. "|" .. text
    seen[key] = (seen[key] or 0) + 1
    counts.warn = counts.warn + 1
    if seen[key] == 1 then write("warn", comp, text) elseif seen[key] == 10 or seen[key] == 100 then write("warn", comp, text .. " (x" .. seen[key] .. ")") end
    msg.warn(text)
end

function M.err(comp, text)
    text = clean(text)
    counts.error = counts.error + 1
    write("error", comp, text)
    msg.error(text)
end

-- Capability notes: "this source cannot do X, so the control is disabled/hidden" (once per text).
function M.cap(comp, text)
    local key = "cap|" .. comp .. "|" .. text
    if seen[key] then return end
    seen[key] = 1
    write("cap", comp, clean(text))
end

-- Call fn(...) and turn a Lua error into a log entry (with traceback) instead of a lost message in an invisible console.
function M.guard(comp, fn)
    return function(...)
        local args = table.pack(...)
        local ok, res = xpcall(function() return fn(table.unpack(args, 1, args.n)) end, debug.traceback)
        if not ok then
            local first = tostring(res):match("^[^\n]*")
            local key = "err|" .. comp .. "|" .. first
            seen[key] = (seen[key] or 0) + 1
            counts.error = counts.error + 1
            -- the first occurrence in full, then only the 10th and 100th (a frame timer failing 30 times a second must not flood the disk)
            if seen[key] == 1 then
                write("error", comp, "Lua error: " .. clean(first))
                write("error", comp, "traceback: " .. clean((tostring(res):gsub("\n", " | "))))
            elseif seen[key] == 10 or seen[key] == 100 then
                write("error", comp, "Lua error repeated x" .. seen[key] .. ": " .. clean(first))
            end
            msg.error(clean(first))
            return nil
        end
        return res
    end
end

-- Run an mpv command; a refusal is logged with the command name (never its arguments, which may carry paths or URLs).
function M.command(comp, ...)
    local args = { ... }
    local ok, err = mp.commandv(...)
    if not ok then M.warn(comp, "command failed: " .. tostring(args[1]) .. " (" .. tostring(err) .. ")") end
    if debug_on then M.debug(comp, "command " .. tostring(args[1]) .. (ok and " ok" or " FAILED")) end
    return ok, err
end

function M.set(comp, name, value)
    local ok, err
    if type(value) == "boolean" then ok, err = mp.set_property_bool(name, value)
    elseif type(value) == "number" then ok, err = mp.set_property_number(name, value)
    else ok, err = mp.set_property(name, value) end
    if not ok then M.warn(comp, "property rejected: " .. name .. " (" .. tostring(err) .. ")") end
    if debug_on then M.debug(comp, "set " .. name .. (ok and " ok" or " FAILED")) end
    return ok, err
end

function M.debug_enabled() return debug_on end
function M.log_file() return file_path end

return M
