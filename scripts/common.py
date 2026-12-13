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


# 输出分组的固定顺序；"地方""港澳台" 会再按省份/地区拆成子组。
GROUP_ORDER = ["央视", "卫视", "地方", "港澳台", "体育", "影视",
               "少儿", "纪录", "新闻", "音乐", "其他", "国际"]

PROVINCES = ["北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江",
             "上海", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南",
             "湖北", "湖南", "广东", "广西", "海南", "重庆", "四川", "贵州",
             "云南", "西藏", "陕西", "甘肃", "青海", "宁夏", "新疆"]

# 地名关键词 → 省级区划。只放能明确归属的台名/市名/县名。
PROVINCE_KEYS = {
    "北京": ["北京"],
    "天津": ["天津"],
    "上海": ["上海", "第一财经"],
    "重庆": ["重庆", "铜梁", "璧山", "万州", "涪陵", "黔江", "永川", "江津", "合川"],
    "河北": ["河北", "石家庄", "唐山", "秦皇岛", "邯郸", "邢台", "保定", "张家口",
             "承德", "沧州", "廊坊", "衡水", "任丘", "昌黎", "滦平", "平泉", "兴隆", "清河"],
    "山西": ["山西", "太原", "大同", "阳泉", "长治", "晋城", "朔州", "晋中", "运城",
             "忻州", "临汾", "吕梁", "万荣", "太谷", "定襄", "怀仁", "平遥", "汾西",
             "长子", "古县"],
    "内蒙古": ["内蒙古", "呼和浩特", "包头", "乌海", "赤峰", "通辽", "鄂尔多斯",
               "呼伦贝尔", "巴彦淖尔", "乌兰察布", "锡林郭勒", "阿拉善", "兴安盟"],
    "辽宁": ["辽宁", "沈阳", "大连", "鞍山", "抚顺", "本溪", "丹东", "锦州", "营口",
             "阜新", "辽阳", "盘锦", "铁岭", "朝阳", "葫芦岛"],
    "吉林": ["吉林", "长春", "延边", "敦化", "德惠", "舒兰", "辉南", "汪清", "九台",
             "长白山", "长白", "四平", "通化", "松原", "白城", "辽源"],
    "黑龙江": ["黑龙江", "哈尔滨", "齐齐哈尔", "牡丹江", "佳木斯", "鸡西", "鹤岗",
               "双鸭山", "伊春", "七台河", "绥化", "黑河", "大兴安岭", "甘南", "龙江"],
    "江苏": ["江苏", "南京", "苏州", "无锡", "常州", "镇江", "扬州", "泰州", "南通",
             "徐州", "盐城", "淮安", "连云港", "宿迁", "句容", "新沂", "武进", "涟水",
             "沭阳", "靖江", "江阴", "昆山", "常熟", "张家港", "宜兴", "邳州", "兴化",
             "泰兴", "如皋", "海门"],
    "浙江": ["浙江", "杭州", "宁波", "温州", "绍兴", "湖州", "嘉兴", "金华", "台州",
             "丽水", "衢州", "舟山", "上虞", "余姚", "嵊州", "嵊泗", "平湖", "海宁",
             "萧山", "余杭", "文成", "新昌", "开化", "庆元", "松阳", "缙云", "龙泉",
             "龙游", "武义", "永嘉", "洞头", "象山", "诸暨", "兰溪", "东阳", "衢江",
             "遂昌", "普陀", "青田", "之江", "中国蓝", "云和", "苍南"],
    "安徽": ["安徽", "合肥", "芜湖", "蚌埠", "淮南", "马鞍山", "淮北", "铜陵", "安庆",
             "黄山", "滁州", "阜阳", "宿州", "六安", "亳州", "池州", "宣城", "固镇",
             "祁门", "广德"],
    "福建": ["福建", "福州", "厦门", "泉州", "漳州", "三明", "南平", "龙岩", "莆田",
             "宁德", "云霄", "海峡"],
    "江西": ["江西", "南昌", "景德镇", "萍乡", "九江", "新余", "鹰潭", "赣州", "吉安",
             "宜春", "抚州", "上饶"],
    "山东": ["山东", "济南", "青岛", "淄博", "枣庄", "东营", "烟台", "潍坊", "济宁",
             "泰安", "威海", "日照", "临沂", "德州", "聊城", "滨州", "菏泽"],
    "河南": ["河南", "郑州", "开封", "洛阳", "平顶山", "安阳", "鹤壁", "新乡", "焦作",
             "濮阳", "许昌", "漯河", "三门峡", "南阳", "商丘", "信阳", "周口", "驻马店",
             "济源"],
    "湖北": ["湖北", "武汉", "黄石", "十堰", "宜昌", "襄阳", "鄂州", "荆门", "孝感",
             "荆州", "黄冈", "咸宁", "随州", "恩施", "江夏"],
    "湖南": ["湖南", "长沙", "株洲", "湘潭", "衡阳", "邵阳", "岳阳", "常德", "张家界",
             "益阳", "郴州", "永州", "怀化", "娄底", "湘西"],
    "广东": ["广东", "广州", "深圳", "珠海", "汕头", "佛山", "韶关", "湛江", "肇庆",
             "江门", "茂名", "惠州", "梅州", "汕尾", "河源", "阳江", "清远", "东莞",
             "中山", "潮州", "揭阳", "云浮", "顺德", "番禺"],
    "广西": ["广西", "南宁", "柳州", "桂林", "梧州", "北海", "防城港", "钦州", "贵港",
             "玉林", "百色", "贺州", "河池", "来宾", "崇左", "宾阳", "灌阳"],
    "海南": ["海南", "海口", "三亚", "三沙", "儋州", "琼海", "南国"],
    "四川": ["四川", "成都", "自贡", "攀枝花", "泸州", "德阳", "绵阳", "广元", "遂宁",
             "内江", "乐山", "南充", "眉山", "宜宾", "广安", "达州", "雅安", "巴中",
             "资阳", "汶川", "泸县", "青川", "荥经", "井研", "乐至", "名山", "金川"],
    "贵州": ["贵州", "贵阳", "六盘水", "遵义", "安顺", "毕节", "铜仁", "黔西南",
             "黔东南", "黔南"],
    "云南": ["云南", "昆明", "曲靖", "玉溪", "保山", "昭通", "丽江", "普洱", "临沧",
             "楚雄", "红河", "文山", "西双版纳", "大理", "德宏", "怒江", "迪庆"],
    "西藏": ["西藏", "拉萨", "日喀则", "昌都", "林芝", "山南", "那曲", "阿里"],
    "陕西": ["陕西", "西安", "铜川", "宝鸡", "咸阳", "渭南", "延安", "汉中", "榆林",
             "安康", "商洛"],
    "甘肃": ["甘肃", "兰州", "嘉峪关", "金昌", "白银", "天水", "武威", "张掖", "平凉",
             "酒泉", "庆阳", "定西", "陇南", "临夏", "甘南州", "渭源", "天祝", "西峰",
             "秦安", "永昌"],
    "青海": ["青海", "西宁", "海东", "格尔木"],
    "宁夏": ["宁夏", "银川", "石嘴山", "吴忠", "固原", "中卫"],
    "新疆": ["新疆", "乌鲁木齐", "克拉玛依", "吐鲁番", "哈密", "玛纳斯", "喀什", "伊犁"],
}

# 港澳台：先判台湾（TVBS 含 TVB 前缀，必须先匹配），再香港，再澳门
HKMO_KEYS = [
    ("澳门", ["澳门", "澳视", "澳亚", "TDM", "莲花"]),
    ("台湾", ["台湾", "TVBS", "HBO", "东森", "中天", "中视", "八大", "公视", "华视", "台视",
              "民视", "纬来", "靖天", "靖洋", "龙华", "三立", "年代", "非凡", "大爱",
              "客家", "原民", "寰宇", "壹电视", "高点", "爱尔达", "博斯", "龙祥"]),
    ("香港", ["香港", "TVB", "翡翠", "明珠", "无线", "Viu", "HOY", "港台", "RTHK", "凤凰",
              "香港", "开电视", "有线", "星空"]),
]

_PLACE_LIST = sorted(((k, p) for p, ks in PROVINCE_KEYS.items() for k in ks),
                     key=lambda x: -len(x[0]))


def place_of(name):
    """台名 → 省级区划，认不出返回空。"""
    n = name or ""
    for k, p in _PLACE_LIST:
        if k in n:
            return p
    return ""


def hkmotw_of(name):
    n = (name or "").upper()
    for region, keys in HKMO_KEYS:
        for k in keys:
            if k.upper() in n:
                return region
    return ""


def refine_group(group, name):
    """把"地方""港澳台"拆成子组：地方·<省> / 港澳台·<地区>（幂等）。"""
    if "·" in (group or ""):
        return group
    if group in ("地方", "港澳台"):
        h = hkmotw_of(name)
        if h:
            return "港澳台·" + h
        if group == "港澳台":
            return "港澳台·港澳台其他"
        return "地方·" + (place_of(name) or "地方其他")
    return group


SUB_ORDER = {"地方": PROVINCES + ["地方其他"],
             "港澳台": ["香港", "澳门", "台湾", "港澳台其他"]}


def group_parts(g):
    """'地方·浙江' → ('地方', '浙江')；大组名自身 → ('央视', '央视')。"""
    sec, _, sub = (g or "").partition("·")
    sec = sec or "其他"
    return sec, (sub or sec)


def group_rank(g):
    """分组的排序权重：(大组序号, 子组序号)。子组名不带大组前缀，排序靠这里。"""
    base, sub = group_parts(g)
    i = GROUP_ORDER.index(base) if base in GROUP_ORDER else GROUP_ORDER.index("其他")
    order = SUB_ORDER.get(base, [])
    j = order.index(sub) if sub in order else (0 if sub == base else len(order))
    return (i, j)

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
        # 上游直接按地区分组（"香港"/"江苏"）时，连子组一起定下来
        h = hkmotw_of(g)
        if h:
            return "港澳台·" + h
        if g in ("地方", "本地", "城市", "市级", "县市", "地方台"):
            return "地方"
        for pat, label in GROUP_RULES:
            if re.search(pat, g, re.I):
                return label
        if re.search(r"频道$", g) or re.search(r"(省|市|频道)", g):
            return "地方"
        if re.search(r"^[A-Za-z;&]+$", g):
            return "国际"
        prov = place_of(g)
        if prov:
            return "地方·" + prov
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
