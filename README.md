# EPUB/PDF to CBZ Converter

**自动将 EPUB 漫画或 PDF 图书转换为 CBZ 文件。**

---

## 功能

- 自动扫描当前目录下的 `.epub` 文件
- 读取 EPUB 的 OPF 和 spine，按阅读顺序提取图片，保留正文白页和重复引用
- 跳过文件名明确标识的广告文档。遇到缺图、坏图或零页时，该卷报错并保留已有 CBZ
- EPUB 保留整张图片，不做上下拆页；仅依据原 EPUB 的 `rotate:1` 标签将横置图片转正
- 自动命名 CBZ 文件，使用同一套卷期解析填写 ComicInfo 卷号
- 支持期刊特刊、合刊、番外、月刊等多种格式
- 生成 CBZ 后自动保存在 EPUB 同目录
- 独立的 PDF 入口自动扫描当前系列目录下的 `.pdf` 文件
- PDF 优先无损提取铺满整页的 JPEG；复杂或损坏页面按书籍原生扫描尺寸渲染为 WebP
- PDF 保留原始页序，不执行自动拆页

---

## 独立 CBZ 单页旋转校正

工具位于 [`tools/cbz_page_rotator`](tools/cbz_page_rotator)，用于手动修正已经生成的 CBZ 页面方向，不进行 OCR。

1. Windows 下双击该目录的 `build.bat` 编译，或在命令行运行 `build.cmd`。
2. 打开生成的 `CBZPageRotator.exe`，选择或拖入 CBZ，按页码预览并旋转。
3. 点击“保存 · 直接替换”写回原 CBZ，不保留备份。未修改条目的图片字节保持不变。

该工具不依赖 Python，使用 Windows .NET Framework 4.7.2 或更高版本。
运行 `test.cmd` 可验证旋转和原地保存行为；exe、预览图和临时文件不提交到 Git。

## 安装依赖

使用 Python 3.10+ 建议：

```bash
pip install -r requirements.txt
```

`requirements.txt` 示例内容：

```
Pillow
PyMuPDF
pypdfium2
rapidocr
onnxruntime
numpy
opencv-python
beautifulsoup4
```

---

## 编译 EXE

使用 PyInstaller 打包 EPUB 入口：

```bash
pyinstaller --onefile --name epub2cbz main.py
```

EPUB 入口使用 OpenCV 检测低信息页和重复封面。构建产物对应当前系统和架构。

已生成的 CBZ 可用独立修补工具移除已知的 Kmoe 结束广告页。可以同时传入多个文件夹或 CBZ 文件，默认只预览。确认结果后加 `--apply` 原地修补，若需保留原件可同时加 `--backup`。

```powershell
pyinstaller cbz_repair.spec
.\dist\cbz_repair.exe "V:\漫画\系列一" "V:\漫画\系列二"
```

Windows PowerShell 也可以直接运行项目内的固定打包脚本：

```powershell
.\build_pdf.ps1
```

PDF 入口请使用固定脚本，不要直接运行 `pyinstaller --onefile pdf_main.py`：RapidOCR 的 Python 模块虽然会被发现，
但 `default_models.yaml` 和 ONNX 模型等数据文件不会自动包含在 EXE 中。固定脚本还会排除
Torch、OpenVINO、Paddle 等未使用推理后端，并打包 PDFium 与 Poppler 备用渲染器。

生成的 exe 文件可直接在 Windows 下运行。

---

## 使用方法

### EPUB

1. 将 `epub2cbz.exe` 放在 EPUB 系列目录
2. 双击或命令行运行：
```bash
epub2cbz.exe
```
3. 程序会自动扫描当前目录的 EPUB 文件，生成 CBZ：

```
漫画名 - 第001卷.cbz
漫画名 - 特典.cbz
```

程序默认先查台湾书目目录，覆盖尖端、东立、青文、台湾角川和长鸿的上架漫画。优先匹配 EPUB
里的 ISBN；没有 ISBN 时，用系列目录名、卷号和 EPUB 创作者核对。书目匹配成功时会写入出版
社、创作者和来源链接；有可核对的完结卷时，还会写入总卷数。

目录未匹配时会查询中文维基百科。可以用 `--wiki-url` 显式指定整批 EPUB 的 Wiki 来源，或用
`--no-wiki` 只使用本地资料。

自动查询能精确匹配漫画时会直接继续转换。需要选择时，命令行只列出含漫画资料栏的 Wiki 条目。
输入条目编号选择来源，输入 `0` 跳过 Wiki 元数据。选定的资料会缓存到 `series.meta.json`，
以后运行同一目录时直接复用。需要重新选择时删除该缓存文件。

《白色巨塔》采用尖端出版目录核实的台湾漫画版资料，共 5 卷。

新生成的漫画 CBZ 在根目录内嵌 `ComicInfo.xml`，供 Kavita 读取。普通整卷把卷号写入
`Number`，并保留文件名里的卷号供 Kavita 分卷。特典使用 `Format=Special`。只有可确认的
完结卷数才写入 `Count`，以免把连载误标为完结。EPUB 中的有效 ISBN 使用 `GTIN` 写入。

同一部漫画有多个出版版本时，每个目录放一个版本。程序用一卷普通整卷作为样本，
有 ISBN 时按 ISBN 查找，否则按该卷的书目页数范围识别台湾出版版本；同一批次复用
识别结果。目录名已有版本后缀时沿用该名称。CBZ 修复也支持这项比对。

```bash
epub2cbz.exe --wiki-url "https://zh.wikipedia.org/wiki/JoJolion"
```

如果已有书库使用不同的系列名，可以用 `--series-title` 让新 CBZ 的文件名前缀和
`ComicInfo.xml` 系列名沿用旧名称。指定一个 EPUB 文件时只转换这一卷。

```bash
epub2cbz.exe --series-title "SAKAMOTODAYS坂本" "[Kmoe][SAKAMOTODAYS坂本]卷18.epub"
```

成功获取的系列资料会缓存为当前目录的 `series.meta.json`，并写入每个新生成 CBZ 根目录下的
`ComicInfo.xml`。

对于已经生成的 CBZ，可用相同的 Wiki URL 批量补写 `ComicInfo.xml`：

```powershell
python comicinfo_repair.py `
  --dir "E:\Books\JOJO的奇妙冒險8 JOJO利昂" `
  --wiki-url "https://zh.wikipedia.org/wiki/JoJolion" `
  --write
```

`--dir` 会处理该目录下的全部 CBZ；必须提供 `--write` 才会实际修改文件，省略时仅预览结果。
本地目录名仍作为 ComicInfo 的系列名，Wiki URL 只负责提供作者、出版社、总册数、简介、标签等资料。

### 漫画话包组卷（实验功能）

按已确认的单行本话数范围组卷。对每个 EPUB 先执行原有垃圾页过滤和旋转处理，再按话号拼接并补封面。
可以重复传入 `--chapter-pack`，各包必须来自同一目录、同一作品及部号，话数连续且刚好覆盖整卷。
带 `[Kmoe][作品名]` 的话包会校验作品名。跨卷的话包暂需等分话功能。
已存在的 CBZ 会保留，可用 `--output-dir` 单独输出试验结果。

```bash
./epub2cbz --assemble-volume 1 --chapter-range 1-5 \
  --chapter-pack '要聽神明的話/[Kmoe][要聽神明的話]話001-005.epub' \
  --output-dir ./試驗輸出
```

《要聽神明的話》第一部预置了核对过的漫画资料和第 1 卷东立版封面来源。其他作品沿用普通转换的
书目和 Wiki 资料，按组卷后的页数匹配出版版本。`--no-wiki` 只使用 EPUB 内的元数据，封面另行处理。
其他卷可用 `--cover-page` 指定 BOOK☆WALKER 台湾商品页，或用 `--cover-file` 指定本地封面。
未提供封面时沿用第一包的封面。

### PDF

1. 将 `pdf2cbz.exe` 放在 PDF 系列目录，例如 `掌机迷/`
2. 双击或命令行运行：

```bash
pdf2cbz.exe
```

3. 程序会按文件名排序转换当前目录下的全部 PDF，并将 CBZ 写回同一目录。
   如果同名 CBZ 已存在且封面正常，则在解码 PDF 前直接跳过；空白或损坏封面的旧 CBZ
   会自动重建。需要整批无条件重建时运行 `pdf2cbz.exe --force`。

PDF 页面优先由 PyMuPDF 无损提取或渲染；检测到异常纯白页时，按 PDFium、Poppler 顺序
自动重试。渲染尺寸从同一本书的正常扫描页推断，并用 WebP 控制体积，避免损坏页盲目
按 300 DPI 放大。只有三个渲染器都无法恢复时才将该书标记为失败，不再静默生成白页 CBZ。

PDF 期刊文件名会转换为 Kavita 可识别的 Volume/Special 格式：

```text
掌机迷vol037.pdf       -> 掌机迷 v037.cbz
掌机迷vol037副刊.pdf   -> 掌机迷 SP037 副刊.cbz
掌机迷vol073~074.pdf   -> 掌机迷 v073-074 合刊.cbz
游戏机实用技术 2002增刊.pdf -> 游戏机实用技术 SP000 2002增刊.cbz
```

文件名命中副刊、增刊、特刊、别册、攻略、典藏/珍藏、纪念、周年、专门志、之书、档案、大全、特辑或专辑时，
按 Special 处理。有明确 `VOL`/总编号时使用该编号；无主刊编号或开头只是年份时使用
`SP000` 并保留原标题。
主刊或有编号特刊只接受 1–1500 的期号；更大数字（如 2002）不作为总编号解析。
`UCG Vol.029` 这类系列别名会回落到当前文件夹作为系列名；主刊文件名中的年月、A/B/AB
分期标记以及 `CRAZ/full_CRAZ` 发布组标记不写入 CBZ 名称，只保留总编号。

每个 PDF 生成的 CBZ 都包含根目录 `ComicInfo.xml`。ComicInfo 记录系列名、标题、页数和
Magazine/Special 类型；Volume、Number 和 Count 留空，由 Kavita 按上述文件名解析编号，
避免合刊范围或副刊标记被元数据覆盖。

PDF 转换还会对开头连续最多 3 页执行离线 OCR。只有页面上半部命中免责声明标题及版权/责任等语义，
或同时命中至少 4 类声明语义时才会删除；遇到第一张正常页后立即停止检查，避免误删正文、
目录、编辑寄语及带底部免责声明的封面。同一次批量运行中，OCR 确认过的免责声明页会记录为内存图片指纹；后续
PDF 优先做快速相似度匹配，只有未匹配时才回退 OCR。PDF 不运行 EPUB 使用的全书 OpenCV
垃圾页扫描。第一页出现“警告/WARNING”且同时明确限制未满 18 岁人士阅读或传播时，也会作为
前置广告页删除；单独出现普通警告文字不会触发删除。

把一个或多个 PDF 直接拖到 `pdf_main.exe` 上时，只转换拖入的文件，并进入直接转换模式：
不执行广告/免责声明图片指纹探测，也不对前三页执行关键字 OCR，所有页面都会保留。

中文杂志文件名支持把 `创刊号 YYYY.MM` 识别为 `v001`，并把 `第06期 YYYY.MM`
这类名称按期号识别为 `v006`；出版年月不会写入输出文件名。带 `试刊VOL.1/2`
的早期刊物会分别识别为 `SP001/SP002`，不占用正式刊物的卷号。
`01年第08期.总第85期` 这类名称使用总期号，输出为 `v085`。

### CBZ 扫描白边裁剪

`cbz_crop_margins.py` 用于裁掉老杂志扫描图四周的扫描仪白底。它逐页检测纸张/内容边界，
并用全书奇偶页的典型尺寸保护稀疏白底页；`ComicInfo.xml` 等非图片条目原样保留。
默认不会覆盖原文件：

```bash
python cbz_crop_margins.py "电子游戏软件 SP001 GAME集中营试刊VOL.1.cbz"
```

输出为同目录的 `*.cropped.cbz`。可以先用 `--dry-run` 查看每页裁剪框；确认后如需原地替换，
使用 `--replace`。`--padding 12` 控制书页边界外保留的像素数。

---

## 项目结构（模块化）

```
epub2cbz/
├─ main.py
├─ pdf_main.py
├─ cbz_crop_margins.py
├─ pdf/
│  ├─ pdf_to_cbz.py
│  └─ pdf_utils.py
├─ parser/
│   └─ html_parser.py
├─ images/
│   ├─ filter.py
│   └─ splitter.py
├─ builder/
│   └─ cbz_builder.py
├─ utils/
│   ├─ consts.py
│   ├─ epub_utils.py
│   └─ metadata_utils.py
└─ requirements.txt
```

---

## 注意事项

- 文件名中带网站或站点的方括号会自动删除
- 自动生成 CBZ 名称严格复刻原版逻辑
- 支持多卷、多期、特刊、番外等多种 EPUB 漫画格式
