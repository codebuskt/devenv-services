#!/usr/bin/env python3
"""Build catalog-cache.json (DevEnv/EnvKit online-install catalog) from scratch/cache/metadata.json.

DevEnv's CatalogService parses: {"entries": [{"id", "name", "versions": [
  {"version", "label", "url", "sizeBytes", "archiveExt"}]}]}.
Extra keys (sha256, description...) are ignored by the app but keep the file
self-describing. Re-run after scratch/fetch_metadata.py refreshes the cache.
"""
import json, re, sys
from datetime import datetime, timezone

HERE = r"F:\windows application development\DevEnv-Services"
META = f"{HERE}/scratch/cache/metadata.json"
OUT = sys.argv[1] if len(sys.argv) > 1 else f"{HERE}/catalog-cache.json"

# metadata key -> display name; order = catalog order (web, php, db, cache, runtimes, mail, storage)
SERVICES = [
    ("nginx", "Nginx"), ("caddy", "Caddy"), ("apache", "Apache"), ("frankenphp", "FrankenPHP"),
    ("php", "PHP"),
    ("mysql", "MySQL"), ("postgresql", "PostgreSQL"), ("mongodb", "MongoDB"),
    ("redis", "Redis"), ("memcached", "Memcached"), ("meilisearch", "Meilisearch"),
    ("nodejs", "Node.js"), ("python", "Python"), ("go", "Go"), ("bun", "Bun"), ("deno", "Deno"), ("rust", "Rust"),
    ("mailpit", "Mailpit"),
    ("minio", "MinIO"), ("mercure", "Mercure"), ("rustfs", "RustFS"),
]

meta = json.load(open(META, encoding="utf-8"))

def version_row(key, r, name):
    # structured rows carry downloads.windows-x64; github-style rows are flat
    dl = r.get("downloads", {}).get("windows-x64") if "downloads" in r else r
    url = dl.get("url")
    if not url:
        return None
    # bun tags arrive as "bun-v1.4.5"; normalize to the plain version
    ver = re.sub(r"^bun-v", "", str(r["version"]))
    fn = dl.get("fileName") or ""
    ext = "tar.gz" if fn.endswith(".tar.gz") else "exe" if fn.endswith(".exe") else "zip"
    # mongo sidecars store "sha256  filename"; keep only the 64-hex digest
    sha = dl.get("sha256")
    m = re.match(r"([0-9a-f]{64})\b", sha) if sha else None
    row = {"version": ver, "label": f"{name} {ver}", "url": url,
           "sizeBytes": dl.get("size"), "archiveExt": ext}
    if m:
        row["sha256"] = m.group(1)
    return row

entries = []
for key, name in SERVICES:
    rows = [row for row in (version_row(key, r, name) for r in meta.get(key, [])) if row]
    if rows:
        entries.append({"id": key, "name": name, "versions": rows})

# every advertised service must land in the catalog with a working url
missing = [k for k, _ in SERVICES if all(e["id"] != k for e in entries)]
assert not missing, f"services missing from catalog: {missing}"

doc = {
    "version": 20,
    "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "source": "DevEnv-Services scratch/cache/metadata.json (official download URLs)",
    "entries": entries,
}
json.dump(doc, open(OUT, "w"), indent=2)
print(f"{len(entries)} services, {sum(len(e['versions']) for e in entries)} versions -> {OUT}")
for e in entries:
    print(f"  {e['id']:14} {len(e['versions'])} versions, newest {e['versions'][0]['version']}")
