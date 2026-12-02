"""Add stable record IDs and source metadata to runningRecords CSV files.

The default mode is a dry run. Use --apply after reviewing the match report.
"""
import argparse
import csv
import json
import re
import sys
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from io import StringIO
from pathlib import Path

REPO = Path(__file__).resolve().parent
DEFAULT_ACTIVITIES = REPO.parent / "running_page" / "src" / "static" / "activities.json"

BASE_FIELDS = [
    "streak#", "date", "startTime", "runningTime(min)", "Distance(mile)",
    "Shoes", "temperature(C)", "weather",
]
METADATA_FIELDS = ["record_id", "source", "source_id"]
FIELDS = BASE_FIELDS + METADATA_FIELDS
ALLOWED_SOURCES = {"running_page", "manual", "legacy"}
TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*(am|pm)\s*$", re.IGNORECASE)
MAX_START_DELTA_SECONDS = 90
MIDNIGHT_CUTOFF_HOUR = 6


@dataclass(frozen=True)
class Activity:
    source_id: str
    started_at: datetime
    distance_miles: float
    moving_minutes: float


@dataclass
class CsvDocument:
    path: Path
    rows: list[dict[str, str]]
    has_metadata: bool
    has_bom: bool
    line_ending: str
    changed: bool = False


def parse_csv_start(row: dict[str, str]) -> datetime:
    day = datetime.strptime(row["date"], "%Y%m%d").date()
    match = TIME_RE.fullmatch(row["startTime"])
    if not match:
        raise ValueError(f"invalid startTime: {row['startTime']!r}")

    hour, minute = int(match[1]), int(match[2])
    meridiem = match[3].lower()
    if hour > 12 or minute > 59:
        raise ValueError(f"invalid startTime: {row['startTime']!r}")
    if meridiem == "am":
        hour = 0 if hour in (0, 12) else hour
    else:
        hour = 12 if hour in (0, 12) else hour + 12
    return datetime.combine(day, time(hour, minute))


def _duration_minutes(value: str) -> float:
    parts = value.split(":")
    if len(parts) == 3:
        hours, minutes, seconds = parts
        return int(hours) * 60 + int(minutes) + float(seconds) / 60
    if len(parts) == 2:
        minutes, seconds = parts
        return int(minutes) + float(seconds) / 60
    raise ValueError(f"invalid activity moving_time: {value!r}")


def load_activities(path: Path) -> list[Activity]:
    data = json.loads(path.read_text(encoding="utf-8"))
    activities = []
    seen_ids = set()
    for item in data:
        source_id = str(item.get("run_id", "")).strip()
        if not source_id:
            raise ValueError("activity is missing run_id")
        if source_id in seen_ids:
            raise ValueError(f"duplicate run_id in activities feed: {source_id}")
        seen_ids.add(source_id)
        try:
            started_at = datetime.fromisoformat(item["start_date_local"])
            if started_at.tzinfo is not None:
                started_at = started_at.replace(tzinfo=None)
            activities.append(Activity(
                source_id=source_id,
                started_at=started_at,
                distance_miles=float(item["distance"]) * 0.000621371,
                moving_minutes=_duration_minutes(item["moving_time"]),
            ))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid activity {source_id}: {exc}") from exc
    return activities


def _precision_tolerance(value: str, minimum: float) -> float:
    decimals = len(value.partition(".")[2]) if "." in value else 0
    return max(minimum, 0.5 * (10 ** -decimals) + 0.01)


def match_records(
    rows: list[dict[str, str]], activities: list[Activity]
) -> tuple[dict[int, int], set[int]]:
    activities_by_date = defaultdict(list)
    for activity_index, activity in enumerate(activities):
        activities_by_date[activity.started_at.date()].append(activity_index)

    candidates_by_row = []
    for row in rows:
        candidates = set()
        try:
            logged_at = parse_csv_start(row)
            allowed_dates = {logged_at.date()}
            if logged_at.hour < MIDNIGHT_CUTOFF_HOUR:
                allowed_dates.add(logged_at.date() + timedelta(days=1))
            distance = float(row["Distance(mile)"])
            duration = float(row["runningTime(min)"])
        except (KeyError, TypeError, ValueError):
            candidates_by_row.append(candidates)
            continue

        distance_tolerance = _precision_tolerance(row["Distance(mile)"], 0.02)
        duration_tolerance = _precision_tolerance(row["runningTime(min)"], 0.5)
        for allowed_date in allowed_dates:
            target = datetime.combine(allowed_date, logged_at.time())
            for activity_index in activities_by_date.get(allowed_date, []):
                activity = activities[activity_index]
                start_delta = abs((activity.started_at - target).total_seconds())
                if start_delta > MAX_START_DELTA_SECONDS:
                    continue
                if abs(activity.distance_miles - distance) > distance_tolerance:
                    continue
                if abs(activity.moving_minutes - duration) > duration_tolerance:
                    continue
                candidates.add(activity_index)
        candidates_by_row.append(candidates)

    rows_by_activity = defaultdict(set)
    for row_index, candidates in enumerate(candidates_by_row):
        for activity_index in candidates:
            rows_by_activity[activity_index].add(row_index)

    matches = {}
    ambiguous = set()
    for row_index, candidates in enumerate(candidates_by_row):
        if not candidates:
            continue
        if len(candidates) == 1:
            activity_index = next(iter(candidates))
            if len(rows_by_activity[activity_index]) == 1:
                matches[row_index] = activity_index
                continue
        ambiguous.add(row_index)
    return matches, ambiguous


def _read_document(path: Path) -> CsvDocument:
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    line_ending = "\r\n" if b"\r\n" in raw else "\n"
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        fields = reader.fieldnames or []
        rows = list(reader)

    if fields not in (BASE_FIELDS, FIELDS):
        raise ValueError(f"unexpected CSV header in {path.name}: {fields}")
    for row_number, row in enumerate(rows, start=2):
        if any(value is None for value in row.values()):
            raise ValueError(
                f"row has fewer columns than its header in {path.name}: "
                f"CSV row {row_number}"
            )
    return CsvDocument(
        path=path,
        rows=rows,
        has_metadata=fields == FIELDS,
        has_bom=has_bom,
        line_ending=line_ending,
    )


def _serialize(document: CsvDocument) -> bytes:
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator=document.line_ending)
    writer.writeheader()
    writer.writerows(document.rows)
    content = output.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + content) if document.has_bom else content


def migrate(activities_path: Path, apply: bool) -> int:
    if not activities_path.is_file():
        raise FileNotFoundError(f"activities file not found: {activities_path}")

    paths = sorted(REPO.glob("runningRecords*.csv"))
    if not paths:
        raise FileNotFoundError(f"no runningRecords CSV files found in {REPO}")
    documents = [_read_document(path) for path in paths]
    activities = load_activities(activities_path)

    existing_ids = set()
    used_source_ids = set()
    rows_to_match = []
    row_refs = []
    manual_rows = []
    for document_index, document in enumerate(documents):
        for row_index, row in enumerate(document.rows):
            if not document.has_metadata:
                rows_to_match.append(row)
                row_refs.append((document_index, row_index))
                continue

            record_id = row.get("record_id", "").strip()
            source = row.get("source", "").strip()
            source_id = row.get("source_id", "").strip()
            if not record_id and not source and not source_id:
                manual_rows.append((document_index, row_index))
                continue
            if not record_id or source not in ALLOWED_SOURCES:
                raise ValueError(
                    f"incomplete or invalid metadata in {document.path.name}, "
                    f"data row {row_index + 2}"
                )
            if source == "running_page" and not source_id:
                raise ValueError(
                    f"running_page row lacks source_id in {document.path.name}, "
                    f"data row {row_index + 2}"
                )
            if source != "running_page" and source_id:
                raise ValueError(
                    f"{source} row must not have a source_id in "
                    f"{document.path.name}, data row {row_index + 2}"
                )
            if record_id in existing_ids:
                raise ValueError(f"duplicate record_id: {record_id}")
            existing_ids.add(record_id)
            if source_id:
                if source_id in used_source_ids:
                    raise ValueError(f"duplicate source_id: {source_id}")
                used_source_ids.add(source_id)

    available_activities = [
        activity for activity in activities
        if activity.source_id not in used_source_ids
    ]
    matches, ambiguous = match_records(rows_to_match, available_activities)
    matched_activity_ids = {
        available_activities[activity_index].source_id
        for activity_index in matches.values()
    }
    if matched_activity_ids & used_source_ids:
        raise ValueError("source_id would be assigned to more than one CSV row")

    result_counts = {
        path.name: Counter() for path in paths
    }
    for row_index, (document_index, row_index_in_file) in enumerate(row_refs):
        document = documents[document_index]
        row = document.rows[row_index_in_file]
        if row_index in matches:
            activity = available_activities[matches[row_index]]
            row["record_id"] = f"running_page:{activity.source_id}"
            row["source"] = "running_page"
            row["source_id"] = activity.source_id
            result_counts[document.path.name]["matched"] += 1
        else:
            row["record_id"] = f"legacy:{uuid.uuid4()}"
            row["source"] = "legacy"
            row["source_id"] = ""
            result_counts[document.path.name]["legacy"] += 1
            if row_index in ambiguous:
                result_counts[document.path.name]["ambiguous"] += 1
        document.changed = True

    for document_index, row_index in manual_rows:
        document = documents[document_index]
        row = document.rows[row_index]
        row["record_id"] = f"manual:{uuid.uuid4()}"
        row["source"] = "manual"
        row["source_id"] = ""
        result_counts[document.path.name]["manual"] += 1
        document.changed = True

    total_matched = sum(counts["matched"] for counts in result_counts.values())
    total_legacy = sum(counts["legacy"] for counts in result_counts.values())
    total_ambiguous = sum(counts["ambiguous"] for counts in result_counts.values())
    total_manual = sum(counts["manual"] for counts in result_counts.values())
    action = "Applied" if apply else "Would apply"
    print(
        f"{action}: {total_matched} running_page matches, "
        f"{total_legacy} legacy rows ({total_ambiguous} ambiguous), "
        f"{total_manual} new manual rows."
    )
    for path in paths:
        counts = result_counts[path.name]
        if any(counts.values()):
            print(
                f"  {path.name}: matched={counts['matched']}, "
                f"legacy={counts['legacy']}, ambiguous={counts['ambiguous']}, "
                f"manual={counts['manual']}"
            )
    for row_index in sorted(ambiguous):
        document_index, row_index_in_file = row_refs[row_index]
        row = documents[document_index].rows[row_index_in_file]
        print(
            f"  ambiguous -> legacy: {documents[document_index].path.name} "
            f"row {row_index_in_file + 2} ({row['date']} {row['startTime']})"
        )

    changed_documents = [document for document in documents if document.changed]
    if not apply:
        print(f"Dry run: {len(changed_documents)} CSV file(s) would be updated.")
        return 0

    for document in changed_documents:
        document.path.write_bytes(_serialize(document))
    print(f"Wrote metadata to {len(changed_documents)} CSV file(s).")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write the migration")
    mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    parser.add_argument("--activities", type=Path, default=DEFAULT_ACTIVITIES)
    args = parser.parse_args()
    try:
        migrate(args.activities, apply=args.apply)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
