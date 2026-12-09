"""刷新 channels.json：拉公开 IPTV 清单 + 4K-Zhuiju 已探活资产，
全量探活后只保留当前可播的频道。

用法：python probe.py [输出目录，默认当前目录]
"""
import concurrent.futures
import json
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


def fetch(url, timeout=TIMEOUT, ua=None):
    req = urllib.request.Request(url, headers={"User-Agent": ua or UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return r.status, r.read(), r.headers.get("content-type", "")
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


def probe(url, ua=None):
    """返回 (ok, kind, ms, 说明)。"""
    start = time.time()
    agent = ua or UA
    code, body, ctype = fetch(safe(url), ua=agent)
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
            code2, body2, _ = fetch(safe(variant), ua=agent)
            head = body2[:8000].decode("utf-8", "replace")
            if code2 != 200 or not head.lstrip().startswith("#EXTM3U"):
                return False, "M3U8", ms, f"variant HTTP {code2}"
            lines = [x.strip() for x in head.split("\n") if x.strip() and not x.lstrip().startswith("#")]
        if not lines:
            return False, "M3U8", ms, "无分片"
        seg = lines[0] if lines[0].startswith("http") else urllib.parse.urljoin(url, lines[0])
        code3, body3, _ = fetch(safe(seg), timeout=5, ua=agent)
        if code3 != 200 or not body3:
            return False, "M3U8", ms, f"seg HTTP {code3}"
        return True, "M3U8", ms, "ok"
    if body[:3] == b"FLV" or "flv" in ctype.lower():
        return True, "FLV", ms, "ok"
    if "mp4" in ctype.lower() or "video" in ctype.lower():
        return True, "MP4", ms, "ok"
    return False, kind_of(url), ms, f"非流: {ctype[:30]}"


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
        code, body, _ = fetch(url, timeout=30)
        if code != 200 or not body:
            print(f"[src] {tag} 拉取失败 HTTP {code}")
            continue
        text = body.decode("utf-8", "replace")
        items = parse_m3u(text) or parse_txt(text)
        print(f"[src] {tag} {len(items)} 条")
        for it in items:
            add(it["name"], it["group"], it["logo"], it["ua"], it["url"], tag)

    code, body, _ = fetch(SOURCE_JSON, timeout=30)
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

    jobs = [(key, line) for key in order for line in channels[key]["lines"]]
    alive = defaultdict(list)
    dead = Counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        futures = {pool.submit(probe, line["url"], line["ua"]): (key, line) for key, line in jobs}
        for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
            key, line = futures[future]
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
        rows.append({
            "id": "live_" + format(zlib.crc32(entry["name"].encode()) & 0xFFFFFFFF, "08x"),
            "name": entry["name"],
            "section": entry["section"],
            "group": entry["group"],
            "logo": entry["logo"],
            "lines": [{"url": l["url"], "kind": l["kind"], "ua": l["ua"]} for l in lines[:3]],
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


if __name__ == "__main__":
    main()
