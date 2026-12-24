# 用地物的排列反查机位

照片里数得出几样地物，又不知道在哪时，拿它们的横坐标去比整片区域的地图数据，找出哪些位置、朝向和焦距能看到同样的排列。计算全在本机。

| 看见什么 | 用哪个 | 至少量几个 |
|---|---|---|
| 风机、烟囱、水塔，不必成排，可混用几类 | [landmarks.py](#不成排的地物--landmarkspy) | 3 个，焦距未知时 5 个 |
| 同一条线路上的输电塔 | [towers.py](#成排的输电塔--towerspy)，按线路顺序匹配 | 3 座，4 座以上才有把握 |

**把结果当候选名单，不要直接当答案。** 点位一密，许多地方都能凑出不到 1 像素的误差，名单里没有也不能排除一个地方。有像高时筛选力强得多，能量就量。模型假设镜头大致水平、没有明显滚转，照片未经镜像和全景拼接。

## 不成排的地物 · landmarks.py

需要 NumPy。下例是海上虚构的五台风机和三个干扰点，机位在 (0, 0) 附近，朝正北，焦距 1400 像素。

```sh
printf '%s\n' 'lat,lon,source_id' '0.035,-0.012,A' '0.046,-0.007,B' '0.030,0.001,C' '0.052,0.009,D' '0.038,0.013,E' \
  '0.020,0.050,F' '-0.030,0.010,G' '-0.040,-0.030,H' > turbines.csv
python3 scripts/landmarks.py turbines.csv --width 1600 --x 320.0 586.96 846.67 1042.31 1278.95 \
  --bbox -0.03 -0.03 0.03 0.03 --fov 40 80 --jobs 1 --top 3
```

**点位表**　用 [overpass.py](overpass.md) 或 [osm_extract.py](overpass.md#服务器都连不上) 取，可给多个文件，面取包围框中心，CSV 要有 `lat,lon` 表头。范围比机位范围至少多出 `--max-km`。风机可用公开库 [GOWIRES](https://zenodo.org/records/18768952) 补 OSM 的漏标，两套合用先去重，同一台常会差几十米。

```sh
python3 scripts/overpass.py --query '[out:json][timeout:120];node["generator:source"="wind"]({{bbox}});out;' \
  --bbox 40.6 114.2 41.8 116.0 -o wind.geojson
```

**照片读数**

| 参数 | 说明 |
|---|---|
| `--x` | 各地物中轴的横坐标，次序不限。塔身倾斜时取塔基上方同一高度 |
| `--height-px` | 对应的像高，如塔基到轮毂，同类按等高处理。有的看不到塔基时改用 `--observations 读数.csv`，表头 `x`，可加 `height_px`、`match`、`name`，那一格留空 |
| `--object-m 60 160` | 实际高度的合理范围，去掉离谱的解 |
| `--match` | 各横坐标的类别，如 `generator:source=wind man_made=chimney`，只给一个则共用。几类混用时假匹配少得多 |
| `--fov 30 60` 或 `--focal-px` | 镜头范围，默认 20° 到 100°，越窄越快、假匹配越少 |
| `--missing 1` | 容许一个横坐标在点位表里找不到 |
| `--complete` | 视野里的同类都量过了，没对上的点位逐个重扣。远处有遮挡或点位表比照片新时不要用 |

**机位范围**　与 [sites.py](ridges.md#候选点从哪来--sitespy) 相同，可用网格、沿路或自己的坐标表。网格只用来找对应关系，之后机位会连续调整，默认 250 米通常够用。地物只有几百米远时减小间距，`warnings` 会给建议值。沿路和列表的候选默认离采样点不超过一个间距。

**看结果**　`score` 综合横坐标、像高、缺失读数和没对上的点位，`rmse_px` 只看横坐标。`matches` 是每个地物对应谁，`unexplained` 是视野内没有对应读数的点位数。`spare_readings` 不大于 1 时，误差小不说明问题。`position_m_per_px` 是读数差 1 像素时机位的移动量，地物都很远时可达几十到上百米，要靠道路和近景再定。

用真实风机点位随机造题，每题在 40×40 公里里找，量 6 到 8 台，读数带 2 像素噪声、点位带 10 米误差：

| 读数 | 题数 | 正确机位排第 1 | 进前 10 | 没找到 |
|---|---|---|---|---|
| 横坐标和像高 | 48 | 31（65%） | 39（81%） | 7（15%） |
| 只有横坐标 | 24 | 5（21%） | 9（38%） | 13（54%） |

没找到的多是噪声超过容差，或地物只有几百米远。范围越大假匹配越多，先用别的线索缩小再搜。约 370×240 公里、两千多台风机，六个进程十几秒能比完。

**再用山脊排一遍**

```sh
python3 scripts/landmarks.py wind.geojson --width 1600 --observations towers.csv --object-m 60 160 \
  --bbox 40.8 114.4 41.6 115.8 --format csv -o places.csv
python3 scripts/scan.py --sites places.csv --points ridge.csv --width 1600 --heading 0 360 1 --fov 25 60 2 \
  --near-heading 2 --dem cop90 --step 0.5 --step-m 60
```

`--near-heading 2` 很关键：假候选单看山脊也能在别的方向凑出相近的误差，要求两种朝向一致就露馅。一道照片题在八个省、三万多台风机里比了 1555 万处机位，约 6 分钟，正确机位先排第 2，再用朝向一致的山脊核对，误差 3.3 像素，第二名是 7.0。`--format geojson` 或 `kml` 可在[地图](maps.md)上看视线，定下一处后用 [pose.py](camera.md#远近景联合解算--posepy) 精解。

## 成排的输电塔 · towers.py

沿每条 OSM 电力线截取相邻节点，按两个方向拟合机位，默认离线。**只有三列横坐标时零残差很常见**，即使知道焦距，也可能有成千上万段并列。

```sh
printf '%s\n' '{"type":"Feature","id":-701,"properties":{"power":"line"},"geometry":{"type":"LineString","coordinates":[[-0.006,0.014],[-0.002,0.017],[0.003,0.016],[0.008,0.013]]}}' > demo.geojson

python3 scripts/towers.py demo.geojson --width 2048 --cx 968 \
  --x 410.857 815.059 1211.75 1768 --height-px 25.888 21.319 22.652 27.879 \
  --focal-px 1100 1500 100 --max-rmse-px 0.05
python3 scripts/powerlines.py demo.geojson -o demo.db
python3 scripts/towers.py demo.db --width 2048 --cx 968 --x 410.857 815.059 1211.75 \
  --focal-px 1100 1500 200 --all-poses --format kml -o demo.kml
```

第一条命令的首解在 (0, 0) 附近，朝正北，焦距 1300 像素，塔高约 31 米。只留前三列横坐标时，两段都能拟合，每段 6 个解。

**线路从哪来**

- **离线包**　[Geofabrik](https://download.geofabrik.de/) 的 `.osm.pbf`，[中国页](https://download.geofabrik.de/asia/china.html)有分省包，多为几十 MB，全国约 1.6 GB。[列支敦士登](https://download.geofabrik.de/europe/liechtenstein.html)约 3.4 MB，适合试跑。读取需要 [pyosmium](https://docs.osmcode.org/pyosmium/latest/)。
- **重复搜索**　先用 `powerlines.py` 把 [power=line](https://wiki.openstreetmap.org/wiki/Tag:power=line) 和 `minor_line` 存成 SQLite。`--fast-pbf` 用内存换速度，全国包约 146 MiB，峰值内存约 2.7 GiB。
- **小范围**　[Overpass](overpass.md) 的原始 JSON 或 GeoJSON 可直接读，上限 128 MiB。要用 `out geom` 的折线，只有塔点或 `out center` 不行。GeoJSON 属性要有 `power` 和 `osm_id`（如 `way/编号`）或数值 `id`。

```sh
python3 scripts/powerlines.py liechtenstein-latest.osm.pbf -o lines.db
python3 scripts/overpass.py --query '[out:json][timeout:25];way["power"~"^(line|minor_line)$"]({{bbox}});out geom;' \
  --bbox 47.09 9.48 47.16 9.57 --format osm --dry-run
```

公开分发时保留 [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright) 和 [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) 说明。

**读数和约束**

| 已知的量 | 参数 |
|---|---|
| 横坐标、主点 | `--x`、`--width`、`--cx`。裁掉左侧 L 像素又缩放 s 倍时，主点为 `(原主点 − L) × s`，可在图外，焦距和像高也乘 s |
| 镜头 | `--focal-px 1100 1500 25` 或 `--fov 40 80 2`，省略时试 20° 到 100°。`f = width / (2 tan(FOV/2))` 只对居中画面成立，偏心裁切宜用焦距像素，`frame_fov_deg` 是当前左右边缘的实际夹角 |
| 朝向 | `--heading 350 10`，拟合后筛选，不参与拟合 |
| 像高 | `--height-px` 从塔基到同一结构位置，默认拟合一个共用塔高，`--height-m 31` 可固定，也可逐塔给。遮挡或塔型不同会破坏等高假设 |
| 漏看一座 | `--allow-skip`，`skipped` 标出假设漏看的塔。不跨 way 和缺口，也不处理折返造成的左右错序 |
| 线路 | `--bbox` 限塔位不限机位，`--span-m 150 650` 每档距离，`--max-turn 25` 相邻档转角，`--voltage 220000`、`--circuits 2`。指定电压或回路后，缺标签的线路会被去掉 |

**看结果**

- **并列多少**　`counts` 里 `segments` 是比过的窗口，`candidates` 是有解的窗口，`poses` 是全部机位解，`best_ties` 是首位并列段数。`--top` 只控制展示。
- **哪座对哪列**　`observations` 的 `node_index` 对应 `nodes[].index`，另给方位、距离和残差。`direction=1` 表示从左到右与地图记录同序。`turns_deg` 右转为正。
- **误差**　`rmse_px` 含横坐标和像高，另列 `x_rmse_px`、`height_rmse_px`，`--max-rmse-px` 默认 4。
- **焦距和距离互相补偿**　`pose_count`、`focal_range_px`、`max_shift_from_best_m` 说明解有多散，`--all-poses` 看全部。采样点之间的窄解可能漏掉，可加密焦距。
- **像素误差放大**　`fixed_focal_x_m_per_px` 是焦距已知时读数差 1 像素对应的机位移动，`free_focal_x_m_per_px` 是焦距放开时。上例四塔分别约 30 米和 569 米。`null` 表示约束不足。

**拿别的地物核对**　以下只附加到首解，不参与排名。`--base-y` 与 `--horizon-y`（相机水平线，不是山脊）推出塔基比镜头高多少，即 `inferred_base_above_eye_m`。加 `--dem terrarium --agl 2` 给出地形算的 `dem_base_above_eye_m` 和 `residual_base_y_px`，来源见 [terrain.py](ridges.md#高程来源--terrainpy)。`--near nearby.geojson` 给机位和各塔到桥、风机、水边等要素的最近距离。有远山时交给 [horizon.py](ridges.md#比较几个候选点--horizonpy)。

OSM 折点未必是塔位，有的线路只画转角塔。平直等距的线路、挤在窄视角里的塔尤其难分。空结果也可能来自地图分段或筛选太严。
