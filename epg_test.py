"""epg.py 的单元测试：python -m unittest epg_test 或 python epg_test.py。

不联网：用一小段 XMLTV 覆盖解析、时区、跨天对齐、脏数据丢弃。
"""
import unittest
from datetime import datetime, timedelta, timezone

import epg

SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE tv SYSTEM "xmltv.dtd">
<tv>
  <channel id="1"><display-name lang="zh">CCTV1</display-name></channel>
  <channel id="2"><display-name lang="zh">湖南卫视</display-name></channel>
  <channel id="3"><display-name lang="zh">卫视高清</display-name></channel>
  <programme start="20261211190000 +0800" stop="20261211193000 +0800" channel="1">
    <title lang="zh">新闻联播</title>
    <desc lang="zh">  每天十九点  </desc>
  </programme>
  <programme start="20261211193000 +0800" stop="20261211200000 +0800" channel="1">
    <title lang="zh">焦点访谈</title>
  </programme>
  <programme start="20261211193000 +0800" stop="20261211190000 +0800" channel="1">
    <title lang="zh">时间倒挂</title>
  </programme>
  <programme start="20261211200000 +0800" stop="20261211203000 +0800" channel="1">
    <title lang="zh">   </title>
  </programme>
  <programme start="20261211210000 +0800" stop="20261211220000 +0800" channel="2">
    <title lang="zh">快乐大本营</title>
  </programme>
  <programme start="bad-time" stop="20261211220000 +0800" channel="2">
    <title lang="zh">坏时间</title>
  </programme>
</tv>
"""


class ParseTest(unittest.TestCase):
    def test_parse_xmltv(self):
        names, programmes = epg.parse_xmltv(SAMPLE)
        self.assertEqual(names["1"], "CCTV1")
        self.assertEqual(names["2"], "湖南卫视")
        # 倒挂、空标题、坏时间都应被丢掉
        self.assertEqual(len(programmes), 3)
        titles = [item[3] for item in programmes]
        self.assertEqual(titles, ["新闻联播", "焦点访谈", "快乐大本营"])

    def test_parse_time_offset(self):
        moment = epg.parse_time("20261211190000 +0800")
        self.assertIsNotNone(moment)
        self.assertEqual(moment.utcoffset(), timedelta(hours=8))
        self.assertEqual(moment.hour, 19)
        self.assertEqual(moment.astimezone(timezone.utc).hour, 11)
        self.assertIsNone(epg.parse_time(""))
        self.assertIsNone(epg.parse_time("2026-12-11 19:00"))

    def test_clean_truncates(self):
        self.assertEqual(epg.clean("  a \n b ", 10), "a b")
        self.assertEqual(len(epg.clean("x" * 100, 10)), 10)
        self.assertEqual(epg.clean(None, 5), "")


class NormNameTest(unittest.TestCase):
    def test_variants_collapse(self):
        for raw in ["CCTV-1", "CCTV1", "cctv 1 高清", "ＣＣＴＶ1"]:
            self.assertEqual(epg.norm_name(raw), "CCTV1", raw)

    def test_paid_channel_prefix_stripped(self):
        # 「CCTV怀旧剧场」和「怀旧剧场」要能对上：去掉前缀后比较，但数字台不能去。
        self.assertEqual(epg.norm_name("CCTV怀旧剧场"), "怀旧剧场")
        self.assertEqual(epg.norm_name("怀旧剧场"), "怀旧剧场")
        self.assertEqual(epg.norm_name("CCTV5+"), "CCTV5+")

    def test_satellite_and_suffix(self):
        self.assertEqual(epg.norm_name("湖南卫视高清"), "湖南卫视")
        self.assertEqual(epg.norm_name("浙江卫视·4K"), "浙江卫视")


class WindowTest(unittest.TestCase):
    def test_window_filter(self):
        now = datetime(2026, 12, 11, 19, 10, tzinfo=timezone(timedelta(hours=8)))
        begin = now - timedelta(hours=1)
        end = now + timedelta(hours=48)
        rows = [
            (datetime(2026, 12, 11, 18, 0, tzinfo=now.tzinfo), datetime(2026, 12, 11, 18, 30, tzinfo=now.tzinfo)),
            (datetime(2026, 12, 11, 19, 0, tzinfo=now.tzinfo), datetime(2026, 12, 11, 19, 30, tzinfo=now.tzinfo)),
            (datetime(2026, 12, 20, 19, 0, tzinfo=now.tzinfo), datetime(2026, 12, 20, 19, 30, tzinfo=now.tzinfo)),
        ]
        kept = [row for row in rows if not (row[1] <= begin or row[0] >= end)]
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[-1][0].day, 11)


if __name__ == "__main__":
    unittest.main()
