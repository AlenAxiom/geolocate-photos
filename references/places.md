# 地名转坐标 · places.py

手里有个名字，想知道它在哪里、有几处重名时用。名字不必来自照片，识图结果、游记和印象里的山名、景区名、村名都行。**画扫描范围之前先查坐标**，凭印象画框容易偏出几公里，把正确机位框在外面。也能列出一个市的全部区县和范围框，再逐个排查。默认查 OpenStreetMap，不要密钥，只发送名字和范围。

```sh
python3 scripts/places.py find 清华大学
python3 scripts/places.py find 雁荡山 --in 温州 --match contains
python3 scripts/places.py find 实验小学 --in 福州 --match contains --kind amenity=school \
  --endpoint https://ovp.dresel.systems/api-as/interpreter
python3 scripts/places.py children 福州市 --format csv -o districts.csv
python3 scripts/places.py links 融侨锦江 --in 福州
```

## 找名字

- **范围**　`--in` 写行政区，如 `福州`、`福建省/福州市/鼓楼区`、`Paris`，或 `relation/编号`。重名的行政区会一起查，并在 `areas` 里列出。也可用 `--bbox 南 西 北 东` 或 `--near 纬度 经度 --km 5`。不给范围就查全球。
- **写法**　默认名字完全相同，简称、旧名、中英文名都算。可以一次给几个写法。`--match contains` 找名字里含这几个字的，必须有范围。整座城市还要加 `--kind`（如 `amenity=school`、`shop`、`place=village|hamlet`），否则常会超时。
- **山名、景区名**　直接用 `--match contains`，不加 `--kind`。地图常没标山本身，却有同名的路、村、公交站、博物馆，几个点凑在一起就是那一带。
- **结果**　名字、类别、坐标、所在行政区、来源编号和链接。`matched` 说明是按哪个别名命中的。同一条路的相邻几段合成一行，公交站和地铁口排在后面。面状地点给包围框中心，校园、景区可能偏几百米。

## 列下一级

`children` 给出每个区县的 `bbox`（南 西 北 东）和中心。省直辖的县级市也在内。中国的省和市会和民政部名单对照，`missing_in_osm` 是缺的。中心可能落在界外。

## 接到别的脚本

`--format csv` 的表头以 `lat,lon,name,source_id` 开头，可直接给 `scan.py`、`sites.py` 的 `--sites` 和 `layout.py fetch` 的 `--places`。另有 `geojson` 和 `kml`。

## 国内地图

OSM 在国内缺很多小区和店铺。高德、百度、腾讯、天地图的接口都要密钥，脚本不抓网页，有两条路：

- `links` 生成高德、百度、OSM、Google 的搜索链接，在浏览器里打开。
- 用户自己有密钥时，放进环境变量，再加 `--source`。脚本按官方文档写成，只用假数据测过。

| 来源 | 环境变量 | 坐标系 |
|---|---|---|
| `gaode` | `AMAP_KEY` | GCJ-02，已换成 WGS84 |
| `baidu` | `BAIDU_AK` | 默认 BD-09，脚本要求返回 GCJ-02，再换成 WGS84 |
| `tianditu` | `TIANDITU_TK` | CGCS2000，当 WGS84 用，须配 `--in` |

高德和百度的协议不许存储、缓存，脚本不缓存这两家和天地图的结果，请只作当次查询。腾讯的协议不许做封装，所以没接。网页上看到的坐标，高德、腾讯是 GCJ-02，可用 [maptiles.py](maps.md) 换算。百度是 BD-09，`maptiles.py` 不支持。

## 连接与限制

- 请求每秒最多一次，结果存在临时目录，`--offline` 只读缓存，`--dry-run` 只看要发什么。遇到限流会等 5 秒和 10 秒各重试一次。
- 主服务器忙时用 `--endpoint https://ovp.dresel.systems/api-as/interpreter`（亚洲）或 `https://ovp.dresel.systems/api/interpreter`（欧洲）。
- 不默认用 Nominatim。[公共服务器的规定](https://operations.osmfoundation.org/policies/nominatim/)不允许把它做进通用地名查询工具。有自建或获准使用的服务时，加 `--source nominatim --nominatim 地址`。
- `notes` 写“后面可能还有”时，名单没列全，缩小范围再查。
- 没查到只说明地图里没有。换当地文字、旧名或简称再试。分享结果时保留 [OSM 署名](https://www.openstreetmap.org/copyright)。
