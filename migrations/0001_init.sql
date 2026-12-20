-- Reitit, jotka scheduled()-ajo hakee.
CREATE TABLE IF NOT EXISTS routes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  depart_date TEXT NOT NULL,
  return_date TEXT,
  currency TEXT NOT NULL DEFAULT 'EUR',
  language TEXT NOT NULL DEFAULT 'fi',
  max_stops INTEGER,
  adults INTEGER NOT NULL DEFAULT 1,
  cabin TEXT NOT NULL DEFAULT 'economy',
  active INTEGER NOT NULL DEFAULT 1
);

-- Hakutuloksesta tallennettu luonnos (status = 'draft') + JSON-muodossa olevat vaihtoehdot.
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  route_id INTEGER REFERENCES routes(id),
  status TEXT NOT NULL DEFAULT 'draft',
  origin TEXT NOT NULL,
  destination TEXT NOT NULL,
  depart_date TEXT NOT NULL,
  return_date TEXT,
  currency TEXT NOT NULL,
  cheapest_price INTEGER,
  result_count INTEGER NOT NULL DEFAULT 0,
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Aloitusreitti: sama, jolla haku testattiin aiemmin.
INSERT INTO routes (origin, destination, depart_date, currency, language)
SELECT 'HEL', 'BCN', '2027-02-10', 'EUR', 'fi'
WHERE NOT EXISTS (SELECT 1 FROM routes);
