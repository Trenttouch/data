#!/usr/bin/env python3
"""Remove release assets that are no longer referenced by packages.txt.

Run this only after the new packages.txt has been uploaded to the Release and
committed to the distribution repository. An interrupted cleanup then leaves
only harmless unreferenced assets; it can never remove an asset that the
published manifest still needs.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


DEFAULT_API_URL = "https://api.github.com"


def referenced_asset_names(manifest: str, asset_base: str) -> set[str]:
    """Return installer/icon basenames referenced by a packages.txt manifest."""
    base = asset_base.rstrip("/") + "/"
    names: set[str] = set()
    for line in manifest.splitlines():
        key, separator, value = line.strip().partition(":")
        if not separator or key not in ("url", "icon url"):
            continue
        url = value.strip()
        if not url.startswith(base):
            continue
        path = urllib.parse.urlsplit(url).path
        name = urllib.parse.unquote(path.rsplit("/", 1)[-1])
        if name:
            names.add(name)
    return names


def request_json(method: str, url: str, token: str) -> object:
    """Call the GitHub REST API, retrying transient failures."""
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "mse-pack-publisher",
    }
    for attempt in range(1, 5):
        request = urllib.request.Request(url, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            retry_after = exc.headers.get("Retry-After")
            rate_limited = exc.code == 429 or (
                exc.code == 403 and (retry_after or exc.headers.get("X-RateLimit-Remaining") == "0")
            )
            if attempt < 4 and (rate_limited or exc.code >= 500):
                delay = float(retry_after) if retry_after and retry_after.isdigit() else attempt * 2
                print(f"GitHub API returned HTTP {exc.code}; retrying in {delay:g}s", file=sys.stderr)
                time.sleep(delay)
                continue
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"{method} {url} failed with HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            if attempt < 4:
                delay = attempt * 2
                print(f"GitHub API network error ({exc.reason}); retrying in {delay}s", file=sys.stderr)
                time.sleep(delay)
                continue
            raise RuntimeError(f"{method} {url} failed: {exc.reason}") from exc
    raise AssertionError("unreachable")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--asset-base", required=True,
                        help="Release asset URL prefix embedded in packages.txt")
    parser.add_argument("--repo", required=True, help="Distribution repository, owner/name")
    parser.add_argument("--tag", required=True, help="Release tag whose assets can be pruned")
    parser.add_argument("--apply", action="store_true", help="Actually delete stale assets (default is a dry run)")
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    args = parser.parse_args()

    desired = referenced_asset_names(args.manifest.read_text(encoding="utf-8-sig"), args.asset_base)
    if not desired:
        print("error: packages.txt references no assets under the configured release base; refusing to delete anything", file=sys.stderr)
        return 1

    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("error: GH_TOKEN is required", file=sys.stderr)
        return 1

    release_url = f"{args.api_url.rstrip('/')}/repos/{args.repo}/releases/tags/{args.tag}"
    release = request_json("GET", release_url, token)
    assets = release.get("assets", [])
    actual = {asset["name"] for asset in assets}
    stale = sorted(asset for asset in assets if asset["name"] not in desired)

    print(f"Manifest references {len(desired)} asset(s); Release {args.tag} contains {len(actual)}; stale: {len(stale)}")
    if not stale:
        return 0
    for asset in stale:
        print(f"  stale: {asset['name']} ({asset['size']} bytes)")
    if not args.apply:
        print("Dry run: no assets were deleted. Pass --apply to delete these assets.")
        return 0

    for asset in stale:
        asset_id = asset["id"]
        request_json("DELETE", f"{args.api_url.rstrip('/')}/repos/{args.repo}/releases/assets/{asset_id}", token)
        print(f"  deleted: {asset['name']}")
        time.sleep(0.25)

    # Confirm that cleanup left every referenced asset in place and removed the stale ones.
    check = request_json("GET", release_url, token)
    remaining = {asset["name"] for asset in check.get("assets", [])}
    missing = sorted(desired - remaining)
    leftover = sorted(asset["name"] for asset in stale if asset["name"] in remaining)
    if missing or leftover:
        print(f"error: post-cleanup check failed; missing referenced={missing!r}, stale remaining={leftover!r}", file=sys.stderr)
        return 1
    print(f"Cleaned Release {args.tag}: {len(stale)} stale asset(s) removed; all {len(desired)} referenced asset(s) remain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
