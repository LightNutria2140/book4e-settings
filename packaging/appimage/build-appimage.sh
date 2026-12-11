#!/bin/bash
# Build the AppImage (Python + PySide6 bundled, runs on any distribution) into dist/.
#   bash packaging/appimage/build-appimage.sh [version]      e.g. 0.1.0 or v0.1.0
# Builds for the machine's own architecture (x86_64 or aarch64). Needs python3 with venv
# and internet access (python-appimage downloads its Python base image, PySide6 and
# appimagetool). Run from anywhere; nothing outside dist/ and a temp folder is touched.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$PWD
VER=${1:-$(awk '/^Version:/{print $2}' packaging/book4e-settings.spec)}; VER=${VER#v}
ARCH=$(uname -m)
case $ARCH in x86_64|aarch64) ;; *) echo "unsupported architecture $ARCH"; exit 1 ;; esac
PY=3.12
OUT=$ROOT/dist/book4e-settings-$VER-$ARCH.AppImage
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT

echo "== building book4e-settings $VER for $ARCH with $(python3 --version)"
python3 -m venv "$T/venv"
"$T/venv/bin/pip" install -q python-appimage
# The Python base image. python-appimage would look it up with an anonymous GitHub API
# call, which GitHub's own build machines often get refused (shared rate limit); use the
# workflow's token when there is one.
echo "== fetching the Python $PY base image"
AUTH=(); [ -n "${GITHUB_TOKEN:-}" ] && AUTH=(-H "Authorization: Bearer $GITHUB_TOKEN")
curl -fsSL "${AUTH[@]}" -o "$T/release.json" \
	"https://api.github.com/repos/niess/python-appimage/releases/tags/python$PY"
BASEURL=$(python3 - "$T/release.json" "$ARCH" <<'PY'
import json, re, sys
rel = json.load(open(sys.argv[1]))
pat = re.compile(r"^python[0-9.]+-cp[0-9]+-cp[0-9]+-manylinux2014_" + sys.argv[2] + r"\.AppImage$")
urls = [a["browser_download_url"] for a in rel["assets"] if pat.match(a["name"])]
print(urls[0] if urls else "")
PY
)
[ -n "$BASEURL" ] || { echo "no manylinux2014_$ARCH base image for Python $PY"; exit 1; }
echo "   ${BASEURL##*/}"
BASE=$T/${BASEURL##*/}	# python-appimage reads the version from this name
curl -fsSL -o "$BASE" "$BASEURL"; chmod +x "$BASE"

echo "== bundling Python $PY + PySide6 (python-appimage)"
cd "$T"
"$T/venv/bin/python-appimage" build app "$ROOT/packaging/appimage" \
	-b "$BASE" -l manylinux2014_$ARCH -p $PY -n book4e-settings --no-packaging \
	-x "$ROOT/book4e-settings.py" "$ROOT/LICENSE"
# python-appimage names the folder after the menu name ("Galaxy Book settings-<arch>")
D=$(find "$T" -maxdepth 1 -type d -name '*-'"$ARCH" | head -1)
[ -n "$D" ] && [ -x "$D/AppRun" ] || { echo "no AppDir built"; exit 1; }
mv "$D" "$T/AppDir"; D=$T/AppDir

echo "== trimming unused Qt parts"
# ---- drop the parts of Python/Qt the app does not use (about 2/3 of the size)
SP=$D/opt/python$PY/lib/python$PY/site-packages
P=$SP/PySide6
rm -rf "$SP"/pip "$SP"/pip-* "$P"/{assistant,designer,linguist,lrelease,lupdate,qmlformat,qmllint,qmlls,svgtoqml,doc,include,typesystems,glue,scripts} \
	"$P"/libpyside6qml.* "$P"/Qt/{qml,translations,libexec,metatypes}
for m in Designer Help LabsStyleKit Qml QmlFeatures Quick QuickControls2 QuickTest QuickWidgets Sql Test UiTools; do
	rm -f "$P/Qt$m".abi3.so "$P/Qt$m".pyi
done
rm -f "$P"/Qt/lib/libQt6{Quick,Qml,Designer,Labs,Lottie,Help,Sql,Test,UiTools,WaylandCompositor,WaylandEglCompositor,EglFS,EglFs}*
rm -rf "$P"/Qt/plugins/{designer,qmltooling,sqldrivers,egldeviceintegrations,wayland-graphics-integration-server}
find "$D" -name __pycache__ -type d -prune -exec rm -rf {} +

# ---- remove any plugin/module left needing a deleted Qt library, then check the rest
missing() {	# true if $1 needs a bundled library that is gone
	local out; out=$(LD_LIBRARY_PATH="$P/Qt/lib" ldd "$1" 2>/dev/null || true)
	awk '/libQt6|libicu|libpyside|libshiboken/ && /not found/ {f=1} END {exit !f}' <<< "$out"
}
for f in $(find "$P/Qt/plugins" -name '*.so'); do missing "$f" && { echo "   drop plugin ${f#$P/Qt/plugins/}"; rm -f "$f"; }; done
bad=0
for f in "$P"/Qt{Core,Gui,Widgets,DBus,Svg}.abi3.so "$P"/Qt/plugins/platforms/*.so; do
	missing "$f" && { echo "MISSING Qt library for $f"; LD_LIBRARY_PATH="$P/Qt/lib" ldd "$f" | grep 'not found'; bad=1; }
done
[ $bad = 0 ] || exit 1
"$D/usr/bin/python$PY" -sE -c 'import PySide6.QtWidgets, PySide6.QtDBus, PySide6.QtSvg; print("   bundled PySide6", PySide6.__version__)'

# ---- pack
echo "== packing the AppImage"
# --no-packaging skips appimagetool, so fetch it (a fresh machine has no cache)
"$T/venv/bin/python-appimage" install appimagetool
AT=$("$T/venv/bin/python-appimage" which appimagetool)
[ -x "$AT" ] || { echo "appimagetool not available ($AT)"; exit 1; }
mkdir -p "$ROOT/dist"
ARCH=$ARCH "$AT" --no-appstream "$D" "$OUT" >/dev/null
ls -la "$OUT"
