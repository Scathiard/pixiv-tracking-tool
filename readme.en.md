# Pixiv Tracking Tool

[简体中文](README.md)

A local-first third-party Pixiv archiving and viewing tool for Windows. It automatically tracks artists you follow, saves complete works to your local drive, and provides a responsive local gallery and reader on both desktop and mobile browsers.

## Features

- **Artist Tracking & Incremental Checks**: Follow artists by Pixiv ID, name, or profile URL, with scheduled background checks, manual refreshes, per-artist pause/resume, and single-work import.
- **Complete Archiving & Deletion Preservation**: Downloads full-resolution illustrations, multi-page manga, and ugoira (preserving original frame archives and per-frame timings alongside playable previews). Records metadata/image revisions and never deletes locally archived files if an artist later removes or hides a work on Pixiv.
- **Local Gallery & Multi-Dimensional Filtering**: Browse via infinite scroll or pagination, filter by artist, work type, date range, tags, age rating, keywords, or hidden status, and read saved captions locally.
- **Detail & Stream Readers**: The detail reader displays images at natural aspect ratios with double-click/pinch zoom and prev/next navigation; a dedicated stream reader provides vertical continuous reading and shuffled playback across filtered scopes.
- **Bookmark Sync Isolated from Local Cleanup**: Bookmark toggles sync directly with your Pixiv account, whereas hiding works or deleting files affects only local storage and never modifies your Pixiv bookmarks or follows.
- **Windows Tray & LAN / Mobile Access**: Runs as a single-instance background tray app listening on port `1919` by default, accessible from mobile browsers over LAN or Tailscale, with built-in storage relocation and file integrity verification.

## Quick Start

1. Download the standalone executable `PixivTracker_vX.Y.Z.exe` from [Releases](https://github.com/Scathiard/pixiv-tracking-tool/releases/latest) into a dedicated folder (e.g., `D:\PixivTracker\`).
2. Double-click the executable to start the tray icon and complete Pixiv OAuth login in the opened browser window.
3. Open `http://localhost:1919` on your PC, or `http://[Your-PC-IP]:1919` from a phone on the same LAN or Tailscale network.
4. When upgrading, right-click the tray icon to exit cleanly before replacing and launching the new executable.

## Data Layout

All user data and settings are stored beside the executable by default (or at the path migrated in Settings):

```text
DATA_ROOT/
├── data/              Local database and account login credentials
├── images/            Archived originals, ugoira bundles, and previews per artist
└── .env               Runtime configuration (listening port, check interval, etc.)
```

## Requirements & Notes

- Windows 10 or later (64-bit).
- Network access to Pixiv is required for login and fetching new works; once archived, all saved works remain browsable offline.

## License

This project is released into the public domain under [The Unlicense](LICENSE).
