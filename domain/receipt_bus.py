"""Apply a kiosk reconnect spool without dropping good receipts attached to corrupt rows."""
from hashlib import sha256
import json

from domain import kiosks, receipts
from domain.kiosks import fail, ref
from runtime.errors import BusinessError


MAX_LINES = 100


def spool_summary(conn, spool):
    header = kiosks.selected_row(conn, "SELECT * FROM receipt_spools WHERE spool=?", spool,
                                  "receipt spool", "unknown_spool")
    lines = conn.execute("SELECT * FROM spool_lines WHERE spool=? ORDER BY line", (spool,))
    delivered, isolated = [], []
    for line in lines:
        if line["disposition"] == "isolated":
            isolated.append({"line": line["line"], "reason": line["diagnosis"]})
            continue
        delivered.append({"line": line["line"], "receipt": line["receipt"], "metric_status": line["diagnosis"]})
    return {"spool": spool, "kiosk": header["kiosk"], "received": header["first_received"],
            "confirmed": delivered, "isolated": isolated}


def receipt_from_line(kiosk, raw):
    if not isinstance(raw, dict):
        fail("Spool row must be a receipt object", "row_type")
    if "kiosk" in raw and raw["kiosk"] != kiosk:
        fail("Spool contains a receipt from another kiosk", "wrong_kiosk", 403)
    return {**raw, "kiosk": kiosk}


def fingerprint_rows(rows):
    canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def process_line(conn, kiosk, raw, role):
    conn.execute("SAVEPOINT terminal_spool_line")
    try:
        receipt = receipts.record(conn, receipt_from_line(kiosk, raw), role)
    except BusinessError as error:
        conn.execute("ROLLBACK TO terminal_spool_line")
        return "isolated", None, error.code
    else:
        return "confirmed", receipt["receipt"], receipt["metric_status"]
    finally:
        conn.execute("RELEASE terminal_spool_line")


def submit(conn, body, role):
    spool = ref(body.get("spool"), "spool")
    kiosk = ref(body.get("kiosk"), "kiosk")
    kiosks.station(conn, kiosk)
    rows = body.get("receipts")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_LINES:
        fail(f"Reconnect spool must contain 1..{MAX_LINES} receipts")
    fingerprint = fingerprint_rows(rows)
    previous = conn.execute("SELECT kiosk,fingerprint FROM receipt_spools WHERE spool=?", (spool,)).fetchone()
    if previous:
        if tuple(previous) != (kiosk, fingerprint):
            fail("Reconnect spool reference was already used with different content", "spool_reuse", 409)
        return spool_summary(conn, spool)
    conn.execute("INSERT INTO receipt_spools VALUES(?,?,?,?)", (spool, kiosk, fingerprint, kiosks.epoch()))
    for line, raw in enumerate(rows, 1):
        outcome = process_line(conn, kiosk, raw, role)
        conn.execute("INSERT INTO spool_lines VALUES(?,?,?,?,?)", (spool, line, *outcome))
    return spool_summary(conn, spool)


def inspect_spool(conn, body, role):
    return spool_summary(conn, ref(body.get("spool"), "spool"))


def station_backlog(conn, body, role):
    kiosk = ref(body.get("kiosk"), "kiosk")
    kiosks.station(conn, kiosk)
    count = kiosks.integer(body.get("limit", 10), "limit", 1, 30)
    rows = conn.execute("""
        SELECT p.spool,p.first_received, COUNT(l.line) AS lines,
            SUM(CASE WHEN l.disposition='isolated' THEN 1 ELSE 0 END) AS isolated,
            SUM(CASE WHEN l.diagnosis IN ('late','invalidated') THEN 1 ELSE 0 END) AS unaudited_metrics
        FROM receipt_spools AS p JOIN spool_lines AS l ON p.spool=l.spool
        WHERE p.kiosk=? GROUP BY p.spool,p.first_received
        ORDER BY p.first_received DESC,p.spool LIMIT ?
    """, (kiosk, count))
    return {"kiosk": kiosk, "spools": [dict(row) for row in rows]}
