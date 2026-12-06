CREATE TABLE breaker_states(
    experiment TEXT NOT NULL,
    revision INTEGER NOT NULL,
    generation INTEGER NOT NULL CHECK(generation > 0),
    tripped_at INTEGER,
    total_at_trip INTEGER CHECK(total_at_trip >= 0),
    failures_at_trip INTEGER CHECK(failures_at_trip BETWEEN 0 AND total_at_trip),
    PRIMARY KEY(experiment,revision),
    FOREIGN KEY(experiment,revision) REFERENCES experiment_revisions(experiment,revision)
);
CREATE TABLE breaker_transitions(
    experiment TEXT NOT NULL,
    revision INTEGER NOT NULL,
    generation INTEGER NOT NULL CHECK(generation > 0),
    direction TEXT NOT NULL CHECK(direction IN ('trip','reset')),
    timestamp INTEGER NOT NULL,
    witness TEXT UNIQUE,
    PRIMARY KEY(experiment,revision,generation,direction),
    FOREIGN KEY(experiment,revision) REFERENCES experiment_revisions(experiment,revision)
);
