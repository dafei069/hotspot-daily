# -*- coding: utf-8 -*-
"""对每条热点生成结构化内容 + 配图，输出 draft.json（待审）与 feed.xml。
每条结构：标题 / 事件(客观陈述,含关键数字与官方表述) / 配图与图注(标图源) /
五段评论(710-771字,平均734) / 话题标签。
AI 优先，失败用等长降级文。配图本地化，失败回退 SVG。
先审后发：只写 draft.json，人工在 review.html 审核后导出 posts.json。
API Key 从环境变量 LLM_API_KEY 读取，绝不写进代码。
"""
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import requests

# ---------- 可配置 ----------
BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
MODEL = os.getenv("LLM_MODEL", "deepseek-chat")
API_KEY = os.getenv("LLM_API_KEY", "")

# 评论字数硬区间：710-771，目标平均 734
MIN_WORDS, MAX_WORDS, TARGET_WORDS = 710, 771, 734

SYSTEM_PROMPT = """你是热点评论员。针对给定热点写一段中文评论，严格遵守下列全部要求。

【事实铁律】
1. 摘要（如有）是唯一事实来源。只写摘要里明确出现的信息，不引入摘要外的任何事实、背景、数据、引语、人名。摘要没写的就写「据报道」「网传」，或说明暂不清楚。
2. 不猜测动机、不预判走向、不补充原因、不替任何一方立场说话。不做政治敏感评判，不站队、不煽动。

【结构：必须正好 5 个自然段，用空行分隔】
- 第 1 段（开头提出判断）：一两句亮明对这件事的核心判断，不绕弯。
- 第 2 段（分层分析一）：就事实本身分层说清，讲 WHAT——发生了什么、涉及谁。
- 第 3 段（分层分析二）：讲信息边界与来源，哪些已确认、哪些待核实。
- 第 4 段（分层分析三）：讲更广的一层关联或看待方式，不延伸编造。
- 第 5 段（具体影响 + 观点收束）：落到对普通人/相关方的具体影响，最后一句给出观点收束，不喊口号。

【字数：这是硬指标】
全文（含标点）必须控制在 710 到 771 字之间，越接近 734 字越好。不足 710 或超过 771 都算不合格。
五段大致均分，每约 145 字。

【输出】严格 JSON：{"comment": "第1段\\n\\n第2段\\n\\n第3段\\n\\n第4段\\n\\n第5段"}
只输出 JSON，不要代码块标记。"""

PLATFORM_COLORS = {
    "微博": "#e6162d", "知乎": "#0066ff", "头条": "#f04142",
    "抖音": "#161823", "百度": "#2932e1", "小红书": "#ff2442",
    "B站": "#fb7299", "掘金": "#2e69ff", "36氪": "#4285f4",
    "新浪": "#e61414", "IT之家": "#0078d4", "澎湃": "#1a1a1a",
}

TOPIC_THEMES = [
    ("#1f2d3d", "#2c5364", "科技"), ("#3a1c71", "#d76d77", "社会"),
    ("#0f3443", "#34e89e", "财经"), ("#42275a", "#734b6d", "文化"),
    ("#232526", "#414345", "时政"), ("#1a2980", "#26d0ce", "国际"),
    ("#5f2c82", "#49a09d", "生活"), ("#8e2de2", "#4a00e0", "体育"),
    ("#c31432", "#240b36", "突发"), ("#134e5e", "#71b280", "民生"),
]

# 三档范围关键词
CAT_FINANCE = ["金融", "保险", "监管", "宏观经济", "经济", "股", "基金", "银行", "证券",
               "楼市", "房价", "央行", "财政", "上市", "罚单", "证监会", "投资", "关税",
               "贸易", "经济工作", "GDP", "利率", "币", "支付", "信贷", "债券"]
CAT_COMPLIANCE = ["被查", "双开", "通报", "处分", "反腐", "落马", "受贿", "贪污", "处罚",
                  "违规", "违法", "立案", "调查", "纪检", "监察", "查处", "判决", "抓获",
                  "涉嫌", "纪律", "审查", "金融风险", "风险处置"]

TOPIC_GROUPS = [
    (["芯片", "AI", "人工智能", "科技", "手机", "发射", "航天", "机器人", "模型", "算力", "系统"], 0),
    (["被查", "通报", "事故", "判决", "警方", "调查", "立案", "双开", "处分"], 1),
    (["股", "经济", "房价", "基金", "涨", "跌", "公司", "裁员", "上市", "楼市", "金融", "罚单"], 2),
    (["电影", "电视剧", "演唱会", "演员", "导演", "音乐", "综艺", "文物", "歌", "去世"], 3),
    (["政策", "会议", "国务院", "部委", "人大", "政协", "部署", "峰会", "G20"], 4),
    (["美国", "特朗普", "俄", "乌克兰", "以色列", "日本", "欧盟", "关税", "外交", "普京"], 5),
    (["旅游", "养生", "健康", "天气", "美食", "假期", "高铁", "出行", "衣服", "车站"], 6),
    (["比赛", "夺冠", "球队", "奥运", "世界杯", "球员", "教练"], 7),
    (["地震", "火灾", "暴雨", "台风", "失联", "空难", "紧急"], 8),
    (["医保", "社保", "教育", "高考", "就业", "养老", "育儿", "医院", "学校", "粮食"], 9),
]


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def zh_len(s):
    """评论字数：按非空字符计（含标点），与前端展示口径一致。"""
    return len(re.sub(r"\s", "", s or ""))


def categorize(title, desc):
    """打范围标签：可多标签。返回 list，如 ['泛热点','财经金融','合规纪检']。"""
    text = (title + " " + desc)
    tags = ["泛热点"]  # 全网泛热点默认都收
    if any(k in text for k in CAT_FINANCE):
        tags.append("财经金融")
    if any(k in text for k in CAT_COMPLIANCE):
        tags.append("合规纪检")
    return tags


def pick_theme(text):
    for words, idx in TOPIC_GROUPS:
        if any(w in text for w in words):
            return TOPIC_THEMES[idx]
    return TOPIC_THEMES[sum(ord(c) for c in text) % len(TOPIC_THEMES)]


def esc_xml(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def make_cover(title, platform, idx):
    c1, c2, label = pick_theme(title)
    accent = PLATFORM_COLORS.get(platform, "#c0392b")
    t = clean(title)
    lines = [t[i:i + 11] for i in range(0, len(t), 11)][:4]
    if len(t) > 44:
        lines[-1] = lines[-1][:10] + "…"
    y0 = 250 - (len(lines) - 1) * 31
    title_svg = "".join(
        f'<text x="60" y="{y0 + i * 62}" fill="#fff" font-size="42" '
        f'font-weight="700" font-family="PingFang SC,Microsoft YaHei,sans-serif">{esc_xml(line)}</text>'
        for i, line in enumerate(lines))
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="500" viewBox="0 0 900 500">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/></linearGradient></defs>
<rect width="900" height="500" fill="url(#g)"/>
<circle cx="790" cy="90" r="150" fill="{accent}" opacity="0.28"/>
<circle cx="820" cy="420" r="90" fill="#fff" opacity="0.06"/>
<rect x="60" y="52" width="10" height="44" rx="5" fill="{accent}"/>
<text x="86" y="84" fill="#fff" font-size="26" opacity="0.9" font-family="PingFang SC,Microsoft YaHei,sans-serif">{esc_xml(label)} · {esc_xml(platform)}</text>
{title_svg}
<text x="60" y="452" fill="#fff" font-size="22" opacity="0.6" font-family="PingFang SC,Microsoft YaHei,sans-serif">今日热点 · NO.{idx:02d}</text>
</svg>'''


# ---------- 配图 ----------
IMG_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def _og_image_from_html(html):
    pats = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)',
    ]
    for p in pats:
        m = re.search(p, html, re.I)
        if m:
            u = m.group(1).strip()
            if u.startswith("//"):
                u = "https:" + u
            return u
    return None


def find_real_image(topic):
    embedded = (topic.get("img_url") or "").strip()
    if embedded:
        return embedded if not embedded.startswith("//") else "https:" + embedded
    url = topic.get("url", "")
    if not url:
        return None
    try:
        r = requests.get(url, headers=IMG_HEADERS, timeout=15, allow_redirects=True)
        return _og_image_from_html(r.text)
    except Exception:
        return None


def save_real_image(url, idx):
    try:
        r = requests.get(url, headers=IMG_HEADERS, timeout=20, stream=True)
        ct = r.headers.get("Content-Type", "")
        cl = int(r.headers.get("Content-Length") or 0)
        if "image" not in ct or cl > 8_000_000:
            return None
        path = f"covers/{idx:02d}.jpg"
        with open(path, "wb") as f:
            for chunk in r.iter_content(8192):
                f.write(chunk)
        if os.path.getsize(path) < 3000:
            os.remove(path)
            return None
        return path
    except Exception:
        return None


def image_caption(platform, is_real):
    """配图与图注：标出图源，资料图已注明。"""
    src = f"图源：{platform}热榜"
    if is_real:
        return f"{src}（资料图）"
    return f"{src} · 自动配图（示意图）"


# ---------- 事件客观陈述 ----------
def make_event(topic):
    """客观陈述，含关键数字与官方表述。优先用 desc，否则基于标题客观转述。"""
    desc = clean(topic.get("desc"))
    title = clean(topic["title"])
    plat = topic["platform"]
    if desc and len(desc) >= 20:
        # 提取数字
        nums = re.findall(r"\d+(?:\.\d+)?\s*(?:%|亿元|万元|人|天|年|月|日|项|场|起|位|架|公里)?", desc)
        num_note = f"其中提到的数据包括：{'、'.join(nums[:5])}。" if nums else ""
        return f"据{plat}热榜消息，{desc}{num_note}以上为公开信息原文内容，未作事实延伸。"
    return (f"据{plat}热榜公开信息，「{title}」位列当日热点榜单。"
            f"目前公开渠道可确认的信息为上述标题本身，更多细节尚待权威渠道进一步披露。")


# ---------- 话题标签 ----------
def make_tags(topic, cats):
    text = topic["title"] + " " + clean(topic.get("desc"))
    tags = []
    for words, idx in TOPIC_GROUPS:
        if any(w in text for w in words):
            tags.append(TOPIC_THEMES[idx][2])
            break
    if "财经金融" in cats:
        tags.append("财经")
    if "合规纪检" in cats:
        tags.append("合规")
    tags.append(topic["platform"])
    # 去重保序，最多 4 个
    seen, out = set(), []
    for t in tags:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return ["#" + t + "#" for t in out[:4]]


# ---------- AI 评论 ----------
_AI_BUFFERS = [
    "这一点，在传播时值得多留意一层。",
    "把已知与未知分开，本身就是一种克制。",
    "回到事实本身，判断才立得住。",
    "留给后续信息一点余地，并不削弱结论。",
    "对读者来说，区分事实与看法始终是最稳的办法。",
]


def converge_len(c):
    """把 AI 写出的五段评论收敛到 [MIN_WORDS, MAX_WORDS]，不再因字数偏差直接判失败。"""
    guard = 0
    while zh_len(c) < MIN_WORDS and guard < 20:
        parts = c.split("\n\n")
        parts[-1] += _AI_BUFFERS[guard % len(_AI_BUFFERS)]
        c = "\n\n".join(parts)
        guard += 1
    guard = 0
    while zh_len(c) > MAX_WORDS and guard < 40:
        parts = c.split("\n\n")
        # 优先从最长段尾部截句，尽量不破坏开头判断与结尾收束
        idx = max(range(len(parts)), key=lambda i: len(parts[i]))
        s = parts[idx]
        cut = s.rfind("。", 0, max(8, len(s) - 4))
        if cut > 20:
            parts[idx] = s[:cut + 1]
        else:
            parts[idx] = s[:-8].rstrip("，、； ") + "。"
        c = "\n\n".join(parts)
        guard += 1
    return c


def call_llm(topic, max_retry=4):
    desc = clean(topic.get("desc")) or "（该热点暂无公开摘要，仅有标题）"
    user = (f"热点标题：{topic['title']}\n"
            f"平台：{topic['platform']}\n"
            f"原始摘要：{desc}\n\n"
            f"请按 5 段结构写一篇 710-771 字的评论，只输出 JSON。")
    payload = {
        "model": MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                     {"role": "user", "content": user}],
        "temperature": 0.6, "max_tokens": 1600, "stream": False,
    }
    payload["thinking"] = {"type": "disabled"}
    for attempt in range(max_retry + 1):
        try:
            resp = requests.post(BASE_URL.rstrip("/") + "/chat/completions",
                                 headers={"Authorization": f"Bearer {API_KEY}",
                                          "Content-Type": "application/json"},
                                 json=payload, timeout=180)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"] or ""
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
            obj = json.loads(content)
            c = (obj.get("comment") or "").strip()
            # 只要 AI 写出 5 段、内容量合理，就收敛字数后返回（不再因字数偏差回退降级文）
            if c.count("\n\n") >= 4 and 380 <= zh_len(c) <= 1600:
                c = converge_len(c)
                return c
            print(f"      内容不合格({zh_len(c)}字/{c.count(chr(10)+chr(10))+1}段)，重试")
        except Exception as e:
            if attempt == max_retry:
                raise
            is429 = "429" in str(e) or "Too Many Requests" in str(e)
            # 429 长退避 + 抖动，避免 consecutive 限流；普通错误短退避
            base = 20 if is429 else 3
            wait = base * (2 ** attempt) + (attempt * 2)
            print(f"      第{attempt+1}次{'限流' if is429 else '错误'}，{wait}s后重试: {str(e)[:50]}")
            time.sleep(wait)
    raise RuntimeError("AI 评论生成失败（已重试）")


# ---------- 降级文：五段精确控字 ----------
def fallback(topic, idx):
    """五段降级文，控制在 710-771 字。用段落池拼装后校准字数。"""
    title = clean(topic["title"])
    plat = topic["platform"]
    desc = clean(topic.get("desc"))
    event = make_event(topic)

    p1 = (f"「{title}」冲上{plat}热榜，先给出判断：这条消息值得关注，但更值得先把事实边界划清楚。"
          f"热度说明它被很多人看到，不等于其中的每句话都已经在原始报道里得到核实。")
    p2 = (f"就事实本身看，{event}把它拆开，谁、做了什么、结果如何，几个要素摆清楚，"
          f"事件的轮廓才能成立；热榜呈现的多是浓缩过的摘要，背景和来龙去脉往往并不在其中，"
          f"因此这里不替它补充摘要之外的情节，只就已有信息作客观转述。")
    p3 = (f"再看信息来源。同一件事，不同渠道的转述重点会有差别，有的标了出处，有的是层层转述。"
          f"引用时回到原处核对、标明来源、保留原意，是避免歪曲最直接的办法。"
          f"当事人说了什么、媒体核实了什么、还有哪些没确认，分开列清楚，读者自己就能判断分量。")
    p4 = (f"放到更大的一层看，判断一条热点最稳的锚点始终是事实本身。"
          f"事实归事实，看法归看法，两者分开，才不会把推测混进事件。"
          f"把有限的公开信息如实说完，再说明哪些还待核实，既完整又不越界；"
          f"热榜会过去，但核对信息、区分事实与看法这套方法，对每一条消息都适用。")
    p5 = (f"落到具体影响上：对普通读者而言，最实际的做法是先记下已经确认的部分，"
          f"对未确认的部分保持关注、等待权威渠道更新，而不是急着拼出一个完整结论。"
          f"多核实一步、少猜一分，既是对这件事负责，也是对读到它的人负责。")

    paras = [p1, p2, p3, p4, p5]
    # 字数校准：以目标 734 为中心，增减"缓冲句"
    buffers_more = [
        "这一点，值得在传播时反复提醒。",
        "把已知和未知分开，本身就是一种克制。",
        "判断可以保留，事实必须先站稳。",
        "这也是阅读热点时最省心的一条经验。",
        "留一点余地给后续信息，并不影响判断的成立。",
    ]
    buffers_less = ["（此处信息以原文为准。）", "简述如上。", "不再延伸。"]
    guard = 0
    # 补到接近目标平均 734（留出余量，避免标题过长时超上限）
    while zh_len("\n\n".join(paras)) < TARGET_WORDS - 8 and guard < 12:
        paras[4] += buffers_more[guard % len(buffers_more)]
        guard += 1
    guard = 0
    while zh_len("\n\n".join(paras)) > MAX_WORDS and guard < 12:
        cur = paras[4]
        rep = next((b for b in buffers_less if b in cur), None)
        if rep:
            paras[4] = cur.replace(rep, "", 1)
        else:
            # 从末段尾部截句
            cut = cur.rfind("。", 0, len(cur) - 8)
            if cut > 40:
                paras[4] = cur[:cut + 1]
            else:
                break
        guard += 1
    return "\n\n".join(paras)


def is_compliant(topic):
    text = ((topic.get("title") or "") + " " + (topic.get("desc") or "")).lower()
    blocked = ("色情", "裸照", "裸聊", "招嫖", "成人网站", "赌博网站", "博彩平台",
               "网络赌场", "私彩", "贩毒", "吸毒", "制毒", "暴恐", "恐怖袭击",
               "邪教组织", "自制枪支", "买卖枪支")
    if not any(k in text for k in blocked):
        return True
    return any(s in text for s in ("警方", "破获", "查处", "打击", "判决", "抓获", "通报", "法院"))


def build_feed(posts, updated):
    """RSS 2.0。"""
    rss = ET.Element("rss", {"version": "2.0"})
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = "今日热点"
    ET.SubElement(ch, "link").text = "https://dafei069.github.io/hotspot-daily/"
    ET.SubElement(ch, "description").text = "全网热点事件 + 配图 + 评论，每日更新"
    ET.SubElement(ch, "language").text = "zh-CN"
    dt = datetime.strptime(updated, "%Y-%m-%d %H:%M") if updated else datetime.now()
    ET.SubElement(ch, "lastBuildDate").text = dt.strftime("%a, %d %b %Y %H:%M:%S +0800")
    for p in posts:
        it = ET.SubElement(ch, "item")
        ET.SubElement(it, "title").text = p["title"]
        ET.SubElement(it, "link").text = p.get("url") or ""
        ET.SubElement(it, "guid").text = p.get("url") or p["title"]
        ET.SubElement(it, "pubDate").text = dt.strftime("%a, %d %b %Y %H:%M:%S +0800")
        desc_text = f"【事件】{p['event']}\n\n【评论】{p['body']}\n\n{' '.join(p['tags'])}"
        ET.SubElement(it, "description").text = desc_text
    ET.ElementTree(rss).write("feed.xml", encoding="utf-8", xml_declaration=True)
    ET.ElementTree(rss).write("data/feed.xml", encoding="utf-8", xml_declaration=True)


def main():
    hot_path = "hot.json" if os.path.exists("hot.json") else "data/hot.json"
    with open(hot_path, encoding="utf-8") as f:
        hot = json.load(f)

    os.makedirs("covers", exist_ok=True)
    use_ai = bool(API_KEY)
    print(f"[info] AI 评论: {'开启' if use_ai else '关闭(降级文)'} | 目标 {MIN_WORDS}-{MAX_WORDS} 字")
    posts, skipped = [], 0
    for i, topic in enumerate(hot["items"], 1):
        if not is_compliant(topic):
            skipped += 1
            print(f"  [{i}] 合规过滤跳过: {topic['title'][:40]}")
            continue

        cats = categorize(topic["title"], clean(topic.get("desc")))
        event = make_event(topic)
        tags = make_tags(topic, cats)

        comment, source = "", "降级"
        if use_ai:
            if i > 1:
                time.sleep(6)  # 调用间隔，降低触发账号级 429 的概率
            try:
                comment, source = call_llm(topic), "AI"
            except Exception as e:
                print(f"  [{i}] AI 失败: {str(e)[:60]}")
        if not comment:
            comment = fallback(topic, i)
        n = zh_len(comment)
        print(f"  [{i}] {clean(topic['title'])[:26]} | {source} {n}字 {comment.count(chr(10)+chr(10))+1}段 {cats}")

        # 配图：自带图 -> og:image -> SVG
        cover_path, real_hit = None, False
        img_url = find_real_image(topic)
        if img_url:
            cover_path = save_real_image(img_url, i)
            real_hit = bool(cover_path)
        if not cover_path:
            cover_path = f"covers/{i:02d}.svg"
            with open(cover_path, "w", encoding="utf-8") as f:
                f.write(make_cover(topic["title"], topic["platform"], i))

        posts.append({
            "title": clean(topic["title"]),
            "event": event,
            "body": comment,
            "cover": cover_path,
            "cover_type": "real" if real_hit else "svg",
            "caption": image_caption(topic["platform"], real_hit),
            "tags": tags,
            "categories": cats,
            "url": topic.get("url", ""),
            "platform": topic["platform"],
        })

    result = {
        "updated_at": hot["updated_at"],
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "word_range": [MIN_WORDS, MAX_WORDS],
        "posts": posts,
    }
    os.makedirs("data", exist_ok=True)
    with open("draft.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    with open("data/draft.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    build_feed(posts, result["generated_at"])
    lens = [zh_len(p["body"]) for p in posts]
    avg = round(sum(lens) / len(lens)) if lens else 0
    print(f"[ok] 草稿 {len(posts)} 条（过滤 {skipped}），字数 {min(lens) if lens else 0}-{max(lens) if lens else 0} 平均 {avg} -> draft.json / feed.xml")


if __name__ == "__main__":
    main()
