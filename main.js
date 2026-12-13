// 直播频道 — guoapp JS 模块
//
// 直播和影视不是一个模型：频道没有详情、没有分集，点开就是一条流。
// guoapp 的模块接口也没有 live 能力（capabilities 只有 search/…/mediaAuth），
// 所以这里把「一个频道」映射成「一部只有一集的剧集」：
//   分类 = 频道分区（央卫视 / 地方台 / 港澳台 / 影视）
//   条目 = 单个频道（封面用台标）
//   详情 = 一集「直播」，播放地址就是那条流
// 这样不装不改 App 也能看直播，代价是详情页会出现「共 1 集」这种字样。
//
// ── 关于「软件内探活」──────────────────────────────────────────
// 模块**不能**主动探活：host.fetch 只放行 manifest.hosts 里的域名，
// 动态域名（api>=2 的 setDynamicHosts）最多 8 个、强制 HTTPS、禁非标准端口，
// 而直播线路几乎全是 http://IP:端口 —— 全部会被拒绝。
//
// 但 App 播放器自带「备用线路」机制：resolveMedia 返回的 media.variants 会
// 进候选池（native/core/app_playback_routes.go:33），播放失败或卡 20 秒没进度
// 就自动切下一条（PlaybackRecovery，最多 3 次）。所以真实形态是
// **播放时探活**：首选线路播不动，播放器自己换下一条，用户看到的只是
// 一句「正在切换备用线路」。
//
// 因此清单里每个频道最多带 4 条线：探活通过的按延迟排前面，只有一条活线时
// 再补一条未探通的候选兜底。刷新清单不用升模块版本。

const CONFIG = {
  id: "zhibo",
  name: "直播频道",
  // 清单镜像，按顺序试。raw 最新但国内经常连不上，jsdelivr 两个边缘兜底；
  // 首开最多等 3 × 8 秒，比原来的 3 × 15 秒少一半以上。
  indexUrls: [
    "https://raw.githubusercontent.com/zhao-zg/zhibo/main/channels.json",
    "https://fastly.jsdelivr.net/gh/zhao-zg/zhibo@main/channels.json",
    "https://cdn.jsdelivr.net/gh/zhao-zg/zhibo@main/channels.json",
  ],
};

const UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36";
const TIMEOUT_MS = 8000;
const PAGE_SIZE = 60;
// 1 条首选 + 3 条备用，正好用满播放器的 3 次自动重试。
const MAX_ROUTES = 4;

// wsrv.nl 实测能抓到的台标域名；抓不到的直接回退原图，
// 避免这些频道的封面变成加载失败占位图。
const WSRV_HOSTS = [
  "raw.githubusercontent.com",
  "gcore.jsdelivr.net",
  "cdn.jsdelivr.net",
  "fastly.jsdelivr.net",
  "testingcf.jsdelivr.net",
  "gitee.com",
  "ghproxy.net",
  "emyfs.bs2cdn.yy.com",
  "downhdlogo.yy.com",
];

const SECTION_ORDER = ["央卫视", "地方台", "港澳台", "影视"];
const SECTION_IDS = { "央卫视": "ys", "地方台": "df", "港澳台": "gat", "影视": "ysj" };
const SECTION_NAMES = { ys: "央卫视", df: "地方台", gat: "港澳台", ysj: "影视" };

// 卫视按知名度排，不认识的落到 900 再按名称，免得每次打开顺序都变。
const SATELLITE_ORDER = [
  "湖南", "浙江", "江苏", "东方", "北京", "广东", "深圳", "安徽", "山东", "湖北",
  "天津", "重庆", "四川", "河南", "河北", "福建", "江西", "辽宁", "黑龙江", "吉林",
  "山西", "陕西", "甘肃", "青海", "宁夏", "新疆", "云南", "贵州", "广西", "海南",
  "西藏", "内蒙古", "厦门", "苏州", "无锡", "南京", "杭州", "武汉", "成都", "西安",
];

let channels = null;
let byId = null;
let ordered = null;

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

function get(url, timeoutMs) {
  const resp = host.fetch({
    method: "GET",
    url: url,
    headers: { "User-Agent": UA, "Accept": "application/json, */*" },
    timeoutMs: timeoutMs || TIMEOUT_MS,
  });
  if (resp.status < 200 || resp.status >= 300) throw new Error("HTTP " + resp.status);
  return s(resp.body);
}

// 频道名统一成标准写法：CCTV1 / cctv-01 / CCTV 1 高清 都收敛成 CCTV-1。
function cleanName(raw) {
  const name = txt(raw, 60);
  const cctv = /^cctv[\s\-_]*(\d{1,2})\s*(k|\+|plus|高清|超清|hd)?$/i.exec(name);
  if (cctv) {
    const tail = s(cctv[2]).toUpperCase();
    if (tail === "K") return "CCTV-" + parseInt(cctv[1], 10) + "K";
    if (tail === "+" || tail === "PLUS") return "CCTV-" + parseInt(cctv[1], 10) + "+";
    return "CCTV-" + parseInt(cctv[1], 10);
  }
  // 数字频道已在上面收敛；这里只把 "CCTV - 1" 这类写法对齐，
  // 不要对「CCTV怀旧剧场」这类付费频道名强行插连字符。
  return name.replace(/^CCTV\s*-\s*/i, "CCTV-").replace(/\s*-\s*/g, "-");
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
      const names = Object.create(null);
      for (const row of rows) {
        const id = txt(row && row.id, 40);
        const name = cleanName(row && row.name);
        const lines = row && row.lines;
        if (!id || !name || !Array.isArray(lines) || !lines.length) continue;
        const urls = [];
        for (const line of lines) {
          const url = s(line && line.url).trim();
          if (!/^https?:\/\//i.test(url)) continue;
          if (urls.indexOf(url) >= 0) continue;
          urls.push(url);
        }
        if (!urls.length) continue;
        // 构建期已按频道名合并过一次，这里再防一遍同名重复条目。
        // 「CCTV怀旧剧场」和「怀旧剧场」视为同一个台。
        const dedupe = norm(name).replace(/^cctv(?!\d)/, "");
        if (ids[id] || (dedupe && names[dedupe])) continue;
        ids[id] = true;
        if (dedupe) names[dedupe] = true;
        list.push({
          id: id,
          name: name,
          section: txt(row.section, 12),
          group: txt(row.group, 24),
          // 台标 URL 可能含中文（湖南卫视.png）：编码一次，
          // 但别对已经是 ASCII 的再编码，否则 %XX 会被二次转义。
          logo: /^https?:\/\//i.test(s(row.logo))
            ? (/^[\x20-\x7E]+$/.test(s(row.logo)) ? s(row.logo) : encodeURI(s(row.logo)))
            : "",
          urls: urls.slice(0, MAX_ROUTES),
          ms: num(row.ms),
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

// 分区内排序：[央视/卫视/其他, 细分位, 名称]。
// 央视按频道号（5+ 排在 5 后面），卫视按知名度表，地方台按省份分组名。
function rankOf(entry) {
  const name = entry.name;
  const cctv = /^(CCTV|CGTN)-?(\d{1,2})?(K|\+)?$/.exec(name);
  if (cctv) {
    const suffix = s(cctv[3]);
    const order = num(cctv[2]) * 10 + (suffix === "+" ? 1 : suffix === "K" ? 2 : 0);
    return [name.toUpperCase().indexOf("CGTN") === 0 ? 1 : 0, order, name];
  }
  if (/卫视/.test(name)) {
    for (let i = 0; i < SATELLITE_ORDER.length; i += 1) {
      if (name.indexOf(SATELLITE_ORDER[i]) >= 0) return [2, i, name];
    }
    return [2, 900, name];
  }
  return [3, 0, name];
}

function compareInSection(a, b) {
  const left = rankOf(a);
  const right = rankOf(b);
  if (left[0] !== right[0]) return left[0] - right[0];
  if (left[1] !== right[1]) return left[1] - right[1];
  // 地方台靠 group（省份）聚在一起，视觉上更整齐。
  if (a.group !== b.group) return a.group < b.group ? -1 : 1;
  return a.name < b.name ? -1 : a.name > b.name ? 1 : 0;
}

// 排序结果只算一次，分页和搜索共用。
function sortedChannels() {
  if (ordered) return ordered;
  const buckets = Object.create(null);
  for (const name of SECTION_ORDER) buckets[name] = [];
  for (const entry of load()) buckets[sectionOf(entry)].push(entry);
  const out = [];
  for (const name of SECTION_ORDER) {
    buckets[name].sort(compareInSection);
    for (const entry of buckets[name]) out.push(entry);
  }
  ordered = out;
  return ordered;
}

// 台标多为 2:1 横屏，直接塞进 2:3 海报位会被 App 的 BoxFit.cover 放大裁切，
// 左右各切掉 1/3，台标内容几乎全被切没。这里用 wsrv.nl 把台标 contain 进一张
// 2:3 画布，上下补深色背景，App 端仍按 cover 显示时正好整张画布完整呈现，
// 台标不放大、不裁切，内容清晰可辨。wsrv 抓不到的自建域名直接回退原图。
function coverOf(logo) {
  const url = s(logo).trim();
  if (!/^https?:\/\//i.test(url)) return "";
  const host = (/^https?:\/\/([^\/:]+)/i.exec(url) || [])[1] || "";
  if (WSRV_HOSTS.indexOf(host.toLowerCase()) < 0) return url;
  return (
    "https://wsrv.nl/?url=" +
    encodeURIComponent(url) +
    "&w=400&h=600&fit=contain&bg=0D0D0D"
  );
}

function dramaOf(entry) {
  const section = sectionOf(entry);
  const routes = entry.urls.length;
  const drama = {
    id: host.dramaId(entry.id),
    source: host.source,
    sourceId: entry.id,
    title: entry.name,
    name: entry.name,
    remark: routes > 1 ? "直播 · " + routes + " 线路" : "直播",
    typeName: section,
    categoryName: section,
    episodes: 1,
  };
  if (entry.logo) drama.cover = coverOf(entry.logo);
  const bits = [section];
  if (entry.group && entry.group !== section) bits.push(entry.group);
  drama.desc = entry.name + " · " + bits.join(" / ") + " 直播间";
  if (routes > 1) drama.desc += "（" + routes + " 条线路，播放失败会自动切换）";
  drama.intro = drama.desc;
  return drama;
}

// ---------- 直播能力（api 3）----------
//
// App 的直播页只认这四个导出：分区、频道、正在播、节目单。
// 播放仍走 detail + resolveMedia（章节带 mediaType: "live"），这里不重复实现播放。

function liveCategories() {
  return categories();
}

function liveChannelOf(entry) {
  const channel = {
    id: entry.id,
    dramaId: host.dramaId(entry.id),
    name: entry.name,
    group: entry.group || sectionOf(entry),
    lines: entry.urls.length,
    // 有 EPG 时 liveNow 返回内容；这里乐观置 true，没有节目单也只是空响应。
    epg: true,
  };
  if (entry.logo) channel.logo = coverOf(entry.logo);
  return channel;
}

function liveChannels(category) {
  const wanted = SECTION_NAMES[txt(category, 12)] || "";
  const out = [];
  for (const entry of sortedChannels()) {
    if (wanted && sectionOf(entry) !== wanted) continue;
    out.push(liveChannelOf(entry));
  }
  return out;
}

// EPG 单独一个文件，首次用到才拉；拉不到就当没有节目单，不影响看台。
const EPG_URLS = [
  "https://raw.githubusercontent.com/zhao-zg/zhibo/main/epg.json",
  "https://cdn.jsdelivr.net/gh/zhao-zg/zhibo@main/epg.json",
  "https://fastly.jsdelivr.net/gh/zhao-zg/zhibo@main/epg.json",
  "https://testingcf.jsdelivr.net/gh/zhao-zg/zhibo@main/epg.json",
];
const EPG_TIMEOUT_MS = 20000;
const EPG_RETRY_MS = 60000;
// 节目单每小时生成一次；App 长驻不重启也能换到新数据。
const EPG_TTL_MS = 900000;
let epgMap = null;
let epgAt = 0;

// raw/CDN 会缓存 5~10 分钟，按 10 分钟分桶加参数，换桶后一定回源，避免一直吃旧文件。
function epgUrl(url) {
  const bucket = Math.floor(Date.now() / 600000);
  return url + (url.indexOf("?") < 0 ? "?" : "&") + "t=" + bucket;
}

// 文件里没有任何节目覆盖当前时间，说明拿到的是过期的旧节目单。
function epgCoversNow(rows, now) {
  for (const key in rows) {
    const list = rows[key];
    if (!Array.isArray(list)) continue;
    for (const row of list) {
      if (!Array.isArray(row) || row.length < 2) continue;
      const start = num(row[0]);
      const minutes = num(row[1]);
      if (start > 0 && minutes > 0 && start <= now && now < start + minutes * 60000) {
        return true;
      }
    }
  }
  return false;
}

function loadEpg() {
  const loaded = epgMap && Object.keys(epgMap).length > 0;
  const ttl = loaded ? EPG_TTL_MS : EPG_RETRY_MS;
  if (epgAt && Date.now() - epgAt < ttl) return epgMap || {};
  epgAt = Date.now();
  const now = Date.now();
  for (const url of EPG_URLS) {
    try {
      const body = get(epgUrl(url), EPG_TIMEOUT_MS).replace(/^\uFEFF/, "").trim();
      if (body.charAt(0) !== "{") throw new Error("非 JSON");
      const data = JSON.parse(body);
      const rows = data && data.channels;
      if (!rows || typeof rows !== "object") throw new Error("没有 channels");
      if (!epgCoversNow(rows, now)) throw new Error("节目单已过期");
      epgMap = rows;
      return epgMap;
    } catch (error) {
      // 换下一个镜像；都失败就继续用上一次的节目单。
    }
  }
  if (!epgMap) epgMap = {};
  return epgMap;
}

// epg.json 里一条节目是 [开始毫秒, 分钟数, 标题, 简介?]。
function programOf(row) {
  if (!Array.isArray(row) || row.length < 3) return null;
  const start = num(row[0]);
  const minutes = num(row[1]);
  const title = txt(row[2], 80);
  if (start <= 0 || minutes <= 0 || !title) return null;
  return {
    start: start,
    end: start + minutes * 60000,
    title: title,
    description: txt(row[3], 80),
  };
}

function liveNow(ids) {
  const map = loadEpg();
  const list = Array.isArray(ids) ? ids : [];
  const now = Date.now();
  const out = {};
  for (const id of list) {
    const rows = map[s(id)];
    if (!Array.isArray(rows) || !rows.length) continue;
    let current = null;
    let next = null;
    for (const row of rows) {
      const program = programOf(row);
      if (!program) continue;
      if (program.start <= now && now < program.end) {
        current = program;
      } else if (program.start > now && (!next || program.start < next.start)) {
        next = program;
      }
    }
    if (current || next) out[id] = { now: current, next: next };
  }
  return out;
}

function livePrograms(ids, from, to) {
  const map = loadEpg();
  const list = Array.isArray(ids) ? ids : [];
  const begin = num(from);
  const end = num(to);
  const out = {};
  for (const id of list) {
    const rows = map[s(id)];
    if (!Array.isArray(rows) || !rows.length) continue;
    const items = [];
    for (const row of rows) {
      const program = programOf(row);
      if (!program) continue;
      if (begin && program.end <= begin) continue;
      if (end && program.start >= end) continue;
      items.push(program);
    }
    if (items.length) out[id] = items;
  }
  return out;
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
  for (const entry of sortedChannels()) {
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
  for (const entry of sortedChannels()) {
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
    title: entry.urls.length > 1 ? "直播 · " + entry.urls.length + " 条线路" : "直播",
    videoUrl: entry.urls[0],
    currentEpisode: 1,
    mediaType: "live",
  };
  return { drama: dramaOf(entry), chapters: [chapter] };
}

// 播放器会依次尝试 variants：首选播不动就自动换下一条，
// 所以这里返回的是「一条主线路 + 最多 3 条备用」，而不是单条 URL。
function resolveMedia(task) {
  const chapter = (task && task.chapter) || {};
  const urls = [];
  const primary = s(chapter.videoUrl).trim();
  let entry = null;
  const parts = s(chapter.id).split(":");
  if (parts.length >= 2) {
    const id = txt(parts[1], 40);
    if (id) entry = load() && byId[id];
  }
  if (entry) {
    for (const url of entry.urls) {
      if (/^https?:\/\//i.test(url) && urls.indexOf(url) < 0) urls.push(url);
    }
  }
  if (/^https?:\/\//i.test(primary) && urls.indexOf(primary) < 0) urls.unshift(primary);
  if (!urls.length) throw new Error("直播地址缺失，请刷新频道后重试");
  // 不传 referer：直播 CDN 普遍不做防盗链，带上站外 Referer 反而可能触发反爬。
  const media = { url: urls[0] };
  const variants = [];
  for (let i = 1; i < urls.length && i < MAX_ROUTES; i += 1) variants.push({ url: urls[i] });
  if (variants.length) media.variants = variants;
  return media;
}

module.exports = {
  categories,
  validCategory,
  catalogPage,
  search,
  detail,
  resolveMedia,
  liveCategories,
  liveChannels,
  liveNow,
  livePrograms,
};
