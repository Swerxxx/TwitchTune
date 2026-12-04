CREATE TABLE public_queue (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    total INTEGER NOT NULL,
    entries TEXT NOT NULL,
    updated INTEGER NOT NULL
);
ALTER TABLE bot_settings ADD COLUMN link_orders INTEGER NOT NULL DEFAULT 0;
