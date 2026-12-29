#!/usr/bin/env bash
# Build/test helper for the native Android client.
#
# Usage:
#   native/android/scripts/build.sh                 # ./gradlew test assembleDebug
#   native/android/scripts/build.sh test            # JVM unit tests only
#   native/android/scripts/build.sh assembleDebug   # debug APK only
#   native/android/scripts/build.sh :core:test --tests '*ApprovalPlannerTests*'
#
# Toolchain location (must already be installed by scripts/setup-toolchain.sh):
#   ${ANDROID_TOOLCHAIN_DIR:-$HOME/.agentconsistency-toolchains/android}
# JAVA_HOME / ANDROID_HOME already set in the environment take precedence.
#
# Nothing is downloaded by this script and nothing is committed.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ANDROID_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="${ANDROID_TOOLCHAIN_DIR:-$HOME/.agentconsistency-toolchains/android}"

if [ -z "${JAVA_HOME:-}" ] || [ ! -x "${JAVA_HOME:-}/bin/java" ]; then
  if [ -x "$ROOT/jdk/Contents/Home/bin/java" ]; then
    export JAVA_HOME="$ROOT/jdk/Contents/Home"
  fi
fi
if [ -z "${ANDROID_HOME:-}" ] || [ ! -d "${ANDROID_HOME:-}/platforms" ]; then
  if [ -d "$ROOT/sdk/platforms" ]; then
    export ANDROID_HOME="$ROOT/sdk"
    export ANDROID_SDK_ROOT="$ANDROID_HOME"
  fi
fi

if [ -z "${JAVA_HOME:-}" ] || [ ! -x "${JAVA_HOME}/bin/java" ]; then
  echo "JAVA_HOME is not set and no toolchain was found at $ROOT/jdk." >&2
  echo "Run native/android/scripts/setup-toolchain.sh first (or export JAVA_HOME)." >&2
  exit 1
fi
if [ -z "${ANDROID_HOME:-}" ] || [ ! -d "$ANDROID_HOME/platforms" ]; then
  echo "ANDROID_HOME is not set and no SDK was found at $ROOT/sdk." >&2
  echo "Run native/android/scripts/setup-toolchain.sh first (or export ANDROID_HOME)." >&2
  exit 1
fi

cd "$ANDROID_DIR"

if [ "$#" -eq 0 ]; then
  set -- test assembleDebug
fi

echo "==> ./gradlew $*"
echo "    JAVA_HOME=$JAVA_HOME"
echo "    ANDROID_HOME=$ANDROID_HOME"
./gradlew "$@" --console=plain

if [ -f "$ANDROID_DIR/app/build/outputs/apk/debug/app-debug.apk" ] && [ "$#" -gt 0 ]; then
  case " $* " in
    *assembleDebug*|*build*)
      APK="$ANDROID_DIR/app/build/outputs/apk/debug/app-debug.apk"
      echo "==> debug APK: $APK ($(du -h "$APK" | cut -f1))"
      ;;
  esac
fi
