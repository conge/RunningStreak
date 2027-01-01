"""Reconcile running_page activities with the yearly runningRecords CSV.

Data comes from the running_page repo's generated activities feed. Only runs
whose source_id is not already recorded are considered. Existing CSV values
are never overwritten; likely manual duplicates and uncertain historical
streak values are reported for review. Temperature and weather are looked up
from the Open-Meteo historical archive for the hour each run started. Shoes
must be filled in by hand.

Usage:
    python3 sync_runs.py                 # update current year's CSV
    python3 sync_runs.py --dry-run       # preview without writing
    python3 sync_runs.py --csv runningRecords2027.csv
"""
import argparse
import csv
import json
import re
import shutil
import ssl
import sys
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent
DEFAULT_ACTIVITIES = REPO.parent / "running_page" / "src" / "static" / "activities.json"
LOCAL_SNAPSHOT = REPO / "activities.json"

HEADERS = [
    "streak#", "date", "startTime", "runningTime(min)", "Distance(mile)",
    "Shoes", "temperature(C)", "weather", "record_id", "source", "source_id",
]
METADATA_FIELDS = ["record_id", "source", "source_id"]

MILES_PER_METER = 0.000621371

# Green Lake, Seattle - where most runs start
WEATHER_LAT = 47.6804
WEATHER_LON = -122.3282
WEATHER_TZ = "America/Los_Angeles"

# WMO weather codes -> the vocabulary already used in the CSV files
WMO_MAP = {
    0: "Sunny", 1: "Sunny", 2: "Cloudy", 3: "Cloudy",
    45: "Foggy", 48: "Foggy",
    51: "Rainy", 53: "Rainy", 55: "Rainy", 56: "Rainy", 57: "Rainy",
    61: "Rainy", 63: "Rainy", 65: "Rainy", 66: "Rainy", 67: "Rainy",
    71: "Snowy", 73: "Snowy", 75: "Snowy", 77: "Snowy",
    80: "Rainy", 81: "Rainy", 82: "Rainy",
    85: "Snowy", 86: "Snowy",
    95: "Rainy", 96: "Rainy", 99: "Rainy",
}


def parse_moving_time(s: str) -> str:
    """'H:MM:SS[.frac]' -> total minutes, matching the CSV's formatting."""
    try:
        parts = [int(p) for p in str(s).split(".")[0].split(":")]
        while len(parts) < 3:
            parts.insert(0, 0)
        h, m, sec = parts
        total = h * 60 + m + sec / 60.0
        return str(int(total)) if total == int(total) else f"{total:.2f}"
    except (ValueError, IndexError):
        return ""


def fmt_temp(t: float) -> str:
    t = int(round(t))
    return f"{t:02d}" if t >= 0 else f"-{abs(t):02d}"


def _ssl_context() -> ssl.SSLContext:
    """macOS framework Python ships without usable root certs; use certifi."""
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return context
    context.load_verify_locations(cafile=certifi.where())
    return context


def fetch_weather(start_day: str, end_day: str) -> dict:
    """Fetch weather for YYYYMMDD dates: {(YYYYMMDD, hour): (temp, condition)}."""
    query = urllib.parse.urlencode({
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON,
        "start_date": datetime.strptime(start_day, "%Y%m%d").strftime("%Y-%m-%d"),
        "end_date": datetime.strptime(end_day, "%Y%m%d").strftime("%Y-%m-%d"),
        "hourly": "temperature_2m,weather_code",
        "temperature_unit": "celsius", "timezone": WEATHER_TZ,
    })
    url = f"https://archive-api.open-meteo.com/v1/archive?{query}"
    with urllib.request.urlopen(url, timeout=60, context=_ssl_context()) as r:
        data = json.load(r)
    hourly = data["hourly"]
    out = {}
    for stamp, temp, code in zip(hourly["time"], hourly["temperature_2m"],
                                 hourly["weather_code"]):
        if temp is None:
            continue
        day, hour = stamp.split("T")
        out[(day.replace("-", ""), int(hour[:2]))] = (
            fmt_temp(temp), WMO_MAP.get(code, "Cloudy")
        )
    return out


def read_csv(path: Path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    return rows[0], rows[1:]


def write_csv(path: Path, header, rows):
    # newer CSV files carry a UTF-8 BOM so Excel keeps the Chinese-era encoding;
    # keep whatever the file already used to avoid rewriting every line.
    with open(path, "rb") as f:
        has_bom = f.read(3) == b"\xef\xbb\xbf"
    with open(path, "w", newline="", encoding="utf-8-sig" if has_bom else "utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def assign_manual_record_ids(header, rows) -> int:
    if header != HEADERS:
        sys.exit(
            "CSV metadata is not initialized. Run "
            "`python3 migrate_run_ids.py --apply` first."
        )

    indexes = {name: header.index(name) for name in METADATA_FIELDS}
    assigned = 0
    seen_ids = set()
    seen_source_ids = set()
    for row_number, row in enumerate(rows, start=2):
        if len(row) != len(header):
            sys.exit(f"invalid column count on CSV row {row_number}")
        values = {name: row[index].strip() for name, index in indexes.items()}
        if not any(values.values()):
            row[indexes["record_id"]] = f"manual:{uuid.uuid4()}"
            row[indexes["source"]] = "manual"
            assigned += 1
        elif not values["record_id"] or values["source"] not in {
            "running_page", "manual", "legacy"
        }:
            sys.exit(f"incomplete or invalid metadata on CSV row {row_number}")
        elif values["source"] == "running_page" and not values["source_id"]:
            sys.exit(f"running_page row lacks source_id on CSV row {row_number}")
        elif values["source"] != "running_page" and values["source_id"]:
            sys.exit(f"non-running_page row has source_id on CSV row {row_number}")

        record_id = row[indexes["record_id"]]
        if record_id in seen_ids:
            sys.exit(f"duplicate record_id on CSV row {row_number}: {record_id}")
        seen_ids.add(record_id)
        source_id = row[indexes["source_id"]]
        if source_id:
            if source_id in seen_source_ids:
                sys.exit(f"duplicate source_id on CSV row {row_number}: {source_id}")
            seen_source_ids.add(source_id)
    return assigned


@dataclass
class SyncPlan:
    additions: list[tuple[dict, str, int]]
    latest_date: str
    latest_streak: int
    already_present: int
    changed_upstream: list[tuple[str, list[str]]]
    likely_duplicates: list[tuple[str, list[int]]]
    missing_historical_days: list[str]
    invalid_activities: list[tuple[str, str]]


def source_id_locations() -> dict[str, tuple[Path, list[str]]]:
    locations = {}
    for path in sorted(REPO.glob("runningRecords*.csv")):
        header, rows = read_csv(path)
        if header != HEADERS:
            sys.exit(f"CSV metadata is not initialized: {path.name}")
        source_index = header.index("source")
        source_id_index = header.index("source_id")
        for row_number, row in enumerate(rows, start=2):
            if len(row) != len(header):
                sys.exit(f"invalid column count in {path.name} row {row_number}")
            source = row[source_index].strip()
            source_id = row[source_id_index].strip()
            if source == "running_page" and not source_id:
                sys.exit(
                    f"running_page row lacks source_id in "
                    f"{path.name} row {row_number}"
                )
            if source_id and source != "running_page":
                sys.exit(
                    f"non-running_page row has source_id in "
                    f"{path.name} row {row_number}"
                )
            if source_id in locations:
                previous_path, _ = locations[source_id]
                raise SystemExit(
                    f"duplicate source_id {source_id} in "
                    f"{previous_path.name} and {path.name}"
                )
            if source_id:
                locations[source_id] = (path.resolve(), row)
    return locations


def _activity_details(activity: dict) -> tuple[str, datetime, str, str]:
    source_id = str(activity.get("run_id", "")).strip()
    if not source_id:
        raise ValueError(f"activity is missing run_id: {activity}")
    try:
        started_at = datetime.fromisoformat(activity["start_date_local"])
        if started_at.tzinfo is not None:
            started_at = started_at.replace(tzinfo=None)
        duration = parse_moving_time(activity["moving_time"])
        meters = float(activity["distance"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid activity {source_id}: {exc}") from exc
    if not duration:
        raise ValueError(f"invalid moving_time for activity {source_id}")
    if meters < 0:
        raise ValueError(f"negative distance for activity {source_id}")
    distance = f"{meters * MILES_PER_METER:.2f}"
    return source_id, started_at, duration, distance


def _row_start(row: list[str]) -> datetime:
    try:
        day = datetime.strptime(row[1], "%Y%m%d")
        start = datetime.strptime(row[2].strip(), "%I:%M %p")
    except ValueError as exc:
        raise ValueError(f"invalid CSV date or startTime: {row[1]} {row[2]}") from exc
    return day.replace(hour=start.hour, minute=start.minute)


def _row_sort_key(row: list[str]) -> datetime:
    return _row_start(row)


def _likely_duplicate_rows(
    started_at: datetime, duration: str,
    header: list[str], rows: list[list[str]],
) -> list[int]:
    source_index = header.index("source")
    date_index = header.index("date")
    duration_index = header.index("runningTime(min)")
    allowed_dates = {started_at.strftime("%Y%m%d")}
    if started_at.hour < 6:
        previous_day = started_at.date() - timedelta(days=1)
        allowed_dates.add(previous_day.strftime("%Y%m%d"))

    similar = []
    for row_index, row in enumerate(rows):
        if row[source_index] == "running_page" or row[date_index] not in allowed_dates:
            continue
        existing_start = _row_start(row)
        activity_minute = started_at.replace(second=0, microsecond=0)
        if row[date_index] != started_at.strftime("%Y%m%d"):
            activity_minute -= timedelta(days=1)
        if abs((existing_start - activity_minute).total_seconds()) > 90:
            continue
        try:
            matches_duration = abs(float(row[duration_index]) - float(duration)) <= 2
        except ValueError:
            continue
        if matches_duration:
            similar.append(row_index)
    return similar


def _upstream_differences(row: list[str], activity: dict) -> list[str]:
    _, started_at, duration, distance = _activity_details(activity)
    differences = []
    try:
        existing_time = datetime.strptime(row[2].strip(), "%I:%M %p")
    except ValueError:
        differences.append("startTime")
    else:
        if (existing_time.hour, existing_time.minute) != (
            started_at.hour, started_at.minute
        ):
            differences.append("startTime")
    duration_tolerance = 0.02 if "." in row[3] else 0.5
    try:
        if abs(float(row[3]) - float(duration)) > duration_tolerance:
            differences.append("runningTime(min)")
        if abs(float(row[4]) - float(distance)) > 0.02:
            differences.append("Distance(mile)")
    except ValueError:
        if "runningTime(min)" not in differences:
            differences.append("runningTime(min)")
        if "Distance(mile)" not in differences:
            differences.append("Distance(mile)")
    return differences


def build_activity_row(
    activity: dict, day: str, streak: int, weather: dict
) -> list:
    source_id, started_at, duration, distance = _activity_details(activity)
    temp, condition = weather.get((day, started_at.hour), ("", ""))
    return [
        streak,
        day,
        started_at.strftime("%I:%M %p").lower(),
        duration,
        distance,
        "",
        temp,
        condition,
        f"running_page:{source_id}",
        "running_page",
        source_id,
    ]


def build_sync_plan(
    activities: list[dict],
    csv_path: Path,
    header: list[str],
    existing: list[list[str]],
    known_source_ids: dict[str, tuple[Path, list[str]]],
) -> SyncPlan:
    match = re.fullmatch(r"runningRecords(\d{4})(_reload)?", csv_path.stem)
    if not match:
        raise ValueError(f"CSV filename must include its year: {csv_path.name}")
    target_year = int(match[1])
    is_reload = bool(match[2])

    date_index = header.index("date")
    streak_index = header.index("streak#")
    rows_by_date = defaultdict(list)
    for row_number, row in enumerate(existing, start=2):
        if len(row) != len(header):
            raise ValueError(f"invalid column count in CSV row {row_number}")
        try:
            day = datetime.strptime(row[date_index], "%Y%m%d").date()
            streak = int(row[streak_index])
            _row_start(row)
        except ValueError as exc:
            raise ValueError(f"invalid date or streak in CSV row {row_number}") from exc
        rows_by_date[day.strftime("%Y%m%d")].append(streak)

    if rows_by_date:
        existing_dates = sorted(rows_by_date)
        latest_date = existing_dates[-1]
        latest_streaks = set(rows_by_date[latest_date])
        if len(latest_streaks) != 1:
            raise ValueError(f"inconsistent streak values on {latest_date}")
        latest_streak = next(iter(latest_streaks))
    else:
        prior_records = []
        for path in REPO.glob("runningRecords*.csv"):
            if path.resolve() == csv_path.resolve():
                continue
            prior_header, prior_rows = read_csv(path)
            prior_date_index = prior_header.index("date")
            prior_streak_index = prior_header.index("streak#")
            for row in prior_rows:
                prior_records.append((
                    row[prior_date_index],
                    int(row[prior_streak_index]),
                ))

        if is_reload or not prior_records:
            latest_date = f"{target_year - 1}1231"
            latest_streak = 0
        else:
            prior_dates = sorted({day for day, _ in prior_records})
            latest_date = prior_dates[-1]
            prior_streaks = {
                streak for day, streak in prior_records if day == latest_date
            }
            if len(prior_streaks) != 1:
                raise ValueError(f"inconsistent streak values on {latest_date}")
            latest_streak = next(iter(prior_streaks))
        existing_dates = [latest_date]

    for day, streaks in rows_by_date.items():
        if len(set(streaks)) != 1:
            raise ValueError(f"inconsistent streak values on {day}")

    target_path = csv_path.resolve()
    additions_without_streak = []
    changed_upstream = []
    likely_duplicates = []
    missing_historical_days = []
    invalid_activities = []
    already_present = 0
    seen_feed_ids = set()

    for activity in activities:
        source_id, started_at, duration, distance = _activity_details(activity)
        if source_id in seen_feed_ids:
            raise ValueError(f"duplicate run_id in activities feed: {source_id}")
        seen_feed_ids.add(source_id)

        if started_at.year != target_year:
            continue
        day = started_at.strftime("%Y%m%d")
        if day < existing_dates[0] or (is_reload and day > latest_date):
            continue

        existing_source = known_source_ids.get(source_id)
        if existing_source:
            existing_path, existing_row = existing_source
            if existing_path == target_path:
                differences = _upstream_differences(existing_row, activity)
                if differences:
                    changed_upstream.append((source_id, differences))
            already_present += 1
            continue

        if float(distance) <= 0:
            invalid_activities.append((source_id, "distance rounds to 0.00 miles"))
            continue

        similar_rows = _likely_duplicate_rows(
            started_at, duration, header, existing
        )
        if similar_rows:
            likely_duplicates.append((source_id, [index + 2 for index in similar_rows]))
            continue

        if day < latest_date and day not in rows_by_date:
            missing_historical_days.append(day)
            continue
        additions_without_streak.append((day, activity))

    streak_for_date = {
        day: streaks[0] for day, streaks in rows_by_date.items()
    }
    new_days = sorted({
        day for day, _ in additions_without_streak if day not in streak_for_date
    })
    previous_day = datetime.strptime(latest_date, "%Y%m%d").date()
    previous_streak = latest_streak
    for day in new_days:
        current_day = datetime.strptime(day, "%Y%m%d").date()
        if current_day == previous_day + timedelta(days=1):
            previous_streak += 1
        else:
            previous_streak = 1
        streak_for_date[day] = previous_streak
        previous_day = current_day

    additions = [
        (activity, day, streak_for_date[day])
        for day, activity in additions_without_streak
    ]
    return SyncPlan(
        additions=additions,
        latest_date=latest_date,
        latest_streak=latest_streak,
        already_present=already_present,
        changed_upstream=changed_upstream,
        likely_duplicates=likely_duplicates,
        missing_historical_days=missing_historical_days,
        invalid_activities=invalid_activities,
    )


def insert_new_rows(existing: list[list[str]], new_rows: list[list[str]]) -> list[list[str]]:
    merged = existing.copy()
    for row in sorted(new_rows, key=_row_sort_key, reverse=True):
        new_key = _row_sort_key(row)
        insertion_index = next(
            (index for index, old_row in enumerate(merged)
             if _row_sort_key(old_row) < new_key),
            len(merged),
        )
        merged.insert(insertion_index, row)
    return merged


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--activities", type=Path, default=DEFAULT_ACTIVITIES)
    ap.add_argument("--csv", type=Path,
                    default=REPO / f"runningRecords{datetime.now().year}.csv")
    ap.add_argument("--no-weather", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not args.activities.exists():
        sys.exit(f"activities file not found: {args.activities}")
    activities = json.loads(args.activities.read_text(encoding="utf-8"))

    if not args.csv.exists():
        sys.exit(f"CSV not found: {args.csv}")
    header, existing = read_csv(args.csv)
    manual_ids_assigned = assign_manual_record_ids(header, existing)
    if manual_ids_assigned:
        print(f"{manual_ids_assigned} manual row(s) need record IDs")

    try:
        plan = build_sync_plan(
            activities, args.csv, header, existing, source_id_locations()
        )
    except ValueError as exc:
        sys.exit(str(exc))
    print(
        f"{args.csv.name}: {len(existing)} rows, latest {plan.latest_date}, "
        f"streak {plan.latest_streak}"
    )
    print(f"already recorded upstream activities: {plan.already_present}")
    for source_id, differences in plan.changed_upstream[:10]:
        print(
            f"upstream changed for {source_id}: {', '.join(differences)} "
            "(CSV left untouched)"
        )
    if len(plan.changed_upstream) > 10:
        print(f"... {len(plan.changed_upstream) - 10} more upstream difference(s)")
    for source_id, row_numbers in plan.likely_duplicates[:10]:
        rows_label = ", ".join(str(number) for number in row_numbers)
        print(
            f"possible manual/legacy duplicate: source_id {source_id} "
            f"matches CSV row(s) {rows_label}; skipped for review"
        )
    if len(plan.likely_duplicates) > 10:
        print(f"... {len(plan.likely_duplicates) - 10} more possible duplicate(s)")
    for day in plan.missing_historical_days[:10]:
        print(
            f"historical activity on {day} has no CSV row and precedes the "
            "latest date; skipped because streak cannot be inferred safely"
        )
    if len(plan.missing_historical_days) > 10:
        print(
            f"... {len(plan.missing_historical_days) - 10} more historical "
            "activity date(s) skipped"
        )
    for source_id, reason in plan.invalid_activities:
        print(f"invalid activity {source_id}: {reason}; skipped")

    if not plan.additions:
        if args.dry_run:
            print("dry run, no CSV changes written")
        elif manual_ids_assigned:
            write_csv(args.csv, header, existing)
            print(f"wrote {args.csv.name} with manual record IDs")
        else:
            print("No new activities to add.")
        return

    days = sorted({day for _, day, _ in plan.additions})

    weather = {}
    if not args.no_weather:
        weather = fetch_weather(days[0], days[-1])
        print(f"weather fetched for {days[0]} .. {days[-1]}")

    new_rows = []
    for a, day, streak in sorted(
        plan.additions,
        key=lambda item: (item[1], item[0]["start_date_local"]),
        reverse=True,
    ):
        new_rows.append(build_activity_row(a, day, streak, weather))

    print(f"adding {len(new_rows)} runs over {len(days)} day(s)")
    for r in new_rows[:3] + new_rows[-2:]:
        print("  " + ",".join(map(str, r)))

    if args.dry_run:
        print("dry run, nothing written")
        return

    merged_rows = insert_new_rows(existing, new_rows)
    write_csv(args.csv, header, merged_rows)
    if args.activities == DEFAULT_ACTIVITIES:
        shutil.copyfile(args.activities, LOCAL_SNAPSHOT)
        print(f"refreshed {LOCAL_SNAPSHOT.name}")
    print(f"wrote {args.csv.name}")


if __name__ == "__main__":
    main()
