# 用山脊找机位

| 手上有什么 | 用哪个 |
|---|---|
| 一片范围、一条路、一圈水岸 | [scan.py](#扫一大片--scanpy) 批量比 |
| 几个候选点 | [horizon.py match](#比较几个候选点--horizonpy) |
| 只想知道某处哪座山挡住视线 | [horizon.py profile](#某处能看见哪段山) |
| 先看候选点铺得怎样、剩多少 | [sites.py](#候选点从哪来--sitespy) |
| 一处海拔，或换一套高程 | [terrain.py](#高程来源--terrainpy) |

`scan.py` 与 `horizon.py match` 用同一个针孔模型：按视场角定透视比例，再拟合水平线的上下位置和小幅倾斜（`--max-tilt` 默认 3°，0 为固定水平）。坐标一律 WGS84，命令行和 CSV 纬度在前，GeoJSON 经度在前。照片和点列留在本机，在线高程会暴露所查的瓦片范围。

**误差小只说明这组假设解释得通。** 相似的山脊、焦距、高度和裁切会互相补偿，像素误差不能换算成定位精度。**山太近时误差大也不能排除。** 高程画不出几米高的石峰和树，正确机位也会差约“焦距像素 × 8 米 ÷ 山脊距离”，两三公里以内常有十几到二十几像素，比错误的远处候选还大。首位的山脊太近时 `warnings` 会写明。首位是远山时不会提醒，名单里的近山候选要自己算一下。这类地方改用岩石、建筑等细节来认。名单以外的地方没有比过，相邻网格点也不是独立证据。

## 取山脊点

手选分散的峰和谷，至少三个不同列，写成 `x,y` 两列 CSV（可有表头）或多个 `--point X Y`。保留原图宽度，跳过楼、树、云和太阳挡住的列。平直短段常有大量近似解。剪影清楚时可以自动取：

```sh
python3 scripts/prepare.py photo.jpg sky.png
python3 scripts/horizon.py extract sky.png --columns 0 900 --band 300 500 --stride 20 --contrast 20 > ridge.csv
```

它在左侧 900 列、第 300 到 499 行之间，每 20 列取一处上下亮度差最大的边界，弱于阈值就跳过。天空较暗时加 `--dark-sky`，`--format json` 另给图宽和图高。只读非交错 8 位灰度或 RGB PNG。窗框、云边和路灯也会入选，要目视删掉。

## 比较几个候选点 · horizon.py

```sh
python3 scripts/horizon.py match --candidate 35.52 138.74 --candidate 35.52 138.76 \
  --width 1200 --heading 170 190 1 --fov 40 60 1 --zoom 10 --elevation 850 --min-km 3 --max-km 25 \
  --point 0 468 --point 132 459 --point 255 445 --point 373 423 --point 487 384 --point 600 334 \
  --point 713 322 --point 827 381 --point 945 413 --point 1068 437 --point 1200 446 --svg ridge.svg
```

点列由第一处机位模拟而来，应找回朝向 180°、视场角 50°。

- **镜头**　`--heading`、`--fov` 写单值、起止或“起 止 步长”，如 `--heading 350 10` 可跨北。
- **高度**　`--agl` 是离地高，默认 1.7 米，`--elevation` 直接给海拔，都可列多个，二者不混用。Copernicus 含树冠和楼顶，林区公路可能比它低十几二十米，可多列几个值，如 `--agl -20 -8 2`。
- **`--min-km`**　略过近处，只检查远山。
- **输出**　`ranking` 按 `rmse_px` 排序，`best_points` 是首名逐点残差，`relief_px` 是轮廓自身的起伏，误差和它差不多时等于没比出来。`warnings` 说明这次比较还排除不了什么，首位误差大得离谱时会提醒名单里可能没有正确地点。这条很保守，**没提醒不等于名单里有**。`--svg` 画地形线和观察点，不含原图。水平线在任意列的行号是 `horizon_y + horizon_slope × (x − 图宽/2)`，可交给 [camera.py height](camera.md#由已知距离估拍摄高度)。
- **叠回照片**　`--overlay photo.jpg check.jpg` 把看得见的棱线按远近着色画在照片副本上，`scan.py` 也能用。加 `--overlay-rank 2` 画第二名，两张对着看。照片裁切过会错位。

### 某处能看见哪段山

```sh
python3 scripts/horizon.py profile 31.24 121.50 --agl 20 --azimuth 270 300 --step 5 --max-km 5 --step-m 50
python3 scripts/horizon.py profile 35.52 138.74 --elevation 850 --azimuth 140 220 --zoom 10 --min-km 3 --max-km 25 --format csv
```

每条射线给最大仰角 `elevation_deg`、距离 `distance_m`、海拔 `terrain_m` 和山脊经纬度。已计地球曲率和折射，`--refraction` 默认 1/7，0 为只算曲率。遮挡点正好落在距离边界时，换个范围再试。

## 扫一大片 · scan.py

```sh
printf 'x,y\n0,468\n132,459\n255,445\n373,423\n487,384\n600,334\n713,322\n827,381\n945,413\n1068,437\n1200,446\n' > ridge.csv
python3 scripts/scan.py --bbox 35.51 138.725 35.53 138.755 --spacing-m 600 \
  --points ridge.csv --width 1200 --heading 170 190 --fov 40 60 2 \
  --elevation 850 --min-km 3 --max-km 25 --checkpoint grid.db --svg grid.svg
```

- **算量**　`--dry-run` 只统计候选数、地形采样数和相机组合数，不取高程。默认 `--zoom 10 --step 1 --step-m 200 --min-km 0.2 --max-km 20`。山脊只有几百米远时，200 米的间隔可能漏掉正确机位，`--step-m` 取山脊距离的十分之一左右。
- **榜单被相邻点占满**　`--separation-m 800` 让入选点至少相隔 800 米，`--per-feature` 每个 `source_id` 只留最好一处。两者只改变展示。
- **导出**　`--format geojson` 或 `kml` 把名次和相机参数带进地图，`--format csv --top 0` 给完整名单。
- **加速**　有 NumPy 就自动用，`--jobs 4` 并行，结果不变，内存随进程增加。纯 Python 大范围细扫很慢。`--progress 1000` 报进度。
- **中断后续算**　`--checkpoint grid.db`，用同一条命令接着算。点列、候选或计算参数变了会拒绝复用，超过 128 MiB 的候选文件只核对大小、修改时间与首尾，在线高程不会重新核对，换过数据请另开断点。同一断点只供一个进程写。断点和导出文件含机位，分享前留意隐私。
- **朝向已知**　`--sites` 表里有 `heading_deg` 列时，`--near-heading 2` 只试与它相差 2° 以内的朝向，适合核对 [landmarks.py](landmarks.md) 的名单，或太阳、指南针已给出方向的机位。

### 远近几层山脊一起比

天际线多在十几公里外，相机挪几百米变化很小，相邻路段常常只差零点零几像素。近处的山坡挪几十米就会错位，加进来领先才明显。实测约 30×40 公里、8733 处道路机位、朝向未知，只比天际线时前两名是 2.85 和 2.86 像素。加上五层近处山脊后，前两处都在正确路段上，`score` 为 3.46 和 3.57，下一处是 4.07。需要 NumPy。

```sh
python3 scripts/scan.py --features roads.geojson --spacing-m 100 --points sky.csv \
  --layer near.csv --layer hill.csv:2:4 --width 2000 --height 1125 --heading 0 360 3 --fov 60 90 5 \
  --agl -20 -5 2 --dem cop30 --min-km 0.3 --max-km 40 --step 0.5 --step-m 30 --step-ratio 0.02 --jobs 4
```

- **`--layer`**　每层一个 CSV，天际线仍用 `--points`。只写文件名时，程序自己挑“只看多少公里以内”的截断距离，`层名_m` 是找到的中位距离。估得出远近就写 `文件:最近公里:最远公里`，更快。山坡被雾或云截断、看不到顶时一定要写，最远处写能见距离，否则程序会把它当成假棱线。
- **`score`**　各层误差按距离加权，近层受树高和地形误差影响大，分量自动减小。`rmse_px` 只算天际线，`层名_rmse_px` 是各层误差，逐点残差在 `layers`。各层都落在几百米内、误差又有十几像素的，多半是凑出来的。
- **步长**　朝向 3°、视场 5° 就够，程序会在最好的几组周围细分。`--step` 要细，约为照片上相邻取点间隔对应的角度。`--step-ratio 0.02` 让采样间隔随距离放大，几十公里的视线能省一半，单层也能用。
- **`--height`**　由天际线估计俯仰并修正，输出 `pitch_deg`。照片裁切过就不要给。
- **误差假设**　`--pixel-error` 默认 2，`--dem-error-m` 默认 8。照片糊、取点粗或近处树高时调大。

### 从高处往下看

远处是平原、海面或云海，能认的只有中间一座山头时，平直的远处边缘照样取 3–8 点给 `--points`，它定水平线，山头给 `--layer`。

```sh
python3 scripts/scan.py --sites places.csv --points sky.csv --layer hill.csv --width 2000 \
  --heading 0 357 3 --fov 50 70 5 --agl 2 10 --zoom 11 --max-tiles 600 \
  --min-km 0.3 --max-km 130 --step 0.5 --step-m 30 --step-ratio 0.02 --overlay photo.jpg check.jpg
```

`--max-km` 要够到远处边缘，`--zoom` 至少 11，这样一次要取几百张瓦片，约十几到三十 MB。大致知道朝向就把 `--heading` 收窄，更准也更快。云海边缘的高度不确定，水平线会偏，可把 `--pixel-error` 调大些。

### 照片里看得见路，先按路况筛

镜头和路的夹角、前方的弯、两侧的高低，都能先拿来筛路段。

```sh
python3 scripts/osm_extract.py province.osm.pbf --tag highway=primary,secondary,tertiary,unclassified \
  --bbox 南 西 北 东 -o roads.geojson
python3 scripts/sites.py --features roads.geojson --spacing-m 20 --bend 60 10 120 \
  --ground -90 80 -999 -10 --ground 90 70 -8 999 --dem cop30 > along.csv
python3 scripts/scan.py --sites along.csv --view -30 0 3 --points sky.csv --layer near.csv --layer hill.csv \
  --width 2000 --height 1125 --fov 60 90 5 --agl -10 2 --dem cop30 --min-km 0.3 --max-km 40 \
  --step 0.5 --step-m 30 --step-ratio 0.015 --jobs 8 --separation-m 300
```

- **来回两个方向**　去程和回程看到的左右相反，用了下面三项时每处自动各出一条，单独需要加 `--both-ways`。`axis_deg` 是行进方向，`--offset-m` 的左右也跟着它。
- **`--bend 前方米数 最小角 最大角`**　路向转过的角度，右正左负。例子是前方 60 米处已右转 10° 到 120°，眼前很直可写 `--bend 40 -8 8`。前方情况不明的点会保留。
- **`--ground 相对方向 距离 最低 最高`**　某方向某距离处比路面高多少米，0 是正前方，90 是右侧。例子是左侧 80 米处低 10 米以上、右侧 70 米处不比路面低 8 米。30 米一格的地形看不清几米高的路堑，数值放宽些。
- **`--view 最小角 最大角 步长`**　代替 `--heading`，是镜头相对行进方向的角度，右正左负。直路在画面里收拢到横坐标 x 时，约为 `-atan((x - 宽/2) / 焦距像素)`，收拢在画面右侧则为负。拿不准就放宽十几度。输出的 `heading_deg` 仍是真方位，`view_deg` 是这个夹角。
- **先看剩多少**　`sites.py --summary` 只报数量。剩几十万就加条件或加大间距，剩几百说明条件可能太严。

实测约 145×105 公里的山区，每 20 米一处、来回两个方向共 85 万点，筛到 1.7 万，再比四层山脊，八个进程约 70 秒，正确路段排第 1（`score` 3.49，下一处不同路段 4.00）。条件是知道答案后读的，不代表每次都这么顺。道路在 OSM 里漏标，或拍摄者离开了路面，正确机位就不会进名单。

选出前几处后，用没参与比对的近景检验：[像素预测](camera.md#给定机位画面左右能对上吗)、[底图](maps.md)上的道路和岸线，或交给 [pose.py](camera.md#远近景联合解算--posepy) 细化。

## 候选点从哪来 · sites.py

`scan.py` 和 `landmarks.py` 直接接受下表的参数。`sites.py` 用同一组参数只生成 CSV，便于先看覆盖或重复使用。

| 线索 | 参数 | 要点 |
|---|---|---|
| 大致区域 | `--bbox 南 西 北 东 --spacing-m 500` | 按格心取点。跨 180° 分两片。配合下面几种来源时用作范围过滤 |
| 自己列的点 | `--sites places.csv` | 表头 `lat,lon`，可加 `name,source_id` |
| 道路、索道、岸线 | `--features ways.geojson --spacing-m 100 --offset-m -50 0 50` | 点、线、面边界都行。侧移按线的次序左负右正，不表示水陆或行车方向 |
| 水体分类图 | `--mask water.tif --water 2 --land 1 --near-water-m 200` | 取水边的陆地像元，默认八邻域，NoData 不参与。需要带坐标系、正北向上的 GeoTIFF，可来自 [JRC 或 Sentinel-2](maps.md#水位与岸线) |

```sh
python3 scripts/sites.py --bbox 35.51 138.725 35.53 138.755 --spacing-m 600 --summary
printf 'lat,lon,name,source_id\n35.52,138.74,A,west\n35.52,138.76,B,east\n' > places.csv
python3 scripts/scan.py --sites places.csv --points ridge.csv --width 1200 \
  --heading 170 190 --fov 40 60 2 --agl 2 10 --min-km 3 --per-feature --format geojson
```

折线用 [Overpass](overpass.md) 的 `out geom` 取得。下例查索道，道路换成 `way["highway"]`，水体边界换成 `nwr["natural"="water"]`。

```sh
python3 scripts/overpass.py --query '[out:json][timeout:25];way["aerialway"]({{bbox}});out geom;' \
  --bbox 35.48 138.73 35.52 138.79 -o ways.geojson
python3 scripts/scan.py --features ways.geojson --spacing-m 100 --points ridge.csv --width 1200 \
  --heading 0 360 5 --fov 40 80 5 --agl 10 30 --per-feature --format kml > lines.kml
```

每点带 `source_id`、`name`、里程 `along_m`、切线方位 `axis_deg` 和侧移 `offset_m`，不跨缺口连线。索道离地高度与地面起伏无关。地图漏标、水位变化和图幅接缝都可能漏掉候选。对外制图保留 [© OpenStreetMap 贡献者](https://www.openstreetmap.org/copyright)。

## 高程来源 · terrain.py

```sh
python3 scripts/terrain.py sample --point 35.52 138.74 --point 35.3606 138.7274 --dem cop90
python3 scripts/horizon.py profile 35.52 138.74 --dem cop30 --azimuth 170 190 \
  --elevation 850 --min-km 3 --max-km 25 --step 1
```

| `--dem`（或 `--source`） | 特点 |
|---|---|
| `terrarium`（默认） | [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/)，标准库可读，`--zoom` 只对它有效 |
| `cop90`、`cop30` | [Copernicus GLO-90 / GLO-30](https://registry.opendata.aws/copernicus-dem/)，含树冠和建筑的地表模型，按 [1° 图幅](https://copernicus-dem-30m.s3.amazonaws.com/readme.html)缓存，单幅可达数十 MiB。没有图幅的海域会报错，缺测不补零 |
| `local.tif` | 本地单波段、有坐标系、米制的 GeoTIFF |

后三种需要 NumPy 与 Rasterio。默认缓存在用户缓存目录的 `geolocate-photos` 下，`--cache` 换目录，`--offline` 只读缓存，`--max-tiles` 限制每次取用的瓦片数，默认 128。

粗搜用默认高程，**最后几处换 `cop30`、步长收到 0.25° 再比**，[实测](evidence.md#常见误导与验证边界)两样缺一就分不开。加密采样补不出源数据里没有的山尖和树冠。两套高程可能共享部分观测，不算独立证据。对外发布时按来源页署名。
