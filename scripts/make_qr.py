#!/usr/bin/env python3
"""生成登录页上的「家属端安装包」二维码。

二维码指向 APK 的下载地址，写成静态 SVG 放进 web/assets/，前端只引用图片。
换域名部署时，用新地址重跑一次即可（不用改前端）。

    pip3 install segno
    python3 scripts/make_qr.py                          # 默认线上地址
    python3 scripts/make_qr.py https://example.com/dl/jieban-family.apk

为什么是静态图：运行时不引第三方库，服务端只有标准库；二维码内容一年也不变一次。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "web", "assets", "family-app-qr.svg")
DEFAULT_URL = "https://jieban.saidao.asia/dl/jieban-family.apk"


def main(argv):
    url = argv[1] if len(argv) > 1 else DEFAULT_URL
    try:
        import segno
    except ImportError:
        sys.stderr.write("缺 segno：pip3 install segno\n")
        return 2
    # 纠错等级 M（15%）：二维码印在屏幕上，扫的人不会一次就中，留点余量。
    segno.make(url, error="m").save(
        OUT, kind="svg", scale=8, border=3, dark="#2A231D", light="#FFFFFF")
    print("已生成 %s\n  内容：%s\n  大小：%d 字节" % (
        os.path.relpath(OUT, ROOT), url, os.path.getsize(OUT)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
