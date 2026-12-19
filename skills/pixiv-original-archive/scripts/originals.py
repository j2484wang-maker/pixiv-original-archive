"""Local-only lookup, integrity checks and full image decoding."""
from __future__ import annotations

import hashlib
import os
import re
import warnings
from io import BytesIO
from pathlib import Path

from inventory import require, source
from storage import base_path, ordinary

MAX_BYTES = 256 * 1024 * 1024



def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_image(path):
    require(0 < path.stat().st_size <= MAX_BYTES, f"Empty or oversize file: {path.name}")
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    require(0 < len(data) <= MAX_BYTES, f"Invalid length: {path.name}")
    return data


def inspect(data, expected_format, first=()):
    from PIL import Image
    require(0 < len(data) <= MAX_BYTES, "Empty or oversize payload")
    if expected_format == "JPEG":
        require(data.startswith(b"\xff\xd8") and b"\xff\xd9" in data[-4096:], "Incomplete JPEG")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(BytesIO(data), formats=[expected_format]) as im:
                require(im.format == expected_format and not getattr(im, "is_animated", False),
                        "Wrong format or animated image")
                width, height = im.size
                require(not first or [width, height] == first, "First-page dimensions differ from export")
                im.verify()
            with Image.open(BytesIO(data), formats=[expected_format]) as im:
                im.load()
        except (Image.DecompressionBombWarning, Image.DecompressionBombError, SyntaxError, OSError,
                EOFError, OverflowError) as exc:
            raise ValueError(f"Image decode failed ({type(exc).__name__})") from exc
    return {"sha256": digest(data), "bytes": len(data), "width": width, "height": height,
            "format": expected_format}


def expected_names(works):
    return {source(u, w["id"], i)[0] for w in works for i, u in enumerate(w["urls"])}


def local_files(root, names, archived=()):
    root = base_path(root)
    require(root.is_dir(), "Source folder does not exist")
    found = {}
    ambiguous = set()

    def stop_on_error(exc):
        raise exc

    for directory, dirs, files in os.walk(root, onerror=stop_on_error):
        parent = Path(directory)
        for d in dirs:
            ordinary(parent / d)
        for name in files:
            if name not in names:
                continue
            candidate = parent / name
            ordinary(candidate)
            if name in found:
                ambiguous.add(name)
            found[name] = candidate
    missing = names - found.keys() - set(archived)
    require(not missing and not ambiguous,
            f"Source files missing={len(missing)} {sorted(missing)[:12]}, "
            f"ambiguous={len(ambiguous)} {sorted(ambiguous)[:12]}")
    return found


def checksums(path, names):
    """Parse SHA256SUMS. A line is data only. Never open a path from the checksum file."""
    if not path:
        return {}
    expected = {}
    with path.open("r", encoding="utf-8-sig") as f:
        for line_num, line in enumerate(f, 1):
            if not line.strip():
                continue
            match = re.fullmatch(r"([a-fA-F0-9]{64}) [ *](.+)", line.rstrip("\r\n"))
            require(match, f"Invalid SHA256SUMS entry at line {line_num}")
            name = match[2].replace("\\", "/").rsplit("/", 1)[-1]
            if name in names:
                require(name not in expected, f"Duplicate checksum for {name}")
                expected[name] = match[1].lower()
    missing = names - expected.keys()
    require(not missing, f"Reference lacks checksums for {len(missing)} images: {sorted(missing)[:8]}")
    return expected


def checked_source(path, work, page, reference):
    ordinary(path)
    name, fmt = source(work["urls"][page], work["id"], page)
    try:
        require(name == path.name, "Unexpected name")
        data = read_image(path)
        info = inspect(data, fmt, work["first"] if page == 0 else ())
        if reference:
            require(reference[name] == info["sha256"], "Does not match the reference SHA-256")
        return data, info
    except (OSError, ValueError) as exc:
        raise ValueError(f"{name}: {exc}") from exc
