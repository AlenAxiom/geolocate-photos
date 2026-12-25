# geolocate-photos

给 AI 用的照片定位技能。给它一张照片、截图或视频帧，它会找出拍摄地，需要时再算出拍摄点、朝向和时间，并说明证据和误差。

适合图片迷踪、图寻、GeoGuessr 和 GeoOSINT 这类题目，对中国的城景、山海旧照、道路桥梁和机窗航拍支持较多。

> An agent skill that works out where a photo was taken, and optionally the exact camera position, heading and time. Documentation is in Chinese.

## 能做什么

- **找出大致地点**　按文字、建筑、植被、地形、道路、天空等线索列候选，也可以批量识图，按几栋楼的摆法找小区，或按岔路和夹角找路口。
- **查车牌、区号和地名**　离线查车牌、电话区号和国别代码的归属，缺一两个字符也行。看清了校名、店名、村名，可以列出所有同名地点的坐标。
- **按俯视样子找地方**　把一片区域的卫星图切成格，按文字描述或参考图排先后。中国大陆没有可以批量取的高清来源，要用自己存的图。
- **算出精确位置**　用远山轮廓、输电塔、风机、道路、成排的桥墩和地标反推拍摄点与朝向，也能算某个目标该不该出现在画面里。
- **拿街景比对**　批量取候选点附近的 Panoramax、Mapillary 街景，按和照片的相似程度排序拼页。百度、腾讯、高德、Google 只给网页链接。
- **看星星定大致地区**　认出几颗星，量一条竖线或地平线，再有准确时间，就能估出经纬度。没有准确时间只能估纬度。全程在本机计算。
- **读招牌小字**　在本机把照片里的字读一遍，也能检查照片是否左右翻转。
- **整理证据**　记下候选和线索，算出谁更站得住，再把机位、朝向和误差画成一张图。
- **推断时间**　用太阳方位、影长、当天的天气、卫星影像和工程进度缩小日期。

技能提供工具、入口和常见误判，不规定固定步骤。完整清单见 [SKILL.md](SKILL.md)。

方法整理自公开的解题视频，[案例索引](references/cases.md)里每条都附原视频链接。

## 安装

把仓库克隆到所用 AI 工具的技能目录。

```sh
# Claude Code
git clone https://github.com/AlenAxiom/geolocate-photos.git ~/.claude/skills/geolocate-photos

# Codex
git clone https://github.com/AlenAxiom/geolocate-photos.git ~/.agents/skills/geolocate-photos
```

以后在该目录运行 `git pull` 更新，各版本改动见[更新记录](CHANGELOG.md)。

## 使用

新开一个会话，附上照片直接问，例如：

- “这是哪里？知道是哪座山就行。”
- “找出精确的拍摄点和朝向，说明误差。”
- “我猜是这个小区，帮我核对一下。”

拍摄日期、IP 属地、同组的其他照片都能缩小范围，有就一起给。开始时它会先问几件事，比如能否上传图片、要答到多细。

## 运行环境

需要 Python 3.9 以上，不少功能只用标准库。下面几项可选，缺了只影响对应功能。

| 可选项 | 用途 |
|---|---|
| FFmpeg | 裁图、提亮、视频取帧、批量识图 |
| NumPy | 大范围山形扫描、联合解算、地物排列和等间距反查、按楼群布局找小区、卫星图排序、自动认星 |
| PyArrow | 下载候选城市的建筑轮廓 |
| Rasterio | Copernicus 高程、GeoTIFF、Sentinel-2 |
| Pillow | 拼图和缩略图拼页、从照片里找星点和成排的柱子、画证据图、卫星图排序 |
| OpenCV | 街景取图、裁全景和比对 |
| RapidOCR | 读竖排招牌和街景里的字，macOS 不装也能读 |
| SigLIP 2 模型，约 1.5 GB | 用文字或参考图给卫星图排序，下载前会先问你 |
| osmium | 读取离线 OpenStreetMap 数据 |
| ExifTool | 读取更完整的照片元数据 |
| Lightpanda | 读取靠脚本加载的网页 |

运行 `python3 scripts/terrain.py check` 可查看缺什么。技能会先问你要不要补齐，不会自行安装。

## 隐私

- **上传前先问你。** 可以选不上传、只传识图网站，或也允许公共图床。没有答复就按不上传处理。
- **自带脚本里只有 `scripts/reverse.py` 会上传图片**，要加 `--upload` 才执行，并会先去掉元数据。识图网站会保存收到的图，拿到图片地址的人可能不用登录就能打开。
- **查地图、地名、街景、高程、天气、建筑轮廓和卫星影像时**，会向相应网站请求候选区域的数据，不附带照片。
- 请勿用来跟踪、骚扰个人，或公开敏感地点。

## 准确度

结果是推断，不保证正确。普通山景、海边和树林容易认错，识图对这类照片帮助也不大。用于正式场合前，请自行核对它给出的证据。

## 许可

代码和文档采用 [MIT](LICENSE)。脚本联网取得的数据各有许可，其中 `scripts/layout.py` 使用的建筑轮廓来自 GlobalBuildingAtlas（CC BY-NC 4.0），不得商用。随附的亮星表选自 Wikidata（CC0），少数星等取自 Yale 亮星星表。车牌和区号表整理自各国法规、官方名录、国际电联通报和 Wikidata，逐项来源见 [sources.csv](scripts/lookup_data/sources.csv)。街景和卫星图的作者和许可随结果一起给出，转用时请照做。

贡献者见 [CONTRIBUTORS.md](CONTRIBUTORS.md)。
