"""二维码（QR Code）编码：把一段短文本变成 SVG。

为什么自己写：这个仓库只依赖标准库，运行时不能为了「给家属扫个码」引一个
第三方包；而手机上打开的是同一台服务器，二维码得在**运行时**按当前域名和
邀请码现算，不能像登录页那张图一样构建期生成。

实现范围（够用就好，不追求全标准）：
  - 字节模式（UTF-8），纠错等级 M；
  - 版本 1–11（约 250 字节，邀请链接 60 字节上下，余量很大）；
  - 八种掩码按标准罚分挑一个，格式信息 / 版本信息都按规范写。

对照验证：`scripts/check_qr.py` 用 segno 逐版本逐掩码比对模块矩阵。
"""
import math

# 纠错等级 M 的分块表：版本 -> ((块数, 每块总码字, 每块数据码字), ...)
# 数字取自 ISO/IEC 18004 的表 9（与 segno 的 ECC 表核对过）。
_ECC_M = {
    1: ((1, 26, 16),),
    2: ((1, 44, 28),),
    3: ((1, 70, 44),),
    4: ((2, 50, 32),),
    5: ((2, 67, 43),),
    6: ((4, 43, 27),),
    7: ((4, 49, 31),),
    8: ((2, 60, 38), (2, 61, 39)),
    9: ((3, 58, 36), (2, 59, 37)),
    10: ((4, 69, 43), (1, 70, 44)),
    11: ((1, 80, 50), (4, 81, 51)),
}

# 校正图形中心坐标（版本 1 没有）
_ALIGN = {
    1: (),
    2: (6, 18), 3: (6, 22), 4: (6, 26), 5: (6, 30), 6: (6, 34),
    7: (6, 22, 38), 8: (6, 24, 42), 9: (6, 26, 46), 10: (6, 28, 50), 11: (6, 30, 54),
}

# 格式信息里的纠错等级编码：M = 00
_ECL_M = 0b00
_MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)


# ── GF(256) ──────────────────────────────────────────────────
def _mul(a, b):
    """GF(2^8) 乘法，本原多项式 0x11D。"""
    product = 0
    for _ in range(8):
        if b & 1:
            product ^= a
        b >>= 1
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
    return product & 0xFF


def _exp(power):
    """α^n，用来生成 RS 生成多项式。"""
    value = 1
    for _ in range(power):
        value = _mul(value, 2)
    return value


def _rs_generator(count):
    poly = [1]
    for i in range(count):
        nxt = [0] * (len(poly) + 1)
        root = _exp(i)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data, count):
    gen = _rs_generator(count)
    rem = [0] * count
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for i in range(count):
            rem[i] ^= _mul(gen[i + 1], factor)
    return rem


# ── 码字装配 ──────────────────────────────────────────────────
def _data_bits(text):
    payload = text.encode("utf-8")
    return payload


def _char_count_bits(version):
    return 8 if version <= 9 else 16


def _capacity_bits(version):
    return sum(blocks * data * 8 for blocks, _total, data in _ECC_M[version])


def _pick_version(nbytes, version_limit):
    for version in sorted(_ECC_M):
        if version > version_limit:
            break
        need = 4 + _char_count_bits(version) + nbytes * 8
        if need <= _capacity_bits(version):
            return version
    raise ValueError("内容太长，这个实现只到版本 11（约 250 字节）")


def _bits_to_codewords(bits, version):
    capacity = _capacity_bits(version)
    bits = bits + [0] * min(4, capacity - len(bits))          # 终止符
    bits += [0] * ((8 - len(bits) % 8) % 8)                   # 补齐到字节
    capacity_bytes = capacity // 8
    data = [int("".join(str(b) for b in bits[i:i + 8]), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    i = 0
    while len(data) < capacity_bytes:
        data.append(pad[i % 2])
        i += 1
    return data


def _interleave(data, version):
    table = _ECC_M[version]
    blocks = []
    offset = 0
    for count, total, datalen in table:
        ecc_len = total - datalen
        for _ in range(count):
            chunk = data[offset:offset + datalen]
            offset += datalen
            blocks.append((chunk, _rs_remainder(chunk, ecc_len)))
    out = []
    max_data = max(len(chunk) for chunk, _ecc in blocks)
    for i in range(max_data):
        for chunk, _ecc in blocks:
            if i < len(chunk):
                out.append(chunk[i])
    max_ecc = max(len(ecc) for _chunk, ecc in blocks)
    for i in range(max_ecc):
        for _chunk, ecc in blocks:
            if i < len(ecc):
                out.append(ecc[i])
    return out


def _matrix_bit_stream(codewords):
    bits = []
    for byte in codewords:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    return bits


# ── 矩阵 ──────────────────────────────────────────────────────
def _blank(size):
    return [[None] * size for _ in range(size)]


def _place_finder(m, row, col):
    for r in range(-1, 8):
        for c in range(-1, 8):
            rr, cc = row + r, col + c
            if not (0 <= rr < len(m) and 0 <= cc < len(m)):
                continue
            dark = (0 <= r <= 6 and c in (0, 6)) or (0 <= c <= 6 and r in (0, 6)) \
                or (2 <= r <= 4 and 2 <= c <= 4)
            m[rr][cc] = 1 if dark else 0


def _place_alignment(m, version):
    centers = _ALIGN[version]
    size = len(m)
    for r in centers:
        for c in centers:
            if m[r][c] is not None:      # 与定位图形重叠的位置跳过
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    m[r + dr][c + dc] = 1 if dark else 0


def _reserve_function(m, version):
    size = len(m)
    _place_finder(m, 0, 0)
    _place_finder(m, 0, size - 7)
    _place_finder(m, size - 7, 0)
    _place_alignment(m, version)
    for i in range(8, size - 8):
        m[i][6] = 1 if i % 2 == 0 else 0      # 竖向定位
        m[6][i] = 1 if i % 2 == 0 else 0      # 横向定位
    m[size - 8][8] = 1                          # 固定的深色模块
    # 格式信息与版本信息的格子要先占住（先用占位值），
    # 否则数据会写进去，整个位流就错位了。
    _place_format(m, 0)
    _place_version(m, version)


def _bch(value, poly, bits):
    """BCH 校验：把 value 左移后对 poly 取余。"""
    value <<= bits
    while value.bit_length() >= poly.bit_length():
        value ^= poly << (value.bit_length() - poly.bit_length())
    return value


def _format_bits(mask):
    data = (_ECL_M << 3) | mask               # 5 位：纠错等级 + 掩码
    bits = (data << 10) | _bch(data, 0x537, 10)
    return bits ^ 0x5412


def _place_format(m, mask):
    size = len(m)
    bits = _format_bits(mask)
    bit = lambda i: (bits >> i) & 1
    # 第一份：左上角（列 8 的 0..5、7、8，行 8 的 7、5..0）
    for i in range(6):
        m[i][8] = bit(i)
    m[7][8] = bit(6)
    m[8][8] = bit(7)
    m[8][7] = bit(8)
    for i in range(9, 15):
        m[8][14 - i] = bit(i)
    # 第二份：右上角（行 8）+ 左下角（列 8）
    for i in range(8):
        m[8][size - 1 - i] = bit(i)
    for i in range(8, 15):
        m[size - 15 + i][8] = bit(i)
    m[size - 8][8] = 1


def _place_version(m, version):
    if version < 7:
        return
    bits = (version << 12) | _bch(version, 0x1F25, 12)
    size = len(m)
    for i in range(18):
        bit = (bits >> i) & 1
        m[size - 11 + i % 3][i // 3] = bit
        m[i // 3][size - 11 + i % 3] = bit


def _place_data(m, bits, mask):
    size = len(m)
    func = _MASKS[mask]
    row, inc, index = size - 1, -1, 0
    col = size - 1
    while col > 0:
        if col == 6:
            col = 5
        while True:
            for c in (col, col - 1):
                if m[row][c] is None:
                    dark = bits[index] if index < len(bits) else 0
                    if func(row, c):
                        dark ^= 1
                    m[row][c] = dark
                    index += 1
            row += inc
            if row < 0 or row >= size:
                row -= inc
                inc = -inc
                break
        col -= 2


# ── 罚分：挑一个看起来最不像「靶子」的掩码 ──────────────────────
def _penalty(m):
    size = len(m)
    score = 0
    # 规则 1：同色连续 5 个以上
    for row in m:
        run, prev = 1, row[0]
        for v in row[1:]:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
    for c in range(size):
        run, prev = 1, m[0][c]
        for r in range(1, size):
            v = m[r][c]
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
    # 规则 2：2×2 同色
    for r in range(size - 1):
        for c in range(size - 1):
            v = m[r][c]
            if v == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    # 规则 3：类似定位图形的 1011101+0000
    pattern = (1, 0, 1, 1, 1, 0, 1)
    quiet = (0, 0, 0, 0)
    for r in range(size):
        row = m[r]
        for c in range(size - 10):
            if tuple(row[c:c + 7]) == pattern and (tuple(row[c + 7:c + 11]) == quiet):
                score += 40
            if tuple(row[c:c + 4]) == quiet and tuple(row[c + 4:c + 11]) == pattern:
                score += 40
    for c in range(size):
        col = [m[r][c] for r in range(size)]
        for r in range(size - 10):
            if tuple(col[r:r + 7]) == pattern and tuple(col[r + 7:r + 11]) == quiet:
                score += 40
            if tuple(col[r:r + 4]) == quiet and tuple(col[r + 4:r + 11]) == pattern:
                score += 40
    # 规则 4：黑白比例
    dark = sum(sum(row) for row in m)
    ratio = dark * 100 // (size * size)
    score += (abs(ratio - 50) // 5) * 10
    return score


def encode(text, version=None, mask=None):
    """把文本编成二维码矩阵（不含静区）。version/mask 不给就自动挑。"""
    payload = _data_bits(text)
    if version is None:
        version = _pick_version(len(payload), 11)
    bits = [0, 1, 0, 0]                                    # 字节模式
    count = _char_count_bits(version)
    for shift in range(count - 1, -1, -1):
        bits.append((len(payload) >> shift) & 1)
    for byte in payload:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    codewords = _interleave(_bits_to_codewords(bits, version), version)
    stream = _matrix_bit_stream(codewords)

    size = 17 + 4 * version
    base = _blank(size)
    _reserve_function(base, version)

    best, best_score = None, None
    candidates = (mask,) if mask is not None else range(8)
    for cand in candidates:
        m = [row[:] for row in base]
        _place_data(m, stream, cand)
        _place_format(m, cand)
        _place_version(m, version)
        score = _penalty(m)
        if best is None or score < best_score:
            best, best_score = m, score
    return best


def svg(text, scale=6, border=3, dark="#2A231D", light="#FFFFFF", version=None):
    """渲染成 SVG。返回 (svg_text, version)。"""
    m = encode(text, version=version)
    n = len(m)
    span = (n + border * 2) * scale
    parts = ['<?xml version="1.0" encoding="utf-8"?>',
             '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
             'viewBox="0 0 %d %d" shape-rendering="crispEdges">' % (span, span, n + border * 2, n + border * 2),
             '<rect width="100%%" height="100%%" fill="%s"/>' % light,
             '<path fill="%s" d="' % dark]
    for r in range(n):
        c = 0
        while c < n:
            if not m[r][c]:
                c += 1
                continue
            start = c
            while c < n and m[r][c]:
                c += 1
            parts.append("M%d %dh%dv1h-%dz" % (start + border, r + border, c - start, c - start))
    parts.append('"/></svg>')
    return "".join(parts), len(m)
