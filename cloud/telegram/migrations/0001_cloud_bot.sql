CREATE TABLE bot_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    client_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    rewards TEXT NOT NULL
);

CREATE TABLE viewer_accounts (
    chat TEXT PRIMARY KEY,
    twitch TEXT UNIQUE NOT NULL,
    login TEXT NOT NULL
);

CREATE TABLE viewer_sessions (
    chat TEXT PRIMARY KEY,
    device TEXT,
    user_code TEXT,
    url TEXT,
    expires INTEGER NOT NULL,
    next_poll INTEGER NOT NULL,
    interval_seconds INTEGER NOT NULL
);

CREATE TABLE unlink_confirmations (
    chat TEXT PRIMARY KEY,
    nonce TEXT NOT NULL,
    twitch TEXT NOT NULL,
    expires INTEGER NOT NULL
);

CREATE TABLE viewer_stats (
    twitch TEXT PRIMARY KEY,
    queue TEXT NOT NULL,
    profile TEXT NOT NULL,
    updated INTEGER NOT NULL
);

CREATE TABLE mp3_drafts (
    id TEXT PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    chat TEXT NOT NULL,
    twitch TEXT NOT NULL,
    message INTEGER NOT NULL,
    file_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    created INTEGER NOT NULL,
    state TEXT NOT NULL,
    lyrics TEXT,
    duration REAL,
    artist TEXT NOT NULL DEFAULT '',
    track TEXT NOT NULL DEFAULT '',
    redemption TEXT UNIQUE,
    notice TEXT,
    UNIQUE (chat, message)
);

CREATE UNIQUE INDEX one_active_mp3_per_chat ON mp3_drafts (chat)
    WHERE state IN ('staged', 'ready', 'claimed');
CREATE INDEX mp3_by_state ON mp3_drafts (state, created);

CREATE TABLE telegram_updates (
    id INTEGER PRIMARY KEY,
    received INTEGER NOT NULL
);
