"""Build and exercise a tiny simulated library without network access."""
import argparse
import hashlib
from pathlib import Path
from unittest.mock import patch

from test_archive import archive, encode, put, row


def demo(root):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    src, out = root / "input", root / "library"
    src.mkdir()
    rows = [
        row(101, "潮汐 第十二話 Part 2", 0, 2, description="第 0 页与第 1 页的大小不同。"),
        row(101, "潮汐 第十二話 Part 2", 1, 2, "jpg"),
        row(102, "小雨 #1", seriesTitle="图鉴", seriesId="7", seriesOrder=2),
        row(103, "旅途"),
    ]
    sums = []
    for r in rows:
        name = r["id"] + "." + r["ext"]
        data = encode("JPEG", (3, 2)) if r["ext"] == "jpg" else encode("PNG", (8, 5))
        (src / name).write_bytes(data)
        sums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    export = put(root / "export.json", rows)
    roster, sha = root / "roster.csv", root / "SHA256SUMS.txt"
    roster.write_text("id,pages\n101,2\n102,1\n103,1\n", encoding="utf-8")
    sha.write_text("".join(sums), encoding="utf-8")
    shared = ["--roster", str(roster), "--sha256", str(sha)]
    inputs = [str(export), "--author", "42", "--source", str(src), *shared]
    target = ["--out", str(out)]
    with patch("socket.socket.connect", side_effect=AssertionError("network used")):
        archive.cli(["plan", *inputs, *target, "--list"])
        archive.cli(["check", *inputs])
        archive.cli(["import", *inputs, *target])
        archive.cli(["verify", *target, "--export", str(export), *shared])
    print("Open", out / "_pixiv" / "index.html")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="A new path for synthetic demo files")
    demo(parser.parse_args().directory)
