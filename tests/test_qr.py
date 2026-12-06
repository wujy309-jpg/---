"""二维码编码器：钉住「编出来的是什么」。

这里不引第三方库做对照——`tests/` 跑在裸机上，只有标准库。
所以钉两样东西：
  1. 两个固定输入的整张矩阵指纹（版本、掩码、数据全在里面，改一位就变）；
  2. 结构性质（尺寸、格式位、静区、SVG 形状）。

指纹是先用 `scripts/check_qr.py` 让 macOS Vision 真解码验证过、
再从这里固化的。也就是说：指纹能对上 = 矩阵没变；矩阵能扫出来 = 已验证。
"""
import hashlib
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))

import qr  # noqa: E402


def fingerprint(matrix):
    flat = "".join("".join(str(v) for v in row) for row in matrix)
    return hashlib.sha256(flat.encode("utf-8")).hexdigest()


class QrTest(unittest.TestCase):
    def test_matrix_fingerprints(self):
        # 换域名后这两个指纹不会变：里面只有文本内容，没有 URL 前缀假设。
        cases = [
            ("https://jieban.saidao.asia/join?code=AbCdEf1234", 4,
             "f25fdbc05590c1bd8f346f5190eb39c8aefd2ff3c6a2269407602c19646cae1f"),
            ("接班 · 家属", 2,
             "5a0e9b41869c258ea0ae90bf35a34672da2d398d9d896d9a48c0a4926d4037de"),
        ]
        for text, version, digest in cases:
            m = qr.encode(text)
            self.assertEqual(len(m), 17 + 4 * version,
                             "版本不对：%r" % text)
            self.assertEqual(fingerprint(m), digest,
                             "矩阵变了：%r（如果是有意改编码，请重新验证后更新指纹）" % text)

    def test_version_grows_with_text(self):
        small = qr.encode("https://a.cn/join?code=x")
        big = qr.encode("https://jieban.saidao.asia/join?code=" + "Z" * 80)
        self.assertLess(len(small), len(big))

    def test_too_long_is_an_error(self):
        with self.assertRaises(ValueError):
            qr.encode("z" * 400)

    def test_format_bits_are_the_spec_ones(self):
        # 纠错 M + 掩码 0 的格式信息，规范里就是 0x5412；掩码 1 是 0x5125。
        self.assertEqual(qr._format_bits(0), 0x5412)
        self.assertEqual(qr._format_bits(1), 0x5125)

    def test_matrix_is_square_and_quiet_zone_is_in_svg(self):
        m = qr.encode("接班 · 家属")
        self.assertTrue(all(len(row) == len(m) for row in m))
        text, size = qr.svg("接班 · 家属", scale=6, border=3)
        self.assertIn("<svg", text)
        self.assertIn('viewBox="0 0 %d %d"' % (size + 6, size + 6), text)
        self.assertTrue(text.startswith("<?xml"))

    def test_every_cell_is_zero_or_one(self):
        m = qr.encode("https://jieban.saidao.asia/join?code=AbCdEf1234")
        for row in m:
            for cell in row:
                self.assertIn(cell, (0, 1))


if __name__ == "__main__":
    unittest.main()
