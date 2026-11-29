"""grid.py: the 5-ft battle grid. Labels A1..AD16 (30 columns A..AD, 16 rows). Pure functions, no state.

Distance modes: "simple" (every step incl. diagonal = 5 ft; the 2024 default) and "5-10-5" (every second diagonal = 10 ft).
Terrain lives in encounter["terrain"] = {label: {"type": "wall"|"difficult"|"cover_half"|"cover_three_quarters"}}.
Footprints (v2): a creature of size Large/Huge/Gargantuan can occupy 2x2 / 3x3 / 4x4 squares when footprints are enabled
(rules.py `fp_enabled`); its `pos` is the TOP-LEFT origin square (SRD 5.2.1 "Creature Size and Space"). Default creatures still occupy one square.
"""
import heapq, re

COLS, ROWS = 30, 16
LABEL_RE = re.compile(r"^([A-Za-z]{1,2})(\d{1,2})$")


def col_name(c):
    return chr(65 + c) if c < 26 else "A" + chr(65 + c - 26)


def parse(label):
    m = LABEL_RE.match(str(label).strip())
    if not m:
        raise ValueError(f"bad grid label {label!r} (use A1..AD16)")
    letters = m.group(1).upper()
    c = ord(letters) - 65 if len(letters) == 1 else 26 + ord(letters[1]) - 65 if letters[0] == "A" else -1
    r = int(m.group(2)) - 1
    if not (0 <= c < COLS and 0 <= r < ROWS):
        raise ValueError(f"grid label {label!r} off the {COLS}x{ROWS} grid (A1..AD16)")
    return c, r


def label(c, r):
    return f"{col_name(c)}{r + 1}"


def in_bounds(c, r):
    return 0 <= c < COLS and 0 <= r < ROWS


def dist_ft(a, b, mode="simple"):
    (c1, r1), (c2, r2) = parse(a), parse(b)
    dx, dy = abs(c1 - c2), abs(r1 - r2)
    if mode == "5-10-5":
        return 5 * (max(dx, dy) + min(dx, dy) // 2)
    return 5 * max(dx, dy)


def neighbors(c, r):
    for dc in (-1, 0, 1):
        for dr in (-1, 0, 1):
            if (dc or dr) and in_bounds(c + dc, r + dr):
                yield c + dc, r + dr


def line(a, b):
    """Cells strictly between a and b (Bresenham)."""
    (x0, y0), (x1, y1) = parse(a), parse(b)
    dx, dy = abs(x1 - x0), -abs(y1 - y0)
    sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
    err, cells = dx + dy, []
    x, y = x0, y0
    while (x, y) != (x1, y1):
        e2 = 2 * err
        if e2 >= dy: err += dy; x += sx
        if e2 <= dx: err += dx; y += sy
        if (x, y) != (x1, y1):
            cells.append(label(x, y))
    return cells


def terrain_at(terrain, lab):
    return (terrain or {}).get(lab, {}).get("type")


def dijkstra(start, budget_ft, terrain, blocked, mode="simple", extra_cost_cells=None):
    """Reachable cells within budget. `blocked` = cells that cannot be entered (walls handled here; hostile creatures passed in).
    Returns {label: (cost_ft, [path labels excluding start])}. Difficult terrain doubles the cost of ENTERING that square."""
    sc, sr = parse(start)
    best = {(sc, sr, 0): (0, [])}
    pq = [(0, sc, sr, 0, [])]
    out = {start: (0, [])}
    seen = set()
    while pq:
        cost, c, r, par, path = heapq.heappop(pq)
        if (c, r, par) in seen:
            continue
        seen.add((c, r, par))
        for nc, nr in neighbors(c, r):
            lab = label(nc, nr)
            if lab in blocked or terrain_at(terrain, lab) == "wall":
                continue
            diag = (nc != c and nr != r)
            step = 5
            npar = par
            if diag and mode == "5-10-5":
                step = 10 if par == 1 else 5
                npar = 1 - par
            if terrain_at(terrain, lab) == "difficult":
                step += 5
            ncost = cost + step
            if ncost > budget_ft:
                continue
            key = (nc, nr, npar)
            if key in best and best[key][0] <= ncost:
                continue
            npath = path + [lab]
            best[key] = (ncost, npath)
            if lab not in out or out[lab][0] > ncost:
                out[lab] = (ncost, npath)
            heapq.heappush(pq, (ncost, nc, nr, npar, npath))
    return out


def line_of_effect_blocked(a, b, terrain):
    """True if a wall lies on the line between a and b."""
    return any(terrain_at(terrain, cell) == "wall" for cell in line(a, b))


def cover_between(a, b, terrain, occupied=()):
    """Cover the target at b gets against an attacker at a: None / half / three_quarters / total.
    Simplified: terrain squares on the line; a creature in an intervening square gives half cover (2024 PHB)."""
    best = 0
    rank = {"cover_half": 1, "cover_three_quarters": 2, "wall": 3}
    for cell in line(a, b):
        t = terrain_at(terrain, cell)
        if t in rank:
            best = max(best, rank[t])
        elif cell in occupied:
            best = max(best, 1)
    return [None, "half", "three_quarters", "total"][best]


def render(positions, terrain=None, width=None, height=None, region=None):
    """ASCII map. positions = {label: char}. region=(c0,r0,c1,r1) crops."""
    c0, r0, c1, r1 = region or (0, 0, (width or COLS) - 1, (height or ROWS) - 1)
    head = "    " + "".join(f"{col_name(c):>3}" for c in range(c0, c1 + 1))
    rows = [head]
    for r in range(r0, r1 + 1):
        row = f"{r + 1:>3} "
        for c in range(c0, c1 + 1):
            lab = label(c, r)
            ch = positions.get(lab)
            if not ch:
                t = terrain_at(terrain, lab)
                ch = {"wall": "#", "difficult": "~", "cover_half": "h", "cover_three_quarters": "H"}.get(t, ".")
            row += f"{ch:>3}"
        rows.append(row)
    return "\n".join(rows)


# ---------------------------------------------------------------- footprints (Large+ creatures)
SIZE_N = {"Tiny": 1, "Small": 1, "Medium": 1, "Large": 2, "Huge": 3, "Gargantuan": 4}


def footprint(origin, n=1):
    """Labels covered by an n x n creature whose top-left square is `origin`. Raises ValueError if any square is off the grid."""
    c0, r0 = parse(origin)
    cells = []
    for dc in range(n):
        for dr in range(n):
            if not in_bounds(c0 + dc, r0 + dr):
                raise ValueError(f"{n}x{n} footprint at {origin} leaves the grid")
            cells.append(label(c0 + dc, r0 + dr))
    return cells


def footprint_ok(origin, n, terrain=None, blocked=()):
    try:
        cells = footprint(origin, n)
    except ValueError:
        return False
    return not any(c in blocked or terrain_at(terrain, c) == "wall" for c in cells)


def min_dist_ft(cells_a, cells_b, mode="simple"):
    return min(dist_ft(a, b, mode) for a in cells_a for b in cells_b)


def blocked_origins(n, blocked, terrain):
    """Origins (labels) where an n x n creature cannot stand: footprint leaves the grid, hits a wall, or overlaps a blocked square."""
    out = set()
    for c in range(COLS):
        for r in range(ROWS):
            lab = label(c, r)
            if not footprint_ok(lab, n, terrain, blocked):
                out.add(lab)
    return out
