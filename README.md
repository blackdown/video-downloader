# Video Downloader

A desktop app for Windows and Mac that saves online videos to your computer. Paste a link, or point it at a page and let it find the videos for you. There is a command line version too.

It works with many video sites, embedded players and direct stream links. Sites change often and some protect their videos, so the simplest way to find out whether one works is to try it. It doesn't remove DRM.

Please only download videos you have the right to keep.

## What it does

- **Finds videos on a page**, including whole courses and pages that list lots of videos, then names and numbers the files to match
- **Joins separate video and audio streams** without re-encoding
- **Checks every finished file**, so a damaged download or missing sound isn't reported as a success
- **Uses your own logins** for sites where you are a member
- **Leaves room on your connection** with a steady speed limit
- **Queues downloads** and lets you export the list for later or for another computer

## Install

Download the app from the [Releases](../../releases) page. yt-dlp and ffmpeg are included. You also need Chrome or Edge for finding videos on a page and for logging in to sites.

### Windows

Download `VideoDownloader.exe` and run it. There is nothing to install. Windows may warn you the first time because the app isn't signed.

### Mac

Download `VideoDownloader-macOS.zip`, unzip it and move the app to Applications. It is for Apple Silicon.

The app isn't notarised by Apple, so macOS may block it the first time. To allow it:

```bash
xattr -dr com.apple.quarantine "/Applications/Video Downloader.app"
```

## Using the app

### Download from a link

1. Paste the link into the top box and click **+ Add**.
2. The download starts by itself. Click **Open Folder** to see the finished file.

The other boxes are optional:

| Box | When to use it |
|-----|----------------|
| **Source page** | The page the video is on. Some direct stream links only work with it |
| **Audio URL** | The sound, if it is a separate stream |
| **Filename** | A name of your own |

To add several links at once, put them in a text file with one per line and click **Batch File**. Lines starting with `#` are ignored.

### Find the videos on a page

1. Set up the login profile first (see below). You only need to do this once.
2. Click **Detect Videos**, paste the page address and click **Detect**. A browser opens and plays each video briefly to find it.
3. Check the list and click **Add to Queue**.

If the page has a menu of lessons or is a list of videos, the app visits each one. Untick **Get every video if the page has a list or menu of them** to get only the video on that page. A long list takes a while, and **Stop** keeps what it has found so far.

### Sites that need a login

1. Click **Setup Profile** and log in to the sites you use.
2. Close that browser before you download. On a Mac, quit it with Cmd+Q.

Your logins stay on your computer and are only sent to the site they belong to. On a Mac, you may be asked to allow access to the keychain the first time.

### Quality

| Setting | Result |
|---------|--------|
| **Max** | The highest resolution, whatever the codec. Saved as MP4 where possible, otherwise MKV |
| **1080p** | The same, up to 1080p |
| **Prefer H.264 + AAC (MP4)** | Chooses H.264 even if another codec has a higher resolution. Best for editing and media servers |

### Speed limit

The limit starts at 20 Mbit/s so that other devices aren't slowed down. About half of what a speed test shows is a good setting. You can change it during a download, but turning it on or off waits for the next one.

**Fast mode** opens more connections and takes a bigger share from other devices. It has no effect while there is a limit.

### Save the queue

**Export** saves the unfinished videos to a file and **Import** adds them back. Stream links can expire, and some give access to members-only videos, so be careful who you share the file with.

## If something goes wrong

| Problem | What to try |
|---------|-------------|
| Access denied or a 403 error | Put the page address in **Source page**. If the site needs a login, use **Setup Profile** |
| A link that used to work has stopped | Stream links expire. Get a new one from the page |
| No sound | Use the main playlist link, or paste the audio stream into **Audio URL** |
| Every link gives the same video | Use **Detect Videos**, as the site only changes the video inside a browser |
| A site has stopped working | Download the latest version of the app |

**View Log** shows what happened in detail.

## Command line

Run it from source, as described below:

```bash
python video_dl.py "https://example.com/video" -o Videos
```

Useful options:

| Option | What it does |
|--------|--------------|
| `-B`, `--batch FILE` | Download every link in a text file |
| `-n`, `--name NAME` | Choose the filename |
| `-p`, `--password TEXT` | Password for a protected video |
| `--h264` | Prefer H.264 + AAC in MP4 |
| `--max-height 1080` | Limit the resolution |
| `--limit 20` | Limit the speed in Mbit/s. There is no limit without it |
| `--referer URL` | The page the video is on |
| `--audio-url URL` | A separate audio stream to join |

`python video_dl.py --help` lists the rest.

## For developers

### Run from source

You need Python 3 and ffmpeg (`winget install ffmpeg` or `brew install ffmpeg python-tk`).

```bash
python3 -m venv .venv
source .venv/bin/activate    # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
python video_dl_gui.py
```

### Test

```bash
pip install pytest
python -m pytest tests
```

The tests make their own streams, so they don't use any real sites.

### Build

Windows:

```powershell
pip install -r requirements.txt pyinstaller
python build_exe.py --no-chromium
```

Mac:

```bash
brew install ffmpeg
python3 -m venv venv
venv/bin/pip install -r requirements.txt pyinstaller
./build_macos.sh
```

GitHub also tests and builds both apps when code is pushed. They are under **Artifacts** on each run in [Actions](../../actions) for 14 days. To check a finished app, run it with `--self-test report.txt`.

### Release

1. Publish a release with a new tag, such as `1.3.0`. The Mac app takes its version from the tag.
2. In [Actions](../../actions), run **Test and build** on that tag and wait for it to pass.
3. Run **Attach apps to release** and enter the tag.

Changes are listed in the [changelog](CHANGELOG.md).

## Licence

MIT
