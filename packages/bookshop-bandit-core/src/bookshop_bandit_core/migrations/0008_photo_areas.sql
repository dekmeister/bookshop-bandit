-- Location areas: a polygon drawn on a photo, in photo pixels. Books inside it are at its
-- location. idx is the number people and agents see.
CREATE TABLE photo_areas (
    id TEXT PRIMARY KEY,
    photo_id TEXT NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    location_id TEXT NOT NULL REFERENCES locations(id),
    polygon TEXT NOT NULL,
    created TEXT NOT NULL,
    UNIQUE (photo_id, idx)
);
