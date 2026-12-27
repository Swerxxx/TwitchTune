CREATE TABLE pairings (
  id TEXT PRIMARY KEY, state TEXT NOT NULL UNIQUE, nonce TEXT NOT NULL,
  proof TEXT NOT NULL, expected TEXT NOT NULL, channel_id TEXT,
  expires INTEGER NOT NULL, phase TEXT NOT NULL,
  port INTEGER NOT NULL, grant_hash TEXT
);
CREATE INDEX pairings_expiry ON pairings(expires);
CREATE TABLE tenants (
  channel_id TEXT PRIMARY KEY,
  access_hash TEXT NOT NULL UNIQUE, refresh_hash TEXT NOT NULL UNIQUE,
  access_exp INTEGER NOT NULL, refresh_exp INTEGER NOT NULL,
  seq INTEGER NOT NULL DEFAULT 0, refreshed INTEGER NOT NULL DEFAULT 0,
  last_write INTEGER NOT NULL DEFAULT 0, entries TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX tenants_expiry ON tenants(refresh_exp);
CREATE INDEX tenants_refreshed ON tenants(refreshed);
