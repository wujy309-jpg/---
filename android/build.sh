#!/usr/bin/env bash
# 离线构建家属端 APK。
#
# 不用 Gradle：Gradle/AGP 要连 Maven 拉依赖，机构现场的网不一定通。
# 这里只用 Android SDK 自带的四个工具，全程无网络：
#   aapt2 compile/link  → 资源与清单
#   javac               → class（对着 android.jar 编译）
#   d8                  → classes.dex
#   zipalign + apksigner → 对齐与签名（debug keystore 自动生成）
#
# 用法：./build.sh           产出 jieban-family.apk
#       BUILD_TOOLS=... PLATFORM=... 可覆盖默认工具链
set -euo pipefail
cd "$(dirname "$0")"

SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}}"
[ -d "$SDK" ] || { echo "找不到 Android SDK：$SDK（设置 ANDROID_HOME）"; exit 1; }

BT="${BUILD_TOOLS:-$(ls -d "$SDK"/build-tools/* 2>/dev/null | sort -V | tail -1)}"
PLATFORM="${PLATFORM:-$(ls -d "$SDK"/platforms/android-* 2>/dev/null | sort -V | tail -1)}"
ANDROID_JAR="$PLATFORM/android.jar"

for tool in aapt2 d8 zipalign apksigner; do
  [ -x "$BT/$tool" ] || { echo "缺工具：$BT/$tool"; exit 1; }
done
[ -f "$ANDROID_JAR" ] || { echo "缺 android.jar：$ANDROID_JAR"; exit 1; }
command -v javac >/dev/null || { echo "缺 javac（装 JDK 或把 Android Studio 的 jbr/bin 加进 PATH）"; exit 1; }
command -v zip >/dev/null || { echo "缺 zip"; exit 1; }

echo "SDK     : $SDK"
echo "tools   : $(basename "$BT")"
echo "platform: $(basename "$PLATFORM")"

rm -rf build
mkdir -p build/compiled build/gen build/classes build/dex

echo "· aapt2 compile"
"$BT/aapt2" compile --dir res -o build/compiled/res.zip

echo "· aapt2 link"
"$BT/aapt2" link \
  -o build/app-unsigned.apk \
  -I "$ANDROID_JAR" \
  --manifest AndroidManifest.xml \
  --java build/gen \
  --min-sdk-version 24 \
  --target-sdk-version 35 \
  --version-code 3 \
  --version-name "2.2" \
  -R build/compiled/res.zip \
  --auto-add-overlay

echo "· javac"
# shellcheck disable=SC2046
javac -source 8 -target 8 -encoding UTF-8 -Xlint:-options \
  -bootclasspath "$ANDROID_JAR" -classpath "$ANDROID_JAR" \
  -d build/classes \
  $(find src build/gen -name '*.java')

echo "· d8"
# shellcheck disable=SC2046
"$BT/d8" --lib "$ANDROID_JAR" --min-api 24 --output build/dex \
  $(find build/classes -name '*.class')

echo "· 组装 apk"
( cd build && zip -q -j app-unsigned.apk dex/classes.dex )
"$BT/zipalign" -f -p 4 build/app-unsigned.apk build/app-aligned.apk

if [ ! -f debug.keystore ]; then
  echo "· 生成 debug keystore"
  keytool -genkeypair -keystore debug.keystore -storepass android -keypass android \
    -alias jieban -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=JieBan Demo,OU=JieBan,O=JieBan,L=Shanghai,C=CN" >/dev/null 2>&1
fi

echo "· apksigner"
"$BT/apksigner" sign --ks debug.keystore --ks-pass pass:android --key-pass pass:android \
  --out jieban-family.apk build/app-aligned.apk
"$BT/apksigner" verify --print-certs jieban-family.apk | head -4

echo
echo "OK  $(pwd)/jieban-family.apk  $(du -h jieban-family.apk | cut -f1)"
