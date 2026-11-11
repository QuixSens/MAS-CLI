-- ass.lua - drawing primitives for the Watch Tracker player UI (ASS vector graphics + text).
-- Everything is emitted as libass events into one overlay; coordinates are window pixels.

local mp = require 'mp'

local M = {}

local floor, max, min, sin, cos, pi = math.floor, math.max, math.min, math.sin, math.cos, math.pi

-- "ff6b4a" -> "4A6BFF" (ASS stores colours as BBGGRR)
function M.rgb(hex)
    return (hex:sub(5, 6) .. hex:sub(3, 4) .. hex:sub(1, 2)):upper()
end

-- opacity 0..1 -> ASS alpha "&H..&" (00 opaque, FF transparent)
function M.alpha(op)
    op = max(0, min(1, op))
    return string.format("&H%02X&", floor((1 - op) * 255 + 0.5))
end

-- Same zero-width-joiner trick as mpv's own osc.lua: stops libass reading "\" and "{" in titles as tags.
function M.esc(s)
    s = tostring(s or "")
    s = s:gsub("\\", "\\\239\187\191"):gsub("{", "\\{"):gsub("}", "\\}"):gsub("\r?\n", " ")
    if s:sub(1, 1) == " " then s = "\\h" .. s:sub(2) end
    return s
end

local function f(n) return string.format("%.1f", n) end
M.f = f

-- ---------------------------------------------------------------------------------------------- canvas

local Canvas = {}
Canvas.__index = Canvas

function M.canvas()
    return setmetatable({ ev = {} }, Canvas)
end

function Canvas:add(s) self.ev[#self.ev + 1] = s end
function Canvas:data() return table.concat(self.ev, "\n") end

local function shape_tags(color, op, extra)
    return string.format("{\\an7\\pos(0,0)\\bord0\\shad0\\blur0.4\\1c&H%s&\\1a%s%s\\p1}", M.rgb(color), M.alpha(op), extra or "")
end

-- Filled path (absolute coordinates, ASS drawing commands).
function Canvas:path(d, color, op, extra)
    if op <= 0.003 then return end
    self:add(shape_tags(color, op, extra) .. d)
end

function M.rect_path(x0, y0, x1, y1)
    return string.format("m %s %s l %s %s l %s %s l %s %s", f(x0), f(y0), f(x1), f(y0), f(x1), f(y1), f(x0), f(y1))
end

function M.rrect_path(x0, y0, x1, y1, r)
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    if r < 0.5 then return M.rect_path(x0, y0, x1, y1) end
    local k = r * 0.5523
    local t = {
        "m", f(x0 + r), f(y0),
        "l", f(x1 - r), f(y0),
        "b", f(x1 - r + k), f(y0), f(x1), f(y0 + r - k), f(x1), f(y0 + r),
        "l", f(x1), f(y1 - r),
        "b", f(x1), f(y1 - r + k), f(x1 - r + k), f(y1), f(x1 - r), f(y1),
        "l", f(x0 + r), f(y1),
        "b", f(x0 + r - k), f(y1), f(x0), f(y1 - r + k), f(x0), f(y1 - r),
        "l", f(x0), f(y0 + r),
        "b", f(x0), f(y0 + r - k), f(x0 + r - k), f(y0), f(x0 + r), f(y0),
    }
    return table.concat(t, " ")
end

function Canvas:rect(x0, y0, x1, y1, color, op, r)
    if x1 <= x0 or y1 <= y0 then return end
    self:path(M.rrect_path(x0, y0, x1, y1, r or 0), color, op)
end

function Canvas:circle(cx, cy, r, color, op)
    self:path(M.rrect_path(cx - r, cy - r, cx + r, cy + r, r), color, op)
end

-- Vertical gradient built from thin strips: alpha(t) with t = 0 at y0 .. 1 at y1 (opacity function).
function Canvas:gradient(x0, y0, x1, y1, color, opacity_at, steps, mul)
    steps = steps or 40
    local h = (y1 - y0) / steps
    for i = 0, steps - 1 do
        local t = (i + 0.5) / steps
        local op = opacity_at(t) * (mul or 1)
        -- integer, non-overlapping strips: overlapping ones would stack their alpha into dark lines
        local ya, yb = floor(y0 + i * h + 0.5), floor(y0 + (i + 1) * h + 0.5)
        if op > 0.004 and yb > ya then
            self:path(M.rect_path(x0, ya, x1, yb), color, op, "\\blur0")
        end
    end
end

-- Text. align: 7 top-left ... 4 middle-left, 5 centre, 6 middle-right, 1/2/3 bottom.
function Canvas:text(x, y, s, size, color, op, align, opts)
    if op <= 0.003 or s == nil or s == "" then return end
    opts = opts or {}
    local tags = string.format("{\\an%d\\pos(%s,%s)\\fn%s\\fs%s\\bord0\\shad0\\blur0.3\\1c&H%s&\\1a%s%s%s}",
        align or 7, f(x), f(y), opts.font or "Segoe UI", f(size), M.rgb(color), M.alpha(op),
        opts.bold and "\\b1" or "\\b0", opts.extra or "")
    self:add(tags .. M.esc(s))
end

-- ---------------------------------------------------------------------------------------------- measuring

local measure_cache = {}
local measure_n = 0

-- Width and height of a text line as libass lays it out (cached).
function M.measure(s, size, bold, font)
    local key = (font or "") .. "|" .. size .. "|" .. (bold and 1 or 0) .. "|" .. s
    local hit = measure_cache[key]
    if hit then return hit[1], hit[2] end
    local data = string.format("{\\an7\\pos(0,0)\\fn%s\\fs%s%s}%s", font or "Segoe UI", f(size), bold and "\\b1" or "\\b0", M.esc(s))
    local r = mp.command_native({ name = "osd-overlay", id = 91, format = "ass-events", data = data, res_x = 4000, res_y = 2000,
                                  compute_bounds = true, hidden = true })
    local w, h
    if r and r.x0 then
        w, h = r.x1 - r.x0, r.y1 - r.y0
    else
        w, h = #s * size * 0.56, size * 1.25
    end
    measure_n = measure_n + 1
    if measure_n > 400 then measure_cache, measure_n = {}, 0 end
    measure_cache[key] = { w, h }
    return w, h
end

-- ---------------------------------------------------------------------------------------------- geometry helpers

-- Ring segment (annulus sector) as a polygon. Angles in degrees, 0 = right, clockwise on screen.
function M.arc(cx, cy, r, th, a0, a1, step)
    step = step or 12
    local pts, n = {}, max(2, math.ceil(math.abs(a1 - a0) / step))
    for i = 0, n do
        local a = (a0 + (a1 - a0) * i / n) * pi / 180
        pts[#pts + 1] = { cx + (r + th / 2) * cos(a), cy + (r + th / 2) * sin(a) }
    end
    for i = n, 0, -1 do
        local a = (a0 + (a1 - a0) * i / n) * pi / 180
        pts[#pts + 1] = { cx + (r - th / 2) * cos(a), cy + (r - th / 2) * sin(a) }
    end
    return pts
end

function M.poly(pts, reverse)
    local t = {}
    local from, to, st = 1, #pts, 1
    if reverse then from, to, st = #pts, 1, -1 end
    for i = from, to, st do
        t[#t + 1] = (i == from and "m " or "l ") .. f(pts[i][1]) .. " " .. f(pts[i][2])
    end
    return table.concat(t, " ")
end

local function area(pts)
    local a = 0
    for i = 1, #pts do
        local p, q = pts[i], pts[i % #pts + 1]
        a = a + (p[1] * q[2] - q[1] * p[2])
    end
    return a
end

-- Thick polyline as the union of quads, all wound the same way (so overlaps never cancel under the non-zero rule).
function M.stroke(points, width)
    local out = {}
    local hw = width / 2
    for i = 1, #points - 1 do
        local x0, y0, x1, y1 = points[i][1], points[i][2], points[i + 1][1], points[i + 1][2]
        local dx, dy = x1 - x0, y1 - y0
        local len = math.sqrt(dx * dx + dy * dy)
        if len > 0 then
            local nx, ny = -dy / len * hw, dx / len * hw
            local ex, ey = dx / len * hw * 0.0, dy / len * hw * 0.0
            local q = { { x0 + nx - ex, y0 + ny - ey }, { x1 + nx + ex, y1 + ny + ey }, { x1 - nx + ex, y1 - ny + ey }, { x0 - nx - ex, y0 - ny - ey } }
            out[#out + 1] = M.poly(q, area(q) < 0)
        end
    end
    -- round joints: a small octagon on each interior point
    for i = 2, #points - 1 do
        local o = {}
        for k = 0, 7 do
            local a = k * pi / 4
            o[#o + 1] = { points[i][1] + hw * cos(a), points[i][2] + hw * sin(a) }
        end
        out[#out + 1] = M.poly(o, area(o) < 0)
    end
    return table.concat(out, " ")
end

return M
