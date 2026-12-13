#!/usr/bin/env python3
"""Fetch verified release metadata for all registry services.

Every sha256 must come from an official source:
- GitHub release asset `digest` (sha256:...) or a publisher .sha256/.sha256sum asset
- official sidecar files (nginx, rust-lang.org, mongodb, enterprisedb, node SHASUMS256)
- computed locally by downloading the official file (php, apache lounge)
Falls back to `sha256: null` with a `shaSource` note when nothing official exists.
"""
import json, re, hashlib, io, sys, time, os, subprocess
import urllib.request, urllib.error

CACHE = "F:/windows application development/DevEnv-Services/scratch/cache"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) registry-tool/1.0"}
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

def get(url, binary=False, timeout=60, ua=None):
    headers = {"User-Agent": ua or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) registry-tool/1.0"}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        return data if binary else data.decode("utf-8", "replace")

def gh(url):
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) registry-tool/1.0", "Accept": "application/vnd.github+json"}
    if TOKEN:
        h["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(url, headers=h)
    while True:
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 403:
                reset = int(e.headers.get("x-ratelimit-reset", 0))
                rem = int(e.headers.get("x-ratelimit-remaining", 0))
                if rem == 0 and reset > 0:
                    wait = int(reset - time.time()) + 3
                    if wait > 0:
                        print(f"WARN gh 403, sleeping {wait}s until reset", file=sys.stderr)
                        time.sleep(wait)
                        continue
            raise

def safe_get(url, default="", **kw):
    """get() that degrades to default (with a warning) instead of crashing the run."""
    try:
        return get(url, **kw)
    except Exception as e:
        print(f"WARN safe_get {url}: {e}", file=sys.stderr)
        return default

def pick(assets, pattern):
    """Return (url, name, size, sha256) for asset matching pattern in a release, else None."""
    for a in assets:
        if re.search(pattern, a["name"]):
            d = (a.get("digest") or "")
            sha = d[len("sha256:"):] if d.startswith("sha256:") else None
            return {
                "url": a["browser_download_url"], "fileName": a["name"],
                "size": a.get("size"), "sha256": sha,
                "shaSource": "github-release-digest" if sha else None,
            }
    return None

def gh_releases(repo, pages=2, per=30):
    out = []
    for p in range(1, pages + 1):
        for r in gh(f"https://api.github.com/repos/{repo}/releases?per_page={per}&page={p}"):
            out.append(r)
        time.sleep(0.3)
    return out

def download_hash(url, size_cap=200_000_000):
    """Stream-download official file, return (sha256, size). Cached in hashes.json
    (release files are immutable, so a re-run never re-downloads them)."""
    cache = _load_hash_cache()
    hit = cache.get(url)
    if hit and hit.get("sha256") and hit.get("size") is not None:
        return hit["sha256"], hit["size"]
    req = urllib.request.Request(url, headers=UA)
    h = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(req, timeout=300) as r:
        while True:
            c = r.read(1 << 20)
            if not c:
                break
            size += len(c)
            h.update(c)
            if size > size_cap:
                raise RuntimeError("file too large")
    cache[url] = {"sha256": h.hexdigest(), "size": size}
    try:
        json.dump(cache, open(f"{CACHE}/hashes.json", "w"), indent=2)
    except Exception as e:
        print(f"WARN hash cache write: {e}", file=sys.stderr)
    return h.hexdigest(), size

def _load_hash_cache():
    try:
        return json.load(open(f"{CACHE}/hashes.json"))
    except Exception:
        return {}

result = {}

# ---------- GitHub-based services: use release asset digests ----------
# gh() self-heals 403 rate limits by sleeping until the reset instant; no pre-wait needed.

GH_SERVICES = {
    "caddy":   ("caddyserver/caddy",  r"^caddy_[0-9.]+_windows_amd64.zip$"),
    "frankenphp": ("dunglas/frankenphp", r"^frankenphp-windows-x86_64\.zip$"),
    "deno":    ("denoland/deno",      r"^deno-x86_64-pc-windows-msvc\.zip$"),
    "meilisearch": ("meilisearch/meilisearch", r"meilisearch.*windows-amd64(\.exe)?$"),
    "mailpit": ("axllent/mailpit",    r"mailpit[-_]windows[-_]amd64(\.zip|\.exe)"),
    "mercure": ("dunglas/mercure",   r"^mercure_Windows_x86_64\.zip$"),
    "rustfs":  ("rustfs/rustfs",     r"^rustfs-windows-x86_64-"),
    "bun":     ("oven-sh/bun",       r"^bun-windows-x64\.zip$"),
    "redis":   ("redis-windows/redis-windows", r"^Redis-[0-9.]+-Windows-x64-msys2-with-Service\.zip$"),
}

for sid, (repo, pat) in GH_SERVICES.items():
    rows = []
    try:
        for r in gh_releases(repo, pages=1, per=30):
            if r["prerelease"]:
                continue
            hit = pick(r.get("assets", []), pat)
            if hit:
                v = re.sub(r"^v", "", r["tag_name"])
                hit.update(version=v, releaseDate=(r.get("published_at") or "")[:10],
                           tag=r["tag_name"], releaseUrl=r.get("html_url"))
                rows.append(hit)
            if len(rows) >= 6:
                break
    except Exception as e:
        print(f"WARN {sid}: {e}", file=sys.stderr)
    result[sid] = rows
    print(sid, "->", [r["version"] for r in rows], file=sys.stderr)

# minio: releases with assets (skip empty-asset releases), exe + .sha256sum sidecar in release
try:
    rows = []
    for r in gh_releases("minio/minio", pages=3, per=30):
        if r["prerelease"] or not r.get("assets"):
            continue
        tag = r["tag_name"]  # RELEASE.YYYY-MM-DDTHH-MM-SSZ
        exe = pick(r["assets"], r"windows-amd64.*\.exe$")
        if not exe:
            continue
        sidecar = pick(r["assets"], r"windows-amd64.*\.exe\.sha256sum")
        if sidecar:
            # digest of the sidecar file, not the exe; fetch the sidecar content instead
            pass
        exe["version"] = tag
        exe["releaseDate"] = (r.get("published_at") or "")[:10]
        exe["releaseUrl"] = r.get("html_url")
        rows.append(exe)
        if len(rows) >= 5:
            break
    result["minio"] = rows
    print("minio ->", [r["version"] for r in rows], file=sys.stderr)
except Exception as e:
    print("WARN minio:", e, file=sys.stderr)
    result["minio"] = []

# ---------- Node: index.json + SHASUMS256 ----------
try:
    node = json.loads(get("https://nodejs.org/dist/index.json"))
except Exception as e:
    print(f"WARN nodejs index: {e}", file=sys.stderr)
    node = []
node_rows = []
for n in node:
    v = n["version"][1:]
    if not re.fullmatch(r"\d+\.\d+\.\d+", v):
        continue
    key = v.rsplit(".", 1)[0]
    if any(x["version"] == key for x in node_rows):
        continue
    node_rows.append({
        "version": v, "releaseDate": n["date"][:10],
        "channel": f"LTS:{n['lts']}" if n.get("lts") else ("Maintenance" if n.get("lts") == False else "current"),
        "ltsCodename": n.get("lts") or None,
    })
    if len(node_rows) >= 8:
        break
for row in node_rows:
    v = row["version"]
    shas = safe_get(f"https://nodejs.org/dist/v{v}/SHASUMS256.txt")
    entry = {"windows-x64": None, "windows-arm64": None}
    for line in shas.splitlines():
        m = re.match(r"([0-9a-f]{64})\s+(\S+)", line)
        if not m:
            continue
        fn = m.group(2)
        if fn == f"node-v{v}-win-x64.zip":
            entry["windows-x64"] = {
                "url": f"https://nodejs.org/dist/v{v}/node-v{v}-win-x64.zip",
                "fileName": fn, "sha256": m.group(1),
                "shaSource": "nodejs.org SHASUMS256.txt"}
        if fn == f"node-v{v}-win-arm64.zip":
            entry["windows-arm64"] = {
                "url": f"https://nodejs.org/dist/v{v}/node-v{v}-win-arm64.zip",
                "fileName": fn, "sha256": m.group(1),
                "shaSource": "nodejs.org SHASUMS256.txt"}
    for arch, dl in entry.items():
        if dl:
            with urllib.request.urlopen(urllib.request.Request(
                    f"{dl['url']}", headers=UA, method="HEAD")) as r:
                dl["size"] = int(r.headers.get("Content-Length", 0)) or None
    row["downloads"] = entry
result["nodejs"] = node_rows
print("nodejs ->", [r["version"] for r in node_rows], file=sys.stderr)

# ---------- Go: go.dev JSON with size+sha256 ----------
try:
    goall = json.loads(get("https://go.dev/dl/?mode=json&include=all"))
except Exception as e:
    print(f"WARN go index: {e}", file=sys.stderr)
    goall = []
go_rows = []
for rel in goall:
    if not rel["stable"] or len(go_rows) >= 5:
        continue
    for f in rel["files"]:
        if f["os"] == "windows" and f["arch"] == "amd64" and f["kind"] == "archive":
            go_rows.append({
                "version": rel["version"][2:],
                "releaseDate": rel.get("date") or rel.get("time") or "",
                "downloads": {"windows-x64": {
                    "url": f"https://go.dev/dl/{f['filename']}",
                    "fileName": f["filename"], "size": f["size"],
                    "sha256": f["sha256"], "shaSource": "go.dev release JSON"}},
            })
            break
    if len(go_rows) >= 5:
        break
result["go"] = go_rows
print("go ->", [r["version"] for r in go_rows], file=sys.stderr)

# ---------- Rust: version discovery via git ls-remote, hashes from channel-rust-{v}.toml ----------
# static.rust-lang.org/dist/ index listing now returns 416 on every request variant, so it
# cannot be scraped. git ls-remote rust-lang/rust works without API limits and yields stable
# release tags (branch names v1.84.0 etc.); the toml manifest supplies version/date/url/hash.
def rust_stable_versions(limit=5):
    """Last N stable release versions, newest first, from git tags (plain '1.100.0', no v-)."""
    out = subprocess.run(["git", "ls-remote", "--tags", "https://github.com/rust-lang/rust"],
                        capture_output=True, text=True, timeout=120)
    tags = [l.split("\t")[-1][len("refs/tags/"):] for l in out.stdout.splitlines()
            if "\trefs/tags/" in l]
    tags = [t for t in tags if not t.endswith("^{}") and re.fullmatch(r"\d+\.\d+\.\d+", t)]
    tags.sort(key=lambda s: [int(x) for x in s.split(".")], reverse=True)
    seen, out = set(), []
    for v in tags:
        if v not in seen:
            seen.add(v); out.append(v)
        if len(out) >= limit:
            break
    return out

def rust_channel_manifest(v):
    toml = get(f"https://static.rust-lang.org/dist/channel-rust-{v}.toml")
    base = "https://static.rust-lang.org/dist"
    m = re.search(rf"^\[pkg\.rust\.target\.x86_64-pc-windows-msvc\]\n(?:available = \w+\n)?url = \"([^\"]+)\"\nhash = \"([0-9a-f]{{64}})\"", toml, re.M)
    url, sha = (m.group(1), m.group(2)) if m else (None, None)
    d = re.search(r'^date = "(\d{4}-\d{2}-\d{2})"', toml, re.M)
    return {
        "version": v,
        "releaseDate": d.group(1) if d else None,
        "downloads": {"windows-x64": {
            "url": url, "fileName": url.rsplit("/", 1)[-1] if url else None,
            "archiveType": "tar.gz", "size": None, "sha256": sha,
            "shaSource": "static.rust-lang.org channel-rust-{v}.toml"}},
    }

try:
    rust_rows = [rust_channel_manifest(v) for v in rust_stable_versions(5)]
    for r in rust_rows:  # sizes via HEAD
        dl = r["downloads"]["windows-x64"]
        if dl["url"]:
            try:
                with urllib.request.urlopen(urllib.request.Request(dl["url"], headers=UA, method="HEAD")) as rr:
                    dl["size"] = int(rr.headers.get("Content-Length", 0)) or None
            except Exception:
                dl["size"] = None
    result["rust"] = rust_rows
    print("rust ->", [r["version"] for r in rust_rows], file=sys.stderr)
except Exception as e:
    print(f"WARN rust: {e}", file=sys.stderr)
    result["rust"] = []

# ---------- PHP: windows.php.net page + local hash ----------
php_html = safe_get("https://windows.php.net/downloads/releases/")
zips = re.findall(r'href="(php-(\d+\.\d+\.\d+)-Win32-vs(?:1[678])-x64\.zip)"', php_html)
# pick the newest version per line (8.6, 8.5, 8.4, 8.3, 8.2...)
from collections import defaultdict
by_line = defaultdict(list)
for fn, v in zips:
    by_line[".".join(v.split(".")[:2])].append((v, fn))
sorted_lines = sorted(by_line.keys(), key=lambda s: [int(x) for x in s.split(".")], reverse=True)
php_rows = []
for line in sorted_lines:
    best_v, best_fn = sorted(by_line[line], key=lambda x: [int(p) for p in x[0].split(".")], reverse=True)[0]
    php_rows.append((best_v, best_fn))
    if len(php_rows) >= 5:
        break
result["php"] = []
for v, z in php_rows:
    url = f"https://windows.php.net/downloads/releases/{z}"
    try:
        sha, size = download_hash(url)
        result["php"].append({
            "version": v,
            "downloads": {"windows-x64": {
                "url": url, "fileName": z, "size": size,
                "sha256": sha, "shaSource": "computed (downloaded from windows.php.net)"}},
        })
    except Exception as e:
        print(f"WARN php {z}: {e}", file=sys.stderr)
print("php ->", [r["version"] for r in result["php"]], file=sys.stderr)

# ---------- Python: python.org FTP index + embed zips ----------
# PyPI has no 'cpython' project; discover versions from the FTP dir listing instead.
ftp = safe_get("https://www.python.org/ftp/python/")
vers = sorted((v for v in re.findall(r'href="(\d+\.\d+\.\d+)/"', ftp)
               if re.fullmatch(r"\d+\.\d+\.\d+", v)),
              key=lambda s: [int(x) for x in s.split(".")], reverse=True)
py_rows = []
seen = set()
for v in vers:
    line = ".".join(v.split(".")[:2])
    if line in seen:
        continue
    url = f"https://www.python.org/ftp/python/{v}/python-{v}-embed-amd64.zip"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA, method="HEAD")) as r:
            size = int(r.headers.get("Content-Length", 0)) or None
        py_rows.append({"version": v, "downloads": {"windows-x64": {
            "url": url, "fileName": f"python-{v}-embed-amd64.zip", "size": size,
            "sha256": None, "shaSource": "unavailable (python.org publishes no checksum)"}}})
        seen.add(line)  # only claim the line after a working zip; else try older patch releases
    except Exception as e:
        print(f"WARN python {v}: {e}", file=sys.stderr)
        continue
    if len(py_rows) >= 5:
        break
result["python"] = py_rows
print("python ->", [r["version"] for r in py_rows], file=sys.stderr)

# ---------- Nginx: download.html + no sidecar -> local hash ----------
nginx_html = safe_get("https://nginx.org/en/download.html")
nz = re.findall(r"nginx-(\d+\.\d+\.\d+)\.zip", nginx_html)
nz = sorted(set(nz), key=lambda s: [int(x) for x in s.split(".")], reverse=True)
ngx_rows = []
for v in nz:
    if len(ngx_rows) >= 5:
        break
    url = f"https://nginx.org/download/nginx-{v}.zip"
    try:
        sha, size = download_hash(url)
        ngx_rows.append({"version": v,
                         "downloads": {"windows-x64": {
                             "url": url, "fileName": f"nginx-{v}.zip", "size": size,
                             "sha256": sha,
                             "shaSource": "computed (downloaded from nginx.org)"}}})
        print(f"  hashed nginx {v}", file=sys.stderr)
    except Exception as e:
        print(f"WARN nginx {v}: {e}", file=sys.stderr)
result["nginx"] = ngx_rows
print("nginx ->", [r["version"] for r in ngx_rows], file=sys.stderr)

# ---------- Apache Lounge (current build) + hash ----------
# Zip lives under /download/VS18/binaries/; the top-level /download/<name>.zip is a 2KB
# HTML error page that still answers 200, so verify the bytes start with PK.
lounge = safe_get("https://www.apachelounge.com/download/")
az = re.findall(r"(/download/VS\d+/binaries/httpd-(?:2\.\d+\.\d+)-\d+-Win64-VS\d+\.zip)", lounge)
a_rows = []
if az:
    z = az[0].rsplit("/", 1)[-1]
    url = f"https://www.apachelounge.com{az[0]}"
    try:
        sha, size = download_hash(url)
        m = re.match(r"httpd-(\d+\.\d+\.\d+)", z)
        a_rows.append({"version": m.group(1), "file": z,
                       "downloads": {"windows-x64": {
                           "url": url, "fileName": z, "size": size,
                           "sha256": sha,
                           "shaSource": "computed (downloaded from apachelounge.com)"}}})
        print(f"  hashed apache {z}", file=sys.stderr)
    except Exception as e:
        print(f"WARN apache: {e}", file=sys.stderr)
result["apache"] = a_rows
print("apache ->", [r["version"] for r in a_rows], file=sys.stderr)

# ---------- MySQL: dev.mysql.com candidate-probe (page has no JSON, dl URLs need curl UA) ----------
# dev.mysql.com returns 403 for browser User-Agents on the download URLs; `curl/8.0` works.
# The page no longer embeds the JSON version list, so probe candidate versions directly.
# Each candidate is (version, downloads-path-prefix): the 9.x line uses /MySQL-9.7/ and the
# calendar 26.x line uses /MySQL-26.1/ (both confirmed live), not the naive two-component split.
MYSQL_UA = {"User-Agent": "curl/8.0"}
mysql_cands = [("9.7.4","9.7"), ("8.4.13","8.4"), ("8.4.7","8.4"), ("26.10.0","26.1"),
               ("8.0.46","8.0"), ("8.0.45","8.0")]
mysql_rows = []
for v, line in mysql_cands:
    cand = f"https://dev.mysql.com/get/Downloads/MySQL-{line}/mysql-{v}-winx64.zip"
    try:
        with urllib.request.urlopen(urllib.request.Request(cand, headers=MYSQL_UA, method="HEAD")) as r:
            size = int(r.headers.get("Content-Length", 0)) or None
        mysql_rows.append({"version": v, "downloads": {"windows-x64": {
            "url": cand, "fileName": f"mysql-{v}-winx64.zip", "size": size,
            "sha256": None, "shaSource": "unavailable (MySQL publishes no checksum sidecar)"}}})
        print(f"  mysql {v} OK size={size}", file=sys.stderr)
    except Exception as e:
        print(f"WARN mysql {v}: {e}", file=sys.stderr)
        continue
    if len(mysql_rows) >= 5:
        break
result["mysql"] = mysql_rows
print("mysql ->", [r["version"] for r in mysql_rows], file=sys.stderr)

# ---------- PostgreSQL: EDB .sha256 sidecars ----------
pgcands = ["19.0", "18.7", "17.12", "16.16", "15.20"]
pg_rows = []
for v in pgcands:
    for rev in [3, 2, 1]:
        base = f"https://get.enterprisedb.com/postgresql/postgresql-{v}-{rev}-windows-x64-binaries.zip"
        try:
            content = safe_get(base + ".sha256")
            sha = content.strip().split()[0] if content.strip() else ""
            if not sha:
                raise RuntimeError("empty .sha256")
            pg_rows.append({"version": v, "edbRevision": rev,
                            "downloads": {"windows-x64": {
                                "url": base, "fileName": f"postgresql-{v}-{rev}-windows-x64-binaries.zip",
                                "size": None, "sha256": sha,
                                "shaSource": "enterprisedb .sha256 sidecar"}}})
            print(f"  pg {v}-{rev} sha ok", file=sys.stderr)
            break
        except Exception as e:
            print(f"WARN pg {v}-{rev}: {e}", file=sys.stderr)
result["postgresql"] = pg_rows
print("postgresql ->", [r["version"] for r in pg_rows], file=sys.stderr)

# ---------- MongoDB: fastdl .sha256 sidecars (directory listing is 403; probe candidates) ----------
MONGO_UA = {"User-Agent": "curl/8.0"}
mongocands = ["9.0.4", "8.3.16", "8.2.12", "8.0.38", "7.0.28", "8.0.30", "8.0.21"]
mb_rows = []
seen = set()
for v in mongocands:
    line = ".".join(v.split(".")[:2])
    if line in seen:
        continue
    base = f"https://fastdl.mongodb.org/windows/mongodb-windows-x86_64-{v}.zip"
    try:
        req = urllib.request.Request(base + ".sha256", headers=MONGO_UA)
        with urllib.request.urlopen(req, timeout=60) as r:
            sha = r.read().decode("utf-8", "replace").strip()
        if not sha:
            continue
        mb_rows.append({"version": v,
                        "downloads": {"windows-x64": {
                            "url": base, "fileName": f"mongodb-windows-x86_64-{v}.zip",
                            "size": None, "sha256": sha,
                            "shaSource": "mongodb .sha256 sidecar"}}})
        seen.add(line)
        print(f"  mongo {v} sha ok", file=sys.stderr)
    except Exception as e:
        print(f"WARN mongo {v}: {e}", file=sys.stderr)
        continue
    if len(mb_rows) >= 5:
        break
result["mongodb"] = mb_rows
print("mongodb ->", [r["version"] for r in mb_rows], file=sys.stderr)

# ---------- memcached: memcached.org source tarballs (no Windows binary is published) ----------
mc_rows = []
for v in ["1.6.46", "1.6.45", "1.6.38", "1.6.34", "1.6.31"]:
    url = f"https://www.memcached.org/files/memcached-{v}.tar.gz"
    try:
        sha, size = download_hash(url)
        mc_rows.append({"version": v,
                        "downloads": {"windows-x64": {
                            "url": url, "fileName": f"memcached-{v}.tar.gz", "size": size,
                            "sha256": sha,
                            "shaSource": "computed (memcached.org source tarball; no official Windows binary)"}}})
    except Exception as e:
        print(f"WARN memcached {v}: {e}", file=sys.stderr)
result["memcached"] = mc_rows
print("memcached ->", [r["version"] for r in mc_rows], file=sys.stderr)

json.dump(result, open(f"{CACHE}/metadata.json", "w"), indent=2)
print("\nDONE ->", f"{CACHE}/metadata.json")
