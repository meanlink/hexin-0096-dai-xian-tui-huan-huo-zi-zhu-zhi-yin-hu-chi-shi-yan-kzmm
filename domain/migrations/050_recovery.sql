CREATE TABLE breaker_trials(
    experiment TEXT NOT NULL,
    revision INTEGER NOT NULL,
    generation INTEGER NOT NULL CHECK(generation > 0),
    trial INTEGER NOT NULL CHECK(trial > 0),
    kiosk TEXT NOT NULL REFERENCES kiosks(kiosk),
    firmware INTEGER NOT NULL CHECK(firmware > 0),
    kiosk_revision INTEGER NOT NULL CHECK(kiosk_revision > 0),
    attempt TEXT NOT NULL UNIQUE REFERENCES dispatches(attempt),
    work_order TEXT NOT NULL UNIQUE,
    card TEXT NOT NULL REFERENCES cards(card),
    chosen_at INTEGER NOT NULL,
    expires_before INTEGER NOT NULL CHECK(expires_before > chosen_at),
    state TEXT NOT NULL CHECK(state IN ('pending','passed','failed','timed_out')),
    settled_at INTEGER,
    selection TEXT NOT NULL,
    PRIMARY KEY(experiment,revision,generation,trial),
    FOREIGN KEY(experiment,revision) REFERENCES experiment_revisions(experiment,revision)
);
CREATE INDEX recovery_trial_kiosk ON breaker_trials(kiosk,chosen_at);
