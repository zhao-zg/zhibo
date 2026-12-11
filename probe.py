"""刷新 channels.json：拉公开 IPTV 清单 + 4K-Zhuiju 已探活资产，
全量探活后只保留当前能播的频道，并为单线频道补一条备用线路。

用法：python probe.py [输出目录，默认当前目录]
"""
import concurrent.futures
import json
import threading
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter, defaultdict
from pathlib import Path

UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
TIMEOUT = 6

SOURCES_M3U = [
    ("ccsh", "https://raw.githubusercontent.com/CCSH/IPTV/refs/heads/main/live.m3u"),
    ("guovin", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.m3u"),
    ("aptv", "https://raw.githubusercontent.com/Kimentanm/aptv/master/m3u/iptv.m3u"),
    ("vbskycn", "https://raw.githubusercontent.com/vbskycn/iptv/master/tv/iptv4.txt"),
]
SOURCE_JSON = "https://raw.githubusercontent.com/muyuewang/4K-Zhuiju/main/code/flutter_app/assets/live_channels.json"

SECTION_BY_GROUP = [
    (r"央视|卫视", "央卫视"),
    (r"港澳台|港·澳·台", "港澳台"),
    (r"频道$|省|市", "地方台"),
]
KEEP_SECTIONS = ("央卫视", "地方台", "港澳台", "影视")

# 手工补的兜底源。公开清单长期缺 CCTV 主频道（央视频道整批挂在已停服的
# 173.208.212.130:8181 上），这个 txiptv 镜像按台号 0001/0002/… 提供服务，
# 实测 1.3–1.6MB/s。前面的源里有同名频道时这些线路排在最前，探活失败会自动剔除，
# 所以这里失效了也不用改代码，下次刷新按实际情况换新的即可。
EXTRA = [
    ("CCTV-1", "http://58.54.146.106:85/tsfile/live/0001_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-2", "http://58.54.146.106:85/tsfile/live/0002_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-4", "http://58.54.146.106:85/tsfile/live/0004_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-5", "http://58.54.146.106:85/tsfile/live/0005_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-6", "http://58.54.146.106:85/tsfile/live/0006_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-7", "http://58.54.146.106:85/tsfile/live/0007_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-8", "http://58.54.146.106:85/tsfile/live/0008_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-10", "http://58.54.146.106:85/tsfile/live/0010_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-11", "http://58.54.146.106:85/tsfile/live/0011_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-14", "http://58.54.146.106:85/tsfile/live/0014_1.m3u8?key=txiptv&playlive=1&authid=0"),
    ("CCTV-15", "http://58.54.146.106:85/tsfile/live/0015_1.m3u8?key=txiptv&playlive=1&authid=0"),
]


def fetch(url, timeout=TIMEOUT, ua=None, limit=262144):
    req = urllib.request.Request(url, headers={"User-Agent": ua or UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return r.status, r.read(limit), r.headers.get("content-type", "")
    except urllib.error.HTTPError as e:
        return e.code, b"", ""
    except Exception:
        return 0, b"", ""


def safe(url):
    try:
        p = urllib.parse.urlsplit(url)
        path = urllib.parse.quote(p.path, safe="/%:@&=+$,~!*'()")
        query = urllib.parse.quote(p.query, safe="=&%:@+,/?~!*'()")
        return urllib.parse.urlunsplit((p.scheme, p.netloc, path, query, ""))
    except Exception:
        return url


def kind_of(url):
    low = url.lower()
    if ".m3u8" in low:
        return "M3U8"
    if ".flv" in low:
        return "FLV"
    if ".mp4" in low:
        return "MP4"
    return ""


def norm_name(name):
    text = re.sub(r"[\s\u3000·\-_（）()\[\]【】]", "", name or "").upper()
    text = text.replace("ＣＣＴＶ", "CCTV").replace("CCTV-", "CCTV")
    # 「CCTV怀旧剧场」和「怀旧剧场」是同一个台：CCTV 前缀只在跟数字时有意义。
    text = re.sub(r"^CCTV(?!\d)", "", text)
    text = text.replace("记录", "纪录")
    text = re.sub(r"(高清|超清|标清|蓝光|HD|SD|4K|1080P|720P)$", "", text)
    text = re.sub(r"(\d+)综合$", r"\1", text)
    return text


def parse_m3u(text):
    out = []
    if "EXTINF" not in text:
        return out
    name = group = logo = ua = ""
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            name = line.rsplit(",", 1)[-1].strip() if "," in line else ""
            g = re.search(r'group-title="([^"]*)"', line)
            group = g.group(1) if g else ""
            l = re.search(r'tvg-logo="([^"]*)"', line)
            logo = l.group(1) if l else ""
            u = re.search(r'http-user-agent="([^"]*)"', line)
            ua = u.group(1) if u else ""
            continue
        if line.startswith("#"):
            continue
        if line.lower().startswith(("http://", "https://", "rtmp://", "rtsp://")):
            out.append({"name": name, "group": group, "logo": logo, "ua": ua, "url": line})
            name = group = logo = ua = ""
    return out


def parse_txt(text):
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "," in line:
            name, _, url = line.partition(",")
            if url.lower().startswith(("http://", "https://")):
                out.append({"name": name.strip(), "group": "", "logo": "", "ua": "", "url": url.strip()})
    return out


def section_of(group, name):
    g = group or ""
    for pattern, section in SECTION_BY_GROUP:
        if re.search(pattern, g):
            return section
    if g:
        return "影视"
    if re.match(r"CCTV|CGTN", norm_name(name)):
        return "央卫视"
    if re.search(r"卫视", name):
        return "央卫视"
    return "影视"


_HOST_LIMIT = {}
_HOST_LOCK = threading.Lock()


def host_slot(host):
    with _HOST_LOCK:
        sem = _HOST_LIMIT.get(host)
        if sem is None:
            sem = threading.Semaphore(2)
            _HOST_LIMIT[host] = sem
    return sem


MEDIA_MIN_BYTES = 1024
SPEED_READ = 262144
# 补线阶段最多再探这么多条（单线频道按需分配，先到先得）。
FILL_LIMIT = 1500


def is_media(head, ctype):
    if "html" in ctype.lower() or head[:200].lstrip().startswith(b"<"):
        return False
    return head[:1] == b"\x47" or b"ftyp" in head[:64] or head[:3] == b"FLV"


def playlist_uris(text):
    return [x.strip() for x in text.splitlines() if x.strip() and not x.lstrip().startswith("#")]


def resolve_segment(url, head, agent):
    """沿 playlist 下钻到真正的媒体分片；分片还是 playlist 就继续，最多三层。

    直播清单里有大量自引用（catvod.php 的 segment_000.ts 又返回同一个 m3u8），
    也有假的「分片」其实还是下一层 playlist。这类地址播放器会当 TS 解析然后卡死，必须判死。
    """
    base = safe(url)
    for _ in range(3):
        uris = playlist_uris(head)
        if not uris:
            return None, "无分片"
        failure = "无分片"
        for candidate in uris[:3]:
            nxt = candidate if candidate.startswith("http") else urllib.parse.urljoin(base, candidate)
            code, body, ctype = fetch(safe(nxt), timeout=8, ua=agent, limit=8192)
            if code != 200 or not body:
                failure = f"HTTP {code}"
                continue
            text = body[:4096].decode("utf-8", "replace").lstrip("\ufeff").lstrip()
            if text.startswith("#EXTM3U"):
                base, head = nxt, text
                break
            return (nxt, ctype, body), ""
        else:
            return None, failure
    return None, "嵌套过深"


def probe(url, ua=None):
    """返回 (ok, kind, ms, kbs, 说明)。

    直播流没有尽头，每次读取都带上限。只有真正读到媒体分片才算活，
    同时用前缀 512KB 的读取耗时估算吞吐（KB/s），供清单按速度排序。
    """
    start = time.time()
    agent = ua or UA
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except Exception:
        host = ""
    sem = host_slot(host)
    sem.acquire()
    try:
        code, body, ctype = fetch(safe(url), ua=agent, limit=8192)
        ms = int((time.time() - start) * 1000)
        if code != 200 or not body:
            return False, kind_of(url), ms, 0, f"HTTP {code}"
        low = url.lower()
        if ".flv" in low or ".mp4" in low:
            ok = body[:3] == b"FLV" or "video" in ctype.lower() or b"ftyp" in body[:64]
            if not ok:
                return False, kind_of(url), ms, 0, f"非流: {ctype[:30]}"
            return True, kind_of(url), ms, speed(url, agent), "ok"
        head = body[:8000].decode("utf-8", "replace").lstrip("\ufeff").lstrip()
        if not head.startswith("#EXTM3U"):
            # 不带扩展名的直链（?streamid=… 这类）只能看 content-type / 文件头。
            if "video" in ctype.lower() or body[:3] == b"FLV" or b"ftyp" in body[:64]:
                return True, kind_of(url) or "MP4", ms, speed(url, agent), "ok"
            return False, kind_of(url), ms, 0, f"非流: {ctype[:30]}"
        got, why = resolve_segment(url, head, agent)
        if not got:
            return False, "M3U8", ms, 0, why
        seg, seg_ctype, peek = got
        if len(peek) < MEDIA_MIN_BYTES:
            return False, "M3U8", ms, 0, "分片太小"
        if not is_media(peek, seg_ctype):
            return False, "M3U8", ms, 0, f"分片非媒体: {seg_ctype[:24]}"
        timed = time.time()
        code2, data, _ = fetch(safe(seg), timeout=8, ua=agent, limit=SPEED_READ)
        elapsed = max(time.time() - timed, .05)
        if code2 != 200 or not data:
            return False, "M3U8", ms, 0, f"分片 HTTP {code2}"
        return True, "M3U8", ms, int(len(data) / elapsed / 1024), "ok"
    finally:
        sem.release()


def speed(url, agent):
    """直出流（FLV / MP4）也读一段前缀估算吞吐（KB/s），不然排序时会被当成 0。"""
    timed = time.time()
    code, data, _ = fetch(safe(url), timeout=8, ua=agent, limit=SPEED_READ)
    if code != 200 or not data:
        return 0
    return int(len(data) / max(time.time() - timed, .05) / 1024)


# ---------- 台标自愈：失效图床 → 本地生成文字台标 ----------
from PIL import Image, ImageDraw, ImageFont
import os

CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
# 注意：不要再给 UA 赋值。fetch() 依赖模块级 UA 字符串，早先这里把它覆盖成 dict，
# 导致所有请求都抛异常、刷新一次就把清单写空。
IMAGE_HEADERS = {'User-Agent': 'Mozilla/5.0 (Linux; Android 13)'}
SELF = 'https://gcore.jsdelivr.net/gh/zhao-zg/zhibo@main/logos/{}.png'
PALETTE = {
    '央卫视': ((190, 32, 48), (140, 18, 32)),
    '地方台': ((28, 92, 160), (16, 60, 112)),
    '港澳台': ((110, 60, 170), (72, 36, 122)),
    '影视':   ((196, 108, 24), (140, 72, 12)),
}
DEFAULT_BG = ((70, 90, 110), (44, 58, 74))
FONT_CANDIDATES = ['C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf']

def load_font(size):
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try: return ImageFont.truetype(p, size)
            except Exception: pass
    return ImageFont.load_default()

def encodeURI(u):
    p = urllib.parse.urlsplit(u)
    return urllib.parse.urlunsplit((p.scheme, p.netloc, urllib.parse.quote(p.path), p.query, ''))

def logo_state(url):
    """台标三态：ok / dead（404 或不是图片）/ unknown（连不上，可能只是本机网络问题）。

    只替换 dead。用「连不上」判死会把大量境外图床误伤成自建文字台标，
    而用户那边其实是好的。
    """
    if not url:
        return "dead"
    try:
        req = urllib.request.Request(encodeURI(url), headers=IMAGE_HEADERS)
        with urllib.request.urlopen(req, timeout=10, context=CTX) as r:
            body = r.read(2048)
            ctype = r.headers.get('content-type', '')
            status = r.status
    except urllib.error.HTTPError as e:
        return "dead" if 400 <= e.code < 500 else "unknown"
    except Exception:
        return "unknown"
    if status == 200 and (body[:4] == b'\x89PNG' or body[:2] == b'\xff\xd8' or 'image' in ctype.lower()
                          or body[:4] == b'RIFF' or body[:2] == b'BM'):
        return "ok"
    return "dead"


def alive(url):
    return logo_state(url) == "ok"


def make_logo(name, section, out_path, size=256):
    top, bottom = PALETTE.get(section, DEFAULT_BG)
    img = Image.new('RGB', (size, size), top)
    d = ImageDraw.Draw(img)
    for y in range(size):
        t = y / size
        d.line([(0, y), (size, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    text = (name or '').strip(); margin = 18; avail = size - margin * 2
    max_per_line = 4 if len(text) > 4 else len(text)
    cut = (len(text) + 1) // 2
    lines = [text] if len(text) <= max_per_line else [text[:cut], text[cut:]]
    font = None
    for fs in range(96, 17, -2):
        font = load_font(fs)
        w = max(d.textbbox((0, 0), ln, font=font)[2] for ln in lines)
        if w <= avail: break
    ascent, descent = font.getmetrics()
    lh = ascent + descent + 4
    y0 = (size - lh * len(lines)) // 2
    for i, ln in enumerate(lines):
        bb = d.textbbox((0, 0), ln, font=font)
        d.text(((size - (bb[2]-bb[0])) // 2 - bb[0], y0 + i * lh), ln, font=font, fill=(255, 255, 255))
    img.save(out_path, 'PNG', optimize=True)

def _heal_main(path, logos_dir):
    data = json.load(open(path, encoding='utf-8'))
    rows = data['channels']
    def check(r):
        return r, logo_state(r.get('logo'))
    with concurrent.futures.ThreadPoolExecutor(24) as ex:
        results = list(ex.map(check, rows))
    dead = [r for r, state in results if state == 'dead']
    unknown = sum(1 for _, state in results if state == 'unknown')
    print(f'台标现状：{len(rows)-len(dead)-unknown} 可用 / {unknown} 本机连不上（保留原图） / {len(dead)} 失效')
    os.makedirs(logos_dir, exist_ok=True)
    for r in dead:
        fn = r['id'] + '.png'
        make_logo(r['name'], r['section'], os.path.join(logos_dir, fn))
        r['logo'] = SELF.format(r['id'])
    print(f'自托管生成 {len(dead)} 张，logo 已指向 jsdelivr')
    json.dump(data, open(path, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))


def repair_logos(out_dir):
    """把被上一版 heal 误伤成文字台标的频道恢复成原图床，再由 heal 重新判定。"""
    path = out_dir / 'channels.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    channels, _ = collect()
    restored = 0
    for row in data['channels']:
        if row.get('logo') != SELF.format(row['id']):
            continue
        original = (channels.get(norm_name(row['name'])) or {}).get('logo') or ''
        if original:
            row['logo'] = original
            restored += 1
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f'恢复原图床 {restored} 个')
    heal_logos(out_dir)



def heal_logos(out_dir: Path):
    """channels.json 里失效的台标换成自托管文字台标。"""
    _heal_main(str(out_dir / "channels.json"), str(out_dir / "logos"))


def looks_direct(url):
    """没探测过的兜底线只收「看起来是直出流」的地址。

    catvod.php / r.jdshipin.com / .ctv 这类中转页即使返回 200 也常常只是又一层
    playlist，进了清单只会让播放器白试一次（自动重试只有 3 次）。
    """
    return bool(re.search(r"\.(m3u8|flv|mp4|ts)(\?|#|$)", url.lower()))


def collect():
    channels = {}
    order = []

    def add(name, group, logo, ua, url, origin):
        if not name or not url:
            return
        low = url.lower()
        if low.startswith(("rtmp", "rtsp", "rtp", "udp", "p3p")):
            return
        if re.search("更新时间|更新至|公告", group or ""):
            return
        if re.match(r"^[0-9 每日更新:./-]+$", name.strip()):
            return
        key = norm_name(name)
        if not key:
            return
        if key not in channels:
            channels[key] = {"key": key, "name": name.strip(), "group": group or "", "logo": logo or "",
                             "section": section_of(group, name), "lines": [], "origins": []}
            order.append(key)
        entry = channels[key]
        if logo and not entry["logo"]:
            entry["logo"] = logo
        if group and not entry["group"]:
            entry["group"] = group
        for line in entry["lines"]:
            if line["url"] == url:
                return
        entry["lines"].append({"url": url, "ua": ua or ""})
        if origin not in entry["origins"]:
            entry["origins"].append(origin)

    for tag, url in SOURCES_M3U:
        code, body, _ = fetch(url, timeout=30, limit=8 << 20)
        if code != 200 or not body:
            print(f"[src] {tag} 拉取失败 HTTP {code}")
            continue
        text = body.decode("utf-8", "replace")
        items = parse_m3u(text) or parse_txt(text)
        print(f"[src] {tag} {len(items)} 条")
        for it in items:
            add(it["name"], it["group"], it["logo"], it["ua"], it["url"], tag)

    code, body, _ = fetch(SOURCE_JSON, timeout=30, limit=8 << 20)
    if code == 200 and body:
        rows = json.loads(body.decode("utf-8", "replace"))
        print(f"[src] 4K-Zhuiju {len(rows)} 条")
        for row in rows:
            sec = row.get("section") or ""
            if sec in ("主播原创", "一起看"):
                continue
            lines = row.get("lines") or []
            urls = [row.get("url") or ""] + [l.get("url") or "" for l in lines]
            for u in urls:
                add(row.get("name", ""), row.get("group", "") or sec, row.get("logo", ""),
                    row.get("ua", ""), u, "4kzhuiju")
    else:
        print(f"[src] 4K-Zhuiju 拉取失败 HTTP {code}")

    for name, url in EXTRA:
        key = norm_name(name)
        entry = channels.get(key)
        if entry is None:
            add(name, "", "", "", url, "extra")
            continue
        if not any(line["url"] == url for line in entry["lines"]):
            entry["lines"].insert(0, {"url": url, "ua": ""})
        if "extra" not in entry["origins"]:
            entry["origins"].append("extra")

    print(f"去重后 {len(order)} 个频道，{sum(len(c['lines']) for c in channels.values())} 条线路")
    return channels, order


def main():
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out_dir.mkdir(parents=True, exist_ok=True)
    previous = out_dir / "channels.json"
    before = 0
    if previous.exists():
        try:
            before = len(json.loads(previous.read_text(encoding="utf-8"))["channels"])
        except Exception:
            before = 0

    channels, order = collect()

    jobs = []
    for key in order:
        entry = channels[key]
        # 每个频道最多探 N 条候选（按主机轮转），把「备选线路」也探出来：
        # App 播放失败会自动换下一条，所以要知道哪条真的活、有多快。
        # 央卫视 / 港澳台 值得多探几条，地方台和影视轮播余量大，6 条够。
        budget = 8 if entry["section"] in ("央卫视", "港澳台") else 6
        buckets = defaultdict(list)
        for line in entry["lines"]:
            try:
                host = urllib.parse.urlsplit(line["url"]).hostname or ""
            except Exception:
                host = ""
            buckets[host].append(line)
        picked = []
        while len(picked) < budget and any(buckets.values()):
            for host in list(buckets):
                if not buckets[host]:
                    del buckets[host]
                    continue
                picked.append(buckets[host].pop(0))
                if len(picked) >= budget:
                    break
        jobs.extend((key, line) for line in picked)
    print(f"待探测 {len(jobs)} 条线路")
    alive = defaultdict(list)
    maybe = defaultdict(list)  # 本机连不上、但不像真死的候选（央卫视保留兜底）
    dead = Counter()
    probed = set()  # 已探测过的 (key, url)；备选线只从未探测过的里挑
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        futures = {pool.submit(probe, line["url"], line["ua"]): (key, line) for key, line in jobs}
        for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
            key, line = futures[future]
            probed.add((key, line["url"]))
            ok, kind, ms, kbs, why = future.result()
            if ok:
                alive[key].append({"url": line["url"], "kind": kind, "ua": line["ua"],
                                   "ms": ms, "kbs": kbs})
            else:
                dead[why.split(" ")[0]] += 1
                if why in ("HTTP 0", "HTTP 403"):
                    maybe[key].append(line)
            if i % 200 == 0:
                print(f"  探测 {i}/{len(jobs)}")

    # 补线：只探到一条活线的频道，再翻一批没探过的直出候选去探，
    # 探通了就补到最多 4 条。单线频道首选一挂就没有备用线路，是现在的主要短板。
    fill = []
    for key in order:
        have = alive.get(key, [])
        want = 4 - len(have)
        if want <= 0 or len(fill) >= FILL_LIMIT:
            continue
        hosts = set()
        for item in have:
            try:
                hosts.add(urllib.parse.urlsplit(item["url"]).hostname)
            except Exception:
                pass
        for line in channels[key]["lines"]:
            if want <= 0 or len(fill) >= FILL_LIMIT:
                break
            if (key, line["url"]) in probed or not looks_direct(line["url"]):
                continue
            try:
                h = urllib.parse.urlsplit(line["url"]).hostname
            except Exception:
                h = ""
            if h in hosts:
                continue
            hosts.add(h)
            probed.add((key, line["url"]))
            fill.append((key, line))
            want -= 1
    if fill:
        print(f"补线探测 {len(fill)} 条")
        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
            futures = {pool.submit(probe, line["url"], line["ua"]): (key, line) for key, line in fill}
            for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
                key, line = futures[future]
                ok, kind, ms, kbs, why = future.result()
                if ok:
                    alive[key].append({"url": line["url"], "kind": kind, "ua": line["ua"],
                                       "ms": ms, "kbs": kbs})
                elif why in ("HTTP 0", "HTTP 403"):
                    maybe[key].append(line)
                if i % 200 == 0:
                    print(f"  补线 {i}/{len(fill)}")

    rows = []
    for key in order:
        entry = channels[key]
        # 按实测码率降序：模块默认播第一条，也就是最快的那条。
        lines = sorted(alive.get(key, []), key=lambda x: (-x["kbs"], x["ms"]))
        # 探活的按速度排前面；最多 4 条 ——
        # guoapp 的 PlaybackRecovery.maxAttempts=3，再多的线路也轮不到。
        picked = [{"url": l["url"], "kind": l["kind"], "ua": l["ua"], "alive": 1, "kbs": l["kbs"]}
                  for l in lines[:4]]
        if not lines:
            # 本机连不上不代表用户那边播不了：央视 / 卫视 / 港澳台的地址经常按地域放行，
            # 这些台一旦剔除，用户最想看的就没了。保留「连不上 / 403」的候选（404、网页、自引用照旧剔），
            # 按主机去重后最多 4 条，正好用满播放器的 3 次自动换线。
            if entry["section"] not in ("央卫视", "港澳台"):
                continue
            hosts = set()
            picked = []
            for line in maybe.get(key, []):
                if not looks_direct(line["url"]):
                    continue
                try:
                    h = urllib.parse.urlsplit(line["url"]).hostname
                except Exception:
                    h = ""
                if h in hosts:
                    continue
                hosts.add(h)
                picked.append({"url": line["url"], "kind": kind_of(line["url"]), "ua": line["ua"],
                               "alive": 0, "kbs": 0})
                if len(picked) >= 4:
                    break
            if not picked:
                continue
        elif len(picked) < 2:
            # 只有一条活线时再补候选兜底（播放器至少还有一次自动重试的机会）。
            # 顺序很重要：先挑**没探测过**的直出线，再退而求其次挑探过失败的 ——
            # 已经探明死掉的线路不该再进清单。
            have = {l["url"] for l in picked}
            hosts = set()
            for l in picked:
                try:
                    hosts.add(urllib.parse.urlsplit(l["url"]).hostname)
                except Exception:
                    pass
            candidates = []
            for line in entry["lines"]:
                if line["url"] in have:
                    continue
                known = (key, line["url"]) in probed
                if not known and not looks_direct(line["url"]):
                    continue
                try:
                    h = urllib.parse.urlsplit(line["url"]).hostname
                except Exception:
                    h = ""
                if h in hosts:
                    continue
                candidates.append((1 if known else 0, line))
            candidates.sort(key=lambda x: x[0])
            for _, line in candidates[:2]:
                picked.append({"url": line["url"], "kind": kind_of(line["url"]), "ua": line["ua"],
                               "alive": 0, "kbs": 0})
        rows.append({
            "id": "live_" + format(zlib.crc32(entry["name"].encode()) & 0xFFFFFFFF, "08x"),
            "name": entry["name"],
            "section": entry["section"],
            "group": entry["group"],
            "logo": entry["logo"],
            "lines": picked,
            "ms": lines[0]["ms"] if lines else 0,
        })

    print("失败原因 top:", dead.most_common(6))
    print("存活频道:", len(rows), Counter(r["section"] for r in rows).most_common())
    print("带台标:", sum(1 for r in rows if r["logo"]))
    # 兜底保护：源站临时抽风时不要用空清单覆盖线上可用的清单。
    if not rows or (before and len(rows) < before * 0.6):
        print(f"存活 {len(rows)} 个频道，低于原有 {before} 的 60%，拒绝覆盖 {previous}")
        return 1
    rows.sort(key=lambda r: (KEEP_SECTIONS.index(r["section"]) if r["section"] in KEEP_SECTIONS else 9,
                             r["group"], r["name"]))
    payload = {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "channels": rows}
    previous.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("输出", previous, f"{previous.stat().st_size} bytes")
    heal_logos(out_dir)
    print("台标已自愈")
    return 0


if __name__ == "__main__":
    # --logos 只重做台标（会把上一版误伤成文字台标的频道恢复成原图床），不重新探活。
    if "--logos" in sys.argv:
        target = Path([a for a in sys.argv[1:] if not a.startswith("-")][0]) if len([a for a in sys.argv[1:] if not a.startswith("-")]) else Path(".")
        sys.exit(repair_logos(target))
    sys.exit(main())
