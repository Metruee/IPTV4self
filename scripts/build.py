#!/usr/bin/env python3
"""下载上游 m3u → 解析 → 并发探测 → 去重分组 → 生成自己的 m3u。"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import re  # noqa: E402
from common import (fetch, parse_m3u, probe, norm_group, canon_channel,  # noqa: E402
                    quality_tier, load_blocklist, is_blocked, refine_group,
                    group_rank, group_parts)

JUNK = re.compile(
    r"更新时间|公告|测试|请勿|备用|防失联|广告|加群|QQ|Telegram|订阅|说明|空频道|无效"
    r"|支持作者|打赏|赞助|^▶|精选\d+首|^解说_|\d{4}年春晚"
    r"|^\d{8}[\s\d:：.\-]*$|^\d{1,2}[:：]\d{2}$|台标", re.I)
# 畸形上游行会把属性尾巴当频道名，这类必须丢掉
BAD_NAME = re.compile(r"tvg-name=|group-title=|tvg-logo=|tvg-id=|https?://|Mozilla/|like Gecko", re.I)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "output")

WORKERS = int(os.environ.get("PROBE_WORKERS", "48"))
TIMEOUT = float(os.environ.get("PROBE_TIMEOUT", "8"))
MAX_PER_NAME = int(os.environ.get("MAX_PER_NAME", "1"))
MAX_PER_UPSTREAM = int(os.environ.get("MAX_PER_UPSTREAM", "2500"))
MAX_TOTAL = int(os.environ.get("MAX_TOTAL", "9000"))
NAME_MAXLEN = 32


def load_direct():
    """config/direct.json：单台直链，不走 m3u 解析，直接进探测流程。"""
    p = os.path.join(ROOT, "config", "direct.json")
    if not os.path.exists(p):
        return []
    out = []
    for e in json.load(open(p, encoding="utf-8")):
        if not e.get("enabled", True):
            continue
        u = (e.get("url") or "").strip()
        n = (e.get("name") or "").strip()
        if not u.startswith("http") or not n:
            continue
        out.append({"name": n, "url": u, "logo": e.get("logo", ""),
                    "group": "", "_group": e.get("group", ""),
                    "trusted": e.get("trusted", True)})
    return out


def load_upstreams():
    blocked = load_blocklist()
    items, seen = [], set()
    for name in ("upstreams.json", "discovered.json"):
        p = os.path.join(ROOT, "config" if name == "upstreams.json" else "output", name)
        if not os.path.exists(p):
            continue
        for e in json.load(open(p, encoding="utf-8")):
            if not e.get("enabled", True):
                continue
            u = e["url"]
            if u in seen or is_blocked(u, blocked):
                continue
            seen.add(u)
            items.append(e)
    return items


def usable(name):
    """频道名是否像个正常台名。"""
    n = (name or "").strip()
    if len(n) < 2 or len(n) > 80:
        return False
    return not (JUNK.search(n) or BAD_NAME.search(n))


def cctv_num(name):
    m = re.match(r"^CCTV(\d+)", name or "")
    return int(m.group(1)) if m else 99


def pick_key(c):
    """同一频道多条线路的排序：清晰度 > 协议 > 时延。"""
    kind = {"m3u8": 0, "ts": 1, "media": 2, "binary": 3}.get(c.get("kind"), 4)
    return (-c.get("quality", 0), kind, c.get("latency", 99999))


def main():
    t_start = time.time()
    ups = load_upstreams()
    print("上游 %d 个" % len(ups), flush=True)

    raw = []          # (source, ch)
    src_stats = {}

    # 单台直连放最前面：MAX_TOTAL 截断时，人工精选的不会被挤掉
    direct = load_direct()
    for d in direct:
        raw.append(("direct", d))
    if direct:
        src_stats["direct"] = len(direct)
        print("直连单台 %d 个" % len(direct), flush=True)

    def _pull(e):
        try:
            return e, parse_m3u(fetch(e["url"], timeout=25)), None
        except Exception as ex:  # noqa: BLE001
            return e, [], ex

    with ThreadPoolExecutor(max_workers=8) as pool:
        for e, chs, err in pool.map(_pull, ups):
            if err is not None:
                src_stats[e["name"]] = -1
                print("  %-28s 失败 %s" % (e["name"], str(err)[:50]), flush=True)
                continue
            for c in chs[:MAX_PER_UPSTREAM]:
                raw.append((e["name"], c))
            src_stats[e["name"]] = len(chs)
            print("  %-28s %4d 条" % (e["name"], len(chs)), flush=True)

    # URL 去重
    uniq, seen = [], set()
    for src, c in raw:
        u = c.get("url", "").strip()
        if not u.startswith("http") or u in seen:
            continue
        seen.add(u)
        c["source"] = src
        uniq.append(c)
        if len(uniq) >= MAX_TOTAL:
            break
    print("去重后 %d 个流（原始 %d）" % (len(uniq), len(raw)), flush=True)

    # 并发探测
    results = []
    unverified = []
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = {pool.submit(probe, c["url"], TIMEOUT): c for c in uniq}
        for f in as_completed(futs):
            c = futs[f]
            try:
                r = f.result()
            except Exception as ex:  # noqa: BLE001
                r = {"ok": False, "latency": 99999, "kind": "", "err": str(ex)[:40]}
            done += 1
            if done % 200 == 0:
                print("  探测 %d/%d ..." % (done, len(uniq)), flush=True)
            if r["ok"]:
                c.update(r)
                results.append(c)
            elif c.get("trusted"):
                # 人工验过的单台直链：GitHub 机房（美国）连不上不代表你连不上，
                # 保留在列表里，标 latency=9999 / kind=unverified，排在组内最后
                c.update({"latency": 9999, "kind": "unverified", "err": r.get("err", "")})
                results.append(c)
                unverified.append(c)
    if unverified:
        print("其中 %d 条是人工验过但本轮探测失败的直链（保留）：%s"
              % (len(unverified), "、".join(x["name"] for x in unverified[:6])), flush=True)
    print("存活 %d / %d（%.1f%%）" % (len(results), len(uniq),
                                 100.0 * len(results) / max(1, len(uniq))), flush=True)

    # 归一去重：同一频道只留一条 —— 清晰度最高，同清晰度取时延最低
    by_key = {}
    junk_n = 0
    for c in results:
        if not usable(c.get("name")):
            junk_n += 1
            continue
        c["quality"] = quality_tier(c.get("name"), c["url"])
        key, disp = canon_channel(c["name"])
        c["key"] = key
        c["name"] = disp
        hint = c.get("_group") or ""
        raw_group = hint if hint else refine_group(norm_group(c.get("group"), disp), disp)
        c["section"], c["group"] = group_parts(raw_group)
        by_key.setdefault(key, []).append(c)

    final = []
    for key, lst in by_key.items():
        # 组别取候选里最靠前的那个：CCTV9 同时出现在央视/国际时归央视
        grp = min(lst, key=lambda x: group_rank(x["section"] + "·" + x["group"]))
        lst.sort(key=pick_key)
        for c in lst[:MAX_PER_NAME]:
            final.append(dict(c, group=grp["group"], section=grp["section"]))
    print("归一去重：%d 个流 → %d 个频道（同名多线路砍掉 %d 条，脏名 %d 条）"
          % (len(results), len(final), len(results) - junk_n - len(final), junk_n), flush=True)

    # 排序：分组固定顺序 → 央视按台号 → 其余按台名 → 时延
    def gkey(c):
        g = c["section"] + "·" + c["group"]
        if c["section"] == "央视":
            return (group_rank(g), cctv_num(c["name"]), c["name"], c.get("latency", 99999))
        return (group_rank(g), 0, c["name"], c.get("latency", 99999))
    final.sort(key=gkey)

    os.makedirs(OUT, exist_ok=True)

    def _emit(items, path):
        lines = ["#EXTM3U"]
        for c in items:
            name = c.get("name", "").strip()
            if not usable(name):
                continue
            if len(name) > NAME_MAXLEN:
                name = (re.split(r"[（(]", name)[0].strip() or name)[:NAME_MAXLEN].strip()
            logo = c.get("logo", "")
            attrs = 'tvg-name="%s"' % name.replace('"', "")
            if logo:
                attrs += ' tvg-logo="%s"' % logo.replace('"', "")
            attrs += ' group-title="%s"' % c["group"]
            lines.append("#EXTINF:-1 %s,%s" % (attrs, name))
            lines.append(c["url"])
        open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        return (len(lines) - 1) // 2

    n_all = _emit(final, os.path.join(OUT, "iptv.m3u"))
    cn = [c for c in final if c["section"] != "国际"]
    n_cn = _emit(cn, os.path.join(OUT, "cn.m3u"))
    print("全量 %d 个频道 / 中文精简 %d 个" % (n_all, n_cn), flush=True)

    # 统计
    groups = {}
    for c in final:
        groups[c["group"]] = groups.get(c["group"], 0) + 1
    by_src = {}
    for c in final:
        by_src[c["source"]] = by_src.get(c["source"], 0) + 1

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_sec": round(time.time() - t_start, 1),
        "upstreams": len(ups),
        "raw": len(raw),
        "unique": len(uniq),
        "alive": len(results),
        "alive_rate": round(100.0 * len(results) / max(1, len(uniq)), 1),
        "output_channels": len(final),
        "output_cn": len(cn),
        "unverified": [{"name": c["name"], "url": c["url"], "source": c["source"],
                        "err": c.get("err", "")} for c in unverified],
        "dedup": {"alive_streams": len(results) - junk_n, "channels": len(final),
                  "dropped_lines": len(results) - junk_n - len(final), "junk_names": junk_n},
        "groups": dict(sorted(groups.items(), key=lambda kv: -kv[1])),
        "by_source": dict(sorted(by_src.items(), key=lambda kv: -kv[1])),
        "per_upstream": src_stats,
        "channels": [{"name": c.get("name"), "url": c["url"], "group": c["group"],
                      "section": c["section"],
                      "quality": c.get("quality"), "latency": c.get("latency"),
                      "kind": c.get("kind"), "source": c["source"]} for c in final],
    }
    json.dump(report, open(os.path.join(OUT, "report.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("\n输出 %d 个频道 → output/iptv.m3u" % len(final), flush=True)
    print("分组:", json.dumps(groups, ensure_ascii=False), flush=True)
    print("来源:", json.dumps(by_src, ensure_ascii=False), flush=True)
    print("耗时 %.1fs" % (time.time() - t_start), flush=True)


if __name__ == "__main__":
    main()
