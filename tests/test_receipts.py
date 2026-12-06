from domain.seed import STATION, TRIAL, receipt_for
from tests import KioskCase


class ReceiptTests(KioskCase):
    def test_one_terminal_outcome_per_attempt_with_idempotent_retry(self):
        selected = self.assign("ACTIVE-ONE")
        success = self.record(selected, "SINGLE-R")
        repeated = self.record(selected, "SINGLE-R")
        self.assertEqual(success, repeated)
        bad = receipt_for(selected, "OTHER-ID", failed=True)
        self.refuses("report-render", bad, "receipt_collision", "operator")

    def test_receipt_for_card_other_than_selected_is_rejected(self):
        selected = self.assign("WRONG-CARD")
        body = receipt_for(selected, "SCANNED-R")
        self.refuses("report-render", {**body, "rendered_card": "RET-PLAIN-V1"}, "wrong_card", "operator")

    def test_valid_signature_from_other_kiosk_is_rejected(self):
        selected = self.assign("OTHER-ROOM")
        body = receipt_for(selected, "SCANNED-R", kiosk="STATION-EAST")
        self.refuses("report-render", body, "wrong_kiosk", "operator")

    def test_modifying_signed_display_grant_is_rejected(self):
        selected = self.assign("DAMAGE-SIG")
        body = receipt_for(selected, "SCANNED-R")
        self.refuses("report-render", {**body, "grant": "X" * 64}, "invalid_grant", "operator")

    def test_expired_receipt_remains_visible_without_counting(self):
        selected = self.assign("LATE-SCAN")
        self.now = selected["expires_before"]
        late = self.record(selected, "LATE-R", failed=True)
        self.assertEqual(late["metric_status"], "late")
        self.assertEqual(self.report()["variant"]["visits"], 0)

    def test_stop_between_decision_and_receipt_preserves_unusable_actual_event(self):
        issued = self.assign("MID-STOP")
        self.call("stop-experiment", {"experiment": TRIAL, "revision": 1})
        received = self.record(issued, "STOP-R")
        self.assertEqual(received["metric_status"], "invalidated")
        self.assertEqual(received["rendered_card"], issued["card"]["card"])

    def test_reconciliation_distinguishes_expired_missing_from_measured_receipts(self):
        missing = self.assign("MISSING-REC")
        actual = self.assign("REAL-REC", self.variant[1])
        self.now += 30
        self.record(actual, "COUNT-REC")
        self.now = missing["expires_before"]
        report = self.call("reconcile-kiosk", {"kiosk": STATION["kiosk"], "hours": 1})
        self.assertEqual(report["receipt_counts"][0]["total"], 1)
        self.assertEqual(report["unconfirmed_expired"][0]["attempt"], "MISSING-REC")

    def test_baseline_scan_is_audited_but_does_not_vote(self):
        safe = self.assign("SAFE-REC", consent=False)
        response = self.record(safe, "REC-SAFE", failed=True)
        self.assertEqual(response["metric_status"], "baseline")
        self.assertEqual(self.report()["variant"]["visits"], 0)
