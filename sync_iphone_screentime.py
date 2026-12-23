#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "cyclopts>=5.1,<6",
#     "httpx>=0.27",
#     "pydantic>=2,<3",
#     "structlog-config",
#     "whenever>=0.11,<0.12",
# ]
# ///

"Sync iPhone Screen Time JSONL files from iCloud Drive into ActivityWatch within awake AFK gaps"

import json
from pathlib import Path
from urllib.parse import urlparse

from cyclopts import App
import httpx
from pydantic import BaseModel, Field
import structlog_config
from whenever import Date, Instant, SYSTEM_TZ, ZonedDateTime


DEFAULT_API_BASE = "http://127.0.0.1:5600/api/0"

DEFAULT_SCREENTIME_DIR = Path(
    "~/Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents/ScreenTime"
).expanduser()

DEFAULT_PHONE_HOSTNAME = "iphone"

# prefix required by aw-webui buckets.ts to recognize iOS Screen Time mobile buckets
DEFAULT_APP_BUCKET_ID = "aw-import-screentime_ios_iphone"

# web.tab.current bucket paired with the phone hostname for aw-webui browser stats
DEFAULT_WEB_BUCKET_ID = "aw-watcher-web-ios_iphone"

DEFAULT_AWAKE_START_HOUR = 4

DEFAULT_AWAKE_END_HOUR = 22

# lookback padding catches not-afk events that started before the awake window
AFK_LOOKBACK_HOURS = 12

# keyboard extensions, ad sdks, and local oauth callbacks logged as websites by ios screen time
IGNORED_WEB_DOMAINS = frozenset(
    {
        "superwhisper.com",
        "grammarly.com",
        "imasdk.googleapis.com",
        "github.localhost",
    }
)

# wildcard domain suffixes for embedded in-app webviews
IGNORED_WEB_SUFFIXES = (
    ".metaaivm.com",
    ".devvit.net",
)

# transient ios system sheets and prompts not representing user app usage
IGNORED_APP_NAMES = frozenset(
    {
        "EyeReliefUI",
        "User Authentication",
        "AuthenticationServicesUI",
        "ServicesPaymentAngel",
        "BusinessActionSheet",
        "ScreenTimeUnlock",
    }
)

# normalize raw ios process and bundle names to readable app labels
APP_NAME_RENAMES: dict[str, str] = {
    "InCallService": "Phone",
    "com.slickdeals.mobile": "Slickdeals",
}

ANSI_GREEN = "\033[32m"

ANSI_YELLOW = "\033[33m"

ANSI_CYAN = "\033[36m"

ANSI_RESET = "\033[0m"

log = structlog_config.configure_logger()

app = App(help="Sync iPhone Screen Time JSONL exports into ActivityWatch within awake AFK gaps.")


class ScreenTimeRow(BaseModel):
    "One JSONL record produced by the iOS ScreenTimeLogger shortcut"

    date: str
    app: str = ""
    website: str = ""
    description: str = ""
    minutes: float = Field(ge=0)


class Interval(BaseModel):
    "Half-open UTC epoch interval in seconds"

    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


class AwEventPayload(BaseModel):
    "ActivityWatch event payload formatted for POST /buckets/{id}/events"

    timestamp: str
    duration: float
    data: dict[str, str]


class DayPlan(BaseModel):
    "Planned ActivityWatch events and fit metrics for one calendar day"

    date: str
    awake_minutes: float
    mac_active_minutes: float
    free_afk_minutes: float
    phone_app_minutes: float
    phone_web_minutes: float
    app_overflow_minutes: float
    web_overflow_minutes: float
    app_events: list[AwEventPayload]
    web_events: list[AwEventPayload]


def parse_iso_epoch(ts: str) -> float:
    "Parse an ActivityWatch ISO-8601 timestamp into UTC epoch seconds"

    return Instant.parse_iso(ts).timestamp()


def epoch_to_iso(epoch_sec: float) -> str:
    "Format UTC epoch seconds as an ISO-8601 UTC timestamp for ActivityWatch"

    return Instant.from_timestamp(epoch_sec).format_iso()


def build_awake_window(date_str: str, start_hour: int, end_hour: int) -> Interval:
    "Return the local awake interval [start_hour, end_hour) as UTC epoch seconds"

    day = Date.parse_iso(date_str)
    start_dt = ZonedDateTime(day.year, day.month, day.day, start_hour, 0, 0, tz=SYSTEM_TZ)
    end_dt = ZonedDateTime(day.year, day.month, day.day, end_hour, 0, 0, tz=SYSTEM_TZ)
    return Interval(
        start=start_dt.to_instant().timestamp(),
        end=end_dt.to_instant().timestamp(),
    )


def build_full_day_window(date_str: str) -> Interval:
    "Return the full local calendar day [00:00, next 00:00) as UTC epoch seconds"

    day = Date.parse_iso(date_str)
    next_day = day.add(days=1)
    start_dt = ZonedDateTime(day.year, day.month, day.day, 0, 0, 0, tz=SYSTEM_TZ)
    end_dt = ZonedDateTime(next_day.year, next_day.month, next_day.day, 0, 0, 0, tz=SYSTEM_TZ)
    return Interval(
        start=start_dt.to_instant().timestamp(),
        end=end_dt.to_instant().timestamp(),
    )


def merge_intervals(intervals: list[Interval]) -> list[Interval]:
    "Merge overlapping or adjacent intervals sorted by start time"

    non_empty = sorted((iv for iv in intervals if iv.duration > 0), key=lambda iv: iv.start)
    if not non_empty:
        return []

    merged = [non_empty[0].model_copy()]
    for iv in non_empty[1:]:
        if iv.start <= merged[-1].end:
            merged[-1] = Interval(start=merged[-1].start, end=max(merged[-1].end, iv.end))
            continue
        merged.append(iv.model_copy())

    return merged


def compute_free_gaps(window: Interval, busy: list[Interval]) -> list[Interval]:
    "Return the complement of busy intervals clipped inside window"

    clipped = [
        Interval(start=max(iv.start, window.start), end=min(iv.end, window.end))
        for iv in busy
        if iv.end > window.start and iv.start < window.end
    ]
    merged_busy = merge_intervals(clipped)
    gaps: list[Interval] = []
    cursor = window.start

    for iv in merged_busy:
        if iv.start > cursor:
            gaps.append(Interval(start=cursor, end=iv.start))
        cursor = max(cursor, iv.end)

    if cursor < window.end:
        gaps.append(Interval(start=cursor, end=window.end))

    return gaps


def pack_items_into_gaps(
    items: list[tuple[float, dict[str, str]]],
    free_gaps: list[Interval],
    awake_window: Interval,
) -> tuple[list[AwEventPayload], float]:
    "Pack durations sequentially into free AFK gaps without ever leaving awake_window"

    events: list[AwEventPayload] = []
    gap_idx = 0
    gap_cursor = free_gaps[0].start if free_gaps else awake_window.start
    overflow_cursor = awake_window.start
    overflow_seconds = 0.0

    for duration_sec, data in items:
        remaining = duration_sec
        if remaining <= 0:
            continue

        # fill available AFK gaps first so ActivityWatch multidevice has zero overlap
        while remaining > 0.001 and gap_idx < len(free_gaps):
            gap = free_gaps[gap_idx]
            if gap_cursor < gap.start:
                gap_cursor = gap.start
            avail = gap.end - gap_cursor
            if avail <= 0.001:
                gap_idx += 1
                if gap_idx < len(free_gaps):
                    gap_cursor = free_gaps[gap_idx].start
                continue

            take = min(remaining, avail)
            events.append(
                AwEventPayload(
                    timestamp=epoch_to_iso(gap_cursor),
                    duration=round(take, 3),
                    data=dict(data),
                )
            )
            gap_cursor += take
            remaining -= take
            if gap.end - gap_cursor <= 0.001:
                gap_idx += 1
                if gap_idx < len(free_gaps):
                    gap_cursor = free_gaps[gap_idx].start

        # if AFK gaps are exhausted, keep overflow inside awake_window so sleep hours stay empty
        if remaining > 0.001:
            overflow_seconds += remaining
            take = min(remaining, max(0.0, awake_window.end - overflow_cursor))
            if take > 0.001:
                events.append(
                    AwEventPayload(
                        timestamp=epoch_to_iso(overflow_cursor),
                        duration=round(take, 3),
                        data=dict(data),
                    )
                )
                overflow_cursor += take

    return events, overflow_seconds / 60.0


def load_day_rows(path: Path) -> list[ScreenTimeRow]:
    "Parse all JSONL rows from a single ScreenTime daily file"

    rows: list[ScreenTimeRow] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        rows.append(ScreenTimeRow.model_validate(json.loads(stripped)))

    return rows


def extract_domain(url: str) -> str:
    "Extract a clean hostname label for website event titles"

    parsed = urlparse(url)
    return (parsed.netloc or url).lower()


def normalize_app_name(raw_name: str) -> str | None:
    "Normalize an iOS app name or return None if it should be dropped"

    # strip invisible directional control characters such as U+200E
    cleaned = "".join(ch for ch in raw_name if ch.isprintable() and ch not in "\u200e\u200f\u200b").strip()
    if not cleaned or cleaned in IGNORED_APP_NAMES:
        return None
    return APP_NAME_RENAMES.get(cleaned, cleaned)


def is_ignored_website(url: str) -> bool:
    "Return True when a Screen Time website URL is keyboard, ad-sdk, or embedded-webview noise"

    domain = extract_domain(url)
    if domain in IGNORED_WEB_DOMAINS:
        return True
    return any(domain.endswith(suffix) for suffix in IGNORED_WEB_SUFFIXES)


def discover_desktop_afk_bucket(client: httpx.Client, api_base: str) -> str:
    "Find the primary local desktop aw-watcher-afk bucket from the live server"

    info = client.get(f"{api_base}/info").raise_for_status().json()
    hostname = info["hostname"]
    buckets = client.get(f"{api_base}/buckets/").raise_for_status().json()
    expected = f"aw-watcher-afk_{hostname}"
    if expected in buckets:
        return expected

    for bucket_id, meta in buckets.items():
        if meta.get("type") == "afkstatus" and meta.get("hostname") == hostname:
            return bucket_id

    raise RuntimeError(f"No afkstatus bucket found for host {hostname}")


def fetch_not_afk_intervals(
    client: httpx.Client,
    api_base: str,
    afk_bucket_id: str,
    window: Interval,
) -> list[Interval]:
    "Fetch desktop not-afk intervals overlapping window"

    query_start = epoch_to_iso(window.start - AFK_LOOKBACK_HOURS * 3_600)
    query_end = epoch_to_iso(window.end)
    resp = client.get(
        f"{api_base}/buckets/{afk_bucket_id}/events",
        params={"start": query_start, "end": query_end},
    )
    resp.raise_for_status()
    intervals: list[Interval] = []

    for event in resp.json():
        if event.get("data", {}).get("status") != "not-afk":
            continue
        start_sec = parse_iso_epoch(event["timestamp"])
        dur_sec = float(event["duration"])
        if dur_sec > 0:
            intervals.append(Interval(start=start_sec, end=start_sec + dur_sec))

    return intervals


def ensure_bucket(
    client: httpx.Client,
    api_base: str,
    bucket_id: str,
    bucket_type: str,
    hostname: str,
) -> None:
    "Create an ActivityWatch bucket if it does not already exist"

    resp = client.post(
        f"{api_base}/buckets/{bucket_id}",
        json={
            "client": "aw-import-screentime",
            "type": bucket_type,
            "hostname": hostname,
        },
    )
    if resp.status_code not in (200, 201, 304):
        resp.raise_for_status()


def replace_day_events(
    client: httpx.Client,
    api_base: str,
    bucket_id: str,
    date_str: str,
    events: list[AwEventPayload],
) -> tuple[int, int]:
    "Delete existing events inside date_str and insert replacement events idempotently"

    day_window = build_full_day_window(date_str)
    existing_resp = client.get(
        f"{api_base}/buckets/{bucket_id}/events",
        params={
            "start": epoch_to_iso(day_window.start),
            "end": epoch_to_iso(day_window.end),
        },
    )
    existing_resp.raise_for_status()

    deleted = 0
    for event in existing_resp.json():
        ev_start = parse_iso_epoch(event["timestamp"])
        if day_window.start <= ev_start < day_window.end:
            del_resp = client.delete(f"{api_base}/buckets/{bucket_id}/events/{event['id']}")
            del_resp.raise_for_status()
            deleted += 1

    if events:
        payload = [ev.model_dump() for ev in events]
        ins_resp = client.post(f"{api_base}/buckets/{bucket_id}/events", json=payload)
        ins_resp.raise_for_status()

    return deleted, len(events)


def plan_day(
    client: httpx.Client,
    api_base: str,
    afk_bucket_id: str,
    file_path: Path,
    awake_start_hour: int,
    awake_end_hour: int,
) -> DayPlan:
    "Build the ActivityWatch app and web event plan for one daily ScreenTime JSONL file"

    rows = load_day_rows(file_path)
    date_str = rows[0].date if rows else file_path.name.split(".")[0]
    awake_window = build_awake_window(date_str, awake_start_hour, awake_end_hour)
    not_afk = fetch_not_afk_intervals(client, api_base, afk_bucket_id, awake_window)
    free_gaps = compute_free_gaps(awake_window, not_afk)

    free_minutes = sum(g.duration for g in free_gaps) / 60.0
    awake_minutes = awake_window.duration / 60.0
    mac_active_minutes = awake_minutes - free_minutes

    # aw-webui requires both app and title keys on aw-import-screentime* buckets
    app_items: list[tuple[float, dict[str, str]]] = []
    phone_app_minutes = 0.0
    for row in rows:
        if not row.app or row.minutes <= 0:
            continue
        app_name = normalize_app_name(row.app)
        if not app_name:
            continue
        phone_app_minutes += row.minutes
        app_items.append(
            (
                row.minutes * 60.0,
                {"app": app_name, "title": app_name, "source": "iphone-screentime"},
            )
        )

    web_items: list[tuple[float, dict[str, str]]] = []
    phone_web_minutes = 0.0
    for row in rows:
        if not row.website or row.minutes <= 0 or is_ignored_website(row.website):
            continue
        domain = extract_domain(row.website)
        phone_web_minutes += row.minutes
        web_items.append(
            (
                row.minutes * 60.0,
                {
                    "url": row.website,
                    "title": domain,
                    "source": "iphone-screentime",
                },
            )
        )

    app_events, app_overflow = pack_items_into_gaps(app_items, free_gaps, awake_window)
    web_events, web_overflow = pack_items_into_gaps(web_items, free_gaps, awake_window)

    return DayPlan(
        date=date_str,
        awake_minutes=round(awake_minutes, 1),
        mac_active_minutes=round(mac_active_minutes, 1),
        free_afk_minutes=round(free_minutes, 1),
        phone_app_minutes=round(phone_app_minutes, 2),
        phone_web_minutes=round(phone_web_minutes, 2),
        app_overflow_minutes=round(app_overflow, 2),
        web_overflow_minutes=round(web_overflow, 2),
        app_events=app_events,
        web_events=web_events,
    )


def find_screentime_files(screentime_dir: Path, days: int | None) -> list[Path]:
    "Return sorted ScreenTime JSONL files, optionally limited to the most recent N days"

    files = sorted(
        p
        for p in screentime_dir.iterdir()
        if p.is_file() and (p.name.endswith(".jsonl") or p.name.endswith(".jsonl.txt"))
    )
    if days is not None:
        return files[-days:]
    return files


def print_plan_summary(plans: list[DayPlan], mode_label: str) -> None:
    "Print a concise per-day and aggregate summary table to stdout"

    print(f"{ANSI_CYAN}iPhone Screen Time -> ActivityWatch ({mode_label}){ANSI_RESET}")
    print(f"{'Date':<12} {'MacAct':>7} {'FreeAFK':>8} {'AppMin':>7} {'AppEv':>6} {'WebMin':>7} {'WebEv':>6} {'Ovflw':>6}")
    for plan in plans:
        ovf = plan.app_overflow_minutes + plan.web_overflow_minutes
        color = ANSI_YELLOW if ovf > 0 else ""
        reset = ANSI_RESET if ovf > 0 else ""
        print(
            f"{color}{plan.date:<12} {plan.mac_active_minutes:>6.1f}m {plan.free_afk_minutes:>7.1f}m "
            f"{plan.phone_app_minutes:>6.1f}m {len(plan.app_events):>6d} "
            f"{plan.phone_web_minutes:>6.1f}m {len(plan.web_events):>6d} {ovf:>5.1f}m{reset}"
        )

    total_app = sum(p.phone_app_minutes for p in plans)
    total_web = sum(p.phone_web_minutes for p in plans)
    total_app_ev = sum(len(p.app_events) for p in plans)
    total_web_ev = sum(len(p.web_events) for p in plans)
    total_ovf = sum(p.app_overflow_minutes + p.web_overflow_minutes for p in plans)
    print(
        f"{ANSI_GREEN}Total: {len(plans)} days | apps={total_app:.1f}m ({total_app_ev} events) | "
        f"web={total_web:.1f}m ({total_web_ev} events) | overflow={total_ovf:.1f}m{ANSI_RESET}"
    )


@app.command
def dry_run(
    screentime_dir: Path = DEFAULT_SCREENTIME_DIR,
    api_base: str = DEFAULT_API_BASE,
    awake_start_hour: int = DEFAULT_AWAKE_START_HOUR,
    awake_end_hour: int = DEFAULT_AWAKE_END_HOUR,
    days: int | None = None,
) -> None:
    "Preview AFK-gap event placement without writing anything to ActivityWatch"

    assert 0 <= awake_start_hour < awake_end_hour <= 24, "Invalid awake window hours"
    files = find_screentime_files(screentime_dir, days)
    log.info("planning iphone screentime sync", file_count=len(files), screentime_dir=screentime_dir)

    with httpx.Client(timeout=15.0) as client:
        afk_bucket_id = discover_desktop_afk_bucket(client, api_base)
        plans = [
            plan_day(client, api_base, afk_bucket_id, f, awake_start_hour, awake_end_hour)
            for f in files
        ]

    print_plan_summary(plans, f"dry-run, {awake_start_hour:02d}:00-{awake_end_hour:02d}:00 AFK gaps")


@app.command
def sync(
    screentime_dir: Path = DEFAULT_SCREENTIME_DIR,
    api_base: str = DEFAULT_API_BASE,
    phone_hostname: str = DEFAULT_PHONE_HOSTNAME,
    app_bucket_id: str = DEFAULT_APP_BUCKET_ID,
    web_bucket_id: str = DEFAULT_WEB_BUCKET_ID,
    awake_start_hour: int = DEFAULT_AWAKE_START_HOUR,
    awake_end_hour: int = DEFAULT_AWAKE_END_HOUR,
    days: int | None = None,
) -> None:
    "Idempotently sync iPhone Screen Time JSONL files into ActivityWatch buckets"

    assert 0 <= awake_start_hour < awake_end_hour <= 24, "Invalid awake window hours"
    files = find_screentime_files(screentime_dir, days)
    log.info("syncing iphone screentime", file_count=len(files), app_bucket_id=app_bucket_id)

    with httpx.Client(timeout=15.0) as client:
        afk_bucket_id = discover_desktop_afk_bucket(client, api_base)
        ensure_bucket(client, api_base, app_bucket_id, "app", phone_hostname)
        ensure_bucket(client, api_base, web_bucket_id, "web.tab.current", phone_hostname)

        plans: list[DayPlan] = []
        total_deleted = 0
        total_inserted = 0

        for f in files:
            plan = plan_day(client, api_base, afk_bucket_id, f, awake_start_hour, awake_end_hour)
            plans.append(plan)

            del_a, ins_a = replace_day_events(client, api_base, app_bucket_id, plan.date, plan.app_events)
            del_w, ins_w = replace_day_events(client, api_base, web_bucket_id, plan.date, plan.web_events)
            total_deleted += del_a + del_w
            total_inserted += ins_a + ins_w
            log.info(
                "synced screentime day",
                date=plan.date,
                app_events=ins_a,
                web_events=ins_w,
                replaced=del_a + del_w,
            )

    print_plan_summary(plans, f"synced to {phone_hostname}, {awake_start_hour:02d}:00-{awake_end_hour:02d}:00")
    print(f"{ANSI_GREEN}ActivityWatch writes complete: replaced={total_deleted}, inserted={total_inserted}{ANSI_RESET}")


if __name__ == "__main__":
    app()
