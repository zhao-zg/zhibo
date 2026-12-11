# 直播频道（guoapp 模块）

把 IPTV 直播频道做成 guoapp 可用的站源：**央卫视 / 地方台 / 港澳台 / 影视** 四个分区，
点开即播。频道清单在构建期已全量探活，只保留当前能播的台；每条频道最多带 4 条线路，
播放失败时 App 会自动切换备用线路（最多 3 次）。

- 模块标识：`zhibo`
- 清单地址：<https://raw.githubusercontent.com/zhao-zg/zhibo/main/channels.json>
- 数据来源：CCSH/IPTV、Guovin/iptv-api、Kimentanm/aptv、vbskycn/iptv 的公开清单 +
  4K-Zhuiju 的已探活资产（去重合并后逐条探测）
- 手工兜底：公开清单长期缺 CCTV 主频道，`probe.py` 的 `EXTRA` 里补了一组按台号的
  txiptv 镜像（CCTV-1/2/4/5/6/7/8/10/11/14/15），失效会被探活自动剔除
- 能力：分类 / 目录 / 搜索 / 详情 / 播放地址（含备用线路）

## 安装

在 guoapp「模块」页添加在线模块：

```
https://github.com/zhao-zg/zhibo
```

## 为什么是「一个频道 = 一部只有一集的剧」

guoapp 的模块接口只有 `search / account / suggestions / recommendations / danmaku /
devices / rankings / seasons / cover / metadata / catalogState / mediaAuth` 这 11 种能力，
**没有 live**，App 侧也没有直播页入口。频道又没有详情、没有分集、没有多线路，
硬套剧集模型会让详情页出现「共 1 集」这种字样 —— 这是刻意的取舍：
不改 App 也要能看直播，先解决"有没有"，UI 语义等 App 加了直播页再换。

分类直接映射到频道分区，封面用台标，卡片副标题用分组名。
外链台标失效时自动生成文字台标（`logos/{id}.png`，按分区着色），由
jsdelivr 托管，任何图床挂掉都不会出现空白封面。
频道列表已整理排序：CCTV 按频道号、卫视按知名度、地方台按省份分组。

## 播放失败会自动换线路

模块不能主动探活（`host.fetch` 只放行清单声明的域名，而直播线路几乎全是
`http://IP:端口`），但 guoapp 播放器自带备用线路机制：`resolveMedia` 返回的
`media.variants` 会进候选池，播放失败或卡 20 秒没进度就自动切下一条
（`PlaybackRecovery`，最多 3 次），用户看到的只是一句「正在切换备用线路」。

所以真实形态是**播放时探活**：首选线路播不动就换下一条。清单里每条频道
最多带 4 条线，探活通过的按延迟排前面；只有一条活线时再补一条未探测的候选兜底。

## 清单怎么更新

直播源烂得比影视快得多（同一个台几天就换地址），所以清单必须定期刷新：

```bash
python probe.py            # 拉公开清单 + 全量探活，写 channels.json
git add channels.json logos && git commit -m "chore: 刷新频道清单" && git push
```

探活标准与 App 一致：HLS 必须一路下钻到**真正的媒体分片**（TS 同步字节 / MP4 ftyp /
FLV 头，且不小于 1KB），直链看文件头。只返回 playlist 的地址（`catvod.php` 那种
`segment_000.ts` 又指回同一个 m3u8 的自引用）一律判死 —— 播放器会把它当 TS 解析然后卡住。
每条线路顺便用前缀 512KB 的读取耗时估算码率，`channels.json` 里记 `kbps` 并按降序排列，
模块默认播第一条就是最快的线。

同一频道保留最多 4 条存活线路（按码率排序，模块按顺序当首选和备用），只有一条活线时
再补 1-2 条**看起来是直出流**的未探测候选兜底；完全没有活线的频道才会被剔除。

存活频道少于上一次的 60% 时脚本会拒绝覆盖（源站集体抽风时不会把线上清单写空），
需要强刷就手动删掉 `channels.json` 再跑。

## 说明

- 频道与流地址均来自第三方公开清单，本仓库只做聚合与探活，不存储、不分发任何内容。
- 直播源存在地域与运营商差异：在你的网络下探活通过，不代表所有地区都能播。
- 本模块不含 4K-Zhuiju 里的「主播原创 / 一起看」分区（虎牙、斗鱼等平台流），
  那部分不是电视内容。

## 许可

代码 MIT。
