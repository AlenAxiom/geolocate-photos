# 用几栋楼的位置找小区

普通住宅区到处都像，识图往往只搜到相似的楼。但哪栋往前伸、两排隔多远、中间有没有空地，每个院子不大一样。`layout.py` 把照片换算成俯视位置，再到建筑轮廓数据里找同样的摆法，直接给出机位和朝向。照片留在本机。

需要 NumPy，取数据另需 PyArrow，拼图另需 Pillow，见[环境](setup.md#补齐环境)。全国太大，先用[天气](environment.md#批量查天气--weatherpy)、字牌或 IP 属地缩到几座到几十座城镇。

## 一、量楼角 · plan

同一小区的楼层高大多相同，所以同样几层在画面里越矮，楼就越远。在每栋楼靠院子一侧的近角，量**同样几层**的上沿和下沿。

```sh
printf '%s\n' 'name,x,top,bottom,side' 'L1,210,800,1010,left' 'L2,520,830,955,left' \
  'R1,1160,875,1025,right' 'R2,900,865,970,right' 'R3,770,862,944,right' > marks.csv
python3 scripts/layout.py plan marks.csv --width 1440 --fov 52 --size 8.4 -o plan.csv
```

| 项目 | 说明 |
|---|---|
| `side` | `left` 是画面左边、楼体继续向左延伸的楼，量它的右侧近角。`right` 相反。山墙朝镜头、楼身伸向远处时用 `left-end`、`right-end`，量的角不变。看不出两端的塔楼用 `center`，量中轴 |
| `--size` | 量的那几层实际多高，住宅每层约 2.8–3 米。上例是三层。每栋量得不一样时改用 `size` 列 |
| `--fov` | 水平视场角。手机主摄横拍约 65–70°，竖拍约 50°。裁剪过的图要改小。没有焦距信息时可[由墙线求](camera.md#没有焦距信息由墙线求视场角)。没把握也能搜，见下面的 `--stretch` |

近处那栋的两个角都看得见就各写一行，楼宽或楼长也会参与比较。同一栋仍只算一栋，能对上的至少要有三栋不同的楼。

至少量三栋，最好六栋以上，要有左有右，挑错位和间距有特点的。结果 `plan.csv` 以相机为原点，`x` 向右，`y` 向前，单位米，可以手改。必须空旷的地方加一行，`side` 写 `open`，`radius` 写半径，如 `yard,0,50,open,12`。

## 二、取建筑数据 · fetch

```sh
printf '%s\n' 'name,lat,lon' '大同,40.08,113.30' '张家口,40.81,114.88' > places.csv
python3 scripts/layout.py fetch --places places.csv --km 6 --dry-run
python3 scripts/layout.py fetch --places places.csv --km 6 -o buildings.npz
```

数据来自 [GlobalBuildingAtlas](https://github.com/zhu-xlab/GlobalBuildingAtlas) 在 [Source Cooperative](https://source.coop/tge-labs/globalbuildingatlas-lod1) 的分块版本，只取需要的部分，一座城市几 MB，取过的存在本机。`--dry-run` 先看大小，`--bbox` 可直接给范围。**许可含 CC BY-NC 4.0，不得商用**，分享结果时注明来源。

`search` 也读 GeoJSON，可用 [overpass.py](overpass.md) 取 OSM 建筑，和上面的数据一起给。中国小城的 OSM 建筑常常没画。

```sh
python3 scripts/overpass.py --query '[out:json][timeout:60];way["building"]({{bbox}});out geom;' \
  --bbox 40.07 113.28 40.09 113.31 -o osm-buildings.geojson
```

## 三、搜索 · search

```sh
python3 scripts/layout.py search plan.csv --buildings buildings.npz --places places.csv \
  --height 9 22 --window -o found.json
```

- **`--height`**　照片里数得出层数就给，留宽一些。五层约 14 米，写 9–22。这是最管用的条件，成排平房会凑出大量假匹配。数据里的高度是估计值。
- **`--length`**　能看到一栋楼的两头，就能估出楼长，给个宽松范围，如 `--length 70 170`。
- **`--heading`**　镜头真方位的范围，从前一个数顺时针到后一个数，如 `300 60`。同一个院子从另一头看常常也对得上，要靠它区分。太阳在画面右侧时，朝向在“太阳方位 − 180°”到“太阳方位”之间，左侧相反，方位用 [sun.py](environment.md#日照暮光与反推--sunpy) 查。
- **`--window`**　从楼里拍的，机位旁必须有楼。高处俯拍再加 `--camera-height`，低于镜头的房子就不算遮挡。
- **`--skew`**　朝镜头那一面最多偏多少度，默认 35。画面正对楼角时改 45。
- **`--stretch`**　前后距离的倍数，默认试 0.85、1、1.18，用来容纳焦距误差。完全不知道焦距就再加 0.7 和 1.4。
- **`--missing`**　容许几栋楼在数据里没有，默认 1。
- **`--parallel`**　默认各楼大致平行，朝向各异的小区调大。

分数越低越像。`off_m` 是每栋楼差几米，`blocked` 是有几栋楼的视线被别的楼挡住，`heading` 是真方位。

## 四、看图挑选 · sheet

```sh
python3 scripts/layout.py sheet found.json --buildings buildings.npz --top 12 -o sheet.png
python3 scripts/layout.py kml found.json -o found.kml
```

每格上方就是镜头朝向，和照片左右一致，红三角是机位，黄点是对上的楼角。加 `--template` 铺上[获准使用的影像](maps.md#拼图与量点--maptilespy)最好认，不加只画轮廓。也可用 KML 在 Google Earth 里逐个看。

看搜索没用到的东西：镜头前是空地还是楼、亭子、球场、花坛、道路弯向哪边、屋顶颜色。影像可能比照片旧，对不上绿地或铺装时，用 [imagery.py series](maps.md#某块地哪年变了样) 查它有没有改造过。

## 有多可靠

用真实建筑数据抽了 90 处院落，加上量测误差，在 22 座小城里搜，给了楼高范围，平均每处 5.4 栋楼：

| 情形 | 正确院落排第 1 | 前 12 | 前 60 |
|---|---:|---:|---:|
| 各楼都在数据里 | 37% | 61% | 71% |
| 数据漏了其中一栋（40 处） | 3% | 10% | 35% |
| 不限楼高（24 处） | 21% | 42% | 54% |

模拟照片和搜索用的是同一份轮廓，真实照片会更难。两张带坐标的公开照片，量角时没看地图：

| 照片 | 搜索范围 | 正确机位 |
|---|---|---|
| 舒兰，平视，一排约 116 米长的楼 | 15 座城，10 万栋 | 给楼长和朝向后第 5，差约 9 米。拼图里只有它镜头前是空地 |
| 同上，不给楼长 | 同上 | 第 19 |
| 淮南，八楼俯拍，只量到五栋 | 12 座城，16 万栋 | 第 444，差约 18 米，等于没找到 |
| 同上，只搜本市并限定朝向 | 1 座城 | 第 67 |

第二张失败，是因为一栋楼在数据里形状不对，其余轮廓也差 2–7 米，剩下几栋的摆法到处都有。所以**名次只用来安排先看哪个**，正确答案可能排在后面，也可能因为漏画根本不在名单里。整齐划一的行列式小区最难分，错位、空地和不等长的楼最有用。前几页都不像时，去掉最没把握的一栋，多量两栋，或换一个数据源再搜。

认出院落后仍要找同一座亭子、同一面墙的实拍来核实。小区名用坐标在地图上查，再搜“小区名 + 社区”的新闻和房产照片。机位要更准，用 [pose.py](camera.md#远近景联合解算--posepy)。
