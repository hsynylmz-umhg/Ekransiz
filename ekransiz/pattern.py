"""3x3 pattern geometry: parsing, snag-free routing and a hit-test simulator.

Everything here works in *cell units*: dot 1 is (0, 0), dot 3 is (2, 0) and
dot 9 is (2, 2). Error messages never contain pattern content, because the
pattern must not reach logs, terminals or AI transcripts.
"""

import math

HIT_HALF = 0.30  # AOSP LockPatternView: mHitFactor 0.6 -> +/-0.3 of a cell
SAFETY = 0.15  # grid error every accepted path must survive, in cells

STEP_S = 0.010
SECONDS_PER_CELL = 0.13
DOT_DWELL_S = 0.05
END_DWELL_S = 0.10


class PatternError(ValueError):
    """Invalid pattern. The message is always generic."""


def dot_cell(dot):
    row, col = divmod(dot - 1, 3)
    return col, row


def _middle(a, b):
    """Dot that Android inserts by itself when moving a -> b, or None."""
    (ax, ay), (bx, by) = dot_cell(a), dot_cell(b)
    if (ax + bx) % 2 or (ay + by) % 2:
        return None
    return (ay + by) // 2 * 3 + (ax + bx) // 2 + 1


def parse(text):
    """Return the dots exactly as Android records them."""
    text = "".join(text.split())
    if not text or any(ch not in "123456789" for ch in text):
        raise PatternError("Pattern must contain only the digits 1-9.")
    dots = []
    for dot in map(int, text):
        if dots:
            middle = _middle(dots[-1], dot)
            if middle and middle != dots[-1] and middle not in dots:
                dots.append(middle)
        if dot in dots:
            raise PatternError("Not a possible Android pattern: a dot is reused.")
        dots.append(dot)
    if len(dots) < 4:
        raise PatternError("Android patterns have at least 4 dots.")
    return tuple(dots)


def waypoints(dots):
    """Return [(x, y, is_dot)], sending knight's moves through the gap between dots."""
    path = [(*map(float, dot_cell(dots[0])), True)]
    for a, b in zip(dots, dots[1:]):
        (ax, ay), (bx, by) = dot_cell(a), dot_cell(b)
        dx, dy = bx - ax, by - ay
        if {abs(dx), abs(dy)} == {1, 2}:
            sx, sy = math.copysign(0.5, dx), math.copysign(0.5, dy)
            path.append((ax + sx, ay + sy, False))
            path.append((bx - sx, by - sy, False))
        path.append((float(bx), float(by), True))
    return path


def simulate(path, off_x=0.0, off_y=0.0):
    """Dots AOSP would record for a path displaced by a grid error."""
    seen = []

    def touch(x, y):
        col, row = round(x), round(y)
        if not (0 <= col <= 2 and 0 <= row <= 2):
            return
        if abs(x - col) > HIT_HALF or abs(y - row) > HIT_HALF:
            return
        dot = row * 3 + col + 1
        if dot in seen:
            return
        if seen:
            middle = _middle(seen[-1], dot)
            if middle and middle not in seen:
                seen.append(middle)
        seen.append(dot)

    for (x0, y0, _), (x1, y1, _) in zip(path, path[1:]):
        for i in range(101):
            t = i / 100
            touch(x0 + (x1 - x0) * t + off_x, y0 + (y1 - y0) * t + off_y)
    return tuple(seen)


def is_safe(dots, margin=SAFETY):
    path = waypoints(dots)
    offsets = (-margin, 0.0, margin)
    return all(simulate(path, x, y) == tuple(dots) for x in offsets for y in offsets)


def check_grid(grid):
    try:
        x0, y0, x1, y1 = (float(v) for v in grid)
    except (TypeError, ValueError):
        raise ValueError("Grid must be four numbers: x0,y0,x1,y1") from None
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise ValueError("Grid must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1")
    return x0, y0, x1, y1


def to_screen(grid, x, y):
    """Cell coordinates -> normalized 0..1 screen coordinates."""
    x0, y0, x1, y1 = check_grid(grid)
    return x0 + (x + 0.5) / 3 * (x1 - x0), y0 + (y + 0.5) / 3 * (y1 - y0)


def drag(dots, grid):
    """Return [(x, y, delay_before_s)] for one continuous down/move/up drag."""
    path = waypoints(dots)
    points = [(*to_screen(grid, path[0][0], path[0][1]), 0.0)]
    pause = END_DWELL_S
    for (x0, y0, _), (x1, y1, is_dot) in zip(path, path[1:]):
        steps = max(1, round(math.hypot(x1 - x0, y1 - y0) * SECONDS_PER_CELL / STEP_S))
        for i in range(1, steps + 1):
            t = i / steps
            x, y = to_screen(grid, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
            points.append((x, y, STEP_S + pause))
            pause = 0.0
        if is_dot:
            pause = DOT_DWELL_S
    return points
