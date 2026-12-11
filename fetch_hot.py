# -*- coding: utf-8 -*-
"""抓取全网热榜，去重后取 15 条，输出 data/hot.json。
平台与 API 均沿用已验证可用的配置（uapis.cn 12 平台）。
"""
import json
import os
import re
import time
import requests
from datetime import datetime

API = "https://uapis.cn/api/v1/misc/hotboard"
PLATFORMS = [
    "weibo", "zhihu", "toutiao", "douyin", "baidu", "xiaohongshu",
    "bilibili", "juejin", "36kr", "sina", "ithome", "thepaper",
]
PLATFORM_CN = {
    "weibo": "微博", "zhihu": "知乎", "toutiao": "头条",
    "douyin": "抖音", "baidu": "百度", "xiaohongshu": "小红书",
    "bilibili": "B站", "juejin": "掘金", "36kr": "36氪",
    "sina": "新浪", "ithome": "IT之家", "thepaper": "澎湃",
}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; HotDigest/2.0)"}
TARGET = 15


def clean(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text or "")).strip()


def norm(title):
    return re.sub(r"[\W_]+", "", title).lower()[:24]


def fetch_one(platform, retry=2):
    for i in range(retry + 1):
        try:
            r = requests.get(API, params={"type": platform}, headers=HEADERS, timeout=15)
            r.raise_for_status()
            items = r.json().get("list") or []
            out = []
            for it in items:
                title = clean(it.get("title"))
                if not title:
                    continue
                info = (it.get("extra") or {}).get("info") or []
                desc = ""
                for s in info:
                    if isinstance(s, str) and len(s) > len(title) + 4:
                        desc = clean(s)
                        break
                out.append({
                    "title": title,
                    "url": it.get("url") or "",
                    "desc": desc[:220],
                    "platform": PLATFORM_CN.get(platform, platform),
                    "hot": str(it.get("hot_value") or ""),
                })
            return out
        except Exception as e:
            if i == retry:
                print(f"[warn] {platform} 抓取失败: {e}")
                return []
            time.sleep(1.5 * (i + 1))
    return []


def main():
    pools = {p: fetch_one(p) for p in PLATFORMS}
    all_items, seen = [], set()
    # 轮转取，保证平台均衡：每轮每平台取 1 条
    for round_i in range(20):
        for p in PLATFORMS:
            pool = pools.get(p, [])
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
        print(f"  {i:>2}. [{it['platform']}] {it['title']}")


if __name__ == "__main__":
    main()
