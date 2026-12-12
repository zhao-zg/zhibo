"""刷新 epg.json：拉公开 XMLTV 节目单，按频道名对齐 channels.json 的频道 id。

用法：python epg.py [输出目录，默认当前目录]

- 只用标准库，不依赖 PIL / 第三方包（GitHub Action 里直接跑）。
- 只保留「现在起 48 小时」内的节目；没有节目单的频道不出现在输出里。
- 频道对不上的直接跳过，不编造数据。
"""
import gzip
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

SOURCES = [
    "http://epg.51zmt.top:8000/e2.xml.gz",
    "http://epg.51zmt.top:8000/e.xml.gz",
]
UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36"
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
LOCAL_TZ = timezone(timedelta(hours=8))
KEEP_HOURS = 48
MIN_MINUTES = 1
MAX_MINUTES = 24 * 60
MAX_DESCRIPTION = 80
MAX_TITLE = 80
# 归一化后的别名：键是本站频道名，值是 51zmt 的叫法。
ALIASES = {
    "CETV1": "中国教育1",
    "CETV2": "中国教育2",
    "TVBPEARL": "明珠",
    "TVBJ2": "J2",
    "TVB翡翠": "翡翠",
}


def fetch(url, timeout=180):
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=timeout, context=CTX) as response:
        return response.read()


def decode(body):
    """两种源都有：e.xml.gz 是真 gzip，e2.xml.gz 其实是明文 XML，两种都吃。"""
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    return body.decode("utf-8", "replace")


def parse_xmltv(text):
    """返回 ({epg_id: 名称}, [(epg_id, start, stop, 标题, 简介)])。"""
    text = re.sub(r"<!DOCTYPE[^>]*>", "", text, count=1)
    root = ET.fromstring(text)
    names = {}
    for node in root.findall("channel"):
        epg_id = (node.get("id") or "").strip()
        label = ""
        for child in node.findall("display-name"):
            label = (child.text or "").strip()
            if label:
                break
        if epg_id and label:
            names[epg_id] = label
    programmes = []
    for node in root.findall("programme"):
        epg_id = (node.get("channel") or "").strip()
        start = parse_time(node.get("start"))
        stop = parse_time(node.get("stop"))
        if not epg_id or start is None or stop is None or stop <= start:
            continue
        title = ""
        for child in node.findall("title"):
            title = clean(child.text, MAX_TITLE)
            if title:
                break
        if not title:
            continue
        description = ""
        for child in node.findall("desc"):
            description = clean(child.text, MAX_DESCRIPTION)
            if description:
                break
        programmes.append((epg_id, start, stop, title, description))
    return names, programmes


def parse_time(raw):
    value = (raw or "").strip()
    match = re.match(r"^(\d{14})\s*([+-]\d{4})?$", value)
    if not match:
        return None
    try:
        moment = datetime.strptime(match.group(1), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    offset = match.group(2)
    if offset:
        sign = 1 if offset[0] == "+" else -1
        delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[3:5]))
        return moment.replace(tzinfo=timezone(sign * delta))
    return moment.replace(tzinfo=LOCAL_TZ)


def clean(text, limit):
    value = re.sub(r"\s+", " ", text or "").strip()
    return value[:limit]


def norm_name(name):
    """与 probe.py 同一口径：去符号、全角转半角、CCTV 前缀只在跟数字时保留。"""
    text = re.sub(r"[\s\u3000·\-_（）()\[\]【】]", "", name or "").upper()
    text = text.replace("ＣＣＴＶ", "CCTV").replace("CCTV-", "CCTV")
    text = re.sub(r"^CCTV(?!\d)", "", text)
    text = text.replace("记录", "纪录").replace("精采", "精彩")
    text = re.sub(r"(高清|超清|标清|蓝光|HD|SD|4K|1080P|720P)$", "", text)
    text = re.sub(r"(\d+)综合$", r"\1", text)
    if len(text) > 2:
        text = re.sub(r"台$", "", text)
    return ALIASES.get(text, text)


def main():
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out_dir.mkdir(parents=True, exist_ok=True)
    channels_file = out_dir / "channels.json"
    if not channels_file.exists():
        raise SystemExit(f"缺少 {channels_file}，先跑 probe.py")

    # 51zmt 的 e.xml.gz 是大陆频道、e2.xml.gz 是港澳台与国际频道，
    # 两边 id 都是数字且各自独立，所以合并时给 id 加源前缀避免撞车。
    names = {}
    programmes = []
    for index, source in enumerate(SOURCES):
        try:
            body = fetch(source)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            print(f"[src] {source} 拉取失败：{error}")
            continue
        text = decode(body)
        try:
            source_names, source_programmes = parse_xmltv(text)
        except ET.ParseError as error:
            print(f"[src] {source} 解析失败：{error}")
            continue
        prefix = f"{index}:"
        for epg_id, label in source_names.items():
            names[prefix + epg_id] = label
        for epg_id, start, stop, title, description in source_programmes:
            programmes.append((prefix + epg_id, start, stop, title, description))
        print(f"[src] {source} 频道 {len(source_names)} 个，节目 {len(source_programmes)} 条")
    if not programmes:
        raise SystemExit("所有 EPG 源都不可用，保留旧 epg.json")

    by_name = {}
    for epg_id, label in names.items():
        key = norm_name(label)
        if key and key not in by_name:
            by_name[key] = epg_id

    now = datetime.now(LOCAL_TZ)
    begin = now - timedelta(hours=1)
    end = now + timedelta(hours=KEEP_HOURS)

    grouped = {}
    for epg_id, start, stop, title, description in programmes:
        if stop <= begin or start >= end:
            continue
        grouped.setdefault(epg_id, []).append((start, stop, title, description))

    data = json.loads(channels_file.read_text(encoding="utf-8"))
    rows = data.get("channels") or []
    output = {}
    matched_names = set()
    for row in rows:
        key = norm_name(row.get("name"))
        epg_id = by_name.get(key)
        if not epg_id or epg_id in matched_names:
            continue
        items = grouped.get(epg_id)
        if not items:
            continue
        packed = []
        for start, stop, title, description in sorted(items):
            minutes = int((stop - start).total_seconds() // 60)
            minutes = max(MIN_MINUTES, min(MAX_MINUTES, minutes))
            entry = [int(start.timestamp() * 1000), minutes, title]
            if description:
                entry.append(description)
            packed.append(entry)
        if packed:
            output[row["id"]] = packed
            matched_names.add(epg_id)

    payload = {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "channels": output,
    }
    target = out_dir / "epg.json"
    target.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    programs = sum(len(items) for items in output.values())
    print(f"覆盖频道 {len(output)}/{len(rows)}，节目 {programs} 条，{target.stat().st_size} 字节")
    print("输出", target)


if __name__ == "__main__":
    main()
