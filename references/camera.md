# 由地标算机位和朝向

坐标按 **纬度、经度**，真北为 0°，顺时针为正。大陆地图先[统一坐标系](maps.md#坐标系)。像素从原图左上角起算。这些计算都按不裁切、无明显畸变的针孔相机，球面近似，不考虑遮挡，多位小数不代表精度。

## 距离、方位与圆 · geo.py

```sh
python3 scripts/geo.py distance 0 0 0 1
python3 scripts/geo.py project 0 0 90 111195.08
python3 scripts/geo.py circle 31.20 121.34 5000 --steps 120 > candidate-ring.geojson
```

`distance` 给距离和两端方位，`project` 从起点沿方位前推，`circle` 画等距圆，可导入 [QGIS](https://qgis.org/) 与道路求交。沿路里程只是直线距离的上限。

### 两种求交

```sh
python3 scripts/geo.py intersect 0 -1 90 -1 0 0 --error-deg 0.1
python3 scripts/geo.py align 0 -2 0 -1 -2 0 -1 0 --max-km 250
```

- **`intersect`**　已知两点各自射出的方位。手里若是相机望向地标的方位，要先反转约 180°，远距离时校验回程方位。
- **`align`**　只知道两对地标在照片里各自前后重叠，如山口与近屋、两台重叠的风机。每组先写远物，再写近物，算近处的延长线交点，不用猜方位。前后写反会跑到背后去。

两例都交于 (0, 0)，每条射线默认限 500 公里。`acute_crossing_deg` 接近零时，交点对小偏差很敏感。`--error-deg` 给每条射线在交点处的横向半宽，不是误差半径。没有正向交点时，核对前后次序、镜像和坐标系，不要硬求。

### 给定机位，画面左右能对上吗

```sh
python3 scripts/geo.py view 0 0 0 1 -1 1 1 1 0 --fov 100
python3 scripts/geo.py view 0 0 0 .01 -.005 .02 0 .01 .005 --fov 90 --width 1200
```

依次是机位、朝向，再每两个数一个地标。`right_positive_deg` 左负右正，加水平视场角给 `x_fraction`，加图宽给 `x_px`，第二例应在 300、600、900 附近。视场角未知时只比次序。

## 像素、朝向与视场角 · camera.py

```sh
python3 scripts/camera.py pixel --width 1200 --heading 350 --fov 90 --x 0 600 900
python3 scripts/camera.py pixel --width 1200 --heading 350 --focal35 18 --azimuth 305 350 16.565 170
```

`pixel` 在横坐标和真方位之间互查，第一例约为 305°、350°、16.565°。量的是太阳时，可与 [sun.py](environment.md#日照暮光与反推--sunpy) 对照。`--x` 可在画面外，如道路的消失点。换算式为 `atan((x − 图宽/2) / 焦距像素)`。`--focal35` 按横幅 36 mm 估算，竖拍、非 3:2 画幅和裁切会改变它。背后方向的 `x_px` 为 `null`。

```sh
python3 scripts/camera.py calibrate 0 0 --width 1200 \
  --landmark .01 -.005 300 --landmark .01 .005 900
python3 scripts/camera.py resect --width 1200 --fov 90 \
  --landmark .01 -.005 300 --landmark .02 0 600 --landmark .01 .005 900
python3 scripts/camera.py resect --width 1200 --fov-range 45 110 \
  --landmark .01 -.005 300 --landmark .02 0 600 --landmark .01 .005 900 --landmark .012 .003 750
```

- **`calibrate`**　机位已知，用两处以上地标（纬度、经度、像素 x）求朝向和视场角。
- **`resect`**　机位未知，视场角已知时要三处以上，未知时要四处以上。机位都应在 (0, 0) 附近。
- **输出**　`heading_deg`、`fov_deg`、`focal_px`、逐点残差（预测减观测）、`rmse_px` 和 `rmse_deg`。`position_m_per_px` 是读数各差 1 像素时机位的移动量，不含地图和镜头误差。
- **多解**　地标挤在一侧、与机位近乎共圆或刚好够解时，误差小也靠不住，`alternatives` 列出找到的其他解，未必搜全。用分布宽、远近不同的地标，并留几处不参与计算。

### 没有焦距信息，由墙线求视场角

楼房照片里常能找到两组互相垂直的水平线，如山墙的檐口和正面的檐口。每组至少量两条，高低分开，越长越好，端点写原图像素。

```sh
python3 scripts/camera.py vanish --width 1200 --height 800 \
  --a 618 269 755 252 --a 618 415 755 412 --a 316 309 396 301 --a 316 416 396 415 \
  --b 1023 351 1173 240 --b 1023 403 1173 404
```

`fov_deg` 是水平视场角，`fov_error_deg_per_px` 是每个端点差 1 像素时它大约变多少。`offset_deg` 是两组墙各自的走向相对镜头中心偏多少度，右正左负，在地图上量出这面墙的真方位再减去它，就是镜头朝向。`horizon_y_at_center` 是画面中间的水平线行号。只适用于没裁切过的照片。

### 由已知距离估拍摄高度

```sh
python3 scripts/camera.py height --width 1200 --fov 90 --x 600 --y 700 --horizon-y 400 --distance 125
```

`--distance` 是到目标的水平距离，`--horizon-y` 是**同列的水平线**，不能拿山脊代替。示例的 `camera_above_target_m` 约 62.5 米。只适合小俯仰和近景。估楼层还要扣除路面与楼底高差、底商挑高、层高和跳号，可再对照[同朝向的窗景](search.md#找到地图上缺失的实拍)。

## 远近景联合解算 · pose.py

已经大致知道在哪一带，想收到十米级时，把几类观测放在一起解。远山定朝向、俯仰和视场角，近处有坐标的地物和道路定位置，单看任何一类，焦距、距离和高度都可能互相补偿。它同时求机位、海拔、朝向、俯仰、滚转和视场角，需要 NumPy，只读观测文件。

下例全为模拟，真值为 35.5215, 138.7440，朝向 181°，视场角 48°。

```sh
cat > view.json <<'JSON'
{"width": 1200, "height": 800,
 "camera": {"starts": [[35.522, 138.7435]], "search_m": 150},
 "points": [
  {"name": "塔基", "lat": 35.518739, "lon": 138.744477, "height_m": 0, "x": 384, "y": 517},
  {"name": "塔顶", "lat": 35.518739, "lon": 138.744477, "height_m": 30, "x": 387, "y": 385},
  {"name": "屋角", "lat": 35.519911, "lon": 138.743621, "height_m": 6, "x": 837, "y": 465},
  {"name": "桥头", "lat": 35.517744, "lon": 138.743515, "height_m": 0, "x": 717, "y": 516}],
 "lines": [{"name": "道路",
  "path": [[35.520993, 138.744227], [35.52052, 138.744169], [35.519801, 138.743781], [35.518577, 138.743367], [35.516824, 138.7439]],
  "pixels": [[78, 530], [470, 523], [703, 510], [771, 512], [808, 513], [730, 516], [657, 514], [602, 509]]}],
 "ridges": [{"name": "远山", "min_km": 3, "max_km": 25,
  "pixels": [[0, 435], [120, 426], [240, 413], [360, 392], [480, 354], [600, 301], [720, 289], [840, 351], [960, 380], [1080, 402], [1200, 416]]}]}
JSON
python3 scripts/pose.py view.json
```

| 部分 | 必填 | 可选 |
|---|---|---|
| 整体 | `width`、`height`、`camera` | `cx`、`cy` 主点，默认画面中心，照片裁过又知道原中心时填 |
| `camera` | `starts`，一个或多个起点 | `search_m` 起步范围，默认 200 米。`heading`、`fov` 初值，只有山脊时必填。`agl_m` 与 `agl_error_m` 离地高和误差，默认 1.6 ± 3 米，山路上可能为负。`elevation_m` 直接给海拔。`path` 与 `path_error_m` 表示人在某条路上 |
| `points` | `lat`、`lon`、`x`、`y` | `elevation_m` 底部海拔，不填则查地形。`height_m` 离底部的高度 |
| `lines` | `path`、`pixels` | 路边、田埂、岸线。`path` 可加第三项海拔，`height_m` 整体抬高 |
| `ridges` | `pixels` | `min_km`、`max_km`，默认 0.2–40。前后几层山分开写 |

- 线和山脊的 `pixels` 可写成 `x,y` 两列 CSV 的文件名，相对观测文件所在目录。线上的像素点不必与节点对应。
- 每项可加 `pixel_error`、`z_error_m`，点和线还可加 `map_error_m`，填得越小影响越大。全局默认用 `--pixel-error 2`、`--dem-error-m 5`、`--map-error-m 2` 改，有高清影像和 1 米地形时偏松。
- `"use": false` 的项不参与拟合，只算误差，适合留作检验。拼错的字段会报错。高程选项同 [terrain.py](ridges.md#高程来源--terrainpy)。

**看结果**　`stability` 逐组去掉后重解，看机位移动多少，比只含量测误差的 `uncertainty` 更接近真实把握，`--fast` 可跳过。`uncertainty` 是一倍标准差，不是上限，模拟里约三次有一次真机位落在外面。底图整体偏了几米也不算在内。`groups` 里 `rmse_px` 明显超出 `expected_px` 的，先查认错、坐标偏移和距离范围。`alternatives` 的 `score_gap` 小，表示现有观测分不开。`starts` 比较各起点的最好得分，起点不限制最终位置。`warnings` 汇总可疑之处。

相似的弯道和成排的房屋能给出同样自洽的错误答案。把几个候选弯道各写一份观测文件比较，比只解一处可靠。
