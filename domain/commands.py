"""Permission map for control, kiosk rendering and reconciliations."""
from domain import assignment, breaker, experiments, kiosks, receipt_bus, receipts

ALL = {"admin", "operator", "viewer"}
STAFF = {"admin", "operator"}
ADMIN = {"admin"}

OPERATIONS = {
    "create-layer": (experiments.add_layer, ADMIN),
    "publish-slice": (experiments.publish, ADMIN),
    "stop-experiment": (experiments.stop, ADMIN),
    "stop-layer": (experiments.stop_layer, ADMIN),
    "traffic-map": (experiments.schedule, STAFF),
    "register-kiosk": (kiosks.enroll, ADMIN),
    "update-kiosk": (kiosks.update, STAFF),
    "publish-card": (kiosks.issue_card, ADMIN),
    "set-baseline": (kiosks.baseline, ADMIN),
    "withdraw-card": (kiosks.withdraw, ADMIN),
    "kiosk-profile": (kiosks.profile, STAFF),
    "choose-instruction": (assignment.assign, ALL),
    "confirm-render-grant": (assignment.confirm_render, STAFF),
    "inspect-dispatch": (assignment.inspect_attempt, STAFF),
    "report-render": (receipts.record, STAFF),
    "read-receipt": (receipts.single, STAFF),
    "submit-reconnect-spool": (receipt_bus.submit, STAFF),
    "inspect-spool": (receipt_bus.inspect_spool, STAFF),
    "spool-backlog": (receipt_bus.station_backlog, STAFF),
    "reconcile-kiosk": (receipts.reconciliation, STAFF),
    "breaker-report": (breaker.report, STAFF),
    "breaker-readiness": (breaker.readiness, STAFF),
    "reset-breaker": (breaker.start, ADMIN),
}

NO_REPLAY = {
    "traffic-map", "kiosk-profile", "inspect-dispatch", "read-receipt", "reconcile-kiosk",
    "breaker-report", "breaker-readiness", "choose-instruction", "confirm-render-grant",
    "inspect-spool", "spool-backlog",
}
