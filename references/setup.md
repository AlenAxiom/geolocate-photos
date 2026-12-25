# 环境与图片处理

需要 Python 3.9 以上，脚本多数只用标准库，默认输出 JSON。`python3 scripts/terrain.py check` 离线列出当前解释器缺什么，`missing` 写明各影响哪些功能。

| 可选依赖 | 用在哪里 |
|---|---|
| NumPy | 必需：[landmarks.py](landmarks.md)、[layout.py](layout.md)、[pose.py](camera.md#远近景联合解算--posepy)、[多层山脊](ridges.md#远近几层山脊一起比)、[interval.py](interval.md)、[satrank.py](satrank.md)、[stars.py](stars.md) 自动认星、[inview.py](inview.md) 的建筑遮挡和并行。其他山形比对和 `towers.py` 有它更快 |
| Rasterio，连同 NumPy | Copernicus 高程、GeoTIFF、分类水体、Sentinel-2 切片和植被指数 |
| Pillow | PNG 拼图、识图缩略图拼页、小区候选拼图。连同 NumPy 可从照片里找星点和成排的柱子。[proof.py](proof.md)、[satrank.py](satrank.md) 必需 |
| RapidOCR 和 onnxruntime | [readtext.py](readtext.md) 读字。macOS 自带读字，装了会两个一起用，竖排招牌和街景更好。两个库要一起装，单独下载连同依赖约 90 MB，韩文另下约 13 MB |
| PyArrow，连同 NumPy | `layout.py fetch` 取建筑轮廓 |
| opencv-python-headless，连同 NumPy | [streetview.py](streetview.md) 取图、裁全景和比对。拼页另需 Pillow。列点和生成链接不用装 |
| osmium 4 以上 | 读 `.osm.pbf` 离线包 |
| FFmpeg | `prepare.py` 和 [reverse.py](search.md#批量识图--reversepy) |
| ExifTool | 更完整的元数据，没有时用内置解析 |
| SigLIP 2 模型，约 1.5 GB | [satrank.py](satrank.md#模型) 用文字或参考图排卫星图。用户同意后运行 `python3 scripts/satrank.py fetch-model siglip2 --yes`，默认从国内的魔搭下载 |
| Lightpanda | 读靠脚本加载的网页 |

## 补齐环境

按 [SKILL.md](../SKILL.md#开始前问一次) 里用户的选择办。

- **全部补齐**　Python 库约 160 MB，Lightpanda 约 90 MB，按 macOS 的安装包算。不含 1.5 GB 的 SigLIP 2 模型，那个另问。库装进固定的缓存目录，不改动系统 Python，以后的任务接着用，已装好的不会重下。之后用这个环境里的 `python` 代替示例里的 `python3`。Python 升级后打不开了，就删掉这个目录重建。

  ```sh
  GEO_ENV="${XDG_CACHE_HOME:-$HOME/.cache}/geolocate-photos/env"
  [ -x "$GEO_ENV/bin/python" ] || python3 -m venv "$GEO_ENV"
  "$GEO_ENV/bin/python" -m pip install numpy rasterio pillow pyarrow 'osmium>=4' opencv-python-headless rapidocr onnxruntime
  "$GEO_ENV/bin/python" scripts/terrain.py check
  ```

  Windows 在 PowerShell 里运行：

  ```powershell
  $GeoPy = "$HOME\.cache\geolocate-photos\env\Scripts\python.exe"
  if (-not (Test-Path $GeoPy)) { py -3 -m venv "$HOME\.cache\geolocate-photos\env" }
  & $GeoPy -m pip install numpy rasterio pillow pyarrow 'osmium>=4' opencv-python-headless rapidocr onnxruntime
  & $GeoPy scripts\terrain.py check
  ```

  macOS 上只读清楚的横排字，可以去掉最后两个库，少下约 55 MB。

  其余几项会装到系统里，需要管理员权限时先告诉用户。macOS 用 `brew install ffmpeg exiftool lightpanda-io/browser/lightpanda`，Debian 或 Ubuntu 用 `sudo apt install ffmpeg libimage-exiftool-perl`，Lightpanda 在 Linux 按[官方说明](https://lightpanda.io/docs/open-source/installation)，Windows 走 WSL2。
- **仅必要**　用到时再装进同一个环境，安装那行只留用得上的包，并说明装了什么。大约 PyArrow 40 MB，OpenCV 26 MB，Rasterio 24 MB，NumPy 6 MB，Pillow 5 MB，osmium 1 MB。临时跑一次也可以用 `uv run --no-project --with numpy --with rasterio --with pillow python scripts/terrain.py check`，把末尾换成要用的脚本。可选库对 Python 版本的要求可能更高。
- **不补齐**　不运行安装命令，也不用 `uv run --with`，它同样会下载依赖。说明因此受限的功能。

## 原图元数据 · exif.py

```sh
python3 scripts/exif.py photo.jpg
python3 scripts/exif.py --builtin photo.jpg
```

优先调用 [ExifTool](https://exiftool.org/)，没有或失败时用内置解析，支持 32 MiB 以内的 JPEG、经典 TIFF、PNG eXIf 和 WebP 常用字段，不解读 HEIC、完整 XMP 和厂商数据。Windows 也可看文件属性的“详细信息”。

- `Orientation` 是像素显示方向，`GPSImgDirection` 才可能是镜头方向，M 为磁北，T 为真北。
- `DateTimeOriginal` 可能缺时区，GPS 时间通常是 UTC，与上传时间分开看。留意坐标 0,0 的占位。
- 元数据能被复制、删除或伪造。坐标与气候、水系、山形冲突时保留矛盾另查，不要用“附近可能有绿洲”糊弄过去。空字段也不说明照片造假。输出可能含敏感坐标。

## 局部与镜像 · prepare.py

```sh
python3 scripts/prepare.py photo.jpg sign.png --crop 210 60 350 150 --gamma 1.4 --scale 3
python3 scripts/prepare.py photo.jpg mirror.png --hflip --brightness 0.06 --contrast 1.1
python3 scripts/prepare.py clip.mp4 frame.png --time 12.5
```

依赖 [FFmpeg](https://ffmpeg.org/download.html)，只读本地文件，只写新文件。裁剪从画面左上角起，依次是 X、Y、宽、高，处理顺序为裁剪、翻转、调光、放大。副本会去掉常见 EXIF 和文本块，画面本身仍可能暴露隐私。

提亮、放大和透视矫正都补不出原本没有的笔画。朝向和相对位置用原图判断。

没有照片又想试跑命令，可以生成一张 1200×800、边界在第 400 行的黑白剪影：

```sh
ffmpeg -loglevel error -n -f lavfi -i 'color=white:s=1200x800,drawbox=x=0:y=400:w=iw:h=400:color=black:t=fill' -frames:v 1 photo.jpg
```

## 用 Lightpanda 读网页

[Lightpanda](https://lightpanda.io/) 是无界面浏览器，会运行网页脚本，再把正文输出成 Markdown，不占用用户的浏览器窗口。它默认发送遥测，示例已关闭。

```sh
export LIGHTPANDA_DISABLE_TELEMETRY=true
lightpanda fetch --dump markdown --strip-mode clutter --wait-ms 45000 \
  --wait-script '/\b([A-Z]{2}|[A-Z]\d|\d[A-Z])\d{3,4}\b/.test((document.body||{}).innerText||"")' \
  'https://flights.ctrip.com/schedule/sha.kmg.html'
lightpanda fetch --json --dump markdown --wait-ms 15000 'https://www.flightradar24.com/data/airlines/mu-ces/fleet' > fleet.json
```

网址加引号。`--wait-ms` 是最长等待，`--wait-selector` 或 `--wait-script` 等到指定内容出现，携程时刻表不加就常停在“正在为您搜索航班信息”。`--dump-selector` 只输出一块。`--json` 另给 `http_status`、`bot_challenge` 和 `error`，用来分辨真没内容还是被拦下，`bot_challenge` 认不全各家验证页，还要看状态码和正文。

| 2026-12 实测 | 网站 |
|---|---|
| 可读 | 携程航线时刻表和景点点评页、Flightradar24 的机队、单机和航班页、[airplanes.live 指定时刻的飞机位置](aviation.md#读取某一时刻的飞机位置) |
| 只能读到一部分 | 携程按日期的票价列表没有航班内容，adsb.lol、adsb.fi 和 ADS-B Exchange 未读到位置 |
| 被拦或空白 | GBIF 网页、JetPhotos、Planespotters 和 PADI 要求安全验证，Tripadvisor 返回空白 |

遇到 403、安全验证页或空白，不伪装身份，不绕过验证，也不关闭证书校验。GBIF 改用[公开接口](environment.md#植被交通统计和公开报道)，其他网站在用户允许后用 Computer Use，否则换来源并注明没查到。空白不能当作“没有记录”。
