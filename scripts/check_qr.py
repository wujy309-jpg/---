#!/usr/bin/env python3
"""用 macOS 自带的 Vision 解码，验证 server/qr.py 生成的二维码真能扫。

这是开发期工具，不是测试：它要 macOS + Swift 工具链，而且比 `make test`
慢得多。测试里用的是 `tests/test_qr.py` 里钉死的矩阵指纹。

    python3 scripts/check_qr.py

顺带说明一个坑：不要拿 segno 的矩阵逐位对比来当标准。segno 在数据位流
正好落在字节边界时，会多补一个 0x00 字节（比规范多一段 padding），
按位比会看到「只差几个字节」，但那不是本实现错了——用解码器验才作数。
"""
import os
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "server"))

import qr  # noqa: E402

SWIFT = """
import Foundation
import CoreImage
let path = CommandLine.arguments[1]
guard let img = CIImage(contentsOf: URL(fileURLWithPath: path)),
      let detector = CIDetector(ofType: CIDetectorTypeQRCode, context: CIContext(),
                                options: [CIDetectorAccuracy: CIDetectorAccuracyHigh]) else { exit(2) }
var found = 0
for f in detector.features(in: img) {
    if let q = f as? CIQRCodeFeature, let t = q.messageString { print(t); found += 1 }
}
exit(found == 0 ? 4 : 0)
"""

CASES = [
    "https://jieban.saidao.asia/join?code=AbCdEf1234",
    "https://jieban.saidao.asia/join?code=1234567890",
    "https://jieban.saidao.asia/join?code=-_abcXYZ987",
    "接班 · 家属",
    "http://10.0.2.2:8430/join?code=short",
    "x" * 120,
    "y" * 200,
]


def _png(matrix, path, scale=8, border=4):
    """把矩阵写成 8 位灰度 PNG（只用标准库）。"""
    n = len(matrix)
    size = (n + border * 2) * scale
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            mx, my = x // scale - border, y // scale - border
            dark = 0 <= mx < n and 0 <= my < n and matrix[my][mx]
            row.append(0 if dark else 255)
        rows.append(bytes(row))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n")
        fh.write(chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)))
        fh.write(chunk(b"IDAT", zlib.compress(b"".join(rows), 9)))
        fh.write(chunk(b"IEND", b""))


def main():
    if sys.platform != "darwin" or not _has_swift():
        sys.stderr.write("这个脚本要用 macOS 的 Vision 解码器（需要 swift）\n")
        return 2
    tmp = tempfile.mkdtemp(prefix="jieban-qr-")
    swift_path = os.path.join(tmp, "decode.swift")
    with open(swift_path, "w", encoding="utf-8") as fh:
        fh.write(SWIFT)

    bad = 0
    for i, text in enumerate(CASES):
        matrix = qr.encode(text)
        png_path = os.path.join(tmp, "case%d.png" % i)
        _png(matrix, png_path)
        got = subprocess.run(["swift", swift_path, png_path],
                             capture_output=True, text=True).stdout.strip()
        version = (len(matrix) - 17) // 4
        if got == text:
            print("✓ v%-2d %r" % (version, text[:48]))
        else:
            bad += 1
            print("✗ v%-2d 解码不一致：%r → %r" % (version, text[:48], got[:48]))
    print("\n%d/%d 通过" % (len(CASES) - bad, len(CASES)))
    return 0 if not bad else 1


def _has_swift():
    try:
        subprocess.run(["swift", "--version"], capture_output=True, check=True)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())
