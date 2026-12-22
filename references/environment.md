# 自然环境与专题数据

当某种景物到处都有时，找能与它同时成立的其他约束。年代、数据覆盖和地图尺度也可能解释表面矛盾。地物的具体判断见[线索库](clues.md)，不确定的工具见[来源记录](sources.md)。

## 山脊、起伏与水岸

只有一段可见的远山轮廓时，[horizon.py](toolbox.md#horizonpy) 能用手选的峰、谷像素或高对比剪影，在多个视点间比较仰角剖面。点列可跳过被建筑遮挡的区段，`--min-km` 可单独检验远景假设。

范围大时，[scan.py](scan.md) 可直接按地形网格或水边候选比轮廓。水位随时间变化时，[imagery.py](imagery.md) 能按日期检索真彩色、近红外与分类图。月度水体图记录当月观测，不代表每一天的岸线。

| 入口与地区 | 可以怎样查 | 能验证到什么程度 |
|---|---|---|
| [Google Earth Pro](https://www.google.com/earth/about/versions/) · 全球 | 沿候选道路放几组视点，分别下调高度，倾斜到与相片相近。用路径高程、标尺和历史影像比山口高度、两脊间距、河宽与岸线凹角。 | 看多个峰、鞍部、远峰从哪侧露出，以及前坡遮挡。高程网格可能削平小凸起，树冠、采石、库水位也会变。 |
| [PeakFinder](https://www.peakfinder.com/) / [PeakVisor](https://peakvisor.com/) · 全球 | 前者输入机位坐标或山名改观察点，对窗口中的地平线、峰名和方位。后者可用三维模型或 App 叠山，部分导入、离线功能需订阅。 | 候选视点不同于被观察的峰。拉长焦会裁窄视野，不能靠放大单峰就给出相机距离。山脉近乎垂直视线时，可用[两组远近地标](toolbox.md)与路线约束。 |
| [天地图](https://www.tianditu.gov.cn/) / [全国地理信息资源目录 1∶100 万](https://www.webmap.cn/commres.do?method=result100W) · 中国 | 选省、地名或图幅，对水系、交通、地貌和聚落。搜“省名 水系图”“县名 灌区 航拍”“南水北调 中线 穿山”等补工程名称。 | 省域图用于理解山系、水系和地形阶梯，小渠和新建水库可能缺失。用 [OSM 水系](overpass.md)与多期卫星图补。 |
| [国家海洋环境预报中心](https://www.nmefc.cn/) / [NOAA 潮位站](https://tidesandcurrents.noaa.gov/) · 中国海域、美国及部分站点 | 选邻近潮站与日期，核潮时、时区、预报或实测，结合照片的露滩、堤脚高度和海湾开口。 | 站点距目标海滩可能很远，港池和风暴增水会改变潮位。旧影像中消波块或坡面也可能刚施工。 |

## 太阳、云雪与风

- **历史云带的时次**　[Himawari 实时与历史影像](https://himawari8.nict.go.jp/)点时间调日历，亚太区可见光图约每 10 分钟一幅，核对显示时区、昼夜和[可用范围](https://himawari8.nict.go.jp/himawari8-help.htm)。[maptiles.py](imagery.md) 的 MODIS 可看一天的区域背景，无法据此判断某一分钟是否见阳光。
- **太阳与影子**　[SunCalc](https://www.suncalc.org/) 拖地图定位，改日期和时间，核方向线与路、山、岸的角度。时区和地面高差要另看。国内时刻表可比[紫金山天文台的定义](https://www.pmo.cas.cn/xwdt2019/kpdt2019/202203/t20220314_6389637.html)与[日出日落查询示例](https://richuriluo.256cha.com/beijing__richuriluo/)。需要反推时段或纬度看 [sun.py](toolbox.md)，日落后仍可能有余晖。
- **全球历史云图**　[Zoom Earth HD](https://zoom.earth/maps/satellite-hd/) 选题面日期、时段和卫星图层，比较同日两个时段或邻日。高清影像按天更新，不能把卫星过境图读成指定分钟。[NASA Worldview](https://worldview.earthdata.nasa.gov/) 可按日选 Terra / Aqua MODIS 或 VIIRS 的 Corrected Reflectance (True Color)，切换传感器和日期比云缘与雪带。缺带、未成像和云层遮挡不同。白色既可能是雪也可能是云，可对照积雪产品和相邻日期的地形纹理。
- **国内气象**　[中央气象台实况](https://www.nmc.cn/publish/observations/day-temperature/min.html)看逐日高低温、降水和卫星云图。更早的资料可从[风云卫星数据服务网](https://satellite.nsmc.org.cn/DataPortal/cn/data/detail.html)按卫星、产品与时次检索，或查[中国气象数据网](https://data.cma.cn/)，部分需要账户。确认时间是北京时间还是 UTC。
- **逐日历史天气**　[2345 乌鲁木齐示例](https://tianqi.2345.com/wea_history/51463.htm)或[天气网](https://lishi.tianqi.com/)选市县、年月，查气温、阴晴、风力和降雪。以[泸定](https://m.tianqi.com/lishi/luding/index.html)为例，同县河谷与山腰会差很多。晴转雨的日摘要无法排除当日某段有直射阳光。
- **台风和季风**　[Zoom Earth 风暴档案例](https://zoom.earth/storms/tapah-2025/)按台风名、年份和时次查看中心和风场。[Windy](https://www.windy.com/) 可选模型、时间和高度层看风向作为补充。区分来自哪个方向的风和流向箭头、实测与模型。叶轮会偏航或停机，一张图不能用季风判定月份。

### 可选的交叉检验

有积雪、蓝天和一根长影，可以比较“哪些地方有积雪且当时晴”和“哪些地方太阳低且方位吻合”。若地图只剩一个候选，保留漏测地区的可能。照片有明确时分却没有经度时，可先取东西跨度较大的城市比较太阳高度。相对纬度、水面宽度和远山层次更适合继续区分同一暮光带里的地点。

## 植被、交通、统计和公开报道

| 入口及地区 | 输入 → 输出与容易误用之处 |
|---|---|
| [GBIF 物种检索](https://www.gbif.org/species/search) / [观测记录](https://www.gbif.org/occurrence/search) · 全球 | 俗名找候选学名，核同物异名，转地图筛有坐标、出现记录、年份、坐标精度和记录类型。对照[质量说明](https://training.gbif.org/en/data-use/data-quality)。园艺栽培、标本馆坐标和采样密度会改变点图，地图空白不等于物种缺席。网页会拒绝脚本，[公开接口](https://techdocs.gbif.org/en/openapi/v1/occurrence)可直接查，如 `https://api.gbif.org/v1/occurrence/search?scientificName=Plumeria%20rubra&country=CN&hasCoordinate=true`。 |
| [中国国家地理竹林资料](https://www.dili360.com/cng/article/p5350c3d64ef4430.htm) / [台湾农业知识网](https://kmweb.moa.gov.tw/subject/subject.php?id=61211&print=Y) · 中国大陆及台湾 | 查竹林、水稻、槟榔等分布，结合海拔、月份和连片规模排序。按县找农业统计，区分自然群落、产区、园林移植和消费习惯。 |
| [道路交通标线国家标准检索](https://std.samr.gov.cn/search/stdPage?q=GB5768.3) · 中国大陆 | 查 GB 5768.3，对照拍摄年的适用版本与当地道路等级，再用车道分界线的实段和间隙估里程。视频被变速或当地标线不同则不能照搬长度。 |
| [台湾大车队](https://www.55688.com.tw/investor-relations/company-info) / [高速公路局](https://www.freeway.gov.tw/Publish.aspx?cnid=1906&p=4619) · 台湾 | 用车身号码与品牌核服务地区，按路线图找山区国道，再用街景核混凝土护栏、温室与聚落。出租车可跨区域。 |
| [汽车之家](https://www.autohome.com.cn/) / [懂车帝](https://www.dongchedi.com/) · 中国 | 对车灯、窗线与年款配置，查上市新闻给拍摄年代下界。相似改款、海外同型和年款提前上市都会干扰。车牌代码、电话区号可按地区查交通或电信机构的同期公告。 |
| [国家统计局数据](https://data.stats.gov.cn/) / [统计年鉴](https://www.stats.gov.cn/sj/ndsj/) · 中国 | 看分年度、分省的居民耐用品、气候和经济指标，留意城乡分组、分母与年份。图里看不见空调可能因为遮挡和楼龄，不宜由省均值推具体照片。 |
| [外交部](https://www.mfa.gov.cn/) / [驻菲律宾使馆](https://ph.china-embassy.gov.cn/) / [Inquirer](https://www.inquirer.net/)、[Philstar](https://www.philstar.com/)、[SCMP](https://www.scmp.com/) 和[菲龙网](https://www.flw.ph/) · 事件与驻外资料 | 以当地地名、别名、日期和事件词查原报道及公开图片，区分独立采访与同源转载。某地确有事件，不能自动证实网传照片、人物或叙事与事件有关。 |
