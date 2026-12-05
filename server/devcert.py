"""
给手机 / 平板用的自签证书生成器（只在局域网联调和演示时用，不进产品逻辑）。

为什么需要它：手机浏览器只在「安全上下文」里给麦克风。用 http://192.168.x.x
打开页面时 navigator.mediaDevices 直接不存在，语音按钮只能退回演示脚本。
给局域网地址发一张证书、在手机上信任一次，录音就通了。

用法：
    python server/devcert.py            # 自动带上本机局域网 IP
    python server/devcert.py 10.1.2.3   # 再加一个地址（换 WiFi / 换场地时用）
产物：
    data/tls/ca.crt      装到手机上（Android：设置 → 安全 → 加密与凭据 → 安装 CA 证书）
    data/tls/server.crt  服务端证书
    data/tls/server.key  服务端私钥（别外传）
跑服务：
    HOST=0.0.0.0 TLS_CERT=data/tls/server.crt TLS_KEY=data/tls/server.key python server/app.py
"""
import datetime
import ipaddress
import os
import socket
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "tls")


def lan_ips():
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def main(argv):
    ips = ["127.0.0.1"] + lan_ips()
    for extra in argv[1:]:
        if extra not in ips:
            ips.append(extra)
    hosts = ["localhost"] + ips

    os.makedirs(OUT, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)

    # ── 本地 CA：只在这次联调里当根，手机信任它一次就行 ──
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "接班 本地联调 CA"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "接班 demo"),
    ])
    ca = (x509.CertificateBuilder()
          .subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number())
          .not_valid_before(now - datetime.timedelta(days=1))
          .not_valid_after(now + datetime.timedelta(days=365))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_key, hashes.SHA256()))

    # ── 服务端证书：SAN 里写 IP，手机才会认为地址对得上 ──
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, ips[1] if len(ips) > 1 else "127.0.0.1"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "接班 demo"),
    ])
    alt = [x509.DNSName(h) for h in hosts]
    alt += [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ips]
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(ca_key, hashes.SHA256()))

    def dump(name, data):
        path = os.path.join(OUT, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    dump("ca.crt", ca.public_bytes(serialization.Encoding.PEM))
    dump("ca.key", ca_key.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.TraditionalOpenSSL,
                                        serialization.NoEncryption()))
    dump("server.crt", cert.public_bytes(serialization.Encoding.PEM))
    dump("server.key", key.private_bytes(serialization.Encoding.PEM,
                                         serialization.PrivateFormat.TraditionalOpenSSL,
                                         serialization.NoEncryption()))

    print("证书已生成：%s" % OUT)
    print("覆盖地址：%s" % ", ".join(hosts))
    print()
    print("1) 把 data/tls/ca.crt 发到手机，装成「CA 证书」")
    print("   Android：设置 → 安全 → 加密与凭据 → 安装证书 → CA 证书")
    print("   iOS：把 ca.crt 用 AirDrop/邮件发过去，安装后在「设置 → 通用 → 关于本机 →")
    print("        证书信任设置」里把它打开")
    print("2) 重启服务：")
    print("   $env:HOST='0.0.0.0'; $env:TLS_CERT='data/tls/server.crt'; "
          "$env:TLS_KEY='data/tls/server.key'; python server/app.py")
    print("3) 手机浏览器打开 https://<局域网IP>:8430/ ，用演示账号登录后按住说话能出字就成了")


if __name__ == "__main__":
    main(sys.argv)
