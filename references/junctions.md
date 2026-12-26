# 按形状找路口 · junctions.py

照片里能看出路口有几条岔路、夹角多大、哪条是大路，就能在路网里筛出相像的路口。适合已经缩到一座城或几个区的时候。离线运行，只用 Python 3.9 以上。

## 直接试

先用 [overpass.py](overpass.md) 取路网（下例不到 0.5 MB），再筛。大片区域用 `osm_extract.py`。

```sh
python3 scripts/overpass.py --bbox 35.304 139.529 35.323 139.55 -o net.geojson \
  --endpoint https://ovp.dresel.systems/api-as/interpreter \
  --query '[out:json][timeout:25][bbox:{{bbox}}];(way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street)"];way["railway"~"rail|tram"];node["railway"="level_crossing"];node["amenity"];);out geom;'
python3 scripts/junctions.py net.geojson --angles 78 35 149 98 --class minor medium minor medium --kml found.kml
```

- **形状**　`--shape` 有丁字 `tee`、三岔 `wye`、十字 `cross`、错位十字 `offset-cross`、五岔 `five`、环岛 `roundabout`、铁路平交 `level-crossing`。
- **夹角**　`--angles` 从任一条岔路起，**俯视顺时针**依次写到下一条的夹角，合计 360。已知朝向时改用 `--bearings` 直接给各条的真方位，排除得更快。容差 `--tolerance` 默认每条 20 度。
- **大小和通行**　`--class` 按同样顺序写 `major`、`medium`、`minor`、`lane` 或 `any`。`--flow` 写 `both`、`in`、`out`、`oneway`、`dual`（中间有隔离）。
- **旁边有什么**　`--near amenity=fuel:80` 要求 80 米内有加油站，`--second 5 40` 要求 5–40 米内还有一个路口。地物要在取来的数据里。
- **特别条件**　错位十字用 `--offset`、`--side`，环岛用 `--diameter`，平交道口用 `--rail-angle`。
- 照片里看不清的小路可用 `--extra 1`，巷子和停车场通道用 `--include service`。
- 带隔离带的路在地图上是两条线，四个交点会合成一个路口。隔得很开时调大 `--merge`。
- 立交桥和桥下的路有时恰好画在同一个坐标上，会被当成路口。取路网时加 `--format osm -o net.json`，直接筛这份原始 JSON，就能按节点编号分开。

## 怎么读结果

`score` 越小越像。`ok` 为真表示条件全符合，`arms` 是每条岔路的真方位、路名和等级，可以拿去算朝向。没有结果时加 `--near-miss`，看哪些只差一个条件，`fails` 写明差在哪。

## 有多可靠

在巴黎、镰仓、上海浦东各取约 2 公里见方的路网，出了 15 道题：14 道的正确路口符合全部条件，其中 12 道排第 1，2 道排第 2。剩下的候选从 1 个到 49 个，普通丁字和十字最多。没找到的是一个约百米宽的五岔大路口，在地图上散成了好几个路口。

这些角度是照着地图量的。从照片里估角度会差不少：对其中按角度找的 9 道，给每条岔路加 8 度的随机误差，重复 12 次，除那个大五岔外 8 道仍次次符合，名次多在前 3，最差的一次排到第 19。**地面照片里的夹角会因透视变形**，看不准就把 `--tolerance` 放宽，多靠大小、隔离带和旁边的地物。地图漏画或画错也会漏掉，没有结果不能排除这片区域。

路网来自 [OpenStreetMap](https://www.openstreetmap.org/copyright)，ODbL 许可，分享结果时注明来源。
