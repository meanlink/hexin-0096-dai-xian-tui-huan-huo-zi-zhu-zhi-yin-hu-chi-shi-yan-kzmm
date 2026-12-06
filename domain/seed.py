"""Fixtures and a portable replay for library-style return kiosks at a small retailer."""
from domain import assignment, kiosks
from domain.commands import OPERATIONS

LAYER = "RETURNS"
TRIAL = "QUICK-BAG"
SALT = "quay-retailer-kiosk-returns"
STATION = {"kiosk": "STATION-WEST", "shop": "QUAY-WEST", "firmware": 5, "locale": "en", "layer": LAYER}
CONTROL = {"card": "RET-PLAIN-V1", "locale": "en", "reason": "change-of-mind", "minimum_firmware": 1,
           "title": "Return this item", "instruction": "Put the item in a tote and scan the tote number."}
VARIANT = {**CONTROL, "card": "RET-QUICK-V1", "minimum_firmware": 4,
           "title": "Choose a tote first", "instruction": "Scan an empty tote before placing the item inside."}
ASK = {"kiosk": STATION["kiosk"], "reason": CONTROL["reason"], "consent": True}
PUBLISH = {
    "experiment": TRIAL, "layer": LAYER, "layer_revision": 1, "previous": 0, "lower_bucket": 0,
    "upper_bucket": 10000, "variant_basis": 5500, "control_card": CONTROL["card"],
    "variant_card": VARIANT["card"], "min_samples": 3, "failure_basis": 6666, "window_seconds": 180,
}


def run(conn, command, body, role="admin"):
    handler, roles = OPERATIONS[command]
    if role not in roles:
        kiosks.fail("Role not permitted for fixture operation", "forbidden", 403)
    return handler(conn, body, role)


def seed(conn):
    if conn.execute("SELECT 1 FROM service_metadata WHERE name='demo:returns'").fetchone() is None:
        now = kiosks.epoch()
        run(conn, "create-layer", {"layer": LAYER, "salt": SALT})
        run(conn, "register-kiosk", STATION)
        run(conn, "register-kiosk", {**STATION, "kiosk": "STATION-EAST", "shop": "QUAY-EAST", "firmware": 2})
        for item in (CONTROL, VARIANT,
                     {**CONTROL, "card": "RET-DAMAGE-V1", "reason": "damaged",
                      "title": "Ask at the staffed counter", "instruction": "Bring the damaged item to store service."}):
            run(conn, "publish-card", item)
        run(conn, "set-baseline", {"card": CONTROL["card"]})
        run(conn, "set-baseline", {"card": "RET-DAMAGE-V1"})
        run(conn, "publish-slice", {**PUBLISH, "start_at": now - 60, "end_before": now + 14 * 86400})
        conn.execute("INSERT INTO service_metadata VALUES('demo:returns','installed')")
    return {"layer": LAYER, "experiment": TRIAL, "kiosk": STATION["kiosk"]}


def visits(arm, count=3):
    target = arm == "variant"
    pool = []
    for idx in range(1, 1000):
        candidate = f"ANONVISIT{idx:04}"
        guest, _ = assignment.visit_key({"visit": candidate, "consent": True}, LAYER)
        if (assignment.stable_bucket(guest, f"{SALT}:{TRIAL}:arm") < PUBLISH["variant_basis"]) == target:
            pool.append(candidate)
        if len(pool) == count:
            return pool
    raise RuntimeError("Unable to derive the deterministic replay visits")


def receipt_for(dispatch, receipt, *, failed=False, kiosk=STATION["kiosk"]):
    body = {"receipt": receipt, "attempt": dispatch["attempt"], "kiosk": kiosk, "grant": dispatch["grant"]}
    return {**body, "event": "render-failed", "cause": "layout"} if failed else {
        **body, "event": "displayed", "rendered_card": dispatch["card"]["card"],
    }


def demo(conn):
    dirty = run(conn, "choose-instruction", {**ASK, "visit": "broken/scan", "attempt": "DEMO-DIRTY"}, "viewer")
    first = run(conn, "choose-instruction", {**ASK, "visit": visits("control", 1)[0], "attempt": "DEMO-CTRL"}, "viewer")
    exposure = run(conn, "report-render", receipt_for(first, "DEMO-RCPT-CTRL"), "operator")
    ledgers = []
    for index, guest in enumerate(visits("variant"), 1):
        dispatched = run(conn, "choose-instruction", {**ASK, "visit": guest, "attempt": f"DEMO-AB-{index}"}, "viewer")
        ledgers.append(run(conn, "report-render", receipt_for(dispatched, f"DEMO-RCPT-{index}", failed=True),
                            "operator"))
    fallback = run(conn, "choose-instruction", {**ASK, "visit": visits("variant")[0], "attempt": "DEMO-SAFE"}, "viewer")
    return {"dirty_visit": dirty, "control_exposure": exposure, "variant_outcomes": ledgers,
            "safe_card": fallback, "guard": run(conn, "breaker-report", {"experiment": TRIAL, "revision": 1})}
