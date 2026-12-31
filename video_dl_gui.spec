# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for the macOS app. Build it with ./build_macos.sh, which also
adds yt-dlp. (The Windows build is made by build_exe.py.)

Output: dist/Video Downloader.app
"""

import os
import platform
import re
import shutil
import subprocess
import sys

from PyInstaller.utils.hooks import collect_data_files

# Homebrew lives in /opt/homebrew on Apple Silicon and /usr/local on Intel
HOMEBREW_LIB = re.compile(r"\s+((?:/opt/homebrew|/usr/local)/\S+)")


def collect_dylibs(binary, found):
    """Add the Homebrew libraries a binary needs, and the ones those need."""
    output = subprocess.run(["otool", "-L", binary], capture_output=True, text=True).stdout
    for line in output.splitlines()[1:]:
        match = HOMEBREW_LIB.match(line)
        if match:
            library = os.path.realpath(match.group(1))
            if library not in found and os.path.isfile(library):
                found.add(library)
                collect_dylibs(library, found)


tools = set()
for name in ("ffmpeg", "ffprobe"):
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"{name} not found: brew install ffmpeg")
    tools.add(os.path.realpath(path))
    if sys.platform == "darwin":
        collect_dylibs(os.path.realpath(path), tools)

# The newest release tag, so the app's version doesn't need editing by hand
version = subprocess.run(
    ["git", "describe", "--tags", "--abbrev=0"], capture_output=True, text=True, cwd=SPECPATH,
).stdout.strip() or "0.0.0"

a = Analysis(
    ["video_dl_gui.py"],
    pathex=[SPECPATH],
    binaries=[(path, ".") for path in sorted(tools)],
    datas=[
        *collect_data_files("customtkinter"),  # Themes and fonts
        *collect_data_files("playwright_stealth"),  # Its scripts
        # rich loads modules with hyphens in their names, which are only
        # found if they are included as plain files
        *collect_data_files("rich", include_py_files=True),
    ],
    hiddenimports=["playwright.sync_api", "playwright_stealth"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Video Downloader",
    console=False,
    strip=False,
    upx=False,
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Video Downloader")

app = BUNDLE(
    coll,
    name="Video Downloader.app",
    bundle_identifier="com.videodownloader.app",
    info_plist={
        "CFBundleShortVersionString": version,
        "NSHighResolutionCapable": True,
        # An Intel build also runs on Apple Silicon, through Rosetta
        "LSArchitecturePriority": [platform.machine()],
    },
)
