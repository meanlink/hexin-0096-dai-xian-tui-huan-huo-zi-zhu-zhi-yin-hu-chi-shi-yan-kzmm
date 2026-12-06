"""Versioned return instructions and the kiosk capabilities assumed by each card."""
from dataclasses import dataclass
import re
import time

from runtime.errors import BusinessError


REASONS = ("change-of-mind", "damaged", "wrong-item")
LOCALES = ("en", "zh", "es")


def epoch():
    return int(time.time())


def fail(detail, code="invalid_input", status=400):
    raise BusinessError(detail, status, code=code)


def ref(value, key):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z][A-Z0-9-]{1,39}", value):
        fail(f"{key} must be an uppercase reference")
    return value


def integer(value, key, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        fail(f"{key} must be in {minimum}..{maximum}")
    return value


def choice(value, key, choices):
    if value not in choices:
        fail(f"Unsupported {key}")
    return value


def phrase(value, key, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(ord(c) < 32 for c in value):
        fail(f"{key} must contain printable single-line text")
    return value.strip()


def selected_row(conn, statement, arg, label, code):
    row = conn.execute(statement, (arg,)).fetchone()
    if row is None:
        fail(f"Unknown {label}", code, 404)
    return row


@dataclass(frozen=True)
class StationInput:
    kiosk: str
    shop: str
    locale: str
    firmware: int
    layer: str

    @classmethod
    def read(cls, body):
        return cls(
            ref(body.get("kiosk"), "kiosk"),
            ref(body.get("shop"), "shop"),
            choice(body.get("locale"), "locale", LOCALES),
            integer(body.get("firmware"), "firmware", 1, 999),
            ref(body.get("layer"), "layer"),
        )


def station(conn, kiosk):
    return selected_row(conn, "SELECT * FROM kiosks WHERE kiosk=?", kiosk, "kiosk", "unknown_kiosk")


def enroll(conn, body, role):
    profile = StationInput.read(body)
    metadata = profile.kiosk, profile.shop, profile.locale, profile.firmware, profile.layer
    conn.execute("INSERT INTO kiosks VALUES(?,?,?,?,?,1,1) ON CONFLICT(kiosk) DO NOTHING", metadata)
    row = station(conn, profile.kiosk)
    if (row["shop"], row["locale"], row["firmware"], row["layer"]) != metadata[1:]:
        fail("Enrollment conflicts with the registered kiosk; use a capability update", "enrollment_conflict", 409)
    return dict(row)


def update(conn, body, role):
    kiosk = ref(body.get("kiosk"), "kiosk")
    firmware = integer(body.get("firmware"), "firmware", 1, 999)
    previous = integer(body.get("previous"), "previous", 1, 99999)
    available = body.get("enabled")
    if type(available) is not bool:
        fail("enabled must be a Boolean")
    row = station(conn, kiosk)
    if previous != row["revision"]:
        fail("Kiosk capability changed during maintenance", "stale_kiosk", 409)
    if firmware < row["firmware"]:
        fail("Firmware downgrade requires depot reprovisioning", "firmware_downgrade", 409)
    if (firmware, available) == (row["firmware"], row["enabled"]):
        return dict(row)
    conn.execute("UPDATE kiosks SET firmware=?, enabled=?, revision=revision+1 WHERE kiosk=?",
                 (firmware, int(available), kiosk))
    return dict(station(conn, kiosk))


def get_card(conn, code):
    return selected_row(conn, "SELECT * FROM cards WHERE card=?", code, "instruction card", "unknown_card")


def issue_card(conn, body, role):
    identifier = ref(body.get("card"), "card")
    locale = choice(body.get("locale"), "locale", LOCALES)
    reason = choice(body.get("reason"), "reason", REASONS)
    firmware = integer(body.get("minimum_firmware"), "minimum_firmware", 1, 999)
    title = phrase(body.get("title"), "title", 80)
    line = phrase(body.get("instruction"), "instruction", 240)
    params = identifier, locale, reason, firmware, title, line
    conn.execute("INSERT INTO cards VALUES(?,?,?,?,?,?,NULL) ON CONFLICT(card) DO NOTHING", params)
    row = get_card(conn, identifier)
    if tuple(row)[:-1] != params:
        fail("Instruction content requires a new card code", "immutable_card", 409)
    return dict(row)


def baseline(conn, body, role):
    code = ref(body.get("card"), "card")
    card = get_card(conn, code)
    if card["retired"] or card["minimum_firmware"] != 1:
        fail("Default instructions must work on all enrolled firmware", "baseline_incompatible", 409)
    conn.execute("""
        INSERT INTO baselines VALUES(?,?,?)
        ON CONFLICT(locale,reason) DO UPDATE SET card=excluded.card
    """, (card["locale"], card["reason"], code))
    return dict(card)


def standard(conn, locale, reason):
    row = conn.execute(
        "SELECT c.* FROM baselines b JOIN cards c ON c.card=b.card WHERE b.locale=? AND b.reason=?",
        (locale, reason),
    ).fetchone()
    if row is None:
        fail("Shop has no safe return card for this locale and reason", "manual_assistance", 409)
    return row


def withdraw(conn, body, role):
    code = ref(body.get("card"), "card")
    report = ref(body.get("withdrawal"), "withdrawal")
    card = get_card(conn, code)
    if conn.execute("SELECT 1 FROM baselines WHERE card=?", (code,)).fetchone() is not None:
        fail("Install a replacement baseline before withdrawal", "active_baseline", 409)
    if card["retired"] and card["retired"] != report:
        fail("Instruction card already withdrawn under another reference", "already_withdrawn", 409)
    conn.execute("UPDATE cards SET retired=? WHERE card=?", (report, code))
    return dict(get_card(conn, code))


def profile(conn, body, role):
    kiosk = ref(body.get("kiosk"), "kiosk")
    row = station(conn, kiosk)
    defaults = conn.execute(
        "SELECT reason,card FROM baselines WHERE locale=? ORDER BY reason", (row["locale"],),
    )
    return {"kiosk": dict(row), "defaults": [dict(item) for item in defaults]}
