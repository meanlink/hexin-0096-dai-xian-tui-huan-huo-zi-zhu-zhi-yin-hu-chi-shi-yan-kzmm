"""Fixtures exercise the command dispatcher and isolated SQLite state."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import seed
from domain.seed import ASK, TRIAL, receipt_for, visits
from runtime.dispatch import invoke
from runtime.errors import BusinessError


class KioskCase(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "kiosk.sqlite"
        self.now = 1_795_900_000
        clock = patch("domain.kiosks.epoch", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.variant = visits("variant", 6)
        self.control = visits("control", 4)
        seed(self.db)

    def call(self, name, payload=None, role="admin"):
        return invoke(name, payload or {}, role, self.db)

    def refuses(self, name, body, error, role="admin"):
        with self.assertRaises(BusinessError) as raised:
            self.call(name, body, role)
        self.assertEqual(error, raised.exception.code)

    def assign(self, label, visit=None, **changes):
        return self.call("choose-instruction", {**ASK, "attempt": label, "visit": visit or self.variant[0],
                                               **changes}, "viewer")

    def record(self, decision, receipt, failed=False, kiosk=None):
        outcome = receipt_for(decision, receipt, failed=failed, kiosk=kiosk or decision.get("kiosk", ASK["kiosk"]))
        return self.call("report-render", outcome, "operator")

    def report(self):
        return self.call("breaker-report", {"experiment": TRIAL, "revision": 1})

    def trip(self):
        for index, subject in enumerate(self.variant[:3], 1):
            decision = self.assign(f"CASE-{index}", subject)
            self.record(decision, f"REC-{index}", failed=index != 2)
        return self.report()

    def new_release(self, **adjustments):
        from domain.seed import PUBLISH
        return {**PUBLISH, "start_at": self.now, "end_before": self.now + 1000,
                "layer_revision": 2, "previous": 1, **adjustments}
