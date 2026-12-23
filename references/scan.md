# 从一段山脊比较大批候选

只有大致范围时，`scan.py` 可以在同一组镜头假设下比较不同区域。手里已有少量机位时，[horizon.py match](toolbox.md#horizonpy) 可直接给点。两者按同一针孔投影拟合水平线高度、小幅倾斜和峰谷的纵向误差，不对地名、天气或题面提示赋权。

## scan.py

以下是富士山北侧的计算样例。照片侧用 11 个模拟像素点，图宽 1200。真实点列可由 `horizon.py extract` 导出或手写成 `x,y` 两列 CSV。`--points -` 可读标准输入，也可以把 `--points ridge.csv` 换成多组 `--point X Y`。以下命令中的文件名均指当前目录，重定向会覆盖同名文件。

```sh
printf 'x,y\n0,468\n132,459\n255,445\n373,423\n487,384\n600,334\n713,322\n827,381\n945,413\n1068,437\n1200,446\n' > ridge.csv
python3 scripts/scan.py --bbox 35.51 138.725 35.53 138.755 --spacing-m 600 \
  --points ridge.csv --width 1200 --heading 170 190 --fov 40 60 2 \
  --elevation 850 --min-km 3 --max-km 25 --checkpoint grid.db --svg grid.svg
```

- **范围和镜头**　示例有 20 个网格中心，朝向每度一档，水平视场每 2° 一档。`--heading 350 10 2` 可跨北，`--fov 50` 可固定视场。`--agl 2 10 20` 或多次 `--agl` 比较不同离地高度，默认加在 DEM 上 1.7 米。`--elevation` 直接给海拔，也能列举。二者不混用。
- **算量**　`--dry-run` 统计候选数、沿射线的地形采样量和相机组合数，不获取高程。`terrain_samples` 和 `camera_trials` 包含复用的部分，地面取高另计。扫描默认 `--zoom 10 --step 1 --step-m 200 --min-km 0.2 --max-km 20`。同一机位共享地形采样。减小方位步长或距离间隔会加大计算量，稀疏采样则可能跨过尖峰。山脊只有几百米远时，默认的 200 米间隔可能漏掉正确机位，把 `--step-m` 减到山脊距离的十分之一左右，输出的 `warnings` 也会提醒。点列若很密，可保留原图宽度，只选分散的峰谷。
- **输出**　JSON 的 `sample_bbox` 是实际采样边界。`ranking` 给每个机位、高度组合下误差最小的朝向、视场、焦距、水平线和 `rmse_px`，默认展示前 20 项。`best_points` 给首项各列的预测、残差和最近采样射线的遮挡距离。`--svg` 保存曲线与观测点对照图，不含原照片。空白区段没有观测约束。
- **邻近机位挤满榜单**　`--separation-m 800` 只展示与已展示点相隔至少 800 米的候选。`--per-feature` 可比较不同 `source_id` 各自最好的机位。两者都只改变展示。`--top 10 --format geojson` 或 `--format kml` 可把名次、坐标和相机参数带入地图，`--format csv --top 0` 流式输出完整排序表，不带叠图或间距筛选。
- **加速与续算**　默认有 NumPy 就用，`--engine python` 用标准库和 Terrarium，`--engine numpy` 显式选择加速。单机位的耗时随射线、距离样本、照片点及镜头组合数而变，纯 Python 大范围细扫可能很慢。`--progress 1000` 向标准错误输出进度。排名写入临时 SQLite，`--checkpoint grid.db` 则保留断点，每 64 个机位或约 2 秒提交一批。同一断点只供一个进程写入。中断后用同一计算命令可复用已完成的批次，可换 `--top`、输出格式、缓存和瓦片上限。图像点列、候选文件指纹、引擎或计算参数不一致时会拒绝复用。大于 128 MiB 的文件只核对大小、修改时间与首尾片段，在线瓦片内容不会重新核对。换过数据版本可另开断点。已有 SVG 请换新文件名或省略该项。断点和导出文件含机位，分享前留意隐私。

- **朝向已知**　`--sites` 的表里有 `heading_deg` 列时，`--near-heading 2` 只试与它相差 2° 以内的朝向。适合核对 [landmarks.py](landmarks.md) 导出的名单，或指南针、太阳已给出方向的机位。
- **并行**　`--jobs 4` 用四个进程同时算，结果与单进程相同，需要 NumPy。各进程各自读高程，内存随之增加。

### 远近几层山脊一起比

照片里除了天际线，常有近处的山坡、中间的小山。天际线多在十几公里外，相机挪几百米变化很小，相邻路段的误差常常只差零点零几像素。近处几层挪几十米就会错位，把它们加进来，领先才明显。实测一片约 30×40 公里、8733 处道路机位、朝向未知，只比天际线时第 1、2 名是 2.85 和 2.86 像素；加上五层近处山脊后，前两处都在正确路段上，`score` 为 3.46 和 3.57，下一处是 4.07。每层各存一个 `x,y` 两列的 CSV，天际线仍用 `--points`。需要 NumPy。

```sh
python3 scripts/scan.py --features roads.geojson --spacing-m 100 --points sky.csv \
  --layer near.csv --layer hill.csv:2:4 --width 2000 --height 1125 --heading 0 360 3 --fov 60 90 5 \
  --agl -20 -5 2 --dem cop30 --min-km 0.3 --max-km 40 --step 0.5 --step-m 30 --step-ratio 0.02 --jobs 4
```

- **不知道多远**　只写文件名，程序会给每层自己挑一个截断距离，也就是“只看多少公里以内时的轮廓”，输出的 `层名_m` 是找到的中位距离。能估出远近时写成 `文件:最近公里:最远公里`，更稳也更快。
- **看结果**　排名用 `score`，由各层误差按距离加权得出。同样的树高和地形误差，近处造成的像素偏差更大，所以近层占的分量会自动减小。`rmse_px` 是天际线的误差，`层名_rmse_px` 是各层的误差，首位每个点的残差在 `layers`。各层都落在几百米内、误差又有十几像素的候选，多半是凑出来的。
- **镜头和步长**　先按 `--heading`、`--fov` 的步长粗找，再在最好的几组周围自动细分，所以朝向每 3°、视场每 5° 也够用。`--step` 仍要细，大约是照片上相邻取点间隔对应的角度。
- **低头或抬头**　给出 `--height` 后由天际线估计俯仰并修正，输出 `pitch_deg`。照片裁切过就不要给。
- **机位高度**　`cop30` 是含树冠的地表，林区公路的实际高度可能比它低十几二十米。`--agl` 多列几个值，如 `-20 -5 2`。
- **近处细、远处粗**　`--step-ratio 0.02` 让采样间隔随距离放大，近处仍按 `--step-m`。几十公里的视线可省下大半采样，单层比对也能用。
- **误差假设**　`--pixel-error` 默认 2 像素，`--dem-error-m` 默认 8 米。照片糊、取点粗，或近处树很高时可以调大。

这里的镜头模型是近似的，适合从几千个机位里挑出前几名。定下路段后，把各层山脊连同近处地物交给 [pose.py](pose.md) 精解。

### 照片里看得见路，先按路况筛

站在路上或路边拍的照片，除了山脊还能读出两件事：镜头和路的夹角，以及路两侧的高低和前方的弯。先用它们筛路段，整片山区的路网也能在几分钟内比完。

```sh
python3 scripts/osm_extract.py province.osm.pbf --tag highway=primary,secondary,tertiary,unclassified \
  --bbox 南 西 北 东 -o roads.geojson
python3 scripts/sites.py --features roads.geojson --spacing-m 20 --bend 60 10 120 \
  --ground -90 80 -999 -10 --ground 90 70 -8 999 --dem cop30 > along.csv
python3 scripts/scan.py --sites along.csv --view -30 0 3 --points sky.csv --layer near.csv --layer hill.csv \
  --width 2000 --height 1125 --fov 60 90 5 --agl -10 2 --dem cop30 --min-km 0.3 --max-km 40 \
  --step 0.5 --step-m 30 --step-ratio 0.015 --jobs 8 --separation-m 300
```

- **来回两个方向**　同一处路，去程和回程看到的左右相反，所以每处各出一条，`axis_deg` 是行进方向。用了 `--bend`、`--ground` 或 `--view` 时自动如此，单独需要可加 `--both-ways`。这时 `--offset-m` 的左右也跟着行进方向走。
- **`--bend 前方米数 最小角 最大角`**　路向转过的角度，右正左负。例子是前方 60 米处已右转 10° 到 120°。眼前很直可写成 `--bend 40 -8 8`，可重复。线段到头、前方情况不明的点会保留。
- **`--ground 相对方向 距离 最低 最高`**　某个方向、某个距离处比路面高多少米。0 是正前方，90 是右侧，-90 是左侧。例子是左侧 80 米处低 10 米以上、右侧 70 米处不比路面低 8 米。30 米一格的地形看不清几米高的路堑，树冠也会抬高地面，数值放宽一些。
- **`--view 最小角 最大角 步长`**　代替 `--heading`，镜头相对行进方向的角度，右正左负。直路在画面里收拢到的横坐标记作 x，夹角约为 `-atan((x - 宽/2) / 焦距像素)`。路收拢在画面右侧时，镜头偏向路的左边，角度为负。拿不准就前后各放宽十几度。输出的 `heading_deg` 仍是真方位，`view_deg` 是这个夹角。
- **先看剩多少**　`sites.py` 加 `--summary` 只报数量。剩几十万时加条件或加大间距，剩几百时说明条件可能太严，放宽一条再看。

实测约 145×105 公里的山区，每 20 米一处、来回两个方向共 85 万个点，按上面三条筛到 1.7 万，再比四层山脊，八个进程约 70 秒。正确路段排第 1，`score` 3.49，下一处不同路段是 4.00。同样的机位不限方向、算整圈，每处耗时约多八成。这是用已知答案检验程序，条件也是按已知答案的照片读的，不代表每次都这么顺。

道路在 OSM 里漏标，或拍摄者离开了路面，正确机位就不会进名单。

山脊误差小只说明所给范围、采样和相机模型能解释这段轮廓。镜头裁切、俯仰、地形分辨率与近处遮挡可能互相补偿。可以比较不同机位对同一个近景物的 [像素预测](toolbox.md#camerapy)，或在[同一底图](imagery.md)看道路、岸边开口与地物顺序。近处有能量坐标的地物时，把扫描选出的机位交给 [pose.py](pose.md) 联合细化。

## sites.py

`scan.py` 直接接受下表的候选参数。想看空间覆盖、单独筛选或复用这批点时，`sites.py` 使用同一组参数，只生成 CSV。`--summary` 只给数量和范围。命令行、CSV 按 WGS84 纬度在前，GeoJSON 坐标按经度在前。

| 线索 | 候选参数 | 采样含义与限制 |
|---|---|---|
| 大致区域 | `--bbox 南 西 北 东 --spacing-m 500` | 按格心取点，各纬圈分别估列数，实际间距不大于指定值。经度跨 180° 可分两片。文件输入也可加范围过滤。 |
| 自己列出的点 | `--sites places.csv` | 有 `lat,lon` 表头，可加 `name,source_id`。一个 ID 可对应多个点。 |
| 道路、索道、岸线 | `--features ways.geojson --spacing-m 100 --offset-m -50 0 50`，可加[沿路筛选](#照片里看得见路先按路况筛) | 接受点、多点、线、多线、面与多面的边界。沿折线累计里程，开口线含末端。侧移按线的次序左负右正，方向不表示行进方向，也不指明水陆。 |
| 水体分类栅格 | `--mask water.tif --water 2 --land 1 --near-water-m 200` | 第一波段，默认取水体八邻域内的非水像元。可指定以米估算的方形邻域半边长，至少 1 像元，斜向距离更长。陆地与水体值均可列举，NoData 不参与。按栅格中心估间距，每格保留一个符合的陆地像元。 |

```sh
python3 scripts/sites.py --bbox 35.51 138.725 35.53 138.755 --spacing-m 600 --summary
printf 'lat,lon,name,source_id\n35.52,138.74,A,west\n35.52,138.76,B,east\n' > places.csv
python3 scripts/scan.py --sites places.csv --points ridge.csv --width 1200 \
  --heading 170 190 --fov 40 60 2 --agl 2 10 --min-km 3 --per-feature --format geojson
```

[Overpass](overpass.md) 的 `out geom` 能给出实际折线。如下可查指定框中的索道，`--dry-run` 可只看查询。改查道路时可换成 `way["highway"]`，水体岸界可换成 `nwr["natural"="water"]`。中心线、边线和包围框中心含义不同。地图漏标、查询超时或边界裁切会影响覆盖面。

```sh
python3 scripts/overpass.py --query '[out:json][timeout:25];way["aerialway"]({{bbox}});out geom;' \
  --bbox 35.48 138.73 35.52 138.79 -o ways.geojson
python3 scripts/sites.py --features ways.geojson --spacing-m 100 > along.csv
python3 scripts/scan.py --features ways.geojson --spacing-m 100 --points ridge.csv --width 1200 \
  --heading 0 360 5 --fov 40 80 5 --agl 10 30 --per-feature --format kml > lines.kml
```

每条线保留 `source_id`、`name`、沿该段起点的 `along_m`、切线真方位 `axis_deg` 和侧移 `offset_m`。多段几何各自起算，不跨缺口连线。线路海拔可能与地面起伏无关。用 OSM 结果对外制图时保留 [© OpenStreetMap 贡献者与许可](https://www.openstreetmap.org/copyright)。

水体候选可直接用 [JRC 月度图或 Sentinel-2 分类切片](imagery.md)。本地分类图需带坐标系、正北向上。大图分窗读取，`--bbox` 能限定观察范围。`--spacing-m` 默认 250 米，在很长的岸线和稀疏栅格上都只表示大致采样尺度，水体未观测、跨图幅接缝或季节水位变化均可能漏掉候选。

## terrain.py

高程来源也可写成 `--source`，例如 `terrain.py sample --point 0 0 --source terrarium`。`horizon.py profile/match`、`scan.py` 和 [towers.py](towers.md) 都接受这个别名，其中 `towers.py` 只在显式指定来源时查高程。

```sh
python3 scripts/terrain.py check
python3 scripts/terrain.py sample --point 35.52 138.74 --point 35.3606 138.7274 --dem cop90
python3 scripts/horizon.py profile 35.52 138.74 --dem cop30 --azimuth 170 190 \
  --elevation 850 --min-km 3 --max-km 25 --step 1
```

`terrain.py sample`、`horizon.py profile/match` 和 `scan.py` 共用高程选项。默认 `--dem terrarium` 可用标准库读取 [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/)。`--zoom` 只作用于此来源。另一套 [Copernicus GLO-90 / GLO-30](https://registry.opendata.aws/copernicus-dem/) 分别用 `--dem cop90` 和 `--dem cop30`，按需缓存完整的 [1° 图幅](https://copernicus-dem-30m.s3.amazonaws.com/readme.html)，单幅可能数十 MiB。无图幅的海域或未公开区域会报错，缺测不会补零。

`--dem local.tif` 支持本地有坐标系、米制高程的单波段 GeoTIFF，视线触及 NoData 或超出覆盖时会提示。后面三种来源用 [NumPy 与 Rasterio](toolbox.md)。`--cache DIR` 下 Terrarium 为 `z/x/y.png`，另两套在线栅格各有 `cop90` / `cop30` 子目录。`--offline` 只读本地数据。`--max-tiles` 默认每次最多取用 128 张不同的在线源瓦片，含已缓存的，解码后的内存缓存另有上限。网络请求会暴露瓦片范围。

Copernicus 是地表模型，树冠和建筑可能影响高程。同一视点可固定相机参数更换数据源，留意近处坡面、山顶位置与遮挡距离的变化。两套数据可能共享部分观测，垂直基准也未必相同。对外使用数据时按各来源许可和署名说明处理。
