# 地图与影像

看俯视、斜视、街景和旧影像，在图上量坐标，查某一天的卫星图。平台可能要求登录、地区或 App 版本，打不开某个视图时，说明实际看到了哪些。找实拍和识图见[识图与实拍](search.md)。

## 在线地图与街景

| 入口 | 怎么用 | 容易混淆的地方 |
|---|---|---|
| [Google Earth 网页](https://earth.google.com/web/) / [桌面 Pro](https://www.google.com/earth/about/versions/) · 全球 | 旋转到与照片同向，标尺量水面、塔距、桥长，沿山谷倾斜到接近相机高度。Pro 可导入 KML、叠半透明草图、用路径看高程剖面 | 右下视角海拔要减去地面高程才接近离地高度。看山势可用，个别楼、树、隧道口可能没建模 |
| [Earth 历史影像](https://support.google.com/earth/answer/148094/view-a-map-over-time) · 全球 | Pro 的时钟或“视图 → 历史图像”，比较建桥、拆楼、道路涂装、林木和水位的前后界限。3D 遮挡时切俯视 | 影像会拼接、跨季节，时间轴日期不等于某处的采集日。历史底图不配同期的三维模型 |
| [Esri World Imagery Wayback](https://livingatlas.arcgis.com/wayback/) · 全球 | 用有本地变化的版本对照，点击地图看影像详情 | 发布日期与采集日期可能相隔多年 |
| [Google 地图](https://maps.google.com/) / [街景](https://www.google.com/streetview/) · 海外和港台 | 拖小人到道路或照片球，“查看更多日期”换年份，可进双向车道、慢行道或桥下读桥名。地点相册换住客、游客视角 | 蓝色覆盖可能来自用户上传，位置会偏。车道更新了，旁边自行车道可能还是旧影像。大陆连续街景查百度 |
| [百度地图](https://map.baidu.com/) / [坐标拾取](https://api.map.baidu.com/lbsapi/getpoint/index.html) · 中国 | 按城市搜残字和多条路名，“周边”找邻店、医院、路口。全景有“时光机”或年月时切旧图，可对照 POI 相册 | 核前后路口、相邻车道的采集年月。热力图只反映活动密度 |
| [高德地图](https://ditu.amap.com/) / [地点搜索](https://ditu.amap.com/ssr/doc/search) / [坐标拾取](https://ditu.amap.com/ssr/coordinate-picker) · 中国 | 查路段、互通、出入口，“周边”核加油站、停车区和商户实拍，导航截图对齐出口、里程和车道提示 | 核对封闭和改名。不预设有百度那样的历史全景 |
| [天地图](https://www.tianditu.gov.cn/) / [奥维互动地图](https://www.ovital.com/) · 中国及部分全球 | 比水系、注记、地形和影像，奥维可作桌面图层管理 | 多款软件可能用同一底图。奥维可作替代工具，未确认原片是否使用 |
| [720云](https://www.720yun.com/) · 航拍、校园、景区、楼盘 | 站内或网页搜 `地名 航拍 site:720yun.com`。没有街景时查附近医院、楼盘或景区，从相邻热点看桥背、山脊、林下和屋面 | 有拼缝、方向偏移和效果图。拍摄日、上传日和标题分开看 |

## 坐标系

坐标连同来源一起保存。GPS 与 OSM 是 WGS84，大陆高德常用 GCJ-02，百度 API 默认 BD-09，混用会偏数百米，见[百度地图开放平台](https://lbsyun.baidu.com/)的坐标系说明和[高德坐标说明](https://lbs.amap.com/api/javascript-api-v2/guide/abc/basetype)。高德拾取器和 GeoJSON 经度在前，本技能的脚本纬度在前。拿不准就按同一桥头或路口在目标底图上重新拾取，不要重复换算。

```sh
python3 scripts/maptiles.py convert 31.23 121.47 --from wgs84
python3 scripts/maptiles.py convert 31.22806748 121.47453490 --from gcj02
```

两例是同一处。输出两种坐标和相差的 `offset_m`。这是经验近似，只适合中国大陆图层的目视对照，不处理 BD-09 和高楼侧倾。

## 拼图与量点 · maptiles.py

```sh
python3 scripts/maptiles.py mosaic --source gsi --bbox 35.50 138.74 35.52 138.76 \
  --zoom 14 -o lake.svg
python3 scripts/maptiles.py pixel lake.svg.json --point 35.51 138.75
python3 scripts/maptiles.py pixel lake.svg.json --xy 170.66667 318.16422 --xy 256 256
```

- **拼图**　`--bbox 南 西 北 东` 为 WGS84，输出覆盖它的**完整瓦片**，上例 512×512。`lake.svg.json` 记下图框和坐标系，`pixel` 靠它在像素与坐标之间互查。截图缩放或裁边后要换回原尺寸。`.svg` 只需标准库，`.png` 需要 Pillow。
- **图源**　`gsi` 是[日本国土地理院写真](https://maps.gsi.go.jp/help/use.html)，14–18 级，见[利用说明](https://maps.gsi.go.jp/development/ichiran.html)。其他获准使用的 256×256 XYZ 图层用 `--template 'https://example.org/{z}/{x}/{y}.jpg'`，行在前的写成 `{z}/{y}/{x}`。图层本身是 GCJ-02 时加 `--layer-crs gcj02`，传入的坐标仍用 WGS84。地址含凭据时不要写进共享记录。
- **缓存**　`--cache DIR` 换目录，`--offline` 只读已有瓦片，每次默认最多 36 张，`--max-tiles` 可调。缓存可能是旧影像。

### 某天的云带和积雪

```sh
python3 scripts/maptiles.py mosaic --source modis --date 2024-05-11 \
  --bbox 34.8 138.2 35.8 139.3 --zoom 8 -o cloud.svg
```

[NASA GIBS](https://nasa-gibs.github.io/gibs-api-docs) 的 Terra MODIS 真彩色逐日图，按 UTC 日期，0–9 级，适合看大范围。按具体时次看云团用 [Himawari 等入口](environment.md#云雪天气与风)。

## 多期影像 · imagery.py

```sh
python3 scripts/imagery.py search --bbox 35.50 138.72 35.53 138.76 --dates 2024-05-01 2024-05-31
python3 scripts/imagery.py clip --bbox 35.50 138.72 35.53 138.76 \
  --item S2A_54STE_20240511_0_L2A --asset visual -o color.tif
```

- **`search`**　从 [Earth Search](https://earth-search.aws.element84.com/v1) 的 [Sentinel-2 L2A](https://registry.opendata.aws/sentinel-2-l2a-cogs/) 目录列出场景、时刻和整景云量，标准库可用。整景云量低，小范围内仍可能全是云。`has_next` 为真时还有下一页，`--limit` 最多 100，或分日期查。
- **`clip`**　按窗口裁一小块 GeoTIFF，需要 NumPy 与 Rasterio，每次最多 1600 万像元，可在 [QGIS](https://qgis.org/) 与候选叠加。`--asset` 可选 `visual` 真彩色、`red`、`green`、`blue`、`nir` 近红外（暗处可能是水或阴影）和 `scl` 分类，见[波段与类别说明](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Data/S2L2A.html)。`valid_fraction` 是有效像元占比，云也算有效。

### 某块地哪年变了样

卫星底图是绿地，照片里却是铺装或工地，先查它是不是改造过。

```sh
python3 scripts/imagery.py series --spot lake 35.515 138.750 35.518 138.755 --spot town 35.500 138.765 35.503 138.770 \
  --dates 2023-06-01 2024-08-31 --months 6 7 8 --limit 6
```

逐期给出每块地的平均植被指数 NDVI，绿地约 0.3 以上，铺装和裸地接近 0，水面常为负。`--spot` 是名称加南西北东，至少几十米见方。另放一块旁边没变的地作对照，同季节之间比。有云雪的日期为空。每期约需几秒，只看得出成片变化，看不出具体物件和施工日期。

### 水位与岸线

```sh
python3 scripts/imagery.py clip --bbox 35.50 138.72 35.53 138.76 \
  --item S2A_54STE_20240511_0_L2A --asset scl -o classes.tif
python3 scripts/sites.py --mask classes.tif --water 6 --land 4 5 --spacing-m 250 --summary
python3 scripts/imagery.py jrc 35.52 138.74 --month 2024-05 --cache raster-cache
python3 scripts/sites.py --mask raster-cache/jrc/2024_05/monthlyhistory_130E_40N_v1_5_2024_05.tif \
  --bbox 35.48 138.70 35.54 138.81 --spacing-m 200 --near-water-m 300 --summary
```

分类图能直接变成水边的候选机位，同样的参数可交给 [scan.py](ridges.md#扫一大片--scanpy) 比山形。

- **`scl`**　约 20 米一格，6 为水、4 为植被、5 为裸地，云、雪和未分类在三类之外。
- **[JRC 全球地表水](https://global-surface-water.appspot.com/download)**　按 10° 整幅缓存月度图，单幅可能很大，本入口对应 v1.5 的 2022–2024 年。0 是缺观测，1 是非水，2 是水。海域和极区可能没有文件。`--path-only` 只打印路径，`--offline` 只查缓存。

月内水位、季节和云量都会影响结果，空白图块不能排除一个区域。导出图件时标明日期和来源，JRC 图层注明 EC JRC/Google，并引用 [Pekel 等的研究](https://doi.org/10.1038/nature20584)，其他图源按各自许可署名。
