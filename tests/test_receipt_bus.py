from domain.seed import STATION, receipt_for
from tests import KioskCase


class ReconnectSpoolTests(KioskCase):
    def submit(self, rows, spool="SPOOL-01"):
        return self.call("submit-reconnect-spool", {
            "spool": spool,
            "kiosk": STATION["kiosk"],
            "receipts": rows,
        }, "operator")

    def test_good_receipts_survive_two_distinct_malformed_rows(self):
        valid = self.assign("RECON-00", self.control[0])
        proper = receipt_for(valid, "VALID-01")
        wrong = {**proper, "kiosk": "STATION-EAST"}
        result = self.submit([wrong, proper, "scanner-junk"])
        self.assertEqual(result["confirmed"], [{"line": 2, "metric_status": "usable", "receipt": "VALID-01"}])
        self.assertEqual(result["isolated"], [{"line": 1, "reason": "wrong_kiosk"},
                                              {"line": 3, "reason": "row_type"}])
        audit = self.call("spool-backlog", {"kiosk": STATION["kiosk"]}, "operator")
        self.assertEqual(audit["spools"][0]["isolated"], 2)
        self.assertEqual(audit["spools"][0]["lines"], 3)

    def test_identical_reconnect_retry_reuses_result_snapshot(self):
        touched = self.assign("RECON-01")
        outcomes = [receipt_for(touched, "ACTIVE-ONE", failed=True)]
        original = self.submit(outcomes)
        self.now += 400
        self.assertEqual(self.submit(outcomes), original)
        self.assertEqual(self.report()["variant"]["visits"], 0)

    def test_spool_identifier_cannot_change_receipts_on_retry(self):
        self.submit([123])
        self.refuses("submit-reconnect-spool", {
            "spool": "SPOOL-01", "kiosk": STATION["kiosk"], "receipts": [456],
        }, "spool_reuse", "operator")

    def test_spool_trip_fences_later_rows_from_same_upload(self):
        rows = [
            receipt_for(self.assign(f"SAVED-{i}", visit), f"FAILED-{i}", failed=True)
            for i, visit in enumerate(self.variant[:4], 1)
        ]
        report = self.submit(rows)
        self.assertEqual([line["metric_status"] for line in report["confirmed"]],
                         ["usable", "usable", "usable", "invalidated"])
        self.assertEqual(self.report()["breaker"]["total_at_trip"], 3)
        backlog = self.call("spool-backlog", {"kiosk": STATION["kiosk"]})
        self.assertEqual(backlog["spools"][0]["unaudited_metrics"], 1)

    def test_spool_deduplication_uses_original_attempt_across_uploads(self):
        pick = self.assign("READ-BACK")
        confirmed = receipt_for(pick, "FIRST-REC")
        self.submit([confirmed], "ORIG-SPOOL")
        extra = self.submit([receipt_for(pick, "SECOND-REC")], "RETRY-SPOOL")
        self.assertEqual(extra["isolated"], [{"line": 1, "reason": "receipt_collision"}])
        self.assertEqual(self.report()["variant"]["visits"], 1)

    def test_management_can_inspect_archived_quarantine_decisions(self):
        state = self.submit([0, 1])
        requested = self.call("inspect-spool", {"spool": state["spool"]})
        self.assertEqual(requested, state)
        self.refuses("inspect-spool", {"spool": state["spool"]}, "forbidden", "viewer")
