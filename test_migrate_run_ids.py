import unittest
from datetime import datetime

from migrate_run_ids import Activity, match_records, parse_csv_start


def activity(source_id, started_at, distance_miles, moving_minutes):
    return Activity(
        source_id=source_id,
        started_at=datetime.fromisoformat(started_at),
        distance_miles=distance_miles,
        moving_minutes=moving_minutes,
    )


def row(day, start_time, distance="2.00", duration="20.00"):
    return {
        "date": day,
        "startTime": start_time,
        "Distance(mile)": distance,
        "runningTime(min)": duration,
    }


class ParseCsvStartTests(unittest.TestCase):
    def test_accepts_midnight_recorded_as_zero_am(self):
        parsed = parse_csv_start(row("20230114", "00:20 am"))
        self.assertEqual(parsed, datetime(2023, 1, 14, 0, 20))


class MatchRecordsTests(unittest.TestCase):
    def test_matches_same_calendar_day(self):
        records = [row("20230114", "09:25 am")]
        activities = [
            activity("run-1", "2023-01-14T09:25:14", 2.0, 20.0)
        ]
        matches, ambiguous = match_records(records, activities)
        self.assertEqual(matches, {0: 0})
        self.assertEqual(ambiguous, set())

    def test_matches_run_after_midnight_to_previous_logged_date(self):
        records = [row("20230114", "12:20 am", "1.60", "20")]
        activities = [
            activity("run-1", "2023-01-15T00:20:12", 1.6, 20.0)
        ]
        matches, ambiguous = match_records(records, activities)
        self.assertEqual(matches, {0: 0})
        self.assertEqual(ambiguous, set())

    def test_leaves_non_unique_activity_candidates_ambiguous(self):
        records = [row("20230114", "09:25 am")]
        activities = [
            activity("run-1", "2023-01-14T09:25:14", 2.0, 20.0),
            activity("run-2", "2023-01-14T09:25:30", 2.0, 20.0),
        ]
        matches, ambiguous = match_records(records, activities)
        self.assertEqual(matches, {})
        self.assertEqual(ambiguous, {0})

    def test_leaves_activity_shared_by_duplicate_csv_rows_ambiguous(self):
        records = [
            row("20230114", "09:25 am"),
            row("20230114", "09:25 am"),
        ]
        activities = [
            activity("run-1", "2023-01-14T09:25:14", 2.0, 20.0)
        ]
        matches, ambiguous = match_records(records, activities)
        self.assertEqual(matches, {})
        self.assertEqual(ambiguous, {0, 1})


if __name__ == "__main__":
    unittest.main()
