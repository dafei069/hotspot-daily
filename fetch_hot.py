# -*- coding: utf-8 -*-
"""抓取百度热搜 + 今日头条热榜 + 微博热搜，去重后取 15 条，输出 hot.json。
- 百度 top.baidu.com：带 desc 摘要 + 配图
- 头条 hot-board：带配图
- 微博：走 uapis.cn 聚合（官方 ajax 接口 403 风控），无摘要、无配图
每条保留 img_url 供 generate.py 本地化配图。
"""
import json
import os
import re
import requests
from datetime import datetime

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
      "Accept-Language": "zh-CN,zh;q=0.9"}
BAIDU_API = "https://top.baidu.com/api/board?platform=pc&tab=realtime"
TOUTIAO_API = "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc"
WEIBO_API = "https://uapis.cn/api/v1/misc/hotboard"
TARGET = 15


def clean(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text or "")).strip()


def norm(title):
    return re.sub(r"[\W_]+", "", title).lower()[:24]


def fetch_baidu():
    out = []
    try:
        r = requests.get(BAIDU_API, headers=UA, timeout=20)
        r.raise_for_status()
        for card in (r.json().get("data") or {}).get("cards") or []:
            for it in card.get("content") or []:
                if not isinstance(it, dict):
                    continue
                title = clean(it.get("word"))
                if not title:
                    continue
                out.append({
                    "title": title,
                    "url": it.get("rawUrl") or it.get("url") or it.get("appUrl") or "",
                    "desc": clean(it.get("desc"))[:300],
                    "img_url": it.get("img") or "",
                    "hot": str(it.get("hotScore") or ""),
                    "platform": "百度",
                })
    except Exception as e:
        print(f"[warn] 百度热搜抓取失败: {e}")
    return out


def fetch_toutiao():
    out = []
    try:
        r = requests.get(TOUTIAO_API, headers=UA, timeout=20)
        r.raise_for_status()
        for it in (r.json().get("data") or []):
            title = clean(it.get("Title"))
            if not title:
                continue
            img = it.get("Image") or ""
            if isinstance(img, dict):
                img = img.get("url") or (img.get("url_list") or [{}])[0].get("url") or ""
            out.append({
                "title": title,
                "url": it.get("Url") or "",
                "desc": "",
                "img_url": img,
                "hot": str(it.get("HotValue") or ""),
                "platform": "头条",
            })
    except Exception as e:
        print(f"[warn] 头条热榜抓取失败: {e}")
    return out


def fetch_weibo():
    """微博热搜：官方 ajax 403，用 uapis.cn 聚合，无摘要无配图。"""
    out = []
    try:
        r = requests.get(WEIBO_API, params={"type": "weibo"}, headers=UA, timeout=20)
        r.raise_for_status()
        for it in (r.json().get("list") or []):
            title = clean(it.get("title"))
            if not title:
                continue
            info = (it.get("extra") or {}).get("info") or []
            desc = ""
            for s in info:
                if isinstance(s, str) and len(s) > len(title) + 2:
                    desc = clean(s)
                    break
            out.append({
                "title": title,
                "url": it.get("url") or "",
                "desc": desc[:300],
                "img_url": "",  # 微博聚合接口无配图，generate 阶段回退
                "hot": str(it.get("hot_value") or ""),
                "platform": "微博",
            })
    except Exception as e:
        print(f"[warn] 微博热搜抓取失败: {e}")
    return out


def main():
    baidu = fetch_baidu()
    toutiao = fetch_toutiao()
    weibo = fetch_weibo()
    print(f"[info] 百度 {len(baidu)} | 头条 {len(toutiao)} | 微博 {len(weibo)}")

    pools = {"baidu": baidu, "toutiao": toutiao, "weibo": weibo}
    order = ["baidu", "toutiao", "weibo"]
    all_items, seen = [], set()
    for round_i in range(30):
        for pf in order:
            pool = pools[pf]
            if round_i >= len(pool):
                continue
            item = pool[round_i]
            key = norm(item["title"])
            if key and key not in seen:
                seen.add(key)
                all_items.append(item)
            if len(all_items) >= TARGET:
                break
        if len(all_items) >= TARGET:
            break

    result = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "items": all_items[:TARGET],
    }
    os.makedirs("data", exist_ok=True)
    for path in ("hot.json", "data/hot.json"):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"[ok] 抓取到 {len(result['items'])} 条热点")
    for i, it in enumerate(result["items"], 1):
        print(f"  {i:>2}. [{it['platform']}] {it['title'][:34]} "
              f"({'摘要' if it['desc'] else '无摘要'}/{'配图' if it['img_url'] else '无图'})")


if __name__ == "__main__":
    main()
