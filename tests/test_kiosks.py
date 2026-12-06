from domain.seed import CONTROL, STATION, VARIANT
from tests import KioskCase


class KioskRegistryTests(KioskCase):
    def test_station_enrollment_cannot_replace_location(self):
        self.refuses("register-kiosk", {**STATION, "shop": "ANOTHER"}, "enrollment_conflict")

    def test_live_card_wording_is_immutable(self):
        self.refuses("publish-card", {**VARIANT, "instruction": "Scan last."}, "immutable_card")

    def test_nonportable_card_cannot_be_the_safe_baseline(self):
        self.refuses("set-baseline", {"card": VARIANT["card"]}, "baseline_incompatible")

    def test_sole_safe_baseline_cannot_be_withdrawn(self):
        self.refuses("withdraw-card", {"card": CONTROL["card"], "withdrawal": "CTRL-STOP"}, "active_baseline")

    def test_firmware_downgrade_or_stale_update_is_rejected(self):
        request = {"kiosk": STATION["kiosk"], "previous": 1, "firmware": 4, "enabled": True}
        self.refuses("update-kiosk", request, "firmware_downgrade", "operator")
        accepted = self.call("update-kiosk", {**request, "firmware": 6}, "operator")
        self.assertEqual(accepted["revision"], 2)
        self.refuses("update-kiosk", {**request, "firmware": 7}, "stale_kiosk", "operator")

    def test_kiosk_profile_only_reads_its_locale_defaults(self):
        result = self.call("kiosk-profile", {"kiosk": STATION["kiosk"]}, "operator")
        self.assertEqual({card["reason"] for card in result["defaults"]}, {"change-of-mind", "damaged"})

    def test_new_baseline_requires_current_locale_and_sustains_withdrawal(self):
        new_card = {**CONTROL, "card": "RET-PLAIN-V2", "title": "Tag the tote for return"}
        self.call("publish-card", new_card)
        self.call("set-baseline", {"card": new_card["card"]})
        older = self.call("withdraw-card", {"card": CONTROL["card"], "withdrawal": "WORN-UX"})
        self.assertEqual(older["retired"], "WORN-UX")
        selected = self.assign("BASELINE-2", consent=False)
        self.assertEqual(selected["card"]["card"], new_card["card"])
