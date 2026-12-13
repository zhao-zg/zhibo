# 直播频道（guoapp 模块）

把 IPTV 直播频道做成 guoapp 可用的站源：**央卫视 / 地方台 / 港澳台 / 影视** 四个分区。
频道清单在构建期全量探活，只保留当前能播的台；每条频道最多带 4 条线路，
播放失败时 App 会自动切换备用线路（最多 3 次）。

- 模块标识：`zhibo`
- 清单地址：<https://raw.githubusercontent.com/zhao-zg/zhibo/main/channels.json>
- 节目单地址：<https://raw.githubusercontent.com/zhao-zg/zhibo/main/epg.json>
- 数据来源：CCSH/IPTV、Guovin/iptv-api、Kimentanm/aptv、vbskycn/iptv 的公开清单 +
  4K-Zhuiju 的已探活资产（去重合并后逐条探测）
- 手工兜底：公开清单长期缺 CCTV 主频道，`probe.py` 的 `EXTRA` 里补了一组按台号的
  txiptv 镜像（CCTV-1/2/4/5/6/7/8/10/11/14/15），失效会被探活自动剔除
- 节目单来源：51zmt 的 `e.xml.gz`（大陆）+ `e2.xml.gz`（港澳台与国际）；覆盖央视、卫视与港澳台约 110 个频道
- 能力：分类 / 目录 / 搜索 / 详情 / 播放地址（含备用线路）/ **直播页与节目单（api 3）**

## 安装

在 guoapp「模块」页添加在线模块：

```
https://github.com/zhao-zg/zhibo
```

- **2.0 起要求 App ≥ 2.0.7+129**（模块 api 3，带 `live` 能力）。
- 老版本 App 的模块商店会直接看不到 2.0（不是被下架，是 api 3 不被支持）；
  已装的 1.1.3 仍会热更 `channels.json`，照常能看。

## 两种用法

**直播页（App 2.0.7+129 及以上）**：发现页顶部出现「直播频道」入口，进去是分区 + 频道网格，
卡片显示「正在播」和进度，点一下直接起播；电视端左右键换台、菜单键看节目单。

**伪剧集（老版本 App）**：一个频道 = 一部只有一集的剧，从「发现」里点进详情再播放。
这条路径保留着，`catalogPage` / `detail` 的行为没变。

## 直播能力（api 3）

```js
liveCategories() -> [{ id, name }]
liveChannels(category) -> [{ id, dramaId, name, logo, group, number, lines, epg }]
liveNow(ids) -> { "<id>": { now, next } }
livePrograms(ids, from, to) -> { "<id>": [ { start, end, title, description } ] }
```

- `dramaId` 必须是带站源前缀的完整 id（`host.dramaId(channelId)`），App 直接拿它调 `detail()`。
- `detail()` 必须返回**恰好 1 个** `mediaType: "live"` 章节，且章节带 `source`。
- 播放仍走 `detail()` + `resolveMedia()`，备用线路还是 `variants`。
- `epg.json` 结构：`{ "channels": { "<频道 id>": [[开始毫秒, 分钟数, 标题, 简介?]] } }`，
  只保留 48 小时，简介截断 80 字。

## 清单与节目单怎么更新

直播源烂得比影视快得多（同一个台几天就换地址），所以清单必须定期刷新：

```bash
python probe.py            # 拉公开清单 + 全量探活，写 channels.json
git add channels.json logos && git commit -m "chore: 刷新频道清单" && git push
```

探活标准与 App 一致：HLS 必须一路下钻到**真正的媒体分片**（TS 同步字节 / MP4 ftyp /
FLV 头，且不小于 1KB），直链看文件头。只返回 playlist 的地址（`catvod.php` 那种
`segment_000.ts` 又指回同一个 m3u8 的自引用）一律判死 —— 播放器会把它当 TS 解析然后卡住。
每条线路顺便用前缀 256KB 的读取耗时估算吞吐（`kbs`，单位 KB/s），按降序排列，
模块默认播第一条就是最快的线。

同一频道保留最多 4 条存活线路，只有一条活线时再补 1-2 条**看起来是直出流**的未探测候选兜底；
完全没有活线的频道才会被剔除。存活频道少于上一次的 60% 时脚本会拒绝覆盖。

节目单由 `epg.py` 生成，GitHub Action 每 3 小时自动跑一次（定时任务被 GitHub 停用时，
在 Actions 页面用 `workflow_dispatch` 手动触发一次即可）：

```bash
python epg.py              # 拉 XMLTV，按频道名对齐，写 epg.json
```

模块启动时拉 `epg.json`，之后每 15 分钟重新拉一次，App 长驻不重启也能换到新节目单；
请求带 10 分钟分桶的时间参数回源，跳过没覆盖当前时间的过期文件；拉取失败时继续用上一次的数据，不会因为一次失败变空。

两套源只覆盖央视、卫视和港澳台，市级地方台没有公开节目单，这些频道在 App 里显示「节目单暂缺」。

没有 EPG 的频道（地方台多数没有）不会出现在 `epg.json` 里，App 就只显示台名。

## 说明

- 频道与流地址均来自第三方公开清单，本仓库只做聚合与探活，不存储、不分发任何内容。
- 直播源存在地域与运营商差异：在你的网络下探活通过，不代表所有地区都能播。
- 本模块不含 4K-Zhuiju 里的「主播原创 / 一起看」分区（虎牙、斗鱼等平台流），
  那部分不是电视内容。

## 许可

代码 MIT。
