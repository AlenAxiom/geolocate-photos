# 本地量测与图片处理

在技能根目录运行，或将 `scripts/` 换成绝对路径。Python 3.9+，无第三方 Python 包。各命令和子命令可加 `--help`。下列位置是计算样例。命令默认输出 JSON，`prepare.py` 只写新 PNG。地图数据见 [Overpass](overpass.md)，飞机见[航空工具](aviation.md)。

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
```

相机纬经、镜头真方位，其后每对数是一个地标的纬经。返回各目标距离和 `right_positive_deg`，左负右正。已知**水平**视场角时加 `--fov`，输出水平投影位置 `x_fraction`。样例约为 0.081、0.919、0.5，分别在左、右、中。超出视野为 `null`。高楼挡山、镜头俯仰、鱼眼、全景展开和二次裁切均可能影响结果。未知视场角可只比符号和顺序。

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
| 当地日出、日落、天色 | `events` 以太阳中心高度 −0.833° 和 −6° 估算日出落和民用晨昏界线，按分钟检测过零再细分。第一处样例日落约 19:01，民用暮光结束约 19:29。高纬无过界可返回空列表，短暂擦过阈值可能漏检。山脊、折射、海拔、云层和曝光均会改变可见时间。[定义与限制](https://aa.usno.navy.mil/faq/RST_defs) |
| 估计拍摄时刻 | `times` 在当地一天内搜索，`--step-min` 默认 1 分钟。可给 `--ratio`（地面影长 / 物高）或 `--altitude`（几何高度角，允许负值），再加 `--shadow-azimuth`（杆底指向影尖）或 `--azimuth`（太阳方向）。也可只给方向。负时区用等号。 |
| 估计纬度 | `latitudes` 固定经度和带偏移时刻。`--south 20 --north 50 --step-deg 0.05` 可缩小范围。若经度或时间存疑，可分别更换假设并保留多组区间。 |
| 如何解读区间 | `--tol-alt` 默认 1°，`--tol-az` 默认 5°。`first` 与 `last` 为通过容差的网格端点，`best_sample` 是其中最贴近输入的样点。示例影长比 1.2 对应约 39.8°，在同一天有早晚两解。另一个示例固定正午 12 点、经度与影向，得到约 49.7–51.6° 的纬度带。采样过疏或容差过小会漏解。 |

用影子前可检查是否同一平面、竖直物体、投影端点完整。高度角为 `atan2(物高, 影长)`。直接把竖杆像素和倒向画面深处的影子像素相除会混入透视。投影受影响时，换用影向、晨昏范围或建筑明暗面。[SunCalc](https://www.suncalc.org/) 可在地图上拖动日期和时刻，比太阳方向线与街道、海岸的夹角。

## 原图元数据 · exif.py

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
