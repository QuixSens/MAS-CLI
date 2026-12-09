-- nav.lua - the player's provider-independent view of "what else is there to watch".
--
-- The Lua side knows nothing about anime-sh, MovieBox or any website. Launchers describe the playback in the
-- identity they already hand to the tracker (script-opt watchtracker-identity, base64url JSON); this module turns
-- that description into a navigation context with ONE shape, whatever the source:
--
--   ctx = { kind = "series" | "playlist",
--           title = "Show", season = 1 | nil,
--           current = <number>,                 -- the episode number, or the playlist index (1-based)
--           list = { { n = 1, title = "Pilot" | nil, label = "Episode 1" }, ... },
--           go = function(n) ... end,           -- leave this item and start item n
--           can_go = true }
--
-- Identity fields understood (all optional):
--   episode, episodes (planned total), last (last episode that is out), season, title,
--   episode_titles = { ["1"] = "Pilot", ... }     titles, when the launcher has them
--   nav = "goto"                                  the launcher can start another episode when the player asks
--   items = { { label = "S4 E1", title = ... }, ... }, current = <index>
--                                                 an explicit list instead of 1..last (sparse episode numbers, the next
--                                                 season's first episode): goto then names an INDEX into items. The
--                                                 website's MovieBox / hub-site player sends it over IPC (user-data/wt/nav).
--
-- Asking = setting the mpv user-data property user-data/wt/goto (and wt/skipped = "next"); the launcher observes it,
-- ends this player and starts that episode. A launcher that does not support it simply does not send nav = "goto",
-- and then there is no episode list: nothing in the interface pretends otherwise.
-- Plain playlists (several files given to mpv) use mpv's own playlist and need no launcher at all.

local mp = require 'mp'

local M = {}

local MAX_EPISODES = 3000

local function label_for(ident, n)
    local t = ident.episode_titles and (ident.episode_titles[tostring(math.floor(n))] or ident.episode_titles[n])
    local base = "Episode " .. math.floor(n)
    return t and t ~= "" and (base .. " - " .. t) or base, t
end

local function ask_launcher(n)
    mp.set_property("user-data/wt/skipped", "next")
    mp.set_property("user-data/wt/goto", tostring(n))
    if M.on_ask then M.on_ask(n) end          -- the interface's loading card (a script hears no change it made itself)
    -- A PAUSED mpv does not wake its IPC clients for a property a script changed: the launcher would never hear the
    -- request (found with a real click on Previous while paused: nothing happened until playback resumed). The player is
    -- about to be replaced, so let it run again to deliver the message.
    if mp.get_property_native("pause") then mp.set_property("pause", "no") end
end

-- An explicit list from the launcher (items + current index).
local function from_items(ident)
    if not ident or ident.nav ~= "goto" or type(ident.items) ~= "table" then return nil end
    local cur = tonumber(ident.current)
    local list = {}
    for i, it in ipairs(ident.items) do
        if i > MAX_EPISODES then break end
        local label = type(it) == "table" and it.label or nil
        list[i] = { n = i, title = type(it) == "table" and it.title or nil, label = label and label ~= "" and label or ("Item " .. i) }
    end
    if #list < 1 or not cur or not list[cur] then return nil end
    return { kind = "series", title = ident.title, season = ident.season, current = cur, list = list, can_go = true, go = ask_launcher }
end

-- Launcher-driven series (anime-sh sets nav = "goto").
local function from_identity(ident)
    if not ident or not ident.episode or ident.nav ~= "goto" then return nil end
    local last = tonumber(ident.last) or tonumber(ident.episodes)
    local cur = tonumber(ident.episode)
    if not last or last < 1 or not cur then return nil end
    last = math.min(math.max(last, cur), MAX_EPISODES)
    local list = {}
    for n = 1, last do
        local label, title = label_for(ident, n)
        list[n] = { n = n, title = title, label = label }
    end
    return {
        kind = "series", title = ident.title, season = ident.season, current = cur, list = list, can_go = true,
        go = ask_launcher,
    }
end

-- mpv's own playlist.
local function from_playlist()
    local count = mp.get_property_number("playlist-count", 0)
    if count < 2 then return nil end
    local list = {}
    for i = 1, count do
        local name = mp.get_property("playlist/" .. (i - 1) .. "/title") or mp.get_property("playlist/" .. (i - 1) .. "/filename") or ""
        name = name:gsub("^.*[/\\]", "")
        list[i] = { n = i, title = name, label = name ~= "" and name or ("Item " .. i) }
    end
    return {
        kind = "playlist", current = (mp.get_property_number("playlist-pos", 0)) + 1, list = list, can_go = true,
        go = function(n)
            mp.set_property("user-data/wt/skipped", "next")
            mp.commandv("playlist-play-index", tostring(n - 1))
        end,
    }
end

function M.build(ident)
    return from_items(ident) or from_identity(ident) or from_playlist()
end

-- Index of episode/item n in ctx.list (the list is dense from 1, but be explicit).
function M.index_of(ctx, n)
    for i, e in ipairs(ctx.list) do if e.n == n then return i end end
end

function M.next_item(ctx)
    local i = M.index_of(ctx, ctx.current)
    return i and ctx.list[i + 1] or nil
end

function M.prev_item(ctx)
    local i = M.index_of(ctx, ctx.current)
    return i and i > 1 and ctx.list[i - 1] or nil
end

return M
