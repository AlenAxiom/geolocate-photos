# 本地量测与图片处理

从技能根目录运行，Python 3.9+，各命令和子命令可加 `--help`。多数命令默认输出 JSON。即使 Overpass 不可用，已有坐标仍可用 `geo.py`、`camera.py` 和 `sun.py` 离线核验，[山脊匹配](toolbox.md#horizonpy)可单独取高程瓦片或读缓存。

## 依赖与入口

标准库能处理 Terrarium 高程、[网格与沿线扫描](scan.md)、[坐标换算、SVG 拼图和卫星影像检索](imagery.md)。`prepare.py` 和 [reverse.py](maps.md#批量识图--reversepy) 另用 FFmpeg，ExifTool 可选。以下检测只读当前解释器，第二条示例用 uv 准备临时环境，可能下载依赖。

```sh
python3 scripts/terrain.py check
uv run --no-project --with numpy --with rasterio --with pillow python scripts/terrain.py check
```

批量加速只需 NumPy，[远近景联合解算](pose.md)、[地物排列反查](landmarks.md)和[多层山脊](scan.md#远近几层山脊一起比)必须有 NumPy。Copernicus、GeoTIFF、分类水体和 Sentinel-2 切片用 NumPy 与 Rasterio。拼图输出 PNG 才用 Pillow。可把示例末尾的 `scripts/terrain.py check` 换为其他脚本及参数，或在已有虚拟环境用 `python3 -m pip install numpy rasterio pillow`，只选用得上的包。可选库对 Python 版本的要求可能更高。

### 按用户的选择补齐环境

先按 [SKILL.md](../SKILL.md#开始前先问用户) 取得用户选择。以下命令把 Python 库装进新建的独立目录，不改动系统 Python。之后用 `"$GEO_ENV/bin/python"` 代替示例中的 `python3`，Windows 上对应 `Scripts\python.exe`。

```sh
GEO_ENV="$(mktemp -d)/env"
python3 -m venv "$GEO_ENV"
"$GEO_ENV/bin/python" -m pip install numpy rasterio pillow 'osmium>=4'
"$GEO_ENV/bin/python" scripts/terrain.py check
```

- **全部补齐**　运行上面整段。缺 FFmpeg 或 ExifTool 时再用系统包管理器安装，macOS 可用 `brew install ffmpeg exiftool`，Debian 或 Ubuntu 可用 `sudo apt install ffmpeg libimage-exiftool-perl`。缺 Lightpanda 时，macOS 可用 `brew install lightpanda-io/browser/lightpanda`，Linux 按[官方安装说明](https://lightpanda.io/docs/open-source/installation)，Windows 走 WSL2。这几项会装到系统里，需要管理员权限时先告诉用户。
- **仅必要**　把安装那行换成用得上的包。大范围山形扫描、地物排列反查和联合解算用 `numpy`，Copernicus、GeoTIFF 和 Sentinel-2 切片用 `numpy rasterio`，PNG 拼图和识图缩略图拼页用 `pillow`，读取 `.osm.pbf` 用 `osmium>=4`，裁剪、提亮和批量识图用 FFmpeg，读取靠脚本加载的网页用 Lightpanda。
- **不补齐**　不运行安装命令，也不用 `uv run --with`，它同样会下载依赖。

[输电塔几何搜索](towers.md)可直接读 Overpass JSON、GeoJSON 或已有线路库。仅从 `.osm.pbf` 提取线路需要 `osmium>=4`，可用 `terrain.py check` 查版本。

## 用 Lightpanda 读网页

[Lightpanda](https://lightpanda.io/) 是无界面浏览器，会运行网页脚本，再把正文输出成 Markdown，不占用用户的浏览器窗口。它默认发送遥测，示例已关闭。

```sh
export LIGHTPANDA_DISABLE_TELEMETRY=true
lightpanda fetch --dump markdown --strip-mode clutter --wait-ms 45000 \
  --wait-script '/\b([A-Z]{2}|[A-Z]\d|\d[A-Z])\d{3,4}\b/.test((document.body||{}).innerText||"")' \
  'https://flights.ctrip.com/schedule/sha.kmg.html'
lightpanda fetch --json --dump markdown --wait-ms 15000 'https://www.flightradar24.com/data/airlines/mu-ces/fleet' > fleet.json
```

网址加引号。`--wait-ms` 是最长等待毫秒数，`--wait-selector` 或 `--wait-script` 可等到指定内容出现。携程时刻表不加这一项，常会停在“正在为您搜索航班信息”。`--dump-selector` 只输出一块。`--json` 另给 `http_status`、`bot_challenge` 和 `error`，用来分辨真没内容还是被拦下。`bot_challenge` 认不全各家的验证页，还要看状态码和正文。

| 2026-12 实测 | 网站 |
|---|---|
| 可读 | 携程航线时刻表和景点点评页、Flightradar24 的机队、单机和航班页、[airplanes.live 指定时刻的飞机位置](aviation.md#飞机身份与航迹) |
| 只能读到一部分 | 携程按日期的票价列表没有航班内容，adsb.lol、adsb.fi 和 ADS-B Exchange 未读到位置 |
| 被拦或空白 | GBIF 网页、JetPhotos、Planespotters 和 PADI 要求安全验证，Tripadvisor 返回空白 |

返回 403、安全验证页或空白时，不伪装身份，不绕过验证，也不关闭证书校验。GBIF 改用[公开接口](environment.md)，其他网站在用户允许后用 Computer Use，否则换来源并注明没查到。空白结果不能当作“没有记录”。

## 方向、距离和视角 · geo.py

输入一律按 **纬度 经度**，北纬东经为正，单位为度、米。方位以真北为 0°，顺时针到东为 90°。先统一坐标系，尤其注意大陆地图的[坐标差异](maps.md)。球面大圆近似，忽略坡度、遮挡和地球椭球率。多位小数方便计算，不代表机位精度。

```sh
python3 scripts/geo.py distance 0 0 0 1
python3 scripts/geo.py project 0 0 90 111195.08
python3 scripts/geo.py circle 31.20 121.34 5000 --steps 120 > candidate-ring.geojson
```

- `distance` 返回直线地表距离和两端分别出发的初始方位。样例约 111195 m，90° / 270°。长距离两端方位差未必正好 180°。
- `project` 输入起点、真方位、距离，返回终点。`circle` 用给定半径画地表圆周，GeoJSON 内为 **经度、纬度**，跨日界线自动分段。导入 [QGIS](https://qgis.org/) 看可行道路与半径交集。沿路里程通常只能约束直线距离的上限。终端重定向 `>` 会覆盖同名文件，请给输出取新名。

### 两种求交问题

```sh
python3 scripts/geo.py intersect 0 -1 90 -1 0 0 --error-deg 0.1
python3 scripts/geo.py align 0 -2 0 -1 -2 0 -1 0 --max-km 250
```

- **已知两点各自指向目标的方位**，用 `intersect`，每组为起点纬度、经度、射出方向。若手里是相机望向地标的方位，直接从地标沿原方位出发会反向。近距离可先反转约 180°，远距离应校验回程方位。
- **只知道照片内两对地标分别重叠**，用 `align`。每组按远物纬经、近物纬经排列，计算从近物背向远物的延长线。方位无需从像素硬猜。交换前后会把交点推到射线背后。山口与近屋、两台分离但重叠的风机都可用。
- 两例均交于 `(0,0)`。默认各起点限 500 km，`--max-km` 可改。`acute_crossing_deg` 是锐交角，接近零时交点对小偏差很敏感。`--error-deg` 给出每条射线在交点附近的横向半宽，第一例约 194 m。两条宽度并非误差半径或置信区间。没有正向交点时可核对前后、镜像、坐标系和误差，无需强行求解。

### 给定候选机位，画面左右能对上吗

```sh
python3 scripts/geo.py view 0 0 0 1 -1 1 1 1 0 --fov 100
python3 scripts/geo.py view 0 0 0 .01 -.005 .02 0 .01 .005 --fov 90 --width 1200
```

相机纬经、镜头真方位，其后每对数是一个地标的纬经。返回各目标距离和 `right_positive_deg`，左负右正。已知**水平**视场角时加 `--fov`，输出水平投影位置 `x_fraction`。样例约为 0.081、0.919、0.5，分别在左、右、中。超出视野为 `null`。高楼挡山、镜头俯仰、鱼眼、全景展开和二次裁切均可能影响结果。未知视场角可只比符号和顺序。

加 `--width` 直接给出 `x_px`，第二例三处地标应在第 300、600、900 像素附近。若有相机和地标的坐标却不知道朝向，可用下面的 `calibrate`。

## camera.py

### 太阳、桥塔或楼顶在第几列，对应哪个真方位

```sh
python3 scripts/camera.py pixel --width 1200 --heading 350 --fov 90 --x 0 600 900
python3 scripts/camera.py pixel --width 1200 --heading 350 --focal35 18 --azimuth 305 350 16.565 170
```

第一例三个横坐标分别约为 305°、350°、16.565°。反查用 `--azimuth`，画外方向标为 `in_horizontal_fov=false`，背后方向的 `x_px` 为 `null`。若量的是太阳，可将结果与 `sun.py at` 的 `azimuth_deg` 对比，或传给 `sun.py times --azimuth` 查可行时段。

坐标从原图左上边缘起，x 向右、y 向下，画面中心在图宽一半处。`--x` 可以在画面外，例如道路的消失点。按近水平、无明显滚转的直线投影近似，角度与像素的关系为 `atan((x − 图宽/2) / 焦距像素)`。已知水平视场角用 `--fov`。只有 EXIF 的 35 mm 等效焦距时可用 `--focal35`，按横幅 36 mm 宽估算。竖拍、非 3:2 画幅、镜像、变形和裁切会改变对应关系。

### 地标有地图坐标，又知道它在照片里的 x

```sh
python3 scripts/camera.py calibrate 0 0 --width 1200 \
  --landmark .01 -.005 300 --landmark .01 .005 900
python3 scripts/camera.py resect --width 1200 --fov 90 \
  --landmark .01 -.005 300 --landmark .02 0 600 --landmark .01 .005 900
python3 scripts/camera.py resect --width 1200 --fov-range 45 110 \
  --landmark .01 -.005 300 --landmark .02 0 600 --landmark .01 .005 900 --landmark .012 .003 750
```

- 每个 `--landmark` 给纬度、经度、像素 x。机位已知时，`calibrate 纬度 经度` 用两处以上地标估计朝向和视场角。第一例应朝向真北，水平视场角约 90°。
- 机位未知时，`resect` 用三处以上地标和已知视场角做后方交会。视场角也未知需要至少四处，可用 `--fov-range` 缩小范围。后两例机位都在 (0, 0) 附近。若只知道两对地标分别重叠，可用 `geo.py align`。还有远山或道路可用时，[pose.py](pose.md) 能一起解，并给出俯仰和海拔。
- 输出 `heading_deg`、`fov_deg`、`focal_px`，附逐点预测值、预测减观测的残差和均方根误差 `rmse_px`、`rmse_deg`。交会以局部圆弧求初值，再用球面方位迭代，适合城市尺度。`position_m_per_px` 是各 x 独立扰动 1 像素标准差时机位的估计均方根位移，未含地图或镜头误差。
- 地标挤在同一侧、与机位近乎共圆或刚好够解时，低误差也可能有多解。`alternatives` 列出找到的近似解，未保证搜尽。用分布较宽、距离不同的地标和留出的核验点更容易区分。

### 已知路面或平台的距离，估计拍摄高度

```sh
python3 scripts/camera.py height --width 1200 --fov 90 --x 600 --y 700 --horizon-y 400 --distance 125
```

`--distance` 是相机垂足到目标的水平距离（米），`--y` 是目标行号，`--horizon-y` 是**同列的水平线**，不能直接拿山脊代替。示例沿光轴纵深 `depth_m` 为 125 米，`camera_above_target_m` 约 62.5 米。目标偏向边缘时，给出真实 x 可修正纵深。只适用于小俯仰、近景和近似水平的镜头。估楼层还需路面与楼底标高差、底商挑高、层高和编号，另可查[同朝向的窗外景观](maps.md)。

## horizon.py

如果还没有具体候选点，[scan.py](scan.md) 接受区域、线、临水栅格或机位表。少量候选可直接用这里的 `match`，两者共用轮廓、朝向、视场与高度参数。

### 从候选点看，哪段山脊会挡住视线

```sh
python3 scripts/horizon.py profile 31.24 121.50 --agl 20 --azimuth 270 300 --step 5 --max-km 5 --step-m 50
python3 scripts/horizon.py profile 35.52 138.74 --elevation 850 --azimuth 140 220 --zoom 10 --min-km 3 --max-km 25 --format csv
```

`--agl` 加在 DEM 高程上，默认 1.7 米。Copernicus 等地表模型含树冠和楼顶，林间道路的实际高度可能低于模型，可用负值，如 `--agl -8`。`--elevation` 直接指定相机海拔（米）。`--azimuth 350 10` 可跨真北。每条射线给最大仰角 `elevation_deg`、对应地表距离 `distance_m`、地形海拔 `terrain_m` 和山脊经纬度。上海样例返回 7 行，第二例为富士山北侧的计算视点。按等效地球半径 `R/(1−k)` 计曲率与折射，`--refraction` 默认 1/7，设 0 可只算曲率。

### 手选峰谷点，比较候选机位、朝向和视场角

```sh
python3 scripts/horizon.py match --candidate 35.52 138.74 --candidate 35.52 138.76 \
  --width 1200 --heading 170 190 1 --fov 40 60 1 --zoom 10 --elevation 850 --min-km 3 --max-km 25 \
  --point 0 468 --point 132 459 --point 255 445 --point 373 423 --point 487 384 --point 600 334 \
  --point 713 322 --point 827 381 --point 945 413 --point 1068 437 --point 1200 446 --svg ridge.svg
```

这里用第一处视点的 DEM 模拟 11 个点并取整，便于核对程序能否找回 180° 朝向和 50° 视场角。真实照片可用至少三个不同列的 `--point X Y`，或代之以 `--points ridge.csv`（两列 x,y，可有表头，`-` 读标准输入）。保留原图宽度，跳过楼、树、云和太阳挡住的列。多取分散的峰谷，平直短段常有大量近似解。

- `--heading` 和 `--fov` 可各给单值、起止值（每度）或“起点 终点 步长”，如 `--heading 350 10 --fov 40 70 2`。每个 `--candidate` 给一处纬经。多高度可写 `--agl 2 10 20` 或 `--agl 2 --agl 10 --agl 20`，绝对海拔 `--elevation` 同理。`--min-km` 可略过近处地形，只检查远山。
- `ranking` 按各机位、高度组合的最小纵向 `rmse_px` 排序，`best_points` 给首名逐点预测和残差。`--format csv` 只输出排名。`--svg` 把蓝色地形线和橙色观察点画在新文件中，纵轴单独放大，不含原图。只有观察点覆盖的区段参与评分。
- `warnings` 会指出候选过于集中、地形过粗和距离间隔过大等情况。它们说明这次比较还不能排除什么，不代表结果错误。
- 按视场角决定透视比例，另拟合水平线的上下平移和小幅倾斜（`--max-tilt` 默认 3°，0 可固定水平）。任意列的估计水平行号为 `horizon_y + horizon_slope × (x − 图宽/2)`，可交给 `camera.py height`。相似山脊、焦距和高度可能相互补偿，像素误差不能直接换算成定位精度或楼层。

### 高对比剪影，想少选一些点

```sh
python3 scripts/prepare.py photo.jpg sky.png
python3 scripts/horizon.py extract sky.png --columns 0 900 --band 300 500 --stride 20 --contrast 20 > ridge.csv
```

`extract` 离线读取非交错 8 位灰度或 RGB PNG。示例只取原图左侧 900 列、第 300 到 499 行，每隔 20 列取一次上下亮度差最大的边界，弱于阈值就跳过。天空较暗时可加 `--dark-sky`。输出默认是 CSV，`--format json` 还含图宽和图高。窗框、云边或路灯也会入选，可目视删去误点。

**数据与缓存**　`profile` 和 `match` 默认从 [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) 取免密钥的 Terrarium 瓦片，请求会暴露瓦片范围，照片和点列留在本机。默认缓存在用户缓存目录的 `geolocate-photos/terrarium` 下，`--cache` 可指定目录，`--offline` 只读缓存。对外发布地形数据时按来源页核对署名。默认 `--zoom 11`、`--step 0.25` 度、`--step-m 80` 米。遮挡点落在距离边界时可改变采样范围。加密采样或提高缩放级别无法补出源数据缺失的山尖、楼顶、树冠和水面。

换一套高程可用 `--dem cop90`、`--dem cop30` 或 `--dem local.tif`。数据覆盖、下载量和 [terrain.py 单点查询](scan.md#terrainpy) 见扫描工具页。匹配输出里的 `ray_deg`、`distance_m`、`terrain_m` 来自最接近该列的一条采样射线，邻近射线可能被不同山体挡住。

## 日照、暮光与反推 · sun.py

采用 [NOAA 太阳位置公式](https://gml.noaa.gov/grad/solcalc/calcdetails.html)近似，返回太阳中心几何高度和真方位。输入明确的当地钟表时间带 UTC 偏移，或以 `Z` 表示 UTC。夏令时按拍摄日核对。按日计算时假设全天偏移不变，切换当天宜分时检查。

```sh
python3 scripts/sun.py at 31.23 121.47 2026-06-21T11:55+08:00
python3 scripts/sun.py events 31.23 121.47 2026-06-21 --utc-offset +08:00
python3 scripts/sun.py times 40 -105 2026-03-21 --utc-offset=-07:00 --ratio 1.2
python3 scripts/sun.py latitudes -105 2026-03-21T12:00:00-07:00 --ratio 1.2 --shadow-azimuth 0
```

| 已知或想验证 | 适合的选项、读数与局限 |
|---|---|
| 某时某地的太阳 | `at` 返回 `altitude_deg` 和 `azimuth_deg`。地平线上方时还给水平地面上竖杆的影长比和影向。位于地平线下或天顶等特殊情况会有空值。 |
| 当地日出、日落、天色 | `events` 以太阳中心高度 −0.833° 和 −6° 估算日出落和民用晨昏界线，按分钟检测过零再细分。第一处样例日落约 19:01，民用暮光结束约 19:29。高纬无过界可返回空列表，短暂擦过阈值可能漏检。山脊、折射、海拔、云层和曝光均会改变可见时间。[定义与限制](https://gml.noaa.gov/grad/solcalc/calcdetails.html) |
| 估计拍摄时刻 | `times` 在当地一天内搜索，`--step-min` 默认 1 分钟。可给 `--ratio`（地面影长 / 物高）或 `--altitude`（几何高度角，允许负值），再加 `--shadow-azimuth`（杆底指向影尖）或 `--azimuth`（太阳方向）。也可只给方向。负时区用等号。 |
| 估计纬度 | `latitudes` 固定经度和带偏移时刻。`--south 20 --north 50 --step-deg 0.05` 可缩小范围。若经度或时间存疑，可分别更换假设并保留多组区间。 |
| 如何解读区间 | `--tol-alt` 默认 1°，`--tol-az` 默认 5°。`first` 与 `last` 为通过容差的网格端点，`best_sample` 是其中最贴近输入的样点。示例影长比 1.2 对应约 39.8°，在同一天有早晚两解。另一个示例固定正午 12 点、经度与影向，得到约 49.7–51.6° 的纬度带。采样过疏或容差过小会漏解。 |

用影子前可检查是否同一平面、竖直物体、投影端点完整。高度角为 `atan2(物高, 影长)`。直接把竖杆像素和倒向画面深处的影子像素相除会混入透视。投影受影响时，换用影向、晨昏范围或建筑明暗面。[SunCalc](https://www.suncalc.org/) 可在地图上拖动日期和时刻，比太阳方向线与街道、海岸的夹角。

## 原图元数据 · exif.py

需要试跑图片命令又没有原图时，可用 FFmpeg 在空闲文件名下创建一张 1200×800 的黑白剪影。它有一条位于第 400 行的边界，不含真实拍摄数据，也可试跑上面的 `extract` 示例。

```sh
ffmpeg -loglevel error -n -f lavfi -i 'color=white:s=1200x800,drawbox=x=0:y=400:w=iw:h=400:color=black:t=fill' -frames:v 1 photo.jpg
```

```sh
python3 scripts/exif.py photo.jpg
python3 scripts/exif.py --builtin photo.jpg
```

优先调用本机 [ExifTool](https://exiftool.org/)，没有或失败时回退到标准库。内置模式支持 32 MiB 以内 JPEG、经典 TIFF、PNG eXIf、WebP EXIF 的常用字段，不解读完整 XMP、厂商数据或 HEIC。Windows 也可用文件属性的“详细信息”做快速核查。

- `backend` 标明解析器，`fields` 可见拍摄时间、时区、软件、方向、焦距和 GPS 等实际存在的字段。`coordinates` 为带符号纬经，警告见 `warnings`，输出可能敏感。`Orientation` 是像素显示方向，`GPSImgDirection` 才可能是镜头方向，参考标志 M 为磁北、T 为真北。
- `DateTimeOriginal` 可能缺时区。GPS 日期时间通常以 UTC 记录，与设备时间、上传时间分别看。地图基准、定位误差和 0,0 占位也要留意。
- EXIF 可被复制、删除或伪造。坐标与气候、水系、建筑、山形冲突时，保留矛盾并另查，不能用“附近可能有绿洲”消解冲突。空字段也不说明照片造假。

## 局部与镜像 · prepare.py

```sh
python3 scripts/prepare.py photo.jpg sign.png --crop 210 60 350 150 --gamma 1.4 --scale 3
python3 scripts/prepare.py photo.jpg mirror.png --hflip --brightness 0.06 --contrast 1.1
python3 scripts/prepare.py clip.mp4 frame.png --time 12.5
```

依赖 PATH 中的 [FFmpeg](https://ffmpeg.org/download.html)，只读取本地文件。`--time` 单位为秒，裁剪以解码后画面左上为原点，依次给 X、Y、宽、高。顺序为裁剪、水平翻转、调光、插值放大。裁剪越界、同名输出或缺依赖会报错。

副本移除常见 EXIF 和文本块，但画面本身仍可能暴露隐私。保留原件，按有无周边地形、不同裁框与镜像分别试搜。插值、提亮和透视矫正无法恢复原本缺失的文字。用原件判断朝向和相对位置。

## 查地图组合与机场方向

```sh
python3 scripts/overpass.py --template rail-motorway --bbox 31.15 121.25 31.25 121.35 --dry-run
python3 scripts/runway.py number 02R --declination -5
python3 scripts/runway.py heading 165 --error 20
```

- 照片里像是高铁桥跨高速时，[overpass.py](overpass.md) 可按南、西、北、东边界展开查询。`--dry-run` 只打印查询，不联网。去掉它可请求地图数据并导出候选交点，也可用 `--input` 读取已保存的 Overpass JSON。请求失败不能据此排除地点。
- 跑道编号或磁航向可交给 [runway.py](aviation.md)。样例中 02R 在给定磁差下的名义真航向约 15°，另一例的磁航向 165° ±20° 对应编号 14–19。只用于照片判读，机场编号有取整和变更。
