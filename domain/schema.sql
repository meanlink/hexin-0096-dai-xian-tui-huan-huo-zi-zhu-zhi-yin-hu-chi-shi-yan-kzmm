CREATE TABLE kiosks(
    kiosk TEXT PRIMARY KEY,
    shop TEXT NOT NULL,
    locale TEXT NOT NULL CHECK(locale IN ('en','zh','es')),
    firmware INTEGER NOT NULL CHECK(firmware > 0),
    layer TEXT NOT NULL REFERENCES layers(layer),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    revision INTEGER NOT NULL CHECK(revision > 0)
);
CREATE TABLE cards(
    card TEXT PRIMARY KEY,
    locale TEXT NOT NULL CHECK(locale IN ('en','zh','es')),
    reason TEXT NOT NULL CHECK(reason IN ('change-of-mind','damaged','wrong-item')),
    minimum_firmware INTEGER NOT NULL CHECK(minimum_firmware > 0),
    title TEXT NOT NULL,
    instruction TEXT NOT NULL,
    retired TEXT UNIQUE
);
CREATE TABLE baselines(
    locale TEXT NOT NULL,
    reason TEXT NOT NULL,
    card TEXT NOT NULL UNIQUE REFERENCES cards(card),
    PRIMARY KEY(locale,reason)
);
