CREATE TABLE IF NOT EXISTS entrances (
    id BIGSERIAL PRIMARY KEY,
    entrance_id BIGINT NOT NULL UNIQUE
        CHECK (entrance_id BETWEEN 0 AND 4294967295),
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_entrances_timestamp
ON entrances(timestamp);


CREATE TABLE IF NOT EXISTS images (
    id BIGSERIAL PRIMARY KEY,
    file_path TEXT NOT NULL,
    entrance_id BIGINT NOT NULL
        CHECK (entrance_id BETWEEN 0 AND 4294967295),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_images_entrance_id
ON images(entrance_id);
