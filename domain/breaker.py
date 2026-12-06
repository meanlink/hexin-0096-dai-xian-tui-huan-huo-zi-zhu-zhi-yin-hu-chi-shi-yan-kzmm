"""Variant render-failure circuit breaker with repair-order recovery trials."""
from hashlib import sha256
import json

from domain import experiments, kiosks
from domain.kiosks import fail, integer, ref


def current(conn, experiment, revision):
    state = conn.execute("SELECT * FROM breaker_states WHERE experiment=? AND revision=?",
                         (experiment, revision)).fetchone()
    if state is None:
        return {"experiment": experiment, "revision": revision, "generation": 1, "tripped_at": None,
                "total_at_trip": None, "failures_at_trip": None}
    return dict(state)


def sample(conn, scheme, generation, now, arm):
    floor = now - scheme["window_seconds"] + 1
    return conn.execute("""
        SELECT COUNT(*) AS visits, COALESCE(SUM(failed),0) AS failed
        FROM (
            SELECT d.visit_hash,
                   MAX(CASE WHEN r.event='render-failed' THEN 1 ELSE 0 END) AS failed
            FROM return_receipts r JOIN dispatches d ON r.attempt=d.attempt
            WHERE d.experiment=? AND d.experiment_revision=? AND d.arm=?
              AND d.breaker_generation=? AND r.metric_status='usable'
              AND r.recorded_at BETWEEN ? AND ?
              AND d.attempt NOT IN (SELECT attempt FROM breaker_trials)
            GROUP BY d.visit_hash
        )
    """, (scheme["experiment"], scheme["revision"], arm, generation, floor, now)).fetchone()


def apply(conn, scheme, now):
    snapshot = current(conn, scheme["experiment"], scheme["revision"])
    generation = snapshot["generation"]
    if snapshot["tripped_at"] is not None:
        return snapshot
    votes = sample(conn, scheme, generation, now, "variant")
    if votes["visits"] < scheme["min_samples"] or votes["failed"] * 10000 < (
        scheme["max_fail_basis"] * votes["visits"]
    ):
        return snapshot
    conn.execute("""
        INSERT INTO breaker_states VALUES(?,?,?,?,?,?)
        ON CONFLICT(experiment,revision) DO UPDATE SET
            tripped_at=excluded.tripped_at,total_at_trip=excluded.total_at_trip,
            failures_at_trip=excluded.failures_at_trip
    """, (scheme["experiment"], scheme["revision"], generation, now, votes["visits"], votes["failed"]))
    conn.execute("INSERT INTO breaker_transitions VALUES(?,?,?,'trip',?,NULL)",
                 (scheme["experiment"], scheme["revision"], generation, now))
    return current(conn, scheme["experiment"], scheme["revision"])


def generation_trials(conn, experiment, revision, generation):
    return conn.execute("""
        SELECT * FROM breaker_trials WHERE experiment=? AND revision=? AND generation=?
        ORDER BY trial
    """, (experiment, revision, generation)).fetchall()


def by_attempt(conn, attempt):
    return conn.execute("SELECT * FROM breaker_trials WHERE attempt=?", (attempt,)).fetchone()


def latest(conn, experiment, revision):
    return conn.execute("""
        SELECT * FROM breaker_trials WHERE experiment=? AND revision=?
        ORDER BY generation DESC, trial DESC LIMIT 1
    """, (experiment, revision)).fetchone()


OUTCOME = {
    "pending": "trial_pending",
    "passed": "trial_passed",
    "failed": "trial_failed",
    "timed_out": "trial_timed_out",
}


def details(conn, row):
    if row is None:
        return None
    selection = json.loads(row["selection"])
    return {
        "experiment": row["experiment"], "revision": row["revision"], "generation": row["generation"],
        "trial": row["trial"], "kiosk": row["kiosk"], "firmware": row["firmware"], "attempt": row["attempt"],
        "card": row["card"], "work_order": row["work_order"], "chosen_at": row["chosen_at"],
        "expires_before": row["expires_before"], "state": row["state"], "settled_at": row["settled_at"],
        "selection": selection, "unverified": selection["unverified"],
    }


def settle_expired(conn, experiment, revision, now):
    """Close pending trials whose rendering permit elapsed without an outcome."""
    for row in conn.execute("""
        SELECT * FROM breaker_trials WHERE experiment=? AND revision=? AND state='pending'
    """, (experiment, revision)).fetchall():
        if now >= row["expires_before"]:
            conn.execute("""
                UPDATE breaker_trials SET state='timed_out', settled_at=?
                WHERE experiment=? AND revision=? AND generation=? AND trial=?
            """, (now, experiment, revision, row["generation"], row["trial"]))


def settle_outcome(conn, row, event, metric, now):
    """Attach the recovered kiosk's report to the repair order it belongs to.

    Only a display success inside the permit restores dispatch; a failure, a
    timeout, or a late record leaves the breaker stopped and never opens a new trial.
    """
    if row["state"] != "pending":
        return
    name, revision, generation, trial = row["experiment"], row["revision"], row["generation"], row["trial"]
    if metric == "usable" and event == "displayed":
        conn.execute("""
            UPDATE breaker_trials SET state='passed', settled_at=?
            WHERE experiment=? AND revision=? AND generation=? AND trial=?
        """, (now, name, revision, generation, trial))
        conn.execute("INSERT INTO breaker_transitions VALUES(?,?,?,'reset',?,?)",
                     (name, revision, generation, now, row["work_order"]))
        conn.execute("""
            UPDATE breaker_states SET generation=generation+1, tripped_at=NULL,
                                      total_at_trip=NULL, failures_at_trip=NULL
            WHERE experiment=? AND revision=?
        """, (name, revision))
        return
    state = "timed_out" if metric == "late" else "failed"
    conn.execute("""
        UPDATE breaker_trials SET state=?, settled_at=?
        WHERE experiment=? AND revision=? AND generation=? AND trial=?
    """, (state, now, name, revision, generation, trial))


def _kiosk_stats(conn, scheme, generation):
    return {
        row["kiosk"]: {"visits": row["visits"], "failures": row["failures"],
                       "white_screens": row["white_screens"]}
        for row in conn.execute("""
            SELECT d.kiosk AS kiosk, COUNT(*) AS visits,
                   SUM(CASE WHEN r.event='render-failed' THEN 1 ELSE 0 END) AS failures,
                   SUM(CASE WHEN r.event='render-failed' AND r.cause='layout' THEN 1 ELSE 0 END) AS white_screens
            FROM dispatches d JOIN return_receipts r ON r.attempt=d.attempt
            WHERE d.experiment=? AND d.experiment_revision=? AND d.arm='variant'
              AND d.breaker_generation=?
              AND d.attempt NOT IN (SELECT attempt FROM breaker_trials)
            GROUP BY d.kiosk
        """, (scheme["experiment"], scheme["revision"], generation))
    }


def _firmware_stats(conn, scheme):
    return {
        row["firmware"]: {"visits": row["visits"], "failures": row["failures"],
                          "white_screens": row["white_screens"]}
        for row in conn.execute("""
            SELECT k.firmware AS firmware, COUNT(*) AS visits,
                   SUM(CASE WHEN r.event='render-failed' THEN 1 ELSE 0 END) AS failures,
                   SUM(CASE WHEN r.event='render-failed' AND r.cause='layout' THEN 1 ELSE 0 END) AS white_screens
            FROM dispatches d JOIN return_receipts r ON r.attempt=d.attempt
            JOIN kiosks k ON k.kiosk=d.kiosk
            WHERE d.experiment=? AND d.arm='variant'
              AND d.attempt NOT IN (SELECT attempt FROM breaker_trials)
            GROUP BY k.firmware
        """, (scheme["experiment"],))
    }


def _basis(stats):
    return stats["white_screens"] * 10000 // stats["visits"] if stats["visits"] else None


def choose(conn, scheme, card, generation):
    """Pick an enabled kiosk able to render the trial card.

    The shop manager's goals are ranked: stay with the least customer disruption
    first (lowest previous-generation white-screen basis), then re-test the
    firmware that logged the most white screens when that kiosk is equally safe.
    The returned selection records which goal was met and which was missed.
    """
    candidates = conn.execute("""
        SELECT * FROM kiosks WHERE layer=? AND enabled=1 AND locale=? AND firmware>=?
        ORDER BY kiosk
    """, (scheme["layer"], card["locale"], card["minimum_firmware"])).fetchall()
    if not candidates:
        fail("No enabled kiosk in this layer can render the trial card", "no_recovery_kiosk", 409)
    previous = _kiosk_stats(conn, scheme, generation)
    firmware = _firmware_stats(conn, scheme)
    empty = {"visits": 0, "failures": 0, "white_screens": 0}
    failing = [value for value in firmware if firmware[value]["white_screens"] > 0]
    worst = max(failing, key=lambda value: (firmware[value]["white_screens"], value)) if failing else None
    candidate_firmwares = {item["firmware"] for item in candidates}

    def ranked(item):
        stats = previous.get(item["kiosk"], empty)
        basis = _basis(stats)
        return (0 if basis is not None else 1, basis if basis is not None else 0,
                0 if worst is not None and item["firmware"] == worst else 1, item["kiosk"])

    chosen = min(candidates, key=ranked)
    stats = previous.get(chosen["kiosk"], empty)
    basis = _basis(stats)
    measured = [_basis(previous[item["kiosk"]]) for item in candidates if previous.get(item["kiosk"])]
    minimum = min(measured) if measured else None
    low_verified = basis is not None and basis == minimum
    retested = worst is not None and chosen["firmware"] == worst
    unverified = []
    if basis is None:
        unverified.append("chosen kiosk had no previous-generation receipts, so its white-screen "
                          "rate could not be confirmed low")
    elif not low_verified:
        unverified.append("chosen kiosk did not have the lowest measured white-screen rate")
    if worst is not None and not retested:
        unverified.append(f"firmware {worst} logged {firmware[worst]['white_screens']} white screens "
                          "in this experiment but was not retested")
    if worst is not None and worst not in candidate_firmwares:
        unverified.append(f"firmware {worst} has no enabled kiosk able to render the trial card")
    selection = {
        "kiosk": chosen["kiosk"],
        "firmware": chosen["firmware"],
        "criteria": {
            "low_white_screen_rate": {
                "previous_generation": generation,
                "chosen_basis": basis,
                "lowest_measured_basis": minimum,
                "verified": low_verified,
            },
            "retest_worst_firmware": {
                "firmware": worst,
                "white_screens": firmware[worst]["white_screens"] if worst is not None else None,
                "verified": retested,
            },
        },
        "unverified": unverified,
        "candidates": [
            {"kiosk": item["kiosk"], "firmware": item["firmware"],
             "visits": previous.get(item["kiosk"], {}).get("visits", 0),
             "failures": previous.get(item["kiosk"], {}).get("failures", 0),
             "white_screens": previous.get(item["kiosk"], {}).get("white_screens", 0),
             "basis": _basis(previous.get(item["kiosk"], empty))}
            for item in candidates
        ],
        "firmware_history": [
            {"firmware": value, "visits": firmware[value]["visits"], "failures": firmware[value]["failures"],
             "white_screens": firmware[value]["white_screens"]}
            for value in sorted(firmware)
        ],
    }
    return chosen, selection


def _reply(conn, row, include_dispatch):
    from domain import assignment
    answer = details(conn, row)
    if include_dispatch:
        answer["dispatch"] = assignment.public(conn, assignment.stored(conn, row["attempt"]))
    return answer


def start(conn, body, role):
    """Cooled reset by repair order: choose one kiosk for this generation's only trial.

    Concurrent repair orders for the same generation never each get a trial; the
    losers receive the same receipt with standard cards continuing.
    """
    from domain import assignment
    name = ref(body.get("experiment"), "experiment")
    revision = integer(body.get("revision"), "revision", 1, 100000)
    previous = integer(body.get("previous_generation"), "previous_generation", 1, 100000)
    work_order = ref(body.get("verification", body.get("work_order")), "verification")
    scheme = experiments.resolve(conn, name, revision)
    layer = experiments.layer_row(conn, scheme["layer"])
    now = kiosks.epoch()
    settle_expired(conn, name, revision, now)
    state = current(conn, name, revision)
    if layer["status"] != "open" or scheme["state"] != "live" or not scheme["start_at"] <= now < scheme["end_before"]:
        fail("Only an active experiment can reset render failures", "not_live", 409)
    if state["generation"] != previous or state["tripped_at"] is None:
        fail("Breaker no longer has the tripped generation", "stale_breaker", 409)
    if now - state["tripped_at"] < min(60, scheme["window_seconds"]):
        fail("Wait until the previous render window cools", "cooling_off", 409)
    existing = generation_trials(conn, name, revision, previous)
    if existing:
        held = existing[0]
        answer = {"breaker": state, "standard_cards": True, "outcome": OUTCOME[held["state"]],
                  "requested_work_order": work_order, "trial": _reply(conn, held, held["work_order"] == work_order)}
        if held["work_order"] != work_order:
            answer["note"] = "This generation already used its single recovery trial"
        return answer
    if conn.execute("SELECT 1 FROM breaker_trials WHERE work_order=?", (work_order,)).fetchone():
        fail("Repair order was already used for another recovery trial", "work_order_reused", 409)
    card = kiosks.get_card(conn, scheme["variant_card"])
    if card["retired"]:
        fail("Trial card was withdrawn before the breaker could be reset", "trial_card_unavailable", 409)
    candidate, selection = choose(conn, scheme, card, previous)
    attempt = "RECOVERY-" + sha256(
        f"{name}:{revision}:{previous}:{work_order}".encode()
    ).hexdigest()[:16].upper()
    fingerprint = assignment.secret_hash(
        "recovery-trial", f"{name}:{revision}:{previous}:{candidate['kiosk']}:{card['card']}"
    )
    expires = min(now + assignment.GRANT_SECONDS, scheme["end_before"])
    conn.execute("INSERT INTO dispatches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (attempt, fingerprint, candidate["kiosk"], candidate["revision"], scheme["layer"],
                  None, card["reason"], card["card"], "variant", name, revision, previous,
                  now, expires, "recovery_trial"))
    conn.execute("INSERT INTO breaker_trials VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (name, revision, previous, 1, candidate["kiosk"], candidate["firmware"],
                  candidate["revision"], attempt, work_order, card["card"], now, expires, "pending", None,
                  json.dumps(selection, ensure_ascii=False, sort_keys=True, separators=(",", ":"))))
    row = conn.execute("SELECT * FROM breaker_trials WHERE attempt=?", (attempt,)).fetchone()
    return {"breaker": state, "standard_cards": True, "outcome": "trial_pending",
            "requested_work_order": work_order, "trial": _reply(conn, row, True)}


def report(conn, body, role):
    name = ref(body.get("experiment"), "experiment")
    revision = integer(body.get("revision"), "revision", 1, 100000)
    scheme = experiments.resolve(conn, name, revision)
    now = kiosks.epoch()
    settle_expired(conn, name, revision, now)
    state = current(conn, name, revision)
    history = conn.execute("""
        SELECT generation,direction,timestamp,witness FROM breaker_transitions
        WHERE experiment=? AND revision=? ORDER BY generation,timestamp
    """, (name, revision))
    return {"breaker": state, "variant": dict(sample(conn, scheme, state["generation"], now, "variant")),
            "control": dict(sample(conn, scheme, state["generation"], now, "control")),
            "recovery": details(conn, latest(conn, name, revision)),
            "transitions": [dict(row) for row in history]}


def readiness(conn, body, role):
    """Explain whether the current guard is collecting enough usable traffic."""
    report_data = report(conn, body, role)
    state = report_data["breaker"]
    scheme = experiments.resolve(conn, state["experiment"], state["revision"])
    remaining = None
    if state["tripped_at"] is not None:
        remaining = max(0, min(60, scheme["window_seconds"]) - (kiosks.epoch() - state["tripped_at"]))
    trial = report_data["recovery"]
    variant = report_data["variant"]
    visits = variant["visits"]
    if state["tripped_at"] is not None and trial is not None and trial["generation"] == state["generation"]:
        mode = {"pending": "recovery_trial_pending", "failed": "recovery_trial_failed",
                "timed_out": "recovery_trial_timed_out"}[trial["state"]]
    elif state["tripped_at"] is not None:
        mode = "cooling_off" if remaining else "awaiting_reset"
    elif visits < scheme["min_samples"]:
        mode = "warming_up"
    else:
        mode = "monitoring"
    return {
        "experiment": state["experiment"],
        "generation": state["generation"],
        "mode": mode,
        "usable_variant_visits": visits,
        "failing_variant_visits": variant["failed"],
        "additional_visits_required": max(0, scheme["min_samples"] - visits),
        "failure_basis": variant["failed"] * 10000 // visits if visits else None,
        "configured_failure_basis": scheme["max_fail_basis"],
        "configured_window_seconds": scheme["window_seconds"],
        "seconds_before_reset_eligible": remaining,
        "recovery": trial,
    }
