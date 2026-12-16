-- ytdirect: opening a YouTube video from an answer yt-dlp has already given, instead of running it again (3-12 s).
-- Used for a quality or audio-language change (the open video's own answer), and for a start the website prepared
-- while the pointer rested on the video (script-opts wt-info=<the answer's JSON file>). The path stays the YouTube
-- address, so tracking and everything else is unchanged; only what is read is the two stream addresses (picture,
-- sound). If they are refused, the player's usual second try asks yt-dlp afresh.
local mp = require "mp"
local utils = require "mp.utils"
local msg = require "mp.msg"

local M = {}
local pending                      -- { path, info, v, a }: what the next opening of `path` should read
local current                      -- the same, for the file that is open this way

local function direct(f) return type(f) == "table" and type(f.url) == "string" and f.protocol == "https" end
local function has(codec) return type(codec) == "string" and codec ~= "none" end

local function find(info, id)
    for _, f in ipairs(info.formats or {}) do
        if f.format_id == id then return f end
    end
end

local function best_audio(info, lang)
    local best
    for _, f in ipairs(info.formats or {}) do
        if direct(f) and has(f.acodec) and not has(f.vcodec) and (not lang or f.language == lang)
            and (not best or (f.abr or f.tbr or 0) > (best.abr or best.tbr or 0)) then best = f end
    end
    return best
end

local function requested(info)
    local v, a
    for _, f in ipairs(info.requested_formats or {}) do
        if has(f.vcodec) then v = f elseif has(f.acodec) then a = f end
    end
    return v, a
end

-- The next opening of `path` reads this video format, with `lang`'s sound (nil: the sound it has now).
-- False when the answer has no direct addresses for that: the caller lets yt-dlp answer again.
function M.request(path, info, video_id, lang)
    local v = find(info, video_id)
    local _, a = requested(info)
    if current and current.path == path then a = current.a end
    if lang then a = best_audio(info, lang) end
    if not (direct(v) and direct(a)) then return false end
    pending = { path = path, info = info, v = v, a = a }
    return true
end

-- The answer behind the open file, when it was opened here (mpv's ytdl hook did not run for it).
function M.info(path)
    if not current or current.path ~= path then return nil end
    local copy = {}
    for k, x in pairs(current.info) do copy[k] = x end
    copy.requested_formats = { current.v, current.a }
    return copy
end

local function quoted(url) return "%" .. #url .. "%" .. url end

mp.add_hook("on_load", 9, function()          -- before mpv's ytdl hook (10), which leaves an edl:// address alone
    local url = mp.get_property("stream-open-filename") or ""
    local want = pending
    pending, current = nil, nil
    if not want or want.path ~= url then return end
    current = want
    local part = "!new_stream;!no_clip;!no_chapters;"
    mp.set_property("stream-open-filename",
        "edl://" .. part .. quoted(want.v.url) .. ";" .. part .. quoted(want.a.url))
    local headers = {}
    for name, value in pairs(want.v.http_headers or {}) do
        if name:lower() == "user-agent" then mp.set_property("file-local-options/user-agent", value)
        else headers[#headers + 1] = name .. ": " .. value end
    end
    mp.set_property_native("file-local-options/http-header-fields", headers)
    msg.info("opening from the answer already at hand")
end)

mp.add_hook("on_preloaded", 50, function()    -- what the ytdl hook would have added: captions and chapters
    if not current or current.path ~= mp.get_property("path") then return end
    for lang, s in pairs(current.info.requested_subtitles or {}) do
        if type(s.url) == "string" then mp.commandv("sub-add", s.url, "auto", s.name or lang, lang) end
    end
    local chapters = {}
    for _, c in ipairs(current.info.chapters or {}) do
        chapters[#chapters + 1] = { title = c.title, time = c.start_time }
    end
    if #chapters > 0 then mp.set_property_native("chapter-list", chapters) end
end)

local file = mp.get_opt("wt-info")
if file and file ~= "" then
    local fh = io.open(file, "rb")
    local info = fh and utils.parse_json(fh:read("*a") or "")
    if fh then fh:close() end
    if type(info) == "table" then
        local v, a = requested(info)
        if direct(v) and direct(a) and type(info.webpage_url) == "string" then
            pending = { path = info.webpage_url, info = info, v = v, a = a }
        end
    end
end

return M
