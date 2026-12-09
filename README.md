# 直播频道（guoapp 模块）

把 IPTV 直播频道做成 guoapp 可用的站源：**央卫视 / 地方台 / 港澳台 / 影视** 四个分区，
点开即播。频道清单在构建期已全量探活，只保留当前能播的台。

- 模块标识：`zhibo`
- 清单地址：<https://raw.githubusercontent.com/zhao-zg/zhibo/main/channels.json>
- 数据来源：Guovin/iptv-api、Kimentanm/aptv、vbskycn/iptv 的公开清单 +
  4K-Zhuiju 的已探活资产（去重合并后逐条探测）
- 能力：分类 / 目录 / 搜索 / 详情 / 播放地址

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

## 清单怎么更新

直播源烂得比影视快得多（同一个台几天就换地址），所以清单必须定期刷新：

```bash
python probe.py            # 拉公开清单 + 全量探活，写 channels.json
git add channels.json && git commit -m "chore: 刷新频道清单" && git push
```

探活标准与 App 一致：HLS 走 `播放列表 → 变体 → 首个分片` 三级，FLV / MP4 取文件头；
任何一级失败就剔除。同一频道保留最多 3 条存活线路，按延迟排序，模块只用第一条。

## 说明

- 频道与流地址均来自第三方公开清单，本仓库只做聚合与探活，不存储、不分发任何内容。
- 直播源存在地域与运营商差异：在你的网络下探活通过，不代表所有地区都能播。
- 本模块不含 4K-Zhuiju 里的「主播原创 / 一起看」分区（虎牙、斗鱼等平台流），
  那部分不是电视内容。

## 许可

代码 MIT。
