# 给一片区域的卫星图排先后 · satrank.py

知道东西从上面看长什么样，又只知道大概在哪一带时用。它把区域切成重叠的方格取影像，按描述排序，给出前几十格的拼图和坐标，由你再看图核实。

**中国大陆没有可以批量取的高清来源。** 内置的只有 2022 年下半年的零散小片。大陆的题主要靠用户自己存下的图，或用 Sentinel-2 找两三百米以上的大目标。

地图上标过的东西先查 [overpass.py](overpass.md)，又快又省流量。它适合 OSM 没画的，以及标签说不清的外观，如“操场北边有一排蓝屋顶”。

## 用法

需 NumPy 和 Pillow，GeoTIFF 另需 Rasterio。从 Skill 目录运行，先加 `--dry-run` 看格子数、流量和耗时：

```sh
python3 scripts/satrank.py rank --source usgs --bbox 40.76 -96.72 40.81 -96.63 --target-m 180 \
  --text "红色跑道的操场" --text "a red running track around a football field" -o 新文件夹
```

- **区域**　`--bbox 南 西 北 东`、`--near 纬 经 --radius-m`、`--area 面.geojson`、`--line 线.geojson --width-m`，或 `--sites 候选.csv`（每点一格，加 `--radius-m` 看周围）。
- **`--target-m`**　要找的东西大约多长，最影响结果。格子取它的两倍，保证总有一格装得下整个目标。
- **找什么**　`--text` 描述，中英文都行，几句说同一样东西更稳。`--not` 是不要的东西。`--image` 是参考图，**须从上往下拍、范围和格子差不多**，平视照片不管用，可从别处的卫星图截一块同类的。`--combine all` 要求每个条件都像。
- **不用模型**　`--look track` 找红色跑道，`--look circle --diameter-m 15 60` 找圆，`--look blue-roof` 找蓝屋顶，`--color '#b5483a'` 找某种颜色。圆形法分不出水池、棒球场和树冠，水面会混进蓝屋顶，绿色和灰色跑道找不到。

## 影像

`satrank.py sources` 列出内置来源和条款：美国本土 `usgs`（约 1.8 米，稳）和 `naip`（更细，常超时），荷兰 `nl`，香港 `hk`（须署名，公开放进地图应用还要带地政总署标志，不得短时间大量请求），日本 `gsi`（没实测过，条款没说能否批量，一次最多 300 张），`earthview`（全球零散小片，1 米，相邻小片亮度不一）。`--template` 可接用户获准批量使用的瓦片。Google、高德、百度、Esri 和必应的条款不许批量取或缓存，不接。

自己的图放进一个文件夹，用 `--images 文件夹 --credit 来源`。坐标取自 [maptiles.py](maps.md) 存图时的同名 `.json`、GeoTIFF，或 `images.csv`（表头 `file,south,west,north,east`，图须正北朝上）。都没有就每张图当一格，只排先后。Sentinel-2 用 `imagery.py clip --asset visual` 裁好再放进来。

## 模型

`--text` 和 `--image` 要先下载 SigLIP 2（约 1.5 GB，Apache-2.0，默认从魔搭取）。先运行 `python3 scripts/satrank.py fetch-model siglip2` 把大小、来源和许可告诉用户，同意后加 `--yes`，会核对校验值。另有 `git-rsclip`（409 MB，只懂英文），权重页标 Apache-2.0，作者的代码仓库却写着仅供学术用途，说法不一，用前请用户定。模型只在本机算，不上传图片，运行时约占 2 GB 内存。

## 读结果

- 文件夹里有 `sheet.jpg`（正北朝上，带编号和比例尺）、`results.json`、`.csv`、`.geojson` 和 `.kml`，坐标都是 WGS84。CSV 可直接给 `sites.py`、`scan.py` 的 `--sites` 和 `layout.py fetch --places`。
- **分数只排先后，不是概率。** 实测里没有目标的区域，第 1 名照样有 4 分上下，和有目标时分不开。没列出也不等于没有，云影、施工和影像年份都会漏。
- 相邻格看到同一样东西会合并，`merged` 是合并了几格。两个目标挨得近也会并掉，可加 `--merge-m 0`。
- 同一区域换描述不重新下载，也不重算特征，通常一两秒。改 `--target-m` 要重算。
- 超过 2000 格或 30 MB 会停下，用 `--max-cells`、`--max-mb` 放宽前先问用户。服务器限流或连续报错也会停下，过一阵运行同一条命令接着取。

12 道位置已知的题里，21 个目标有 20 个排进前 10。连取图带计算每平方公里约 2–10 秒，流量 0.2–4 MB，取决于来源和目标大小。
