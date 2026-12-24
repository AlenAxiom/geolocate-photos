# 太阳、天气与自然环境

某种景物到处都有时，找能与它同时成立的其他条件。具体地物怎么判断见[线索库](clues.md)。

## 日照、暮光与反推 · sun.py

按 [NOAA 公式](https://gml.noaa.gov/grad/solcalc/calcdetails.html)计算太阳中心的几何高度和真方位。时刻写明 UTC 偏移或 `Z`，夏令时按拍摄日核对，按日计算时假设全天偏移不变。负时区用等号，如 `--utc-offset=-07:00`。

```sh
python3 scripts/sun.py at 31.23 121.47 2026-06-21T11:55+08:00
python3 scripts/sun.py events 31.23 121.47 2026-06-21 --utc-offset +08:00
python3 scripts/sun.py times 40 -105 2026-03-21 --utc-offset=-07:00 --ratio 1.2
python3 scripts/sun.py latitudes -105 2026-03-21T12:00:00-07:00 --ratio 1.2 --shadow-azimuth 0
```

| 想知道 | 子命令 | 读数与局限 |
|---|---|---|
| 某时某地的太阳 | `at` | 高度、方位，以及水平地面上竖杆的影长比和影向 |
| 日出、日落、天黑 | `events` | 以 −0.833° 和 −6° 为界，示例日落约 19:01，民用暮光结束约 19:29。高纬可能为空。山脊、折射、海拔、云和曝光都会改变实际所见 |
| 拍摄时刻 | `times` | 给 `--ratio`（影长 / 物高）或 `--altitude`，可加 `--shadow-azimuth`（杆底指向影尖）或 `--azimuth`（太阳方向），也可只给方向 |
| 纬度 | `latitudes` | 固定经度和时刻，`--south 20 --north 50 --step-deg 0.05` 缩小范围。示例得到约 49.7–51.6° |

容差 `--tol-alt` 默认 1°，`--tol-az` 默认 5°。`first`、`last` 是通过容差的两端，`best_sample` 是最贴近的样点。影长比 1.2 对应约 39.8°，同一天有早晚两解。采样过疏或容差过小会漏解。

用影子前先看是否同一平面、物体竖直、端点完整。高度角为 `atan2(物高, 影长)`，直接拿竖杆像素除以倒向画面深处的影子像素会混入透视，这时换用影向、晨昏范围或建筑明暗面。[SunCalc](https://www.suncalc.org/) 可在地图上拖动时刻，比太阳方向与街道、山、岸的夹角。国内时刻表可比[紫金山天文台的定义](https://www.pmo.cas.cn/xwdt2019/kpdt2019/202203/t20220314_6389637.html)与[查询示例](https://richuriluo.256cha.com/beijing__richuriluo/)。

**楼影落在马路上**（[BV13K4y1s7qQ](https://www.bilibili.com/video/BV13K4y1s7qQ)）　知道地点和日期，再估出楼高，就能由影子压到第几条车道算时刻。影子多半斜着落在路上，横跨马路的距离等于影长乘以影向与道路夹角的正弦。先用 `at` 试几个时刻，看哪个时刻算出的距离和卫星图上量的车道位置对得上。能直接量出影长时用 `times`，片中楼高约 10 米，对应影长 17.11 米：

```sh
python3 scripts/sun.py at 16.83393 96.15548 2019-11-21T08:39+06:30
python3 scripts/sun.py times 16.83393 96.15548 2019-11-21 --utc-offset +06:30 --ratio 1.711
```

第二条得到 08:34–08:44，最接近 08:39，下午另有一解在 15:03 前后，靠影子朝向区分。题主公布的是 08:40。楼高最容易估错，按高、低两个值各算一次，看时刻差多少。屋檐外挑时，影子边缘是屋檐的。

## 批量查天气 · weather.py

知道拍摄日期，就能一次比较几百个地点当天的雨雪、气温、云量和日照，留下和画面相符的。

```sh
printf '%s\n' 'name,lat,lon' '大同,40.08,113.30' '张家口,40.81,114.88' '承德,40.95,117.96' > towns.csv
python3 scripts/weather.py --date 2025-12-12 --hours 8 18 --places towns.csv \
  --where 'snow_cm>=0.2' --where 'temp_max<=2' --sort snow_cm --save kept.csv
python3 scripts/weather.py --date 2025-12-15 --bbox 38 110 42 118 --grid 80 --where 'sun_min>=120'
```

- **地点**　`--places` 给 CSV，或用 `--grid` 按公里数在 `--bbox` 内布点，或用 [GeoNames](https://download.geonames.org/export/dump/) 的 `cities5000.txt` 列出全国城镇，加 `--geonames cities5000.txt --country CN --bbox 南 西 北 东`。
- **条件**　`--where` 可重复，指标见 `--help`。正在下雪看 `snow_cm`，地上有雪看 `depth_cm`，有影子看 `sun_min`。不知道钟点就用整个白天。
- **时刻**　`--hours` 是当地时间，`--utc-offset` 默认 `+08:00`。
- **接着用**　`--save` 的 CSV 可直接给 [layout.py fetch](layout.md#二取建筑数据--fetch)。

数据来自 [Open-Meteo 历史接口](https://open-meteo.com/en/docs/historical-weather-api)（CC BY 4.0，免费接口限非商业用途，按地点计次），通常晚几天才有，取过的存在本机。它是网格估算，不是测站实况，山上山下会不同，阵雨和小雪常对不准。条件放宽，用来排先后，不用来否定一个地方。

## 云雪、天气与风

- **按时次看云**　[Himawari](https://himawari8.nict.go.jp/) 亚太区约每 10 分钟一幅，核时区、昼夜和[可用范围](https://himawari8.nict.go.jp/himawari8-help.htm)。
- **按天看云和雪**　[Zoom Earth HD](https://zoom.earth/maps/satellite-hd/) 选日期、时段和图层，比较同日两个时段或邻日。[NASA Worldview](https://worldview.earthdata.nasa.gov/) 选 Terra / Aqua MODIS 或 VIIRS 的 Corrected Reflectance (True Color)，切换传感器和日期比云缘与雪带。本地拼图用 [maptiles.py](maps.md#某天的云带和积雪)。过境图不是拍摄时刻，也不能说明某一分钟是否见阳光。云和雪都是白的，对照积雪产品和邻日的地形纹理。黑带是没有成像。
- **国内气象**　[中央气象台实况](https://www.nmc.cn/publish/observations/day-temperature/min.html)看逐日气温、降水和云图。更早的查[风云卫星数据](https://satellite.nsmc.org.cn/DataPortal/cn/data/detail.html)或[中国气象数据网](https://data.cma.cn/)，部分需要账户。分清北京时间与 UTC。
- **逐日历史天气**　[2345](https://tianqi.2345.com/wea_history/51463.htm) 或[天气网](https://lishi.tianqi.com/)按市县、年月查气温、阴晴、风力和降雪。同县河谷与山腰会差很多，如[泸定](https://m.tianqi.com/lishi/luding/index.html)。“晴转雨”不能排除当日某段有直射阳光。
- **台风和季风**　[Zoom Earth 风暴档案](https://zoom.earth/storms/tapah-2025/)看中心和风场，[Windy](https://www.windy.com/) 选模型、时间和高度层。分清风的来向与箭头流向、实测与模型。叶轮会偏航或停机，不能凭一张图用季风判定月份。

几个弱条件叠起来往往有用。有积雪、蓝天和一根长影，就比较“哪里有积雪且当时晴”和“哪里太阳低且方位吻合”。有钟点没有经度，先取东西跨度大的城市比太阳高度。同一暮光带里的地点，再用纬度、水面宽度和远山层次区分。地图只剩一个候选时，仍保留漏测地区的可能。

## 山脊与水岸

山形比对用 [scan.py 与 horizon.py](ridges.md)，水位和岸线用[多期影像](maps.md#水位与岸线)。下面是人工查看的入口。

| 入口 | 怎样查 | 能验证到什么程度 |
|---|---|---|
| [Google Earth Pro](https://www.google.com/earth/about/versions/) · 全球 | 沿候选道路放几组视点，逐步降低高度，倾斜到与照片相近，用路径高程、标尺和历史影像比山口高度、两脊间距、河宽与岸线凹角 | 看多个峰、鞍部、远峰从哪侧露出。高程网格会削平小凸起，树冠、采石、水位也会变 |
| [PeakFinder](https://www.peakfinder.com/) / [PeakVisor](https://peakvisor.com/) · 全球 | 前者输入坐标或山名改观察点，对地平线、峰名和方位。后者有三维模型和 App 叠山，部分功能需订阅 | 观察点不等于被看的峰。单峰放大给不出距离，可用[两组远近地标](camera.md#两种求交)约束 |
| [天地图](https://www.tianditu.gov.cn/) / [1∶100 万地理信息目录](https://www.webmap.cn/commres.do?method=result100W) · 中国 | 按省、地名或图幅看水系、交通和地貌。搜“省名 水系图”“县名 灌区 航拍”“南水北调 中线 穿山”补工程名称 | 小渠和新水库可能缺失，用 [OSM 水系](overpass.md)与多期卫星图补 |
| [国家海洋环境预报中心](https://www.nmefc.cn/) / [NOAA 潮位站](https://tidesandcurrents.noaa.gov/) | 选邻近潮站与日期，核潮时、时区、预报或实测，结合露滩和堤脚高度 | 站点可能离得远，港池和风暴增水会改变潮位。消波块或坡面也可能刚施工 |

## 植被、交通、统计和公开报道

| 入口 | 用法与容易误用之处 |
|---|---|
| [GBIF 物种检索](https://www.gbif.org/species/search) / [观测记录](https://www.gbif.org/occurrence/search) · 全球 | 由俗名找学名，核同物异名，按坐标、年份、精度和记录类型筛，见[质量说明](https://training.gbif.org/en/data-use/data-quality)。园艺栽培、标本馆坐标和采样密度会改变点图，空白不等于没有。网页会拒绝脚本，直接查[公开接口](https://techdocs.gbif.org/en/openapi/v1/occurrence)，如 `https://api.gbif.org/v1/occurrence/search?scientificName=Plumeria%20rubra&country=CN&hasCoordinate=true` |
| [中国国家地理竹林资料](https://www.dili360.com/cng/article/p5350c3d64ef4430.htm) / [台湾农业知识网](https://kmweb.moa.gov.tw/subject/subject.php?id=61211&print=Y) | 竹林、水稻、槟榔等分布，结合海拔、月份和连片规模排序，按县找农业统计。分清自然群落、产区、园林移植和消费习惯 |
| [道路交通标线国家标准](https://std.samr.gov.cn/search/stdPage?q=GB5768.3) · 中国大陆 | GB 5768.3，按拍摄年的版本和道路等级，用车道线的实段和间隙估里程。视频变速或当地标线不同时不能照搬 |
| [台湾大车队](https://www.55688.com.tw/investor-relations/company-info) / [高速公路局](https://www.freeway.gov.tw/Publish.aspx?cnid=1906&p=4619) · 台湾 | 用车身号码与品牌核服务地区，按路线图找山区国道，再用街景核护栏、温室与聚落。出租车可跨区 |
| [汽车之家](https://www.autohome.com.cn/) / [懂车帝](https://www.dongchedi.com/) · 中国 | 对车灯、窗线与年款，上市新闻给出拍摄年代下界。相似改款、海外同型和提前上市会干扰。车牌代码、电话区号查交通或电信机构的同期公告 |
| [国家统计局数据](https://data.stats.gov.cn/) / [统计年鉴](https://www.stats.gov.cn/sj/ndsj/) · 中国 | 分年、分省的耐用品、气候和经济指标，留意城乡分组、分母与年份。省均值推不出一张照片，看不见空调也可能是遮挡或楼龄 |
| [外交部](https://www.mfa.gov.cn/) / [驻菲律宾使馆](https://ph.china-embassy.gov.cn/) / [Inquirer](https://www.inquirer.net/)、[Philstar](https://www.philstar.com/)、[SCMP](https://www.scmp.com/) 和[菲龙网](https://www.flw.ph/) | 用当地地名、别名、日期和事件词查原报道，区分独立采访与同源转载。确有事件，不能证明网传照片与它有关 |
