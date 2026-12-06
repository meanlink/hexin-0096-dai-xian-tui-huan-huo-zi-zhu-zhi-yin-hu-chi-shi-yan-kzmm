"""Bind an actual terminal render outcome to the signed instruction decision."""
from domain import assignment, breaker, experiments, kiosks
from domain.kiosks import fail, ref


FAILURES = ("layout", "format", "render-timeout", "printer-offline")


def classify(conn, choice, now):
    if now < choice["assigned_at"] or now >= choice["expires_before"]:
        return "late"
    if not assignment.authorized_card(conn, choice, now):
        return "invalidated"
    if choice["arm"] == "baseline":
        return "baseline"
    return "usable"


def receipt_row(conn, receipt):
    return kiosks.selected_row(conn, "SELECT * FROM return_receipts WHERE receipt=?", receipt,
                               "return receipt", "unknown_receipt")


def payload(body, expected):
    event = kiosks.choice(body.get("event"), "event", ("displayed", "render-failed"))
    if event == "displayed":
        card = ref(body.get("rendered_card"), "rendered_card")
        if card != expected:
            fail("Receipt names a different card from the selected instruction", "wrong_card", 409)
        if body.get("cause") is not None:
            fail("Display success cannot carry a failure cause")
        return event, card, None
    if body.get("rendered_card") is not None:
        fail("Render failure cannot attest to a displayed card")
    return event, None, kiosks.choice(body.get("cause"), "cause", FAILURES)


def record(conn, body, role):
    receipt = ref(body.get("receipt"), "receipt")
    attempt = ref(body.get("attempt"), "attempt")
    kiosk = ref(body.get("kiosk"), "kiosk")
    decision = assignment.stored(conn, attempt)
    if decision is None:
        fail("Attempt is unknown", "unknown_attempt", 404)
    if kiosk != decision["kiosk"]:
        fail("Receipt does not come from the granted kiosk", "wrong_kiosk", 403)
    assignment.verify_credential(decision, body.get("grant"))
    event, card, reason = payload(body, decision["card"])
    existing = conn.execute("""
        SELECT * FROM return_receipts WHERE receipt=? OR attempt=? ORDER BY receipt
    """, (receipt, attempt)).fetchall()
    if existing:
        if len(existing) != 1 or (
            existing[0]["receipt"], existing[0]["attempt"], existing[0]["rendered_card"],
            existing[0]["event"], existing[0]["cause"]
        ) != (receipt, attempt, card, event, reason):
            fail("A different terminal outcome is already recorded for this receipt or attempt", "receipt_collision", 409)
        return describe(conn, existing[0], decision)

    now = kiosks.epoch()
    metric = classify(conn, decision, now)
    conn.execute("INSERT INTO return_receipts VALUES(?,?,?,?,?,?,?)",
                 (receipt, attempt, card, event, reason, now, metric))
    trial = breaker.by_attempt(conn, decision["attempt"])
    if trial is not None:
        breaker.settle_outcome(conn, trial, event, metric, now)
    elif metric == "usable" and decision["arm"] == "variant":
        trial_scheme = experiments.resolve(conn, decision["experiment"], decision["experiment_revision"])
        breaker.apply(conn, trial_scheme, now)
    return describe(conn, receipt_row(conn, receipt), decision)


def describe(conn, received, decision):
    answer = {**dict(received), "expected_card": decision["card"], "arm": decision["arm"],
              "experiment": decision["experiment"], "revision": decision["experiment_revision"]}
    if decision["experiment"]:
        state = breaker.current(conn, decision["experiment"], decision["experiment_revision"])
        answer["breaker_tripped"] = state["tripped_at"] is not None
    return answer


def single(conn, body, role):
    entry = receipt_row(conn, ref(body.get("receipt"), "receipt"))
    return describe(conn, entry, assignment.stored(conn, entry["attempt"]))


def reconciliation(conn, body, role):
    kiosk = ref(body.get("kiosk"), "kiosk")
    kiosks.station(conn, kiosk)
    now = kiosks.epoch()
    hours = kiosks.integer(body.get("hours", 4), "hours", 1, 72)
    events = conn.execute("""
        SELECT r.metric_status,r.event,COUNT(*) AS total FROM return_receipts r
        JOIN dispatches d ON r.attempt=d.attempt WHERE d.kiosk=? AND r.recorded_at>=?
        GROUP BY r.metric_status,r.event ORDER BY r.metric_status,r.event
    """, (kiosk, now - hours * 3600))
    result = [dict(item) for item in events]
    missing = conn.execute("""
        SELECT d.attempt,d.card,d.arm,d.expires_before FROM dispatches d
        LEFT JOIN return_receipts r ON r.attempt=d.attempt
        WHERE d.kiosk=? AND d.assigned_at>=? AND d.expires_before<=? AND r.attempt IS NULL
        ORDER BY d.expires_before DESC,d.attempt LIMIT 100
    """, (kiosk, now - hours * 3600, now))
    overdue = [dict(item) for item in missing]
    return {"kiosk": kiosk, "hours": hours, "receipt_counts": result, "unconfirmed_expired": overdue}
