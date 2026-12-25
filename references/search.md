# 识图与实拍

## 上传之前

上传范围按 [SKILL.md](../SKILL.md#开始前问一次) 里用户的选择。同意识图网站不等于同意公共图床：先传到 pomf、tmpfiles、catbox 之类再把链接交给识图引擎，会留下任何人可访问、通常无法撤回的地址。结果页和链接参数也可能含私密信息。

获准后用 [prepare.py](setup.md#局部与镜像--preparepy) 裁掉人脸、车牌、住址和票据，看过副本再传。没有授权时，残字、物件描述和公开的地标照片照样能做文字检索。自带脚本里只有 `reverse.py` 会上传图片，而且要加 `--upload`。

## 批量识图 · reverse.py

把几块裁图一次交给 360 识图和 Yandex，收回相似图和推荐词。需要 FFmpeg，`--sheet` 另需 Pillow。

```sh
python3 scripts/reverse.py photo.jpg --out search1 --crop rock 900 300 240 320 --crop tower 200 150 180 400 --whole
python3 scripts/reverse.py photo.jpg --out search1 --crop rock 900 300 240 320 --crop tower 200 150 180 400 --whole --sheet --upload
```

第一条不联网，只在 `search1` 里生成裁图，先看有没有人脸、车牌。获准后再跑带 `--upload` 的第二条。裁图会去掉元数据，太小的自动放大。`--grid 3x2` 均匀切块。给了裁图就不会传整张图，除非加 `--whole`。

- **`leads`**　先看这一项。既是推荐词、又写在结果标题里的地名，一般几十个，逐个对照画面。出现次数多不等于更可能，泰山、嵩山这类名山的照片本来就多。正确地点也可能不在这里，没有合适的再看 `places`。
- **`places`**　按省市列出结果里出现过的地名，只出现一次的也在。`石牛山 rock#20 推荐词` 表示它在 rock 裁图的第 20 条，也出现在推荐词里。省市取自同一条标题，只作提示，先按已有线索挑省市，再看那一组的名字。
- **`keywords`**　网站给每块裁图的推荐词，常直接带地名。
- **`sheet`**　缩略图拼页，左上角数字是名次，对应 `results.json` 里的来源网页，适合快速找同一块石头、同一栋楼。
- **`places.csv`**　全部地名、例句和网址。外文标题不拆地名，直接看 `results.json`。

一块裁图约十几秒，四块约一分钟。Yandex 每块只取首页 40 条，翻页要验证码。遇到验证码或拒绝就停用那一家，`error` 会写明，不能当作“没有相似图”。Google 要求验证码，百度和必应拒收直接上传，这三家在浏览器里手动用。

**它对形状独特的东西有效，对普通风景作用不大。** 三张已知答案的照片里，有石柱的那张直接给出山名，盘山公路和索道俯瞰都没搜出来。没命中就换入口，不要在相似山景里硬选。

## 普通风景怎么搜得更深

山、海、树林的同一处照片可能就在结果里，只是排得靠后。

- **按局部分别搜**　石柱、左边的山峰、一段山脊、一栋楼各裁一张，再加整图，各家再搜一遍，结果差别很大。
- **往后翻**　每张裁图尽量翻到底，360 大约到一百条。实测一张岩峰照片，写着正确地名的那张在石柱裁图里排第 22，在峰顶裁图里排第 46，整图翻到第 80 条也没有。
- **先收地名，再看图**　标题、推荐词和来源页里的地名抄成一张表，只出现一次的也留着，补进[候选名单](candidates.md)。上面那张照片，石柱裁图的首页推荐词里就有正确地名，当时没人留意，四十分钟后才靠翻页找到。
- **没写地名的同款也有用**　拿同一块石头、同一栋楼的无名照片再去搜，角度和季节不同，可能搜出有名字的一张。
- **看不过来时**　缩略图拼成一页快速扫，装了图像特征模型也可按相似度排序，再人工看前几十张。
- **核对不变的细节**　岩石的裂缝和缺口、层理、窗格、山峰的左右顺序不随季节变，树色、云和光线会变。

## 识图与文字入口

| 入口 | 怎么用 | 怎么核 |
|---|---|---|
| [Google Lens](https://lens.google.com/) / [Google 图片](https://images.google.com/) · 全球 | 框选桥塔、弧楼、雕塑或远处双洞，再试保留河谷、两岛和桥的宽框，配城市名或当地语关键词 | 分清同一文件、同一地物的不同角度与形状近似。点来源页读图注，不把结果标题当拍摄点 |
| [百度识图](https://graph.baidu.com/) / [百度图片](https://image.baidu.com/) / [夸克](https://www.quark.cn/) · 中文 | 换成只含灯杆徽标、桥身、窗框或楼顶残字的裁图。玻璃幕墙加一份水平翻转图，侧拍试透视校正 | 相册标题往往是楼盘或景区，命中的楼可能在街对面 |
| [Yandex Images](https://yandex.com/images/) · 全球，俄语资料 | 其他引擎只返回通用风景时，换裁框和当地拼写再试 | 多站转载同图仍只算一个来源 |
| [Bing 图片](https://www.bing.com/images/) · 全球 | 相机图标可拖入、粘贴或给图片地址，见[说明](https://support.microsoft.com/en-gb/bing/using-bing-visual-search)，可框选局部 | 商品卡和相似缩略图可能只认出了物件 |
| [360 识图](https://st.so.com/) / [360 图片](https://image.so.com/) / [搜狗图片](https://pic.sogou.com/) · 中文 | 360 按页面上传或输入网址。搜狗没有相机按钮时改搜地名、景物加“实拍” | 入口随地区、设备、登录变化。上传失败、验证码或没加载出来，都不能记为“没有相似图” |
| [百度](https://www.baidu.com/) / [Google](https://www.google.com/) / [百度百科](https://baike.baidu.com/) / [维基百科](https://www.wikipedia.org/) / [百度知道](https://zhidao.baidu.com/) | 搜 `城市 残字1 残字2`、`旧地名 1990年代 高楼`、`县名 安置房 竣工`，或桥型、地标、牌照代码。少见完整词加引号，`site:` 限域名 | 空格只是分词。摘要、AI 答复和百科可提供异名，回到原发布机构查年份与配图 |
| [Google 翻译](https://translate.google.com/) / [百度翻译](https://fanyi.baidu.com/) | 路牌保留原文、重音和音译，搜地名加当地词，如 `playa puerto deportivo atardecer` | 翻译可能把专名变成普通词 |
| [Photoshop](https://www.adobe.com/products/photoshop.html) / [prepare.py](setup.md#局部与镜像--preparepy) · 离线 | 暗部提亮看桥索，调对比度看楼层，把倾斜立面拉回正视，以透明图层旋转草图 | 提亮会放大噪声，透视操作会改变几何。保留原图，不用生成式补字或补景 |

## 找到地图上缺失的实拍

- **窗边机位和楼层**　酒店或民宿相册搜“窗外景观”“眺望远景”，大众点评查网友实拍。同朝向、已知楼层的窗景，可用近处路缘与远处屋顶的高低和遮挡，复核 [camera.py](camera.md#由已知距离估拍摄高度) 的高差。分清客房、大堂和屋顶平台。
- **短视频与同城**　[抖音](https://www.douyin.com/) 搜“地名 + 视角或设施”，如“东海大桥 桥下”“某高速 行车记录 第几出口”。可用“最新发布”“半年内”看近期状况，没有该档就按年月和地点页找，也可切同城。旧照搜“老街、怀旧、拆迁前、从前、航拍”加年份。发布时间不等于拍摄日。
- **图文与长视频**　[小红书](https://www.xiaohongshu.com/explore)、[美篇](https://www.meipian.cn/)、[哔哩哔哩](https://search.bilibili.com/)、[西瓜视频](https://www.ixigua.com/)、[快手](https://www.kuaishou.com/) 有旅行相册、徒步全程、火车车窗、道路实录和工程航拍。按拍摄方向找连续片段，换前后帧看铭牌或护栏。经授权的同组照片可补参照。公开评论和发布属地只作线索，引用时省略个人资料。
- **本地公告与影视**　[搜狗微信](https://weixin.sogou.com/) 或微信内搜 `公园名 年份 花会`，按届次比临时布景。[豆瓣电影](https://movie.douban.com/) 用残缺片名与片长找剧，再看同一镜头、片尾鸣谢与场记，拍摄地和剧情地可以不同。查到[网易](https://www.163.com/)、[搜狐](https://www.sohu.com/)、[百家号](https://baijiahao.baidu.com/)的转载时追原报道。
- **楼盘与建筑**　大陆查[楼盘网](https://www.loupan.com/)、[链家](https://www.lianjia.com/)、[贝壳](https://www.ke.com/)、[安居客](https://www.anjuke.com/)和 [58 同城](https://www.58.com/)，搜候选区或街对面楼盘，看周边配套、外景和在建进度。香港用[中原地产](https://hk.centanet.com/findproperty/zh-hk)按屋苑核楼龄和立面。海外查 [ArchDaily](https://www.archdaily.com/)。避开样板间、渲染图和借景宣传。
- **酒店与景点**　[携程酒店](https://hotels.ctrip.com/)、[携程攻略](https://you.ctrip.com/)、[去哪儿](https://hotel.qunar.com/)、[美团](https://www.meituan.com/)、[大众点评](https://www.dianping.com/)和 [Tripadvisor](https://www.tripadvisor.com/)，搜地标两侧和能远望目标的酒店，按“有图/视频”、住客实拍和年月看路灯、窗向、栏杆和对岸天际线。宣传照可能拍在楼外，评论里也会夹带别处风景。wee旅原页未定位，可查[携程同类项目页](https://you.ctrip.com/sight/wanning846/118677625.html)。
- **海外行业线索**　[PADI 潜店目录](https://www.padi.com/dive-shops/)按国家或城市查。招牌显示的可能是认证组织而非店名，从数家同行所在街道核转弯、屋檐和路缘石。
