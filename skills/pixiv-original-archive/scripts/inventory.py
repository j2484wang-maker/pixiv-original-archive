"""Read an exported page list, check its scope and plan portable folder names."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import unicodedata
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

FORMATS = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP", "gif": "GIF"}
ORIGINAL = re.compile(
    r"https://i\.pximg\.net/img-original/img/[0-9]{4}(?:/[0-9]{2}){5}/"
    r"([1-9][0-9]{0,18})_p([0-9]{1,7})\.(jpg|jpeg|png|webp|gif)"
)
AUTHOR = re.compile(r"(?:https://www\.pixiv\.net/(?:[a-zA-Z-]+/)?users/)?([1-9][0-9]{0,18})(?:/artworks|/illustrations|/manga)?/?")
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|CLOCK\$|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])(?:\s*\.|$)", re.I)
EPISODE = re.compile(
    r"第\s*([0-9零〇一二两兩三四五六七八九十百千]+)\s*[話话章回集巻卷篇]"
    r"|(?<![a-z])(?:ep(?:isode)?|ch(?:apter)?)\.?\s*#?\s*([0-9]{1,6})(?![0-9])", re.I
)
PART = re.compile(r"(?<![a-z])(?:part|pt)\.?\s*#?\s*([0-9]{1,6})(?![0-9])", re.I)
SEPARATORS = " \t_-:：/／・·~—–|｜【】[]「」『』()（）《》<>#"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "JSON contains a duplicate key")
        obj[key] = value
    return obj


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)


def number(value, field, minimum=1, maximum=10**19 - 1):
    require(type(value) in (str, int) and re.fullmatch(r"(?:0|[1-9][0-9]{0,18})", str(value)),
            f"Invalid {field}")
    n = int(value)
    require(minimum <= n <= maximum, f"Out of range: {field}")
    return n


def author_id(value):
    match = AUTHOR.fullmatch(str(value).strip().split("?", 1)[0].split("#", 1)[0])
    require(match, "Supply an author ID or a Pixiv user URL, not an artwork ID or URL")
    return match[1]


def source(url, pid, page):
    match = ORIGINAL.fullmatch(url) if isinstance(url, str) else None
    require(match and match[1] == str(pid) and match[2] == str(page),
            f"{pid}_p{page}: missing or mismatched img-original URL")
    return url.rsplit("/", 1)[1], FORMATS[match[3]]


def portable(value, limit):
    """A single safe component. Preserve distinguishing information on truncation."""
    require(isinstance(value, str), "Bad directory label")
    text = unicodedata.normalize("NFC", value).translate(str.maketrans('\\/:*?"<>|', '＼／：＊？＂＜＞｜'))
    text = "".join(c for c in text if unicodedata.category(c) not in {"Cc", "Cf", "Cs"}).strip(" .")
    text = re.sub(r"\s+", " ", text) or "_"
    if RESERVED.match(text):
        text = "_" + text
    if len(text) > limit or len(text.encode()) > 210:
        suffix = "~" + hashlib.sha256(text.encode()).hexdigest()[:8]
        base = text[:limit - len(suffix)]
        while len(base.encode()) > 200:
            base = base[:-1]
        text = base.rstrip(" .") + suffix
    return text


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.pieces = []

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "li", "div"}:
            self.pieces.append("\n")

    def handle_data(self, data):
        self.pieces.append(data)


def description(raw):
    parser = PlainText()
    parser.feed(raw or "")
    parser.close()
    return "".join(parser.pieces).strip()


def episode_number(s):
    if s.isascii() and s.isdecimal():
        return int(s) if len(s) <= 6 else None
    digits = {ch: i for i, ch in enumerate("零一二三四五六七八九")}
    digits.update({"〇": 0, "两": 2, "兩": 2})
    places = {"十": 10, "百": 100, "千": 1000}
    if len(s) > 10 or set(s) - digits.keys() - places.keys():
        return None
    if all(c in digits for c in s):
        return int("".join(str(digits[c]) for c in s)) if len(s) <= 6 else None
    total, digit, last = 0, 0, 10000
    for c in s:
        if c in digits:
            if digit:
                return None
            digit = digits[c]
        else:
            if places[c] >= last:
                return None
            last = places[c]
            total += (digit or 1) * last
            digit = 0
    return total + digit


def grouping(row, override, infer):
    title = unicodedata.normalize("NFKC", row["title"])
    episode, part_match = EPISODE.search(title), PART.search(title)
    chapter, part, series, basis = "", "", "单篇", "standalone"
    if infer:
        if episode:
            num = episode_number(episode[1] or episode[2])
            if num is not None:
                chapter = f"第{num:03d}话"
        if part_match:
            part = f"Part {int(part_match[1]):03d}"
        marker = min((m.start() for m in (episode, part_match) if m), default=0)
        prefix = title[:marker].strip(SEPARATORS)
        if prefix and (part or chapter):
            series, basis = prefix, "title"
    official = (row.get("seriesTitle") or "").strip()
    sid = row.get("seriesId")
    if sid not in (None, "", 0, "0"):
        sid = str(number(sid, "seriesId"))
        official = f"{official or 'Pixiv'} [S{sid}]"
    if official:
        series, basis = official, "pixiv"
        if row.get("seriesOrder") not in (None, "", 0, "0"):
            chapter = f"第{number(row['seriesOrder'], 'seriesOrder'):03d}篇"
    if override is not None:
        if isinstance(override, str):
            override = {"series": override}
        require(isinstance(override, dict) and override and not set(override) - {"series", "chapter", "part"},
                "A group must be a series name or an object with series/chapter/part")
        series, chapter, part = (override.get(k, v) for k, v in
                                 (("series", series), ("chapter", chapter), ("part", part)))
        require(all(isinstance(s, str) for s in (series, chapter, part)) and series.strip(), "Bad group name")
        basis = "manual"
    return {"series": series, "chapter": chapter, "part": part, "basis": basis}


def folder(work):
    name = portable((work["part"] + " " + work["title"]).strip(), 74)
    series = portable(work["series"], 45)
    if series.casefold() in {"_pixiv", ".git", ".github", ".codex", ".agents"}:
        series = "_" + series
    components = [series]
    if work["chapter"]:
        components.append(portable(work["chapter"], 28))
    components.append(f"{name} [{work['id']}]")
    return "/".join(components)


def inventory(path, author, groups_path=None, infer=True):
    author = author_id(author)
    items = read_json(path)
    require(isinstance(items, list) and items, "Expected the nonempty JSON array from Export crawl results")
    groups = read_json(groups_path) if groups_path else {}
    require(isinstance(groups, dict), "Groups must map work IDs to labels")
    by_id = {}
    unsupported = set()
    for i, r in enumerate(items, 1):
        require(isinstance(r, dict), f"Invalid record {i}")
        require(str(number(r.get("userId"), "userId")) == author, f"Record {i}: unexpected author")
        pid = str(number(r.get("idNum"), "idNum"))
        kind = number(r.get("type"), "type", 0)
        if kind not in (0, 1) or r.get("ugoiraInfo") or r.get("novelMeta"):
            unsupported.add(pid)
            continue
        count = number(r.get("pageCount"), f"{pid} pageCount", maximum=9999999)
        page = number(r.get("index"), f"{pid} index", 0, count - 1)
        require(r.get("id") == f"{pid}_p{page}", f"{pid}: mismatched page ID")
        name, _ = source(r.get("original"), pid, page)
        require(r.get("ext", name.rsplit(".", 1)[1]) == name.rsplit(".", 1)[1], f"{pid}: wrong extension")
        require(isinstance(r.get("title"), str) and r["title"].strip(), f"{pid}: no title")
        bucket = by_id.setdefault(pid, {})
        require(page not in bucket, f"{pid}: duplicate page {page}")
        bucket[page] = r
    require(not unsupported, f"Unsupported animation, novel or other type ({len(unsupported)} works): "
            + ", ".join(sorted(unsupported)[:25]) + ". Export static illustrations and manga separately.")
    require(all(v is not None for v in groups.values()), "Null group override")
    require(not set(groups) - set(by_id), "Group map has IDs outside this export")
    result = []
    for pid, pages in by_id.items():
        require(0 in pages, f"{pid}: missing first page")
        row = pages[0]
        count = int(row["pageCount"])
        require(len(pages) == count and max(pages) == count - 1,
                f"{pid}: incomplete page set, got {len(pages)} of {count}")
        require(all(r["title"] == row["title"] and int(r["type"]) == int(row["type"])
                    and int(r["pageCount"]) == count for r in pages.values()), f"{pid}: inconsistent page metadata")
        for field in ("seriesTitle", "description", "date"):
            require(isinstance(row.get(field) or "", str), f"{pid}: invalid {field}")
        dims = [row.get(k) for k in ("fullWidth", "fullHeight")]
        dims = [number(v, "size") for v in dims] if all(v not in (None, "", 0, "0") for v in dims) else []
        work = dict(id=pid, title=row["title"], date=row.get("date") or "", kind=int(row["type"]),
                    note=description(row.get("description")), first=dims,
                    urls=[pages[k]["original"] for k in range(count)],
                    **grouping(row, groups.get(pid), infer))
        work["folder"] = folder(work)
        result.append(work)
    return sorted(result, key=lambda w: int(w["id"]))


def compare_counts(works, roster=None, expected_works=None, expected_pages=None):
    actual = {w["id"]: len(w["urls"]) for w in works}
    require(expected_works is None or len(actual) == expected_works, "Unexpected number of works")
    require(expected_pages is None or sum(actual.values()) == expected_pages, "Unexpected number of images")
    if not roster:
        return "totals" if expected_works is not None or expected_pages is not None else "export"
    reference = {}
    with Path(roster).open(encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(f)
        for row in rows:
            key = str(number(row.get("id", row.get("作品ID")), "roster id"))
            require(key not in reference, f"Duplicate roster ID {key}")
            reference[key] = number(row.get("pages", row.get("主页图数")), "roster pages")
    if reference != actual:
        missing = reference.keys() - actual.keys()
        extra = actual.keys() - reference.keys()
        changed = {k for k in actual.keys() & reference.keys() if actual[k] != reference[k]}
        raise ValueError("Roster mismatch: " + ", ".join(
            f"{label}={len(values)} {sorted(values)[:10]}" for label, values in
            (("missing", missing), ("extra", extra), ("page counts", changed))))
    return "roster"


def summary(works):
    return {"works": len(works), "pages": sum(len(w["urls"]) for w in works),
            "grouping": dict(Counter(w["basis"] for w in works)),
            "formats": dict(Counter(u.rsplit(".", 1)[1] for w in works for u in w["urls"]))}
