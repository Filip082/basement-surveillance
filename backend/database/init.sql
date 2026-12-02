CREATE TABLE IF NOT EXISTS entrances (
    entrance_id TEXT PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_entrances_timestamp
ON entrances(timestamp);


CREATE TABLE IF NOT EXISTS images (
    id BIGSERIAL PRIMARY KEY,
    file_path TEXT NOT NULL,
    entrance_id TEXT NOT NULL REFERENCES entrances(entrance_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_images_entrance_id
ON images(entrance_id);
