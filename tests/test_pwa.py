"""
PWA 的约束测试。

这一组不测业务，只钉死几条「装了 SW 之后最容易悄悄坏掉」的地方：

    1. 清单引用了却不存在，或者图标文件对不上——浏览器不报错，只是不给装
    2. 预缓存列表里有一个写错的路径——离线那一半永远不会生效，而且没人发现
    3. sw.js 被缓存住——改了前端，用户要等一天
    4. /api/ 被顺手缓存——把别人的账缓存到自己手机上
    5. 一句「网络优先」写反了——服务端更新了，护理员还在看旧页面

清单和图标不写死路径，而是从 index.html 真正引用的那一行读出来——
这样换一套 PWA 资产也不会让测试失真。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WEB = os.path.join(ROOT, "web")
sys.path.insert(0, os.path.join(ROOT, "server"))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def link_href(index, rel):
    """从 index.html 里读出 rel="xxx" 那条 link 的 href；没有就返回 None。"""
    m = re.search(r'<link[^>]*rel="%s"[^>]*>' % re.escape(rel), index)
    if not m:
        return None
    h = re.search(r'href="([^"]+)"', m.group(0))
    return h.group(1) if h else None


def url_to_file(url):
    """/assets/app.js → web/assets/app.js；"/" 指向 index.html。"""
    rel = "index.html" if url == "/" else url.lstrip("/")
    return os.path.join(WEB, rel)


class PwaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = read(os.path.join(WEB, "index.html"))
        cls.sw = read(os.path.join(WEB, "sw.js"))
        cls.app_py = read(os.path.join(ROOT, "server", "app.py"))
        href = link_href(cls.index, "manifest")
        cls.manifest_url = href
        cls.manifest = json.loads(read(url_to_file(href))) if href else None

    # ── 清单 ──
    def test_index_links_manifest(self):
        """index.html 必须挂上清单，而且那个文件真的在。"""
        self.assertIsNotNone(self.manifest_url, "index.html 里没有 rel=\"manifest\"")
        self.assertTrue(os.path.isfile(url_to_file(self.manifest_url)),
                        "清单写了、文件却不在：" + self.manifest_url)

    def test_manifest_is_installable(self):
        """能在主屏幕装成独立应用的最低条件，一条都不能少。"""
        m = self.manifest
        for key in ("name", "short_name", "start_url", "scope", "display"):
            self.assertIn(key, m, "清单缺字段：" + key)
        self.assertEqual(m["display"], "standalone")
        self.assertTrue(m["theme_color"].startswith("#"))
        self.assertTrue(m["background_color"].startswith("#"))

    def test_every_declared_icon_exists(self):
        """清单里写的图标必须真的在；SVG 的还要真是 SVG。"""
        icons = self.manifest.get("icons") or []
        self.assertTrue(icons, "清单里一个图标都没有，浏览器不给装")
        for icon in icons:
            path = url_to_file(icon["src"])
            self.assertTrue(os.path.isfile(path), "清单里写了、文件却不在：" + icon["src"])
            with open(path, "rb") as fh:
                head = fh.read(64)
            if icon.get("type", "").endswith("svg") or icon["src"].endswith(".svg"):
                self.assertIn(b"<svg", head, "不是 SVG：" + icon["src"])

    def test_apple_touch_icon_exists(self):
        """iOS 不看 manifest 里的图标，只看这一行 link。"""
        href = link_href(self.index, "apple-touch-icon")
        self.assertIsNotNone(href, "index.html 里没有 apple-touch-icon")
        self.assertTrue(os.path.isfile(url_to_file(href)), "apple-touch-icon 指向的文件不在：" + href)

    # ── Service Worker ──
    def test_precache_list_points_at_real_files(self):
        """SHELL 里写错一个路径，离线就少一块，而且线上一点动静都没有。"""
        block = re.search(r"const SHELL = \[(.*?)\];", self.sw, re.S)
        self.assertIsNotNone(block, "找不到 SHELL 预缓存列表")
        urls = re.findall(r"""['"]([^'"]+)['"]""", block.group(1))
        self.assertTrue(urls, "SHELL 是空的")
        for url in urls:
            self.assertTrue(os.path.isfile(url_to_file(url)), "预缓存里这条不存在：" + url)

    def test_never_caches_api(self):
        """带身份、带 CSRF 的接口绝不进缓存。缓存它就是缓存别人的账。"""
        self.assertIn("/api/", self.sw)
        self.assertIn("startsWith", self.sw)

    def test_network_first_not_cache_first(self):
        """这个项目的契约是「服务端一更新、刷新就能看到」。
        缓存优先会把它悄悄破掉：护理员看到的是旧页面，还以为没生效。"""
        self.assertIn("fetch(req)", self.sw)
        self.assertIn("caches.match(req)", self.sw)
        self.assertLess(self.sw.index("fetch(req)"), self.sw.index("caches.match(req)"),
                        "必须先把请求打到网络，再退到缓存")
        self.assertNotIn("cacheFirst", self.sw)

    def test_sw_takes_over_without_waiting(self):
        """新版 SW 不 skipWaiting 的话，要关掉全部标签页才生效。"""
        self.assertIn("skipWaiting()", self.sw)
        self.assertIn("clients.claim()", self.sw)

    def test_sw_is_versioned(self):
        """换版本要能清掉旧缓存，否则一次改错就永远挂着。"""
        self.assertTrue(re.search(r"const (CACHE|VERSION) = ['\"]", self.sw),
                        "找不到缓存版本号常量")
        self.assertIn("caches.delete", self.sw)

    def test_pwa_skips_insecure_context(self):
        """内网 http 下 serviceWorker 不存在；这里要静默跳过，不能抛到界面上。"""
        pwa = read(os.path.join(WEB, "lib", "pwa.js"))
        self.assertIn("isSecureContext", pwa)
        self.assertIn('"serviceWorker" in navigator', pwa)
        app = read(os.path.join(WEB, "app.js"))
        self.assertIn("initPwa", app, "app.js 没有调用 initPwa，装上了也不会注册")
        self.assertEqual(app.count('serviceWorker.register("/sw.js")'), 0,
                         "app.js 里还留着手写的注册：两条路径会各注册一次")

    # ── 服务端 ──
    def test_server_serves_manifest_and_sw(self):
        self.assertIn('"/sw.js"', self.app_py, "服务端没有放行 sw.js")
        self.assertIn('".webmanifest": "application/manifest+json"', self.app_py,
                      "清单文件的 MIME 不对，浏览器会当二进制下载")
        self.assertIn('startswith("/assets/")', self.app_py,
                      "清单文件放在 /assets/ 下，静态白名单得盖得住它")

    def test_sw_is_served_with_scope_and_no_cache(self):
        """两个都写错的话：scope 盖不住四个端，或者改了 sw 要等一天才生效。"""
        self.assertIn("Service-Worker-Allowed", self.app_py, "没放开 scope，SW 管不到 /nurse")
        self.assertIn('extra = {"Cache-Control": "no-cache"}', self.app_py,
                      "静态文件不许被缓存，否则改完要用户强制刷新")
        self.assertIn('if path == "/sw.js":', self.app_py,
                      "sw.js 没走单独的头，会被缓存住")


if __name__ == "__main__":
    unittest.main()
