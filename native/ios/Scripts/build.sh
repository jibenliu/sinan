#!/usr/bin/env bash
# Reproducible build for the native client:
#   1. regenerate NodeClient.xcodeproj from the local Swift sources
#   2. run the shared core XCTest suite with `swift test`
#   3. build the iOS app for the iOS Simulator SDK with xcodebuild
#   4. build the optional macOS target for local verification with xcodebuild
#      and ad-hoc sign it so it can be launched from this checkout
set -euo pipefail

IOS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CORE_DIR="$IOS_ROOT/NodeClientCore"
BUILD_DIR="$IOS_ROOT/build"
DERIVED="$BUILD_DIR/DerivedData"
PROJECT="$IOS_ROOT/NodeClient.xcodeproj"

RUN_TESTS=1
RUN_IOS=1
RUN_MAC=1
CLEAN=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --skip-tests   Skip the NodeClientCore swift test suite
  --ios-only     Build only the iOS target (plus tests unless skipped)
  --mac-only     Build only the macOS target (plus tests unless skipped)
  --clean        Remove $BUILD_DIR before building
  -h, --help     Show this help

Outputs:
  iOS app:      $BUILD_DIR/ios/Sym/Debug-iphonesimulator/NodeClient.app (iOS Simulator SDK, compile-only)
  macOS app:    $DERIVED/Build/Products/Debug/NodeClientMac.app
  logs:         $BUILD_DIR/logs/

The iOS build targets the arm64 Simulator SDK. To launch the app in Xcode,
install a compatible simulator runtime and select the NodeClient scheme.
The NodeClientMac scheme builds the shared UI for macOS.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-tests) RUN_TESTS=0; shift ;;
    --ios-only) RUN_MAC=0; shift ;;
    --mac-only) RUN_IOS=0; shift ;;
    --clean) CLEAN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; echo "error: unknown option: $1" >&2; exit 2 ;;
  esac
done

if [[ "$CLEAN" == "1" ]]; then
  [[ "$BUILD_DIR" == "$IOS_ROOT/build" ]] || { echo "error: refusing to clean unexpected path" >&2; exit 1; }
  rm -rf -- "$BUILD_DIR"
fi
mkdir -p "$BUILD_DIR/logs"

echo "==> Native client root: $IOS_ROOT"
echo "==> Xcode: $(xcodebuild -version | tr '\n' ' ')"
echo "==> Swift: $(swift --version 2>&1 | head -1)"

echo "==> Generating Xcode project"
python3 "$IOS_ROOT/Scripts/generate_xcodeproj.py" | tee "$BUILD_DIR/logs/generate.log"

if [[ "$RUN_TESTS" == "1" ]]; then
  echo "==> swift test (NodeClientCore)"
  (cd "$CORE_DIR" && swift test) 2>&1 | tee "$BUILD_DIR/logs/core-tests.log" | grep -E "Executed [0-9]+ tests|error:|Test Case.*failed" | tail -5
fi

if [[ "$RUN_IOS" == "1" ]]; then
  echo "==> xcodebuild NodeClient (iOS Simulator SDK, compile-only)"
  mkdir -p "$BUILD_DIR/ios/Sym" "$BUILD_DIR/ios/Obj"
  xcodebuild \
    -project "$PROJECT" \
    -target NodeClient \
    -sdk iphonesimulator \
    -configuration Debug \
    -arch arm64 \
    CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO \
    SYMROOT="$BUILD_DIR/ios/Sym" \
    OBJROOT="$BUILD_DIR/ios/Obj" \
    build > "$BUILD_DIR/logs/ios-build.log" 2>&1 || {
      echo "error: iOS simulator build failed; see $BUILD_DIR/logs/ios-build.log" >&2
      grep -E "error:|BUILD FAILED" "$BUILD_DIR/logs/ios-build.log" | tail -20 >&2
      exit 1
    }
  grep -E "warning:|BUILD SUCCEEDED|BUILD FAILED" "$BUILD_DIR/logs/ios-build.log" | tail -10
  IOS_APP="$BUILD_DIR/ios/Sym/Debug-iphonesimulator/NodeClient.app"
  [[ -d "$IOS_APP" ]] || { echo "error: iOS app not found at $IOS_APP" >&2; exit 1; }
  echo "    product: $IOS_APP"
  file "$IOS_APP/NodeClient" | sed 's/^/    binary: /'
  du -sh "$IOS_APP" | sed 's/^/    size: /'
fi

if [[ "$RUN_MAC" == "1" ]]; then
  echo "==> xcodebuild NodeClientMac (macOS)"
  xcodebuild \
    -project "$PROJECT" \
    -scheme NodeClientMac \
    -configuration Debug \
    -destination 'platform=macOS' \
    -derivedDataPath "$DERIVED" \
    CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO \
    build > "$BUILD_DIR/logs/macos-build.log" 2>&1 || {
      echo "error: macOS build failed; see $BUILD_DIR/logs/macos-build.log" >&2
      grep -E "error:|BUILD FAILED" "$BUILD_DIR/logs/macos-build.log" | tail -20 >&2
      exit 1
    }
  grep -E "warning:|BUILD SUCCEEDED|BUILD FAILED" "$BUILD_DIR/logs/macos-build.log" | tail -10
  MAC_APP="$DERIVED/Build/Products/Debug/NodeClientMac.app"
  [[ -d "$MAC_APP" ]] || { echo "error: macOS app not found at $MAC_APP" >&2; exit 1; }
  echo "==> Ad-hoc signing macOS app for local launch"
  codesign --force --sign - --timestamp=none "$MAC_APP"
  codesign --verify --deep --strict --verbose=2 "$MAC_APP" 2>&1 | sed 's/^/    /'
  echo "    product: $MAC_APP"
  du -sh "$MAC_APP" | sed 's/^/    size: /'
fi

echo "==> Done"
