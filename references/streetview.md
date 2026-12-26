# 街景批量取图与比对

`streetview.py` 列出附近的街景和拍摄年月，取出指定朝向的画面，在本机按与照片的相似程度排序，拼成一页来看。适合手里已有几个点、一条路或一批候选，想先看最像的几张。照片只在本机比，不上传。

## 哪些平台能自动取图

| 平台 | 做法 |
|---|---|
| Panoramax | 直接取图，不要密钥。法国最密，欧洲其他地方零散 |
| Mapillary | 直接取图，要用户自己申请免费密钥，设成环境变量 `MAPILLARY_TOKEN`。全球众包，中国大陆很少 |
| 百度、腾讯、高德、Google、KartaView | 只给链接。前四家的条款不许批量存图，KartaView 没核到接口条款 |

国内多半要走“链接手动看，存几张图再比”这条路，见[手工存的图](#手工存的图也能比)。截图存图前自行确认平台条款。依据见 `sources` 命令。

## 列点、取图

```sh
python3 scripts/streetview.py links --point 31.23 121.47 --heading 90 --years 2015 2019
python3 scripts/streetview.py list --point 45.1876 5.7236 --radius-m 40 --years 2024 2025 -o points.json
python3 scripts/streetview.py fetch points.json --look-at 45.1880 5.7236 -o views --max-images 6
```

- **`links`**　离线，不取图。坐标都已带上，朝向和年份只有部分平台的链接能带，其余写在说明里手动转。
- **`list`**　`--point` 可重复，也可用 `--sites 候选.csv`（表头 `lat,lon`，可加 `name`）或 `--route 路线.geojson`。`--years`、`--months` 挑年份和季节。`--format geojson` 或 `kml` 可放进地图。只用标准库。
- **`fetch`**　`--look-at` 让每张都朝向同一个地物，`--heading` 指定一个或几个真方位，都不给就把全景均分成 `--around` 张。`--fov`、`--pitch` 控制视场角和俯仰。非全景的照片转不了向，差得太多会跳过。
- **清晰度**　`--quality thumb` 每张约 35 KB，全景只有正前方约 90°，适合大批初看。默认 `sd` 约 0.35 MB。`hd` 只下需要的切片，一个朝向约 0.5 MB。
- **流量**　先加 `--dry-run` 看要请求什么。`--max-mb` 到量就停，`--offline` 只用缓存。遇到限流、拒绝或验证页，整批停下，已取的保留，原因写在 `stopped`，不要绕过。

本地 2:1 全景用 `crop pano.jpg out.jpg --heading 120 --pano-heading 85` 裁，`--pano-heading` 是全景正中一列的真方位。

## 比对、拼页

取图和比对需要 NumPy 与 `opencv-python-headless`，拼页另需 Pillow。

```sh
python3 scripts/streetview.py compare photo.jpg views --region 300 80 900 420 -o result.json
python3 scripts/streetview.py sheet result.json -o page.jpg --dots
python3 scripts/streetview.py pair result.json --rank 1 -o lines.jpg
```

- **`--region X Y 宽 高`** 只比这一块，例如只比楼。`--exclude` 去掉树、车、水印。都用原图像素，可重复。
- **`score`**　对上的点碰巧排得这么整齐的可能性，取负对数。8 分以上算几何对得上，2 分以下看不出来。拿不同城市的 2,509 对图试过，没有一对到 2 分。
- **`by_site`**　每个候选点最好的一张。
- **`pair`**　把对上的点连线。**线要落在楼、墙、窗上才算数**，落在车、树影、路面标线、连锁店招牌上的不算。

### 手工存的图也能比

把截图放进一个文件夹，`compare` 直接指向它。想在拼页上显示坐标和年月，另写一个 CSV，用 `--meta` 传入，表头 `file`，可加 `lat,lon,heading,date,source,credit,license,page`。截图先裁掉界面和水印，否则图标之间会互相对上。

## 会错在哪里

- **分数低不能排除地点。** 季节、年份、车道、朝向、逆光和遮挡都会让匹配变少。全部低于 2 分时名次接近随机，要换朝向、换年份，或自己看图。
- **分数高也可能认错。** 同款楼、同一街块对称的另一个楼角，实测拿过 42 分。
- **相邻点分不开。** 同一条街前后十几米几乎同分，它能找到街段，给不出精确机位。机位用 [pose.py](camera.md#远近景联合解算--posepy)。
- **来源的坐标和朝向会错。** 20 组实测里，一组朝向反了约 180°，一组坐标偏了一个路口。`--look-at` 和 `--tolerance` 信的是登记值，漏掉时改用 `--around` 环看。
- **树多、逆光、夜景基本无效。** 提高清晰度也救不回。

20 组不同日期的真实街景里，同一处排第一 15 组，前三 19 组，12 组既排第一又到 8 分。公开使用取回的图要署名、注明许可和裁剪，人脸和车牌不要去还原。
