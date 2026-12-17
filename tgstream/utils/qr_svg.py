"""Self-contained ISO/IEC 18004 QR Code (Model 2, EC Level M, Byte mode) SVG generator."""

from typing import List, Tuple

# (version, size, total_codewords, ec_per_block, g1_blocks, g1_data, g2_blocks, g2_data, align_coords)
_VERSION_SPECS: List[Tuple[int, int, int, int, int, int, int, int, Tuple[int, ...]]] = [
    (1, 21, 26, 10, 1, 16, 0, 0, ()),
    (2, 25, 44, 16, 1, 28, 0, 0, (6, 18)),
    (3, 29, 70, 26, 1, 44, 0, 0, (6, 22)),
    (4, 33, 100, 18, 2, 32, 0, 0, (6, 26)),
    (5, 37, 134, 24, 2, 43, 0, 0, (6, 30)),
    (6, 41, 172, 16, 4, 27, 0, 0, (6, 34)),
    (7, 45, 196, 18, 4, 31, 0, 0, (6, 22, 38)),
    (8, 49, 242, 22, 2, 38, 2, 39, (6, 24, 42)),
    (9, 53, 292, 22, 3, 36, 2, 37, (6, 26, 46)),
]

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    res = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = res[i]
        if factor != 0:
            for j, g in enumerate(gen):
                res[i + j] ^= _gf_mul(g, factor)
    return res[len(data):]


def _format_bits(mask_id: int) -> int:
    # EC Level M = 0b00
    data = mask_id & 0x7
    rem = data << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for i in range(5, -1, -1):
        if rem & (1 << (i + 12)):
            rem ^= 0x1F25 << i
    return (version << 12) | rem


def _build_codewords(payload: bytes) -> Tuple[Tuple[int, int, int, int, int, int, int, int, Tuple[int, ...]], List[int]]:
    n = len(payload)
    chosen = None
    for spec in _VERSION_SPECS:
        data_cap = spec[4] * spec[5] + spec[6] * spec[7]
        # 4-bit mode (0100) + 8-bit count + 8*n data bits fits in data_cap * 8
        if (12 + 8 * n) <= data_cap * 8:
            chosen = spec
            break
    if chosen is None:
        raise ValueError(f"QR payload too long ({n} bytes; max 180)")

    _, _, _, ec_len, g1_b, g1_d, g2_b, g2_d, _ = chosen
    data_cap = g1_b * g1_d + g2_b * g2_d

    bits: List[int] = [0, 1, 0, 0]  # Byte mode
    for b in range(7, -1, -1):
        bits.append((n >> b) & 1)
    for byte in payload:
        for b in range(7, -1, -1):
            bits.append((byte >> b) & 1)

    max_bits = data_cap * 8
    term = min(4, max_bits - len(bits))
    bits.extend([0] * term)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: List[int] = []
    for i in range(0, len(bits), 8):
        val = 0
        for j in range(8):
            val = (val << 1) | bits[i + j]
        codewords.append(val)

    pad_idx = 0
    while len(codewords) < data_cap:
        codewords.append(0xEC if pad_idx % 2 == 0 else 0x11)
        pad_idx += 1

    blocks_data: List[List[int]] = []
    blocks_ec: List[List[int]] = []
    pos = 0
    for count, size in ((g1_b, g1_d), (g2_b, g2_d)):
        for _ in range(count):
            blk = codewords[pos:pos + size]
            pos += size
            blocks_data.append(blk)
            blocks_ec.append(_rs_remainder(blk, ec_len))

    interleaved: List[int] = []
    max_d = max(len(b) for b in blocks_data)
    for i in range(max_d):
        for blk in blocks_data:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_len):
        for ec in blocks_ec:
            interleaved.append(ec[i])

    return chosen, interleaved


def _make_base_matrix(spec: Tuple[int, int, int, int, int, int, int, int, Tuple[int, ...]]) -> Tuple[List[List[int]], List[List[bool]]]:
    version, size, *_rest, align = spec
    grid = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: int) -> None:
        grid[r][c] = val
        func[r][c] = True

    def _finder(r0: int, c0: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    is_dark = (
                        0 <= dr <= 6
                        and 0 <= dc <= 6
                        and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                    )
                    _set_func(r, c, 1 if is_dark else 0)

    _finder(0, 0)
    _finder(0, size - 7)
    _finder(size - 7, 0)

    # Alignment patterns
    for r0 in align:
        for c0 in align:
            if func[r0][c0]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    is_dark = abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)
                    _set_func(r0 + dr, c0 + dc, 1 if is_dark else 0)

    # Timing patterns & dark module
    for i in range(8, size - 8):
        if not func[6][i]:
            _set_func(6, i, 1 if i % 2 == 0 else 0)
        if not func[i][6]:
            _set_func(i, 6, 1 if i % 2 == 0 else 0)
    _set_func(size - 8, 8, 1)

    # Reserve format bits
    for i in range(9):
        if not func[8][i]:
            _set_func(8, i, 0)
        if not func[i][8]:
            _set_func(i, 8, 0)
    for i in range(size - 8, size):
        if not func[8][i]:
            _set_func(8, i, 0)
        if i >= size - 7 and not func[i][8]:
            _set_func(i, 8, 0)

    # Version info for >= 7
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            a = size - 11 + (i % 3)
            b = i // 3
            _set_func(b, a, bit)
            _set_func(a, b, bit)

    return grid, func


def _apply_format(grid: List[List[int]], mask_id: int) -> None:
    size = len(grid)
    fbits = _format_bits(mask_id)
    for i in range(15):
        bit = (fbits >> i) & 1
        # Copy 1 (around top-left)
        if i < 6:
            grid[i][8] = bit
        elif i < 8:
            grid[i + 1][8] = bit
        elif i == 8:
            grid[8][7] = bit
        else:
            grid[8][14 - i] = bit

        # Copy 2 (bottom-left + top-right)
        if i < 8:
            grid[8][size - 1 - i] = bit
        else:
            grid[size - 15 + i][8] = bit


def _mask_cond(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _penalty(grid: List[List[int]]) -> int:
    n = len(grid)
    score = 0

    # Rule 1: adjacent runs >= 5
    for line_is_row in (True, False):
        for i in range(n):
            run_val = -1
            run_len = 0
            for j in range(n):
                val = grid[i][j] if line_is_row else grid[j][i]
                if val == run_val:
                    run_len += 1
                else:
                    if run_len >= 5:
                        score += 3 + (run_len - 5)
                    run_val = val
                    run_len = 1
            if run_len >= 5:
                score += 3 + (run_len - 5)

    # Rule 2: 2x2 blocks
    for r in range(n - 1):
        for c in range(n - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like patterns
    pat1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    pat2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]
    for r in range(n):
        row = grid[r]
        for c in range(n - 10):
            sl = row[c:c + 11]
            if sl == pat1 or sl == pat2:
                score += 40
    for c in range(n):
        col = [grid[r][c] for r in range(n)]
        for r in range(n - 10):
            sl = col[r:r + 11]
            if sl == pat1 or sl == pat2:
                score += 40

    # Rule 4: dark ratio
    dark = sum(sum(r) for r in grid)
    pct = (dark * 100) // (n * n)
    prev5 = abs((pct // 5) * 5 - 50) // 5
    next5 = abs(((pct // 5) + 1) * 5 - 50) // 5
    score += min(prev5, next5) * 10
    return score


def encode_qr_matrix(text: str) -> List[List[int]]:
    """Encode a UTF-8 string into an ISO/IEC 18004 QR bit matrix (1=dark, 0=light)."""
    spec, codewords = _build_codewords(text.encode("utf-8"))
    _, size, *_ = spec
    base_grid, func = _make_base_matrix(spec)

    # Zig-zag bit placement
    bit_stream: List[int] = []
    for cw in codewords:
        for b in range(7, -1, -1):
            bit_stream.append((cw >> b) & 1)

    bit_idx = 0
    up = True
    c = size - 1
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                col = c + dc
                if not func[r][col]:
                    bit = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    base_grid[r][col] = bit
                    bit_idx += 1
        up = not up
        c -= 2

    best_grid = None
    best_score = None
    for mask_id in range(8):
        cand = [row[:] for row in base_grid]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_cond(mask_id, r, c):
                    cand[r][c] ^= 1
        _apply_format(cand, mask_id)
        sc = _penalty(cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_grid = cand

    return best_grid  # type: ignore[return-value]


def render_qr_svg(text: str, quiet_zone: int = 3) -> str:
    """Render a crisp self-contained white-padded SVG QR code for the given text."""
    matrix = encode_qr_matrix(text)
    n = len(matrix)
    total = n + quiet_zone * 2
    parts = [
        f"M{c + quiet_zone} {r + quiet_zone}h1v1h-1z"
        for r, row in enumerate(matrix)
        for c, val in enumerate(row)
        if val
    ]
    path_d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="220" height="220" shape-rendering="crispEdges" role="img" aria-label="Telegram QR Login">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#0b1020"/>'
        f"</svg>"
    )
