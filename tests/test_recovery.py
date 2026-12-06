from concurrent.futures import ThreadPoolExecutor

from domain.seed import STATION, TRIAL, VARIANT, receipt_for
from runtime.errors import BusinessError
from tests import KioskCase


RESET = {"experiment": TRIAL, "revision": 1, "previous_generation": 1, "verification": "W-0001"}


class RecoveryTrialTests(KioskCase):
    def add_west_sibling(self, firmware):
        return self.call("register-kiosk", {**STATION, "kiosk": "STATION-WEST-2", "firmware": firmware})

    def seed_clean_sibling_receipt(self, firmware, visit):
        self.add_west_sibling(firmware)
        picked = self.assign("SIBLING-OK", visit, kiosk="STATION-WEST-2")
        self.record(picked, "SIBLING-R", kiosk="STATION-WEST-2")

    def trip_with_west_white_screens(self, count):
        for index, subject in enumerate(self.variant[1:count + 1], 1):
            picked = self.assign(f"WHITE-{index}", subject, kiosk="STATION-WEST")
            self.record(picked, f"WHITE-R-{index}", failed=True, kiosk="STATION-WEST")
        self.assertIsNotNone(self.report()["breaker"]["tripped_at"])

    def reset_after_cooling(self, work_order="W-0001"):
        self.trip()
        self.now += 61
        return self.call("reset-breaker", {**RESET, "verification": work_order})

    def test_trial_prefers_low_white_screen_kiosk_and_can_also_retest_worst_firmware(self):
        self.seed_clean_sibling_receipt(5, self.variant[4])
        self.trip_with_west_white_screens(3)
        self.now += 61
        answer = self.call("reset-breaker", RESET)
        trial = answer["trial"]
        self.assertEqual(trial["kiosk"], "STATION-WEST-2")
        self.assertTrue(answer["standard_cards"])
        self.assertTrue(trial["selection"]["criteria"]["low_white_screen_rate"]["verified"])
        self.assertTrue(trial["selection"]["criteria"]["retest_worst_firmware"]["verified"])
        self.assertEqual(trial["unverified"], [])

    def test_conflicting_goals_favor_least_disruption_and_receipt_states_the_gap(self):
        # A newer-firmware sibling has a clean white-screen record; firmware 5 does not.
        self.seed_clean_sibling_receipt(6, self.variant[4])
        self.trip_with_west_white_screens(3)
        self.now += 61
        answer = self.call("reset-breaker", RESET)
        selection = answer["trial"]["selection"]
        self.assertEqual(answer["trial"]["kiosk"], "STATION-WEST-2")
        self.assertTrue(selection["criteria"]["low_white_screen_rate"]["verified"])
        self.assertEqual(selection["criteria"]["retest_worst_firmware"]["firmware"], 5)
        self.assertFalse(selection["criteria"]["retest_worst_firmware"]["verified"])
        self.assertIn("was not retested", " ".join(selection["unverified"]))
        self.assertNotIn("STATION-EAST", [item["kiosk"] for item in selection["candidates"]])

    def test_single_trial_failure_keeps_standard_cards_and_spends_the_generation(self):
        answer = self.reset_after_cooling()
        trial = answer["trial"]
        outcome = receipt_for(trial["dispatch"], "TRIAL-BAD", failed=True, kiosk=trial["kiosk"])
        self.call("report-render", outcome, "operator")
        state = self.call("breaker-readiness", {"experiment": TRIAL, "revision": 1}, "operator")
        self.assertEqual(state["mode"], "recovery_trial_failed")
        self.assertEqual(state["generation"], 1)
        self.assertIsNotNone(state["recovery"]["settled_at"])
        self.assertEqual(self.assign("BACK-TO-STANDARD")["decision"], "breaker_open")
        retry = self.call("reset-breaker", {**RESET, "verification": "W-0002"})
        self.assertEqual(retry["outcome"], "trial_failed")
        self.assertTrue(retry["standard_cards"])
        self.assertEqual(retry["trial"]["work_order"], "W-0001")

    def test_trial_timeout_leaves_dispatch_stopped(self):
        answer = self.reset_after_cooling()
        trial = answer["trial"]
        self.now = trial["expires_before"]
        state = self.call("breaker-readiness", {"experiment": TRIAL, "revision": 1}, "operator")
        self.assertEqual(state["mode"], "recovery_trial_timed_out")
        self.assertIsNotNone(state["recovery"]["settled_at"])
        breaker = self.call("breaker-report", {"experiment": TRIAL, "revision": 1})["breaker"]
        self.assertIsNotNone(breaker["tripped_at"])
        self.assertEqual(breaker["generation"], 1)

    def test_only_selected_kiosk_can_confirm_and_report_the_trial(self):
        answer = self.reset_after_cooling()
        trial = answer["trial"]
        dispatch = trial["dispatch"]
        wrong_confirm = {"attempt": dispatch["attempt"], "kiosk": "STATION-EAST", "grant": dispatch["grant"]}
        self.refuses("confirm-render-grant", wrong_confirm, "wrong_kiosk", "operator")
        self.refuses("report-render", receipt_for(dispatch, "NOPE", kiosk="STATION-EAST"),
                     "wrong_kiosk", "operator")
        granted = {"attempt": dispatch["attempt"], "kiosk": trial["kiosk"], "grant": dispatch["grant"]}
        self.assertTrue(self.call("confirm-render-grant", granted, "operator")["render_allowed"])

    def test_late_trial_record_keeps_the_order_and_adds_no_fresh_experiment_vote(self):
        answer = self.reset_after_cooling("W-LATE")
        trial = answer["trial"]
        before = self.call("breaker-report", {"experiment": TRIAL, "revision": 1})["variant"]["visits"]
        self.now = trial["expires_before"]
        late = receipt_for(trial["dispatch"], "TRIAL-LATE", kiosk=trial["kiosk"])
        response = self.call("report-render", late, "operator")
        self.assertEqual(response["metric_status"], "late")
        report = self.call("breaker-report", {"experiment": TRIAL, "revision": 1})
        self.assertEqual(report["recovery"]["state"], "timed_out")
        self.assertEqual(report["recovery"]["work_order"], "W-LATE")
        self.assertEqual(report["variant"]["visits"], before)
        self.assertIsNotNone(report["breaker"]["tripped_at"])

    def test_repair_order_cannot_anchor_a_second_recovery_generation(self):
        answer = self.reset_after_cooling("W-ONCE")
        trial = answer["trial"]
        self.call("report-render", receipt_for(trial["dispatch"], "TRIAL-OK", kiosk=trial["kiosk"]), "operator")
        self.assertIsNone(self.report()["breaker"]["tripped_at"])
        for index, subject in enumerate(self.variant[:3], 1):
            picked = self.assign(f"GEN2-{index}", subject)
            self.record(picked, f"GEN2-R-{index}", failed=True)
        self.now += 61
        self.refuses("reset-breaker", {**RESET, "previous_generation": 2, "verification": "W-ONCE"},
                     "work_order_reused")

    def test_two_repair_orders_at_once_share_one_trial_and_one_receipt(self):
        self.trip()
        self.now += 61

        def submit(order):
            try:
                return self.call("reset-breaker", {**RESET, "verification": order})
            except BusinessError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(submit, ("W-A", "W-B")))
        completed = [item for item in outcomes if isinstance(item, dict)]
        self.assertEqual(len(completed), 2)
        self.assertEqual({item["outcome"] for item in completed}, {"trial_pending"})
        trials = [item for item in completed if "dispatch" in item["trial"]]
        self.assertEqual(len(trials), 1)
        winner = trials[0]["trial"]["work_order"]
        loser = next(item for item in completed if item["requested_work_order"] != winner)
        self.assertTrue(loser["standard_cards"])
        self.assertNotIn("dispatch", loser["trial"])
        self.assertEqual(loser["trial"]["attempt"], trials[0]["trial"]["attempt"])
        self.assertEqual(
            self.call("breaker-report", {"experiment": TRIAL, "revision": 1})["recovery"]["state"], "pending")

    def test_candidate_list_excludes_kiosks_without_trial_card_support(self):
        self.seed_clean_sibling_receipt(5, self.variant[4])
        self.trip_with_west_white_screens(3)
        self.now += 61
        selection = self.call("reset-breaker", RESET)["trial"]["selection"]
        # East runs firmware 2, below the variant card's firmware 4 floor.
        self.assertNotIn("STATION-EAST", [item["kiosk"] for item in selection["candidates"]])

    def test_unmeasured_kiosk_is_used_only_when_no_candidate_has_history(self):
        self.add_west_sibling(5)
        self.trip()  # all receipts on STATION-WEST itself
        self.now += 61
        answer = self.call("reset-breaker", RESET)
        selection = answer["trial"]["selection"]
        # Both West kiosks now exist; only STATION-WEST has measured history.
        self.assertEqual(answer["trial"]["kiosk"], "STATION-WEST")
        self.assertTrue(selection["criteria"]["low_white_screen_rate"]["verified"])

    def test_after_successful_trial_readiness_returns_to_warming_up_on_new_generation(self):
        answer = self.reset_after_cooling()
        trial = answer["trial"]
        self.call("report-render", receipt_for(trial["dispatch"], "TRIAL-OK", kiosk=trial["kiosk"]), "operator")
        state = self.call("breaker-readiness", {"experiment": TRIAL, "revision": 1}, "operator")
        self.assertEqual(state["mode"], "warming_up")
        self.assertEqual(state["generation"], 2)
        self.assertEqual(state["recovery"]["state"], "passed")
        self.assertIsNone(self.report()["breaker"]["tripped_at"])

    def test_withdrawn_trial_card_blocks_a_reset(self):
        self.trip()
        self.now += 61
        self.call("withdraw-card", {"card": VARIANT["card"], "withdrawal": "PULLED"})
        self.refuses("reset-breaker", RESET, "trial_card_unavailable")
