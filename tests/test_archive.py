"""Offline integration tests with synthetic solid-color pixels and fictitious metadata."""
import copy
import csv
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "pixiv-original-archive" / "scripts"))
import archive
from inventory import episode_number, inventory, portable
from storage import inside, previous, receipts, records


def encode(fmt, size):
    out = io.BytesIO()
    Image.new("RGB", size, (50, 100, 150)).save(out, format=fmt)
    return out.getvalue()


def row(pid, title, i=0, count=1, ext="png", **fields):
    key = f"{pid}_p{i}"
    return dict(userId="42", idNum=pid, id=key, type=0, title=title, index=i, pageCount=count,
                fullWidth=8, fullHeight=5, isOriginal=False, ext=ext, date="2000-01-01",
                original=f"https://i.pximg.net/img-original/img/2000/01/01/00/00/00/{key}.{ext}",
                **fields)


def put(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8-sig")
    return path


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "a":
            self.links.append(dict(attrs)["href"])


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.src = self.base / "输入 图库"
        self.out = self.base / "分类 #1"
        self.src.mkdir()
        self.meta = self.out / "_pixiv"
        self.rows = [
            row(101, "潮汐 第十二話 Part 2", 1, 2, "jpg"),
            row(101, "潮汐 第十二話 Part 2", 0, 2),
            row(102, "小雨 #1", seriesTitle="图鉴", seriesId="7", seriesOrder=2),
            row(103, "旅途"),
        ]
        self.export = put(self.base / "export.json", self.rows)
        self.roster = self.base / "roster.csv"
        self.roster.write_text("id,pages\n101,2\n102,1\n103,1\n", encoding="utf-8-sig")
        self.data = {}
        for r in self.rows:
            name = r["id"] + "." + r["ext"]
            content = encode("JPEG", (3, 2)) if r["ext"] == "jpg" else encode("PNG", (8, 5))
            self.data[name] = content
            path = self.src / ("深层" if r["index"] else "") / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
        self.sums = self.base / "SHA256SUMS.txt"
        self.sums.write_text("".join(f"{hashlib.sha256(v).hexdigest()}  原图/{k}\n" for k, v in self.data.items()),
                             encoding="utf-8")
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network used"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def cmd(self, action, *extra, status=0):
        args = [action]
        if action != "verify":
            args += [str(self.export), "--author", "https://www.pixiv.net/users/42/artworks",
                     "--source", str(self.src)]
        if action != "check":
            args += ["--out", str(self.out)]
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            self.assertEqual(archive.cli(args + [str(a) for a in extra]), status)
        return json.loads(buf.getvalue().splitlines()[0])

    def test_preview_and_source_check_are_read_only(self):
        before = {p: p.read_bytes() for p in self.base.rglob("*") if p.is_file()}
        result = self.cmd("plan", "--roster", self.roster, "--expect-works", 3, "--expect-pages", 4, "--list")
        self.assertEqual(result["scope"], "roster")
        self.assertEqual(result["located"], 4)
        self.assertEqual(result["grouping"], {"title": 1, "pixiv": 1, "standalone": 1})
        result = self.cmd("check", "--sha256", self.sums)
        self.assertEqual(result["reference_matches"], 4)
        self.assertEqual(result["distinct_contents"], 2)
        self.assertFalse(self.out.exists())
        self.assertEqual(before, {p: p.read_bytes() for p in self.base.rglob("*") if p.is_file()})

    def test_round_trip_bytes_and_index(self):
        result = self.cmd("import", "--roster", self.roster, "--sha256", self.sums)
        self.assertEqual((result["verified"], result["reference_at_import"]), (4, 4))
        self.assertEqual(result["bytes"], sum(map(len, self.data.values())))
        self.assertEqual(result["unlisted_images"], 0)
        state = previous(self.out)
        self.assertEqual(state["works"][0]["folder"], "潮汐/第012话/Part 002 潮汐 第十二話 Part 2 [101]")
        self.assertTrue(state["works"][1]["folder"].startswith("图鉴 [S7]/第002篇/"))
        for w, p, url, rel, fmt in archive.jobs(state):
            path = inside(self.out, rel)
            self.assertEqual(path.read_bytes(), self.data[path.name])
        with receipts(self.out) as db:
            saved = records(db)
        self.assertEqual(saved[self.rows[0]["original"]]["width"], 3)
        self.assertEqual(self.cmd("verify", "--export", self.export, "--roster", self.roster,
                                  "--sha256", self.sums, "--reports")["latest_reference_matches"], 4)
        page = Links()
        page.feed((self.meta / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(len(page.links), 7)
        for link in page.links:
            self.assertTrue(link.startswith("../"))
            self.assertTrue((self.meta / unquote(link)).exists())
        self.assertEqual(self.cmd("check", "--sha256", self.meta / "SHA256SUMS.txt")["checked"], 4)
        self.assertEqual(self.cmd("import")["reused"], 4)

    def test_partial_resume_and_missing_disk_file(self):
        self.assertEqual(self.cmd("import", "--limit", 1, status=2)["remaining"], 3)
        self.assertFalse((self.meta / "index.html").exists())
        self.assertEqual(self.cmd("import")["reused"], 1)
        path = next(self.out.rglob("102_p0.png"))
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing file"):
            self.cmd("verify")
        self.assertEqual(self.cmd("import")["copied"], 1)
        self.assertEqual(path.read_bytes(), self.data[path.name])

    def test_file_conflict_never_overwrites(self):
        self.cmd("import")
        path = next(self.out.rglob("103_p0.png"))
        path.write_bytes(b"do not replace")
        for action in ("import", "verify"):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.cmd(action)
        self.assertEqual(path.read_bytes(), b"do not replace")

    def test_crash_between_copy_and_receipt(self):
        with patch.object(archive, "record", side_effect=OSError("simulated interruption")):
            with self.assertRaisesRegex(OSError, "interruption"):
                self.cmd("import")
        self.assertEqual(self.cmd("import")["recovered"], 1)
        self.assertEqual(self.cmd("verify")["verified"], 4)

    def test_full_export_with_only_new_local_inputs(self):
        self.cmd("import")
        self.src = self.base / "new-only"
        self.src.mkdir()
        self.rows.append(row(104, "新篇章"))
        put(self.export, self.rows)
        (self.src / "104_p0.png").write_bytes(self.data["101_p0.png"])
        plan = self.cmd("plan")
        self.assertEqual((plan["located"], plan["archive_candidates"]), (1, 4))
        with self.assertRaisesRegex(ValueError, "missing=4"):
            self.cmd("check")
        result = self.cmd("import")
        self.assertEqual((result["copied"], result["reused"], result["verified"]), (1, 4, 5))
        next(self.out.rglob("102_p0.png")).write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.cmd("import")

    def test_incremental_preserves_history(self):
        self.cmd("import")
        self.rows = [row(104, "新篇章")]
        (self.src / "104_p0.png").write_bytes(self.data["101_p0.png"])
        put(self.export, self.rows)
        self.assertEqual(self.cmd("plan")["retained_works"], 3)
        result = self.cmd("import")
        self.assertEqual((result["works"], result["latest_export"], result["copied"]), (4, 1, 1))
        self.assertEqual(self.cmd("verify", "--export", self.export)["verified"], 5)
        self.rows[0]["original"] = self.rows[0]["original"].replace("2000", "2001")
        put(self.export, self.rows)
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.cmd("import")
        self.assertEqual(self.cmd("verify")["verified"], 5)

    def test_wrong_author_missing_pages_thumbnails_animations(self):
        for change in ({"userId": "43"}, {"index": False}, {"id": "101_p0"}, {"type": 2}, {"type": 3},
                       {"pageCount": 9}, {"ext": "png"}, {"title": "inconsistent"},
                       {"original": self.rows[0]["original"].replace("img-original", "img-master")},
                       {"original": self.rows[0]["original"].replace("i.pximg.net", "example.org")},
                       {"original": self.rows[0]["original"].replace("101_p1", "101_p0")},
                       {"original": self.rows[0]["original"] + "?id=1"}):
            with self.subTest(change=change):
                rows = copy.deepcopy(self.rows)
                rows[0].update(change)
                put(self.export, rows)
                with self.assertRaises(ValueError):
                    self.cmd("import")
        for rows in (self.rows[1:], self.rows + self.rows[:1], [], {"items": self.rows}):
            put(self.export, rows)
            with self.assertRaises(ValueError):
                self.cmd("plan")
        self.assertFalse(self.out.exists())

    def test_incomplete_or_ambiguous_input(self):
        (self.src / "101_p0.png").rename(self.src / "renamed.png")
        with self.assertRaisesRegex(ValueError, "missing=1"):
            self.cmd("import")
        (self.src / "renamed.png").rename(self.src / "101_p0.png")
        (self.src / "深层" / "101_p0.png").write_bytes(self.data["101_p0.png"])
        with self.assertRaisesRegex(ValueError, "ambiguous=1"):
            self.cmd("import")
        self.assertFalse(self.out.exists())

    def test_bad_pixels_first_dimensions_and_checksum(self):
        for data in (b"<html>", self.data["101_p0.png"][:30], encode("PNG", (4, 3)),
                     encode("JPEG", (8, 5)), encode("PNG", (8, 5)) + b"different"):
            with self.subTest(length=len(data)):
                (self.src / "101_p0.png").write_bytes(data)
                with self.assertRaises(ValueError):
                    self.cmd("check", "--sha256", self.sums)
        (self.src / "101_p0.png").write_bytes(self.data["101_p0.png"])
        (self.src / "深层" / "101_p1.jpg").write_bytes(self.data["101_p1.jpg"][:-2])
        with self.assertRaisesRegex(ValueError, "Incomplete JPEG"):
            self.cmd("check")

    def test_independent_scope(self):
        for text in ("id,pages\n101,2\n", "id,pages\n101,2\n101,2\n", "id,pages\n101,2\n102,2\n103,1\n"):
            self.roster.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                self.cmd("plan", "--roster", self.roster)
        self.roster.write_text("主页页码,作品ID,主页图数\n1,101,2\n1,102,1\n1,103,1\n", encoding="utf-8")
        self.assertEqual(self.cmd("plan", "--roster", self.roster)["scope"], "roster")
        for flag in ("--expect-pages", "--expect-works"):
            with self.assertRaises(ValueError):
                self.cmd("plan", flag, 9)
        self.sums.write_text("0" * 64 + "  101_p0.png\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "lacks checksums"):
            self.cmd("check", "--sha256", self.sums)

    def test_path_safety_manual_overrides_and_inference(self):
        self.assertEqual(episode_number("一百零二"), 102)
        self.assertEqual(episode_number("二十一"), 21)
        self.assertEqual(episode_number("○一"), None)
        self.assertEqual(portable("CON.jpg", 30), "_CON.jpg")
        self.assertLessEqual(len(portable("海" * 200, 74).encode()), 210)
        groups = put(self.base / "groups.json", {"101": {"series": "../../CON", "chapter": "A/B", "part": ""}})
        self.cmd("import", "--groups", groups)
        w = previous(self.out)["works"][0]
        self.assertEqual(w["basis"], "manual")
        self.assertNotIn("..", w["folder"].split("/"))
        self.assertEqual(self.cmd("plan")["frozen_folder_ids"], ["101"])
        self.assertEqual(inventory(self.export, "42", infer=False)[0]["basis"], "standalone")
        self.assertTrue(all(f.is_relative_to(self.out) for f in self.out.rglob("*.png")))
        put(groups, {"999": "unspecified"})
        with self.assertRaises(ValueError):
            self.cmd("plan", "--groups", groups)

    def test_no_unrelated_or_nested_output(self):
        self.out.mkdir()
        (self.out / "keep.png").write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "empty directory"):
            self.cmd("import")
        self.out = self.src / "nested"
        with self.assertRaisesRegex(ValueError, "non-nested"):
            self.cmd("import")
        self.assertFalse(self.out.exists())

    def test_manifest_path_tampering(self):
        self.cmd("import")
        state = previous(self.out)
        state["works"][0]["folder"] = "../elsewhere"
        put(self.meta / "manifest.json", state)
        with self.assertRaisesRegex(ValueError, "folder"):
            self.cmd("verify")

    def test_hard_link_rejected(self):
        target = self.src / "outside-link"
        try:
            os.link(self.src / "101_p0.png", target)
        except OSError:
            self.skipTest("No hard links on this filesystem")
        with self.assertRaisesRegex(ValueError, "multiply linked"):
            self.cmd("plan")

    def test_hostile_title_and_caption_stay_inert(self):
        self.rows[-1].update(title='=1+2 <script>alert(1)</script> ?"/:|',
                             description="&lt;img src=x onerror=1&gt;<br>&lt;/script&gt;")
        put(self.export, self.rows)
        self.cmd("import")
        text = (self.meta / "index.html").read_text(encoding="utf-8")
        page = Links()
        page.feed(text)
        self.assertEqual(page.tags.count("script"), 1)
        self.assertNotIn("img", page.tags)
        self.assertIn("&lt;script&gt;", text)
        with (self.meta / "works.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertTrue(list(csv.DictReader(f))[-1]["标题"].startswith("'="))

    def test_source_change_and_no_reference_claim(self):
        self.assertEqual(self.cmd("import")["reference_at_import"], 0)
        (self.src / "102_p0.png").write_bytes(encode("PNG", (9, 4)))
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.cmd("import")
        self.assertEqual(self.cmd("verify")["verified"], 4)
        (self.out / "extra.png").write_bytes(b"unrelated")
        self.assertEqual(self.cmd("verify")["unlisted_images"], 1)


if __name__ == "__main__":
    unittest.main()
