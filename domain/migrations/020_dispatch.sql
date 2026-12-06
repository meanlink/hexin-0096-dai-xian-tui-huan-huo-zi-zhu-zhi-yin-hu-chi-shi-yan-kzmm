CREATE TABLE dispatches(
    attempt TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    kiosk TEXT NOT NULL REFERENCES kiosks(kiosk),
    kiosk_revision INTEGER NOT NULL,
    layer TEXT NOT NULL REFERENCES layers(layer),
    visit_hash TEXT,
    reason TEXT NOT NULL,
    card TEXT NOT NULL REFERENCES cards(card),
    arm TEXT NOT NULL CHECK(arm IN ('baseline','control','variant')),
    experiment TEXT,
    experiment_revision INTEGER,
    breaker_generation INTEGER,
    assigned_at INTEGER NOT NULL,
    expires_before INTEGER NOT NULL CHECK(expires_before > assigned_at),
    decision TEXT NOT NULL,
    FOREIGN KEY(experiment,experiment_revision) REFERENCES experiment_revisions(experiment,revision),
    CHECK((arm='baseline' AND experiment IS NULL AND experiment_revision IS NULL AND breaker_generation IS NULL)
       OR (arm!='baseline' AND experiment IS NOT NULL AND experiment_revision IS NOT NULL AND breaker_generation IS NOT NULL))
);
CREATE TABLE return_receipts(
    receipt TEXT PRIMARY KEY,
    attempt TEXT NOT NULL UNIQUE REFERENCES dispatches(attempt),
    rendered_card TEXT REFERENCES cards(card),
    event TEXT NOT NULL CHECK(event IN ('displayed','render-failed')),
    cause TEXT,
    recorded_at INTEGER NOT NULL,
    metric_status TEXT NOT NULL CHECK(metric_status IN ('usable','baseline','late','invalidated')),
    CHECK((event='displayed' AND rendered_card IS NOT NULL AND cause IS NULL)
       OR (event='render-failed' AND rendered_card IS NULL AND cause IS NOT NULL))
);
CREATE INDEX outcome_time ON return_receipts(recorded_at);
CREATE INDEX dispatch_experiment ON dispatches(experiment,experiment_revision,arm,breaker_generation);
