// 直播频道 — guoapp JS 模块
//
// 直播和影视不是一个模型：频道没有详情、没有分集、没有多线路，点开就是一条流。
// guoapp 的模块接口也没有 live 能力（capabilities 只有 search/…/mediaAuth），
// 所以这里把「一个频道」映射成「一部只有一集的剧集」：
//   分类 = 频道分区（央卫视 / 地方台 / 港澳台 / 影视）
//   条目 = 单个频道（封面用台标）
//   详情 = 一集「直播」，播放地址就是那条流
// 这样不装不改 App 也能看直播，代价是详情页会出现「共 1 集」这种字样。
//
// 频道清单由仓库里的 channels.json 提供，**构建期**已经全量探活过
// （播放列表 → 变体 → 首个分片，FLV/MP4 取文件头），所以运行时零探测、
// 打开就能播；代价是清单会比源站旧，死台要等清单刷新才会消失。

const CONFIG = {
  id: "zhibo",
  name: "直播频道",
  // 清单镜像，按顺序试；raw 优先，jsdelivr 兜底国内直连失败的情况。
  indexUrls: [
    "https://raw.githubusercontent.com/zhao-zg/zhibo/main/channels.json",
    "https://cdn.jsdelivr.net/gh/zhao-zg/zhibo@main/channels.json",
    "https://fastly.jsdelivr.net/gh/zhao-zg/zhibo@main/channels.json",
  ],
  referer: "https://github.com/zhao-zg/zhibo",
};

const UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36";
const TIMEOUT_MS = 15000;
const PAGE_SIZE = 60;

const SECTION_ORDER = ["央卫视", "地方台", "港澳台", "影视"];
const SECTION_IDS = { "央卫视": "ys", "地方台": "df", "港澳台": "gat", "影视": "ysj" };
const SECTION_NAMES = { ys: "央卫视", df: "地方台", gat: "港澳台", ysj: "影视" };

let channels = null;
let byId = null;

function s(value) {
  if (value === null || value === undefined) return "";
  return String(value);
}

function txt(value, max) {
  const text = s(value).replace(/\s+/g, " ").trim();
  return text.length > max ? text.slice(0, max) : text;
}

function num(value) {
  const parsed = parseInt(s(value), 10);
  return isNaN(parsed) ? 0 : parsed;
}

function norm(value) {
  return s(value)
    .toLowerCase()
    .replace(/[\s\u3000,，。.、!！?？:：;；'"“”‘’()（）\[\]【】《》<>\/\\|+&%$#@~`^*_\-]+/g, "");
}

function get(url) {
  const resp = host.fetch({
    method: "GET",
    url: url,
    headers: { "User-Agent": UA, "Accept": "application/json, */*" },
    timeoutMs: TIMEOUT_MS,
  });
  if (resp.status < 200 || resp.status >= 300) throw new Error("HTTP " + resp.status);
  return s(resp.body);
}

// 清单只拉一次，进程内复用；失败时把错误原文抛给调用方。
function load() {
  if (channels) return channels;
  const failures = [];
  for (const url of CONFIG.indexUrls) {
    try {
      const body = get(url).replace(/^\uFEFF/, "").trim();
      if (body.charAt(0) !== "{") throw new Error("非 JSON");
      const data = JSON.parse(body);
      const rows = Array.isArray(data) ? data : data.channels;
      if (!Array.isArray(rows) || !rows.length) throw new Error("清单为空");
      const list = [];
      const ids = Object.create(null);
      for (const row of rows) {
        const id = txt(row && row.id, 40);
        const name = txt(row && row.name, 60);
        const lines = row && row.lines;
        if (!id || !name || !Array.isArray(lines) || !lines.length) continue;
        const urls = [];
        for (const line of lines) {
          const url = s(line && line.url).trim();
          if (/^https?:\/\//i.test(url)) urls.push(url);
        }
        if (!urls.length) continue;
        if (ids[id]) continue;
        ids[id] = true;
        list.push({
          id: id,
          name: name,
          section: txt(row.section, 12),
          group: txt(row.group, 24),
          logo: /^https?:\/\//i.test(s(row.logo)) ? s(row.logo) : "",
          urls: urls,
        });
      }
      if (!list.length) throw new Error("清单没有可用频道");
      byId = Object.create(null);
      for (const entry of list) byId[entry.id] = entry;
      channels = list;
      return channels;
    } catch (error) {
      failures.push(url.replace(/^https:\/\//, "") + "：" + (error && error.message ? error.message : error));
    }
  }
  throw new Error("频道清单获取失败（" + failures.join("；") + "）");
}

function sectionOf(entry) {
  if (SECTION_IDS[entry.section]) return entry.section;
  const group = entry.group;
  if (/央视|卫视/.test(group) || /^(CCTV|CGTN)/i.test(entry.name)) return "央卫视";
  if (/港澳台/.test(group)) return "港澳台";
  if (/频道|省|市/.test(group)) return "地方台";
  return "影视";
}

function dramaOf(entry) {
  const section = sectionOf(entry);
  const drama = {
    id: host.dramaId(entry.id),
    source: host.source,
    sourceId: entry.id,
    title: entry.name,
    name: entry.name,
    remark: "直播",
    typeName: section,
    categoryName: section,
    episodes: 1,
  };
  if (entry.logo) drama.cover = entry.logo;
  const bits = [section];
  if (entry.group && entry.group !== section) bits.push(entry.group);
  drama.desc = entry.name + " · " + bits.join(" / ") + " 直播间";
  drama.intro = drama.desc;
  return drama;
}

// ---------- 分类 / 目录 ----------

function categories() {
  const seen = Object.create(null);
  for (const entry of load()) seen[sectionOf(entry)] = true;
  const out = [];
  for (const name of SECTION_ORDER) {
    if (!seen[name]) continue;
    out.push({ id: SECTION_IDS[name], name: name });
  }
  return out;
}

function validCategory(category) {
  const value = txt(category, 12);
  if (!value) return true;
  return !!SECTION_NAMES[value];
}

function catalogPage(page, category) {
  const index = Math.max(1, Math.min(200, num(page) || 1));
  const wanted = txt(category, 12) ? SECTION_NAMES[txt(category, 12)] : "";
  const rows = [];
  for (const entry of load()) {
    if (wanted && sectionOf(entry) !== wanted) continue;
    rows.push(entry);
  }
  const start = (index - 1) * PAGE_SIZE;
  const slice = rows.slice(start, start + PAGE_SIZE);
  return {
    items: slice.map(dramaOf),
    hasMore: start + PAGE_SIZE < rows.length,
  };
}

function search(page, query) {
  const keyword = txt(query, 120);
  if (!keyword) return { items: [], hasMore: false };
  const index = Math.max(1, Math.min(50, num(page) || 1));
  const needle = norm(keyword);
  const hits = [];
  for (const entry of load()) {
    if (norm(entry.name).indexOf(needle) >= 0) hits.push(entry);
  }
  const start = (index - 1) * PAGE_SIZE;
  return {
    items: hits.slice(start, start + PAGE_SIZE).map(dramaOf),
    hasMore: start + PAGE_SIZE < hits.length,
  };
}

// ---------- 详情 / 播放 ----------

function detail(sourceId) {
  const id = txt(sourceId, 40);
  const entry = load() && byId[id];
  if (!entry) throw new Error("该频道已从清单中移除，请刷新后重试");
  const section = sectionOf(entry);
  const chapter = {
    id: host.chapterId(id, "L0E0"),
    source: host.source,
    title: section + " · 直播",
    videoUrl: entry.urls[0],
    currentEpisode: 1,
    pageUrl: CONFIG.referer,
    referer: CONFIG.referer,
    mediaType: "live",
  };
  return { drama: dramaOf(entry), chapters: [chapter] };
}

function resolveMedia(task) {
  const chapter = (task && task.chapter) || {};
  let url = s(chapter.videoUrl).trim();
  if (!/^https?:\/\//i.test(url)) {
    // 章节对象丢了地址就按 ID 反查一次清单，不要直接报错。
    const parts = s(chapter.id).split(":");
    const id = parts.length >= 2 ? txt(parts[1], 40) : "";
    const entry = id && load() && byId[id];
    if (entry) url = entry.urls[0];
  }
  if (!/^https?:\/\//i.test(url)) throw new Error("直播地址缺失，请刷新频道后重试");
  return { url: url, referer: CONFIG.referer };
}

// ---------- 推荐 ----------

function recommendations(genre, cursor, seen) {
  const page = catalogPage(1, "");
  return { items: page.items, cursor: null, hasMore: false };
}

function validRecommendation(genre, cursor) {
  return null;
}

module.exports = {
  categories,
  validCategory,
  catalogPage,
  search,
  detail,
  resolveMedia,
  recommendations,
  validRecommendation,
};
