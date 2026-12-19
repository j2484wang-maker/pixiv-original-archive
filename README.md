# Pixiv 本地原图归档 · Offline Archive Skill

把已有的插画和漫画整理成可以打开、搜索和复核的本地图库。适合有一批图片和一份 Powerful Pixiv Downloader 导出清单，希望按系列、章节和标题存放，并检查有没有漏页的用户。

Offline Codex skill and Python CLI for organizing local artwork files against an existing page manifest. It preserves the input bytes, checks page coverage and builds a searchable local catalog. No network client, login or cookies.

**运行时完全离线。** 工具只读取本地文件，不会根据网址下载作品。它不会改写源图片、删除旧投稿或把图片上传到其他服务。请使用自己拥有或获准处理的文件。本项目独立开发，未经 Pixiv 官方发布或背书。[Pixiv 使用规则](https://policies.pixiv.net/)

## 先用模拟数据试一次

在仓库根目录运行。需要 Python 3.10+ 和 Pillow。安装依赖可能需要联网，归档和测试过程不需要联网。

```sh
python -m pip install -r requirements.txt
python -B tests/demo.py demo-library
```

演示会在新的 `demo-library` 目录中创建三篇虚构投稿、四张纯色测试图和参考清单。打开 `demo-library/library/_pixiv/index.html`，可以搜索「潮汐」、展开多页投稿并打开本地文件。故意重复的像素会按原页码保留。再次运行演示时请换一个新的目录名。

```text
library/
├─ 潮汐/第012话/Part 002 潮汐 第十二話 Part 2 [101]/
│  ├─ 101_p0.png
│  └─ 101_p1.jpg
├─ 图鉴 [S7]/第002篇/小雨 #1 [102]/102_p0.png
├─ 单篇/旅途 [103]/103_p0.png
└─ _pixiv/
   ├─ index.html          离线检索和逐页链接
   ├─ works.csv           作品目录及分组依据
   ├─ pages.csv           每页路径、尺寸和哈希
   ├─ SHA256SUMS.txt      本地文件校验基线
   └─ verified.json       上一次完整校验的统计
```

## 在 Codex 中使用

让 Codex 从本仓库安装 [skills/pixiv-original-archive](skills/pixiv-original-archive/SKILL.md) 目录，或把这一整个子目录复制到个人技能目录。安装前可以先审阅脚本。[Codex 技能说明](https://developers.openai.com/codex/skills/)

向 Codex 提供你自己的本地路径，示例请求如下。

> 用 $pixiv-original-archive 核对我的导出清单和本地图片，先列出缺页和分组。核对通过后，按系列和标题复制到独立目录，保留所有源文件，生成离线索引。

## 直接使用命令行

无需 Codex 也可运行。先切换到 `skills/pixiv-original-archive` 目录。下面使用示例作者 ID 和相对路径，实际使用时替换成自己的路径。每个输出目录仅存放一名作者的归档。

```sh
python -B scripts/archive.py plan export.json --author 42 --source originals --out library-42 --list
python -B scripts/archive.py check export.json --author 42 --source originals
python -B scripts/archive.py import export.json --author 42 --source originals --out library-42
python -B scripts/archive.py verify --out library-42 --export export.json
```

| 命令 | 执行内容 | 是否写入归档 |
| --- | --- | --- |
| `plan` | 检查作者、页码、原图地址格式、同名冲突和分组。没有图片时可省略 `--source` | 否 |
| `check` | 对现有图库逐页解码、统计、计算哈希，可对照独立校验清单 | 否 |
| `import` | 逐字节复制，回读并校验，生成目录和报告。中断后可重跑 | 是 |
| `verify` | 复核归档中的全部作品和哈希 | 仅加 `--reports` 时更新报告 |

## 如何理解核验结果

- 一份导出清单能告诉你它记录的页码是否齐全。若要排查整篇投稿遗漏，可加 `--roster roster.csv` 对照独立记录的作品 ID 和页数。
- 只接受与 `img-original` 记录匹配的原文件名，如 `101_p0.png`。自动检查文件格式、完整解码和首图尺寸。文件名、尺寸和解码成功都不能证明从未被压缩。若有可信原件哈希，可加 `--sha256 SHA256SUMS.txt` 逐页比对。
- 分组优先使用手工映射和系列字段。标题匹配只提供候选分类。`--groups` 可以修正归属，`--no-infer` 可以关闭推断。既有路径保持稳定，后续导入会保留历史作品。
- 支持静态插画与漫画。动图、小说、缺页、混入其他作者或发生文件冲突时会报错。详见[输入格式、增量导入和恢复](skills/pixiv-original-archive/references/inputs.md)。

## 隐私和测试

清单、哈希记录、作者说明和检索目录可能暴露收藏内容，请保存在仓库外。提交问题时优先用模拟数据复现，去掉账号信息、真实作品链接和个人路径。仓库只提供代码、说明和测试，不包含作品集或浏览器扩展。

```sh
python -B -m unittest discover -s tests -v
```
