CREATE TABLE receipt_spools(
    spool TEXT PRIMARY KEY,
    kiosk TEXT NOT NULL REFERENCES kiosks(kiosk),
    fingerprint TEXT NOT NULL,
    first_received INTEGER NOT NULL
);
CREATE TABLE spool_lines(
    spool TEXT NOT NULL REFERENCES receipt_spools(spool),
    line INTEGER NOT NULL CHECK(line > 0),
    disposition TEXT NOT NULL CHECK(disposition IN ('confirmed','isolated')),
    receipt TEXT REFERENCES return_receipts(receipt),
    diagnosis TEXT NOT NULL,
    PRIMARY KEY(spool,line),
    CHECK((disposition='confirmed' AND receipt IS NOT NULL) OR (disposition='isolated' AND receipt IS NULL))
);
