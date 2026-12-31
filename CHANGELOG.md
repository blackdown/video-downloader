# Changelog

## Unreleased

### Added
- **Right-click menu** with Cut, Copy and Paste in every text box
- **Export** and **Import** for the download queue
- **Speed limit** in Settings (20 Mbit/s to begin with) and `--limit` on the command line, so that a download leaves bandwidth for other devices. Data arrives evenly instead of in bursts, and the limit can be changed during a download
- **Whole courses**: Detect Videos recognises a menu of lessons on most course sites, opens folded chapters and visits every lesson. It can also count through numbered lesson addresses
- **Lists of videos**: Detect Videos opens every video on a page that only links to them, such as a Patreon collection
- **Lesson names and numbers**: files from a course are named after their lessons and numbered in order
- **Automatic builds**: GitHub tests every push and builds the Windows and macOS apps. `--self-test` checks a finished app
- **macOS app build** (`build_macos.sh`), brought over from the `mac` branch. It now supports Apple Silicon as well as Intel Homebrew and includes video detection
- **Login profile on macOS and Linux**: Chrome and Edge are found on macOS and the saved logins are used for downloads
- **Download verification**: finished files are checked with ffprobe before being reported as completed
- **Audio URL**: mux a video-only stream with its audio stream (GUI field and `--audio-url`)
- **Video-only links** switch to their master playlist automatically when it can be found
- **Prefer H.264 + AAC** option in the GUI and `--h264`, `--max-height` and `--referer` on the command line
- Any page yt-dlp supports can now be downloaded, including those with separate audio and video
- Local stream tests in `tests/`
- **Mux stream support** — `stream.mux.com` HLS URLs now detected and downloaded (covers Patreon video posts)
- **Source page URL field** — optional "Source page URL" input in the URL bar; sent as HTTP `Referer` header, required for Mux streams with `playback_restriction_id` origin restrictions
- **Login profile for authenticated downloads** — detection profile cookies (Chrome session) are now extracted and passed to yt-dlp via a Netscape cookies file, enabling downloads from Skillshare, Patreon, and other members-only sites without needing the browser open
- **Setup Profile moved to Settings panel** — no longer buried inside the Detect Videos dialog
- **Browser-based video detection** (`Detect Videos` button) — launches Chrome via Playwright with stealth to scan network requests for video streams on any page
- **playwright-stealth v2 support** — `Stealth().hook_playwright_context()` API used to reduce bot-detection fingerprinting during video scanning
- **Default save folder** set to the current user's `Videos` folder

### Changed
- Downloads use 4 connections instead of 16, or 16 instead of 32 in Fast mode, which leaves more for other devices
- Speeds are shown in Mbit/s
- Videos for a network drive are put together on this computer and copied across once
- The Windows app includes the stable ffmpeg 9.1 instead of a nightly build
- The Windows build includes the files playwright-stealth needs and no longer compresses the bundled yt-dlp, which could damage it
- `browser-cookie3` and `cryptography` are no longer needed
- **Max quality now means the highest resolution**. It used to prefer H.264, which usually meant 1080p on YouTube. Tick **Prefer H.264 + AAC** for the old preference
- Files are saved as MKV when their codecs don't suit MP4
- ffmpeg and ffprobe are required and checked for before downloading
- The command line returns a non-zero exit code when a download fails
- Profile setup now launches a plain Chrome subprocess (no Playwright/CDP) so login pages load without bot-detection interference
- Cookie extraction prefers detection profile cookies over live browser extraction; falls back gracefully when neither is available
- `CommandBuilder` now accepts `referer_url` and adds `--referer` to yt-dlp for direct streams
- `VimeoDownloader` now accepts and threads `referer_url` through to command building
- Simplified auth/settings UI — removed browser dropdown (login profile handles auth instead)
- URL input strips all whitespace including embedded newlines (handles copy-paste of multi-line JWT tokens)
- Detect Videos dialog directs user to Settings for profile setup rather than hosting its own Setup button

### Fixed
- A batch of course pages that all give the same video no longer downloads it over and over
- **Detect Videos** opens without an error and passes the page address, title and any separate audio to the queue
- Detect Videos finds DASH streams, direct video files and embedded players, lists each video once and leaves out audio-only streams
- Detect Videos no longer changes addresses containing `/en/` or `/projects` on sites other than Skillshare
- Closing the Detect Videos window closes its browser
- A video is no longer skipped because a different one with the same filename exists. It gets a number instead
- **Logins are only sent to the site they belong to**. Cookies for every site could be sent to Vimeo
- Browser cookies can be read again. yt-dlp was given an empty cookies file, which it rejects
- The Windows login profile is read by opening it in its own browser, because current Chrome doesn't let other programs decrypt its cookies
- Temporary cookie files are kept in a private folder and deleted after each download
- When a download needs a login and none was used, the error says why
- **The queue downloads one video at a time**. Two or more could start together
- At most three URLs are analysed at once, so large batch files no longer start them all together
- Cancel stops ffmpeg and other child processes, and works while a URL is being analysed
- Removing the active download starts the next one
- Packaged apps no longer open a second copy of themselves when looking for cookies
- Packaged macOS app: settings and log are saved to `~/Library`, Homebrew tools are found when opened from Finder and the bundled yt-dlp gets a clean environment
- Profile setup on macOS says to quit the browser, since closing the window left it waiting forever
- Missing segments no longer leave a silent hole in a "successful" download
- The 1080p cap now applies to direct streams
- Unlisted Vimeo embeds keep their `h=` hash and use the source page as referer
- Downloads starting in the same second no longer share a filename
- Temporary files go in `.downloading` again when the output folder is an absolute path
- Speed and ETA are shown for HLS downloads and progress no longer restarts for the audio
- Errors show the reason given by yt-dlp
- Chrome profile detection marker (`.profile-ready`) now always written even if the browser closes with an exception, preventing repeated setup prompts
- Cookie domain matching fixed for `.domain.com` style entries (e.g. `.patreon.com` now correctly matches `www.patreon.com`)
- yt-dlp no longer receives `--cookies-from-browser chrome` when browser cookie extraction failed (was causing auth errors on subsequent downloads)
- `--disable-dev-shm-usage` flag removed (Linux-only, caused errors on Windows/Edge)
- Playwright now uses `executable_path` instead of `channel` to reliably open Chrome rather than Edge

### Dependencies
- Added `playwright-stealth >= 2.0.0`
- Added `cryptography >= 41.0.0` (AES-256-GCM cookie decryption for detection profile)
