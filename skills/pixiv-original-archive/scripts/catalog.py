"""Offline text index. Treat every title and caption as untrusted text."""
from __future__ import annotations

import csv
import io
import json
from html import escape
from urllib.parse import quote

from storage import jobs, write_meta


def csv_bytes(rows):
    def cell(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
            return "'" + value
        return value
    stream = io.StringIO(newline="")
    out = csv.writer(stream)
    for row in rows:
        out.writerow([cell(value) for value in row])
    return stream.getvalue().encode("utf-8-sig")


def page_rows(state, saved):
    yield ["作品ID", "页码(从0开始)", "系列", "章节", "分段", "标题", "相对路径", "字节", "宽", "高",
           "格式", "SHA-256", "原图地址", "导入时间(UTC)", "另附参考哈希"]
    for w, page, url, rel, _ in jobs(state):
        row = saved[url]
        yield [w["id"], page, w["series"], w["chapter"], w["part"], w["title"], rel, row["bytes"],
               row["width"], row["height"], row["format"], row["sha256"], url, row["imported"], "是" if row["reference_hash"] else "否"]


def work_rows(state):
    current = set(state["current"])
    yield ["作品ID", "主页图数", "系列", "章节", "分段", "标题", "分组依据", "日期", "目录", "本次导出", "作品页"]
    for w in state["works"]:
        yield [w["id"], len(w["urls"]), w["series"], w["chapter"], w["part"], w["title"], w["basis"],
               w["date"], w["folder"], "是" if w["id"] in current else "历史保留",
               "https://www.pixiv.net/artworks/" + w["id"]]


def human_size(n):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:,} B" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024


HEAD = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<title>本地作品目录</title>
<style>
:root{--ink:#182e39;--accent:#066457;--muted:#55676f;--paper:#f6f7f4;--line:#d7dfdb}
*{box-sizing:border-box}body{font:16px/1.65 system-ui,sans-serif;color:var(--ink);background:var(--paper);margin:0}
main{max-width:980px;margin:auto;padding:2rem 1.25rem 5rem}h1{font-size:2rem;letter-spacing:-.03em;margin:0}
header{position:sticky;top:0;background:var(--paper);padding:1rem 0;border-bottom:1px solid var(--line);z-index:1}
.controls{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem}input,select,button{font:inherit;min-width:0;
border:1px solid #96aaa7;border-radius:.45rem;padding:.45rem .7rem;background:white;color:var(--ink)}
input{flex:1 1 15rem}select{flex:0 1 14rem;max-width:100%}button{cursor:pointer}button:hover{background:#eaf4f1}
output{margin-left:.25rem}summary{cursor:pointer;padding:.8rem 0;font-weight:600}summary::marker{color:var(--accent)}
details{border-bottom:1px solid var(--line);overflow-wrap:anywhere}details[open]{padding-bottom:.8rem}
small,output{color:var(--muted);font-weight:400}small{display:block}h2{font-size:1.22rem;color:var(--accent);margin:1.65em 0 .2em}
.pages{display:flex;flex-wrap:wrap;gap:.45rem;margin:.8rem 0}.pages a{font-variant-numeric:tabular-nums;
padding:.28em .55em;border-radius:.4em;background:#e1ede9;font-size:.9rem;text-decoration:none}
a{color:#075879;text-underline-offset:3px}.pages a:hover{background:#ccded9}pre{white-space:pre-wrap;font:inherit;font-size:.94rem}
[hidden]{display:none}input:focus-visible,select:focus-visible,summary:focus-visible,a:focus-visible,button:focus-visible{outline:3px solid #dfa340}
@media(max-width:540px){main{padding:1.2rem .9rem 4rem}input{flex-basis:100%}select{flex:1}h1{font-size:1.65rem}}
</style><main><h1>本地作品目录</h1>
"""
TAIL = r"""<script>
const input=document.querySelector('input'), groups=[...document.querySelectorAll('section')];
const series=document.querySelector('select'), empty=document.querySelector('#empty');
function filter(){
  let n=0;
  const words=input.value.normalize('NFKC').toLocaleLowerCase().trim().split(/\s+/);
  for (const section of groups){
    let count=0;
    const match=!series.value||section.dataset.series===series.value;
    for (const item of section.querySelectorAll('details')){
      const key=item.dataset.key.normalize('NFKC').toLocaleLowerCase();
      const visible=match&&words.every(t=>key.includes(t));
      item.hidden=!visible;
      if(visible) count++;
    }
    section.hidden=count===0;
    n+=count;
  }
  document.querySelector('output').textContent=n+' 篇';
  empty.hidden=n>0;
}
input.addEventListener('input',filter);
series.addEventListener('change',filter);
document.querySelector('button').addEventListener('click',()=>{
  input.value='';series.value='';filter();input.focus();
});
filter();
</script></main></html>
"""


def html(state, saved, report):
    current = set(state["current"])
    names = sorted({w["series"] for w in state["works"]})
    choices = "".join(f'<option value="{escape(s)}">{escape(s)}</option>' for s in names)
    blocks = [HEAD, f'<p>作者 ID {state["author"]} · {report["works"]} 篇 · {report["verified"]:,} 张 · '
              f'{human_size(report["bytes"])}<br><small>上次完整校验 {escape(report["checked_utc"])} · '
              f'最近一次导出 {len(current)} 篇 · 历史保留 {len(state["works"]) - len(current)} 篇</small></p>',
              f'<small>导入时比对参考哈希 {report["reference_at_import"]} 张。仅有本地校验值的文件，无法据此确认与平台原件完全一致。</small>',
              '<header><div class="controls"><input type="search" aria-label="搜索作品" placeholder="搜索系列、标题或作品 ID">',
              f'<select aria-label="筛选系列"><option value="">全部系列</option>{choices}</select>',
              '<button type="button">清空</button><output aria-live="polite"></output></div></header>',
              '<p id="empty" hidden>没有符合条件的作品，请更换关键词或清空筛选。</p>']
    series = None
    for w in sorted(state["works"], key=lambda item: (item["series"], item["folder"], int(item["id"]))):
        if series != w["series"]:
            if series is not None:
                blocks.append("</section>")
            series = w["series"]
            blocks.append(f'<section data-series="{escape(series)}"><h2>{escape(series)}</h2>')
        label = " · ".join(filter(None, (w["chapter"], w["part"], w["title"])))
        key = escape(series + " " + label + " " + w["id"], quote=True)
        history = "" if w["id"] in current else " · 历史保留"
        blocks.append(f'<details data-key="{key}"><summary>{escape(label)} <small>#{w["id"]} · '
                      f'{len(w["urls"])} 张 · {escape(w["date"][:10])}{history}</small></summary>')
        blocks.append(f'<a href="../{quote(w["folder"], safe="/")}/">打开文件夹</a>')
        if w["note"]:
            blocks.append(f'<pre>{escape(w["note"])}</pre>')
        blocks.append('<div class="pages">')
        for p, url in enumerate(w["urls"]):
            row = saved[url]
            link = quote(row["rel"], safe="/")
            blocks.append(f'<a href="../{link}">p{p} · {int(row["width"])}×{int(row["height"])}</a>')
        blocks.append("</div></details>")
    blocks.extend(("</section>", TAIL))
    return "\n".join(blocks)


def reports(root, state, saved, report):
    write_meta(root, "works.csv", csv_bytes(work_rows(state)))
    write_meta(root, "pages.csv", csv_bytes(page_rows(state, saved)))
    sums = "".join(f"{saved[url]['sha256']}  {rel}\n" for _, _, url, rel, _ in jobs(state))
    write_meta(root, "SHA256SUMS.txt", sums)
    write_meta(root, "index.html", html(state, saved, report))
    write_meta(root, "verified.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
