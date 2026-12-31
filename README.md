# Video Downloader

Multi-platform video downloader with a GUI, automatic platform detection, browser-based video scanning, and authenticated site support.

## Supported Platforms

| Platform | Notes |
|----------|-------|
| **YouTube** | Public videos |
| **Vimeo** | Public, unlisted, password-protected, embed-only |
| **Kinescope** | HLS master playlists |
| **GetCourse** | HLS proxy streams |
| **Skillshare** | Cloudflare Stream (requires login profile) |
| **Patreon / Mux** | `stream.mux.com` — use Source page field |
| **Direct HLS** | Any `.m3u8` stream URL |
| **Other sites** | Any page yt-dlp supports: paste the page URL |

## GUI Usage

Run the GUI:

```bash
python video_dl_gui.py
```

Or open `Video Downloader.app` on macOS or the bundled exe on Windows.

### Adding a URL

Paste a video URL into the URL field and click **+ Add** (or press Enter).

For direct stream URLs from sites like Patreon that restrict playback by origin, also paste the page you found the video on into the **Source page** field — this is sent as the HTTP `Referer` header.

If a stream has its sound on a separate URL, paste that into **Audio URL** and the two are muxed for you without re-encoding.

### Quality

| Setting | Result |
|---------|--------|
| **Max** | Highest resolution available, whatever the codec. Saved as MP4 if the codecs suit it, otherwise MKV (VP9 or Opus, for example) |
| **1080p** | The same, capped at 1080p |
| **Prefer H.264 + AAC (MP4)** | H.264 first, even if a higher resolution exists in another codec. Best for editing and media servers |

### Download checks

Every finished file is checked with ffprobe before it is marked as completed. A missing segment, a lost audio track or an unreadable file is reported as an error. A video with no sound, or with audio and video of different lengths, is completed with a warning.

### Authenticated Sites (Skillshare, Patreon, etc.)

1. Go to **Settings** and click **Setup Profile** under the Login Profile section.
2. A Chrome window opens — log in to any sites you want to download from.
3. Close the browser when done. On macOS quit it with Cmd+Q, because closing the window leaves it running.
4. Downloads will now use the saved logins automatically. If the profile has no login for a site, your normal browser is tried next.

The profile persists between sessions. It is stored in:

- Windows: `%LOCALAPPDATA%\VideoDownloader\detection-profile`
- macOS: `~/Library/Application Support/VideoDownloader/detection-profile`
- Linux: `~/.local/share/VideoDownloader/detection-profile`

Chrome or Edge must be installed. The first time cookies are used on macOS, it asks for permission to read the browser's "Safe Storage" keychain entry.

### Detect Videos from a Page

Click **Detect Videos** to open the browser scanner:

1. Enter a page URL (e.g., a Skillshare class page).
2. Click **Detect**. Chrome or Edge opens, starts the video and visits every lesson in the page's menu, opening folded chapters as it goes. Untick **Get every video** if you only want the one on the page. A long course takes a while, and **Stop** keeps what has been found so far.
   - A page that is only a list of videos, such as a Patreon collection, works too. It scrolls down to load the whole list then opens each one.
   - Files are named after their lessons. The site's own numbers are used if it has them (`1.2 Making Toast`), otherwise they are added in menu order (`01 Welcome`).
   - If there is no menu but the address has a lesson number in it, such as `lesson_id=1.3`, it counts through those instead.
3. Check the videos found and click **Add to Queue**.

It finds HLS and DASH streams, direct video files and embedded Vimeo and YouTube players. Audio-only streams are left out. The page address and title go with each video, so protected streams work and files get sensible names. If the audio is a separate stream it is added automatically, or the list says **No audio found**.

You can close the browser early to keep what has been found so far.

This works for any site where the video URL isn't visible in the page source.

### Queue Controls

| Button | Action |
|--------|--------|
| **Start** | Start/resume downloading |
| **Pause** | Stop starting new downloads (current download finishes) |
| **Cancel** | Cancel all active downloads |
| **Clear Done** | Remove completed/error/cancelled items |
| **Open Folder** | Open the output folder in Explorer |

### Sharing the Connection

Without a limit, a download uses all the bandwidth it can get. The app starts with a **Speed limit** of 20 Mbit/s to leave some for everything else in the building. You can change it in Settings: about half to two thirds of your line speed is a good start. The command line has no limit unless you add `--limit`. You can change a limit during a download, but turning one on or off only applies from the next download (or click **Cancel** then **Start**). Speeds are shown in Mbit/s so they can be compared with a speed test. **Fast mode** opens more connections, which takes a bigger share from other devices. It has no effect when there is a limit.

If the output folder is on a network drive, videos are put together on this computer and copied across once at the end.

### Batch Files

Click **Batch File** to load a `.txt` file with one URL per line. Lines starting with `#` are ignored.

### Saving the Queue

**Export** saves the unfinished videos in the queue, with their names, source pages and separate audio links. **Import** adds them back later or on another computer. Some sites' stream links expire, so an old export may need a fresh Detect Videos scan. Stream links can also contain access to members-only videos, so take care who you share the file with.

---

## CLI Usage

```bash
python video_dl.py "URL" [OPTIONS]
```

### Options

```
  -B, --batch TEXT       Batch file with URLs (one per line)
  -p, --password TEXT    Password for password-protected Vimeo videos
  -o, --output TEXT      Output directory (default: current directory)
  -n, --name TEXT        Output filename (without extension)
  -b, --browser TEXT     Browser for cookies (chrome/firefox/edge)
  --profile TEXT         Browser profile name (e.g. "Profile 1")
  --aria2                Use aria2c for faster downloads
  -f, --fast             16 connections instead of 4
  --limit MBITS          Most bandwidth to use, in Mbit/s
  --dry-run              Print command without running it
  -F, --list-formats     List available formats
  --no-cookies           Skip cookie extraction
  --no-progress          Disable rich progress bar
  --h264                 Prefer H.264 + AAC in MP4 over the highest resolution
  --max-height INTEGER   Limit the resolution, e.g. 1080
  --audio-url TEXT       Separate audio stream to mux with a video-only URL
  --referer TEXT         Page the video is embedded on (HTTP Referer)
```

---

## Installation

### macOS: Standalone App

Download `VideoDownloader-macOS.zip` from the [Releases](../../releases) page. It is for Apple Silicon Macs, and yt-dlp and ffmpeg are included. Unzip it and move the app to Applications. The app isn't notarised by Apple, so macOS may block it the first time. To allow it:
```bash
xattr -dr com.apple.quarantine "/Applications/Video Downloader.app"
```

Build the app with yt-dlp and ffmpeg included:

```bash
brew install ffmpeg
python3 -m venv venv
venv/bin/pip install -r requirements.txt pyinstaller
./build_macos.sh
open "dist/Video Downloader.app"
```

The app is built for the type of Mac you build it on. An Intel build also runs on Apple Silicon through Rosetta. If Python was installed with Homebrew you may also need `brew install python-tk`.

Settings are kept in `~/Library/Application Support/Video Downloader/` and the log in `~/Library/Logs/Video Downloader/`.

### Windows: Standalone Executable

Download the exe from the [Releases](../../releases) page. yt-dlp and ffmpeg are included.

To build it yourself:
```powershell
pip install -r requirements.txt pyinstaller
python build_exe.py --no-chromium
```

Leave out `--no-chromium` to include a browser for computers without Chrome or Edge.

### Automatic Builds

GitHub tests every push on Windows, macOS and Linux, then builds the Windows and macOS (Apple Silicon) apps and checks that they work. To get one, open the latest run under [Actions](../../actions) and download it from **Artifacts**. You need to be signed in to GitHub and builds are kept for 14 days.

To check an app on your own computer, run it with `--self-test report.txt`.

### Run from Source

1. Install ffmpeg (`winget install ffmpeg`, `brew install ffmpeg` or your package manager).

2. Create a virtual environment and install dependencies:
```bash
python -m venv .venv
.venv\Scripts\activate       # Windows
source .venv/bin/activate    # macOS/Linux

pip install -r requirements.txt
playwright install chromium
```

3. Run:
```bash
python video_dl_gui.py  # GUI
python video_dl.py      # CLI
```

---

## Tests

```bash
pip install pytest
python -m pytest tests
```

The tests generate their own streams and serve them locally, so they need ffmpeg but not the internet.

---

## Troubleshooting

### 403 Forbidden on Mux/Patreon streams
The stream URL has an origin restriction. Paste the Patreon post URL into the **Source page** field — this sends it as the HTTP `Referer`.

### No audio in downloaded video
The URL is for a video-only stream. The app looks for its master playlist automatically and warns you if it can't find one. In that case use the master playlist URL (often ends with `master.m3u8` or `playlist.m3u8`) or paste the audio stream into **Audio URL**.

### Site not logging in through Setup Profile
Some sites detect automation. Close the profile browser fully between sessions. The Setup Profile button opens a plain Chrome window (no automation flags).

### "Could not extract cookies" / authentication failures
Set up the login profile in Settings → Setup Profile and log in to the site there. Close that browser before downloading.

Chrome and Edge on Windows encrypt their cookies so that other programs may not be able to read them. The login profile avoids this. On the command line you can also log in with Firefox and use `--browser firefox`.

Cookies are only sent to the site they belong to.

### URL expired or instant 403
Direct stream URLs expire. Get a fresh URL from the source page.

---

## Project Structure

```
video-downloader/
├── video_dl_gui.py      # GUI entry point
├── video_dl.py          # CLI entry point
├── build_macos.sh       # Builds the macOS app
├── video_dl_gui.spec    # PyInstaller settings for the macOS app
├── build_exe.py         # Builds the Windows exe
├── core/
│   ├── runtime.py       # Packaged/source and OS differences
│   ├── stream_detect.py # Sorts a page's requests into videos
│   ├── throttle.py      # Steady speed limit for downloads
│   ├── lesson_menu.py   # Finds the menu of lessons on a course page
│   ├── detector.py      # URL and platform detection
│   ├── downloader.py    # Download orchestration
│   ├── commands.py      # yt-dlp command building
│   ├── media.py         # ffmpeg checks, muxing and verification
│   ├── playlist.py      # HLS playlist inspection
│   ├── auth.py          # Finding and reading login cookies
│   └── browser_detect.py # Playwright-based video detection
├── gui/
│   ├── app.py           # Main window
│   ├── managers/        # Queue, workers, events
│   ├── models/          # Settings, queue item dataclasses
│   └── widgets/         # UI components
└── requirements.txt
```

## License

MIT License
