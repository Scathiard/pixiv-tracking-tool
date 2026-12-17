# Pixiv Tracking Tool

[简体中文](README.md)

A local-first third-party Pixiv archiving and viewing tool for Windows. It automatically tracks artists you follow, saves complete works to your local drive, and provides a responsive local gallery and reader on both desktop and mobile browsers.

## Features

- **Artist Tracking & Custom Ordering**: Search local archives and look up remote Pixiv artists (by user ID, name, or profile URL) from a unified search bar, with scheduled incremental checks, manual refreshes, per-artist pause/resume, multiple sort modes, and cross-device drag-and-drop custom ordering.
- **Complete Archiving & Deletion Preservation**: Downloads full-resolution illustrations, multi-page manga, and ugoira (preserving original frame archives and per-frame timings alongside playable previews). Records metadata/image revisions and never deletes locally archived files if an artist later removes or hides a work on Pixiv.
- **Local Gallery & Multi-Dimensional Filtering**: Browse via infinite scroll (with a right-edge page jump rail when totals exceed 60 works) or pagination, filter by artist, work type, date range, tags (supporting `Match Any` and `Match All` modes), star rating, age rating, keywords, or hidden status, pin custom scopes or hide/restore built-in sidebar scopes, and load saved captions, tags, and translations quickly.
- **Detail & Stream Readers**: The detail reader displays images at natural aspect ratios with double-click/pinch zoom, prev/next navigation, compact vertical star rating, multi-page/ugoira progress scrubbing, and dual-track return navigation; a dedicated stream reader provides vertical continuous reading and shuffled playback across filtered scopes; both support configurable thumbnail underlays over slow links and left/right-hand layouts.
- **Bookmark Sync Isolated from Local Cleanup**: Bookmark toggles sync directly with your Pixiv account with three-state confirmation, whereas star ratings, hiding works, or deleting files affect only local storage and never modify your Pixiv bookmarks or follows.
- **Windows Tray, Issues Workbench & Mobile Access**: Runs as a single-instance background tray app (starting quietly without popping open a browser tab) with optional Windows autostart, quiet shutdown, and port `1919` listening by default; includes a dedicated Issues workbench for missing files, incomplete unavailable works, and local artist notes; supports LAN/Tailscale mobile browsing or adding to the home screen as a standalone Web App, plus native folder selection, storage relocation, and integrity verification.

## Quick Start

1. Download the standalone executable `PixivTracker_vX.Y.Z.exe` from [Releases](https://github.com/Scathiard/pixiv-tracking-tool/releases/latest) into a dedicated folder (e.g., `D:\PixivTracker\`).
2. Double-click the executable to start the tray icon quietly in the background (first-time setup guides you through Pixiv OAuth login).
3. Click the tray icon or open `http://localhost:1919` on your PC, or visit `http://[Your-PC-IP]:1919` from a phone/tablet on the same LAN or Tailscale network (and optionally add it to the home screen).
4. When upgrading, you can check and apply updates directly in-app under Settings → Daily Operation, or right-click the tray icon to exit cleanly before manually replacing and launching the new executable.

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
