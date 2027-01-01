import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from sync_runs import (
    HEADERS,
    _ssl_context,
    assign_manual_record_ids,
    build_activity_row,
    build_sync_plan,
    fetch_weather,
    insert_new_rows,
)


class SslContextTests(unittest.TestCase):
    def test_adds_certifi_roots_to_default_context(self):
        context = Mock()
        certifi = SimpleNamespace(where=lambda: "/ca-bundle.pem")
        with (
            patch("sync_runs.ssl.create_default_context", return_value=context),
            patch.dict("sys.modules", {"certifi": certifi}),
        ):
            self.assertIs(_ssl_context(), context)

        context.load_verify_locations.assert_called_once_with(
            cafile="/ca-bundle.pem"
        )


class FetchWeatherTests(unittest.TestCase):
    def test_formats_compact_dates_for_open_meteo(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = (
            b'{"hourly":{"time":["2026-12-02T23:00"],'
            b'"temperature_2m":[7.2],"weather_code":[3]}}'
        )
        with patch("sync_runs.urllib.request.urlopen", return_value=response) as urlopen:
            weather = fetch_weather("20261202", "20261202")

        query = parse_qs(urlsplit(urlopen.call_args.args[0]).query)
        self.assertEqual(query["start_date"], ["2026-12-02"])
        self.assertEqual(query["end_date"], ["2026-12-02"])
        self.assertEqual(weather, {("20261202", 23): ("07", "Cloudy")})


def record(streak, day, start, duration, distance, source="running_page", source_id="id"):
    return [
        str(streak), day, start, str(duration), str(distance), "SL2", "08",
        "Cloudy", f"{source}:{source_id}", source,
        source_id if source == "running_page" else "",
    ]


def activity(source_id, started_at, duration="0:20:00", distance=1609.34):
    return {
        "run_id": source_id,
        "start_date_local": started_at,
        "moving_time": duration,
        "distance": distance,
    }


def plan_for(activities, rows, known_source_ids=None):
    return build_sync_plan(
        activities,
        Path("/tmp/runningRecords2026.csv"),
        HEADERS,
        rows,
        known_source_ids or {},
    )


class BuildSyncPlanTests(unittest.TestCase):
    def test_empty_year_continues_streak_from_latest_prior_record(self):
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            prior = repo / "runningRecords2026.csv"
            prior.write_text(
                ",".join(HEADERS) + "\n"
                "2598,20261231,08:10 pm,20,2.00,SL2,04,Cloudy,"
                "running_page:old,running_page,old\n",
                encoding="utf-8",
            )
            target = repo / "runningRecords2027.csv"
            target.write_text(",".join(HEADERS) + "\n", encoding="utf-8")

            with patch("sync_runs.REPO", repo):
                plan = build_sync_plan(
                    [activity("new", "2027-01-01 08:00:00")],
                    target,
                    HEADERS,
                    [],
                    {},
                )

            self.assertEqual(plan.latest_date, "20261231")
            self.assertEqual(plan.latest_streak, 2598)
            self.assertEqual(plan.additions[0][2], 2599)


class AssignManualRecordIdsTests(unittest.TestCase):
    def test_assigns_manual_identity_to_uninitialized_row(self):
        row = ["2540", "20261103", "11:25 pm", "19.83", "2.14", "SL2",
               "06", "Cloudy", "", "", ""]

        assigned = assign_manual_record_ids(HEADERS, [row])

        self.assertEqual(assigned, 1)
        self.assertTrue(row[8].startswith("manual:"))
        self.assertEqual(row[9:], ["manual", ""])

    def test_rejects_non_running_page_source_id(self):
        row = ["2540", "20261103", "11:25 pm", "19.83", "2.14", "SL2",
               "06", "Cloudy", "manual:existing", "manual", "upstream-id"]

        with self.assertRaises(SystemExit):
            assign_manual_record_ids(HEADERS, [row])


class BuildSyncPlanTests(unittest.TestCase):
    def test_source_id_already_in_another_csv_is_not_added(self):
        existing = record(40, "20260101", "10:00 am", "20", "1.00",
                          "legacy", "old")
        original = existing.copy()
        source_path = Path("/tmp/runningRecords2025.csv")
        plan = plan_for(
            [activity("known", "2026-01-01 10:00:20")],
            [existing],
            {"known": (source_path, existing)},
        )

        self.assertEqual(plan.additions, [])
        self.assertEqual(plan.already_present, 1)
        self.assertEqual(existing, original)

    def test_existing_source_id_reports_changes_without_overwriting(self):
        existing = record(40, "20260101", "10:00 am", "20", "1.00",
                          source_id="known")
        original = existing.copy()
        source_path = Path("/tmp/runningRecords2026.csv").resolve()
        plan = plan_for(
            [activity("known", "2026-01-01 10:00:20", "0:25:00", 1800)],
            [existing],
            {"known": (source_path, existing)},
        )

        self.assertEqual(plan.additions, [])
        self.assertEqual(plan.changed_upstream, [
            ("known", ["runningTime(min)", "Distance(mile)"])
        ])
        self.assertEqual(existing, original)

    def test_new_run_on_existing_day_reuses_streak(self):
        existing = record(40, "20260101", "10:00 am", "20", "1.00")
        plan = plan_for(
            [activity("second", "2026-01-01 11:00:20")],
            [existing],
        )

        self.assertEqual(
            [(day, streak) for _, day, streak in plan.additions],
            [("20260101", 40)],
        )

    def test_new_consecutive_day_increments_streak(self):
        existing = record(40, "20260101", "10:00 am", "20", "1.00")
        plan = plan_for(
            [activity("next", "2026-01-02 10:00:20")],
            [existing],
        )

        self.assertEqual(plan.additions[0][2], 41)

    def test_new_day_after_gap_starts_a_new_streak(self):
        existing = record(40, "20260101", "10:00 am", "20", "1.00")
        plan = plan_for(
            [activity("after-gap", "2026-01-03 10:00:20")],
            [existing],
        )

        self.assertEqual(plan.additions[0][2], 1)

    def test_historical_missing_day_is_reported_not_added(self):
        existing = [
            record(40, "20260101", "10:00 am", "20", "1.00"),
            record(42, "20260103", "10:00 am", "20", "1.00"),
        ]
        plan = plan_for(
            [activity("historical", "2026-01-02 10:00:20")],
            existing,
        )

        self.assertEqual(plan.additions, [])
        self.assertEqual(plan.missing_historical_days, ["20260102"])

    def test_similar_manual_row_is_reported_without_auto_merge(self):
        existing = [
            record(40, "20260101", "07:44 am", "48", "3.36", "legacy", "old"),
            record(41, "20260102", "10:00 am", "20", "1.00"),
        ]
        plan = plan_for(
            [activity("possible-duplicate", "2026-01-01 07:44:27",
                      "0:48:09", 3800.3)],
            existing,
        )

        self.assertEqual(plan.additions, [])
        self.assertEqual(plan.likely_duplicates, [("possible-duplicate", [2])])

    def test_cross_midnight_manual_duplicate_is_reported(self):
        existing = [
            record(40, "20260101", "12:20 am", "20", "1.00", "manual", "old"),
            record(41, "20260102", "10:00 am", "20", "1.00"),
        ]
        plan = plan_for(
            [activity("after-midnight", "2026-01-02 00:20:30")],
            existing,
        )

        self.assertEqual(plan.additions, [])
        self.assertEqual(plan.likely_duplicates, [("after-midnight", [2])])

    def test_unrepresentable_zero_distance_activity_is_skipped(self):
        existing = record(40, "20260101", "10:00 am", "20", "1.00")
        plan = plan_for(
            [activity("tiny", "2026-01-02 10:00:20", distance=1.2)],
            [existing],
        )

        self.assertEqual(plan.additions, [])
        self.assertEqual(
            plan.invalid_activities,
            [("tiny", "distance rounds to 0.00 miles")],
        )

    def test_new_row_is_inserted_in_date_time_order(self):
        late = record(40, "20260101", "11:00 pm", "20", "1.00")
        earlier_day = record(39, "20251231", "09:00 am", "20", "1.00")
        inserted = record(40, "20260101", "10:00 pm", "20", "1.00")

        merged = insert_new_rows([late, earlier_day], [inserted])

        self.assertEqual([row[2] for row in merged], [
            "11:00 pm", "10:00 pm", "09:00 am",
        ])

    def test_new_activity_row_has_stable_upstream_identity(self):
        row = build_activity_row(
            activity("run-1", "2026-01-02 10:00:20"),
            "20260102",
            41,
            {("20260102", 10): ("08", "Cloudy")},
        )

        self.assertEqual(row[:8], [
            41, "20260102", "10:00 am", "20", "1.00", "", "08", "Cloudy",
        ])
        self.assertEqual(row[8:], [
            "running_page:run-1", "running_page", "run-1",
        ])


if __name__ == "__main__":
    unittest.main()
