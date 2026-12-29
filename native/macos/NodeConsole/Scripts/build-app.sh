#!/usr/bin/env bash
# Build and package the NodeConsole SwiftUI macOS app as an ad-hoc signed .app
# bundle. Intended for local/internal pilot use; it is not Developer ID signed
# or notarized.
set -euo pipefail

APP_NAME="NodeConsole"
VERSION="0.1.0"
CONFIGURATION="release"
SIGN=1

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACKAGE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
OUTPUT_DIR="$PACKAGE_DIR/dist"

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Build the SwiftPM release binary and assemble a macOS .app bundle:
  <output>/NodeConsole.app/Contents/MacOS/NodeConsole

Options:
  --debug          Build the debug configuration instead of release
  --output DIR     Bundle output directory (default: $PACKAGE_DIR/dist)
  --no-sign        Skip ad-hoc codesign
  -h, --help       Show this help

The bundle is ad-hoc signed (codesign --sign -), which is enough for local
launch on this machine. Developer ID signing, notarization and a universal
binary are out of scope for this first native step.
EOF
}

fail() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --debug)
      CONFIGURATION="debug"
      shift
      ;;
    --release)
      CONFIGURATION="release"
      shift
      ;;
    --output)
      [[ $# -ge 2 ]] || fail "--output requires a directory"
      OUTPUT_DIR="$2"
      shift 2
      ;;
    --no-sign)
      SIGN=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      fail "unknown option: $1"
      ;;
  esac
done

[[ -n "$OUTPUT_DIR" ]] || fail "output directory must not be empty"
[[ "$OUTPUT_DIR" != "/" ]] || fail "refusing to use / as the output directory"
mkdir -p "$OUTPUT_DIR"
OUTPUT_DIR="$(cd "$OUTPUT_DIR" && pwd)"
APP_BUNDLE="$OUTPUT_DIR/$APP_NAME.app"

case "$APP_BUNDLE" in
  "$OUTPUT_DIR/$APP_NAME.app") ;;
  *) fail "refusing to write an unexpected bundle path: $APP_BUNDLE" ;;
esac

echo "==> Package:     $PACKAGE_DIR"
echo "==> Configuration: $CONFIGURATION"
echo "==> Output:      $APP_BUNDLE"

cd "$PACKAGE_DIR"

echo "==> swift build -c $CONFIGURATION"
swift build -c "$CONFIGURATION"

BIN_DIR="$(swift build -c "$CONFIGURATION" --show-bin-path)"
BINARY="$BIN_DIR/$APP_NAME"
[[ -x "$BINARY" ]] || fail "built binary not found or not executable: $BINARY"

if [[ -e "$APP_BUNDLE" ]]; then
  echo "==> Replacing existing bundle: $APP_BUNDLE"
  rm -rf -- "$APP_BUNDLE"
fi

echo "==> Assembling bundle"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$BINARY" "$APP_BUNDLE/Contents/MacOS/$APP_NAME"
chmod 755 "$APP_BUNDLE/Contents/MacOS/$APP_NAME"
cp "$PACKAGE_DIR/Resources/Info.plist" "$APP_BUNDLE/Contents/Info.plist"
if [[ -x /usr/libexec/PlistBuddy ]]; then
  /usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$APP_BUNDLE/Contents/Info.plist" >/dev/null
fi
if [[ -f "$PACKAGE_DIR/README.md" ]]; then
  cp "$PACKAGE_DIR/README.md" "$APP_BUNDLE/Contents/Resources/README.md"
fi

echo "==> Validating Info.plist"
plutil -lint "$APP_BUNDLE/Contents/Info.plist"

if [[ "$SIGN" == "1" ]]; then
  echo "==> Ad-hoc signing bundle"
  if command -v codesign >/dev/null 2>&1; then
    codesign --force --sign - --timestamp=none "$APP_BUNDLE"
    codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"
  else
    echo "warning: codesign not found; skipping ad-hoc signing" >&2
  fi
else
  echo "==> Skipping codesign (--no-sign)"
fi

echo "==> Bundle contents"
find "$APP_BUNDLE" -maxdepth 3 -print | sed "s|$OUTPUT_DIR/||"
echo "==> Binary checksum"
shasum -a 256 "$APP_BUNDLE/Contents/MacOS/$APP_NAME"
echo "==> Version smoke test"
"$APP_BUNDLE/Contents/MacOS/$APP_NAME" --version

cat <<EOF
==> Done: $APP_BUNDLE
Launch with: open "$APP_BUNDLE"
Notes: ad-hoc signed only (not notarized); macOS Gatekeeper may warn if the
bundle is moved to another machine. Build a universal binary with
\`swift build -c release --arch arm64 --arch x86_64\` if both architectures are needed.
EOF
