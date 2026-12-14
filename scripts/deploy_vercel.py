#!/usr/bin/env python3
"""Publish a folder of static files to Vercel as a production deployment, through Vercel's REST API.

Usage:
    VERCEL_TOKEN=... python3 scripts/deploy_vercel.py site --project tech3000

The Vercel project is created on the first deploy (named after --project) and is then reused, so the
site keeps the same address (https://<project>.vercel.app, or a custom domain added in Vercel).
Needs only the Python standard library. VERCEL_TEAM_ID is optional: without it the token's default
team (a personal Hobby account) is used.
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

API = os.environ.get("VERCEL_API", "https://api.vercel.com")


def call(method, path, token, body=None, headers=None, team=None, tries=4):
    url = API + path
    if team:
        url += ("&" if "?" in url else "?") + "teamId=" + urllib.parse.quote(team)
    h = {"Authorization": f"Bearer {token}"}
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    for attempt in range(tries):
        req = urllib.request.Request(url, data=body, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                raw = r.read()
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:600]
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(10 * (attempt + 1))
                continue
            hint = " (is VERCEL_TOKEN right and not expired?)" if e.code in (401, 403) else ""
            sys.exit(f"Vercel {method} {path.split('?')[0]} failed: HTTP {e.code}{hint}\n{detail}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < tries - 1:
                time.sleep(10 * (attempt + 1))
                continue
            sys.exit(f"Vercel {method} {path.split('?')[0]} failed: {e}")


def collect(folder):
    files = []
    for root, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith("."):
                continue
            path = os.path.join(root, name)
            with open(path, "rb") as f:
                data = f.read()
            rel = os.path.relpath(path, folder).replace(os.sep, "/")
            files.append({"file": rel, "path": path, "sha": hashlib.sha1(data).hexdigest(), "size": len(data)})
    return files


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--project", required=True)
    args = ap.parse_args()
    token = os.environ.get("VERCEL_TOKEN", "").strip()
    if not token:
        sys.exit("VERCEL_TOKEN is not set.")
    team = os.environ.get("VERCEL_TEAM_ID", "").strip()
    if not team:
        team = (call("GET", "/v2/user", token).get("user") or {}).get("defaultTeamId") or ""

    files = collect(args.folder)
    if not any(f["file"] == "index.html" for f in files):
        sys.exit(f"No index.html in {args.folder}; refusing to publish.")
    print(f"Uploading {len(files)} files ({sum(f['size'] for f in files) / 1e6:.1f} MB) to Vercel...", flush=True)

    def upload(f):
        with open(f["path"], "rb") as fh:
            data = fh.read()
        call("POST", "/v2/files", token, data, team=team, headers={
            "Content-Type": "application/octet-stream", "Content-Length": str(len(data)),
            "x-vercel-digest": f["sha"]})

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(upload, files))

    dep = call("POST", "/v13/deployments?skipAutoDetectionConfirmation=1", token, {
        "name": args.project,
        "target": "production",
        "files": [{"file": f["file"], "sha": f["sha"], "size": f["size"]} for f in files],
        "projectSettings": {"framework": None, "buildCommand": None, "installCommand": None,
                            "devCommand": None, "outputDirectory": None},
    }, team=team)
    dep_id = dep.get("id")
    if not dep_id:
        sys.exit(f"Vercel didn't return a deployment: {json.dumps(dep)[:600]}")
    print(f"Deployment {dep_id} created; waiting for it to go live...", flush=True)

    state, started = dep.get("readyState"), time.time()
    while state not in ("READY", "ERROR", "CANCELED") and time.time() - started < 900:
        time.sleep(5)
        dep = call("GET", f"/v13/deployments/{dep_id}", token, team=team)
        state = dep.get("readyState")
    if state != "READY":
        sys.exit(f"Deployment ended as {state}: {json.dumps(dep.get('errorMessage') or dep.get('error') or '')[:600]}")
    aliases = dep.get("alias") or []
    print("Live at: " + ", ".join(f"https://{a}" for a in aliases) if aliases else f"Live at: https://{dep.get('url')}")


if __name__ == "__main__":
    main()
