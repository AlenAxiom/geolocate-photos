---
name: geolocate-photos
description: 根据照片、截图、街景或视频帧推断拍摄地、拍摄方向与时间，核验候选位置。适用于“这是哪里”“找拍摄地”、图片迷踪、GeoOSINT、GeoGuessr 或图寻类问题，涵盖中国城景、山海旧照、道路桥梁和机窗航拍。
metadata:
  version: "1.11.0"
---

# 照片地理定位

区分相机位置与画面中的地物位置，保留能区分相似地点的细节。若题目限制移动、联网或识图，沿用题目规则。

## 开始前先问用户

在本机看图和检查环境可以先做。联网查证或安装任何东西之前，把下面几问合并成一次提问，等用户答复。任务里已经说明的不再重复问，同一任务沿用已有答复。

**1. 是否允许上传图片来搜图？**

- **不上传**　照片只在本机处理，改用文字检索、地图和本地工具。
- **仅识图网站**　可在识图网站的页面里直接上传，图片会交给该网站，但不经过公共图床。
- **也可用公共图床**　会生成任何人可打开、通常无法撤回的公开链接。

原图、裁剪、截图和去除元数据的副本都算图片。说明打算用哪些网站，只按用户选定的范围上传。

**2. 是否补齐运行环境？** 先运行 `python3 scripts/terrain.py check`，告诉用户缺什么、影响哪些功能。什么都不缺时省去此问。

- **全部补齐**　装齐所有可选依赖，含 NumPy、Rasterio、Pillow、osmium、FFmpeg、ExifTool 和 Lightpanda。
- **仅必要**　只装这张照片实际用得上的，用到时再装，并说明装了什么。
- **不补齐**　不安装任何东西，用标准库和现有工具，说明因此受限的功能。

**3. 是否允许用 Computer Use 打开浏览器？** 普通网页先用 [Lightpanda](references/toolbox.md#用-lightpanda-读网页)，不需要此项许可。GBIF 网页、JetPhotos、Planespotters、Tripadvisor 和 PADI 会拦下它，[航迹地图](references/aviation.md#飞机身份与航迹)需要 WebGL，这些在浏览器里通常能打开。当前环境没有 Computer Use 或类似的浏览器操作能力时省去此问。

- **允许**　新开一个窗口，只搜索和阅读，用完关闭。不碰已有标签页，不登录、不下单、不提交表单，遇到验证码就停下交给用户。
- **不允许**　跳过这些网站，用能直接访问的来源代替，并说明少查了什么。

**4. 有没有 IP 信息，或者同组照片？** 例如发图平台显示的 IP 属地，或同一次拍的其他几张。有就直接给，没有也照常进行。

- **IP 信息**　只用来决定先查哪里。发图人可能在外地，也可能用了代理，不用它排除地点。
- **同组照片**　前后几张常带有这一张没有的字、路牌或远山，也能帮着定时间。是否上传同样按第 1 问的答复。

只用用户主动给的信息，不去查发图人的主页。

Python 库装进独立虚拟环境，不改动系统 Python，命令见[依赖与入口](references/toolbox.md#依赖与入口)。用户没有答复或当前会话无法提问时，按“不上传”“不补齐”“不允许”和“没有”继续，并在结果中注明。作为受派发的会话运行时，向派发者询问。

## 按线索选工具

| 手头的线索或难点 | 可用的工具和材料 |
|---|---|
| 还不知道在哪一带，候选太多，或查了一轮全部落空 | [从零到候选名单](references/narrow.md) 列出各种入口、适合的照片和对应工具，含俯视草图、名单排除，以及把一个地区的同类地点列全的办法 |
| 字太小、疑似镜像、原图含 GPS | [本地工具](references/toolbox.md)的 `prepare.py`、`exif.py`，裁剪、翻转、提亮或只读元数据 |
| 远山天际线、只有山形轮廓 | [horizon.py](references/toolbox.md#horizonpy) 用 `profile` 算 DEM 仰角和距离，`extract` 取剪影，`match` 搜朝向和视场角、给机位排序并叠图 |
| 只有大致范围，或候选散在水边、道路、索道上 | [scan.py 与 sites.py](references/scan.md) 按网格、分类水体、GeoJSON 或坐标表批量比山形，可同时比远近好几层山脊，可续算、并行、分组看排名、换高程源。照片里有路时，可先按弯道和路两侧高低[筛路段](references/scan.md#照片里看得见路先按路况筛) |
| 能看到几台风机、几根烟囱或水塔，但不知道在哪 | [landmarks.py](references/landmarks.md) 用它们的横坐标和像高比整片区域的点位表，反查机位、朝向和焦距，可沿道路查、可混用不同类别 |
| 能量出同一排输电塔的位置或像高 | [towers.py 与 powerlines.py](references/towers.md) 用三座以上的横坐标搜离线 OSM 线路，比较塔位、机位、朝向、焦距和逐塔残差 |
| 已知大致在哪，手里有远山，还有近处能在地图上量到坐标的房角、塔或道路 | [pose.py](references/pose.md) 把远近各类观测一起解，求机位、朝向、俯仰、滚转和视场角，并逐组去掉看机位稳不稳 |
| 从地标像素推机位和楼层 | [camera.py](references/toolbox.md#camerapy) 用 `pixel` 换算真方位，`calibrate` 标定镜头，`resect` 后方交会，`height` 估高差。可查[酒店窗景](references/maps.md) |
| 楼群左右、远近共线、两条已知方位 | [geo.py](references/toolbox.md) 用 `view --fov --width` 预测横坐标，`align` 延长共线，`intersect` 求交，`distance` 量距 |
| 太阳靠近山脊、可量影长或知道时刻 | [sun.py](references/toolbox.md) 用 `at` 核太阳方位，`events` 查晨昏，`times`、`latitudes` 反推时间或纬度 |
| 多种地物相邻，如高铁桥跨高速、岸边有风机 | [Overpass 查询](references/overpass.md)，10 个模板，`overpass.py` 执行、筛交点、导出 GeoJSON 或 KML，默认服务器连不上时按报错提示加 `--endpoint` 换亚洲备用。都连不上或要查整省时，用 [osm_extract.py](references/overpass.md#服务器都连不上) 读离线包 |
| 底图错位、卫星图量点、想看另一日期的水位或云雪 | [maptiles.py 与 imagery.py](references/imagery.md) 拼图、像素与坐标互查、WGS84 与 GCJ-02 对照，查 Sentinel-2、JRC 与逐日影像 |
| 中国街景、反向识图、房产或旅行相册、社交实拍 | [地图与图像来源](references/maps.md)，含识图上传入口、时光机、搜索词和坐标系。普通风景搜不到时，看[怎么搜得更深](references/maps.md#普通风景怎么搜得更深) |
| 网页内容靠脚本加载，直接抓取是空的 | [Lightpanda](references/toolbox.md#用-lightpanda-读网页) 无界面打开网页并输出 Markdown，可读携程航班时刻、机队列表和指定时刻的飞机位置 |
| 山脊、海岸、植被、云雪、季风 | [自然环境与专题数据](references/environment.md)，含模拟地平线、历史云图、气象与物种记录 |
| 机翼、飞机姿态、跑道或航迹 | [航空工具](references/aviation.md)，查机队和回放，用 `runway.py` 换算磁航向、筛机场 |
| 没有明确地名，或多条证据冲突 | [按可见物查线索](references/clues.md)和[误判与反例](references/evidence.md) |
| 想找相似题或辨认片中的工具 | [地图侦探的 57 个案例](references/cases.md)，含推理方法和验证边界，[原站核对记录](references/sources.md)区分已确认和替代入口 |

命令相对技能目录运行，`python3 scripts/脚本名.py --help` 看参数，`python3 scripts/terrain.py check` 查[可选依赖](references/toolbox.md)。说明各候选的支持和反对证据、实际来源及误差。仅能辨认区域时，给出区域和有区分力的待查细节。

涉及普通个人的住处或活动地点时，只说明片区或核验方法，省略能够识别个人的资料、精确机位和行程。不要用来跟踪、骚扰个人或公开敏感地点。用户允许上传后，仍要留意人脸、票据、车牌和元数据，优先用裁好的局部副本。
