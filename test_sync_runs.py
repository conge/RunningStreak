import unittest

from sync_runs import HEADERS, assign_manual_record_ids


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


if __name__ == "__main__":
    unittest.main()
