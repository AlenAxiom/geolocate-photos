# 用地图数据找地物组合

[OpenStreetMap](https://www.openstreetmap.org/) 的点、线和关系可以按标签、相交与距离查询。适合桥、河、风机、铁路、跑道等候选容易过多的题。全球可用，各地完整度和标注习惯差别很大。

## 按画面选模板

在 [Overpass Turbo](https://overpass-turbo.eu/) 缩放到候选地，粘贴下列文件全文后运行。`{{bbox}}` 取当前视窗，结果可查看标签或导出。工具栏的向导也可从 `amenity=fuel` 等单标签起草查询。命令行可复用同一批原文。

| 看到的组合 | 模板与默认返回物 | 需要复核什么 |
|---|---|---|
| 高铁桥斜跨高速，前方也可能是桥 | [rail-motorway](queries/rail-motorway.overpassql) 给候选线，脚本另算交点到最近高速桥 ≤200 m 的点 | 是否同一路、同一幅、前后顺序，见 BV1yhat6qE9X |
| 海边桥与风机 | [bridge-wind](queries/bridge-wind.overpassql) 找桥线 1000 m 内的风机节点 | 可能是小桥或高架。与岸线、护坡、潮滩核对，见 BV1PE42157jE |
| 山间电塔与风机 | [tower-wind](queries/tower-wind.overpassql) 给风机 5000 m 内的输电塔节点 | 用当地山头间距重设半径，再到斜视图看遮挡，见 BV1ze2JY5EMV |
| 电塔、高铁高架与水面 | [tower-rail-river](queries/tower-rail-river.overpassql) 给距候选高铁桥 ≤100 m 的河线。桥有一段距塔 ≤700 m | 同一根长桥的两端也可分别满足约束，查塔、河、房屋是否同框，见 BV1fKMQzUEQx |
| 两道铁路桥过河 | [rail-pair](queries/rail-pair.overpassql) 对每条与河线相交的铁路桥，找 200 m 内另一条不同 ID 的跨河铁路桥线 | 差集排除自身，仍可能是同桥双线、相邻拆段或不同河，见 BV1WJ4m1s7TG |
| V 形半岛、宽江面或水库 | [water](queries/water.overpassql) 给河渠中心线、水体边线与关系 | 结合地形和水位时间，中心线无法表示宽度，见 BV1J64y1P7YV |
| 风机群与自行车道 | [wind](queries/wind.overpassql) 给风力发电设施点或包围盒中心 | 一排可能在视觉上分成两排，核风机间距、道路角度，见 BV1rJsae2E2M |
| 加油站和球场 | [fuel](queries/fuel.overpassql) 给加油站点或包围盒中心 | 中国部分地区 POI 漏标，改查百度、高德，见 BV15zyUY2EKs |
| 游艇码头、金色海滩 | [marina](queries/marina.overpassql) 给码头 1500 m 内的沙滩 | 这是补充的宽松半径。看海陆侧、尽头堤、高地和日落方向，见 BV1284y127WT |
| 跑道、厂房与公路 | [runways](queries/runways.overpassql) 给跑道线或轮廓 | 面边线并非中轴，编号和真航向看[航空工具](aviation.md)，见 BV1YxsUe2EJr |

## 在命令行执行

从技能目录运行。`--bbox` 顺序为南边界纬度、西边界经度、北边界纬度、东边界经度，WGS84 十进制度，南纬西经负数，跨日界线分两次。下列坐标仅用于演示查询语法，与案例机位无关。上海跑道示例指定亚洲实例。

```sh
python3 scripts/overpass.py --list
python3 scripts/overpass.py --template rail-motorway --bbox 31.15 121.25 31.25 121.35 --dry-run
python3 scripts/overpass.py --endpoint https://ovp.dresel.systems/api-as/interpreter --template runways --bbox 31.17 121.32 31.22 121.36 --timeout 15 --format osm -o runways.json
python3 scripts/overpass.py --input runways.json -o runways.geojson
python3 scripts/overpass.py --input runways.json --format kml -o runways.kml
```

`--dry-run` 只展开 QL。`--format osm` 保存服务器返回的原始结构，即 Overpass JSON。`--input` 可从文件或 `-` 读这种 JSON，多次转换无需重复联网。默认输出 GeoJSON，`-o` 只写新文件，省略则走标准输出。诊断信息在标准错误。KML 可在 [Google Earth Pro](https://www.google.com/earth/about/versions/) 打开，GeoJSON 可拖入 [QGIS](https://qgis.org/)。分享地图时保留 [OSM 署名与许可](https://www.openstreetmap.org/copyright)。

**高铁与高速的区别**　`rail-motorway` 在 Turbo 或 `--format osm` 中只产出候选线。使用 `--template rail-motorway` 导出 GeoJSON 或 KML 时，脚本会在本地按线段计算平面交点，再找距该点 200 m 内最近的高速桥线。可对缓存用 `--input raw.json --template rail-motorway --bbox 31.15 121.25 31.25 121.35` 重算。保留原边界可排除长线延伸到窗外的交点。直接用 `--file` 传同一份 QL 只转换候选线。

结果中的 `bridge_distance_m` 是交点到桥线的平面最短距离。`same_motorway_way` 为真时交叉处可能正好在桥上。不同 way 也可能是同一路的分段或另一侧车道。近似距离未计高差、上下层与行车方向，交点也可能在拍摄者前方。检查行车视频里的匝道、标线与桥头位置才能确定具体机位。

## 修改范围、标签和结果

同一排输电塔有三座以上可量横坐标时，[towers.py](towers.md) 可直接搜索 `out geom` 返回的 `power=line` 和 `power=minor_line` 折线。只有散点的塔位模板没有相邻顺序。公共服务不可用时也可用 `powerlines.py` 提取离线 PBF。

若线要素本身就是候选机位所在的道路、索道或岸界，[sites.py 和 scan.py](scan.md) 能沿 `out geom` 导出的 GeoJSON 按米采样。关系的各段保持分开，`out center` 给出的包围框中心无法还原折线。水系模板还包含河道中心线，想只查水体边界时可单独查询 `natural=water`。

```sh
python3 scripts/overpass.py --file references/queries/bridge-wind.overpassql --bbox 30.8 121.85 30.9 122 --dry-run
python3 scripts/overpass.py --query '[out:json][timeout:25];node["power"="tower"](around:1500,31.20,121.30);out;' --dry-run
```

- `nwr` 包含 node、way、relation。`around.集合:米数` 在点或线附近查，`around:0` 可找几何相交，并不证明同高、联通。地物中心在框外时可能漏查，接近边界时向外留足缓冲。部分模板只限定起始集合，附近结果可落在框外。
- 若电塔太少，检查 `power=pole`、`power=line`。风机可另试 `["generator:method"="wind_turbine"]`，未标 `highspeed=yes` 的铁路可以临时放宽，水系可补 `waterway=stream`。在当地样本上点开对象看实际标签，或查 [Taginfo](https://taginfo.openstreetmap.org/) 与 [地图要素表](https://wiki.openstreetmap.org/wiki/Map_features)。
- 想检查中间集合时，把 `->.rail;` 之后的部分暂换成 `.rail out geom;`。需核相邻关系时可为最终结果命名并合并输出。比如桥边风机把最后一行换为 `(._;.bridges;);out geom;`，会连同所有初选桥线返回，宜在小框内使用。
- 按地名筛选可在 Turbo 试 `{{geocodeArea:山东省}}->.a;` 并把各 `({{bbox}})` 换成 `(area.a)`，先确认同名行政区和数据量。脚本只替换 `{{bbox}}`。`geocodeArea` 属于 [Turbo 扩展](https://wiki.openstreetmap.org/wiki/Overpass_turbo/Extended_Overpass_Turbo_Queries)，纯 QL 可以用 `area["ISO3166-2"="CN-SD"]->.a;`。语法查 [Overpass QL](https://wiki.openstreetmap.org/wiki/Overpass_API/Overpass_QL)。
- 导出时点保留经纬度，`out center` 的非点对象只给包围盒中心，可能落在实体外。线与多部件关系保留可读的线段，不跨缺口连线，也不重建面或孔洞。按对象类型和 ID 去重。仅有节点引用而无坐标时改用 `out geom;`。需要完整关系拓扑可保留原始 JSON。

## 连接与限额

默认 [overpass-api.de](https://overpass-api.de/api/interpreter)，短请求 GET，长请求 POST，可用 `--method post` 指定。默认实例连不上、限流或返回 5xx 时，不必等待，直接加 `--endpoint https://ovp.dresel.systems/api-as/interpreter` 改用亚洲备用实例，脚本报错里也会给出这个参数。备用实例只适合亚洲范围。地区覆盖与状态看 [公开实例目录](https://wiki.openstreetmap.org/wiki/Overpass_API)。范围和 QL 会发给所选服务，脚本不会上传照片。

### 服务器都连不上

备用实例也限流或超时，或要查整省范围时，改用离线包。[Geofabrik 中国页](https://download.geofabrik.de/asia/china.html)有分省的 `.osm.pbf`，多为几 MB 到上百 MB。[osm_extract.py](../scripts/osm_extract.py) 按标签取出点和线，需要 [osmium](toolbox.md#依赖与入口)，下载之后全程离线。

```sh
curl -L -o hainan.osm.pbf https://download.geofabrik.de/asia/china/hainan-latest.osm.pbf
python3 scripts/osm_extract.py hainan.osm.pbf --tag highway=primary,secondary,tertiary,unclassified \
  --bbox 18.90 109.60 19.00 109.75 -o roads.geojson
python3 scripts/osm_extract.py hainan.osm.pbf --tag generator:source=wind --tag power=tower -o points.geojson
```

`--tag` 可重复，满足一条即可。线只要有一个节点落在 `--bbox` 内就整条保留，关系不展开。结果可直接交给 [sites.py 或 scan.py](scan.md) 沿路采样、批量比山形，相当于在整片路网上找机位。架空线路仍用 [powerlines.py](towers.md)，它会保留塔的先后顺序。发布时署名 OpenStreetMap 贡献者。

公共实例共享资源，[按需小范围使用](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html)。HTTP 400 检查语法，429 等待限流解除，502/504、超时或 JSON 含 `remark` 时保留报错并缩小范围。`--timeout` 控制客户端等待，QL 中的 `[timeout:40]` 控制服务器预算，`--max-mb` 默认 8 MiB。删除超时参数不会解除服务器上限。无网时用 `--dry-run` 或缓存。报错不是零结果，零结果也不足以排除候选。
