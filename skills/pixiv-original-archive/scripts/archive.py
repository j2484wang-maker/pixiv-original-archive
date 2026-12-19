#!/usr/bin/env python3
"""Organize and verify local files from an authorized Pixiv export. No network access. See --help for commands."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from catalog import reports
from inventory import FORMATS, author_id, compare_counts, inventory, require, summary
from originals import (checked_source, checksums, digest, expected_names, inspect,
                       local_files, read_image)
from storage import (META, RECEIPTS, atomic, base_path, inside, jobs, merge, ordinary, previous,
                     receipts, record, records, write_manifest, writer)


def show(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def progress(message):
    print(message, file=sys.stderr, flush=True)


def check_file(path, work, page, rel, fmt, receipt, decode=True):
    require(receipt and receipt["rel"] == rel, f"Missing or mismatched receipt: {path.name}")
    data = read_image(path)
    require(len(data) == receipt["bytes"] and digest(data) == receipt["sha256"],
            f"SHA-256 or size mismatch: {path.name}")
    require(receipt["reference_hash"] in (receipt["sha256"], None), "Reference hash mismatch")
    if decode:
        info = inspect(data, fmt, work["first"] if page == 0 else ())
        require(all(info[k] == receipt[k] for k in info), "Receipt differs from decoded file")
    return len(data)


def survey(works, files, reference):
    total = count = 0
    formats, hashes = Counter(), Counter()
    errors = []
    for w in works:
        for p, url in enumerate(w["urls"]):
            try:
                data, info = checked_source(files[url.rsplit("/", 1)[1]], w, p, reference)
                total += len(data)
                formats[info["format"]] += 1
                hashes[info["sha256"]] += 1
                count += 1
                if count % 500 == 0:
                    progress(f"Checked {count} local files")
            except (ValueError, OSError) as exc:
                errors.append(str(exc))
    require(not errors, f"{len(errors)} failed check(s): " + " | ".join(errors[:10]))
    return {"checked": count, "bytes": total, "formats": dict(formats),
            "reference_matches": len(reference), "distinct_contents": len(hashes)}


def import_files(root, state, db, files, reference, limit=None):
    saved = records(db)
    copied = reused = recovered = 0
    total = sum(1 for _ in jobs(state, True))
    for w, p, url, rel, fmt in jobs(state, True):
        path = inside(root, rel)
        prior = saved.get(url)
        name = path.name
        if path.is_file() and prior:
            check_file(path, w, p, rel, fmt, prior, decode=False)
            if name in files:
                ordinary(files[name])
                require(digest(read_image(files[name])) == prior["sha256"], f"Source changed: {name}")
            require(not reference or reference[name] == prior["sha256"], f"Reference mismatch: {name}")
            reused += 1
            continue
        if limit is not None and copied >= limit:
            break
        require(not path.exists() or path.is_file(), f"Target is not a regular file: {name}")
        require(name in files, f"Source file needed for recovery: {name}")
        data, info = checked_source(files[name], w, p, reference)
        if prior:
            require(prior["sha256"] == info["sha256"] and prior["rel"] == rel,
                    f"Input changed since first import: {name}")
        if path.exists():
            require(read_image(path) == data, f"Local file conflicts with source: {name}")
            recovered += 1
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            inside(root, rel)
            atomic(path, data)
            require(digest(read_image(path)) == info["sha256"], f"Readback failed: {name}")
            copied += 1
        if not prior:
            record(db, url, rel, info, reference.get(name))
        if copied == 1 or copied % 100 == 0:
            progress(f"Copied {copied}, reused {reused}, export pages {total}")
    return {"copied": copied, "reused": reused, "recovered": recovered,
            "remaining": total - copied - reused - recovered}


def extras(root, expected):
    n = 0

    def stop_on_error(exc):
        raise exc

    for directory, dirs, files in os.walk(root, onerror=stop_on_error):
        parent = Path(directory)
        if parent == root and META in dirs:
            dirs.remove(META)
        for d in dirs:
            ordinary(parent / d)
        for name in files:
            path = parent / name
            if path.suffix[1:].lower() in FORMATS:
                ordinary(path)
                if path.relative_to(root).as_posix() not in expected:
                    n += 1
    return n


def audit(root, state, saved):
    expected, urls = set(), set()
    hashes, formats = Counter(), Counter()
    errors = []
    verified = total_bytes = reference_count = 0
    for w, p, url, rel, fmt in jobs(state):
        expected.add(rel)
        urls.add(url)
        try:
            path = inside(root, rel)
            row = saved.get(url)
            require(path.is_file(), "Missing file")
            total_bytes += check_file(path, w, p, rel, fmt, row)
            hashes[row["sha256"]] += 1
            formats[fmt] += 1
            reference_count += row["reference_hash"] is not None
            verified += 1
            if verified % 500 == 0:
                progress(f"Verified {verified} files")
        except (OSError, ValueError) as exc:
            errors.append(f"{w['id']}_p{p}: {exc}")
    require(not errors, f"{len(errors)} invalid page(s), first errors: " + " | ".join(errors[:10]))
    require(set(saved) == urls, "Receipts contain unexpected URLs")
    return {"checked_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "author": state["author"], "works": len(state["works"]), "verified": verified,
            "latest_export": len(state["current"]), "scope": state["scope"],
            "bytes": total_bytes, "formats": dict(formats), "distinct_contents": len(hashes),
            "reference_at_import": reference_count, "unlisted_images": extras(root, expected)}


def plan(args):
    author = author_id(args.author)
    fresh = inventory(args.export, author, args.groups, not args.no_infer)
    scope = compare_counts(fresh, args.roster, args.expect_works, args.expect_pages)
    root = base_path(args.out) if args.out else None
    old = previous(root) if root else None
    state, kept = merge(old, author, fresh, scope)
    archived = set()
    if root:
        saved = {}
        if args.action != "check" and old and inside(root, RECEIPTS).is_file():
            with receipts(root) as db:
                saved = records(db)
        for _, _, url, rel, _ in jobs(state):
            path = inside(root, rel)
            if url in saved and saved[url]["rel"] == rel and path.is_file():
                archived.add(path.name)
    names = expected_names(fresh)
    if args.source:
        src = base_path(args.source)
        require(not root or not (src.is_relative_to(root) or root.is_relative_to(src)),
                "Source and output must be separate, non-nested directories")
        files = local_files(src, names, archived)
    else:
        files = {}
    reference = checksums(args.sha256, names)
    info = dict(author=author, scope=scope, **summary(fresh),
                new_works=len(state["works"]) - (len(old["works"]) if old else 0),
                retained_works=len(state["works"]) - len(fresh), frozen_folder_ids=kept)
    if args.action == "plan":
        show({**info, "located": len(files), "archive_candidates": len(names & archived),
              "reference_entries": len(reference)})
        if args.list:
            for w in state["works"]:
                show({"id": w["id"], "basis": w["basis"], "folder": w["folder"], "pages": len(w["urls"])})
        return 0
    if args.action == "check":
        show({**info, **survey(fresh, files, reference)})
        return 0
    progress(json.dumps(info, ensure_ascii=False))
    with writer(root):
        if (root / META / "manifest.json").exists():
            require(previous(root) == old, "Archive changed after planning. Run again.")
        else:
            require(old is None and all(p.name == META for p in root.iterdir()), "Output changed after planning")
        write_manifest(root, state)
        with receipts(root, writable=True) as db:
            copied = import_files(root, state, db, files, reference, args.limit)
            if copied["remaining"]:
                show({"status": "partial", **copied})
                return 2
            saved = records(db)
        report = audit(root, state, saved)
        reports(root, state, saved, report)
        show({**copied, **report, "index": str(root / META / "index.html")})
        return 0


def verify(args):
    root = base_path(args.out)
    state = previous(root)
    require(state, "Archive not found")
    current = set(state["current"])
    latest = [w for w in state["works"] if w["id"] in current]
    if args.export:
        fresh = inventory(args.export, state["author"])
        require({w["id"]: w["urls"] for w in fresh} == {w["id"]: w["urls"] for w in latest},
                "Export does not match the stored original URLs")
    if args.roster:
        compare_counts(latest, args.roster)
    with receipts(root) as db:
        saved = records(db)
    report = audit(root, state, saved)
    reference = checksums(args.sha256, expected_names(latest))
    if reference:
        for w in latest:
            for url in w["urls"]:
                name = url.rsplit("/", 1)[1]
                require(reference[name] == saved[url]["sha256"], f"Reference differs: {name}")
    report["latest_reference_matches"] = len(reference)
    if args.reports:
        with writer(root):
            require(previous(root) == state, "Archive changed during verification")
            reports(root, state, saved, report)
    show({**report, "checked_against_export": bool(args.export), "checked_against_roster": bool(args.roster)})
    return 0


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for verb, help_text in (("plan", "Preview grouping and local file coverage, no writes"),
                            ("check", "Check existing source files, no writes"),
                            ("import", "Copy local files, verify the archive and write reports")):
        cmd = actions.add_parser(verb, help=help_text)
        cmd.add_argument("export", type=Path, help="Powerful Pixiv Downloader crawl-results JSON")
        cmd.add_argument("--author", required=True, help="Expected Pixiv author ID or user URL")
        cmd.add_argument("--source", type=Path, required=verb != "plan", help="Folder of existing local images")
        cmd.add_argument("--out", type=Path, required=verb == "import", help="Dedicated archive directory")
        cmd.add_argument("--roster", type=Path, help="Independent CSV of id,pages")
        cmd.add_argument("--sha256", type=Path, help="Independently trusted SHA256SUMS file")
        cmd.add_argument("--expect-works", type=int)
        cmd.add_argument("--expect-pages", type=int)
        cmd.add_argument("--groups", type=Path, help="Local JSON map of work IDs to group overrides")
        cmd.add_argument("--no-infer", action="store_true", help="Disable title-based grouping")
        if verb == "plan":
            cmd.add_argument("--list", action="store_true", help="Print each planned folder with its basis")
        if verb == "import":
            cmd.add_argument("--limit", type=int, help="Stop after N new copies for a pilot run")
    cmd = actions.add_parser("verify", help="Offline verification of every stored work")
    cmd.add_argument("--out", type=Path, required=True)
    cmd.add_argument("--export", type=Path, help="Compare latest original addresses to this export")
    cmd.add_argument("--roster", type=Path, help="Check latest work IDs and page counts")
    cmd.add_argument("--sha256", type=Path, help="Check latest work hashes against independent SHA256SUMS")
    cmd.add_argument("--reports", action="store_true", help="Refresh offline HTML and CSV after success")
    args = parser.parse_args(argv)
    if getattr(args, "limit", None) is not None:
        require(args.limit > 0, "Use a positive limit")
    if args.action != "plan":
        try:
            import PIL.Image  # noqa: F401
        except ImportError as exc:
            raise ValueError("Install Pillow for local image validation") from exc
    return verify(args) if args.action == "verify" else plan(args)


if __name__ == "__main__":
    try:
        sys.exit(cli())
    except KeyboardInterrupt:
        sys.exit("Interrupted. Run the same import command to resume.")
    except (ValueError, OSError, sqlite3.Error) as error:
        sys.exit(f"Stopped: {error}")
