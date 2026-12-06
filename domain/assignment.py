"""Stable exclusive traffic decisions with signed, short-lived rendering capabilities."""
from hashlib import blake2b, sha256
from hmac import compare_digest, new as mac
import json

from domain import breaker, experiments, kiosks
from domain.kiosks import fail, ref
from runtime import auth


GRANT_SECONDS = 90


def secret_hash(prefix, text):
    return mac(auth.key(), f"{prefix}:{text}".encode(), sha256).hexdigest()


def stable_bucket(value, salt):
    payload = json.dumps([salt, value], ensure_ascii=False, separators=(",", ":")).encode()
    return int.from_bytes(blake2b(payload, digest_size=8).digest(), "big") % 10000


def visit_key(body, layer):
    if body.get("consent") is not True:
        return None, "no_measurement_consent"
    value = body.get("visit")
    if not isinstance(value, str) or not 8 <= len(value) <= 64 or not value.isascii() or not value.isalnum():
        return None, "malformed_visit"
    return secret_hash(layer, value), None


def decide(conn, station, reason, visitor, degraded, timestamp):
    default = kiosks.standard(conn, station["locale"], reason)
    layer = experiments.layer_row(conn, station["layer"])
    if layer["status"] != "open":
        return default, "baseline", None, None, "layer_stopped"
    if degraded:
        return default, "baseline", None, None, degraded
    bucket = stable_bucket(visitor, layer["salt"])
    trial = experiments.lane_for(conn, layer["layer"], bucket, timestamp)
    if trial is None:
        return default, "baseline", None, None, "no_live_slice"
    guard = breaker.current(conn, trial["experiment"], trial["revision"])
    if guard["tripped_at"] is not None:
        return default, "baseline", None, None, "breaker_open"
    arm_salt = f"{layer['salt']}:{trial['experiment']}:arm"
    arm = "variant" if stable_bucket(visitor, arm_salt) < trial["variant_pct"] else "control"
    card = kiosks.get_card(conn, trial["variant_card"] if arm == "variant" else trial["control_card"])
    if card["retired"] or card["locale"] != station["locale"] or card["reason"] != reason:
        return default, "baseline", None, None, "instruction_unavailable"
    if card["minimum_firmware"] > station["firmware"]:
        return default, "baseline", None, None, "unsupported_card_format"
    return card, arm, trial, guard, "allocated"


def authorized_card(conn, row, timestamp):
    profile = kiosks.station(conn, row["kiosk"])
    card = kiosks.get_card(conn, row["card"])
    if not profile["enabled"] or profile["revision"] != row["kiosk_revision"] or card["retired"]:
        return False
    if row["arm"] == "baseline":
        default = kiosks.standard(conn, profile["locale"], row["reason"])
        return card["card"] == default["card"]
    scheme = experiments.resolve(conn, row["experiment"], row["experiment_revision"])
    layer = experiments.layer_row(conn, row["layer"])
    state = breaker.current(conn, scheme["experiment"], scheme["revision"])
    if not (
        layer["status"] == "open" and scheme["state"] == "live"
        and scheme["start_at"] <= timestamp < scheme["end_before"]
    ):
        return False
    recovery = breaker.by_attempt(conn, row["attempt"])
    if recovery is not None:
        # A cooled repair trial is the one dispatch allowed to render while the
        # breaker is still tripped; it is fenced to its own generation.
        return (
            recovery["state"] == "pending" and recovery["kiosk"] == row["kiosk"]
            and recovery["generation"] == row["breaker_generation"] == state["generation"]
        )
    return state["tripped_at"] is None and row["breaker_generation"] == state["generation"]


def credential(row):
    facts = [row[key] for key in ("attempt", "kiosk", "kiosk_revision", "card", "experiment",
                                  "experiment_revision", "breaker_generation", "expires_before")]
    return secret_hash("render-grant", json.dumps(facts, separators=(",", ":")))


def verify_credential(row, supplied):
    if not isinstance(supplied, str) or len(supplied) != 64 or not supplied.isascii():
        fail("Render grant is malformed", "invalid_grant", 403)
    if not compare_digest(supplied, credential(row)):
        fail("Render grant does not identify the signed card", "invalid_grant", 403)


def stored(conn, attempt):
    return conn.execute("SELECT * FROM dispatches WHERE attempt=?", (attempt,)).fetchone()


def public(conn, row):
    card = kiosks.get_card(conn, row["card"])
    return {"attempt": row["attempt"],
            "card": {name: card[name] for name in ("card", "locale", "reason", "title", "instruction")},
            "arm": row["arm"], "experiment": row["experiment"], "revision": row["experiment_revision"],
            "decision": row["decision"], "expires_before": row["expires_before"], "grant": credential(row)}


def assign(conn, body, role):
    attempt = ref(body.get("attempt"), "attempt")
    station = kiosks.station(conn, ref(body.get("kiosk"), "kiosk"))
    reason = kiosks.choice(body.get("reason"), "reason", kiosks.REASONS)
    if not station["enabled"]:
        fail("Kiosk is closed for maintenance", "kiosk_disabled", 409)
    visitor, degraded = visit_key(body, station["layer"])
    fingerprint = secret_hash("dispatch-input", json.dumps([station["kiosk"], reason, visitor, degraded]))
    now = kiosks.epoch()
    existing = stored(conn, attempt)
    if existing:
        if existing["fingerprint"] != fingerprint:
            fail("Attempt reference already belongs to another visit or reason", "attempt_reuse", 409)
        if now >= existing["expires_before"] or not authorized_card(conn, existing, now):
            fail("Old dispatch grant is no longer current; use a fresh attempt", "stale_grant", 409)
        return public(conn, existing)
    card, arm, trial, guard, decision = decide(conn, station, reason, visitor, degraded, now)
    ends = min(now + GRANT_SECONDS, trial["end_before"]) if trial else now + GRANT_SECONDS
    conn.execute("INSERT INTO dispatches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (attempt, fingerprint, station["kiosk"], station["revision"], station["layer"],
                  visitor, reason, card["card"], arm, trial["experiment"] if trial else None,
                  trial["revision"] if trial else None, guard["generation"] if guard else None,
                  now, ends, decision))
    return public(conn, stored(conn, attempt))


def inspect_attempt(conn, body, role):
    attempt = ref(body.get("attempt"), "attempt")
    row = stored(conn, attempt)
    if row is None:
        fail("Attempt is unknown", "unknown_attempt", 404)
    info = {name: row[name] for name in ("attempt", "kiosk", "kiosk_revision", "layer", "reason", "card",
                                      "arm", "experiment", "experiment_revision", "decision", "expires_before")}
    timestamp = kiosks.epoch()
    info["currently_dispatchable"] = timestamp < row["expires_before"] and authorized_card(conn, row, timestamp)
    return info


def confirm_render(conn, body, role):
    attempt = ref(body.get("attempt"), "attempt")
    kiosk = ref(body.get("kiosk"), "kiosk")
    issued = stored(conn, attempt)
    if issued is None:
        fail("Attempt is unknown", "unknown_attempt", 404)
    if issued["kiosk"] != kiosk:
        fail("Instruction belongs to a different kiosk", "wrong_kiosk", 403)
    verify_credential(issued, body.get("grant"))
    now = kiosks.epoch()
    if now < issued["assigned_at"] or now >= issued["expires_before"] or not authorized_card(conn, issued, now):
        fail("Dispatch no longer authorizes rendering", "stale_grant", 409)
    if conn.execute("SELECT 1 FROM return_receipts WHERE attempt=?", (attempt,)).fetchone():
        fail("Kiosk already reported a terminal render outcome", "receipt_complete", 409)
    return {"attempt": attempt, "kiosk": kiosk, "card": issued["card"],
            "render_allowed": True, "expires_before": issued["expires_before"]}
