# 地图量点与多期影像

图上相邻的路口是否真的在同一侧，岸线或云带是否符合拍摄日期，都可以通过具体像元来比较。以下命令从技能目录运行。联网会透露所选位置、图幅或日期，照片留在本机。输出请用新文件名。

## maptiles.py

### 底图对不齐，或要从地图像素取坐标

```sh
python3 scripts/maptiles.py convert 31.23 121.47 --from wgs84
python3 scripts/maptiles.py convert 31.22806748 121.47453490 --from gcj02
```

两例是同一处上海计算点。输出 `wgs84`、`gcj02` 和两组数值直接放到同一球面上相差的 `offset_m`。命令按纬度、经度输入，`--to` 可省略。[高德坐标说明](https://lbs.amap.com/api/javascript-api-v2/guide/abc/basetype)可核对图层。这里采用经验近似，未识别行政边界，限中国大陆相应图层的视觉对照。往返计算闭合不保证实际地图精度。百度 BD-09、不同厂商的偏移和高楼侧倾另查[地图来源](maps.md)。

### 小范围拼图与像素互查

```sh
python3 scripts/maptiles.py mosaic --source gsi --bbox 35.50 138.74 35.52 138.76 \
  --zoom 14 -o lake.svg
python3 scripts/maptiles.py pixel lake.svg.json --point 35.51 138.75
python3 scripts/maptiles.py pixel lake.svg.json --xy 170.66667 318.16422 --xy 256 256
```

- `--bbox 南 西 北 东` 接收 WGS84，输出是覆盖该范围的**完整瓦片**。上例拼 4 张，尺寸 512×512。`lake.svg.json` 记下起始瓦片、实际宽高、图层坐标系和西北、东南角的图层坐标。像素原点为整张图左上边缘，x 向右、y 向下。截图缩放或裁掉空白后要换回原尺寸。`pixel` 可重复给 `--xy` 和 `--point`，两者可同时用，结果先列各 `--xy`。返回 WGS84、图层坐标、像素和是否落在图内。
- `.svg` 直接内嵌瓦片，适合标准库环境。`-o lake.png` 用 [Pillow](toolbox.md) 输出栅格拼图。`--cache DIR` 可换缓存目录，`--offline` 只读已有瓦片，下载失败会指出缺少的 z/x/y。默认每次最多 36 张，`--max-tiles` 可调。缓存可能保留旧影像，比较更新时可另用新目录。
- `gsi` 是[日本国土地理院全国最新写真](https://maps.gsi.go.jp/help/use.html)，级别 14–18，覆盖和拍摄年份随地区变化。使用时留意[来源与利用说明](https://maps.gsi.go.jp/development/ichiran.html)。其他获准使用的 256×256 Web Mercator XYZ 图层可以 `--template 'https://example.org/{z}/{x}/{y}.jpg'` 代替 `--source`，这里是地址格式占位。行在前的服务可把路径写成 `{z}/{y}/{x}`。仅当图层本身对应 GCJ-02 时加 `--layer-crs gcj02`，传入的 `--bbox` 与 `--point` 仍用 WGS84。留意服务许可、缓存与署名要求，避免把含凭据的地址写入共享命令记录。

### 日期已知，想看区域云雪分布

```sh
python3 scripts/maptiles.py mosaic --source modis --date 2024-05-11 \
  --bbox 34.8 138.2 35.8 139.3 --zoom 8 -o cloud.svg
```

[NASA GIBS](https://nasa-gibs.github.io/gibs-api-docs) 的 Terra MODIS 真彩色逐日图以 UTC 日期请求，级别 0–9，适合看大范围云带和积雪。当地午夜前后可能跨 UTC 日期，过境时间、云层高度、未成像区域与地形阴影都会影响比较。按具体时次看东亚云团可查 [Himawari 等入口](environment.md)。

## imagery.py

### 同一区域有哪几天的影像

```sh
python3 scripts/imagery.py search --bbox 35.50 138.72 35.53 138.76 --dates 2024-05-01 2024-05-31
```

使用 [Earth Search](https://earth-search.aws.element84.com/v1) 的 [Sentinel-2 L2A 云优化 GeoTIFF](https://registry.opendata.aws/sentinel-2-l2a-cogs/) 目录。标准库可查。`--dates` 可填一个 UTC 日期或起止两日，含两端。`items` 列出场景 ID、拍摄时刻、整景云量与可用波段链接。`matched`、`returned` 和 `has_next` 可检查这一页覆盖了多少结果。默认只取一页 20 景，`--limit` 可改到 100，较长时期可分日期查。整景云量低的片子在小范围内仍可能全是云。图幅与查询框相交时就可能入选。

### 近岸、水位和地物变化

```sh
python3 scripts/imagery.py clip --bbox 35.50 138.72 35.53 138.76 \
  --item S2A_54STE_20240511_0_L2A --asset visual -o color.tif
python3 scripts/imagery.py clip --bbox 35.50 138.72 35.53 138.76 \
  --item S2A_54STE_20240511_0_L2A --asset scl -o classes.tif
python3 scripts/sites.py --mask classes.tif --water 6 --land 4 5 --spacing-m 250 --summary
```

`clip` 需 [Rasterio 与 NumPy](toolbox.md)，按窗口读一景，保留原坐标系、像元大小与有效掩膜，返回实际尺寸、仿射变换和 `valid_fraction`（有效像元占比，云也可能有效）。投影到原图幅网格后会向外取整，每次最多 1600 万像元。跨图幅可分区读取。GeoTIFF 可在 [QGIS](https://qgis.org/) 与候选 GeoJSON 叠加。

[波段与类别说明](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Data/S2L2A.html)中，`visual` 为真彩色，`nir` 为近红外，还可用 `green`、`red`、`blue`。近红外较暗处可能是水或阴影。`scl` 的 6 为水、4 为植被、5 为非植被地表，分辨率约 20 米，云、雪与未分类像元可留在两类之外。用另一日期同地影像比较时，留意不同波段分辨率和配准误差。

### 大范围水边候选

```sh
python3 scripts/imagery.py jrc 35.52 138.74 --month 2024-05 --cache raster-cache
python3 scripts/sites.py --mask raster-cache/jrc/2024_05/monthlyhistory_130E_40N_v1_5_2024_05.tif \
  --bbox 35.48 138.70 35.54 138.81 --spacing-m 200 --near-water-m 300 --summary
```

[JRC 全球地表水](https://global-surface-water.appspot.com/download)的 `jrc` 入口按覆盖指定点的 10°×10° 整幅缓存月度分类图，单幅可能很大。此入口对应 v1.5 的 2022–2024 年，其他年份可查历史版本。海域和极区可能无文件。`--path-only` 只打印路径，`--offline` 只检查缓存。月度 0 是缺观测、1 是非水、2 是水。`--mask` 按窗口读数据，临水邻域与格距可分开指定，详见 [sites.py](scan.md#sitespy)。同样的 `--mask`、`--bbox` 参数可直接传给 [scan.py](scan.md) 比山脊。月内水位、季节和云量都会影响水边候选，不宜单凭空白图块排除区域。

导出图件时可按实际使用的数据标明日期和来源，JRC 图层注明 EC JRC/Google，并按[数据页](https://global-surface-water.appspot.com/download)引用 [Pekel 等的研究](https://doi.org/10.1038/nature20584)。Sentinel-2、NASA 和其他图源的署名按相应许可处理。
