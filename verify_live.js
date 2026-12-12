// 用本地 channels.json / epg.json 跑一遍 zhibo 模块的全部导出，检查 live 契约。
const fs = require('fs');

const channelBody = fs.readFileSync('G:/project/github/zhibo/channels.json', 'utf8');
const epgPath = 'G:/project/github/zhibo/epg.json';
const epgBody = fs.existsSync(epgPath) ? fs.readFileSync(epgPath, 'utf8') : null;

global.host = {
  source: 'zhibo',
  fetch(opts) {
    if (opts.url.includes('channels.json')) return { status: 200, body: channelBody };
    if (opts.url.includes('epg.json')) {
      return epgBody ? { status: 200, body: epgBody } : { status: 404, body: '' };
    }
    return { status: 404, body: '' };
  },
  dramaId: (id) => `zhibo:${id}`,
  chapterId: (id, key) => `zhibo:${id}:${key}`,
};

const mod = require('G:/project/github/zhibo/main.js');
let failures = 0;
const fail = (msg) => { failures++; console.log('FAIL', msg); };
const ok = (msg) => console.log('ok  ', msg);

// 1. 分区
const cats = mod.liveCategories();
if (!cats.length) fail('liveCategories 为空');
else ok(`liveCategories ${cats.map((c) => c.id).join(',')}`);

// 2. 频道：每个分区都要非空，且 dramaId 必须能被 detail 接受
for (const cat of cats) {
  const channels = mod.liveChannels(cat.id);
  if (!channels.length) fail(`liveChannels(${cat.id}) 为空`);
  for (const channel of channels.slice(0, 5)) {
    if (!channel.id || !channel.name) fail(`${cat.id} 频道缺 id/name`);
    if (!channel.dramaId || !channel.dramaId.startsWith('zhibo:')) {
      fail(`${channel.name} dramaId=${channel.dramaId}`);
      continue;
    }
    if (!channel.epg) fail(`${channel.name} epg 应为 true`);
  }
  ok(`liveChannels(${cat.id}) ${channels.length} 个`);
}

// 3. 抽样 detail：必须恰好 1 个 mediaType=live 章节，且 drama.id 与 dramaId 一致
const sample = mod.liveChannels('ys').slice(0, 6).concat(mod.liveChannels('df').slice(0, 2));
for (const channel of sample) {
  const id = channel.dramaId.split(':')[1];
  const detail = mod.detail(id);
  if (!detail || !Array.isArray(detail.chapters)) { fail(`${channel.name} detail 无效`); continue; }
  if (detail.chapters.length !== 1) fail(`${channel.name} 章节数=${detail.chapters.length}`);
  const chapter = detail.chapters[0];
  if (chapter.mediaType !== 'live') fail(`${channel.name} mediaType=${chapter.mediaType}`);
  if (detail.drama.id !== channel.dramaId) fail(`${channel.name} detail.drama.id=${detail.drama.id}`);
  const media = mod.resolveMedia({ chapter });
  if (!media || !/^https?:\/\//.test(media.url)) fail(`${channel.name} resolveMedia 无地址`);
}
ok(`detail 抽样 ${sample.length} 个`);

// 4. 节目单
const ids = mod.liveChannels('ys').slice(0, 8).map((c) => c.id);
const now = mod.liveNow(ids);
if (epgBody) {
  ok(`liveNow 命中 ${Object.keys(now).length}/${ids.length}`);
  for (const [id, window] of Object.entries(now)) {
    if (window.now && window.now.end <= window.now.start) fail(`${id} now 时间倒挂`);
    if (window.next && window.next.start < window.now.start) fail(`${id} next 早于 now`);
  }
  const today = Date.now();
  const programs = mod.livePrograms(ids, today - 6 * 3600e3, today + 6 * 3600e3);
  ok(`livePrograms 命中 ${Object.keys(programs).length}/${ids.length}`);
  for (const [id, items] of Object.entries(programs)) {
    for (let i = 1; i < items.length; i++) {
      if (items[i].start < items[i - 1].start) fail(`${id} 节目未按时间排序`);
    }
  }
} else {
  ok('没有 epg.json，liveNow/livePrograms 应返回空');
  if (Object.keys(now).length) fail('无 EPG 时 liveNow 应为空');
}

// 5. 老接口不能回归
if (mod.catalogPage(1, 'ys').items.length !== 60) fail('catalogPage 回归');
const hit = mod.search(1, 'cctv');
if (!hit.items.length) fail('search 回归');
ok('catalogPage / search 未回归');

console.log(failures ? `\n${failures} 处失败` : '\n全部通过');
process.exit(failures ? 1 : 0);
