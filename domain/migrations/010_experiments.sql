CREATE TABLE layers(
    layer TEXT PRIMARY KEY,
    salt TEXT NOT NULL UNIQUE,
    revision INTEGER NOT NULL CHECK(revision > 0),
    status TEXT NOT NULL CHECK(status IN ('open','stopped')),
    stop_ref TEXT UNIQUE
);
CREATE TABLE experiment_revisions(
    experiment TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision > 0),
    layer TEXT NOT NULL REFERENCES layers(layer),
    lower_bucket INTEGER NOT NULL CHECK(lower_bucket >= 0),
    upper_bucket INTEGER NOT NULL CHECK(upper_bucket <= 10000 AND upper_bucket > lower_bucket),
    variant_pct INTEGER NOT NULL CHECK(variant_pct BETWEEN 0 AND 10000),
    control_card TEXT NOT NULL REFERENCES cards(card),
    variant_card TEXT NOT NULL REFERENCES cards(card),
    start_at INTEGER NOT NULL,
    end_before INTEGER NOT NULL CHECK(end_before > start_at),
    state TEXT NOT NULL CHECK(state IN ('live','superseded','stopped')),
    min_samples INTEGER NOT NULL CHECK(min_samples >= 3),
    max_fail_basis INTEGER NOT NULL CHECK(max_fail_basis BETWEEN 1000 AND 10000),
    window_seconds INTEGER NOT NULL CHECK(window_seconds > 0),
    PRIMARY KEY(experiment,revision)
);
CREATE UNIQUE INDEX current_experiment ON experiment_revisions(experiment) WHERE state='live';
CREATE INDEX layer_current_bucket ON experiment_revisions(layer,state,lower_bucket,upper_bucket);
