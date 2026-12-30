#!/usr/bin/env bash
# Build "Video Downloader.app" for macOS, with yt-dlp and ffmpeg inside.
# The app is built for the architecture of the Python in the virtual environment.
set -euo pipefail
cd "$(dirname "$0")"

APP="dist/Video Downloader.app"
YTDLP="build_tools/yt-dlp"
YTDLP_URL="https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_macos"

if [ "$(uname)" != "Darwin" ]; then
    echo "ERROR: Mac apps can only be built on a Mac. For Windows use build_exe.py."
    exit 1
fi

PYTHON=""
for venv in venv .venv; do
    if [ -x "$venv/bin/python3" ]; then PYTHON="$venv/bin/python3"; break; fi
done
if [ -z "$PYTHON" ]; then
    echo "ERROR: no virtual environment found. Create one first:"
    echo "  python3 -m venv venv && venv/bin/pip install -r requirements.txt pyinstaller"
    exit 1
fi

for tool in ffmpeg ffprobe; do
    if ! command -v "$tool" >/dev/null; then
        echo "ERROR: $tool not found. Install it with: brew install ffmpeg"
        exit 1
    fi
done

# Sites change often, so fetch the current yt-dlp for every build
echo "==> Downloading yt-dlp..."
mkdir -p build_tools
if curl -fL --retry 3 -o "$YTDLP.new" "$YTDLP_URL"; then
    mv "$YTDLP.new" "$YTDLP"
    chmod +x "$YTDLP"
elif [ -f "$YTDLP" ]; then
    echo "    Download failed: using the copy from the last build"
else
    echo "ERROR: could not download yt-dlp"
    exit 1
fi
echo "    yt-dlp $("$YTDLP" --version)"

echo "==> Building the app..."
"$PYTHON" -m PyInstaller video_dl_gui.spec --noconfirm --clean

# yt-dlp is itself a PyInstaller program and PyInstaller damages it if it is
# part of the build, so it goes in afterwards and the app is signed again
echo "==> Adding yt-dlp and signing..."
cp "$YTDLP" "$APP/Contents/Frameworks/yt-dlp"
codesign --force --deep --sign - "$APP" ||
    echo "WARNING: signing failed. The app may not open on Apple Silicon."

echo "==> Checking the bundled tools..."
"$APP/Contents/Frameworks/yt-dlp" --version >/dev/null
"$APP/Contents/Frameworks/ffmpeg" -version >/dev/null
"$APP/Contents/Frameworks/ffprobe" -version >/dev/null

echo ""
echo "Built: $APP ($(du -sh "$APP" | cut -f1 | tr -d ' '), $(uname -m))"
echo "Run:   open \"$APP\""
