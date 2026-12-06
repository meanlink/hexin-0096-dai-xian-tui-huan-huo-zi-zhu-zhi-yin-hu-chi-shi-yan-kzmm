from domain.seed import TRIAL, receipt_for
from tests import KioskCase


class BreakerTests(KioskCase):
    def test_duplicate_visit_outcomes_do_not_reach_min_sample_floor(self):
        for index in range(6):
            selected = self.assign(f"RETRY-{index}")
            self.record(selected, f"REC-RETRY-{index}", failed=True)
        report = self.report()
        self.assertEqual(report["variant"], {"visits": 1, "failed": 1})
        self.assertIsNone(report["breaker"]["tripped_at"])

    def test_threshold_trips_once_and_next_kiosk_uses_baseline(self):
        snapshot = self.trip()
        self.assertEqual(snapshot["variant"], {"visits": 3, "failed": 2})
        self.assertEqual(snapshot["breaker"]["total_at_trip"], 3)
        self.assertEqual(snapshot["transitions"][0]["direction"], "trip")
        self.assertEqual(self.assign("WENT-SAFE")["decision"], "breaker_open")

    def test_control_failures_do_not_trip_variant_guard(self):
        for index, visit in enumerate(self.control, 1):
            selected = self.assign(f"CONTROL-{index}", visit)
            self.record(selected, f"CONTROL-R-{index}", failed=True)
        report = self.report()
        self.assertEqual(report["control"]["failed"], 4)
        self.assertIsNone(report["breaker"]["tripped_at"])

    def test_failures_before_window_floor_do_not_count(self):
        old = self.assign("OLD-SAMPLE")
        self.record(old, "OLD-HIT", failed=True)
        self.now += 180
        for index, subject in enumerate(self.variant[1:3], 1):
            recent = self.assign(f"NEW-{index}", subject)
            self.record(recent, f"R-NEW-{index}", failed=True)
        self.assertEqual(self.report()["variant"]["visits"], 2)
        self.assertIsNone(self.report()["breaker"]["tripped_at"])

    def test_reset_cools_then_trial_success_restores_and_keeps_old_receipts_audited(self):
        preexisting = self.assign("PREVIOUS-OPEN", self.variant[4])
        self.trip()
        request = {"experiment": TRIAL, "revision": 1, "previous_generation": 1, "verification": "VER-R"}
        self.refuses("reset-breaker", request, "cooling_off")
        self.now += 61
        reset = self.call("reset-breaker", request)
        self.assertEqual(reset["outcome"], "trial_pending")
        self.assertIsNotNone(reset["breaker"]["tripped_at"])
        trial = reset["trial"]
        outcome = receipt_for(trial["dispatch"], "TRIAL-OK", kiosk=trial["kiosk"])
        passed = self.call("report-render", outcome, "operator")
        self.assertEqual(passed["metric_status"], "usable")
        self.assertEqual(self.report()["breaker"]["generation"], 2)
        self.assertIsNone(self.report()["breaker"]["tripped_at"])
        self.assertEqual(self.report()["recovery"]["state"], "passed")
        self.assertEqual(self.record(preexisting, "PREVIOUS-RESULT", failed=True)["metric_status"], "invalidated")
        self.assertEqual(self.report()["variant"]["visits"], 0)
        self.assertEqual(self.assign("REOPENED")["arm"], "variant")

    def test_readiness_reports_sample_deficit_and_role_boundary(self):
        params = {"experiment": TRIAL, "revision": 1}
        state = self.call("breaker-readiness", params, "operator")
        self.assertEqual(state["additional_visits_required"], 3)
        self.assertIsNone(state["failure_basis"])
        self.refuses("breaker-readiness", params, "forbidden", "viewer")
