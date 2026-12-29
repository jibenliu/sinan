#!/usr/bin/env bash
# Sets up the local Android build toolchain OUTSIDE the repository.
#
# Everything is downloaded into:
#   ${ANDROID_TOOLCHAIN_DIR:-$HOME/.agentconsistency-toolchains/android}
#
# Nothing here is committed to the repository. The script is idempotent: it
# skips components that are already installed.
#
# Components:
#   - JDK 17 (Amazon Corretto 17, aarch64 or x86_64 macOS)  -> $ROOT/jdk
#   - Android command-line tools 11076708                   -> $ROOT/sdk/cmdline-tools/latest
#   - Android SDK platform-tools, platforms;android-35,
#     build-tools;35.0.0                                    -> $ROOT/sdk
#   - [--with-emulator] Android Emulator + arm64-v8a
#     Google APIs API 35 system image                       -> $ROOT/sdk
#   - Gradle 8.9 distribution                               -> $ROOT/gradle/gradle-8.9
#   - Gradle wrapper cache for the official URL             -> $GRADLE_USER_HOME/wrapper/dists
#
# Gradle distribution:
#   - Set GRADLE_DIST_URL to use a specific distribution.
#   - By default the script tries the official Gradle distribution first.
#     GRADLE_MIRROR_URL selects the fallback (Tencent Cloud by default).
#   - The cache is seeded for the URL in gradle/wrapper/gradle-wrapper.properties
#     so later wrapper invocations can reuse the downloaded distribution.
#     The default cache root is ~/.gradle.
#     Set GRADLE_USER_HOME to relocate that cache.
#
# Usage:
#   native/android/scripts/setup-toolchain.sh
#   native/android/scripts/setup-toolchain.sh --with-emulator
#   ANDROID_TOOLCHAIN_DIR=/opt/ac-android native/android/scripts/setup-toolchain.sh --with-emulator
#
# --with-emulator installs the Android Emulator and the system image
# `system-images;android-35;google_apis;arm64-v8a` from
# dl.google.com for the opt-in headless UI smoke (`scripts/ui_smoke.py`).
# It requires an Apple Silicon macOS host (arm64-v8a image) and hardware
# virtualization (Hypervisor.framework / HVF). Without the flag, the emulator
# and system image are not downloaded.

set -euo pipefail

WITH_EMULATOR=0
for arg in "$@"; do
  case "$arg" in
    --with-emulator) WITH_EMULATOR=1 ;;
    -h|--help)
      sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg (supported: --with-emulator, --help)" >&2
      exit 2
      ;;
  esac
done

ROOT="${ANDROID_TOOLCHAIN_DIR:-$HOME/.agentconsistency-toolchains/android}"
GRADLE_VERSION="8.9"
CMDLINE_TOOLS_BUILD="11076708"
GRADLE_DIST_URL="${GRADLE_DIST_URL:-}"
GRADLE_MIRROR_URL="${GRADLE_MIRROR_URL:-https://mirrors.cloud.tencent.com/gradle/gradle-${GRADLE_VERSION}-bin.zip}"
GRADLE_USER_HOME_DIR="${GRADLE_USER_HOME:-$HOME/.gradle}"

OS_ARCH="$(uname -m)"
case "$OS_ARCH" in
  arm64) CORRETTO_URL="https://corretto.aws/downloads/latest/amazon-corretto-17-aarch64-macos-jdk.tar.gz" ;;
  x86_64) CORRETTO_URL="https://corretto.aws/downloads/latest/amazon-corretto-17-x64-macos-jdk.tar.gz" ;;
  *)
    echo "Unsupported macOS architecture: $OS_ARCH (expected arm64 or x86_64)" >&2
    exit 1
    ;;
esac

mkdir -p "$ROOT/dl" "$ROOT/jdk" "$ROOT/sdk" "$ROOT/gradle"
JAVA_HOME_DIR="$ROOT/jdk/Contents/Home"

echo "==> toolchain root: $ROOT"

# 1. JDK 17
if [ -x "$JAVA_HOME_DIR/bin/java" ]; then
  echo "==> JDK already installed: $("$JAVA_HOME_DIR/bin/java" -version 2>&1 | head -1)"
else
  echo "==> downloading JDK 17 (Corretto, $OS_ARCH)"
  curl -fL --retry 3 --connect-timeout 20 -o "$ROOT/dl/corretto17.tar.gz" "$CORRETTO_URL"
  rm -rf "$ROOT/jdk" && mkdir -p "$ROOT/jdk"
  tar -xzf "$ROOT/dl/corretto17.tar.gz" -C "$ROOT/jdk" --strip-components=1
  "$JAVA_HOME_DIR/bin/java" -version
fi
export JAVA_HOME="$JAVA_HOME_DIR"
export PATH="$JAVA_HOME/bin:$PATH"

# 2. Android command-line tools
SDKMANAGER="$ROOT/sdk/cmdline-tools/latest/bin/sdkmanager"
if [ -x "$SDKMANAGER" ]; then
  echo "==> Android command-line tools already installed"
else
  echo "==> downloading Android command-line tools ($CMDLINE_TOOLS_BUILD)"
  curl -fL --retry 3 --connect-timeout 20 -o "$ROOT/dl/cmdline-tools.zip" \
    "https://dl.google.com/android/repository/commandlinetools-mac-${CMDLINE_TOOLS_BUILD}_latest.zip"
  rm -rf "$ROOT/sdk/cmdline-tools" && mkdir -p "$ROOT/sdk/cmdline-tools"
  unzip -q -o "$ROOT/dl/cmdline-tools.zip" -d "$ROOT/sdk/cmdline-tools"
  mv "$ROOT/sdk/cmdline-tools/cmdline-tools" "$ROOT/sdk/cmdline-tools/latest"
fi

export ANDROID_HOME="$ROOT/sdk"
export ANDROID_SDK_ROOT="$ANDROID_HOME"

# 3. SDK packages
need_install=0
[ -d "$ANDROID_HOME/platforms/android-35" ] || need_install=1
[ -d "$ANDROID_HOME/build-tools/35.0.0" ] || need_install=1
[ -d "$ANDROID_HOME/platform-tools" ] || need_install=1
if [ "$need_install" -eq 1 ]; then
  echo "==> accepting Android SDK licenses and installing platform-tools, platforms;android-35, build-tools;35.0.0"
  yes | "$SDKMANAGER" --sdk_root="$ANDROID_HOME" --licenses >/dev/null 2>&1 || true
  "$SDKMANAGER" --sdk_root="$ANDROID_HOME" "platform-tools" "platforms;android-35" "build-tools;35.0.0"
else
  echo "==> Android SDK packages already installed (platforms;android-35, build-tools;35.0.0, platform-tools)"
fi

# 3b. Optional emulator + arm64 system image for the headless UI smoke
if [ "$WITH_EMULATOR" -eq 1 ]; then
  if [ "$OS_ARCH" != "arm64" ]; then
    echo "--with-emulator requires an Apple Silicon (arm64) macOS host for the arm64-v8a system image." >&2
    exit 1
  fi
  EMULATOR_IMAGE_DIR="$ANDROID_HOME/system-images/android-35/google_apis/arm64-v8a"
  need_emulator=0
  [ -x "$ANDROID_HOME/emulator/emulator" ] || need_emulator=1
  [ -d "$EMULATOR_IMAGE_DIR" ] || need_emulator=1
  if [ "$need_emulator" -eq 1 ]; then
    echo "==> installing emulator + system-images;android-35;google_apis;arm64-v8a (dl.google.com)"
    yes | "$SDKMANAGER" --sdk_root="$ANDROID_HOME" --licenses >/dev/null 2>&1 || true
    "$SDKMANAGER" --sdk_root="$ANDROID_HOME" "emulator" "system-images;android-35;google_apis;arm64-v8a"
  else
    echo "==> Android Emulator + arm64-v8a API 35 system image already installed"
  fi
  echo "==> accel check:"
  "$ANDROID_HOME/emulator/emulator" -accel-check 2>&1 | head -5 || true
else
  echo "==> emulator/system image not requested (pass --with-emulator for the opt-in UI smoke)"
fi

# 4. Gradle distribution (outside the repo)
GRADLE_BIN="$ROOT/gradle/gradle-${GRADLE_VERSION}/bin/gradle"
GRADLE_ZIP="$ROOT/dl/gradle-${GRADLE_VERSION}-bin.zip"
if [ -x "$GRADLE_BIN" ] && [ -f "$GRADLE_ZIP" ]; then
  echo "==> Gradle $GRADLE_VERSION already extracted"
else
  if [ ! -f "$GRADLE_ZIP" ]; then
    if [ -n "$GRADLE_DIST_URL" ]; then
      echo "==> downloading Gradle $GRADLE_VERSION from $GRADLE_DIST_URL"
      curl -fL --retry 3 --connect-timeout 15 --max-time 300 -o "$GRADLE_ZIP" "$GRADLE_DIST_URL"
    else
      echo "==> downloading Gradle $GRADLE_VERSION (official URL)"
      if ! curl -fL --retry 1 --connect-timeout 10 --max-time 90 -o "$GRADLE_ZIP" \
        "https://services.gradle.org/distributions/gradle-${GRADLE_VERSION}-bin.zip"; then
        echo "    official distribution URL unreachable; falling back to $GRADLE_MIRROR_URL"
        rm -f "$GRADLE_ZIP"
        curl -fL --retry 3 --connect-timeout 20 -o "$GRADLE_ZIP" "$GRADLE_MIRROR_URL"
      fi
    fi
  fi
  rm -rf "$ROOT/gradle/gradle-${GRADLE_VERSION}"
  unzip -q -o "$GRADLE_ZIP" -d "$ROOT/gradle"
fi
"$GRADLE_BIN" --version | head -10

# 5. Seed the Gradle wrapper cache for the official URL committed in the repo
#    (gradle/wrapper/gradle-wrapper.properties), so `./gradlew` never needs
#    github.com. The cache directory name is the Gradle wrapper's MD5->base36
#    hash of the distributionUrl.
WRAPPER_DIST_NAME="gradle-${GRADLE_VERSION}-bin"
WRAPPER_URL="https://services.gradle.org/distributions/${WRAPPER_DIST_NAME}.zip"
# Gradle wrapper cache directory hash: MD5(distributionUrl) rendered in base36.
HASH="$(python3 - "$WRAPPER_URL" <<'PY'
import hashlib, sys
n = int.from_bytes(hashlib.md5(sys.argv[1].encode("utf-8")).digest(), "big")
digits = "0123456789abcdefghijklmnopqrstuvwxyz"
out = ""
while n:
    n, rem = divmod(n, 36)
    out = digits[rem] + out
print(out)
PY
)"
WRAPPER_DIR="$GRADLE_USER_HOME_DIR/wrapper/dists/${WRAPPER_DIST_NAME}/${HASH}"
if [ -d "$WRAPPER_DIR/gradle-${GRADLE_VERSION}" ] && [ -f "$WRAPPER_DIR/${WRAPPER_DIST_NAME}.zip.ok" ]; then
  echo "==> Gradle wrapper cache already seeded: $WRAPPER_DIR"
else
  echo "==> seeding Gradle wrapper cache: $WRAPPER_DIR"
  mkdir -p "$WRAPPER_DIR"
  cp "$GRADLE_ZIP" "$WRAPPER_DIR/${WRAPPER_DIST_NAME}.zip"
  unzip -q -o "$GRADLE_ZIP" -d "$WRAPPER_DIR"
  touch "$WRAPPER_DIR/${WRAPPER_DIST_NAME}.zip.ok"
fi

cat <<EOF

Toolchain ready (outside the repository):
  JAVA_HOME=$JAVA_HOME
  ANDROID_HOME=$ANDROID_HOME
  GRADLE_HOME=$ROOT/gradle/gradle-${GRADLE_VERSION}
  Gradle wrapper cache=$WRAPPER_DIR

Next:
  export JAVA_HOME="$JAVA_HOME"
  export ANDROID_HOME="$ANDROID_HOME"
  native/android/scripts/build.sh

Optional headless emulator UI smoke (needs --with-emulator above):
  native/android/scripts/ui_smoke.py
EOF
