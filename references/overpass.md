# 用地图数据找地物组合

[OpenStreetMap](https://www.openstreetmap.org/) 的点、线和关系可按标签、相交与距离查询，适合桥、河、风机、铁路、跑道等单看太多、凑齐很少的题。各地完整度差别很大，查不到不等于没有。

## 按画面选模板

模板在 [queries](queries/) 目录，可在命令行用，也可粘贴到 [Overpass Turbo](https://overpass-turbo.eu/)，`{{bbox}}` 取当前视窗。Turbo 的向导还能从 `amenity=fuel` 这类单标签起草查询。

| 看到的组合 | 模板与返回物 | 需要复核什么 |
|---|---|---|
| 高铁桥斜跨高速，前方也可能是桥 | [rail-motorway](queries/rail-motorway.overpassql)，候选线，脚本另算到最近高速桥 ≤200 m 的交点 | 是否同一路、同一幅、前后顺序，见 BV1yhat6qE9X |
| 海边桥与风机 | [bridge-wind](queries/bridge-wind.overpassql)，桥线 1000 m 内的风机 | 可能是小桥或高架，核岸线、护坡、潮滩，见 BV1PE42157jE |
| 山间电塔与风机 | [tower-wind](queries/tower-wind.overpassql)，风机 5000 m 内的输电塔 | 按当地山头间距重设半径，再看遮挡，见 BV1ze2JY5EMV |
| 电塔、高铁高架与水面 | [tower-rail-river](queries/tower-rail-river.overpassql)，距高铁桥 ≤100 m 的河线，桥有一段距塔 ≤700 m | 长桥两端可能分别满足条件，查塔、河、房屋是否同框，见 BV1fKMQzUEQx |
| 两道铁路桥过河 | [rail-pair](queries/rail-pair.overpassql)，200 m 内另有一条跨河铁路桥 | 可能是同桥双线、拆段或不同河，见 BV1WJ4m1s7TG |
| V 形半岛、宽江面或水库 | [water](queries/water.overpassql)，河渠中心线、水体边线与关系 | 中心线没有宽度，结合地形和水位，见 BV1J64y1P7YV |
| 风机群与自行车道 | [wind](queries/wind.overpassql)，风力发电设施 | 一排可能看成两排，核间距和道路角度，见 BV1rJsae2E2M |
| 加油站和球场 | [fuel](queries/fuel.overpassql)，加油站 | 中国部分地区漏标，改查百度、高德，见 BV15zyUY2EKs |
| 游艇码头、金色海滩 | [marina](queries/marina.overpassql)，码头 1500 m 内的沙滩 | 半径是补充的宽松值，看海陆侧、堤、高地和日落方向，见 BV1284y127WT |
| 跑道、厂房与公路 | [runways](queries/runways.overpassql)，跑道线或轮廓 | 面的边线不是中轴，编号和真航向见[航空工具](aviation.md)，见 BV1YxsUe2EJr |

## 命令行 · overpass.py

`--bbox` 顺序为南、西、北、东，WGS84，跨日界线分两次。下列坐标仅用于演示查询语法，与案例机位无关。

```sh
python3 scripts/overpass.py --list
python3 scripts/overpass.py --template rail-motorway --bbox 31.15 121.25 31.25 121.35 --dry-run
python3 scripts/overpass.py --endpoint https://ovp.dresel.systems/api-as/interpreter --template runways --bbox 31.17 121.32 31.22 121.36 --timeout 15 --format osm -o runways.json
python3 scripts/overpass.py --input runways.json -o runways.geojson
python3 scripts/overpass.py --input runways.json --format kml -o runways.kml
```

`--dry-run` 只展开查询，不联网。`--format osm` 保存原始 JSON，之后用 `--input` 反复转换，不必重新请求。默认输出 GeoJSON，可拖入 [QGIS](https://qgis.org/)，KML 用 [Google Earth Pro](https://www.google.com/earth/about/versions/) 打开。分享时保留 [OSM 署名](https://www.openstreetmap.org/copyright)。

**高铁跨高速**　只有用 `--template rail-motorway` 导出 GeoJSON 或 KML 时，才会算出交点并找 200 m 内最近的高速桥，Turbo、`--format osm` 和 `--file` 都只给候选线。对缓存重算用 `--input raw.json --template rail-motorway --bbox 31.15 121.25 31.25 121.35`。`bridge_distance_m` 是交点到桥线的平面距离，`same_motorway_way` 为真时交叉处可能就在桥上。没有考虑高差、上下层和行车方向，用行车视频里的匝道、标线与桥头核对。

## 改查询

```sh
python3 scripts/overpass.py --file references/queries/bridge-wind.overpassql --bbox 30.8 121.85 30.9 122 --dry-run
python3 scripts/overpass.py --query '[out:json][timeout:25];node["power"="tower"](around:1500,31.20,121.30);out;' --dry-run
```

- **语法**　`nwr` 是点、线、关系。`around.集合:米数` 查附近，`around:0` 找几何相交，不证明同高或联通。见 [Overpass QL](https://wiki.openstreetmap.org/wiki/Overpass_API/Overpass_QL)。
- **范围**　中心在框外的地物可能漏查，向外留缓冲。部分模板只限起始集合，结果可落在框外。
- **标签**　电塔太少试 `power=pole`、`power=line`，风机试 `["generator:method"="wind_turbine"]`，铁路放宽 `highspeed=yes`，水系补 `waterway=stream`。实际标签点开当地对象看，或查 [Taginfo](https://taginfo.openstreetmap.org/) 与[地图要素表](https://wiki.openstreetmap.org/wiki/Map_features)。
- **看中间结果**　把 `->.rail;` 之后换成 `.rail out geom;`。连同桥线一起返回，把最后一行换成 `(._;.bridges;);out geom;`，宜用小框。
- **按行政区**　Turbo 用 `{{geocodeArea:山东省}}->.a;`，并把 `({{bbox}})` 换成 `(area.a)`，这是 [Turbo 扩展](https://wiki.openstreetmap.org/wiki/Overpass_turbo/Extended_Overpass_Turbo_Queries)。纯 QL 用 `area["ISO3166-2"="CN-SD"]->.a;`。脚本只替换 `{{bbox}}`。
- **输出形式**　`out geom` 有折线，能[沿线采样](ridges.md#候选点从哪来--sitespy)或[匹配输电塔](landmarks.md#成排的输电塔--towerspy)。`out center` 只有包围框中心，可能落在实体外。关系各段分开，不重建面和孔洞，要完整拓扑就保留原始 JSON。只有节点引用没有坐标时改用 `out geom;`。

## 连接与限额

默认 [overpass-api.de](https://overpass-api.de/api/interpreter)。连不上、限流或返回 5xx 时不必等，直接加 `--endpoint https://ovp.dresel.systems/api-as/interpreter` 换亚洲备用实例，只适合亚洲范围，欧洲范围用 `https://ovp.dresel.systems/api/interpreter`，报错里也会给出这个参数。其他实例见[目录](https://wiki.openstreetmap.org/wiki/Overpass_API)。

公共实例共享资源，[按需小范围使用](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html)。400 查语法，429 等限流解除，502、504、超时或 JSON 含 `remark` 时缩小范围。`--timeout` 是客户端等待，QL 里的 `[timeout:40]` 是服务器预算，`--max-mb` 默认 8，`--method post` 可指定 POST。报错不是零结果。

### 服务器都连不上

查整省，或备用实例也不行时，用 [Geofabrik 中国页](https://download.geofabrik.de/asia/china.html)的分省 `.osm.pbf`，多为几 MB 到上百 MB。`osm_extract.py` 按标签取出点和线，需要 [osmium](setup.md)，下载后全程离线。

```sh
curl -L -o hainan.osm.pbf https://download.geofabrik.de/asia/china/hainan-latest.osm.pbf
python3 scripts/osm_extract.py hainan.osm.pbf --tag highway=primary,secondary,tertiary,unclassified \
  --bbox 18.90 109.60 19.00 109.75 -o roads.geojson
python3 scripts/osm_extract.py hainan.osm.pbf --tag generator:source=wind --tag power=tower -o points.geojson
```

`--tag` 可重复，满足一条即可。线只要有一个节点在框内就整条保留，关系不展开。结果可直接交给 [scan.py](ridges.md#扫一大片--scanpy)，相当于在整片路网上找机位。架空线路用 [powerlines.py](landmarks.md#成排的输电塔--towerspy)，它保留塔的先后顺序。
