from domain.seed import ASK, LAYER, STATION, TRIAL, VARIANT
from tests import KioskCase


class TrafficDispatchTests(KioskCase):
    def test_same_visit_retains_its_arm_when_request_reference_changes(self):
        first = self.assign("PICK-ONE")
        another = self.assign("PICK-TWO")
        self.assertEqual((first["arm"], first["card"]), (another["arm"], another["card"]))
        self.assertNotEqual(first["grant"], another["grant"])

    def test_non_ascii_visit_degrades_without_retainable_identity(self):
        decision = self.assign("BAD-VISIT", "票据-错误")
        self.assertEqual(decision["decision"], "malformed_visit")
        from runtime.storage import transaction
        with transaction(self.db) as conn:
            self.assertIsNone(conn.execute("SELECT visit_hash FROM dispatches WHERE attempt='BAD-VISIT'").fetchone()[0])

    def test_absent_consent_degrades_and_valid_visit_is_never_returned(self):
        selected = self.assign("NO-OPT-IN", self.variant[0], consent=False)
        self.assertIsNone(selected["experiment"])
        self.assertEqual(selected["arm"], "baseline")
        self.assertNotIn(self.variant[0], repr(selected))

    def test_kiosk_without_new_card_support_gets_safe_instructions(self):
        chosen = self.assign("OLD-BOARD", kiosk="STATION-EAST")
        self.assertEqual(chosen["decision"], "unsupported_card_format")
        self.assertEqual(chosen["arm"], "baseline")

    def test_current_card_when_request_is_reissued_after_layer_stop(self):
        original = self.assign("STOP-LATER")
        self.call("stop-layer", {"layer": LAYER, "stop_ref": "STOP-HERE"})
        self.refuses("choose-instruction", {**ASK, "visit": self.variant[0], "attempt": original["attempt"]},
                     "stale_grant", "viewer")
        substitute = self.assign("NEXT-TRY")
        self.assertEqual(substitute["decision"], "layer_stopped")

    def test_pre_render_check_rejects_withdrawn_card(self):
        saved = self.assign("OLD-CARD")
        payload = {"attempt": saved["attempt"], "kiosk": STATION["kiosk"], "grant": saved["grant"]}
        self.assertTrue(self.call("confirm-render-grant", payload, "operator")["render_allowed"])
        self.call("withdraw-card", {"card": VARIANT["card"], "withdrawal": "STALE-COPY"})
        self.refuses("confirm-render-grant", payload, "stale_grant", "operator")

    def test_reuse_of_attempt_for_another_card_reason_is_rejected(self):
        self.assign("DIFF-REASON")
        self.refuses("choose-instruction", {**ASK, "attempt": "DIFF-REASON", "visit": self.variant[0],
                                          "reason": "damaged"}, "attempt_reuse", "viewer")

    def test_kiosk_in_maintenance_cannot_start_a_return_experiment(self):
        self.call("update-kiosk", {"kiosk": STATION["kiosk"], "firmware": 5, "previous": 1, "enabled": False})
        self.refuses("choose-instruction", {**ASK, "attempt": "NO-NEW", "visit": self.variant[0]},
                     "kiosk_disabled", "viewer")

    def test_terminal_capability_revision_change_invalidates_usable_grant(self):
        before = self.assign("FW-BEFORE")
        self.call("update-kiosk", {"kiosk": STATION["kiosk"], "firmware": 6, "previous": 1,
                                  "enabled": True}, "operator")
        grant = {"attempt": before["attempt"], "kiosk": STATION["kiosk"], "grant": before["grant"]}
        self.refuses("confirm-render-grant", grant, "stale_grant", "operator")
        later = self.assign("FW-AFTER")
        current = {**grant, "attempt": later["attempt"], "grant": later["grant"]}
        self.assertTrue(self.call("confirm-render-grant", current, "operator")["render_allowed"])

    def test_grant_never_outlives_experiment_lease(self):
        boundary = self.now + 31
        self.call("publish-slice", self.new_release(end_before=boundary))
        active = self.assign("EDGE-ACTIVE")
        self.assertEqual(active["expires_before"], boundary)
        self.now = boundary
        expired = self.assign("EDGE-EXPIRED")
        self.assertEqual(expired["decision"], "no_live_slice")
        self.assertEqual(expired["arm"], "baseline")
