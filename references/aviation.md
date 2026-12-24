# 机窗、航拍与机场

适用于判读历史照片和公开资料。分别记录地面景物、照片机位和航迹时刻。推算不能用于导航或飞行决策。

## 飞机身份与航迹

| 线索与适用范围 | 输入和入口 | 输出与限制 |
|---|---|---|
| 机翼、涂装、机号残字 · 全球 | [Flightradar24 航司目录](https://www.flightradar24.com/data/airlines)选航司 → Fleet，例如[东航机队](https://www.flightradar24.com/data/airlines/mu-ces/fleet)。按机型展开注册号、MSN 和机龄，另用 [Planespotters](https://www.planespotters.net/airline/China-Eastern-Airlines) 或 [JetPhotos](https://www.jetphotos.com/) 对照同一架飞机在拍摄日附近的翼尖和涂装。 | 注册号会变更或再分配，机型相同可有不同翼尖。今日机队缺席不能排除旧照，机队总数也会变化。 |
| 中国民航注册号 | 按 [民用航空器国籍登记规定（2022 年修正）](https://xxgk.mot.gov.cn/gz/202208/W020220802378482532334.pdf)查国籍与登记标志。可用 `?` 在草稿中标记缺位。可用看得清的字形、机型和航司筛列表，或在 FR24 搜几个具体候选。 | 保留字母与数字可能，不把 B 前缀单独当作出发地。区分机身注册号、航班号和 ICAO 呼号。 |
| 一架飞机某日飞过哪里 · 全球 | 在 [Flightradar24](https://www.flightradar24.com/) 按注册号或航班号查指定日期，进入单次飞行记录或[历史回放](https://www.flightradar24.com/blog/inside-flightradar24/playback-is-now-available-in-the-flightradar24-app/)。 | 核实际起降和航迹，查看界面标示的 UTC / 当地时区和跨日。覆盖有缺口，历史深度看[当前订阅说明](https://www.flightradar24.com/premium)，避免沿用旧视频中的天数和价格。 |
| 免费查较早的航迹 · 全球 | [ADS-B Exchange](https://globe.adsbexchange.com/)、[adsb.lol](https://adsb.lol/)、[airplanes.live](https://globe.airplanes.live/) 或 [adsb.fi](https://globe.adsb.fi/)。先用 `https://hexdb.io/reg-hex?reg=注册号` 查 24 位地址，再打开 `https://globe.adsbexchange.com/?icao=地址&showTrace=年-月-日`，另三家可用相同参数。 | 可代替 Flightradar24 的付费历史。按 UTC 日期显示当天全部航段，点航迹读时刻、高度和航向。志愿者接收站覆盖不均，海上和部分地区会断线，同一天可换一家对照。普通抓取拿不到航迹页内容，航迹图需用浏览器，单个时刻可用[下面的命令](#读取某一时刻的飞机位置)。注册号会再分配，核对页面上的机型和航司。 |
| 只知两地、日期或机型 | [携程机票](https://flights.ctrip.com/)、[航旅纵横](https://www.umetrip.com/)、[飞常准](https://www.variflight.com/) 或[航空公司官网](https://www.ceair.com/)按日期、方向和机场查班次、计划机型与实际承运航司。 | 共享航班可对应同一架飞机，临时换机、包机和季节班表会改变结果。片中航班列表品牌未确认。 |
| 无人机视角与空域背景 | [DJI FlySafe](https://fly-safe.dji.com/)按国家和候选区域看相关图层。结合历史影像、拍摄日期、指北针和地标连线，分开判断各镜头。 | [厂商图层曾更新](https://viewpoints.dji.com/blog/geo-system-update)，无法由当前显示证明当时的飞行状态、许可或与另一架飞机同一时刻在场。 |

**海陆侧与时间的用法**　BV1jC4y1273L 中，先用翼尖和机号残字筛选飞机，再回放拍摄日航迹，核对左右舷的海陆分布与海岬弧度。将回放的 UTC 换算到相机时区后，时间也与照片相符。这是原片验证，不能由一条今天的同号航线替代。跨国飞行要留出相机仍用出发地时区的可能。拍摄地表相对飞机有斜距，海岬坐标不能直接记成飞机坐标。

**注册号不可读时**　可在 [Google Earth](https://earth.google.com/web/) 里旋转舷窗夜景的路网，划出连续灯带被山遮断的位置，查港湾、湖岸、双隧道或人工渠。低空机影可沿跑道两端核对扇形轨道、厂房和水塘。影子会偏离飞机垂足，视场里出现跑道编号也不能独自证明起降方向。

### 读取某一时刻的飞机位置

知道注册号和大致时刻时，可用 [Lightpanda](setup.md#用-lightpanda-读网页) 从 airplanes.live 直接读数，不必看地图。

```sh
export LIGHTPANDA_DISABLE_TELEMETRY=true
lightpanda fetch --dump markdown --dump-selector '#selected_infoblock' --wait-ms 40000 \
  --wait-script '/\d/.test((document.querySelector("#selected_position")||{}).textContent||"")' \
  'https://globe.airplanes.live/?icao=780933&showTrace=2023-11-02&endTime=06:44'
```

示例是 B-6886。输出 `Time` 为不晚于 `endTime` 的最后一个记录时刻，另有坐标、高度、地速和航向，日期与时刻均为 UTC。`Time` 与所给时刻相差较大时，中间可能断线。等待超时且位置为 `n/a` 时，可能是该时刻前没有记录，也可能是网页没加载完，换个时刻再试。坐标是飞机位置，不是画面里的地物。

## 跑道、磁航向与太阳

通常跑道端号是从该端进近时的磁航向取最近的十度，01–36，北写作 36。反端相差 18，L、R 互换，C 保持。多条平行跑道、地方命名、磁差变化与历史重编号可能例外。[FAA 标线说明](https://www.faa.gov/air_traffic/publications/aim_html/chap2_section_3.html)可核定义。正北卫星图和太阳方位按真北。按候选地与日期查 [NOAA 磁偏角](https://www.ngdc.noaa.gov/geomag/calculators/declinationForm.shtml)，东正西负，`真航向 = 磁航向 + 磁偏角`，按 360° 取模。

```sh
python3 scripts/runway.py number 02R --declination -5
python3 scripts/runway.py heading 165 --error 20
python3 scripts/runway.py heading 2 --true --declination 3 --error 5
```

- `number` 给名义磁航向及反端。例中 02R 约 20°，对向 20L，假设磁偏角 −5°，真航向约 15°。
- `heading` 默认输入磁航向。`--error` 为单侧误差度数，另外计入编号舍入的 ±5°，边界并列保留。样例 165° ±20° 包含 14–19，对向为 32、33、34、35、36、01。`--true` 需要磁偏角，2° 真航向减 3° 得 359° 磁航向，最接近 36。
- **低太阳和侧向飞机**（BV1YxsUe2EJr）可用 [sun.py / SunCalc](environment.md#日照暮光与反推--sunpy) 在不同日期分别试朝东的晨景、朝西的暮景。飞机若在最后进近且近似横穿视线，可把镜头方向左右约 90° 当作跑道轴的初猜。画出弯路、路口相对轴线的两套象限。透视、相机偏转、侧风和转弯都会影响读数，不能把机身在画面中的倾斜角当作罗盘读数。用实景核黄网格、灯杆、厂房和弯道。

- **火车窗外几乎不动的飞机**（BV1vy4y1t7cR）片中由此假设进近方向与铁路大致平行，在布鲁塞尔机场东侧找到牧场、房屋与铁路的组合。用 `runways` 和铁路两层一起看，铁路走向与跑道轴相差大的机场往后排。飞机尚未对准跑道、镜头跟拍或距离太远时不成立。片中的航班号和车次没有完整验证。

## 批量筛候选机场

[OurAirports 数据](https://ourairports.com/data/)提供全球 `runways.csv` 与 `airports.csv`。已有本地表时可直接计算，不会自动联网下载。也可在 Excel 或 LibreOffice 按 `airport_ident` 与机场表 `ident` 关联，筛 `iso_country`、机场类别和区域。参见[字段表](https://ourairports.com/help/data-dictionary.html)。

```sh
python3 scripts/runway.py filter runways.csv 165 --error 20 --prefix Z
python3 scripts/runway.py filter runways.csv 165 --error 20 --prefix Z --magnetic
```

默认按任一端 `le_heading_degT` / `he_heading_degT` 的**真航向**匹配。`--magnetic` 改从两端 `le_ident` / `he_ident` 的编号估算磁航向。结果给机场、相符端、表中可用的端点和长度（英尺），跳过已标关闭的跑道，`skipped_ends` 表示无法判读的端数。代码前缀 Z 只是粗筛，不能等同国别。若只知道无向轴且表里缺一端，再按相反方向试一次。

中国民航机场可到 [FR24 机场目录](https://www.flightradar24.com/data/airports)按国家检索。小范围用 [Overpass 的 runways 模板](overpass.md)，再核照片年代的卫星图。旧视频所用的英文 R/W 表原站仍未确认。
