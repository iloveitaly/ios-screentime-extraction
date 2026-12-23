# iOS Screen Time Extraction for ActivityWatch

Export daily iPhone app and website usage using Apple Shortcuts (iOS 26's **Get App & Website Activity** action / `CalculateAppUsageIntent`) and sync the resulting JSONL files from iCloud Drive into [ActivityWatch](https://activitywatch.net/).

This avoids enabling macOS Screen Time **Share Across Devices** or granting Full Disk Access to read `~/Library/Biome` (if you want exact second-level focus intervals and don't mind enabling Screen Time sync on macOS, use [ActivityWatch/aw-import-screentime](https://github.com/ActivityWatch/aw-import-screentime) instead).

## Files

- `ScreenTimeLogger.shortcut` / `ScreenTimeLogger.xml`: Apple-signed daily shortcut (`AEA1`, signed with `shortcuts sign --mode anyone`) and its readable XML plist source. Exports yesterday's app and website totals.
- `ScreenTimeBackfill-28d.shortcut` / `ScreenTimeBackfill-28d.xml`: Apple-signed one-time shortcut and XML source. Loops 28 days back and writes all prior days in ~10 seconds.
- `sync_iphone_screentime.py`: Standalone PEP 723 Python 3.13 script (run via `uv run --script`, no manual venv) that imports the daily JSONL files into ActivityWatch.
- `build_shortcuts.py`: Optional script to regenerate and re-sign the `.shortcut` and `.xml` files from Python on macOS.

## 1. Install the iPhone Shortcuts

1. On your iPhone, go to **Settings → Apps → Shortcuts** and turn on **Private Sharing**.
2. Download `ScreenTimeLogger.shortcut` and `ScreenTimeBackfill-28d.shortcut` from this repo (or open them in Safari → **Download** → **Files → Downloads** → **Add Shortcut**). On a Mac, double-click the `.shortcut` file and let it sync over iCloud.
3. *(Optional)* If you have Screen Time **Share Across Devices** turned on for an iPad or Mac, open each shortcut in Edit mode and set the `Device` parameter on **Get App & Website Activity** to your iPhone (unset defaults to All Devices).
4. Run **ScreenTimeBackfill-28d** once to populate the last 28 days.

Apple keeps **Automations** separate from `.shortcut` files so imported shortcuts cannot silently schedule themselves. To run the daily export automatically:

1. Open **Shortcuts → Automation** and tap **+**.
2. Choose **Time of Day**, pick a time (for example, 6:00 AM), set Repeat to **Daily**, and select **Run Immediately**.
3. Tap **Next** and choose **ScreenTimeLogger**.

## Output Format

Both shortcuts write one compact JSONL file per day to **Files → iCloud Drive → Shortcuts → ScreenTime** (`~/Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents/ScreenTime/` on macOS). Because Shortcuts' **Save File** action appends `.txt` to plain-text files saved as `.jsonl`, filenames look like `YYYY-MM-DD.jsonl.txt`:

```json
{"date":"2026-12-21","app":"Messages","website":"","description":"Messages (14m)","minutes":14.88}
{"date":"2026-12-21","app":"Podcasts","website":"","description":"Podcasts (32m)","minutes":32.01}
{"date":"2026-12-21","app":"","website":"http://activitywatch.net","description":"activitywatch.net (2m)","minutes":2.63}
```

## 2. Sync into ActivityWatch

Recent ActivityWatch (`aw-tauri` / `aw-webui` `v0.14.5`) natively supports iOS Screen Time buckets and multi-device overlap with no forks or UI patches needed:

- **App bucket:** `aw-import-screentime_ios_iphone` (`type: "app"`, `hostname: "iphone"`). The `aw-import-screentime` prefix tells `aw-webui` it is an iOS mobile import so no AFK bucket is required. Every event's `data` must include **both** `"app"` and `"title"` (`{"app": "Messages", "title": "Messages", "source": "iphone-screentime"}`), because `aw-webui` calls `merge_events_by_keys(events, ["app", "title"])` on `aw-import-screentime*` buckets and silently drops events missing `"title"`.
- **Website bucket:** `aw-watcher-web-ios_iphone` (`type: "web.tab.current"`, `hostname: "iphone"`, `data: {"url", "title", "source": "iphone-screentime"}`). `aw-webui` automatically pairs `web.tab.current` buckets on the same hostname and runs `split_url_events()` without intersecting Safari foreground events or double-counting against app totals.
- **Views:** Phone-only activity appears at `http://127.0.0.1:5600/#/activity/iphone`, and combined desktop + phone activity appears at `http://127.0.0.1:5600/#/activity/@all`. ActivityWatch merges devices via `union_no_overlap`, prioritizes desktops over mobile imports, and reports credited vs. overlapped duration per device.

### How `sync_iphone_screentime.py` Works

Because Shortcuts only exports daily totals, placing synthetic events blindly (for example, starting at midnight) puts phone usage during sleep hours or collides with active computer use. `sync_iphone_screentime.py` handles the import in four steps:

1. **Awake window (`04:00–22:00` by default):** Configurable with `--awake-start-hour` and `--awake-end-hour` so phone time never lands overnight.
2. **AFK-gap packing:** Queries your Mac's `aw-watcher-afk_<hostname>` bucket, computes the complement of desktop `not-afk` intervals inside the awake window, and packs the day's phone app events (and web events independently) into those free gaps—splitting across gaps when needed so phone usage does not overlap active Mac time.
3. **Noise filtering and normalization:** Drops known keyboard extensions (`superwhisper.com`, `grammarly.com`), ad/WebView domains (`imasdk.googleapis.com`, `*.metaaivm.com`, `*.devvit.net`, `github.localhost`), invisible directional characters (`U+200E`), and transient system UI overlays (`EyeReliefUI`, `User Authentication`, `AuthenticationServicesUI`, `ServicesPaymentAngel`, `BusinessActionSheet`, `ScreenTimeUnlock`), and maps `InCallService` to `Phone` and `com.slickdeals.mobile` to `Slickdeals`.
4. **Idempotent per-day replace:** Deletes existing events for each calendar day before inserting replacements, so re-running never creates duplicates.

### Usage

Preview AFK-gap placement, Mac active time, app/web totals, and any overflow without modifying ActivityWatch:

```bash
uv run --script sync_iphone_screentime.py dry-run
```

Sync all available files into ActivityWatch:

```bash
uv run --script sync_iphone_screentime.py sync
```

For a daily `launchd` or `cron` job, pass `--days 7` so late-syncing iCloud files get picked up and re-packed cleanly:

```bash
uv run --script sync_iphone_screentime.py sync --days 7
```

Useful options: `--screentime-dir`, `--api-base`, `--phone-hostname`, `--app-bucket-id`, `--web-bucket-id`, `--awake-start-hour`, `--awake-end-hour`, and `--days`. Run `uv run --script sync_iphone_screentime.py --help` for full CLI flags.

## Known iOS Quirks

- **No hourly or session timestamps:** `AppUsageResultEntity` only exposes `App`, `Website`, `Duration`, and `Description`. Querying `inBetween` with sub-day ranges (such as 1-hour windows) returned zero items in testing; only full-day `00:00:00`–`23:59:59` ranges return data.
- **Third-party keyboards and SDKs appear as websites:** iOS attributes keyboard extensions (such as `superwhisper.com` and `grammarly.com`), ad SDKs (`imasdk.googleapis.com`), and embedded WebViews (`*.metaaivm.com`, `*.devvit.net`) to website usage, and prefixes every website URL with `http://`. `sync_iphone_screentime.py` filters these out via `IGNORED_WEB_DOMAINS` and `IGNORED_WEB_SUFFIXES`.
- **System UI overlays and raw bundle IDs appear as apps:** Phone calls appear as `InCallService` (renamed to `Phone`), uninstalled apps fall back to bundle IDs, and transient system overlays (`EyeReliefUI`, `User Authentication`, `AuthenticationServicesUI`, `ServicesPaymentAngel`, `BusinessActionSheet`, `ScreenTimeUnlock`) plus invisible Unicode characters (`U+200E`) leak in. `sync_iphone_screentime.py` strips and normalizes these via `IGNORED_APP_NAMES` and `APP_NAME_RENAMES`.
- **Nested loops in Shortcuts XML:** A `Repeat with each` inside a `Repeat 28 times` names the inner loop variable `Repeat Item 2`, not `Repeat Item`.

## Rebuilding the Shortcuts (macOS)

```bash
python3 build_shortcuts.py
```

This writes `.xml` and signed `.shortcut` files directly into the repo directory (intermediate `*-unsigned.shortcut` files are gitignored). Requires macOS with `plutil` and the `shortcuts` CLI.
