#!/bin/bash
# Builds the app with no Gradle and no system-wide install. The first run downloads a JDK and
# Android's build tools into android/.toolchain/ (about 570 MB), each checked against a pinned
# checksum. Delete that folder whenever you like.
#
#   ./build.sh                 the phone's APK, out/walkie-talkie.apk
#   ./build.sh --debug         the emulator's test APK, out/walkie-talkie-debug.apk, under its own
#                              package name, so it can't install over the phone's APK
#   ./build.sh --test          runs the plain Java tests, with no APK and no device
#   ./build.sh --version       prints the version number and name a build made now would get
#
# The version number is the seconds since the start of 2025, so each build's is higher than the last,
# whatever branch or commit it's from, unless the Mac's clock was set back. The version name is the version in
# gateway/pyproject.toml and the commit, with "-changed" when the checkout has changes that aren't committed.
#
# Set WALKIE_KEYSTORE to keep one signing key across builds, so an update installs over the last
# version. Without it, the key is made in android/.toolchain/ and goes when that folder goes.
set -euo pipefail

# A relative path means the folder this was run from, as everywhere else.
case "${WALKIE_KEYSTORE:-/}" in /*) ;; *) WALKIE_KEYSTORE="$PWD/$WALKIE_KEYSTORE" ;; esac
cd "$(dirname "$0")"
VERSION_CODE=$(($(date +%s) - 1735689600))
VERSION_NAME="$(sed -n 's/^version = "\(.*\)"$/\1/p' ../gateway/pyproject.toml)"
if COMMIT="$(git rev-parse --short HEAD 2>/dev/null)"; then
  VERSION_NAME="$VERSION_NAME-$COMMIT"
  [ -z "$(git status --porcelain 2>/dev/null)" ] || VERSION_NAME="$VERSION_NAME-changed"
fi
if [ "${1:-}" = "--version" ]; then
  echo "$VERSION_CODE $VERSION_NAME"
  exit 0
fi
VARIANT=release
OUT_NAME=walkie-talkie.apk
DEBUG_FLAG=()
RUN_TESTS=
if [ "${1:-}" = "--test" ]; then
  RUN_TESTS=1
fi
if [ "${1:-}" = "--debug" ]; then
  VARIANT=debug
  OUT_NAME=walkie-talkie-debug.apk
  DEBUG_FLAG=(--debug-mode --rename-manifest-package dev.walkietalkie.test)
fi

TOOLS="${WALKIE_ANDROID_TOOLCHAIN:-$PWD/.toolchain}"
GOOGLE=https://dl.google.com/android/repository
TEMURIN=https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13%2B9

fetch() { # url sha-algorithm checksum file
  local url=$1 algorithm=$2 sum=$3 file=$4
  if [ ! -f "$TOOLS/$file" ]; then
    echo "Downloading $file"
    curl -fsSL --retry 3 -o "$TOOLS/$file.part" "$url"
    if ! echo "$sum  $TOOLS/$file.part" | shasum -a "$algorithm" -c --status; then
      echo "Checksum mismatch for $file. Nothing was installed." >&2
      exit 1
    fi
    mv "$TOOLS/$file.part" "$TOOLS/$file"
  fi
}

mkdir -p "$TOOLS"
fetch "$GOOGLE/build-tools_r37_macosx.zip" 1 eb080751b2b2028eb3604f571027d6f7b3c46321 build-tools.zip
fetch "$GOOGLE/platform-36_r02.zip" 1 2c1a80dd4d9f7d0e6dd336ec603d9b5c55a6f576 platform.zip
fetch "$TEMURIN/OpenJDK21U-jdk_aarch64_mac_hotspot_21.0.13_9.tar.gz" 256 \
  bf036b35b071bfb2f54f2c0af8ee8d88afa95ee6eb3dce02c0f94cfc2524d04a jdk.tgz
[ -d "$TOOLS/bt" ] || { mkdir "$TOOLS/bt"; unzip -q "$TOOLS/build-tools.zip" -d "$TOOLS/bt"; }
[ -d "$TOOLS/pf" ] || { mkdir "$TOOLS/pf"; unzip -q "$TOOLS/platform.zip" '*/android.jar' -d "$TOOLS/pf"; }
[ -d "$TOOLS/jdk" ] || { mkdir "$TOOLS/jdk"; tar xzf "$TOOLS/jdk.tgz" -C "$TOOLS/jdk"; }

JAVA_HOME="$(echo "$TOOLS"/jdk/*/Contents/Home)"
export JAVA_HOME
BT="$(echo "$TOOLS"/bt/*)"
JAR="$(find "$TOOLS/pf" -name android.jar)"

if [ -n "$RUN_TESTS" ]; then
  rm -rf out/test
  mkdir -p out/test
  "$JAVA_HOME/bin/javac" -Xlint:all,-options -Werror -source 11 -target 11 -d out/test \
    src/main/dev/walkietalkie/TalkGate.java src/main/dev/walkietalkie/EarbudRoutes.java test/dev/walkietalkie/TalkGateTest.java \
    src/main/dev/walkietalkie/Ducker.java test/dev/walkietalkie/DuckerTest.java \
    src/main/dev/walkietalkie/PairSwap.java src/main/dev/walkietalkie/PairScreen.java test/dev/walkietalkie/PairSwapTest.java \
    src/main/dev/walkietalkie/PairCode.java test/dev/walkietalkie/PairCodeTest.java \
    src/main/dev/walkietalkie/MicChoice.java src/main/dev/walkietalkie/Wav.java test/dev/walkietalkie/MicChoiceTest.java \
    src/main/dev/walkietalkie/OwnSound.java test/dev/walkietalkie/OwnSoundTest.java \
    src/main/dev/walkietalkie/UpdateFlow.java test/dev/walkietalkie/UpdateFlowTest.java \
    src/main/dev/walkietalkie/UpdateLink.java test/dev/walkietalkie/UpdateLinkTest.java \
    src/main/dev/walkietalkie/SaveCalls.java test/dev/walkietalkie/SaveCallsTest.java \
    src/main/dev/walkietalkie/MicCopy.java src/main/dev/walkietalkie/MicFiles.java test/dev/walkietalkie/MicCopyTest.java \
    src/main/dev/walkietalkie/Downsampler.java test/dev/walkietalkie/DownsamplerTest.java \
    src/main/dev/walkietalkie/CopiesLock.java test/dev/walkietalkie/CopiesLockTest.java
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.TalkGateTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.DuckerTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.PairSwapTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.PairCodeTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.MicChoiceTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.OwnSoundTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.UpdateFlowTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.UpdateLinkTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.SaveCallsTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.MicCopyTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.DownsamplerTest
  "$JAVA_HOME/bin/java" -ea -cp out/test dev.walkietalkie.CopiesLockTest
  # The app's own side of pairing, over loopback. It needs Android's classes to compile, and the
  # emulator's Variant to pair without a VPN. android.jar has no working JSONObject, so test/org/json has one.
  mkdir -p out/test/pairing
  "$JAVA_HOME/bin/javac" -Xlint:all,-options -Werror -implicit:none -source 11 -target 11 -classpath "$JAR" -d out/test/pairing \
    src/main/dev/walkietalkie/GatewayLink.java src/main/dev/walkietalkie/PairCode.java src/main/dev/walkietalkie/Pairing.java \
    src/main/dev/walkietalkie/PairSwap.java src/main/dev/walkietalkie/PhoneKey.java src/debug/dev/walkietalkie/Variant.java \
    test/org/json/JSONException.java test/org/json/JSONObject.java test/dev/walkietalkie/PairExchangeTest.java
  "$JAVA_HOME/bin/java" -ea -cp "out/test/pairing:$JAR" dev.walkietalkie.PairExchangeTest
  exit 0
fi
BUILD="out/$VARIANT"

rm -rf "out/${VARIANT:?}" "out/$OUT_NAME" "out/$OUT_NAME.version"
mkdir -p "$BUILD/classes" "$BUILD/gen"
"$BT/aapt2" compile --dir res -o "$BUILD/res.zip"
"$BT/aapt2" link -o "$BUILD/base.apk" --manifest AndroidManifest.xml -I "$JAR" \
  --version-code "$VERSION_CODE" --version-name "$VERSION_NAME" \
  --java "$BUILD/gen" ${DEBUG_FLAG[@]+"${DEBUG_FLAG[@]}"} "$BUILD/res.zip"
# shellcheck disable=SC2046
"$JAVA_HOME/bin/javac" -Xlint:all,-options -Werror -source 11 -target 11 -classpath "$JAR" -d "$BUILD/classes" \
  $(find src/main "src/$VARIANT" "$BUILD/gen" -name '*.java')
# shellcheck disable=SC2046
"$BT/d8" --release --min-api 33 --lib "$JAR" --output "$BUILD" $(find "$BUILD/classes" -name '*.class')
cp "$BUILD/base.apk" "$BUILD/unaligned.apk"
(cd "$BUILD" && zip -q -j unaligned.apk classes.dex)
"$BT/zipalign" -f -P 16 4 "$BUILD/unaligned.apk" "out/$OUT_NAME"

KEYSTORE="${WALKIE_KEYSTORE:-$TOOLS/walkie-talkie.jks}"
PASSWORD_FILE="$KEYSTORE.password"
if [ ! -f "$KEYSTORE" ]; then
  # A random password in a private file beside the key. Neither goes near the repository.
  (umask 077; openssl rand -hex 32 > "$PASSWORD_FILE")
  "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$KEYSTORE" -storepass:file "$PASSWORD_FILE" \
    -keypass:file "$PASSWORD_FILE" -alias walkie -keyalg RSA -keysize 2048 -validity 10000 -dname CN=walkie-talkie
  chmod 600 "$KEYSTORE"
fi
"$BT/apksigner" sign --ks "$KEYSTORE" --ks-pass "file:$PASSWORD_FILE" --ks-key-alias walkie "out/$OUT_NAME"
"$BT/apksigner" verify --min-sdk-version 33 "out/$OUT_NAME"
"$BT/aapt2" dump badging "out/$OUT_NAME" | sed -n 1p > "out/$OUT_NAME.version"  # what walkie-gateway update reads
echo "Built android/out/$OUT_NAME, version $VERSION_NAME"
