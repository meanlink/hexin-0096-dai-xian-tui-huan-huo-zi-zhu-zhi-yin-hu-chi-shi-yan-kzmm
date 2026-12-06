"""Versioned half-open traffic slices and controlled experiment shutdown."""
from domain import kiosks
from domain.kiosks import fail, integer, phrase, ref


def layer_row(conn, layer):
    return kiosks.selected_row(conn, "SELECT * FROM layers WHERE layer=?", layer, "layer", "unknown_layer")


def add_layer(conn, body, role):
    layer = ref(body.get("layer"), "layer")
    salt = phrase(body.get("salt"), "salt", 64)
    if len(salt) < 12:
        fail("Layer salt needs at least 12 characters")
    conn.execute("INSERT INTO layers VALUES(?,?,1,'open',NULL) ON CONFLICT(layer) DO NOTHING", (layer, salt))
    row = layer_row(conn, layer)
    if row["salt"] != salt:
        fail("Layer salt is immutable because it anchors bucketing", "salt_changed", 409)
    return {"layer": row["layer"], "revision": row["revision"], "status": row["status"]}


def bounds(body):
    lower = integer(body.get("lower_bucket"), "lower_bucket", 0, 9999)
    upper = integer(body.get("upper_bucket"), "upper_bucket", lower + 1, 10000)
    start = integer(body.get("start_at"), "start_at", 1, 4_000_000_000)
    end = integer(body.get("end_before"), "end_before", start + 1, 4_000_000_000)
    if end - start > 30 * 86400:
        fail("Live experiment windows cannot exceed 30 days")
    return lower, upper, start, end


def last(conn, experiment):
    row = conn.execute("""
        SELECT * FROM experiment_revisions WHERE experiment=? ORDER BY revision DESC LIMIT 1
    """, (experiment,)).fetchone()
    return row


def resolve(conn, experiment, revision):
    row = conn.execute("SELECT * FROM experiment_revisions WHERE experiment=? AND revision=?",
                       (experiment, revision)).fetchone()
    if row is None:
        fail("Experiment revision is unknown", "unknown_experiment", 404)
    return row


def publish(conn, body, role):
    experiment = ref(body.get("experiment"), "experiment")
    layer = ref(body.get("layer"), "layer")
    row = layer_row(conn, layer)
    expected_layer = integer(body.get("layer_revision"), "layer_revision", 1, 100_000)
    if row["status"] != "open":
        fail("Layer no longer admits releases", "layer_stopped", 409)
    if row["revision"] != expected_layer:
        fail("Traffic layer changed during review", "stale_layer", 409)
    previous = integer(body.get("previous"), "previous", 0, 100_000)
    current = last(conn, experiment)
    if (current and current["revision"] != previous) or (not current and previous != 0):
        fail("Experiment has a newer revision", "stale_experiment", 409)
    if current and (current["layer"] != layer or current["state"] == "stopped"):
        fail("Retired or moved experiments need a fresh reference", "experiment_retired", 409)
    lower, upper, start, end = bounds(body)
    control = kiosks.get_card(conn, ref(body.get("control_card"), "control_card"))
    variant = kiosks.get_card(conn, ref(body.get("variant_card"), "variant_card"))
    if control["retired"] or variant["retired"] or (control["locale"], control["reason"]) != (
        variant["locale"], variant["reason"]
    ) or control["card"] == variant["card"]:
        fail("Arms must be distinct current cards for one locale and return reason", "wrong_arm_cards", 409)
    if conn.execute("""
        SELECT 1 FROM experiment_revisions WHERE layer=? AND experiment!=? AND state='live'
          AND lower_bucket<? AND upper_bucket>? AND start_at<? AND end_before>?
    """, (layer, experiment, upper, lower, end, start)).fetchone():
        fail("Traffic slice overlaps a different live experiment", "layer_overlap", 409)
    variant_size = integer(body.get("variant_basis"), "variant_basis", 0, 10000)
    min_samples = integer(body.get("min_samples"), "min_samples", 3, 100_000)
    threshold = integer(body.get("failure_basis"), "failure_basis", 1000, 10000)
    window = integer(body.get("window_seconds"), "window_seconds", 30, 86400)
    if current:
        conn.execute("UPDATE experiment_revisions SET state='superseded' WHERE experiment=? AND revision=?",
                     (experiment, previous))
    conn.execute("""
        INSERT INTO experiment_revisions VALUES(?,?,?,?,?,?,?,?,?,?,'live',?,?,?)
    """, (experiment, previous + 1, layer, lower, upper, variant_size, control["card"], variant["card"],
          start, end, min_samples, threshold, window))
    conn.execute("UPDATE layers SET revision=revision+1 WHERE layer=?", (layer,))
    return {**dict(resolve(conn, experiment, previous + 1)), "layer_revision": expected_layer + 1}


def stop(conn, body, role):
    experiment = ref(body.get("experiment"), "experiment")
    revision = integer(body.get("revision"), "revision", 1, 100_000)
    item = resolve(conn, experiment, revision)
    if item["state"] != "live":
        fail("Only the live experiment can be stopped", "not_live", 409)
    conn.execute("UPDATE experiment_revisions SET state='stopped' WHERE experiment=? AND revision=?",
                 (experiment, revision))
    conn.execute("UPDATE layers SET revision=revision+1 WHERE layer=?", (item["layer"],))
    return {"experiment": experiment, "revision": revision, "state": "stopped"}


def stop_layer(conn, body, role):
    layer = ref(body.get("layer"), "layer")
    witness = ref(body.get("stop_ref"), "stop_ref")
    existing = layer_row(conn, layer)
    if existing["status"] == "stopped":
        if existing["stop_ref"] != witness:
            fail("Layer already permanently stopped", "layer_stopped", 409)
    else:
        conn.execute("UPDATE layers SET status='stopped', stop_ref=?, revision=revision+1 WHERE layer=?",
                     (witness, layer))
    latest = layer_row(conn, layer)
    return {"layer": layer, "status": latest["status"], "revision": latest["revision"], "stop_ref": witness}


def lane_for(conn, layer, bucket, timestamp):
    return conn.execute("""
        SELECT * FROM experiment_revisions WHERE layer=? AND state='live'
        AND lower_bucket<=? AND upper_bucket>? AND start_at<=? AND end_before>?
    """, (layer, bucket, bucket, timestamp, timestamp)).fetchone()


def schedule(conn, body, role):
    layer = ref(body.get("layer"), "layer")
    metadata = layer_row(conn, layer)
    rows = conn.execute("SELECT * FROM experiment_revisions WHERE layer=? ORDER BY experiment,revision", (layer,))
    return {"layer": layer, "revision": metadata["revision"], "status": metadata["status"],
            "experiments": [dict(item) for item in rows]}
