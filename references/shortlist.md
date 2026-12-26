# 记候选、比候选 · shortlist.py

手上有好几个可能的地点，线索又互相打架，可以把它们记下来，算一算谁更站得住。只有一两个地点、一眼能分清时用不着。只用 Python 自带功能，不联网，记录存在一个 JSON 文件里（默认 `shortlist.json`，用 `-b` 换）。

## 试一遍

最后得出甲镇 8 分、乙镇 −3 分。

```sh
B=shortlist-demo.json
python3 scripts/shortlist.py add 甲镇 --at 30.1 110.2 -b $B
python3 scripts/shortlist.py add 乙镇 --at 31.4 111.0 -b $B
python3 scripts/shortlist.py clue 桥墩 --text "照片里的桥有五个墩" --kind seen --strength 2 \
  --ref https://example.org/bridge --support 甲镇 -b $B
python3 scripts/shortlist.py clue 店名 --text "招牌的区号不是乙镇的" --kind read --strength 1 \
  --ref https://example.org/sign --against 乙镇 -b $B
python3 scripts/shortlist.py rank -b $B
```

## 能做什么

- **放进候选**　`add` 加一个点（`--at 纬度 经度`）、一片范围（`--bbox 南 西 北 东`）或只有名字的地方，`--parent` 指明属于哪个省市。`import` 读其他脚本输出的 JSON、CSV、GeoJSON，`--top 20` 只取前几个，原来写着“未定”的和误差范围会一起带过来。
- **记线索**　`--kind` 写它怎么来的：`seen` 亲眼对上，`read` 读到的字，`computed` 算出来的，`inferred` 推断。`--strength` 1 弱、2 中、3 强。`--ref` 写文件或网址。线索可以挂在省市上，下级一起算，下级自己有说法时听下级的。
- **还没查的事**　`ask 桥墩数 --text "桥有几个墩" --expect 甲镇=5 乙镇=3`。`rank` 的 `next` 会把最能分开前几名的事排在前面，只是建议。
- **排除**　`exclude` 要写理由和依据，`restore` 可以撤回。一片范围只看了一部分时不让排除，用 `--checked 南 西 北 东` 写明看过哪里，看满 95% 才行。能一次否定整片的依据（例如全省都没有这种车牌）加 `--whole`。编号删掉重建，或用 `--replace` 换了地点，旧的排除和查看记录不再算数。
- **查漏**　`check` 列出从没看过的候选、没用上的线索、只靠推断被压低的候选、找不到的证据文件。用 `look` 记下“看过了”。
- **导出**　`export --format csv`、`geojson`、`kml`，或 `md`，后者直接是答案文字：首选、备选、排除理由、还缺什么。

## 分数怎么来

一条线索的分数是强度乘以来路：亲眼对上 4，读到或算出 3，推断 1，反对就减。同一来源对同一候选只算最重的一条支持和一条反对，推断加起来最多加减 3 分。

`evidence` 逐条列出加了几分、为什么没加，可以自己加一遍。前两名相差不到 4 分，或者去掉推断就不再领先时，写明分不开，不给首选。

## 要当心

- 权重是人定的，不是概率。分数高只说明记下来的证据偏向它，漏记的线索不会算进去。
- 同一来源默认按文件或网址判断。两个网站转载同一篇文章时，用 `--source` 写成同一个名字，否则会算两次。
- “看过的范围”按面积算，几块分开的都要看到。画得再满也不等于看得仔细。
