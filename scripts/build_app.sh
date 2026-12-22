#!/usr/bin/env bash
# Builds and signs dist/Dictify.app: a complete app that doesn't depend on this folder.
#
# macOS gives the microphone and Accessibility permissions to the signed app. So the
# signature has to cover all the code that runs, and Hardened Runtime has to keep other
# programs from loading their code into it.
#
# Signs with your Apple certificate if there is one. Without one the signature is only
# local ("ad-hoc"), and macOS asks for the permissions again after every new build.
set -euo pipefail
cd "$(dirname "$0")/.."

APP="dist/Dictify.app"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

rm -rf build "$APP"
if ! ./.venv/bin/python setup.py py2app >"$WORK/build.log" 2>&1; then
  tail -30 "$WORK/build.log" >&2
  exit 1
fi
# A Python that runs any script it is given has no place in an app with permissions.
# The app's starter needs a program with that name, so it becomes a copy of the starter itself.
# Not a link: the starter takes a link as a sign of a development build and then loads
# Python's own files from outside the app.
cp -f "$APP/Contents/MacOS/Dictify" "$APP/Contents/MacOS/python"

# The sound library is looked for in this folder first, before ~/lib and /usr/local/lib,
# where another program could put its own version.
mkdir -p "$APP/Contents/Frameworks"
PORTAUDIO="$(find "$APP/Contents/Resources" -name libportaudio.dylib -type f | head -1)"
[ -n "$PORTAUDIO" ] || { echo "libportaudio.dylib is missing from the app" >&2; exit 1; }
cp -f "$PORTAUDIO" "$APP/Contents/Frameworks/libportaudio.dylib"

IDENTITY="${DICTIFY_SIGN_IDENTITY:-$(security find-identity -v -p codesigning |
  awk '/"(Developer ID Application|Apple Development): /{print $2; exit}')}"
ENTITLEMENTS="$WORK/entitlements.plist"
plutil -create xml1 "$ENTITLEMENTS"
plutil -insert 'com\.apple\.security\.device\.audio-input' -bool YES "$ENTITLEMENTS"
if [ -z "$IDENTITY" ]; then
  echo "No Apple certificate found, using a local signature."
  IDENTITY="-"
  # Local signatures have no team, so macOS can't match the app with its own libraries.
  plutil -insert 'com\.apple\.security\.cs\.disable-library-validation' -bool YES "$ENTITLEMENTS"
fi

sign() { codesign --force --options runtime --timestamp=none --sign "$IDENTITY" "$@" 2>"$WORK/sign.log" || { cat "$WORK/sign.log" >&2; exit 1; }; }
BINARIES=("$APP/Contents/MacOS/python")
while IFS= read -r file; do BINARIES+=("$file"); done < <(
  find "$APP/Contents/Frameworks" "$APP/Contents/Resources" -type f -exec file --separator '|' {} + |
    awk -F'|' '/Mach-O/ && !/\(for architecture/ {print $1}')
sign "${BINARIES[@]}"
for framework in "$APP"/Contents/Frameworks/*.framework/Versions/[0-9]*; do
  if [ -d "$framework" ]; then sign "$framework"; fi
done
codesign --force --options runtime --timestamp=none --entitlements "$ENTITLEMENTS" --sign "$IDENTITY" "$APP"

# Stop here if one of the protections is missing.
codesign --verify --deep --strict "$APP"
SIGNATURE="$(codesign -dv --entitlements - "$APP" 2>&1)"
grep -q 'flags=.*runtime' <<<"$SIGNATURE" || { echo "Hardened Runtime is missing" >&2; exit 1; }
if grep -q 'get-task-allow' <<<"$SIGNATURE"; then echo "get-task-allow is set" >&2; exit 1; fi
LINKS="$(find "$APP" -type l -exec readlink {} +)"
if grep -q '^/' <<<"$LINKS"; then echo "The app links to files outside itself" >&2; exit 1; fi
if [ -L "$APP/Contents/MacOS/python" ]; then echo "MacOS/python must not be a link" >&2; exit 1; fi
echo "Built $APP"
