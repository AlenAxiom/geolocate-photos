# 一排输电塔能对应哪些线路和机位

不成排的风机、烟囱、水塔用 [landmarks.py](landmarks.md)。能量出同一排至少三座塔的横坐标时，`towers.py` 会沿每条 OSM 电力线截取相邻节点，按两个方向分别拟合机位。输入是数字和地图数据，默认离线。两座塔不足以定出平面机位和朝向。**只有三列横坐标时，零残差很常见**，即使知道焦距，也可能有成千上万段并列。

## 可离线试算的四座塔

以下是海上虚构的折线和模拟读数，负编号仅用于演示。命令相对技能目录运行。`>` 会覆盖同名文件，脚本自身的 `-o` 只写新文件。

```sh
printf '%s\n' '{"type":"Feature","id":-701,"properties":{"power":"line"},"geometry":{"type":"LineString","coordinates":[[-0.006,0.014],[-0.002,0.017],[0.003,0.016],[0.008,0.013]]}}' > demo.geojson

python3 scripts/towers.py demo.geojson --width 2048 --cx 968 \
  --x 410.857 815.059 1211.75 1768 --height-px 25.888 21.319 22.652 27.879 \
  --focal-px 1100 1500 100 --max-rmse-px 0.05
```

首解在纬经度 (0, 0) 附近，朝向真北，焦距 1300 像素，拟合的共用塔高约 31 米。这组模拟读数把四座塔的像高都算了进去。仅保留前三列横坐标时，同一份数据里两段都能拟合，每段有 6 个解，可在地图上看机位如何分开。

```sh
python3 scripts/powerlines.py demo.geojson -o demo.db
python3 scripts/towers.py demo.db --width 2048 --cx 968 --x 410.857 815.059 1211.75 \
  --focal-px 1100 1500 200 --all-poses --format kml -o demo.kml
```

## 手头有区域包或小范围查询结果

- **区域包**　[Geofabrik 下载站](https://download.geofabrik.de/)可选 `.osm.pbf`。[中国页面](https://download.geofabrik.de/asia/china.html)有分区链接，许多省份为几十 MB，全国约 1.6 GB，随更新而变。[列支敦士登](https://download.geofabrik.de/europe/liechtenstein.html)约 3.4 MB，适合试读。仅提取 PBF 需要 [pyosmium](https://docs.osmcode.org/pyosmium/latest/)，可在虚拟环境安装 `python3 -m pip install 'osmium>=4'`。下载好的文件可直接给出实际路径。
- **重复搜索**　`powerlines.py` 将 [power=line](https://wiki.openstreetmap.org/wiki/Tag:power=line) 和 `power=minor_line` 的节点序列及部分标签保存到 SQLite。PBF 默认扫描两遍，只为引用到的节点留坐标。`--fast-pbf` 用额外的 ID 位图换速度，峰值内存可能多约 2 GiB。一次全国包快速提取得到约 146 MiB 的库，峰值常驻内存约 2.7 GiB。换包时可另取文件名。
- **本地 JSON**　`towers.py` 和 `powerlines.py` 都可直接读 [overpass.py](overpass.md) 的原始 OSM JSON 或 GeoJSON，单文件上限 128 MiB。查询需要 `out geom` 的折线，或 way 引用和对应的 node 坐标。仅有塔点或 `out center` 缺少连线几何。GeoJSON 支持 LineString、MultiLineString，属性含 `power` 和 `osm_id`（如 `way/编号`），也可用要素数值 `id`。坐标为 WGS84 的 [经度, 纬度]。
- **署名**　地图与导出数据保留 [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright) 和 [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) 说明。公开分发衍生数据库时留意相同许可和提供数据的要求。导出文件也含候选机位，分享前留意隐私。

```sh
python3 scripts/powerlines.py liechtenstein-latest.osm.pbf -o lines.db
python3 scripts/overpass.py --query '[out:json][timeout:25];way["power"~"^(line|minor_line)$"]({{bbox}});out geom;' \
  --bbox 47.09 9.48 47.16 9.57 --format osm --dry-run
```

两条命令对应不同数据来源。`--dry-run` 只展开查询，换成 `-o lines.json` 才会把查询范围发送给 Overpass。公共实例繁忙或连接失败时，离线库仍可用。

## 从画面读数和约束

| 已知的量 | 参数和含义 |
|---|---|
| 横坐标、主点 | `--x` 从左边缘向右，互不重复。`--width` 给对应图宽，`--cx` 默认图宽的一半。可用原图坐标，也可全用裁后坐标。假设裁掉左侧 L 像素又缩放 s 倍，主点变为 `(原主点 − L) × s`，可在图外。焦距像素和像高也乘 s。 |
| 镜头 | `--focal-px 1300` 固定，`--focal-px 1100 1500 25` 给起止和步长，省略步长分 20 份。也可选 `--fov 65` 或 `--fov 40 80 2`，两值时每度一档。两者都省略时试 20° 至 100°，步长 5°。`--fov` 和输出 `fov_deg` 按居中图宽换算，`f = width / (2 tan(FOV/2))`。偏心裁切宜用焦距像素，`frame_fov_deg` 给当前左右边缘的实际夹角。 |
| 朝向 | `--heading 350 10` 限制反算光轴的真方位，真北起顺时针，可跨北。省略时不限。这是拟合后的范围筛选，不能强行锁定朝向再重拟合。 |
| 塔的像高 | `--height-px` 给每座塔从基部到同一结构位置的可比像高，默认每个解拟合一个共用实际高度。`--height-m 31` 固定共用米数，也可逐塔给米数。参数顺序与输入 `--x` 一一对应，程序整体按 x 由小到大排序。遮挡、塔型不同和测量端点不一致会破坏等高假设。 |
| 漏看一座 | `--allow-skip` 还比较多一个节点的窗口，尝试略过任一内部节点。`skipped` 标出假设漏看的塔。默认只比连续节点。两种都不跨 way、坐标缺口或独立线段，也不尝试折返后打乱左右次序的排列。 |
| 塔位和线路 | `--bbox 南 西 北 东` 限制窗口内所有节点，包括漏看的节点，机位可在框外。`--span-m 150 650` 限制每一档的地表距离，`--max-turn 25` 限制相邻档的绝对转角。`--voltage 220000`（伏）、`--circuits 2` 精确匹配分号分开的值。默认保留缺少这些标签的线路，显式指定才要求相应字段匹配。 |

## 候选和误差怎么看

- **覆盖和并列**　默认 JSON。`counts.segments` 统计通过线路条件的窗口及漏看假设，`trials` 还乘两个方向和焦距样本数。`candidates` 统计有解的窗口，`poses` 统计全部通过的机位解。`best_ties` 为首位并列段数。`--top 10` 只控制展示，不改变计数。`--progress` 在标准错误打印进度。NumPy 可按批加速，`--engine python` 只用标准库搜索。
- **哪座对应哪列**　`way_id`、`part` 和 `nodes` 标识原线与连续段。`index` 从该段的 0 起算，`node_id` 和节点 `power` 可能为空。`spans_m`、`span_bearings_deg`、`turns_deg` 按地图记录顺序，直行约 0°，右转为正。`direction=1` 表示画面从左到右与记录同序，`-1` 为反序。`observations` 里 `node_index` 对应 `nodes[].index`，另给每塔真方位、地表距离、光轴纵深、预测值和预测减观测的残差。
- **几何排序**　工具在局部东、北坐标里按每个焦距估计朝向和机位，按 `x = cx + f × 横向距离 / 纵深`、`像高 = f × 实高 / 纵深` 重投影。`rmse_px` 对所有横坐标和已提供的像高分量等权求均方根，另列 `x_rmse_px`、`height_rmse_px`。`--max-rmse-px` 默认 4。每段按最佳值排序，保留六位小数后同分共用 `rank`，同分按输入顺序展示。`--format geojson` 或 `--format kml` 将塔段画成线、各机位画成点，用本次输出内的 `candidate_id` 配对。
- **焦距和距离互相补偿**　`best` 为首解，`pose_count`、`focal_range_px`、`max_shift_from_best_m` 给通过筛选的离散解数、焦距两端和距首解最远的位移。`alternatives` 默认补充两个方向各自的首解、焦距两端以及距总首解最远者，`--all-poses` 可看所有合格样本。两端之间可能有空档。每个方向和焦距只保留一次局部拟合，细小的可行区间可能落在采样点之间。
- **像素误差放大**　`fixed_focal_x_m_per_px` 估算仅用横坐标、各列独立有 1 像素标准差时，已知焦距的机位均方根位移。试多个焦距时另给放开焦距的 `free_focal_x_m_per_px`。`null` 表示约束不足或数值退化。上例四塔仅靠横坐标约为 30 米和 569 米。这是局部线性估算，未计像高、地图、主点和镜头误差，也覆盖不了线路另一侧的解。

OSM 折点未必是塔位，有的线路只画转角塔，各地完整度差别很大。平直等距线路、只有三座塔、各塔挤在狭窄视角内时尤其难区分。模型近似水平、无明显滚转的直线投影，适合局部场景。镜像、俯仰、畸变、全景拼接、地球曲率和过远的候选都可能改变投影。空结果也可能来自地图分段、观测假设或筛选范围。

## 还有塔基、高程或其他地物

`--base-y` 与 `--horizon-y` 分别给逐塔基部行号和水平线行号，向下为正。水平线指相机水平视线，山脊不能直接代替。`inferred_base_above_eye_m` 是从像素与纵深推得的塔基相对镜头高差。

- 加 `--dem terrarium --agl 2` 可比较 DEM 地面和机位地面加 2 米的高差，输出 `dem_base_above_eye_m`。有塔基行时还给 `predicted_base_y`、`residual_base_y_px`。`--agl` 默认 1.7 米。`--dem` 也可写为 `--source`，可选 `cop30`、`cop90` 或本地 GeoTIFF。在线源会透露瓦片范围，`--offline` 只用本地数据，缓存与覆盖见 [terrain.py](scan.md#terrainpy)。
- `--near nearby.geojson` 接一类已筛出的地物，如桥线、风机点或水体边线。支持 FeatureCollection 中的 Point、LineString、MultiLineString。机位及可见塔的 `nearest` 给最近要素的编号和距离，空集为 `null`。线距按局部平面估算，不判定点是否在水面内或目标能否看见。

塔基不参与排名。DEM 与邻近距离只附加到已展示段的首解，不会替其余机位筛选或重排。另有远山剪影时，可将不同机位和朝向交给 [horizon.py](toolbox.md#horizonpy) 比较。
