"""
Where the app is running from: source or a packaged build, and on which OS.

Everything that depends on that lives here: finding bundled tools, the
environment for child processes and where settings and logs are kept.
"""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

APP_NAME = "Video Downloader"

# Apps opened from Finder don't get the shell's PATH, so Homebrew has to be added
HOMEBREW_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")

# Folders inside the bundle that hold each tool. The Windows build uses
# subfolders and the macOS build puts everything at the top level.
_TOOL_FOLDERS = {
    "yt-dlp": ("yt-dlp", "."),
    "ffmpeg": ("ffmpeg", "."),
    "ffprobe": ("ffmpeg", "."),
}


def is_frozen() -> bool:
    """True when running as a packaged (PyInstaller) app."""
    return getattr(sys, "frozen", False)


def is_macos() -> bool:
    return sys.platform == "darwin"


def bundle_dir() -> Path:
    """Folder holding the files packaged with the app."""
    return Path(getattr(sys, "_MEIPASS", None) or Path(sys.executable).parent)


def get_bundled_path(tool_name: str) -> Optional[str]:
    """Path of a tool packaged with the app, or None."""
    if not is_frozen():
        return None
    filename = f"{tool_name}.exe" if sys.platform == "win32" else tool_name
    for folder in _TOOL_FOLDERS.get(tool_name, (".",)):
        path = bundle_dir() / folder / filename
        if path.is_file():
            return str(path)
    return None


def find_tool(name: str) -> Optional[str]:
    """Find a command line tool: bundled first, then installed."""
    return get_bundled_path(name) or shutil.which(name, path=child_env().get("PATH"))


def get_ytdlp_command() -> List[str]:
    """
    Command that runs yt-dlp.

    In a packaged app sys.executable is the app itself, so "-m yt_dlp" would
    open a second copy of the app instead of running yt-dlp.
    """
    if is_frozen():
        return [find_tool("yt-dlp") or "yt-dlp"]
    return [sys.executable, "-m", "yt_dlp"]


def child_env() -> dict:
    """
    Environment for child processes.

    The bundled yt-dlp is a PyInstaller program too. If it inherits our
    PyInstaller variables or library paths it tries to use our bundle as its
    own and crashes, so they are removed.
    """
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if is_macos():
        paths = env.get("PATH", "").split(os.pathsep)
        env["PATH"] = os.pathsep.join([*paths, *(d for d in HOMEBREW_DIRS if d not in paths)])
    if is_frozen():
        for key in list(env):
            if key.startswith(("_MEIPASS", "_PYI")):
                del env[key]
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        for key in ("DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "LD_LIBRARY_PATH"):
            env.pop(key, None)
            # PyInstaller saves the user's own value under this name
            original = env.pop(f"{key}_ORIG", None)
            if original:
                env[key] = original
    return env


def no_window_flags() -> int:
    """Popen creationflags that stop a console window appearing on Windows."""
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def new_group_flags() -> dict:
    """Popen options that let kill_tree() stop the process and its children."""
    return {} if sys.platform == "win32" else {"start_new_session": True}


def kill_tree(process: subprocess.Popen) -> None:
    """
    Stop a process and everything it started.

    yt-dlp starts ffmpeg, and the packaged yt-dlp runs as two processes, so
    stopping only the first would leave the download going in the background.
    The process must have been started with new_group_flags().
    """
    if process.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], check=True,
                           capture_output=True, creationflags=no_window_flags())
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        process.kill()


def _writable_file(name: str, *library_folder: str) -> Path:
    """
    Path for a file the app writes.

    A Mac app opened from Finder starts in /, which is read-only, so packaged
    Mac builds use ~/Library. Everything else uses the current folder.
    """
    if is_frozen() and is_macos():
        folder = Path.home().joinpath("Library", *library_folder, APP_NAME)
        folder.mkdir(parents=True, exist_ok=True)
        return folder / name
    return Path(name)


def settings_path() -> Path:
    return _writable_file("settings.json", "Application Support")


def log_path() -> Path:
    return _writable_file("video_dl_gui.log", "Logs")


def default_output_folder() -> Path:
    """The user's video folder, which macOS calls Movies."""
    return Path.home() / ("Movies" if is_macos() else "Videos")


def is_network_path(path) -> bool:
    """Whether a folder is on another machine, such as a NAS. False if it can't be told."""
    path = os.path.abspath(path)
    try:
        if os.name == "nt":
            if path.startswith("\\\\"):
                return True
            import ctypes
            return ctypes.windll.kernel32.GetDriveTypeW(os.path.splitdrive(path)[0] + "\\") == 4  # DRIVE_REMOTE
        if is_macos():
            output = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=5).stdout
            mounts = re.findall(r"^.+? on (.+) \((\w+)", output, re.MULTILINE)
        else:
            with open("/proc/mounts", encoding="utf-8") as f:
                mounts = [(line.split()[1].replace("\\040", " "), line.split()[2]) for line in f]
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return False
    return _is_remote_mount(os.path.realpath(path), mounts)


def _is_remote_mount(path: str, mounts) -> bool:
    """mounts is a list of (folder, filesystem type)."""
    holding = [(folder, kind) for folder, kind in mounts
               if path == folder or path.startswith(folder.rstrip("/") + "/")]
    if not holding:
        return False
    kind = max(holding, key=lambda mount: len(mount[0]))[1]
    return kind in ("smbfs", "cifs", "smb3", "nfs", "nfs4", "afpfs", "webdav", "davfs", "fuse.sshfs", "fuse.rclone")


def local_temp_folder() -> Path:
    """Somewhere on this computer for unfinished downloads. The same each time, so they can resume."""
    user = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    folder = Path(tempfile.gettempdir()) / f"VideoDownloader{user}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder
