---
name: geolocate-photos
description: 根据照片、截图、街景或视频帧推断拍摄地、拍摄方向与时间，核验候选位置。适用于“这是哪里”“找拍摄地”、图片迷踪、GeoOSINT、GeoGuessr 或图寻类问题，涵盖中国城景、山海旧照、道路桥梁和机窗航拍。
---

# 照片地理定位

按线索选用工具。区分相机位置与画面中的地物位置，保留能区分相似地点的细节。若题目限制移动、联网或识图，沿用题目规则。

| 手头的线索或难点 | 可用的工具和材料 |
|---|---|
| 字太小、疑似镜像、原图含 GPS | [本地工具](references/toolbox.md)的 `prepare.py`、`exif.py`，裁剪、翻转、提亮或只读元数据 |
| 远山天际线、只有山形轮廓 | [horizon.py](references/toolbox.md#horizonpy) 用 `profile` 算 DEM 仰角和距离，`extract` 取剪影，`match` 搜朝向和视场角、给机位排序并叠图 |
| 只有大致范围，或候选散在水边、道路、索道上 | [scan.py 与 sites.py](references/scan.md) 按网格、分类水体、GeoJSON 或坐标表批量比山形，可续算、分组看排名、换高程源 |
| 能量出同一排输电塔的位置或像高 | [towers.py 与 powerlines.py](references/towers.md) 用三座以上的横坐标搜离线 OSM 线路，比较塔位、机位、朝向、焦距和逐塔残差 |
| 从地标像素推机位和楼层 | [camera.py](references/toolbox.md#camerapy) 用 `pixel` 换算真方位，`calibrate` 标定镜头，`resect` 后方交会，`height` 估高差。可查[酒店窗景](references/maps.md) |
| 楼群左右、远近共线、两条已知方位 | [geo.py](references/toolbox.md) 用 `view --fov --width` 预测横坐标，`align` 延长共线，`intersect` 求交，`distance` 量距 |
| 太阳靠近山脊、可量影长或知道时刻 | [sun.py](references/toolbox.md) 用 `at` 核太阳方位，`events` 查晨昏，`times`、`latitudes` 反推时间或纬度 |
| 多种地物相邻，如高铁桥跨高速、岸边有风机 | [Overpass 查询](references/overpass.md)，10 个模板，`overpass.py` 执行、筛交点、导出 GeoJSON 或 KML |
| 底图错位、卫星图量点、想看另一日期的水位或云雪 | [maptiles.py 与 imagery.py](references/imagery.md) 拼图、像素与坐标互查、WGS84 与 GCJ-02 对照，查 Sentinel-2、JRC 与逐日影像 |
| 中国街景、反向识图、房产或旅行相册、社交实拍 | [地图与图像来源](references/maps.md)，含识图上传入口、时光机、搜索词和坐标系 |
| 山脊、海岸、植被、云雪、季风 | [自然环境与专题数据](references/environment.md)，含模拟地平线、历史云图、气象与物种记录 |
| 机翼、飞机姿态、跑道或航迹 | [航空工具](references/aviation.md)，查机队和回放，用 `runway.py` 换算磁航向、筛机场 |
| 没有明确地名，或多条证据冲突 | [按可见物查线索](references/clues.md)和[误判与反例](references/evidence.md) |
| 想找相似题或辨认片中的工具 | [地图侦探的 57 个案例](references/cases.md)，含推理方法和验证边界，[原站核对记录](references/sources.md)区分已确认和替代入口 |

命令相对技能目录运行，`python3 scripts/脚本名.py --help` 看参数，`python3 scripts/terrain.py check` 查[可选依赖](references/toolbox.md)。说明各候选的支持和反对证据、实际来源及误差。仅能辨认区域时，给出区域和有区分力的待查细节。

涉及普通个人的住处或活动地点时，只说明片区或核验方法，省略能够识别个人的资料、精确机位和行程。不要用来跟踪、骚扰个人或公开敏感地点。对外识图前留意人脸、票据、车牌和元数据，优先用获准分享的局部副本。
