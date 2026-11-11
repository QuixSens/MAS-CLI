-- icons.lua - the player's icon set, drawn as filled vector shapes on a 24x24 grid.
-- An icon is a list of sub-shapes {pts, hole}; holes are wound the other way so the non-zero fill rule cuts them out.

local ass = require 'ass'

local M = {}
local pi, cos, sin = math.pi, math.cos, math.sin

local function area(pts)
    local a = 0
    for i = 1, #pts do
        local p, q = pts[i], pts[i % #pts + 1]
        a = a + (p[1] * q[2] - q[1] * p[2])
    end
    return a
end

local function rr(x0, y0, x1, y1, r)
    local pts = {}
    local corners = { { x1 - r, y0 + r, -90 }, { x1 - r, y1 - r, 0 }, { x0 + r, y1 - r, 90 }, { x0 + r, y0 + r, 180 } }
    for _, c in ipairs(corners) do
        for k = 0, 4 do
            local a = (c[3] + k * 22.5) * pi / 180
            pts[#pts + 1] = { c[1] + r * cos(a), c[2] + r * sin(a) }
        end
    end
    return pts
end

local function rect(x0, y0, x1, y1) return { { x0, y0 }, { x1, y0 }, { x1, y1 }, { x0, y1 } } end
local function circ(cx, cy, r, n)
    n = n or 20
    local pts = {}
    for k = 0, n - 1 do
        local a = k * 2 * pi / n
        pts[#pts + 1] = { cx + r * cos(a), cy + r * sin(a) }
    end
    return pts
end
local function flipx(pts)
    local o = {}
    for i, p in ipairs(pts) do o[i] = { 24 - p[1], p[2] } end
    return o
end
local function tri(...) local a = { ... } local o = {} for i = 1, #a, 2 do o[#o + 1] = { a[i], a[i + 1] } end return o end

local function skip_icon(forward)
    local shapes = {
        { ass.arc(12, 13.2, 8.2, 1.9, 275, 585) },
        { tri(15.6, 3.6, 15.6, 11.4, 21, 7.5) },
    }
    local ring = ass.arc(12, 13.2, 8.2, 1.9, 275, 585)
    local out = { { ring }, { tri(7.6, 3.3, 7.6, 11.7, 13.4, 7.5) } }
    if not forward then
        out = { { (function() local o = {} for i, p in ipairs(ring) do o[i] = { 24 - p[1], p[2] } end return o end)() },
                { flipx(tri(7.6, 3.3, 7.6, 11.7, 13.4, 7.5)) } }
    end
    return out
end

local speaker = { { 3.5, 9.5 }, { 7.5, 9.5 }, { 12.2, 5 }, { 12.2, 19 }, { 7.5, 14.5 }, { 3.5, 14.5 } }

local defs = {
    play = function() return { { tri(8, 5, 19.5, 12, 8, 19) } } end,
    pause = function() return { { rect(6.5, 5, 10.2, 19) }, { rect(13.8, 5, 17.5, 19) } } end,
    next = function() return { { tri(6, 5.5, 15.5, 12, 6, 18.5) }, { rect(16.4, 5, 19, 19) } } end,
    prev = function() return { { flipx(tri(6, 5.5, 15.5, 12, 6, 18.5)) }, { rect(5, 5, 7.6, 19) } } end,
    back10 = function() return skip_icon(false) end,
    fwd10 = function() return skip_icon(true) end,
    volume_high = function()
        return { { speaker }, { ass.arc(12.4, 12, 4.6, 1.7, -42, 42) }, { ass.arc(12.4, 12, 8, 1.7, -46, 46) } }
    end,
    volume_low = function() return { { speaker }, { ass.arc(12.4, 12, 4.6, 1.7, -42, 42) } } end,
    volume_mute = function()
        local x1 = { { 15.2, 9.6 }, { 16.4, 8.4 }, { 21.4, 14.4 }, { 20.2, 15.6 } }
        local x2 = { { 20.2, 8.4 }, { 21.4, 9.6 }, { 16.4, 15.6 }, { 15.2, 14.4 } }
        local function fix(p) if area(p) < 0 then local o = {} for i = #p, 1, -1 do o[#o + 1] = p[i] end return o end return p end
        return { { speaker }, { fix(x1) }, { fix(x2) } }
    end,
    audio = function()
        local bars, hs = {}, { 6, 12, 18, 10, 5 }
        for i, h in ipairs(hs) do
            local x = 3.4 + (i - 1) * 3.7
            bars[#bars + 1] = { rr(x, 12 - h / 2, x + 2.3, 12 + h / 2, 1.1) }
        end
        return bars
    end,
    subtitles = function()
        return { { rr(2.6, 4.6, 21.4, 19.4, 2.6) },
                 { rr(5.6, 9.7, 10.2, 11.9, 1), true }, { rr(11.8, 9.7, 18.4, 11.9, 1), true },
                 { rr(5.6, 13.4, 12.8, 15.6, 1), true }, { rr(14.4, 13.4, 18.4, 15.6, 1), true } }
    end,
    sound = function()
        return { { rr(3, 5.2, 21, 6.8, 0.8) }, { rr(3, 11.2, 21, 12.8, 0.8) }, { rr(3, 17.2, 21, 18.8, 0.8) },
                 { circ(8.5, 6, 2.6) }, { circ(15.5, 12, 2.6) }, { circ(9.5, 18, 2.6) } }
    end,
    settings = function()
        local pts, n = {}, 8
        for i = 0, n - 1 do
            local a = i * 2 * pi / n
            local w = pi / n * 0.52
            local ro, ri = 10, 7.6
            pts[#pts + 1] = { 12 + ri * cos(a - w * 1.6), 12 + ri * sin(a - w * 1.6) }
            pts[#pts + 1] = { 12 + ro * cos(a - w), 12 + ro * sin(a - w) }
            pts[#pts + 1] = { 12 + ro * cos(a + w), 12 + ro * sin(a + w) }
            pts[#pts + 1] = { 12 + ri * cos(a + w * 1.6), 12 + ri * sin(a + w * 1.6) }
        end
        return { { pts }, { circ(12, 12, 3.1), true } }
    end,
    fullscreen = function()
        local t = 2
        return { { { { 4, 4 }, { 10, 4 }, { 10, 4 + t }, { 4 + t, 4 + t }, { 4 + t, 10 }, { 4, 10 } } },
                 { { { 20, 4 }, { 20, 10 }, { 20 - t, 10 }, { 20 - t, 4 + t }, { 14, 4 + t }, { 14, 4 } } },
                 { { { 4, 20 }, { 4, 14 }, { 4 + t, 14 }, { 4 + t, 20 - t }, { 10, 20 - t }, { 10, 20 } } },
                 { { { 20, 20 }, { 14, 20 }, { 14, 20 - t }, { 20 - t, 20 - t }, { 20 - t, 14 }, { 20, 14 } } } }
    end,
    fullscreen_exit = function()
        local t = 2
        return { { { { 9, 4 }, { 9 + t, 4 }, { 9 + t, 9 + t }, { 4, 9 + t }, { 4, 9 }, { 9, 9 } } },
                 { { { 15, 4 }, { 15 + t, 4 }, { 15 + t, 9 }, { 20, 9 }, { 20, 9 + t }, { 15, 9 + t } } },
                 { { { 4, 15 }, { 9 + t, 15 }, { 9 + t, 20 }, { 9, 20 }, { 9, 15 + t }, { 4, 15 + t } } },
                 { { { 15, 15 }, { 20, 15 }, { 20, 15 + t }, { 15 + t, 15 + t }, { 15 + t, 20 }, { 15, 20 } } } }
    end,
    close = function() return { { stroke = { { 6, 6 }, { 18, 18 } }, w = 2.2 }, { stroke = { { 18, 6 }, { 6, 18 } }, w = 2.2 } } end,
    check = function() return { { stroke = { { 5, 12.6 }, { 9.8, 17.2 }, { 19, 7.2 } }, w = 2.3 } } end,
    chevron = function() return { { stroke = { { 9, 5.5 }, { 15.5, 12 }, { 9, 18.5 } }, w = 2.2 } } end,
    back = function() return { { stroke = { { 15, 5.5 }, { 8.5, 12 }, { 15, 18.5 } }, w = 2.2 } } end,
    minus = function() return { { rr(5, 10.8, 19, 13.2, 1.2) } } end,
    plus = function() return { { rr(5, 10.8, 19, 13.2, 1.2) }, { rr(10.8, 5, 13.2, 19, 1.2) } } end,
    episodes = function()
        return { { rr(9, 5.2, 21, 6.8, 0.8) }, { rr(9, 11.2, 21, 12.8, 0.8) }, { rr(9, 17.2, 21, 18.8, 0.8) },
                 { circ(4.8, 6, 1.5) }, { circ(4.8, 12, 1.5) }, { circ(4.8, 18, 1.5) } }
    end,
    pip = function()
        return { { rr(2.5, 4.5, 21.5, 19.5, 2.4) }, { rr(4.4, 6.4, 19.6, 17.6, 1), true }, { rr(12, 11.2, 19.4, 17.4, 1.2) } }
    end,
}

-- Turn an icon into one ASS path centred at (cx, cy) with the given pixel size.
function M.path(name, cx, cy, size)
    local def = defs[name]
    if not def then return "" end
    local k = size / 24
    local function T(p) return { cx + (p[1] - 12) * k, cy + (p[2] - 12) * k } end
    local out = {}
    for _, shape in ipairs(def()) do
        local pts
        if shape.stroke then
            local s = {}
            for i, p in ipairs(shape.stroke) do s[i] = T(p) end
            out[#out + 1] = ass.stroke(s, shape.w * k)
        else
            pts = {}
            for i, p in ipairs(shape[1]) do pts[i] = T(p) end
            local hole = shape[2]
            local a = area(pts)
            out[#out + 1] = ass.poly(pts, (a < 0) == (not hole))   -- outer: positive area; hole: negative
        end
    end
    return table.concat(out, " ")
end

M.has = function(name) return defs[name] ~= nil end

return M
