"""Tiny dependency-free QR code generator.

Byte mode, error-correction level M, versions 1-10 (up to ~210 bytes).
Enough for URLs and Wi-Fi join strings, and works with no internet or pip.
"""

# version: (total data codewords, EC codewords per block, [(blocks, data codewords per block), ...])
_VERS = {
    1: (16, 10, [(1, 16)]), 2: (28, 16, [(1, 28)]), 3: (44, 26, [(1, 44)]),
    4: (64, 18, [(2, 32)]), 5: (86, 24, [(2, 43)]), 6: (108, 16, [(4, 27)]),
    7: (124, 18, [(4, 31)]), 8: (154, 22, [(2, 38), (2, 39)]),
    9: (182, 22, [(3, 36), (2, 37)]), 10: (216, 26, [(4, 43), (1, 44)]),
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
          7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gmul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_encode(data, n):
    g = [1]
    for i in range(n):
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= c
            ng[j + 1] ^= _gmul(c, _EXP[i])
        g = ng
    res = list(data) + [0] * n
    for i in range(len(data)):
        c = res[i]
        if c:
            for j in range(1, len(g)):
                res[i + j] ^= _gmul(g[j], c)
    return res[len(data):]


def _encode_data(data):
    n = len(data)
    for v in range(1, 11):
        total = _VERS[v][0]
        cc = 8 if v < 10 else 16
        if 4 + cc + 8 * n <= total * 8:
            break
    else:
        raise ValueError("text too long for QR code (max about 210 bytes)")
    bits = []

    def put(val, length):
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    put(0b0100, 4)
    put(n, cc)
    for b in data:
        put(b, 8)
    put(0, min(4, total * 8 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad, i = [0xEC, 0x11], 0
    while len(cw) < total:
        cw.append(pad[i % 2])
        i += 1
    return v, cw


def _interleave(v, cw):
    _, ecn, groups = _VERS[v]
    blocks, pos = [], 0
    for cnt, size in groups:
        for _ in range(cnt):
            blocks.append(cw[pos:pos + size])
            pos += size
    ecs = [_rs_encode(b, ecn) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        for b in blocks:
            if i < len(b):
                out.append(b[i])
    for i in range(ecn):
        for e in ecs:
            out.append(e[i])
    return out


def _format_cells(size, mask):
    data = mask  # ECC level M has format bits 00
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = (data << 10 | rem) ^ 0x5412
    gb = lambda i: (bits >> i) & 1
    cells = [(8, i, gb(i)) for i in range(6)]
    cells += [(8, 7, gb(6)), (8, 8, gb(7)), (7, 8, gb(8))]
    cells += [(14 - i, 8, gb(i)) for i in range(9, 15)]
    cells += [(size - 1 - i, 8, gb(i)) for i in range(8)]
    cells += [(8, size - 15 + i, gb(i)) for i in range(8, 15)]
    cells.append((8, size - 8, 1))
    return cells


def _version_cells(size, v):
    if v < 7:
        return []
    rem = v
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    bits = v << 12 | rem
    cells = []
    for i in range(18):
        bit = (bits >> i) & 1
        a, b = size - 11 + i % 3, i // 3
        cells += [(a, b, bit), (b, a, bit)]
    return cells


_MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


def _penalty(g):
    n = len(g)
    score = 0
    for lines in (g, list(zip(*g))):
        for line in lines:
            run = 1
            for i in range(1, n):
                if line[i] == line[i - 1]:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run = 1
            if run >= 5:
                score += run - 2
            s = "".join("1" if c else "0" for c in line)
            score += 40 * (s.count("10111010000") + s.count("00001011101"))
    for y in range(n - 1):
        for x in range(n - 1):
            if g[y][x] == g[y][x + 1] == g[y + 1][x] == g[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, g))
    total = n * n
    score += ((abs(dark * 20 - total * 10) + total - 1) // total - 1) * 10
    return score


def make_qr(text):
    """Return the QR code as a list of rows of booleans (True = dark module)."""
    v, cw = _encode_data(text.encode("utf-8"))
    allcw = _interleave(v, cw)
    size = 17 + 4 * v
    M = [[False] * size for _ in range(size)]
    F = [[False] * size for _ in range(size)]

    def setf(x, y, val):
        M[y][x] = bool(val)
        F[y][x] = True

    for i in range(size):
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    setf(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    pos = _ALIGN[v]
    n = len(pos)
    for i in range(n):
        for j in range(n):
            if (i == 0 and j == 0) or (i == 0 and j == n - 1) or (i == n - 1 and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    setf(pos[i] + dx, pos[j] + dy, max(abs(dx), abs(dy)) != 1)
    for x, y, val in _format_cells(size, 0) + _version_cells(size, v):
        setf(x, y, val)

    i = 0
    for right in range(size - 1, 0, -2):
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = size - 1 - vert if upward else vert
                if not F[y][x] and i < len(allcw) * 8:
                    M[y][x] = bool((allcw[i >> 3] >> (7 - (i & 7))) & 1)
                    i += 1

    best, best_score = None, None
    for m in range(8):
        g = [row[:] for row in M]
        fn = _MASKS[m]
        for y in range(size):
            for x in range(size):
                if not F[y][x] and fn(x, y):
                    g[y][x] = not g[y][x]
        for x, y, val in _format_cells(size, m):
            g[y][x] = bool(val)
        s = _penalty(g)
        if best_score is None or s < best_score:
            best, best_score = g, s
    return best


def to_svg(matrix, border=4, size_px=256):
    n = len(matrix)
    d = []
    for y, row in enumerate(matrix):
        for x, c in enumerate(row):
            if c:
                d.append("M%d %dh1v1h-1z" % (x + border, y + border))
    total = n + 2 * border
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
        'shape-rendering="crispEdges"><rect width="100%%" height="100%%" fill="#fff"/>'
        '<path d="%s" fill="#000"/></svg>' % (total, total, size_px, size_px, "".join(d))
    )


def to_terminal(matrix, border=2):
    """Render with half-block characters. Light modules are drawn as blocks, which
    scans correctly on both dark and light terminals."""
    n = len(matrix)
    total = n + 2 * border

    def dark(x, y):
        x -= border
        y -= border
        return 0 <= x < n and 0 <= y < n and matrix[y][x]

    lines = []
    for y in range(0, total, 2):
        line = ""
        for x in range(total):
            top, bot = dark(x, y), dark(x, y + 1)
            line += {(False, False): "█", (False, True): "▀",
                     (True, False): "▄", (True, True): " "}[(top, bot)]
        lines.append(line)
    return "\n".join(lines)
