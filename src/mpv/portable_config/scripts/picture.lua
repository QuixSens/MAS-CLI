-- picture.lua - the best picture this computer can show without a stutter, chosen before the window opens.
--
-- mpv renders on the adapter Windows calls the default: on a laptop the processor's own graphics, even with a fast
-- graphics card in it. Measured 2026-12-13 (24 fps film, 3200x2000 at 165 Hz): the high-quality scaler needs 56 ms a
-- frame on the Intel UHD, which is longer than a frame lasts, and 3 ms on the RTX 4060. So:
--
--   a graphics card, on mains power   render on it: best scaler, debanding, frames paced to the display's refresh
--   otherwise (also on battery)       mpv's defaults, which every adapter keeps up with
--
-- An adapter named in mpv.conf that is not there stops mpv from starting; asked for here it is only refused.
-- The viewer's choice wins: Settings > Graphics > Power saver (wt-player.json) keeps to the processor's graphics even when
-- plugged in. So do d3d11-adapter in local.conf and script-opts-append=picture-auto=no.

local utils = require("mp.utils")

local CARDS = { "NVIDIA", "AMD Radeon RX", "AMD Radeon Pro", "Intel(R) Arc(TM) A", "Intel(R) Arc(TM) B" }

if mp.get_opt("picture-auto") == "no" or (mp.get_property("d3d11-adapter") or "") ~= "" then return end

local BUILT_IN = { "Intel(R) UHD", "Intel(R) Iris", "Intel(R) HD", "Intel(R) Arc(TM) Graphics", "Intel(R) Graphics", "AMD Radeon(TM)" }

local function wants_built_in()
    local dir = os.getenv("WATCHTRACKER_DATA_DIR")
    if not dir or dir == "" then dir = mp.command_native({ "expand-path", "~~/../../../data" }) end
    local fh = io.open(utils.join_path(dir, "mpv/wt-player.json"), "rb")
    if not fh then return false end
    local prefs = utils.parse_json(fh:read("*a") or "")
    fh:close()
    return type(prefs) == "table" and prefs.graphics == "builtin"
end

if wants_built_in() then
    for _, name in ipairs(BUILT_IN) do               -- named, because Windows may prefer the card for this program
        if mp.set_property("d3d11-adapter", name) then break end
    end
    return
end

local function on_battery()
    local ok, battery = pcall(function()
        local ffi = require("ffi")
        ffi.cdef([[typedef struct { unsigned char ac, flag, percent, system; unsigned long left, full; } WT_POWER;
                   int GetSystemPowerStatus(WT_POWER *);]])
        local s = ffi.new("WT_POWER")
        return ffi.C.GetSystemPowerStatus(s) ~= 0 and s.ac == 0
    end)
    return ok and battery
end

if on_battery() then return end
for _, name in ipairs(CARDS) do
    if mp.set_property("d3d11-adapter", name) then
        mp.commandv("apply-profile", "high-quality")
        mp.set_property("video-sync", "display-resample")
        mp.set_property("deband", "yes")                 -- smooth skies and dark scenes in compressed films
        mp.set_property("deband-grain", "16")
        mp.msg.verbose("rendering on " .. name)
        break
    end
end
