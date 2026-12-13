#!/usr/bin/env python3
import json, re, hashlib, sys, time, urllib.request

CACHE = "F:/windows application development/DevEnv-Services/scratch/cache"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) registry-tool/1.0"}

def get(url, binary=False):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read() if binary else r.read().decode("utf-8", "replace")

def gh(url):
    req = urllib.request.Request(url, headers={**UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())

def pick(assets, pattern):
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

def gh_releases(repo, pages=1, per=25):
    out = []
    for p in range(1, pages + 1):
        for r in gh(f"https://api.github.com/repos/{repo}/releases?per_page={per}&page={p}"):
            out.append(r)
        time.sleep(0.3)
    return out

def download_hash(url, size_cap=200_000_000):
    req = urllib.request.Request(url, headers=UA)
    h = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(req, timeout=300) as r:
        while True:
            c = r.read(1 << 20)
            if not c: break
            size += len(c)
            h.update(c)
            if size > size_cap: raise RuntimeError("file too large")
    return h.hexdigest(), size

result = {}

GH_SERVICES = {
    "caddy":       ("caddyserver/caddy",  r"^caddy_\d+\.\d+\.\d+_windows_amd64\.zip$"),
    "frankenphp":  ("dunglas/frankenphp", r"^frankenphp-windows-x86_64\.zip$"),
    "deno":        ("denoland/deno",      r"^deno-x86_64-pc-windows-msvc\.zip$"),
    "meilisearch": ("meilisearch/meilisearch", r"meilisearch.*windows-amd64(\.exe)?$"),
    "mailpit":     ("axllent/mailpit",    r"mailpit_windows_amd64\.zip"),
    "mercure":     ("dunglas/mercure",   r"^mercure_Windows_x86_64\.zip$"),
    "rustfs":      ("rustfs/rustfs",     r"^rustfs-windows-x86_64-"),
    "bun":         ("oven-sh/bun",       r"^bun-windows-x64\.zip$"),
    "redis":       ("redis-windows/redis-windows", r"^Redis-[0-9.]+-Windows-x64-msys2-with-Service\.zip$"),
}

for sid, (repo, pat) in GH_SERVICES.items():
    rows = []
    try:
        for r in gh_releases(repo, pages=1, per=25):
            if r["prerelease"]: continue
            hit = pick(r.get("assets", []), pat)
            if hit:
                v = re.sub(r"^v", "", r["tag_name"])
                hit.update(version=v, releaseDate=(r.get("published_at") or "")[:10],
                           tag=r["tag_name"], releaseUrl=r.get("html_url"))
                rows.append(hit)
            if len(rows) >= 6: break
    except Exception as e:
        print(f"WARN {sid}: {e}", file=sys.stderr)
    result[sid] = rows
    print(sid, "->", [r["version"] for r in rows], file=sys.stderr)

# Go
try:
    goall = json.loads(get("https://go.dev/dl/?mode=json&include=all"))
    go_rows = []
    for rel in goall:
        if not rel.get("stable") or len(go_rows) >= 6: continue
        for f in rel["files"]:
            if f["os"] == "windows" and f["arch"] == "amd64" and f["kind"] == "archive":
                go_rows.append({
                    "version": rel["version"][2:],
                    "releaseDate": rel.get("date", ""),
                    "downloads": {"windows-x64": {
                        "url": f"https://go.dev/dl/{f['filename']}",
                        "fileName": f["filename"], "size": f["size"],
                        "sha256": f["sha256"], "shaSource": "go.dev release JSON"}},
                })
                break
        if len(go_rows) >= 6: break
    result["go"] = go_rows
    print("go ->", [r["version"] for r in go_rows], file=sys.stderr)
except Exception as e:
    print("WARN go:", e, file=sys.stderr)
    result["go"] = []

json.dump(result, open(f"{CACHE}/metadata_extra.json", "w"), indent=2)
print("SAVED extra metadata")
