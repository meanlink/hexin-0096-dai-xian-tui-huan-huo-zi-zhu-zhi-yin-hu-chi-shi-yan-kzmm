"""Variant render-failure circuit breaker using one vote per anonymous visit."""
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


def reset(conn, body, role):
    name = ref(body.get("experiment"), "experiment")
    revision = integer(body.get("revision"), "revision", 1, 100000)
    previous = integer(body.get("previous_generation"), "previous_generation", 1, 100000)
    witness = ref(body.get("verification"), "verification")
    scheme = experiments.resolve(conn, name, revision)
    layer = experiments.layer_row(conn, scheme["layer"])
    state = current(conn, name, revision)
    now = kiosks.epoch()
    if layer["status"] != "open" or scheme["state"] != "live" or not scheme["start_at"] <= now < scheme["end_before"]:
        fail("Only an active experiment can reset render failures", "not_live", 409)
    if state["generation"] != previous or state["tripped_at"] is None:
        fail("Breaker no longer has the tripped generation", "stale_breaker", 409)
    if now - state["tripped_at"] < min(60, scheme["window_seconds"]):
        fail("Wait until the previous render window cools", "cooling_off", 409)
    conn.execute("INSERT INTO breaker_transitions VALUES(?,?,?,'reset',?,?)",
                 (name, revision, previous, now, witness))
    conn.execute("""
        UPDATE breaker_states SET generation=generation+1, tripped_at=NULL,
                                  total_at_trip=NULL, failures_at_trip=NULL
        WHERE experiment=? AND revision=?
    """, (name, revision))
    return current(conn, name, revision)


def report(conn, body, role):
    name = ref(body.get("experiment"), "experiment")
    revision = integer(body.get("revision"), "revision", 1, 100000)
    scheme = experiments.resolve(conn, name, revision)
    now = kiosks.epoch()
    state = current(conn, name, revision)
    history = conn.execute("""
        SELECT generation,direction,timestamp,witness FROM breaker_transitions
        WHERE experiment=? AND revision=? ORDER BY generation,timestamp
    """, (name, revision))
    return {"breaker": state, "variant": dict(sample(conn, scheme, state["generation"], now, "variant")),
            "control": dict(sample(conn, scheme, state["generation"], now, "control")),
            "transitions": [dict(row) for row in history]}


def readiness(conn, body, role):
    """Explain whether the current guard is collecting enough usable traffic."""
    report_data = report(conn, body, role)
    state = report_data["breaker"]
    scheme = experiments.resolve(conn, state["experiment"], state["revision"])
    remaining = None
    if state["tripped_at"] is not None:
        remaining = max(0, min(60, scheme["window_seconds"]) - (kiosks.epoch() - state["tripped_at"]))
    variant = report_data["variant"]
    visits = variant["visits"]
    if state["tripped_at"] is not None:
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
    }
