"""
PWA 的约束测试。

这一组不测业务，只钉死几条「装了 SW 之后最容易悄悄坏掉」的地方：

    1. 清单和图标对不上（尺寸写 192，文件是 180）——浏览器不报错，只是不给装
    2. 预缓存列表里有一个写错的路径——离线那一半永远不会生效，而且没人发现
    3. sw.js 被缓存住——改了前端，用户要等一天
    4. /api/ 被顺手缓存——把别人的账缓存到自己手机上
    5. 前端一句「网络优先」写反了——服务端更新了，护理员还在看旧页面

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WEB = os.path.join(ROOT, "web")
sys.path.insert(0, os.path.join(ROOT, "server"))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def png_size(path):
    """只读 IHDR，不引第三方库。返回 (宽, 高)；不是 PNG 返回 None。"""
    with open(path, "rb") as fh:
        head = fh.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", head[16:24])


class PwaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(read(os.path.join(WEB, "manifest.webmanifest")))
        cls.sw = read(os.path.join(WEB, "sw.js"))
        cls.index = read(os.path.join(WEB, "index.html"))

    # ── 清单 ──
    def test_manifest_is_installable(self):
        """能在主屏幕装成独立应用的最低条件，一条都不能少。"""
        m = self.manifest
        self.assertEqual(m["name"], "接班 · 养老机构交接班")
        self.assertEqual(m["short_name"], "接班")
        self.assertEqual(m["start_url"], "/")
        self.assertEqual(m["scope"], "/")
        self.assertEqual(m["display"], "standalone")
        self.assertTrue(m["theme_color"].startswith("#"))
        self.assertTrue(m["background_color"].startswith("#"))

    def test_manifest_has_required_icon_sizes(self):
        """Chrome 要 192 和 512，缺一个就不给装；Android 还要一张 maskable。"""
        sizes = {i["sizes"] for i in self.manifest["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        self.assertTrue(any(i.get("purpose") == "maskable" for i in self.manifest["icons"]),
                        "没有 maskable 图标，安卓桌面会是个白底方块")

    def test_every_declared_icon_exists_and_matches(self):
        """清单写 512x512，文件也必须是 512x512。对不上浏览器不报错，只是不给装。"""
        for icon in self.manifest["icons"]:
            path = os.path.join(WEB, icon["src"].lstrip("/"))
            self.assertTrue(os.path.isfile(path), "清单里写了、文件却不在：" + icon["src"])
            got = png_size(path)
            self.assertIsNotNone(got, "不是 PNG：" + icon["src"])
            want = tuple(int(x) for x in icon["sizes"].split("x"))
            self.assertEqual(got, want, "%s 实际 %dx%d，清单写的是 %s" % (icon["src"], got[0], got[1], icon["sizes"]))

    def test_apple_touch_icon_exists(self):
        """iOS 不看 manifest 里的图标，只看这一行 link。"""
        self.assertIn('rel="apple-touch-icon"', self.index)
        self.assertIn("/assets/icons/apple-touch-icon-180.png", self.index)
        path = os.path.join(WEB, "assets", "icons", "apple-touch-icon-180.png")
        self.assertEqual(png_size(path), (180, 180))

    def test_index_links_manifest(self):
        self.assertIn('rel="manifest"', self.index)
        self.assertIn("/manifest.webmanifest", self.index)

    # ── Service Worker ──
    def test_precache_list_points_at_real_files(self):
        """SHELL 里写错一个路径，离线就少一块，而且线上一点动静都没有。"""
        block = re.search(r"const SHELL = \[(.*?)\];", self.sw, re.S)
        self.assertIsNotNone(block, "找不到 SHELL 预缓存列表")
        urls = re.findall(r'"([^"]+)"', block.group(1))
        self.assertTrue(urls, "SHELL 是空的")
        for url in urls:
            rel = "index.html" if url == "/" else url.lstrip("/")
            self.assertTrue(os.path.isfile(os.path.join(WEB, rel)), "预缓存里这条不存在：" + url)

    def test_never_caches_api(self):
        """带身份、带 CSRF 的接口绝不进缓存。缓存它就是缓存别人的账。"""
        self.assertIn('startsWith("/api/")', self.sw)

    def test_network_first_not_cache_first(self):
        """这个项目的契约是「服务端一更新、刷新就能看到」。
        缓存优先会把它悄悄破掉：护理员看到的是旧页面，还以为没生效。"""
        body = self.sw[self.sw.index("async function networkFirst"):]
        self.assertLess(body.index("fetch(req)"), body.index("cache.match(req)"),
                        "networkFirst 里必须先 fetch 再查缓存")
        self.assertNotIn("cacheFirst", self.sw)

    def test_sw_takes_over_without_waiting(self):
        """新版 SW 不 skipWaiting 的话，要关掉全部标签页才生效。"""
        self.assertIn("skipWaiting()", self.sw)
        self.assertIn("clients.claim()", self.sw)

    def test_sw_is_versioned(self):
        """换版本要能清掉旧缓存，否则一次改错就永远挂着。"""
        self.assertIn('const VERSION = "jieban-', self.sw)
        self.assertIn("caches.delete", self.sw)

    def test_pwa_skips_insecure_context(self):
        """内网 http 下 serviceWorker 不存在；这里要静默跳过，不能抛到界面上。"""
        pwa = read(os.path.join(WEB, "lib", "pwa.js"))
        self.assertIn("isSecureContext", pwa)
        self.assertIn('"serviceWorker" in navigator', pwa)
        self.assertIn("initPwa", read(os.path.join(WEB, "app.js")),
                      "app.js 没有调用 initPwa，装上了也不会注册")

    # ── 服务端 ──
    def test_server_serves_manifest_and_sw(self):
        src = read(os.path.join(ROOT, "server", "app.py"))
        self.assertTrue('"/manifest.webmanifest"' in src, "服务端没有放行清单文件")
        self.assertTrue('"/sw.js"' in src, "服务端没有放行 sw.js")
        self.assertTrue('".webmanifest": "application/manifest+json"' in src,
                        "清单文件的 MIME 不对，浏览器会当二进制下载")

    def test_sw_is_served_with_scope_and_no_cache(self):
        """两个都写错的话：scope 盖不住四个端，或者改了 sw 要等一天才生效。"""
        src = read(os.path.join(ROOT, "server", "app.py"))
        self.assertTrue('"Service-Worker-Allowed"' in src, "没放开 scope，SW 管不到 /nurse")
        self.assertTrue('if path == "/sw.js":' in src, "sw.js 没走单独的头，会被缓存住")


if __name__ == "__main__":
    unittest.main()
