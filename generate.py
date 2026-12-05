# -*- coding: utf-8 -*-
"""原样呈现全网热榜热点（不加工、不评论），加配图，输出 posts.json。
兼容任意 OpenAI 格式的国产大模型：DeepSeek / 通义 / 智谱 / 硅基流动等。
API Key 从环境变量 LLM_API_KEY 读取，绝不写进代码。
封面策略：优先抓原文真实新闻配图（本地化存 covers/，不外链防盗链），
抓不到则回退到按平台色+关键词生成的 SVG 封面，保证不断更。
"""
import json
import os
import re
import time
from datetime import datetime

import requests

# ---------- 可配置：换厂商只改这 3 行 ----------
BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
MODEL = os.getenv("LLM_MODEL", "deepseek-flash")
API_KEY = os.getenv("LLM_API_KEY", "")

SYSTEM_PROMPT = """你是热点摘要评论员。任务：针对给定原始摘要写一段短评。
铁律：
1. 摘要是唯一事实来源，只写摘要里明确出现的信息，不引入摘要外的任何事实、背景、数据、引语；不确定的写"据报道/网传"。
2. 不猜测动机、不预判趋势、不补充原因、不替任何一方立场说话。
3. 摘要里没有的信息一律不写，宁可少写不可补全；不做政治敏感评判，不站队、不煽动。
4. 输出严格为 JSON：{"comment": "..."}
   - comment：150-300字，1-2自然段，口语化、信息密度高，
     只围绕摘要文字本身点明信息看点，不升华、不喊口号。
5. 只输出 JSON，不要代码块标记。"""

# 结尾互动提问的轮换池：AI 未给出新意提问时按序号取用，保证不重复
ENDING_QUESTIONS = [
    "如果这件事发生在你身边，你的第一反应会是什么？",
    "你觉得三年后再回头看，人们会怎么评价今天这个决定？",
    "换成你是当事人，你会做出同样的选择吗？为什么？",
    "这条消息里，最让你意外的是哪个细节？",
    "你身边有人正在经历类似的事吗？他们是怎么处理的？",
    "如果只能给这件事提一条建议，你会说什么？",
    "你更关心它带来的变化，还是它暴露出的问题？",
    "把它和你熟悉的一件事放在一起看，你会发现什么共同点？",
    "你愿意为这个观点点个赞，还是想反过来驳一句？",
    "下一个追问，你最希望媒体替你弄清楚哪一个？",
    "如果给这件事起个小标题，你会用哪五个字？",
    "你第一次听说它时，是相信还是怀疑？后来变了吗？",
    "你觉得普通人能从这里带走的一条经验是什么？",
    "这件事里，有没有哪个瞬间让你觉得「原来如此」？",
    "如果让你讲给完全不了解的人听，你会从哪句讲起？",
]

# 平台色：用于封面图，取各平台主色
PLATFORM_COLORS = {
    "微博": "#e6162d", "知乎": "#0066ff", "头条": "#f04142",
    "抖音": "#161823", "百度": "#2932e1", "小红书": "#ff2442",
    "B站": "#fb7299", "掘金": "#2e69ff", "36氪": "#4285f4",
    "新浪": "#e61414", "IT之家": "#0078d4", "澎湃": "#1a1a1a",
}

# 关键词 -> 配色主题（背景渐变 + 图形），让不同题材的封面"有特征"
# 每条为 (背景色1, 背景色2, 主题字)
TOPIC_THEMES = [
    ("#1f2d3d", "#2c5364", "科技"), ("#3a1c71", "#d76d77", "社会"),
    ("#0f3443", "#34e89e", "财经"), ("#42275a", "#734b6d", "文化"),
    ("#232526", "#414345", "时政"), ("#1a2980", "#26d0ce", "国际"),
    ("#5f2c82", "#49a09d", "生活"), ("#8e2de2", "#4a00e0", "体育"),
    ("#c31432", "#240b36", "突发"), ("#134e5e", "#71b280", "民生"),
]


def pick_theme(text):
    """按标题关键词挑主题，返回 (c1, c2, label)。"""
    groups = [
        (["芯片", "AI", "人工智能", "科技", "手机", "发射", "航天", "机器人", "模型", "算力"], 0),
        (["被查", "通报", "事故", "判决", "警方", "调查", "立案"], 1),
        (["股", "经济", "房价", "基金", "涨", "跌", "公司", "裁员", "上市", "楼市"], 2),
        (["电影", "电视剧", "演唱会", "演员", "导演", "书", "音乐", "综艺", "文物"], 3),
        (["政策", "会议", "国务院", "部委", "人大", "政协", "部署"], 4),
        (["美国", "特朗普", "俄", "乌克兰", "以色列", "日本", "欧盟", "关税", "外交"], 5),
        (["旅游", "养生", "健康", "天气", "菜", "美食", "假期", "高铁", "出行"], 6),
        (["比赛", "夺冠", "球队", "奥运", "世界杯", "球员", "教练"], 7),
        (["地震", "火灾", "暴雨", "台风", "失联", "空难", "紧急"], 8),
        (["医保", "社保", "教育", "高考", "就业", "养老", "育儿", "医院", "学校"], 9),
    ]
    for words, idx in groups:
        if any(w in text for w in words):
            return TOPIC_THEMES[idx]
    # 无命中时用标题字符和取模，保证同题材也各不相同
    return TOPIC_THEMES[sum(ord(c) for c in text) % len(TOPIC_THEMES)]


def make_cover(title, platform, idx):
    """生成 SVG 封面图字符串：平台主色徽标 + 题材渐变 + 大字标题。"""
    c1, c2, label = pick_theme(title)
    accent = PLATFORM_COLORS.get(platform, "#c0392b")
    # 标题折行：每行约 11 个汉字
    t = re.sub(r"\s+", " ", title).strip()
    lines = [t[i:i + 11] for i in range(0, len(t), 11)][:4]
    if len(t) > 44:
        lines[-1] = lines[-1][:10] + "…"
    y0 = 250 - (len(lines) - 1) * 31
    title_svg = "".join(
        f'<text x="60" y="{y0 + i * 62}" fill="#fff" font-size="42" '
        f'font-weight="700" font-family="PingFang SC,Microsoft YaHei,sans-serif">'
        f'{esc_xml(line)}</text>'
        for i, line in enumerate(lines)
    )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="500" viewBox="0 0 900 500">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/>
    </linearGradient>
  </defs>
  <rect width="900" height="500" fill="url(#g)"/>
  <circle cx="790" cy="90" r="150" fill="{accent}" opacity="0.28"/>
  <circle cx="820" cy="420" r="90" fill="#fff" opacity="0.06"/>
  <rect x="60" y="52" width="10" height="44" rx="5" fill="{accent}"/>
  <text x="86" y="84" fill="#fff" font-size="26" opacity="0.9" font-family="PingFang SC,Microsoft YaHei,sans-serif">{esc_xml(label)} · {esc_xml(platform)}</text>
  {title_svg}
  <text x="60" y="452" fill="#fff" font-size="22" opacity="0.6" font-family="PingFang SC,Microsoft YaHei,sans-serif">热点速览 · NO.{idx:02d}</text>
</svg>'''


def esc_xml(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


# ---------- 真实新闻配图：优先抓取，失败回退 SVG ----------
IMG_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def _og_image_from_html(html):
    """从 HTML 里提取 og:image / twitter:image 的真实图片 URL。"""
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
    """返回该热点的真实配图 URL，找不到返回 None。B站走封面 API。"""
    url, pf = topic.get("url", ""), topic.get("platform", "")
    if not url:
        return None
    # B站：视频封面 API 最可靠
    if pf == "B站":
        m = re.search(r"(BV[0-9A-Za-z]{10})", url)
        if m:
            try:
                d = requests.get(
                    f"https://api.bilibili.com/x/web-interface/view?bvid={m.group(1)}",
                    headers=IMG_HEADERS, timeout=12).json()
                pic = (d.get("data") or {}).get("pic")
                if pic:
                    return pic
            except Exception:
                pass
    # 通用：抓原文页 og:image
    try:
        r = requests.get(url, headers=IMG_HEADERS, timeout=15, allow_redirects=True)
        return _og_image_from_html(r.text)
    except Exception:
        return None


def save_real_image(url, idx):
    """下载真实图到 covers/NN.jpg。成功返回相对路径，失败返回 None。"""
    try:
        r = requests.get(url, headers=IMG_HEADERS, timeout=20, stream=True)
        ct = r.headers.get("Content-Type", "")
        cl = int(r.headers.get("Content-Length") or 0)
        # 必须是图片，且大于 15KB（过滤网站 logo 小图），小于 8MB
        if "image" not in ct or cl < 15000 or cl > 8_000_000:
            return None
        path = f"covers/{idx:02d}.jpg"
        with open(path, "wb") as f:
            for chunk in r.iter_content(8192):
                f.write(chunk)
        if os.path.getsize(path) < 15000:
            os.remove(path)
            return None
        return path
    except Exception:
        return None


def call_llm(topic, max_retry=3):
    """调用大模型，只针对摘要生成短评。失败重试 max_retry 次，仍失败才抛异常。"""
    user = (
        f"热点标题：{topic['title']}\n"
        f"原始摘要：{topic['desc']}\n\n"
        "请严格依据上面的原始摘要写一段短评，不得引入摘要之外的信息。"
    )
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        "temperature": 0.5,
        "max_tokens": 700,
        "stream": False,
    }
    # 部分模型默认开启思考模式，这里关闭以省钱提速；不支持的厂商会忽略该字段
    payload["thinking"] = {"type": "disabled"}

    last_err = None
    for attempt in range(max_retry + 1):
        try:
            resp = requests.post(
                BASE_URL.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {API_KEY}",
                         "Content-Type": "application/json"},
                json=payload,
                timeout=120,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"] or ""
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
            obj = json.loads(content)
            return (obj.get("comment") or "").strip()
        except Exception as e:
            last_err = e
            if attempt < max_retry:
                # 限流(429)用长退避，让窗口恢复；其他错误用短退避
                is_429 = "429" in str(e) or "Too Many Requests" in str(e)
                wait = (10 * (2 ** attempt)) if is_429 else (2 ** attempt)
                tag = "限流" if is_429 else "错误"
                print(f"      第{attempt+1}次{tag}，{wait}s后重试: {str(e)[:50]}")
                time.sleep(wait)
    raise last_err


CLICHE_ENDINGS = ("你怎么看", "你如何看待", "欢迎留言", "欢迎评论", "评论区见", "说说你的看法")


def has_cliche(body):
    return any(x in body[-120:] for x in CLICHE_ENDINGS)


# 降级文素材：多套开头、视角、分析、收尾，按序号错开组合，避免千篇一律
OPENERS = [
    "今天刷屏的「{t}」，来得并不突然。",
    "早上打开{tp}热榜，「{t}」已经挂在显眼的位置。",
    "如果只看标题，「{t}」像是一则普通消息；点开之后才发现没那么简单。",
    "「{t}」这件事，值得单独拿出来说说。",
    "围绕「{t}」的讨论，今天明显热了起来。",
    "又一条冲上热榜的消息：{t}。",
    "「{t}」为什么能引发这么大关注？答案藏在细节里。",
    "热榜每天都在换，但「{t}」这条留了下来。",
    "关于「{t}」，可以先从最朴素的问题问起：到底发生了什么。",
    "把「{t}」放回它发生的语境里，会更清楚它在说什么。",
    "一条「{t}」，把不少人的注意力集中到了一起。",
    "刷到「{t}」时，先别急着划走，它和后文有关。",
]

PERSPECTIVES = [
    "最先值得看的，是当事人自己的说法。当事人的叙述未必完整，却是理解这件事的起点；把它和公开信息对照着看，轮廓才会清晰。",
    "站在旁观者角度，最容易忽略的是时间线。事情往往不是一夜之间发生的，把前因后果按顺序排开，很多「意外」就顺理成章了。",
    "看一件事，先把信息来源分清楚：哪些是当事人自己讲的，哪些是媒体核实过的，哪些还只是网上的转述。三者分开摆，叙述的边界也就清楚了；在这个边界内说事，既不添油加醋，也不把传言当事实。",
    "热榜上的说法来源不一，有的是原始报道，有的是层层转述。引用时尽量回到原处核对，确认了再写进来；对暂时核不实的部分，就标明「来源未确认」，别把别人的推测当成已经发生的事实。",
    "关于这件事，能确认的只有公开信息里写明的那部分。信息之外的东西——当事人的动机、后续的走向、背后的原因——在权威说法出来之前，先看出处、看来源，再决定要不要采信，比凭印象补全一个故事要稳妥得多。",
    "普通人的感受同样重要。宏大的叙述之外，具体的人怎么被影响，才是判断一件事分量的真正标尺。",
    "媒体怎么呈现也值得留意。同一件事，标题的措辞不同，给人的第一印象就会差很多，这也是信息素养的一部分。",
    "还要看到不确定性：目前的信息未必是全部，任何笃定的结论都该留有余地，等待更多来源交叉印证。",
]

ANALYSES = [
    "回到这件事本身，公开信息里已经写明的部分，是最该先讲清楚的。至于还不知道的，如实说明「暂不清楚」，比硬补一个说法更可靠；把已知和未知分清楚，本身就是对事件最大的尊重。",
    "读这类消息，先确认事实，再看评论。事实以原始报道和权威渠道为准，评论可以有不同看法，但两者不能混在一起。一个环节被讨论，不代表其他环节也有问题；没有证据的延伸，写下来就成了猜测。",
    "这件事目前能确认的，就是已公开的那部分。后续如果有新的权威信息，再据此更新，不必急着给出一个完整结论。把有限的已知说清楚、把未知留在原处，比拼一个看似圆满的说法更接近事情本身。",
    "它也提醒我们，判断一件事不能只靠情绪。把事实、推测、立场分清楚，是信息过载时代最基本的能力。",
    "同一条消息，不同渠道的措辞会有差别。引用时标明出处、保留原意，是避免歪曲最直接的办法。讨论里的分歧可以存在，但那是看法的不同，不是事实的不同；把这两类分开，争论才不会跑偏。",
    "判断一条热点，最稳的锚点始终是事实本身。转述时少加修饰、少做延伸，原意反而不容易走样。至于它会热多久、会不会被下一条盖过，那是传播的事，和事件本身是什么，是两码事，不必混着说。",
    "把有限的公开信息如实转述清楚，再说明哪些还待核实，这样既完整又不越界。识别同类事件的共同点当然有用，但那需要足够的案例支撑；手上只有一条消息时，老老实实讲这一条，比拼凑一套规律更接近事情原貌。",
    "说到底，公众的关注是一种资源。用在哪里、持续多久，决定了这类事情能不能得到应有的回应。",
]

CLOSERS = [
    "把已知的信息摆在一起，态度可以保留，判断不必急着下。",
    "先记下事实，观点留给时间，这是眼下更稳妥的做法。",
    "等更多信息出来，再回头看今天的说法，或许会有新的感受。",
    "关注但不盲从，大概是面对热点最划算的姿态。",
    "事情还在发展，能确认的部分先确认，不能确认的先记着。",
    "放下手机之后，这件事还值得多想一会儿。",
    "与其站队，不如先弄清它的来龙去脉。",
    "热搜会过去，问题留下来的部分才值得被记住。",
]


def fallback(topic, idx):
    """AI 调用失败时的降级：按序号错开多套模板，拼一篇够长且各有差异的文。"""
    title = topic["title"]
    tp = topic["platform"]
    desc = topic.get("desc") or f"该话题在{tp}热榜受到广泛关注。"
    n = len(OPENERS)
    opener = OPENERS[(idx - 1) % n].format(t=title, tp=tp)
    # 用互不相同的步长取视角/分析，让 15 篇两两组合不重复
    persp = PERSPECTIVES[((idx - 1) * 3 + 1) % len(PERSPECTIVES)]
    anal = ANALYSES[((idx - 1) * 5 + 2) % len(ANALYSES)]
    clos = CLOSERS[((idx - 1) * 7 + 3) % len(CLOSERS)]
    ending = ENDING_QUESTIONS[(idx - 1) % len(ENDING_QUESTIONS)]
    parts = [
        f"{opener}下面只根据{tp}热榜上公开的信息，说说「{title}」这件事本身。"
        "能确认的，是消息里已经写明的内容；没写明的，就如实说暂不清楚，不补、不猜。"
        "一个话题能冲上热榜，说明它在当下被很多人看到，但这不等于其中的每句话都在最初的报道里有据可查，"
        "所以这里只转述事实，不替它延伸出情绪、动机或走向。"
        "读的时候也建议回到原始出处看一眼，标题之外的细节，往往决定了这条消息到底在说什么。",
        f"从目前公开的信息看，{desc}不过热榜信息更新很快，标题之外的细节仍有待更多来源交叉印证。"
        "在转述和传播中，原始表述容易被压缩、被二次加工，读者看到的版本和最初的报道未必完全一致。",
        f"{persp}这也是为什么，面对刷屏的消息，先弄清它从哪里来、是谁说的、有没有原始出处，比急着表态更重要。",
        "同一件事，不同渠道的转述重点会有差别，这里只采用能追溯到原始出处的说法。"
        "引用时标明来源、保留原意，不替任何人揣测立场，也不给信息的空白处补上自己的理解。"
        "事实以公开报道为准，看法归看法，两者分开写，才不会把推测混进事件本身。"
        "当事人说了什么、媒体核实了什么、还有哪些没确认，分开列清楚，读者自己就能判断分量，"
        "不需要由转述者替他下结论。",
        f"{anal}把已知的信息说完，就可以停在这里。事件本身是什么样，就以公开信息为准；"
        "还没确认的部分，等权威渠道更新再说，不用急着拼出一个完整答案。"
        "多核实一步、少猜一分，既是对这件事负责，也是对读到它的人负责。",
        f"{clos}把事实和观点分开看：事实部分等权威渠道确认，观点部分允许不同声音并存。{ending}",
    ]
    return title, "\n\n".join(parts)


def is_compliant(topic):
    """合规底线：过滤违法违规有害内容，正常新闻报道保留。返回 True 表示可呈现。"""
    text = ((topic.get("title") or "") + " " + (topic.get("desc") or "")).lower()
    blocked = (
        "色情", "裸照", "裸聊", "招嫖", "成人网站",
        "赌博网站", "博彩平台", "网络赌场", "私彩",
        "贩毒", "吸毒", "制毒",
        "暴恐", "恐怖袭击", "邪教组织",
        "自制枪支", "买卖枪支",
    )
    if not any(kw in text for kw in blocked):
        return True
    # 执法/司法语境下的报道属正常新闻，予以保留
    safe_ctx = ("警方", "破获", "查处", "打击", "判决", "抓获", "通报", "法院")
    return any(s in text for s in safe_ctx)


def has_substance(desc):
    """摘要是否有实质内容：排除空、过短、纯热度数字。"""
    s = (desc or "").strip()
    if len(s) < 20:
        return False
    if re.fullmatch(r"热度[:：]\s*\d+", s):
        return False
    return True


def main():
    hot_path = "hot.json" if os.path.exists("hot.json") else "data/hot.json"
    with open(hot_path, encoding="utf-8") as f:
        hot = json.load(f)

    os.makedirs("covers", exist_ok=True)
    posts, skipped = [], 0
    for i, topic in enumerate(hot["items"], 1):
        if not is_compliant(topic):
            skipped += 1
            print(f"  [{i}] 合规过滤跳过: {topic['title'][:40]}")
            continue

        title = topic["title"]
        desc = (topic.get("desc") or "").strip()
        # 有实质摘要才生成短评，短评只针对摘要本身；无摘要不评论
        comment = ""
        if has_substance(desc):
            try:
                comment = call_llm(topic)
                print(f"  [{i}] 摘要短评成功 {len(comment)}字")
            except Exception as e:
                print(f"  [{i}] 短评失败，保留摘要原文: {str(e)[:50]}")
        body = ("【原始摘要】\n" + desc + "\n\n【摘要短评】\n" + comment) if comment else desc

        # 配图：优先真实新闻配图，抓不到则回退 SVG
        cover_path, real_hit = None, False
        img_url = find_real_image(topic)
        if img_url:
            cover_path = save_real_image(img_url, i)
            real_hit = bool(cover_path)
        if not cover_path:
            cover_path = f"covers/{i:02d}.svg"
            with open(cover_path, "w", encoding="utf-8") as f:
                f.write(make_cover(title, topic["platform"], i))
        print(f"  [{i}] {title[:30]} | 封面:{'真实图' if real_hit else 'SVG回退'}")

        posts.append({
            "title": title,
            "body": body,
            "source_title": topic["title"],
            "url": topic.get("url", ""),
            "platform": topic["platform"],
            "cover": cover_path,
        })

    result = {
        "updated_at": hot["updated_at"],
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "posts": posts,
    }
    def save(path):
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    save("posts.json")
    save("data/posts.json")
    print(f"[ok] 原样呈现 {len(posts)} 条（合规过滤 {skipped} 条）+ {len(posts)} 张封面 -> posts.json / covers/")


if __name__ == "__main__":
    main()
