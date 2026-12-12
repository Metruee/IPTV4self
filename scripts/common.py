#!/usr/bin/env python3
"""公共工具：抓取、解析 m3u、连通性探测。

注意：显式禁用系统代理（urllib 会读取 macOS 系统代理设置，
本机开着 Clash 时会让所有探测都"假通过"）。
"""
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 显式不走代理；证书不校验（大量 IPTV 源证书不合规）
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=CTX),
)

GH_PROXY = "https://gh-proxy.com/"

ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')


def _host_of(url):
    m = re.match(r"https?://([^/:]+)", url or "")
    return m.group(1).lower() if m else ""


def fetch(url, timeout=20, retries=1):
    """抓取文本；raw.githubusercontent.com 失败时自动走 gh-proxy。"""
    candidates = [url]
    if "raw.githubusercontent.com" in url:
        candidates.append(GH_PROXY + url)
    last = None
    for attempt in range(retries + 1):
        for u in candidates:
            try:
                req = urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "*/*"})
                with OPENER.open(req, timeout=timeout) as r:
                    raw = r.read()
                if not raw:
                    continue
                return raw.decode("utf-8", "replace")
            except Exception as e:  # noqa: BLE001
                last = e
        time.sleep(1)
    raise RuntimeError("fetch failed: %s (%s)" % (url, last))


def _display_name(line):
    """取 #EXTINF 行里"第一个引号外逗号"之后的频道名。

    上游常有畸形行，属性值里带逗号（UA 串、频道描述），
    直接 split(",",1) 会把属性尾巴当成频道名。
    """
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif ch == "," and not quoted:
            return line[i + 1:].strip().strip('"').strip()
    return ""


def parse_m3u(text):
    """解析 m3u/m3u8 文本，返回 [{name,url,logo,group,attrs}]。"""
    out = []
    if not text:
        return out
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cur = None
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.upper().startswith("#EXTINF"):
            attrs = dict(ATTR_RE.findall(s))
            name = _display_name(s)
            cur = {
                "name": name or attrs.get("tvg-name", "").strip(),
                "logo": attrs.get("tvg-logo", "").strip(),
                "group": attrs.get("group-title", "").strip(),
                "attrs": attrs,
            }
        elif s.startswith("#"):
            continue
        elif cur is not None:
            cur["url"] = s
            out.append(cur)
            cur = None
    # 兼容纯 txt 格式：名称,url 或 名称$url
    if not out:
        for line in lines:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = re.split(r"[,，]", s, maxsplit=1)
            if len(parts) == 2 and re.match(r"https?://", parts[1].strip()):
                out.append({"name": parts[0].strip(), "url": parts[1].strip(),
                            "logo": "", "group": "", "attrs": {}})
    return out


# 输出分组的固定顺序；组内排序见 build.py。国际永远排最后。
GROUP_ORDER = ["央视", "卫视", "地方", "港澳台", "体育", "影视",
               "少儿", "纪录", "新闻", "音乐", "其他", "国际"]

GROUP_RULES = [
    (r"央[视视频]|CCTV|CGTN|央视", "央视"),
    (r"卫[视视]", "卫视"),
    (r"港澳|香港|台湾|澳门|明珠|翡翠|TVB|凤凰|港·澳·台|港奥台", "港澳台"),
    (r"体育|足球|篮球|赛事|NBA|英超|奥运", "体育"),
    (r"电影|影院|影迷|剧场|影视|剧集|电视剧|CHC", "影视"),
    (r"少儿|卡通|动漫|动画|儿童|KIDS", "少儿"),
    (r"纪录|纪实|探索|地理|文化|CULTURE", "纪录"),
    (r"音乐|MUSIC", "音乐"),
    (r"新闻|NEWS", "新闻"),
    (r"国际|海外|日韩|欧美|RELIGIOUS", "国际"),
    (r"频道|都市|城市|本地", "地方"),
]

EMOJI_RE = re.compile(
    "[" "🌀-🫿" "☀-➿" "🀀-🋿"
    "☀-➿" "️" "⬀-⯿" "\u24b6-\u24e9" "]+")


def _clean(g):
    g = EMOJI_RE.sub("", g or "")
    return re.sub(r"[\s_\-·]+", "", g).strip()


def norm_group(group, name):
    """分组：上游组名优先，组名不认识就退回看频道名，最后才落"其他"。"""
    g = _clean(group)
    if g and g not in ("未分类", "其他", "默认", "undefined", "Undefined", ""):
        for pat, label in GROUP_RULES:
            if re.search(pat, g, re.I):
                return label
        if re.search(r"频道$", g) or re.search(r"(省|市|频道)", g):
            return "地方"
        if re.search(r"^[A-Za-z;&]+$", g):
            return "国际"
    for pat, label in GROUP_RULES:
        if re.search(pat, name or "", re.I):
            return label
    # 纯外文台名归国际，别都堆进"其他"
    if re.search(r"[A-Za-z]{2,}", name or "") and not re.search(r"[\u4e00-\u9fff]", name or ""):
        return "国际"
    return "其他"


_BRACKET_RE = re.compile(r"[（(【\[][^）)】\]]*[）)】\]]")
_CCTV_RE = re.compile(r"^(?:CCTV|中央电视(?:台|总台)|央视)[-_ ]?(4K|8K|\d{1,2})(\+|PLUS)?")
_QUAL_TAIL_RE = re.compile(
    r"(?:\s*[-_·]?\s*(?:高清|超清|标清|蓝光|HDR|H\.?265|H\.?264|HEVC|FHD|UHD|HD|SD|"
    r"\d{3,4}[PI]|\d{2}FPS)\s*)+$", re.I)


def canon_channel(name):
    """把同一频道的不同写法归到一键。返回 (归一键, 展示名)。

    CCTV4 / CCTV-4 / CCTV 4 / CCTV4高清  → 同一个 CCTV4
    湖南卫视 / 湖南卫视HD / 湖南卫视-高清 → 同一个 湖南卫视
    """
    raw = (name or "").strip()
    if not raw:
        return "", ""
    s = re.sub(r"\s+", " ", EMOJI_RE.sub("", _BRACKET_RE.sub("", raw))).strip()
    flat = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff+]+", "", s.upper())

    m = _CCTV_RE.match(flat)
    if m:
        num = m.group(1)
        if num in ("4K", "8K"):
            return "CCTV" + num, "CCTV" + num
        disp = "CCTV" + str(int(num))
        if m.group(2):
            disp += "+"
        return disp, disp

    key = _QUAL_TAIL_RE.sub("", flat).lstrip("+")
    disp = _QUAL_TAIL_RE.sub("", s).strip(" -_·,")
    # 前缀后面跟中文台名（CCTV怀旧剧场 / 央视台球 / 怀旧剧场）→ 循环剥前缀，避免同一个台算两个
    pre = r"^(?:CCTV|央视)[\s\-_·:]{0,2}([\u4e00-\u9fff].*)$"
    for _ in range(3):
        m2 = re.match(pre, key)
        if not m2:
            break
        key = m2.group(1)
    for _ in range(3):
        m3 = re.match(pre, disp)
        if not m3:
            break
        disp = m3.group(1)
    return (key or disp), (disp or key)


_QUAL_PROBES = [
    (r"(?<![0-9a-z])8k(?![0-9a-z])", 9),
    (r"(?<![0-9a-z])4k(?![0-9a-z])", 8),
    (r"1080[pi]|(?:960|900)[pi]", 7),
    (r"(?<![0-9a-z])(?:fhd|fullhd)(?![0-9a-z])", 7),
    (r"720[pi]", 6),
    (r"(?<![0-9a-z])(?:hd|hq)(?![0-9a-z])", 6),
    (r"576[pi]", 5),
    (r"480[pi]", 4),
]
DEFAULT_QUALITY = 6  # 没标清晰度的按 720p 计，标了 1080p 的能赢它，标 576p 的赢不了


def _tier(text):
    t = (text or "").lower()
    for pat, q in _QUAL_PROBES:
        if re.search(pat, t):
            return q
    return 0


def quality_tier(name, url):
    """清晰度分级：URL 路径优先（/1080p/ 是源站自己的标注），其次频道名。"""
    path = (url or "").split("?", 1)[0]
    return _tier(path[-24:]) or _tier(name) or DEFAULT_QUALITY


def load_blocklist():
    """config/blocklist.json: {"urls": ["片段", ...]} —— 已知零产出的上游，抓取和发现都跳过。"""
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "config", "blocklist.json")
    if not os.path.exists(p):
        return []
    try:
        data = json.load(open(p, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    return [s for s in data.get("urls", []) if s]


def is_blocked(url, blocklist):
    return any(b in (url or "") for b in blocklist)


def probe(url, timeout=8):
    """探测单个流是否可用，返回 {ok, latency, kind, err}。"""
    t0 = time.time()
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": UA, "Accept": "*/*",
                     "Range": "bytes=0-2048",
                     "Connection": "close"},
        )
        with OPENER.open(req, timeout=timeout) as r:
            head = r.read(2048)
            ctype = (r.headers.get("Content-Type") or "").lower()
        lat = int((time.time() - t0) * 1000)
        s = head[:64].lstrip()
        if s.startswith(b"#EXTM3U"):
            return {"ok": True, "latency": lat, "kind": "m3u8", "err": ""}
        if head[:1] == b"\x47":
            return {"ok": True, "latency": lat, "kind": "ts", "err": ""}
        if "mpegurl" in ctype:
            return {"ok": True, "latency": lat, "kind": "m3u8", "err": ""}
        if ctype.startswith(("video/", "audio/")):
            return {"ok": True, "latency": lat, "kind": "media", "err": ""}
        if ctype.startswith(("application/octet-stream", "binary/octet-stream")) and head:
            return {"ok": True, "latency": lat, "kind": "binary", "err": ""}
        return {"ok": False, "latency": lat, "kind": "", "err": "ctype=" + (ctype[:30] or "empty")}
    except urllib.error.HTTPError as e:
        return {"ok": False, "latency": int((time.time() - t0) * 1000), "kind": "", "err": "HTTP%d" % e.code}
    except (socket.timeout, TimeoutError):
        return {"ok": False, "latency": timeout * 1000, "kind": "", "err": "timeout"}
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "timed out" in msg:
            msg = "timeout"
        return {"ok": False, "latency": int((time.time() - t0) * 1000), "kind": "", "err": msg[:40]}
