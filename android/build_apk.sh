#!/usr/bin/env bash
# Zero-Gradle pure Android SDK builder for TruthBox.apk (API 24..28+, Note II LineageOS 16.0).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SDK="${ANDROID_HOME:-/opt/android-sdk}"
BT="${SDK}/build-tools/35.0.0"
PLATFORM_JAR="${SDK}/platforms/android-34/android.jar"
BUILD="${SCRIPT_DIR}/build"
OUT_APK="${SCRIPT_DIR}/TruthBox.apk"
KEYSTORE="${BUILD}/truthbox-release.jks"

rm -rf "${BUILD}"
mkdir -p "${BUILD}/res_flat" "${BUILD}/gen" "${BUILD}/classes" "${BUILD}/dex"

echo "[1/6] Generating launcher icons..."
python3 "${SCRIPT_DIR}/generate_icons.py"

echo "[2/6] Compiling resources with aapt2..."
"${BT}/aapt2" compile --dir "${SCRIPT_DIR}/res" -o "${BUILD}/res.zip"
"${BT}/aapt2" link \
    -I "${PLATFORM_JAR}" \
    --manifest "${SCRIPT_DIR}/AndroidManifest.xml" \
    --java "${BUILD}/gen" \
    -o "${BUILD}/unsigned.apk" \
    "${BUILD}/res.zip"

echo "[3/6] Compiling MainActivity.java..."
javac -source 11 -target 11 \
    -classpath "${PLATFORM_JAR}" \
    -d "${BUILD}/classes" \
    "${SCRIPT_DIR}/src/com/truthbox/app/MainActivity.java" \
    "${BUILD}/gen/com/truthbox/app/R.java"

echo "[4/6] Converting bytecode to DEX with d8..."
"${BT}/d8" \
    --min-api 24 \
    --lib "${PLATFORM_JAR}" \
    --output "${BUILD}/dex" \
    $(find "${BUILD}/classes" -name "*.class")

echo "[5/6] Packaging & aligning APK..."
cp "${BUILD}/unsigned.apk" "${BUILD}/unaligned.apk"
(cd "${BUILD}/dex" && zip -q -u "${BUILD}/unaligned.apk" classes.dex)
"${BT}/zipalign" -f 4 "${BUILD}/unaligned.apk" "${BUILD}/aligned.apk"

echo "[6/6] Signing TruthBox.apk..."
keytool -genkeypair -noprompt \
    -keystore "${KEYSTORE}" \
    -alias truthbox \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -storepass truthbox123 -keypass truthbox123 \
    -dname "CN=TruthBox, O=TruthBox, C=US" >/dev/null 2>&1

"${BT}/apksigner" sign \
    --ks "${KEYSTORE}" \
    --ks-key-alias truthbox \
    --ks-pass pass:truthbox123 \
    --key-pass pass:truthbox123 \
    --v1-signing-enabled true \
    --v2-signing-enabled true \
    --out "${OUT_APK}" \
    "${BUILD}/aligned.apk"

"${BT}/apksigner" verify --verbose "${OUT_APK}" | head -n 5
ls -lh "${OUT_APK}"
