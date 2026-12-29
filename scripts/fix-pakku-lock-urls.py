#!/usr/bin/env python3

"""
fix-pakku-lock-urls.py
Repair CurseForge CDN URLs that Pakku built with its broken fallback path.

Pakku 1.6.0's CurseForge.fetchAlternativeDownloadUrl() produces

    https://edge.forgecdn.net/files/<fileId[:4]>/<fileId[4:]>/<fileName>

when the CurseForge API returns downloadUrl=null (projects that set
allowModDistribution=false).  That split is only correct for 7-digit file
IDs.  The CDN addresses these files using the last three digits as the
second path segment:

    https://edge.forgecdn.net/files/<fileId[:-3]>/<int(fileId[-3:])>/<fileName>

e.g. file ID 10598462 is files/10598/462/, not files/1059/8462/.
This script rewrites the malformed URLs in pakku-lock.json in place.
Only the affected URL strings are edited, so the rest of the lockfile
(formatting, key order, hashes, ...) is left untouched.

Usage:
    python3 .github/scripts/fix-pakku-lock-urls.py [pakku-lock.json]
    python3 .github/scripts/fix-pakku-lock-urls.py --check [pakku-lock.json]
"""

from __future__ import annotations

import argparse
import codecs
import json
import pathlib
import re
import sys
from dataclasses import dataclass
from typing import Any


FORGECDN_HOSTS = {"edge.forgecdn.net", "mediafilez.forgecdn.net"}

# https://host/files/<first>/<second>/<file name>
FORGECDN_URL_RE = re.compile(
    r"^(?P<base>https?://(?P<host>[^/]+))/files/"
    r"(?P<prefix>\d+)/(?P<suffix>\d+)/(?P<tail>.+)$"
)


@dataclass(frozen=True)
class UrlFix:
    slug: str
    file_id: str
    old_url: str
    new_url: str


def canonical_curseforge_url(url: str, file_id: str) -> str | None:
    """Return the corrected URL, or None if the URL is not malformed."""
    file_id = str(file_id).strip()
    if not file_id.isdigit() or len(file_id) <= 3:
        return None

    match = FORGECDN_URL_RE.match(url)
    if match is None or match.group("host").lower() not in FORGECDN_HOSTS:
        return None

    prefix = file_id[:-3]
    raw_suffix = file_id[-3:]
    suffix = str(int(raw_suffix))
    accepted_suffixes = {suffix, raw_suffix}  # unpadded canonical or old zero-padded form
    if match.group("prefix") == prefix and match.group("suffix") in accepted_suffixes:
        return None

    return f"{match.group('base')}/files/{prefix}/{suffix}/{match.group('tail')}"


def find_malformed_urls(lock: Any) -> tuple[list[UrlFix], int]:
    """Collect malformed CurseForge URLs from a parsed pakku-lock.json."""
    fixes: list[UrlFix] = []
    checked = 0
    if not isinstance(lock, dict):
        return fixes, checked

    projects = lock.get("projects")
    if not isinstance(projects, list):
        return fixes, checked

    for project in projects:
        if not isinstance(project, dict):
            continue
        slug = project.get("slug")
        project_slug = ""
        if isinstance(slug, dict):
            for value in slug.values():
                if isinstance(value, str) and value:
                    project_slug = value
                    break

        files = project.get("files")
        if not isinstance(files, list):
            continue
        for project_file in files:
            if not isinstance(project_file, dict) or project_file.get("type") != "curseforge":
                continue
            url = project_file.get("url")
            file_id = project_file.get("id")
            if not isinstance(url, str) or file_id is None:
                continue
            match = FORGECDN_URL_RE.match(url)
            if match is None or match.group("host").lower() not in FORGECDN_HOSTS:
                continue
            checked += 1
            corrected = canonical_curseforge_url(url, str(file_id))
            if corrected is not None:
                fixes.append(
                    UrlFix(slug=project_slug, file_id=str(file_id), old_url=url, new_url=corrected)
                )

    return fixes, checked


def apply_fixes(text: str, fixes: list[UrlFix]) -> str:
    """Patch only the URL literals in the raw lockfile text."""
    for fix in fixes:
        old_literal = json.dumps(fix.old_url, ensure_ascii=False)
        new_literal = json.dumps(fix.new_url, ensure_ascii=False)
        if old_literal not in text:
            raise ValueError(f"URL literal not found in lockfile: {fix.old_url}")
        text = text.replace(old_literal, new_literal)
    return text


def log(message: str) -> None:
    print(f"[fix-pakku-lock-urls] {message}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Repair malformed CurseForge CDN URLs in a Pakku lockfile."
    )
    parser.add_argument(
        "lockfile",
        nargs="?",
        default=pathlib.Path("../pakku-lock.json"),
        type=pathlib.Path,
        help="path to pakku-lock.json (default: ./pakku-lock.json)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="report malformed URLs and exit with status 1 without modifying the file",
    )
    args = parser.parse_args(argv)

    lock_path: pathlib.Path = args.lockfile
    if not lock_path.is_file():
        print(f"[fix-pakku-lock-urls] Lockfile not found: {lock_path}", file=sys.stderr)
        return 1

    raw = lock_path.read_bytes()
    has_bom = raw.startswith(codecs.BOM_UTF8)
    try:
        text = raw[len(codecs.BOM_UTF8):].decode("utf-8") if has_bom else raw.decode("utf-8")
        lock = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"[fix-pakku-lock-urls] Cannot parse {lock_path}: {exc}", file=sys.stderr)
        return 1

    fixes, checked = find_malformed_urls(lock)
    if not fixes:
        log(f"{lock_path}: checked {checked} CurseForge URL(s), all good.")
        return 0

    log(f"{lock_path}: found {len(fixes)} malformed CurseForge URL(s) out of {checked} checked:")
    for fix in fixes:
        log(f"  - {fix.slug or '<unknown>'} (file ID {fix.file_id})")
        log(f"      - {fix.old_url}")
        log(f"      + {fix.new_url}")

    if args.check:
        log("Run this script without --check to repair them.")
        return 1

    try:
        new_text = apply_fixes(text, fixes)
        json.loads(new_text)  # sanity check: result must still be valid JSON
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"[fix-pakku-lock-urls] Failed to patch {lock_path}: {exc}", file=sys.stderr)
        return 1

    lock_path.write_bytes((codecs.BOM_UTF8 if has_bom else b"") + new_text.encode("utf-8"))
    log(f"Repaired {len(fixes)} URL(s) in {lock_path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
