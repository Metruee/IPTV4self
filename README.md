# IPTV4self

自动收集 GitHub 上仍在维护的公开直播源，**逐个实测连通性**，只把能用的流保留下来，生成自己的 m3u 播放列表。

产物：

- `output/iptv.m3u` — 全量播放列表（央视 / 卫视 / 地方 / 港澳台 / 体育 / 影视 / 少儿 / 纪录 / 新闻 / 音乐 / 其他 / 国际）
- `output/cn.m3u` — 中文精简版（去掉"国际"分组，适合只看国内频道）
- `output/report.json` — 每个上游的抓取量、存活率、分组统计
- `output/discovered.json` — 自动发现的上游（近 30 天有更新且已验证可用）

**每个频道只留一条线路**，不用在 3 条同名线路里猜哪条能用。

## 使用

订阅地址（任一播放器添加为 M3U 源）：

```
# 中文精简版（推荐）
https://raw.githubusercontent.com/Metruee/IPTV4self/main/output/cn.m3u
# 全量（含海外频道）
https://raw.githubusercontent.com/Metruee/IPTV4self/main/output/iptv.m3u
```

国内网络访问 raw 失败时，可在前面加 `https://gh-proxy.com/`。

## 它是怎么工作的

1. **发现上游**（`scripts/discover.py`）
   GitHub 搜索 `iptv m3u`、`m3u8 直播`、`电视直播源` 等关键词，只取 **近 30 天有 push 且 star ≥ 20** 的仓库；
   在仓库根目录及 `tv/ m3u/ output/ dist/ public/ playlist/ lists/ sources/ result/` 里找 `.m3u/.m3u8/.txt`，
   逐个下载并确认内容以 `#EXTM3U` 开头、条目 ≥ 10 才收录。

2. **抓取合并**（`scripts/build.py`）
   读取 `config/upstreams.json`（人工精选）+ `output/discovered.json`（自动发现），并发下载全部列表，按 URL 去重。

3. **连通性实测**
   对每个流发 `Range: bytes=0-2048` 请求，判定可用：
   - 返回内容以 `#EXTM3U` 开头 → m3u8 有效
   - 首字节 `0x47` → TS 流有效
   - `Content-Type` 为 `video/*` / `audio/*` / `mpegurl` / `octet-stream` → 有效
   同时记录握手时延。

4. **归一去重 + 分组输出**
   先把频道名归一（`CCTV4` / `CCTV-4` / `CCTV 4 高清` 视为同一台），每个频道**只保留一条线路**：
   按清晰度排序（8K > 4K > 1080p > 720p > 576p，没标清晰度的按 720p 算），清晰度相同再比握手时延，最后才看协议（m3u8 优先于裸 TS）。
   然后按下面固定的分组顺序写出 m3u，组内央视按台号排、其余按台名排。

## 分组规则

10 个大组固定顺序，"地方"和"港澳台"再按省份/地区拆成子组。**子组用纯地名做组名**（不带"地方·"前缀），
但排序仍固定在原来那一段里，按行政区划顺序排：

| 顺序 | 分组 | 收什么 |
|---|---|---|
| 1 | 央视 | CCTV1–17、CCTV5+、CCTV4K/8K 及 CCTV 系付费频道，按台号排 |
| 2 | 卫视 | 各省级卫视、凤凰、星空等 |
| 3 | 北京 / 天津 / 河北 … 新疆 | 省市县地方台，**按省份拆开**，最多 31 个省级子组；认不出归属的落"地方其他" |
| 4 | 香港 / 澳门 / 台湾 | 港/澳/台频道，**按地区拆开**，认不出的落"港澳台其他" |
| 5 | 体育 | 体育、赛事、足球、篮球 |
| 6 | 影视 | 电影、剧场、影院、剧集（含 CHC 系） |
| 7 | 少儿 | 卡通、动漫、儿童 |
| 8 | 纪录 | 纪实、探索、文化 |
| 9 | 新闻 | 新闻资讯 |
| 10 | 音乐 | 音乐频道 |
| 11 | 其他 | 组名和台名都认不出来的中文付费/点播频道 |
| 12 | 国际 | 纯外文频道，**永远排最后**，不看直接跳过 |

省级子组的判定靠台名里的地名（省名、市名、能明确归属的县名，见 `common.py` 的 `PROVINCE_KEYS`）；
遇到表里没有的县市台会落进"地方其他"，补一行地名字典就能归位。

分组判定顺序：上游 `group-title` → 认不出来再按台名关键词猜 → 纯外文台名兜进"国际" → 最后才是"其他"。
同一个台在多个组里出现时，归到顺序更靠前的组（例如 CCTV9 在央视和国际都有，最终归央视）。
子组为空时不会写进 m3u。

两个文件的划分不变：`iptv.m3u` 全量（含国际），`cn.m3u` 去掉"国际"大组、其余全留（含全部港澳台和省份子组）。
组名只是显示用的标签，排序用的是 `section + label`，所以省份子组不会因为少了前缀就跑到列表末尾。

## 目录

```
config/upstreams.json     人工精选上游
config/blocklist.json     已知零产出的上游（按 URL 片段屏蔽，抓取和自动发现都跳过）
config/direct.json        单台直链（不走 m3u，直接探测；group 指定分组）
scripts/common.py         抓取 / 解析 / 探测 / 台名归一 / 清晰度分级
scripts/discover.py       自动发现上游
scripts/build.py          合并、探测、归一去重、分组生成
output/                   产物（由 Actions 自动提交）
.github/workflows/sync.yml 每天 UTC 20:00 / 手动触发
```

## 增删上游

- 想**长期加一个源**：写进 `config/upstreams.json`，`enabled: true`。
- 想**加单个台**：写进 `config/direct.json`，`{"name": "长春综合", "url": "...", "group": "地方·吉林"}`。
  单台直链不走 m3u 解析，直接和其它流一起排队探测；`group` 只是分组提示，台名认不出来时靠它兜底。
  条目默认 `trusted: true`：**本轮探测失败也保留在列表里**（`latency=9999`、`kind=unverified`、组内排最后）。
  原因是定时任务跑在 GitHub 美国机房，河南、苏州这类只对大陆开放的 CDN 在那边会 timeout，
  但国内能播；失败的条目会列在 `report.json` 的 `unverified` 里，方便定期清理。
- 想**停掉一个源**：把它的 URL 片段加进 `config/blocklist.json` 的 `urls`。抓取和自动发现都会跳过，自动发现也不会把它加回来。
  想恢复就删掉那一行——上游配置本身不用改。

## 本地运行

```bash
cd scripts
python3 discover.py       # 可选，需要 GITHUB_TOKEN
python3 build.py
```

可调环境变量：

| 变量 | 默认 | 作用 |
|---|---|---|
| `PROBE_WORKERS` | 48 | 探测并发数 |
| `PROBE_TIMEOUT` | 8 | 单流超时（秒）|
| `MAX_PER_NAME` | 1 | 同名频道保留几条线路（1 = 每台一条）|
| `MAX_PER_UPSTREAM` | 2500 | 单个上游最多取多少条 |
| `MAX_TOTAL` | 9000 | 总探测上限 |

## 说明

- 只做**公开链接的聚合与可用性验证**，不存储、不分发任何音视频内容；版权归各源站所有。
- 直播源时效性极强，列表每天重建一次，失效源会被自动剔除。
- 部分源有地域/运营商限制，在别人网络可用不代表在你网络可用。
