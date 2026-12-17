#!/bin/bash
# Build a self-contained aloud.app and (with --install) put it in /Applications.
#
#   macos/build.sh            → build/aloud.app
#   macos/build.sh --install  → also replaces /Applications/aloud.app and relaunches it
#
# The bundle carries its own CPython (a relocatable python-build-standalone
# copy that uv manages) with every dependency installed into it, so nothing
# outside the .app is needed except the voice models, which download to
# ~/.cache/huggingface on first use. Contents/MacOS/aloud is a small C
# launcher that embeds that interpreter (see macos/launcher.c).
#
# Signing: with a local "aloud Local Code Signing" identity (created once by
# macos/make-signing-identity.sh) the designated requirement is
# `identifier + certificate leaf`, which survives rebuilds — so the
# Accessibility grant does too. Ad-hoc signatures are pinned to the cdhash and
# would make macOS ask for Accessibility again after every build.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"
APP="$BUILD/aloud.app"
PYVER=3.13
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/app/__init__.py")"
BUILDNUM="$(git -C "$ROOT" rev-list --count HEAD 2>/dev/null || echo 1)"
SIGN_DIR="$HOME/.config/aloud/signing"
KEYCHAIN="$SIGN_DIR/aloud-signing.keychain-db"
IDENTITY="aloud Local Code Signing"

step() { printf '\033[1m▸ %s\033[0m\n' "$*"; }

step "Python $PYVER (python-build-standalone via uv)"
uv python install "$PYVER" >/dev/null
# Newest uv-managed $PYVER build (never a venv: a venv is not relocatable).
PYSRC="$(ls -d "$(uv python dir)"/cpython-$PYVER.*-macos-aarch64-none 2>/dev/null | sort -V | tail -1)"
[ -x "$PYSRC/bin/python$PYVER" ] || { echo "no uv-managed Python $PYVER found"; exit 1; }
echo "  $PYSRC"

step "Assembling $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
RES="$APP/Contents/Resources"
# Tk, headers, the test suite and IDLE are dead weight in a menu bar app.
rsync -a \
  --exclude 'include/' --exclude 'share/' --exclude 'lib/pkgconfig/' \
  --exclude 'lib/tcl*' --exclude 'lib/tk*' --exclude 'lib/itcl*' --exclude 'lib/thread*' \
  --exclude 'lib/libtcl*' --exclude 'lib/libtk*' \
  --exclude 'lib/python3.*/test/' --exclude 'lib/python3.*/idlelib/' \
  --exclude 'lib/python3.*/tkinter/' --exclude 'lib/python3.*/turtledemo/' \
  --exclude 'lib/python3.*/ensurepip/' --exclude 'lib/python3.*/lib-dynload/_tkinter*' \
  --exclude '__pycache__/' --exclude 'EXTERNALLY-MANAGED' \
  "$PYSRC/" "$RES/python/"
PY="$RES/python/bin/python$PYVER"

step "Dependencies"
# torch arrives transitively through misaki[en] → spacy-curated-transformers,
# which only the transformer spaCy pipelines use. Kokoro's G2P runs
# en_core_web_sm, so the ~500 MB of torch never loads; leave it out.
uv pip install --quiet --python "$PY" --break-system-packages \
  -r "$ROOT/requirements.txt" \
  "en-core-web-sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
uv pip uninstall --quiet --python "$PY" --break-system-packages \
  torch spacy-curated-transformers curated-transformers curated-tokenizers 2>/dev/null || true

step "App code"
rsync -a --exclude '__pycache__/' "$ROOT/app/" "$RES/app/"
cp "$ROOT/macos/boot.py" "$RES/boot.py"
[ -d "$ROOT/macos/resources" ] && rsync -a "$ROOT/macos/resources/" "$RES/"
# The launcher never writes bytecode (it would break the signature seal), so
# compile everything now or every launch pays for it.
"$PY" -m compileall -q -j 0 "$RES/python/lib" "$RES/app" "$RES/boot.py" >/dev/null 2>&1 || true

step "Live Activity (Dynamic Island)"
# ActivityKit for macOS needs the macOS 27.3 SDK. The Xcode in /Applications
# may be older, so look for any Xcode whose SDK is new enough; without one the
# app builds fine and app/island.py stays a no-op. ALOUD_DEVELOPER_DIR picks one.
LA_DEV=""
for d in "${ALOUD_DEVELOPER_DIR:-}" "$HOME/Downloads/Xcode.app/Contents/Developer" \
         "/Applications/Xcode.app/Contents/Developer" "$(xcode-select -p 2>/dev/null)"; do
  [ -n "$d" ] && [ -d "$d" ] || continue
  v="$(DEVELOPER_DIR="$d" xcrun --sdk macosx --show-sdk-version 2>/dev/null || echo 0)"
  if [ "$(printf '%s\n27.3\n' "$v" | sort -V | head -1)" = 27.3 ]; then LA_DEV="$d"; break; fi
done
APPEX="$APP/Contents/PlugIns/aloudActivity.appex"
if [ -n "$LA_DEV" ]; then
  echo "  SDK $(DEVELOPER_DIR="$LA_DEV" xcrun --sdk macosx --show-sdk-version) ($LA_DEV)"
  LA="$ROOT/macos/LiveActivity"
  # Both sides are built as module "aloud": ActivityKit pairs the app's
  # activity with the widget by the attributes' qualified name.
  DEVELOPER_DIR="$LA_DEV" xcrun swiftc -O -swift-version 5 -module-name aloud \
    -target arm64-apple-macos14.0 -emit-library \
    "$LA"/Shared/*.swift "$LA"/Bridge/*.swift \
    -Xlinker -weak_framework -Xlinker ActivityKit \
    -Xlinker -install_name -Xlinker @rpath/aloud-island.dylib \
    -o "$RES/aloud-island.dylib"
  # The widget extension, linked the way Xcode links app extensions.
  mkdir -p "$APPEX/Contents/MacOS"
  DEVELOPER_DIR="$LA_DEV" xcrun swiftc -O -swift-version 5 -module-name aloud \
    -target arm64-apple-macos27.3 -parse-as-library -application-extension \
    "$LA"/Shared/*.swift "$LA"/Widget/*.swift \
    -Xlinker -e -Xlinker _NSExtensionMain \
    -o "$APPEX/Contents/MacOS/aloudActivity"
  cat > "$APPEX/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleDevelopmentRegion</key><string>en</string>
<key>CFBundleIdentifier</key><string>com.helzeiah.aloud.activity</string>
<key>CFBundleExecutable</key><string>aloudActivity</string>
<key>CFBundleName</key><string>aloudActivity</string>
<key>CFBundleDisplayName</key><string>aloud</string>
<key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
<key>CFBundleSupportedPlatforms</key><array><string>MacOSX</string></array>
<key>CFBundlePackageType</key><string>XPC!</string>
<key>CFBundleShortVersionString</key><string>$VERSION</string>
<key>CFBundleVersion</key><string>$BUILDNUM</string>
<key>LSMinimumSystemVersion</key><string>27.3</string>
<key>NSExtension</key><dict><key>NSExtensionPointIdentifier</key><string>com.apple.widgetkit-extension</string></dict>
</dict></plist>
PL
  # Widget extensions must be sandboxed; the app itself must not be
  # (Accessibility, the event tap), and doesn't need to be.
  cat > "$BUILD/widget.entitlements" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>com.apple.security.app-sandbox</key><true/></dict></plist>
PL
else
  echo "  skipped: no Xcode with the macOS 27.3 SDK"
fi

step "Launcher"
cp "$PYSRC/lib/libpython$PYVER.dylib" "$RES/python/lib/libpython$PYVER.dylib"
install_name_tool -id "@rpath/libpython$PYVER.dylib" "$RES/python/lib/libpython$PYVER.dylib" 2>/dev/null
clang -O2 -Wall -mmacosx-version-min=14.0 \
  -I "$PYSRC/include/python$PYVER" \
  -L "$RES/python/lib" -lpython$PYVER \
  -Wl,-rpath,@executable_path/../Resources/python/lib \
  -o "$APP/Contents/MacOS/aloud" "$ROOT/macos/launcher.c"

sed -e "s/@VERSION@/$VERSION/" -e "s/@BUILD@/$BUILDNUM/" \
  "$ROOT/macos/Info.plist" > "$APP/Contents/Info.plist"
if [ -f "$RES/AppIcon.icns" ]; then
  /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string AppIcon" "$APP/Contents/Info.plist"
fi
if [ -d "$APPEX" ]; then
  /usr/libexec/PlistBuddy -c "Add :NSSupportsLiveActivities bool true" "$APP/Contents/Info.plist"
fi
printf 'APPL????' > "$APP/Contents/PkgInfo"

step "Signing"
# Every Mach-O must carry a valid signature to load on Apple Silicon; the
# dylib whose install name changed above lost its own.
if [ -f "$KEYCHAIN" ]; then
  security unlock-keychain -p "$(cat "$SIGN_DIR/keychain.pass")" "$KEYCHAIN"
  SIGN=(--keychain "$KEYCHAIN" --sign "$IDENTITY")
  echo "  identity: $IDENTITY"
else
  SIGN=(--sign -)
  echo "  ad-hoc (run macos/make-signing-identity.sh to keep Accessibility across rebuilds)"
fi
codesign --force "${SIGN[@]}" "$RES/python/lib/libpython$PYVER.dylib"
if [ -d "$APPEX" ]; then
  codesign --force "${SIGN[@]}" "$RES/aloud-island.dylib"
  codesign --force "${SIGN[@]}" --identifier com.helzeiah.aloud.activity \
    --entitlements "$BUILD/widget.entitlements" "$APPEX"
fi
codesign --force "${SIGN[@]}" --identifier com.helzeiah.aloud "$APP"
codesign --verify --strict "$APP"
du -sh "$APP" | awk '{print "  size: " $1}'

if [ "${1:-}" = "--install" ]; then
  step "Installing to /Applications"
  pkill -f "aloud.app/Contents/MacOS/aloud" 2>/dev/null || true
  pkill -f "python.* -m app.main" 2>/dev/null || true
  # macOS keeps the old widget extension running after a reinstall and the
  # island keeps drawing its old views until a new process renders them.
  pkill -f "aloud.app/Contents/PlugIns/aloudActivity.appex/" 2>/dev/null || true
  sleep 0.5
  rm -rf /Applications/aloud.app
  ditto "$APP" /Applications/aloud.app
  open /Applications/aloud.app
  echo "  /Applications/aloud.app (launched)"
fi
