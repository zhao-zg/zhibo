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


def probe(url, ua=None):
    """返回 (ok, kind, ms, 说明)。读多少都截断，直播流是没有尽头的。"""
    start = time.time()
    agent = ua or UA
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except Exception:
        host = ""
    sem = host_slot(host)
    sem.acquire()
    try:
        code, body, ctype = fetch(safe(url), ua=agent, limit=24576)
    finally:
        sem.release()
    ms = int((time.time() - start) * 1000)
    if code != 200 or not body:
        return False, kind_of(url), ms, f"HTTP {code}"
    head = body[:8000].decode("utf-8", "replace").lstrip("\ufeff").lstrip()
    if head.startswith("#EXTM3U"):
        lines = [x.strip() for x in head.split("\n") if x.strip() and not x.lstrip().startswith("#")]
        if "#EXT-X-STREAM-INF" in head:
            if not lines:
                return False, "M3U8", ms, "master 无变体"
            variant = lines[0] if lines[0].startswith("http") else urllib.parse.urljoin(url, lines[0])
            code2, body2, _ = fetch(safe(variant), ua=agent, limit=24576)
            head = body2[:8000].decode("utf-8", "replace")
            if code2 != 200 or not head.lstrip().startswith("#EXTM3U"):
                return False, "M3U8", ms, f"variant HTTP {code2}"
            lines = [x.strip() for x in head.split("\n") if x.strip() and not x.lstrip().startswith("#")]
        if not lines:
            return False, "M3U8", ms, "无分片"
        seg = lines[0] if lines[0].startswith("http") else urllib.parse.urljoin(url, lines[0])
        code3, body3, _ = fetch(safe(seg), timeout=5, ua=agent, limit=4096)
        if code3 != 200 or not body3:
            return False, "M3U8", ms, f"seg HTTP {code3}"
        return True, "M3U8", ms, "ok"
    if body[:3] == b"FLV" or "flv" in ctype.lower():
        return True, "FLV", ms, "ok"
    if "mp4" in ctype.lower() or "video" in ctype.lower():
        return True, "MP4", ms, "ok"
    return False, kind_of(url), ms, f"非流: {ctype[:30]}"


# ---------- 台标自愈：失效图床 → 本地生成文字台标 ----------
from PIL import Image, ImageDraw, ImageFont
import os

CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = {'User-Agent': 'Mozilla/5.0 (Linux; Android 13)'}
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

def alive(url):
    if not url: return False
    try:
        req = urllib.request.Request(encodeURI(url), headers=UA)
        with urllib.request.urlopen(req, timeout=10, context=CTX) as r:
            b = r.read(2048); ct = r.headers.get('content-type', '')
        return r.status == 200 and (b[:4] == b'\x89PNG' or b[:2] == b'\xff\xd8' or 'image' in ct or b[:4] == b'RIFF' or b[:2] == b'BM')
    except Exception:
        return False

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
        return r, alive(r.get('logo'))
    with concurrent.futures.ThreadPoolExecutor(24) as ex:
        results = list(ex.map(check, rows))
    dead = [r for r, ok in results if not ok]
    print(f'台标现状：{len(rows)-len(dead)} 可用 / {len(dead)} 失效')
    os.makedirs(logos_dir, exist_ok=True)
    for r in dead:
        fn = r['id'] + '.png'
        make_logo(r['name'], r['section'], os.path.join(logos_dir, fn))
        r['logo'] = SELF.format(r['id'])
    print(f'自托管生成 {len(dead)} 张，logo 已指向 jsdelivr')
    json.dump(data, open(path, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))



def heal_logos(out_dir: Path):
    """channels.json 里失效的台标换成自托管文字台标。"""
    _heal_main(str(out_dir / "channels.json"), str(out_dir / "logos"))


def main():
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out_dir.mkdir(parents=True, exist_ok=True)

    channels = {}
    order = []

    def add(name, group, logo, ua, url, origin):
        if not name or not url:
            return
        low = url.lower()
        if low.startswith(("rtmp", "rtsp", "rtp", "udp", "p3p")):
            return
        if ".php" in low and ".m3u8" not in low:
            pass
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

    print(f"去重后 {len(order)} 个频道，{sum(len(c['lines']) for c in channels.values())} 条线路")

    jobs = []
    for key in order:
        entry = channels[key]
        # 每个频道最多探 6 条候选（按主机轮转），把「备选线路」也探出来：
        # App 播放失败会自动换下一条，所以要知道哪条真的活、延迟多少。
        budget = 6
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
    dead = Counter()
    probed = set()  # 已探测过的 (key, url)；备选线只从未探测过的里挑
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        futures = {pool.submit(probe, line["url"], line["ua"]): (key, line) for key, line in jobs}
        for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
            key, line = futures[future]
            probed.add((key, line["url"]))
            ok, kind, ms, why = future.result()
            if ok:
                alive[key].append({"url": line["url"], "kind": kind, "ua": line["ua"], "ms": ms})
            else:
                dead[why.split(" ")[0]] += 1
            if i % 200 == 0:
                print(f"  探测 {i}/{len(jobs)}")

    rows = []
    for key in order:
        lines = sorted(alive.get(key, []), key=lambda x: x["ms"])
        if not lines:
            continue
        entry = channels[key]
        # 探活的按延迟排前面（App 先用最快的）；最多 4 条 ——
        # guoapp 的 PlaybackRecovery.maxAttempts=3，再多的线路也轮不到。
        picked = [{"url": l["url"], "kind": l["kind"], "ua": l["ua"], "alive": 1} for l in lines[:4]]
        if len(picked) < 2:
            # 只有一条活线时再补候选兜底（播放器至少还有一次自动重试的机会）。
            # 顺序很重要：先挑**没探测过**的线，再退而求其次挑探过失败的 ——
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
                try:
                    h = urllib.parse.urlsplit(line["url"]).hostname
                except Exception:
                    h = ""
                if h in hosts:
                    continue
                candidates.append((1 if (key, line["url"]) in probed else 0, line))
            candidates.sort(key=lambda x: x[0])
            for _, line in candidates[:2]:
                picked.append({"url": line["url"], "kind": kind_of(line["url"]), "ua": line["ua"], "alive": 0})
        rows.append({
            "id": "live_" + format(zlib.crc32(entry["name"].encode()) & 0xFFFFFFFF, "08x"),
            "name": entry["name"],
            "section": entry["section"],
            "group": entry["group"],
            "logo": entry["logo"],
            "lines": picked,
            "ms": lines[0]["ms"],
        })

    print("失败原因 top:", dead.most_common(6))
    print("存活频道:", len(rows), Counter(r["section"] for r in rows).most_common())
    print("带台标:", sum(1 for r in rows if r["logo"]))
    rows.sort(key=lambda r: (KEEP_SECTIONS.index(r["section"]) if r["section"] in KEEP_SECTIONS else 9,
                             r["group"], r["name"]))
    payload = {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "channels": rows}
    (out_dir / "channels.json").write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("输出", out_dir / "channels.json", f"{(out_dir / 'channels.json').stat().st_size} bytes")
    heal_logos(out_dir)
    print("台标已自愈")


if __name__ == "__main__":
    main()
