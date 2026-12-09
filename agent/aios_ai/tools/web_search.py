# -*- coding: utf-8 -*-
"""联网检索（内置工具，不需要任何密钥，也不依赖连接器授权）。

为什么要它
----------
2026-10-30 实测：用户说「没有，在网上找」，澄清卡片选完「就业政策」后，数字人回
「抱歉，我未能找到关于『就业政策』的邮件……」—— 因为**系统里根本没有联网工具**：
模型手里只有 QQ 邮箱与企微的 MCP 工具 + 知识库检索，于是把「找不到内部资料」当成
「找不到」，还用「帮你起草一封邮件」来收尾。提示词再怎么写也变不出一个不存在的工具，
所以这里补的是**能力**，不是措辞。

设计取舍
--------
1. **不进 mcp-hub、不进连接器体系**：联网检索是平台自带能力，不该需要用户去「连接」一次，
   也不该受 `connector_connection` 闸门影响（连接器是「别人的账号」，搜索不是）。
2. **免密钥**：走 Bing 结果页（`b_algo` 块）解析，不引入需要申请 key 的服务商 ——
   密钥缺失会让这条链在生产上悄悄失效，而它恰恰是最常被用到的一条。
   两个 host（`www.bing.com` / `cn.bing.com`）互为兜底，都失败才算失败。
3. **三个工具而不是一个**：`web_search` 回标题/链接/摘要（快），`web_fetch` 读正文（准），
   `web_image_search` 专搜图片（2026-11-29）。合成一个「搜索并抓前三条」会让每次调用
   都变慢，且模型无法按需取舍。
   图片必须走**专用入口**：实测 Bing 普通搜索页只有 1 个站点图标、0 个 murl，
   只解析 `b_algo` 的上一版虽然字段齐全却恒为空 —— 「接口有字段、用户仍看不到图」。
   专用工具返回 `results[*].image`（Bing CDN 缩略图，可直接展示）、`original`
   （来源站原图，部分防盗链）、`sourceUrl`（出处页面），不用模型猜地址。
4. **失败必须可读、绝不伪装成功**：网络不通 / 反爬拦截 / 页面没有结果块，一律
   `ok=False` + 中文原因，由模型如实告知用户并按提示词走兜底；**绝不返回空列表冒充
   「没有搜到」**（这两件事对用户的意义完全不同）。
"""
from __future__ import annotations

import copy
import html as _html
import asyncio
import ipaddress
import json
import logging
import re
import socket
import time
from collections import OrderedDict
from urllib.parse import quote_plus, urljoin, urlparse

import httpx

logger = logging.getLogger("aios.agent.web_search")


def _get_timeout(default: float) -> float:
    """docs/126 §2：让 AIOS_WEB_TIMEOUT 这个配置项真正生效。

    全仓原先只有 config.py:106 声明它、没有任何引用（死配置），实际超时散落在
    下面 7 处硬编码 8/10s。这里用 min 取「更严者」：默认 12s ⇒ 行为逐字不变；
    运维把它调到 5s 时所有联网请求同步收紧，不再需要改代码。
    """
    try:
        from aios_ai.config import settings  # 延迟导入，避免工具模块与配置模块循环依赖
        configured = float(settings.web_search_timeout)
        if configured > 0:
            return min(default, configured)
    except Exception:  # 配置不可用时保持旧行为
        pass
    return default


WEB_SEARCH_TOOL_NAME = "web_search"
WEB_FETCH_TOOL_NAME = "web_fetch"
WEB_IMAGE_SEARCH_TOOL_NAME = "web_image_search"
WEB_TOOL_NAMES = (WEB_SEARCH_TOOL_NAME, WEB_FETCH_TOOL_NAME, WEB_IMAGE_SEARCH_TOOL_NAME)

# ---- 检索结果缓存（2026-12-05）----
# 为什么要缓存：国内引擎（百度/360/搜狗）**按请求密度反爬**——本机今天累计打了几百次
# 请求后，三家同时返回 302 验证码页（实测 22:13 起全部进冷却），答案质量从「能查到
# 显生纪/游拍AI」掉到「未检索到该产品」。生产环境多用户共享一个出口 IP，密度只会更高，
# 所以这不是本地测试环境的问题，而是**上线后必然遇到**的问题。
# 缓存把「同一问题被多人反复问」与「模型自己在多轮里改写出的近义查询」变成零请求，
# 是唯一不依赖换 IP / 买代理就能显著降低封禁概率的手段。
# 只缓存**成功**结果（异常不进缓存，否则一次反爬会毒化 30 分钟）；命中时深拷贝，
# 调用方改写返回体不会污染缓存。
_SEARCH_CACHE_TTL = 1800.0     # 30 分钟：政策/盘点类问题半小时内不会变
_SEARCH_CACHE_MAX = 200        # LRU 上限，防止长驻进程内存无限增长
_search_cache: "OrderedDict[tuple[str, int], tuple[float, dict]]" = OrderedDict()


def reset_search_cache() -> None:
    """清空检索缓存（测试隔离用；生产上无需调用）。"""
    _search_cache.clear()


def _cache_get(key: tuple[str, int]) -> dict | None:
    hit = _search_cache.get(key)
    if not hit:
        return None
    ts, payload = hit
    if time.time() - ts > _SEARCH_CACHE_TTL:
        _search_cache.pop(key, None)
        return None
    _search_cache.move_to_end(key)
    return copy.deepcopy(payload)


def _cache_put(key: tuple[str, int], payload: dict) -> None:
    _search_cache[key] = (time.time(), payload)
    _search_cache.move_to_end(key)
    while len(_search_cache) > _SEARCH_CACHE_MAX:
        _search_cache.popitem(last=False)

# 浏览器 UA：Bing 对默认 httpx UA 会返回一个没有结果块的精简页（实测 2026-10-30）
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_HEADERS = {
    "User-Agent": _UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
}

_HOSTS = ("https://www.bing.com/search", "https://cn.bing.com/search")
# 百度入口（2026-12-05）：原因见上面「百度」注释块 —— Bing 对中文查询会首字退化，
# 中文垂直品类（文旅 / 显生纪 / 非遗）必须靠百度才查得到。
_BAIDU_HOST = "https://www.baidu.com/s"
# 百度对「只带 UA」的请求直接回 2.6KB 的「百度安全验证」页（实测 2026-12-05：
# 只带 User-Agent ⇒ len=2649 且无 result 块；补齐下面这组导航头 ⇒ len=831573、
# result 块与 mu 属性齐全）。所以百度必须用独立的完整头，不能复用 Bing 的 _HEADERS。
_BAIDU_HEADERS = {
    "User-Agent": _UA,
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://www.baidu.com/",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
}
# 移动版 UA（第二跳用，见 _parse_baidu_mobile 上方注释）
_BAIDU_M_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                   "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
                   "Mobile/15E148 Safari/604.1"),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
# 图片专用入口（2026-11-29）。普通搜索页实测只有 1 个站点图标 <img>、0 个 murl，
# 靠解析 b_algo 永远拿不到图片；Bing 图片页把原图地址放在 <a class="iusc" m="…">
# 的 HTML 转义 JSON 里，必须单独请求这个入口。
_IMAGE_HOSTS = ("https://www.bing.com/images/search", "https://cn.bing.com/images/search")
_IUSC = re.compile(r'class="iusc"[^>]*?\sm="([^"]+)"', re.I)
# 用户明确要图才额外打一次图片搜索：普通政策/新闻查询不该多花这一跳。
_WANTS_IMAGE = re.compile(
    r"图片|图像|照片|配图|壁纸|看图|看看|长什么样|长啥样|肖像|海报|截图|"
    r"\bimages?\b|\bphotos?\b|\bpictures?\b|\bpics?\b", re.I)

# 单个结果块：<li class="b_algo"> 后到下一个 b_algo 之间（Bing 的 li 内会再嵌 ul/li，
# 用 `</li>` 收尾会截断，故按「下一个块起点」切）
_H2A = re.compile(r"<h2[^>]*>\s*<a[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", re.S)
_P = re.compile(r"<p[^>]*>(.*?)</p>", re.S)
_TAG = re.compile(r"<[^>]+>")
_SCRIPT_STYLE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.S | re.I)

# ------------------------------------------------------------------ 百度（2026-12-05）
# 为什么必须加百度：**Bing 对中文查询会退化成「按第一个字做词典检索」**。
# 2026-12-05 真机实测（同一个问题「给我推荐一个文旅AI agent2.0」，豆包能找到显生纪/
# 游拍AI 等具体产品，本系统一个都找不到）：
#   「文旅大模型」      → 文心官网 / 文（汉语文字）_百度百科 / 文 wén - 漢典
#   「文旅 Agent 2.0」  → 文（汉语文字）_百度百科 / 文 wén - 漢典
#   「显生纪 游拍AI」    → 显_百度百科 / 显 xiǎn - 汉典
#   「智慧文旅」        → 正常（首字恰好构成完整词才侥幸逃过）
# 换语序（「智能体 文旅」「AI 文旅」）只把词典页换成泛泛的 AI 概念页，仍不切题。
# 而百度同一查询第 1 条就是「第三届AI赋能青岛文旅发展大会暨文旅Agent2.0发布会」，
# 摘要里直接带出主办方「显生纪(青岛)人工智能科技有限公司」。
#
# 结构要点：百度结果块的 ``mu="..."`` 属性就是**真实 URL**，不需要 follow
# ``baidu.com/link?url=...`` 跳转（省一次往返，也避免跳转失败丢链接）。
_BAIDU_BLOCK_SPLIT = re.compile(r"(?=<div[^>]+class=\"[^\"]*\bresult\b[^\"]*c-container)", re.S)
_BAIDU_MU = re.compile(r"\bmu=\"(https?://[^\"]+)\"", re.S)
_BAIDU_H3A = re.compile(r"<h3[^>]*>\s*(?:<[^>]+>\s*)*<a[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", re.S)
# 摘要区：百度新版把正文放在 content-right / abstract 一类的容器里，老版在 <p>
_BAIDU_SNIPPET = re.compile(
    r"class=\"[^\"]*(?:content-right|abstract|c-abstract|cos-line-clamp-2)[^\"]*\"[^>]*>(.*?)</(?:div|span)>",
    re.S)

# ------------------------------------------------------------------ 图片（2026-11-29）
# 为什么单列这几条正则：``web_search`` 原来只回 {title,url,snippet}，``web_fetch`` 又用
# ``_TAG`` 把整页标签剥干净，于是**全链路没有任何图片信息** —— 模型即便被提示词要求
# 「带图必须写 ![名称](地址)」，手里也没有地址可写，只能回「图片地址已随接口返回」。
# 这里把图片地址在「剥标签之前」捞出来，随结果一起回给模型。
#
# 两个来源：
#   1. 结果块内的 <img>（搜索结果缩略图，Bing 走 tse*.mm.bing.net/th?id=OIP.xxx）
#   2. 页面里 JSON 的 "murl"（Bing 相关图片区放的是**原图**地址，比缩略图更该给用户）
_IMG = re.compile(r"<img\b[^>]*>", re.I)
# 单个标签内的地址属性：data-src / data-original（懒加载）/ src，双引号或单引号都认
_IMG_SRC = re.compile(r"\b(?:data-src|data-original|src)\s*=\s*(?:\"([^\"]+)\"|'([^']+)')", re.I)
_MURL = re.compile(r"murl\\?(?:&quot;|\")\s*:\s*\\?(?:&quot;|\")(https?://.+?)\\?(?:&quot;|\")", re.I)
# 这些不是正文图片：站点图标、追踪像素、Bing 自己的 UI 静态资源
_IMG_SKIP = (
    "r.bing.com/rp/", "www.bing.com/rp/", "/rp/", "/favicon", "sparrowhawk",
    "data:image/gif", "data:image/svg", "blank.gif", "pixel.gif",
)


def is_web_tool(name: str) -> bool:
    return name in WEB_TOOL_NAMES


# --------------------------------------------------------------------------- specs

WEB_SEARCH_TOOL: dict = {
    "type": "function",
    "function": {
        "name": WEB_SEARCH_TOOL_NAME,
        "description": (
            "联网搜索公开网页（真实发起 HTTP 请求，非模型记忆）。"
            "当用户要求「在网上查/搜/找」「查最新的」「外部资料/政策/新闻/行情」时**必须**先调用它；"
            "知识库与邮箱里没有的内容也用它。返回标题、链接、摘要与图片地址"
            "（每条 results[*].image 是结果缩略图，顶层 images 是相关原图；没有图就是空串/空列表）。"
            "用户要「找图片/配图/看看长什么样」时，把拿到的地址用 ![名称](地址) 原样写进回答。"
            "每条结果还带 score（0-1 相关性打分）、authority（是否权威站点）、matchedTerms（命中的检索词），"
            "以及 **sourceLevel（来源等级 1~6）与 sourceLevelName、reprint（是否转载）**："
            "1 政府官网正式发文 > 2 权威行业协会/官方白皮书 > 3 权威主流媒体原创报道 > "
            "4 企业官网产品页 > 5 百科词条 > 6 自媒体/财富号/转载文章。"
            "**来源等级只用于你自己取舍与取舍说明，不要写进回答正文**"
            "（2026-12-09 用户口径：正文只写来源机构名 + 链接，禁止出现 L1/L2 这类代号）；"
            "L4 企业宣传稿与 L5 百科不得作为唯一权威证据。"
            "顶层 relevance 给出本次检索的整体判定（verdict=good/weak/irrelevant）、advice、"
            "bestLevel、onlyWeakEvidence（是否只有非权威来源）、needsOriginalCheck（关键事实是否需要抓原文核验），"
            "**必须**据此决定是直接作答、改写检索词重查、抓原文核验，还是如实说明检索不足。"
            "需要正文细节时，对返回的链接再调用 web_fetch。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "搜索词，用中文自然语言即可。**必须带当前年份**与地区限定。"
                        "支持 site: 站点限定语法（如「就业政策 site:gov.cn」），"
                        "工具会解析并在结果里回显 siteFilter。"
                    ),
                },
                "count": {"type": "integer", "description": "返回条数，1-10，默认 6"},
                "top_k": {
                    "type": "integer",
                    "description": (
                        "候选条数上限，1-20，默认 8。问题需要多方佐证时调大（如 12-16），"
                        "拿到更多候选后再按 score / authority 取舍。"
                    ),
                },
            },
            "required": ["query"],
        },
    },
}

WEB_FETCH_TOOL: dict = {
    "type": "function",
    "function": {
        "name": WEB_FETCH_TOOL_NAME,
        "description": (
            "抓取指定网页并抽取正文纯文本（用于读取 web_search 返回链接的详细内容）。"
            "只能抓 http/https 公网地址。返回值里的 images 是该页正文图片地址（可能为空），"
            "需要展示图片时用 ![名称](地址) 原样写出。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要抓取的网页地址"},
                "max_chars": {"type": "integer", "description": "正文上限字符数，默认 3000"},
            },
            "required": ["url"],
        },
    },
}

# 2026-11-29 用户反馈「用户端还是不能爬取网上图片信息」后的专用工具。
# 关键：results[*].image 是可直接展示的缩略图（Bing CDN，不防盗链），
# results[*].original 是来源站原图（可能 403），results[*].sourceUrl 是出处页面。
# 提示词要求「先写 image 让用户看见图，再附 sourceUrl 标出处」，避免只给一张
# 打不开的原图地址 —— 那正是上一版「接口有字段、用户仍看不到图」的最后一个坑。
WEB_IMAGE_SEARCH_TOOL: dict = {
    "type": "function",
    "function": {
        "name": WEB_IMAGE_SEARCH_TOOL_NAME,
        "description": (
            "联网搜索公开图片（真实请求图片搜索页，非模型记忆）。"
            "用户说「找图片/搜图/配图/看看长什么样/给我几张图」时**必须**用本工具；"
            "web_search 的普通网页结果通常没有图片，不能拿它代替。"
            "返回 results[*].image（可直接展示的缩略图地址）、original（来源站原图，"
            "部分站点防盗链打不开）、sourceUrl（图片出处页面）、title（图片标题），"
            "顶层 images 是可展示地址列表。"
            "回答时用 ![名称](results[*].image) 把图**真的写出来**（最多 8 张），"
            "并在图下注明 sourceUrl 出处；不得把 original 当成已验证可访问的地址，"
            "更不得编造图片地址。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "图片搜索词，中文自然语言即可"},
                "count": {"type": "integer", "description": "返回张数，1-10，默认 6"},
            },
            "required": ["query"],
        },
    },
}


# --------------------------------------------------------------------------- 内部

def _clean(raw: str) -> str:
    text = _TAG.sub("", _html.unescape(raw or ""))
    return re.sub(r"\s+", " ", text).strip()


def _abs_img(src: str, base: str = "") -> str:
    """把 img 的 src 归一成可直接使用的绝对地址；归一不了就返回空串（不猜、不拼）。"""
    s = _html.unescape((src or "").strip())
    if not s:
        return ""
    low = s.lower()
    if low.startswith("data:"):                 # 内联 base64 对「给用户看」没有意义
        return ""
    if any(bad in low for bad in _IMG_SKIP):
        return ""
    if s.startswith("//"):
        return "https:" + s
    if s.startswith("http://") or s.startswith("https://"):
        return s
    if base and s.startswith("/"):              # 站内相对路径：按被访问页的 origin 补全
        return urljoin(base, s)
    return ""


def _img_is_icon(tag: str) -> bool:
    """声明了 width/height 且都不超过 32 的，基本是图标/角标/追踪像素，不是内容图。

    注意必须传**整个** <img ...> 标签：只传「到 src 为止」的片段会看不到宽高属性，
    1px 像素图就会被当成正文图返回给用户。
    """
    dims = re.findall(r"\b(?:width|height)\s*=\s*\"?(\d{1,4})", tag or "", re.I)
    return bool(dims) and all(int(d) <= 32 for d in dims)


def _img_src(tag: str) -> str:
    m = _IMG_SRC.search(tag or "")
    if not m:
        return ""
    return m.group(1) or m.group(2) or ""


def _pick_image(chunk: str, base: str = "") -> str:
    """从一个结果块里挑一张内容图；没有就返回空串（宁可空，也不编造）。"""
    for m in _IMG.finditer(chunk or ""):
        tag = m.group(0)
        if _img_is_icon(tag):
            continue
        src = _abs_img(_img_src(tag), base)
        if src:
            return src[:600]
    return ""


def _html_images(page: str, base: str = "", limit: int = 8) -> list:
    """整页 <img> 扫描（web_fetch 用）：剥标签前把正文图片地址留下。

    只保留能归一成绝对地址、且不是图标/像素的；去重后最多 limit 条。
    取不到就返回空列表 —— 正文照样回，不因为「没图」判失败。
    """
    out: list = []
    for m in _IMG.finditer(page or ""):
        tag = m.group(0)
        if _img_is_icon(tag):
            continue
        src = _abs_img(_img_src(tag), base)
        if src and src not in out:
            out.append(src[:600])
        if len(out) >= limit:
            break
    return out


def _page_images(page: str, base: str = "", limit: int = 8) -> list:
    """页面级图片兜底：Bing 把「相关图片」的原图地址放在 JSON 的 murl 字段里。

    结果块内的 <img> 常被反爬换成占位图，而 murl 是给图片查看器用的真实原图；
    两路取并集，去重后最多 limit 条。
    """
    out: list = []
    for m in _MURL.finditer(page or ""):
        src = _abs_img(m.group(1), base)
        if src and src not in out:
            out.append(src[:600])
        if len(out) >= limit:
            break
    return out


def _parse_bing_images(page: str, limit: int) -> list[dict]:
    """从 Bing 图片搜索页抽图片条目；抽不到返回 []（由调用方判失败）。

    条目形状固定为 ``{title, image, original, sourceUrl}``：
      * ``image``  = turl（Bing CDN），用于 Markdown 渲染，实测不防盗链；
      * ``original`` = murl（来源站原图），如实带出但**不承诺可展示**；
      * ``sourceUrl`` = purl（图片出处页面），用于标来源、不编造。
    三者都逐字取自上游 JSON，缺失即空串 —— 不用缩略图去猜原图，也不拼域名。
    """
    out: list[dict] = []
    for m in _IUSC.finditer(page or ""):
        try:
            d = json.loads(_html.unescape(m.group(1)))
        except (TypeError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        original = _abs_img(str(d.get("murl") or ""), "https://www.bing.com")
        image = _abs_img(str(d.get("turl") or ""), "https://www.bing.com") or original
        if not image:
            continue
        source = str(d.get("purl") or "")
        if not source.startswith(("http://", "https://")):
            source = ""
        out.append({
            "title": _clean(str(d.get("t") or ""))[:200] or "网络图片",
            "image": image[:600],
            "original": original[:600],
            "sourceUrl": source[:600],
        })
        if len(out) >= limit:
            break
    return out


def _parse_baidu(page: str, limit: int) -> list[dict]:
    """从百度结果页里抽 [{title,url,snippet,image}]。抽不到就返回 []（由调用方判失败）。

    与 Bing 版的差别：
    * 真实 URL 优先取块上的 ``mu`` 属性（百度自己给出的落地页），没有才退回
      ``<h3><a href>``（那是 ``baidu.com/link?url=...`` 跳转，模型拿去 web_fetch 会多绕一跳）。
    * 摘要先试结构化容器，再退回「标题之后的纯文本」—— 百度新版把摘要塞在
      ``content-right``/``cos-line-clamp-2`` 里，老版在 ``<p>``，两种都要能兜住。
    """
    out: list[dict] = []
    blocks = _BAIDU_BLOCK_SPLIT.split(page)[1:]
    for chunk in blocks:
        m = _BAIDU_H3A.search(chunk)
        if not m:
            continue
        title = _clean(m.group(2))
        if not title:
            continue
        mu = _BAIDU_MU.search(chunk)
        href = _html.unescape(m.group(1)).strip()
        # mu 才是落地页；它缺失时宁可要跳转链接也不要丢条目
        url = (mu.group(1).strip() if mu else href)
        if not url.startswith("http"):
            continue
        snippet = ""
        sm = _BAIDU_SNIPPET.search(chunk)
        if sm:
            snippet = _clean(sm.group(1))
        # 结构化容器经常只装一个日期（「6天前」「2026年11月26日」），那种东西对模型没用，
        # 长度不够就当没抓到，走下面的纯文本兜底。
        if len(snippet.strip()) < 25:
            # 退回「标题之后的纯文本」：去脚本/样式/标签，砍掉标题本身，
            # 再把百度塞在页面里的 JSON 噪声（"}]、"isSingleLine" 之类）截掉。
            body = _SCRIPT_STYLE.sub(" ", chunk)
            body = _TAG.sub(" ", body)
            for _ in range(2):     # 双重转义（&amp;lt;a…）要剥两轮才干净
                body = _html.unescape(body)
                body = _TAG.sub(" ", body)
            body = re.sub(r"\s+", " ", body)
            head = title[:20]
            idx = body.find(head)
            body = body[idx + len(head):] if idx >= 0 else body
            body = re.split(r'["\']?\s*[}\]]+\s*,\s*["\']?(?:clamp|isSingleLine|summarySpan)', body)[0]
            # 开头若是纯日期/时间，直接跳到第一个中文句子里
            body = re.sub(r"^\s*(?:\d+\s*(?:天|小时|分钟)前|\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日)\s*", "", body)
            body = body.strip(" ，。、-—|")
            # 纯文本兜底容易把百度塞进页面的内嵌 JSON（"url":"http://www.baidu.com/link?url=…）
            # 一起捞出来，那是页面脚本数据、不是摘要，必须砍掉。
            body = re.split(r'["\']?\s*,\s*["\']?(?:url|jumpUrl|tplData|mu)\b', body)[0]
            body = body.strip(" ，。、-—|")
            if len(body) > len(snippet):
                snippet = body[:500]
        out.append({
            "title": title[:200],
            "url": url[:600],
            "snippet": snippet[:500],
            "image": _pick_image(chunk, "https://www.baidu.com"),
        })
        if len(out) >= limit:
            break
    return out


# 百度站内块不算「第三方资料」：图片搜索入口、站内导航、以及只有跳转链接（拿不到 mu）
# 的块。留着它们会让「百度图片」这种条目靠标题命中拿到 0.85 的高分，占掉最靠前的位置。
_BAIDU_SELF_HOSTS = ("www.baidu.com", "image.baidu.com", "m.baidu.com", "www.baidu.cn",
                     "mbd.baidu.com")


def _is_baidu_self(url: str) -> bool:
    return _host_of(url) in _BAIDU_SELF_HOSTS


# 百度移动版（2026-12-05）：PC 版连续检索会被回「百度安全验证」，而 m.baidu.com 不拦
# （实测 1.89MB 页面、22 个 c-result 块）。结构差别：
#   · 真实 URL 在块上的 ``data-log='{"mu":"https://…"}'`` 里（单引号包 JSON）
#   · 标题在 ``<h3 class="cosc-title">`` 内，**没有 href**（跳转走 JS）
#   · 摘要在 ``data-module="summary-multi-image"`` 一带，只能走纯文本兜底
_BAIDU_M_BLOCK_SPLIT = re.compile(r"(?=<div[^>]+class=\"[^\"]*\bc-result\b)", re.S)
_BAIDU_M_MU = re.compile(r'["\']mu["\']\s*:\s*["\'](https?://[^"\']+)["\']')
_BAIDU_M_H3 = re.compile(r"<h3[^>]*>(.*?)</h3>", re.S)


# --------------------------------------------------------------------------- 360（2026-12-05）
# 为什么还要第三个引擎：百度按请求密度反爬（agent 一轮连查 3 次就会被打进
# 「百度安全验证」并进入冷却），Bing 对中文查询首字退化 —— 两个都失效时整轮
# 检索会变成「网上查不到」。360 实测结构最干净且不拦：
#   · 块：``<li class="res-list">``
#   · 真实 URL：``<a data-mdurl="https://…">``（href 是 so.com/link 跳转，别用）
#   · 标题：``<h3 class="res-title"><a>…</a></h3>``
#   · 摘要：``<p class="res-desc">``，正文在 ``<span data-result-summary>`` 里
# 实测「文旅Agent2.0」第 1 条即「第三届AI赋能青岛文旅发展大会暨文旅Agent2.0发布会」，
# 摘要里直接带出「游拍AI」。
_SO360_HOST = "https://www.so.com/s"
_SO360_BLOCK_SPLIT = re.compile(r"(?=<li[^>]+class=\"[^\"]*\bres-list\b)", re.S)
_SO360_MDURL = re.compile(r"\bdata-mdurl=\"(https?://[^\"]+)\"")
_SO360_H3A = re.compile(r"<h3[^>]*>\s*<a[^>]*>(.*?)</a>", re.S)
_SO360_DESC = re.compile(r"<p[^>]*class=\"[^\"]*res-desc[^\"]*\"[^>]*>(.*?)</p>", re.S)
_SO360_SUMMARY = re.compile(r"<span[^>]*data-result-summary[^>]*>(.*?)</span>", re.S)


def _parse_360(page: str, limit: int) -> list[dict]:
    """从 360 结果页抽 [{title,url,snippet,image}]；抽不到返回 []。"""
    out: list[dict] = []
    for chunk in _SO360_BLOCK_SPLIT.split(page or "")[1:]:
        mu = _SO360_MDURL.search(chunk)
        if not mu:
            continue                      # 没有真实 URL 的块（广告位/推荐位）不要
        url = _html.unescape(mu.group(1)).strip()
        if not url.startswith("http"):
            continue
        hm = _SO360_H3A.search(chunk)
        if not hm:
            continue
        title = _clean(hm.group(1))
        if not title:
            continue
        snippet = ""
        sm = _SO360_SUMMARY.search(chunk)
        if sm:
            snippet = _clean(sm.group(1))
        if len(snippet.strip()) < 25:
            dm = _SO360_DESC.search(chunk)
            if dm:
                body = _clean(dm.group(1))
                # 开头常是「5天前 - 」这类时间前缀，对模型没用
                body = re.sub(r"^\s*\d+\s*(?:天|小时|分钟)前\s*[-–—]?\s*", "", body)
                if len(body) > len(snippet):
                    snippet = body
        out.append({
            "title": title[:200],
            "url": url[:600],
            "snippet": snippet[:500],
            "image": _pick_image(chunk, "https://www.so.com"),
        })
        if len(out) >= limit:
            break
    return out


def _parse_baidu_mobile(page: str, limit: int) -> list[dict]:
    """从百度移动版结果页抽 [{title,url,snippet,image}]；抽不到返回 []。

    不用「按块切分再找 h3」：实测移动版的块里会再嵌一层带 ``c-result`` 类名的容器，
    把 ``<h3>`` 切到了下一块里。改用**以 mu 为锚向后取窗口**——mu 一定在标题之前，
    窗口取 6000 字符足够覆盖标题与摘要。
    """
    out: list[dict] = []
    seen: set[str] = set()
    for mu in _BAIDU_M_MU.finditer(page or ""):
        url = _html.unescape(mu.group(1)).strip()
        if not url.startswith("http") or _is_baidu_self(url) or url in seen:
            continue
        chunk = page[mu.start(): mu.start() + 6000]
        hm = _BAIDU_M_H3.search(chunk)
        if not hm:
            continue
        title = _clean(hm.group(1))
        if not title:
            continue
        seen.add(url)
        body = _SCRIPT_STYLE.sub(" ", chunk[hm.end():])
        body = _TAG.sub(" ", body)
        for _ in range(2):     # 双重转义（&amp;lt;a…）要剥两轮才干净
            body = _html.unescape(body)
            body = _TAG.sub(" ", body)
        body = re.sub(r"\s+", " ", body)
        body = re.split(r'["\']?\s*[}\]]+\s*,\s*["\']?(?:clamp|isSingleLine|summarySpan|mu)\b', body)[0]
        body = re.split(r'["\']?\s*\}\s*\]', body)[0]   # 移动版摘要尾巴常带 "}] 噪声
        body = re.sub(r"^\s*(?:\d+\s*(?:天|小时|分钟)前|\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日)\s*", "", body)
        body = body.strip(" ，。、-—|")
        out.append({
            "title": title[:200],
            "url": url[:600],
            "snippet": body[:500],
            "image": _pick_image(chunk, "https://m.baidu.com"),
        })
        if len(out) >= limit:
            break
    return out


def _parse_bing(page: str, limit: int) -> list[dict]:
    """从 Bing 结果页里抽 [{title,url,snippet,image}]。抽不到就返回 []（由调用方判失败）。"""
    out: list[dict] = []
    for chunk in page.split('<li class="b_algo"')[1:]:
        m = _H2A.search(chunk)
        if not m:
            continue
        url = _html.unescape(m.group(1)).strip()
        title = _clean(m.group(2))
        # 跳过 Bing 自己的站内导航链接
        if not url.startswith("http") or not title:
            continue
        p = _P.search(chunk)
        snippet = _clean(p.group(1)) if p else ""
        out.append({
            "title": title[:200],
            "url": url[:600],
            "snippet": snippet[:500],
            # 没有图就是空串（字段恒存在，模型无需判断 key 在不在）
            "image": _pick_image(chunk, "https://www.bing.com"),
        })
        if len(out) >= limit:
            break
    return out


def _assert_public_url(url: str) -> None:
    """拒绝非公网地址（SSRF 防护）：回环 / 私网 / 链路本地 / 元数据 / 非 http(s)。

    2026-11-28（H5）：原实现只判**字面量** IP，域名一律直接放行（注释还写着
    「避免把 DNS 解析变成新的攻击面」）。问题是这层判定必然被 DNS 绕过 ——
    ``127.0.0.1.nip.io`` / ``10.0.0.1.sslip.io`` / 攻击者自己的域名解析到内网，
    字面都不是 IP，于是直接放行，httpx 拿到的是内网连接。
    正确的顺序是**先解析、再判解析结果**：这里用 getaddrinfo 逐地址检查。
    """
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise RuntimeError("只支持 http/https 公网地址")
    host = p.hostname
    try:
        _reject_private(ipaddress.ip_address(host), host)
        return
    except ValueError:
        pass  # 不是字面 IP，继续走解析
    if host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith(".localhost"):
        raise RuntimeError("不允许访问本地主机")
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except OSError as e:
        # 解析不了 ⇒ 现在也连不上，交给后续请求报错（这里报错会把「域名打错」说成 SSRF）
        raise RuntimeError(f"域名无法解析：{host}（{e}）") from e
    seen: set[str] = set()
    for info in infos:
        addr = info[4][0]
        if addr in seen:
            continue
        seen.add(addr)
        _reject_private(ipaddress.ip_address(addr), f"{host} -> {addr}")


def _reject_private(ip, shown: str) -> None:
    """字面 IP 或 DNS 解析结果落在这几类网段就拒绝。"""
    if (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified):
        raise RuntimeError(f"不允许访问内网 / 本地 / 云元数据地址（{shown}）")


async def _get(url: str, timeout: float, *, follow_redirects: bool = True,
               headers: dict | None = None) -> str:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=follow_redirects,
                                 trust_env=False, headers=headers or _HEADERS) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        return resp.text


def _safe_int(value: object, default: int, lo: int, hi: int) -> int:
    """把模型传来的数字参数安全收敛到 [lo, hi]（L3，2026-11-30）。

    模型可能传 "很多" / null / 列表等非整数；直接 int() 会抛 ValueError，
    被 invoke 的宽泛 except 回显成「联网检索失败：ValueError: …」——
    既误导用户（以为网络断了）又外泄内部异常细节。失败一律取默认值。
    """
    try:
        n = int(value or default)          # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(n, hi))


# ------------------------------------------------------- 相关性打分（2026-12-05）
# 用户反馈「模型回答效果一般且找不到答案」后的改造：过去工具只回标题/链接/摘要，
# **好坏全靠模型自己判断**，而弱模型看到 6 条结果就会「有结果 = 能回答」，
# 把跑题条目、论坛贴、带货页一起写进答案。这里把「这条结果靠不靠谱」变成
# 工具侧可计算的显式信号回传给模型：score / authority / matchedTerms / verdict / advice。
#
# 口径刻意保守（宁可判 weak 让模型重查，也不假装 good）：
#   · 相关性只看**检索词覆盖率**（标题权重高于摘要），不做语义相似度 ——
#     语义模型要额外依赖与延迟，而覆盖率已足以区分「问就业政策返回节假日安排」。
#   · 权威站点只给小额加成，且**必须在有命中**时才加 —— 否则 gov.cn 上的无关页面
#     也会拿高分，那比不打分更糟。
#   · 判 irrelevant 时不返回空列表，仍把结果给模型，但 advice 明确要求改写检索词重查，
#     严禁把跑题结果拼进答案。

# site: 站点限定语法（Bing 原生支持，这里只负责解析 + 回显 + 命中标记）
_SITE_RE = re.compile(r"\bsite:(\S+)", re.I)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# 停用词：出现在任何查询里都不代表主题命中，计分时剔除
_STOP_TERMS = frozenset({
    "的", "了", "和", "与", "及", "在", "是", "有", "和", "或", "对", "中", "上", "下",
    "什么", "怎么", "如何", "请问", "一下", "帮我", "请", "能", "会", "吗", "呢",
    "最新", "今年", "目前", "现在", "介绍", "说说", "讲讲", "查", "查一下", "搜索",
    # 2026-12-05 批量对比补：时间泛词会让 Bing 把查询拆坏（「最近有什么大模型发布」
    # → 返回「最近（李圣杰的歌）」），计分与零交集判据都必须把它们剔掉。
    "最近", "近期", "近日", "当下", "近来", "刚刚", "当前", "这段",
    "the", "and", "for", "of", "in", "on", "to", "a", "an", "is", "are", "what", "how",
})
# 虚字：中文按双字切片会切出「有什」「么大」「近有」这类**跨词边界**的垃圾片段，
# 它们和主题无关却会与跑题页面误命中（让「零交集」判据失效）。含虚字的切片一律丢弃。
# 代价：极少数含虚字的真实词（如「多么」）被丢，方向安全 —— 宁可少算一个词项。
_FILLER_CHARS = frozenset("的了和与及在是有或对中上下什么怎如何请帮我能会吗呢这那哪几多少个位条款种样")
# 权威站点后缀（政府 / 教育 / 科研 / 官方组织）。命中只加小额分，不单独定性。
_AUTHORITY_SUFFIXES = (
    "gov.cn", "edu.cn", "ac.cn", "org.cn", "mil.cn", "gov", "edu",
    "who.int", "oecd.org", "ilo.org", "unesco.org",
)
_MAX_TERMS = 12

# —— 2026-12-05 对照测试发现的打分缺陷 ——
# 用外部检索做基准逐题比对后确认：有些**真正的答案**被本系统判成 irrelevant。
#   · 「DeepSeek最新发布的模型是什么」→ deepseek.com 首页 / App / GitHub 全是正解
#     （官网 news 页写着 V4.1 Flash），却只拿 0.106 分，因为标题「DeepSeek | Into the
#     Unknown」不含「发布/模型」，而这两个词本就不该当主题词。
#   · 「2025年中国旅游人次是多少」→ 「2025年国民经济和社会发展统计公报」是权威正解，
#     却拿 0.181 分判 irrelevant —— 标题里没有「旅游」二字，但正文里就有。
# 纯「标题字面覆盖率」无法识别这两类，所以补两个**低风险**的显式信号：
#   1. 品牌官网：查询里的品牌词出现在 host 里（问 DeepSeek 就该给 deepseek.com 高分）；
#   2. 权威文档：标题是统计公报/年度报告/白皮书/更新日志/技术文档这类「答案容器」。
# 两者都要求「至少沾边」（有命中或域名匹配），不会把完全跑题的页面抬起来。
_BRAND_MIN_LEN = 4
# 站内搜索镜像页（2026-12-05 批量对比）：图片/视频站会把用户查询原样当标题
# （「2026年有哪些主流的ai编程助手-短视频大全-高清在线观看」「…_360图片」），
# 标题覆盖率满分于是拿到 0.85 排第一，但点进去是站内搜索结果页，没有任何答案。
_MIRROR_HOSTS = (
    "image.so.com", "image.baidu.com", "pic.sogou.com", "image.sogou.com",
    "haokan.baidu.com", "v.baidu.com", "video.baidu.com", "so.tv.so.com",
    "search.bilibili.com", "image.chinaso.com", "pic.chinaso.com",
)
_MIRROR_TITLE_RE = re.compile(r"短视频大全|高清在线观看|在线观看|_?\d*图片$|图片搜索|视频搜索")


def _is_mirror_page(result: dict, query: str) -> bool:
    """结果是不是「站内搜索镜像页 / 把查询原样当标题的 SEO 页」。"""
    host = _host_of(str(result.get("url") or ""))
    title = str(result.get("title") or "")
    if any(host == h or host.endswith("." + h) for h in _MIRROR_HOSTS):
        return True
    if _MIRROR_TITLE_RE.search(title):
        return True
    # 标题几乎就是查询原文（去掉空格/大小写后互相包含），且来源不是权威/品牌站
    if query:
        t = re.sub(r"\s+", "", title).lower()
        q = re.sub(r"\s+", "", query).lower()
        if q and len(q) >= 6 and (q in t or t in q) and len(t) <= len(q) + 8:
            return True
    return False
# 标题里的「答案容器」词（数据/发布类问题的正解常长这样）
_ANSWER_DOC_RE = re.compile(
    r"统计公报|统计年鉴|年度报告|发展报告|白皮书|蓝皮书|更新日志|发布公告|技术文档|"
    r"模型卡|规划纲要|实施方案|管理办法|通知|公告|名单|目录|榜单")


def _split_site(query: str) -> tuple[str, str]:
    """把 ``site:domain`` 从查询里摘出来，返回 (去掉 site 的查询, 站点)。

    站点去掉协议与路径，只留 host；写不出 host 就当作没有限定（不猜）。
    """
    q = str(query or "")
    m = _SITE_RE.search(q)
    if not m:
        return q.strip(), ""
    raw = m.group(1).strip().strip("\"'").lower()
    if raw.startswith("http://") or raw.startswith("https://"):
        raw = urlparse(raw).hostname or ""
    else:
        raw = raw.split("/")[0]          # site:gov.cn/xxgk → gov.cn
    raw = raw.lstrip(".")
    if not raw or "." not in raw:
        return _SITE_RE.sub(" ", q).strip(), ""
    return _SITE_RE.sub(" ", q).strip(), raw


def _query_terms(query: str) -> list[str]:
    """把检索词拆成计分用的词项（去 site、去停用词、去重、限量）。

    中文按**双字切片**切（不引入分词依赖）：「就业政策」→ 就业/业政/政策。
    切片会带一点噪声，但覆盖率是「命中越多越高」，噪声只会稀释分母，
    不会让跑题结果虚高 —— 方向是安全的。

    单字中文与纯数字（年份/编号）**不计分**：实测「2026年 就业政策」里的 2026 与「年」
    几乎出现在任何一条结果里，会把「2026年节假日安排」这类完全跑题的条目抬到 weak，
    而那正是本次要消灭的误判。年份仍然留在**查询串**里交给搜索引擎做时间过滤。
    """
    q, _ = _split_site(query)
    out: list[str] = []
    for chunk in _CJK_RE.findall(q):
        chunk = chunk.strip()
        if len(chunk) < 3:               # 单字/双字整词保留（如「就业」），单字丢弃
            if (len(chunk) == 2 and chunk not in _STOP_TERMS
                    and chunk not in _GENERIC_TERMS
                    and not (set(chunk) & _FILLER_CHARS)):
                out.append(chunk)
            continue
        for i in range(len(chunk) - 1):
            term = chunk[i:i + 2]
            if (term not in _STOP_TERMS and term not in _GENERIC_TERMS
                    and not (set(term) & _FILLER_CHARS)):
                out.append(term)
    for w in _WORD_RE.findall(q):
        w = w.lower()
        if len(w) >= 2 and not w.isdigit() and w not in _STOP_TERMS and w not in _GENERIC_TERMS:
            out.append(w)
    dedup: list[str] = []
    for t in out:
        if t not in dedup:
            dedup.append(t)
    return dedup[:_MAX_TERMS]


def _host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_authority(host: str) -> bool:
    h = (host or "").lower()
    if not h:
        return False
    return any(h == s or h.endswith("." + s) for s in _AUTHORITY_SUFFIXES)


# --------------------------------------------------------------------------- 来源等级
# 2026-12-05 用户明确要求：来源优先级从高到低，且回答里必须标出每条事实的来源等级。
# 等级是**给模型用的决策依据**，不是打分项 —— 打分管「切不切题」，等级管「能不能当证据」。
# 关键约束：百科（L5）与企业宣传稿（L4）**不能作为唯一权威证据**；自媒体/转载（L6）最低。
SOURCE_LEVELS = {
    1: "政府官网正式发文",
    2: "权威行业协会/官方白皮书",
    3: "权威主流媒体原创报道",
    4: "企业官网产品页",
    5: "百科词条",
    6: "自媒体/财富号/转载文章",
}
SOURCE_LEVEL_NAMES = dict(SOURCE_LEVELS)
# 「唯一权威证据」的下限：bestLevel >= 这个值就必须声明证据等级不足。
_WEAK_EVIDENCE_LEVEL = 5

# 来源等级 → **排序**加权（2026-12-05 用户要求：来源优先级从高到低）。
# 真机实测原先只按相关性分数排序，会出现「L6 自媒体 0.76 排在 L1 政府原文 0.67 前面」，
# 模型从上往下读就先吃到二手稿。
# ⚠ 刻意**不改 score 本身**、只在排序时叠加：score 参与 good/weak/irrelevant 判定，
# 一旦把它压低，borderline 查询会从 good 掉到 irrelevant ⇒ 触发缩短重查 ⇒ 把已经够用的
# 结果（含图片）整个换掉（实测 test_run_search_falls_back_to_image_search_only_when_asked
# 就是这么挂的）。等级只用来在相关性接近时把权威来源顶到前面。
_LEVEL_BONUS = {1: 0.06, 2: 0.06, 3: 0.03}
_WEAK_LEVEL_FACTOR = 0.85


def _rank_key(result: dict) -> float:
    """排序键：相关性分数 + 来源等级加权（等级只在切题结果之间起作用）。"""
    score = float(result.get("score") or 0.0)
    if score <= 0.0:
        return score                     # 跑题结果不因来源权威而抬升
    level = int(result.get("sourceLevel") or 6)
    score += _LEVEL_BONUS.get(level, 0.0)
    if level >= _WEAK_EVIDENCE_LEVEL:
        score *= _WEAK_LEVEL_FACTOR
    return score

# L1：政府域名（gov.cn / gov / mil.cn）。政策原文只可能在这里。
_GOV_SUFFIXES = ("gov.cn", "gov", "mil.cn")
# L2：社团/科研/教育域名 + 明确是「白皮书/标准/公报/年鉴」这类官方容器。
_ASSOC_SUFFIXES = ("org.cn", "ac.cn", "edu.cn")
_ASSOC_HOSTS = (
    "stats.gov.cn",            # 统计局虽然带 gov.cn，单独列是为了优先判 L1（顺序上 gov 先判）
    "caict.ac.cn",             # 信通院
    "cnnic.cn",                # CNNIC
    "iresearch.com.cn",        # 艾瑞（商业研究机构，归 L2 偏宽，但白皮书有署名）
)
_OFFICIAL_DOC_RE = re.compile(
    r"白皮书|蓝皮书|统计公报|统计年鉴|年度报告|发展报告|研究报告|行业标准|国家标准|"
    r"团体标准|技术规范|标准定义|规划纲要|实施方案|指导意见|管理办法|实施细则|"
    r"官方名单|公示名单|入选名单|目录")
# L3：权威主流媒体（原创报道）。白名单而不是规则 —— 媒体域名没有统一后缀。
_MAINSTREAM_MEDIA = (
    "xinhuanet.com", "news.cn", "people.com.cn", "cctv.com", "cctv.cn", "cnr.cn",
    "gmw.cn", "ce.cn", "stcn.com", "cs.com.cn", "cnstock.com", "cls.cn",
    "caixin.com", "yicai.com", "jiemian.com", "thepaper.cn", "bjnews.com.cn",
    "nbd.com.cn", "eeo.com.cn", "21jingji.com", "chinadaily.com.cn", "chinanews.com.cn",
    "cyol.com", "workercn.cn", "sciencenet.cn", "stdaily.com", "chinanews.com",
    "scdaily.cn", "scol.com.cn", "cqnews.net", "xhby.net", "zju.edu.cn",
)
# L5：百科词条。**永远不能当唯一权威证据**（词条本身可被任何人编辑）。
_ENCYCLOPEDIA_HOSTS = (
    "baike.baidu.com", "baike.so.com", "baike.sogou.com", "wikipedia.org",
    "zh.wikipedia.org", "en.wikipedia.org", "britannica.com", "baike.com",
    "wiki.mbalib.com", "moegirl.org.cn",
)
# L6：自媒体 / 财富号 / 聚合转载。
_SELF_MEDIA_HOSTS = (
    "baijiahao.baidu.com", "mp.weixin.qq.com", "zhuanlan.zhihu.com", "weibo.com",
    "toutiao.com", "xueqiu.com", "eastmoney.com", "caifuhao.eastmoney.com",
    "c.m.163.com", "dy.163.com", "sohu.com", "baijiahao.baidu.com",
    "zhidao.baidu.com", "tieba.baidu.com", "douyin.com", "kuaibao.qq.com",
    "new.qq.com", "163.com", "sina.com.cn", "ifeng.com", "qq.com",
)
# 转载标记：标题/摘要里明说「转载/转自/来源：XX网」—— 这类条目必须提示「未核验原文」。
_REPRINT_RE = re.compile(r"转载|转自|来源[:：]\s*\S+网|原文刊发|【转】|编辑[:：]")


def _host_matches(host: str, candidates) -> bool:
    h = (host or "").lower()
    if not h:
        return False
    return any(h == c or h.endswith("." + c) for c in candidates)


def _source_level(result: dict, brand: str = "") -> tuple[int, bool]:
    """判定来源等级与「是否转载」。

    返回 (level, reprint)。未知站点一律给 6 —— 保守方向：宁可让模型声明证据等级不足，
    也不把来路不明的页面当权威来源用。
    """
    host = _host_of(str(result.get("url") or ""))
    title = str(result.get("title") or "")
    snippet = str(result.get("snippet") or "")
    blob = title + " " + snippet
    reprint = bool(_REPRINT_RE.search(blob))
    if _host_matches(host, _GOV_SUFFIXES):
        return 1, reprint
    if _host_matches(host, _ASSOC_HOSTS) or _host_matches(host, _ASSOC_SUFFIXES):
        # 社团/科研域名：内容是官方容器（白皮书/标准/公报）才算 L2，否则仍按 L2 但会被
        # 转载标记拖到 L6 —— 协会网站转载媒体报道的情况很常见。
        return (6 if reprint else 2), reprint
    if _host_matches(host, _ENCYCLOPEDIA_HOSTS):
        return 5, reprint
    if _host_matches(host, _MAINSTREAM_MEDIA):
        # 主流媒体转载别人的稿子仍是二手来源：降一级并标转载，供模型声明「未核验原文」。
        return (6 if reprint else 3), reprint
    if brand:
        # 品牌官网产品页：对自己产品是一手来源，但**不是行业权威**（L4）。
        return 4, reprint
    if _OFFICIAL_DOC_RE.search(title) and _host_matches(host, ("org.cn", "ac.cn", "edu.cn", "gov.cn")):
        return 2, reprint
    return 6, reprint


def _score_result(result: dict, terms: list[str], site: str, query: str = "") -> dict:
    """给单条结果补 score / authority / matchedTerms / siteMatch（不改动原有字段）。

    ``query``（2026-12-05 新增）：原始检索词，用于识别「品牌官网」——
    问「DeepSeek 最新模型」时 deepseek.com 就是最该给的来源，但它的标题里
    往往没有「发布/模型」这些词，纯覆盖率会把它判成跑题。
    """
    title = str(result.get("title") or "").lower()
    snippet = str(result.get("snippet") or "").lower()
    host = _host_of(str(result.get("url") or ""))
    matched = [t for t in terms if t in title or t in snippet]
    title_hits = sum(1 for t in terms if t in title)
    coverage = (title_hits * 2 + len(matched)) / (3 * len(terms)) if terms else 0.0
    authority = _is_authority(host)
    site_match = bool(site) and (host == site or host.endswith("." + site))
    score = coverage * 0.85
    if matched and authority:
        score += 0.15
    # —— 品牌官网：查询里的英文品牌词出现在 host 里 ——
    brand = ""
    if query:
        host_flat = host.replace("-", "").replace(".", "")
        for w in _WORD_RE.findall(query):
            wl = w.lower()
            if len(wl) >= _BRAND_MIN_LEN and wl in host_flat:
                brand = wl
                break
    if brand:
        # 官网对「这个品牌怎么了」类问题就是一手来源：直接抬到 good 线以上
        score = max(score, 0.5) + 0.1
    # —— 权威文档：标题是「答案容器」且来源权威/是品牌官网 ——
    if _ANSWER_DOC_RE.search(str(result.get("title") or "")) and (authority or brand):
        score += 0.2
    if site and not site_match:
        score *= 0.5          # 明确限定了站点却没命中：大幅降权，但不直接丢弃
    mirror = _is_mirror_page(result, query) and not authority and not brand
    if mirror:
        score *= 0.3          # 站内搜索镜像页：标题是查询原文，分数全靠这个假象
    level, reprint = _source_level(result, brand)
    out = dict(result)
    out["score"] = round(min(1.0, score), 3)
    out["authority"] = authority
    out["siteMatch"] = site_match
    out["brandOfficial"] = bool(brand)
    out["mirrorPage"] = bool(mirror)
    out["matchedTerms"] = matched[:8]
    # 来源等级（2026-12-05 用户要求）：模型必须据此标注每条事实的来源等级，
    # 且 L5（百科）/ L4（企业宣传稿）不得作为唯一权威证据。
    out["sourceLevel"] = level
    out["sourceLevel"] = level
    out["sourceLevelName"] = SOURCE_LEVEL_NAMES[level]
    out["reprint"] = reprint
    return out


def _judge(scored: list[dict]) -> dict:
    """整体判定：good / weak / irrelevant + 给模型的一句话建议。

    另给来源等级汇总（2026-12-05 用户要求）：bestLevel / levelCounts / onlyWeakEvidence /
    needsOriginalCheck —— 模型据此决定「能不能当权威证据」「要不要 web_fetch 抓原文核验」。
    """
    levels = [int(r.get("sourceLevel") or 6) for r in scored]
    best = min(levels) if levels else 6
    level_counts: dict[str, int] = {}
    for lv in levels:
        key = str(lv)
        level_counts[key] = level_counts.get(key, 0) + 1
    reprints = sum(1 for r in scored if r.get("reprint"))
    # 最高等级也只是百科/企业稿/自媒体 ⇒ 没有权威证据，必须让模型声明。
    only_weak = bool(scored) and best >= _WEAK_EVIDENCE_LEVEL
    # 有转载条目且最高等级不是 L1 ⇒ 关键事实需要抓原文核验（政策批次/名单/报告数据尤其）。
    needs_original = bool(scored) and (reprints > 0 or best >= 3)

    if not scored:
        return {"verdict": "irrelevant", "max": 0.0, "avg": 0.0, "goodCount": 0,
                "authorityCount": 0, "bestLevel": 6, "bestLevelName": SOURCE_LEVEL_NAMES[6],
                "levelCounts": {}, "reprintCount": 0, "onlyWeakEvidence": True,
                "needsOriginalCheck": False,
                "advice": "本轮没有可用结果：必须改写检索词重查，或如实说明未检索到公开资料。"}
    scores = [float(r.get("score") or 0.0) for r in scored]
    mx = max(scores)
    avg = sum(scores) / len(scores)
    good = sum(1 for s in scores if s >= 0.45)
    auth = sum(1 for r in scored if r.get("authority"))
    level_note = f"最高来源等级 L{best}（{SOURCE_LEVEL_NAMES[best]}）"
    if only_weak:
        level_note += "，**无权威来源**（百科/企业稿/自媒体不能作唯一证据，必须声明并给核验路径）"
    if needs_original:
        level_note += f"，有 {reprints} 条转载 ⇒ 关键事实须 web_fetch 抓原文核验"
    if mx >= 0.45:
        verdict = "good"
        advice = ("已有切题结果：优先采用 score 高且 sourceLevel 高（L1 政府 > L2 协会/白皮书 > "
                  f"L3 主流媒体）的条目作答，逐条写明来源机构名（不要写等级代号）。{level_note}。")
    elif mx >= 0.2:
        verdict = "weak"
        advice = ("相关性偏低：改写检索词（核心主题词 + 权威定向词，必要时加 site: 限定）"
                  f"再查一轮，最多重试 2 轮；仍不足则按证据不足作答并说明局限。{level_note}。")
    else:
        verdict = "irrelevant"
        advice = ("本轮结果与问题基本无关：不得据此作答，也不得判定「网上没有」——"
                  "必须改写检索词重查（去掉噪声词、换核心主题词、加 site: 权威站点）。"
                  f"{level_note}。")
    return {"verdict": verdict, "max": round(mx, 3), "avg": round(avg, 3),
            "goodCount": good, "authorityCount": auth, "advice": advice,
            "bestLevel": best, "bestLevelName": SOURCE_LEVEL_NAMES[best],
            "levelCounts": level_counts, "reprintCount": reprints,
            "onlyWeakEvidence": only_weak, "needsOriginalCheck": needs_original}


def _log_eval(query: str, site: str, terms: list[str], scored: list[dict], verdict: dict) -> None:
    """评估日志（用户要求分开打印）：检索词 / 每条打分 / 分支判定理由。"""
    logger.info("[search-eval] 检索词=%s site=%s 词项=%s", query, site or "-", terms)
    for i, r in enumerate(scored, 1):
        logger.info("[search-eval] #%d score=%s level=L%s(%s) reprint=%s authority=%s "
                    "siteMatch=%s host=%s title=%s",
                    i, r.get("score"), r.get("sourceLevel"), r.get("sourceLevelName"),
                    r.get("reprint"), r.get("authority"), r.get("siteMatch"),
                    _host_of(str(r.get("url") or "")) or "-", str(r.get("title") or "")[:60])
    logger.info("[search-eval] 判定=%s max=%s avg=%s good=%s authority=%s bestLevel=L%s "
                "onlyWeak=%s needsOriginal=%s 理由=%s",
                verdict.get("verdict"), verdict.get("max"), verdict.get("avg"),
                verdict.get("goodCount"), verdict.get("authorityCount"),
                verdict.get("bestLevel"), verdict.get("onlyWeakEvidence"),
                verdict.get("needsOriginalCheck"), verdict.get("advice"))



async def run_image_search(query: str, count: int = 6) -> dict:
    """联网搜图片。返回可展示的缩略图 + 来源站原图 + 出处，失败抛 RuntimeError。"""
    q = (query or "").strip()
    if not q:
        raise RuntimeError("图片搜索词为空")
    limit = _safe_int(count, 6, 1, 10)
    last = ""
    for host in _IMAGE_HOSTS:
        url = f"{host}?q={quote_plus(q)}&form=HDRSC2&first=1"
        try:
            page = await _get(url, timeout=_get_timeout(10.0))
        except Exception as exc:                      # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
            continue
        results = _parse_bing_images(page, limit)
        if results:
            return {
                "query": q,
                "engine": urlparse(host).netloc,
                "count": len(results),
                "results": results,
                # 给提示词/前端的稳定入口：images 恒为「能展示的地址」
                "images": [r["image"] for r in results],
                "imageCount": len(results),
                "originals": [r["original"] for r in results if r["original"]],
            }
        last = "图片页里没有可解析的条目（可能被反爬拦截）"
    raise RuntimeError(last or "图片搜索失败")


# 口语请求前缀（2026-12-05）：模型常把用户原话整句当检索词（「给我推荐一个文旅AI agent2.0」），
# 而搜索引擎对「给我推荐一个」这种祈使前缀只会当成关键词匹配 —— 实测带前缀时首条是
# 「百度图片」、切题结果掉到 0.28；剥掉前缀后首条即「文旅Agent2.0发布会」（0.85）。
# 只剥**开头**的请求式前缀，中间的「推荐」不动（那是主题的一部分）。
_ASK_PREFIX_RE = re.compile(
    r"^\s*(?:请问|麻烦|帮我|给我|替我|我想|想要|想|能否|可以|能不能|你能否|请帮我|帮忙|请)*\s*"
    r"(?:推荐|介绍|说说|讲讲|查找|查一下|查查|搜索|搜一下|搜搜|找一下|找找|看看|列出|列举|"
    r"告诉我|分析一下|分析|查询|查询一下|查|搜|找)\s*"
    r"(?:一下|一些|几个|一个|一份|一套|几款|一款|几个|些)?\s*的?\s*")
# 开头的时间泛词：留在查询串里会被搜索引擎当成查询主体（实测「最近有什么大模型发布」
# → 返回「最近（李圣杰的歌）」）。年份（2026年）不动 —— 那是有效的时间过滤。
_TIME_PREFIX_RE = re.compile(
    r"^\s*(?:最近|近期|最新|目前|现在|今年|当下|近日|刚刚|近来|这段时间|最近一段时间)\s*"
    r"(?:有什么|有哪些|有什么新的|有哪些新的|有哪些新|有什么新)?\s*")


def _strip_ask_prefix(query: str) -> str:
    """剥掉开头的口语请求前缀；剥完没内容就原样返回（宁可带前缀也不把查询清空）。"""
    plain, site = _split_site(query)
    stripped = plain
    for _ in range(3):                     # 「请帮我推荐一下」这种可能叠多层
        nxt = _ASK_PREFIX_RE.sub("", stripped, count=1)
        if nxt == stripped:
            break
        stripped = nxt
    # 开头的时间泛词同样要剥：2026-12-05 批量对比实测「最近有什么大模型发布」
    # 被 Bing 拆成「最近」→ 返回「最近（李圣杰2006年演唱的歌曲）」。
    # 时间词交给搜索引擎做时间过滤即可，留在查询串里只会把主题带偏。
    for _ in range(2):
        nxt = _TIME_PREFIX_RE.sub("", stripped, count=1)
        if nxt == stripped:
            break
        stripped = nxt
    stripped = stripped.strip(" ，。、？?！!")
    if len(stripped) < 2:
        return query
    return (f"{stripped} site:{site}" if site else stripped).strip()


async def run_search(query: str, count: int = 6, top_k: int | None = None) -> dict:
    """联网搜索。返回 {...} 或抛 RuntimeError（由 invoke 包装成 ok=False）。

    ``top_k``（2026-12-05）：候选条数上限，1-20。与 ``count`` 并存时取较大者 ——
    兼容既有调用方（只传 count）与新链路（要更多候选再按 score 取舍）。
    """
    raw = (query or "").strip()
    if not raw:
        raise RuntimeError("搜索词为空")
    q = _strip_ask_prefix(raw)
    if q != raw:
        logger.info("[search-eval] 剥除口语前缀：%s → %s", raw, q)
    limit = _safe_int(count, 6, 1, 10)
    if top_k is not None:
        limit = max(limit, _safe_int(top_k, 8, 1, 20))
    data = await _search_once(q, limit)
    data["rawQuery"] = raw
    # —— 跑题 / 偏弱时的确定性兜底（2026-12-05 真机实测）——
    # 实测搜索引擎对多词中文查询会退化成「只按第一个词检索」：「新职业 报告」返回的是
    # 「新」的词典释义，「2026年 就业政策」返回节假日安排，「显生纪 游拍AI」返回寒武纪。
    # 这类结果**不是**「网上没有」，而是查询形态问题 —— 让模型自己改写要再花一整轮
    # （还可能改错），这里在工具内先做一次**缩短重查**：取最长的中文词组（最具体的
    # 名词短语）单独检索，site: 保留。
    # irrelevant 试全部候选（最多 2 个）；weak 只试第一个（已经有东西可用，别为提分
    # 多打请求）。good 不重查。
    first_verdict = (data.get("relevance") or {}).get("verdict")
    if first_verdict in ("irrelevant", "weak"):
        cands = _shorten_queries(q)
        if first_verdict == "weak":
            cands = cands[:1]
        for short in cands:
            try:
                retry = await _search_once(short, limit)
            except RuntimeError as exc:
                logger.info("[search-eval] 缩短重查失败 query=%s：%s", short, exc)
                continue
            better = float((retry.get("relevance") or {}).get("max") or 0) > \
                float((data.get("relevance") or {}).get("max") or 0)
            retry_verdict = (retry.get("relevance") or {}).get("verdict")
            # 接受条件必须同时看**判定等级**：max 分会被「只剩一个泛词」的查询骗到
            # （「发布 site:gov.cn」的标题覆盖率天然高，但内容是词典释义）。
            # 只有等级真的提升（irrelevant→weak/good、weak→good）才允许替换原结果。
            upgraded = (_VERDICT_RANK.get(retry_verdict, -1)
                        > _VERDICT_RANK.get(first_verdict, -1))
            logger.info("[search-eval] 缩短重查 %s→%s better=%s upgraded=%s verdict=%s",
                        q, short, better, upgraded, retry_verdict)
            if better and upgraded:
                retry["rewrittenFrom"] = q
                retry["rawQuery"] = raw
                data = retry
                break
            # 候选用尽前若已不是「跑题」，就停手，别为提分继续打请求
            if retry_verdict != "irrelevant":
                break

    # —— 官方文件 / 专项报告 / 标准定义：自动补 site 定向检索（最多两轮）——
    # 2026-12-05 用户要求：这三类问题泛检索常只拿到转载摘要与自媒体解读，模型会拿二手稿
    # 当权威。这里在工具侧补 site:gov.cn / site:org.cn，接受条件是**来源等级真的变好**
    # （bestLevel 变小），而不是分数变高 —— 定向检索的相关性分数天然偏低。
    # 两轮都拿不到更权威的来源时，把 officialSearch 标记留给模型，由提示词要求它
    # 给「公开渠道未找到 + 核验路径」而不是硬编。
    #
    # ⚠ 必须放在缩短重查**之后**、且不能被它提前 return 跳过：缩短重查解决的是「跑题」，
    # 定向检索解决的是「来源不够权威」，两者正交；先 return 就会让政策类问题永远拿不到
    # 政府原文（单测 test_official_search_* 锁定）。
    official_cands = _official_queries(q)
    base_level = int((data.get("relevance") or {}).get("bestLevel") or 6)
    # 只有**首查缺权威来源**（bestLevel ≥ 4，即没有 L1~L3）才值得补 site 定向检索。
    # 首查已经拿到政府原文 / 协会白皮书 / 主流媒体原创（L1~L3）时再打两轮纯属浪费请求，
    # 还会把已经够用的结果换掉（单测 test_run_search_does_not_retry_when_relevant 锁定
    # 「已有 mohrss.gov.cn 就绝不能再出现 site: 查询词」）。
    # 这也让「判 good 就不重查」的原语义保持不变 —— 定向检索只在来源等级不足时介入。
    if official_cands and base_level >= _OFFICIAL_NEED_LEVEL:
        rounds = 0
        for cand in official_cands[:_MAX_OFFICIAL_ROUNDS]:
            rounds += 1
            try:
                targeted = await _search_once(cand, limit)
            except RuntimeError as exc:
                logger.info("[search-eval] 官方定向检索失败 query=%s：%s", cand, exc)
                continue
            t_rel = targeted.get("relevance") or {}
            t_level = int(t_rel.get("bestLevel") or 6)
            t_verdict = t_rel.get("verdict")
            logger.info("[search-eval] 官方定向检索 %s→%s bestLevel L%s→L%s verdict=%s",
                        q, cand, base_level, t_level, t_verdict)
            if t_level < base_level and t_verdict != "irrelevant":
                targeted["rewrittenFrom"] = q
                targeted["rawQuery"] = raw
                targeted["officialSearch"] = {"rounds": rounds, "site": _split_site(cand)[1],
                                              "improved": True}
                return targeted
        data["officialSearch"] = {"rounds": rounds, "improved": False,
                                  "sites": list(_OFFICIAL_SITES),
                                  "note": "已做官方站点定向检索，未找到更权威的原文来源"}
    return data


def _shorten_queries(query: str) -> list[str]:
    """跑题时的确定性重查候选（最多 2 个），site: 限定保留。

    实测依据（2026-12-05 真机）：
      · 「2026年 就业政策 补贴」→ 取最长词组「就业政策」⇒ 命中；
      · 「介绍未来5年潜力大的3个新职业」是**无空格长句**，最长词组是「年潜力大的」（噪声），
        而中文核心名词通常落在**句末**（「个新职业」→ 新职业）⇒ 补一个句末候选。

    **句末候选只在它不是泛词时才生成**（2026-12-05 血泪）：
    真机上模型给出「AI Agent 2.0 文旅 智慧旅游 平台 发布 site:gov.cn」，句末候选把它
    砍成「发布 site:gov.cn」—— 只剩一个泛词，搜索引擎返回「发布」的词典释义，
    而它的标题覆盖率天然很高，于是被当成「更好的结果」替换掉了原结果，模型据此
    断言「网上没有文旅 Agent 产品」。泛词单独成查询必然跑题，必须挡掉。
    """
    plain, site = _split_site(query)
    chunks = [c for c in _CJK_RE.findall(plain)
              if len(c) >= 2 and c not in _STOP_TERMS]
    if not chunks:
        return []
    suffix = f" site:{site}" if site else ""
    plain_stripped = plain.strip()
    cands: list[str] = []
    longest = max(chunks, key=len)
    # 最长词组：只在它确实比原查询短（还有别的东西可丢）时才用
    if longest != plain_stripped and longest not in _GENERIC_TERMS:
        cands.append(longest)
    # 句末核心词：中文核心名词常落在句末（「个新职业」→ 新职业）；泛词不取。
    if len(chunks) >= 2:
        tail = chunks[-1][-3:]
        if tail not in _GENERIC_TERMS and tail not in cands:
            cands.append(tail)
    out: list[str] = []
    for c in cands:
        if len(c) < 2:
            continue
        s = (c + suffix).strip()
        if s != query.strip() and s not in out:
            out.append(s)
    return out[:2]


_VERDICT_RANK = {"irrelevant": 0, "weak": 1, "good": 2}
# 泛词：单独拿去做检索词必然跑题（返回的是该词的词典释义或泛泛的行业页），
# 不能作为缩短重查的候选。2026-12-05 真机：「…平台 发布 site:gov.cn」被砍成
# 「发布 site:gov.cn」，结果整页是「发布」的词典条目。
_GENERIC_TERMS = frozenset({
    "发布", "平台", "方案", "产品", "公司", "厂商", "系统", "服务", "应用", "技术",
    "案例", "落地", "建设", "发展", "项目", "中心", "大会", "论坛", "报告", "白皮书",
    "信息", "数据", "智能", "智慧", "数字", "行业", "产业", "市场", "企业", "机构",
})

# —— 官方文件 / 专项报告 / 标准定义意图（2026-12-05 用户要求）——
# 用户问这三类东西时，泛检索很容易只拿到转载摘要和自媒体解读，模型就会拿二手稿当权威。
# 这里在工具侧**自动补 site 定向检索**（最多两轮），失败后由提示词给「公开渠道未找到 + 核验路径」。
_OFFICIAL_INTENT_RE = re.compile(
    r"政策|文件|通知|办法|规定|条例|批次|名单|公示|目录|报告|白皮书|蓝皮书|"
    r"标准|定义|规范|指南|规划|纲要|实施方案|指导意见|统计|口径|数据|"
    r"官方|正式发布|印发|出台")
# 定向站点：政府优先，其次社团/科研（协会白皮书、行业标准多在这里）。
_OFFICIAL_SITES = ("gov.cn", "org.cn")
_MAX_OFFICIAL_ROUNDS = 2
# 首查 bestLevel 已经 ≤ 3（政府/协会白皮书/主流媒体原创）时不再补定向检索：
# 定向检索的目的是**提升来源等级**，等级够用时多打两轮只会浪费请求（还会撞反爬）。
_OFFICIAL_NEED_LEVEL = 4


def _official_queries(query: str) -> list[str]:
    """官方意图的 site 定向检索候选（最多 2 个，已带 site: 就原样返回空）。

    为什么不复用 `_shorten_queries`：那里的候选是为「跑题」设计的（取最长词组），
    这里是「切题但来源不够权威」，需要的是**同一个主题 + 权威站点限定**。
    检索词主体取原查询去掉已有 site: 与口语前缀，控制在 2~4 个核心词量级。
    """
    plain, site = _split_site(query)
    if site:
        return []                       # 用户/模型已经限定过站点，不重复加
    if not _OFFICIAL_INTENT_RE.search(plain):
        return []
    chunks = [c for c in _CJK_RE.findall(plain)
              if len(c) >= 2 and c not in _STOP_TERMS and c not in _GENERIC_TERMS]
    if not chunks:
        return []
    # 取最长的 2~3 个词组拼成主体（去掉泛词后剩下的才是主题）
    core = " ".join(sorted(chunks, key=len, reverse=True)[:3])
    core = core.strip()
    if len(core) < 2:
        return []
    return [f"{core} site:{s}" for s in _OFFICIAL_SITES]


def _shorten_query(query: str) -> str:
    """第一个重查候选（保留给单测与旧调用点）。"""
    cands = _shorten_queries(query)
    return cands[0] if cands else ""


# --------------------------------------------------------------------------- Bing 退化检测
# Bing 对中文查询会「首字退化」：把「文旅智能体」当成「文」去查，返回一整页词典释义。
# 这类结果**不能**交给模型（它会把「文 wén - 漢典」当成「没找到文旅产品」的依据），
# 更不能参与相关性判定（词典页标题里恰好含被拆出来的单字，覆盖率会虚高）。
# 判据：结果里出现词典/字典站，或标题形如「X（汉语文字）」「X_百度百科」且 X 是单字。
_DICT_HOSTS = (
    "zdic.net", "hanyuguoxue.com", "chagushici.com", "dict.revised.moe.edu.tw",
    "iciba.com", "shidianguji.com", "guoxuedashi.net", "hanziyuan.com",
)
_DICT_TITLE_RE = re.compile(
    r"^.{1,3}(?:（汉语文字）|（汉语字）|\s*[wéi]\s*-\s*漢典|的意思与解释|怎么读|的拼音)")


def _looks_degraded(results: list[dict]) -> bool:
    """结果集是不是「首字退化」出来的词典页（≥2 条命中即判退化）。"""
    hits = 0
    for r in results:
        host = _host_of(str(r.get("url") or ""))
        title = str(r.get("title") or "")
        if any(host == h or host.endswith("." + h) for h in _DICT_HOSTS):
            hits += 1
        elif _DICT_TITLE_RE.search(title):
            hits += 1
    return hits >= 2


def _looks_off_topic(results: list[dict], terms: list[str]) -> bool:
    """结果集与检索词**零主题词交集** ⇒ 判退化（比词典站判据更通用）。

    2026-12-05 批量对比发现退化不止「查词典」一种形态：
      · 「最近有什么大模型发布」→ Bing 返回「最近（李圣杰2006年演唱的歌曲）」——
        搜索引擎把开头的时间泛词「最近」当成了查询主体。音乐站不是词典站，
        上一版判据抓不到，结果整轮被判 irrelevant 且模型据此说「网上没有」。
    只要所有结果的标题+摘要里**一个主题词都没有**，就是查询被拆坏了。
    """
    if not terms:
        return False
    for r in results:
        blob = (str(r.get("title") or "") + " " + str(r.get("snippet") or "")).lower()
        if any(t in blob for t in terms):
            return False
    return True


async def _engine_bing(q: str, limit: int) -> tuple[str, list[dict], str]:
    """打 Bing（双 host 兜底）。返回 (engine名, 结果, 页面HTML)。全失败抛 RuntimeError。"""
    last = ""
    for host in _HOSTS:
        url = (f"{host}?q={quote_plus(q)}&count={limit}"
               f"&setlang=zh-CN&mkt=zh-CN&form=QBLH")
        try:
            page = await _get(url, timeout=_get_timeout(8.0))
        except Exception as exc:                      # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
            continue
        results = _parse_bing(page, limit)
        terms = _query_terms(q)
        if results and (_looks_degraded(results) or _looks_off_topic(results, terms)):
            # 退化成词典页 / 与主题零交集 ⇒ 当作这个 host 没拿到结果，换下一个 host
            # 或让百度、360 顶上（绝不能把这批结果交给模型当证据）
            last = "Bing 查询被拆坏（返回词典释义页或与主题零交集），结果已丢弃"
            logger.warning("[search-eval] Bing 退化丢弃 host=%s query=%s", host, q)
            continue
        if results:
            return urlparse(host).netloc, results, page
        last = "结果页里没有可解析的条目（可能被反爬拦截）"
    raise RuntimeError(last or "Bing 搜索失败")


# --------------------------------------------------------------------------- 引擎节流
# 百度按**请求密度**反爬：单次/低频请求正常返回 830KB 结果页，但 agent 一轮里连续
# 检索（PC 3 次重试 + 移动版）会把它打到「百度安全验证」，而且一旦触发，短时间内
# 连移动版也一起拦（2026-12-05 真机：单跑 4 次全 OK，agent 连跑 3 轮全被拦）。
# 所以这里做进程内冷却：被拦后 60s 内不再碰百度，直接让 Bing 顶上来 ——
# 宁可少一个引擎，也不能把 4 次请求和 4 秒等待浪费在必然失败的验证页上。
_BAIDU_COOLDOWN_SECONDS = 180.0
_BAIDU_MIN_INTERVAL = 1.5
_baidu_state = {"cooldown_until": 0.0, "last": 0.0}
# 360 同样按密度反爬（实测连打 3 次只成 1 次），独立节流
_SO360_COOLDOWN_SECONDS = 90.0
_SO360_MIN_INTERVAL = 2.0
_so360_state = {"cooldown_until": 0.0, "last": 0.0}


def _baidu_available() -> bool:
    return time.monotonic() >= _baidu_state["cooldown_until"]


def _baidu_cooldown(reason: str) -> None:
    _baidu_state["cooldown_until"] = time.monotonic() + _BAIDU_COOLDOWN_SECONDS
    logger.warning("百度进入冷却 %.0fs：%s", _BAIDU_COOLDOWN_SECONDS, reason)


async def _engine_baidu(q: str, limit: int) -> tuple[str, list[dict], str]:
    """打百度。返回 (engine名, 结果, 页面HTML)。失败抛 RuntimeError。

    ``rn`` 是百度的每页条数参数；不给它默认只回 10 条，与 limit 对齐即可。
    必须用 ``_BAIDU_HEADERS``（只带 UA 会被回安全验证页）。

    PC 版最多 2 次尝试（实测连续检索时第 2 次起会被回验证页，退避后常能恢复）；
    PC 全失败再降级到移动版（结果明显更跑题，但有总比没有强）。
    **不要为了成功率堆重试**：一次 run_search 里百度最多打 3 次（2 PC + 1 移动），
    10 个查询就是 30 次请求，批量对比实测必然把 IP 打进冷却。失败就交给 360 / Bing。
    """
    if not _baidu_available():
        raise RuntimeError("百度处于反爬冷却期，本次跳过")
    url = f"{_BAIDU_HOST}?wd={quote_plus(q)}&rn={max(10, limit)}&ie=utf-8"
    last = ""
    for attempt in range(2):
        gap = time.monotonic() - _baidu_state["last"]
        if gap < _BAIDU_MIN_INTERVAL:
            await asyncio.sleep(_BAIDU_MIN_INTERVAL - gap)
        try:
            page = await _get(url, timeout=_get_timeout(8.0), headers=_BAIDU_HEADERS)
        except Exception as exc:                      # noqa: BLE001
            raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
        if "百度安全验证" in page:
            # 必须和「真的没有结果」区分开：这是反爬拦截，不是「网上查不到」
            last = "百度返回安全验证页（反爬拦截）"
            if attempt < 1:
                await asyncio.sleep(1.0 + attempt)
            continue
        results = _parse_baidu(page, limit)
        if results:
            _baidu_state["last"] = time.monotonic()
            return "www.baidu.com", results, page
        last = "结果页里没有可解析的条目（可能被反爬拦截）"
        break
    # PC 版被拦/解析不出 ⇒ 换移动版再试一次（实测 m.baidu.com 不做安全验证）
    murl = f"https://m.baidu.com/s?word={quote_plus(q)}&rn={max(10, limit)}"
    try:
        mpage = await _get(murl, timeout=_get_timeout(8.0), headers=_BAIDU_M_HEADERS)
    except Exception as exc:                          # noqa: BLE001
        _baidu_cooldown(last)
        raise RuntimeError(f"{last}；移动版也失败：{type(exc).__name__}: {exc}") from exc
    if "百度安全验证" in mpage:
        _baidu_cooldown("PC 与移动版均返回安全验证页")
        raise RuntimeError(f"{last}；移动版同样返回安全验证页")
    mresults = _parse_baidu_mobile(mpage, limit)
    if mresults:
        _baidu_state["last"] = time.monotonic()
        return "m.baidu.com", mresults, mpage
    _baidu_cooldown(last)
    raise RuntimeError(f"{last}；移动版也没有可解析的条目")


# --------------------------------------------------------------------------- 搜狗（2026-12-05）
# 第四引擎。百度/360 都按密度反爬，本机或高频场景下会整轮失效；搜狗实测 420KB、
# 11 个 vrwrap 块，且 h3 里的 ``data-url`` 直接给出真实落地页。
#   · 块：``<div class="vrwrap">``
#   · 真实 URL：``data-url="https://…"``（href 是 /link?url= 跳转）
#   · 标题：``<h3 class="vr-title"><a>…</a></h3>``
#   · 摘要：``class="space-txt"`` 一带，兜底走标题之后的纯文本
_SOGOU_HOST = "https://www.sogou.com/web"
_SOGOU_BLOCK_SPLIT = re.compile(r"(?=<div[^>]+class=\"[^\"]*\bvrwrap\b)", re.S)
_SOGOU_DATA_URL = re.compile(r"\bdata-url=\"(https?://[^\"]+)\"")
_SOGOU_H3A = re.compile(r"<h3[^>]*>\s*(?:<[^>]+>\s*)*<a[^>]*>(.*?)</a>", re.S)
_SOGOU_DESC = re.compile(r"class=\"[^\"]*(?:space-txt|ft|text-layout)[^\"]*\"[^>]*>(.*?)</(?:div|p|span)>", re.S)
_SOGOU_HEADERS = {
    "User-Agent": _UA,
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://www.sogou.com/",
}
_SOGOU_COOLDOWN_SECONDS = 90.0
_SOGOU_MIN_INTERVAL = 2.0
_sogou_state = {"cooldown_until": 0.0, "last": 0.0}


def _parse_sogou(page: str, limit: int) -> list[dict]:
    """从搜狗结果页抽 [{title,url,snippet,image}]；抽不到返回 []。"""
    out: list[dict] = []
    seen: set[str] = set()
    for chunk in _SOGOU_BLOCK_SPLIT.split(page or "")[1:]:
        mu = _SOGOU_DATA_URL.search(chunk)
        if not mu:
            continue
        url = _html.unescape(mu.group(1)).strip()
        if not url.startswith("http") or url in seen:
            continue
        hm = _SOGOU_H3A.search(chunk)
        if not hm:
            continue
        title = _clean(hm.group(1))
        if not title:
            continue
        seen.add(url)
        snippet = ""
        dm = _SOGOU_DESC.search(chunk)
        if dm:
            snippet = _clean(dm.group(1))
        if len(snippet.strip()) < 25:
            body = _SCRIPT_STYLE.sub(" ", chunk[hm.end():])
            body = _TAG.sub(" ", body)
            for _ in range(2):
                body = _html.unescape(body)
                body = _TAG.sub(" ", body)
            body = re.sub(r"\s+", " ", body)
            body = body.strip(" ，。、-—|")
            if len(body) > len(snippet):
                snippet = body[:500]
        out.append({
            "title": title[:200],
            "url": url[:600],
            "snippet": snippet[:500],
            "image": _pick_image(chunk, "https://www.sogou.com"),
        })
        if len(out) >= limit:
            break
    return out


async def _engine_sogou(q: str, limit: int) -> tuple[str, list[dict], str]:
    """打搜狗。返回 (engine名, 结果, 页面HTML)。失败抛 RuntimeError。"""
    if time.monotonic() < _sogou_state["cooldown_until"]:
        raise RuntimeError("搜狗处于反爬冷却期，本次跳过")
    url = f"{_SOGOU_HOST}?query={quote_plus(q)}"
    gap = time.monotonic() - _sogou_state["last"]
    if gap < _SOGOU_MIN_INTERVAL:
        await asyncio.sleep(_SOGOU_MIN_INTERVAL - gap)
    try:
        page = await _get(url, timeout=_get_timeout(8.0), headers=_SOGOU_HEADERS)
    except Exception as exc:                          # noqa: BLE001
        raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
    _sogou_state["last"] = time.monotonic()
    results = _parse_sogou(page, limit)
    if not results:
        _sogou_state["cooldown_until"] = time.monotonic() + _SOGOU_COOLDOWN_SECONDS
        raise RuntimeError("结果页里没有可解析的条目（可能被反爬拦截）")
    return "www.sogou.com", results, page


async def _engine_360(q: str, limit: int) -> tuple[str, list[dict], str]:
    """打 360 搜索。返回 (engine名, 结果, 页面HTML)。失败抛 RuntimeError。

    360 同样按密度反爬（实测连打 3 次只成 1 次），所以：失败退避重试 1 次，
    仍失败则冷却 90s，别让每次检索都在必败的请求上耗时间。
    """
    if time.monotonic() < _so360_state["cooldown_until"]:
        raise RuntimeError("360 处于反爬冷却期，本次跳过")
    url = f"{_SO360_HOST}?q={quote_plus(q)}"
    last = ""
    for attempt in range(2):
        gap = time.monotonic() - _so360_state["last"]
        if gap < _SO360_MIN_INTERVAL:
            await asyncio.sleep(_SO360_MIN_INTERVAL - gap)
        try:
            page = await _get(url, timeout=_get_timeout(8.0))
        except Exception as exc:                      # noqa: BLE001
            raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
        _so360_state["last"] = time.monotonic()
        results = _parse_360(page, limit)
        if results:
            return "www.so.com", results, page
        last = "结果页里没有可解析的条目（可能被反爬拦截）"
        if attempt == 0:
            await asyncio.sleep(1.5)
    _so360_state["cooldown_until"] = time.monotonic() + _SO360_COOLDOWN_SECONDS
    logger.warning("360 进入冷却 %.0fs：%s", _SO360_COOLDOWN_SECONDS, last)
    raise RuntimeError(last or "360 搜索失败")


async def _search_once(q: str, limit: int) -> dict:
    """打一次搜索（多引擎并行取并集），返回带打分与判定的结果字典；全失败抛 RuntimeError。

    2026-12-05 改造：原来只有 Bing。实测 Bing 对中文查询会**首字退化**
    （「文旅 Agent 2.0」→「文」字典页、「显生纪 游拍AI」→「显」字典页），
    而百度同一查询第 1 条就是「文旅Agent2.0发布会」，摘要里带出主办方
    「显生纪(青岛)人工智能科技有限公司」—— 这正是「豆包能找到产品、本系统找不到」的根因。

    现在两个引擎**并行**打，按 url 去重后统一打分排序：
      · 并行而不是串行：不多花等待时间，单引擎挂掉也不影响另一边的结果；
      · 取并集而不是「百度优先、Bing 兜底」：中文品类靠百度，英文/技术类 Bing 仍更好，
        任何一边先到都算成功，不必赌哪个引擎更适配这个查询；
      · **不因为某个引擎失败而判整次失败**：只有两边都空才抛错（否则中文问题会
        因为 Bing 退化成词典页而被误判成「网上没有」）。
    """
    _plain, site = _split_site(q)
    terms = _query_terms(q)
    cache_key = (q.strip().lower(), int(limit))
    cached = _cache_get(cache_key)
    if cached is not None:
        # 命中缓存：零请求。引擎仍在冷却期时，这是唯一能拿到好结果的路径。
        cached["cached"] = True
        logger.info("[search-eval] 命中缓存 query=%s limit=%s（跳过全部引擎请求）", q, limit)
        return cached
    engines = (_engine_baidu, _engine_bing, _engine_360, _engine_sogou)
    pages = await asyncio.gather(*(fn(q, limit) for fn in engines), return_exceptions=True)

    merged: list[dict] = []
    seen: set[str] = set()
    used: list[str] = []
    page_html = ""
    errors: list[str] = []
    for outcome in pages:
        if isinstance(outcome, BaseException):
            errors.append(f"{type(outcome).__name__}: {outcome}")
            logger.info("[search-eval] 引擎失败 query=%s：%s", q, outcome)
            continue
        name, results, page = outcome
        used.append(name)
        page_html = page or page_html
        for r in results:
            key = str(r.get("url") or "").rstrip("/").lower()
            if not key or key in seen:
                continue
            if name == "www.baidu.com" and _is_baidu_self(str(r.get("url") or "")):
                continue        # 百度站内块（图片入口/纯跳转链接）不是第三方资料
            seen.add(key)
            r["engine"] = name
            merged.append(r)

    if not merged:
        raise RuntimeError("；".join(errors) or "搜索失败")

    imgs = _page_images(page_html, "https://www.bing.com")
    # 普通搜索页实测 0 张图（只有站点图标），所以「找图片」类问题再打一次
    # 图片搜索入口。失败不影响正文结果：宁可 images 为空，也不能让整次
    # 网页检索失败 —— 用户问的是资料，图只是附加信息。
    if not imgs and _WANTS_IMAGE.search(q):
        try:
            pic = await run_image_search(q, limit)
            imgs = list(pic.get("images") or [])
        except Exception as exc:                  # noqa: BLE001
            logger.warning("web_search 附带图片搜索失败 query=%s：%s", q, exc)
    scored = [_score_result(r, terms, site, q) for r in merged]
    # 高分在前：模型从上往下读，弱模型尤其需要「第一条就是最该用的」。
    # 排序键叠加来源等级（_rank_key），score 字段本身不变 —— 见 _rank_key 的注释。
    scored.sort(key=_rank_key, reverse=True)
    scored = scored[:limit]
    verdict = _judge(scored)
    _log_eval(q, site, terms, scored, verdict)
    payload = {"query": q, "engine": "+".join(used) or "unknown", "engines": used,
               "count": len(scored),
               "siteFilter": site,
               "terms": terms,
               "relevance": verdict,
               "results": scored,
               # images 恒为「可展示地址」：可能来自页面 murl，也可能来自图片搜索的
               # Bing 缩略图。results[*].image 字段仍保留既有语义，不回归。
               "images": imgs,
               "imageCount": len(imgs)}
    # 只缓存成功结果；异常不进缓存（否则一次反爬会毒化整个 TTL）。
    # irrelevant 也不缓存：那正是「这一轮没查到」，下一轮换 IP/过了冷却期该重打。
    if verdict.get("verdict") != "irrelevant":
        # 必须存**深拷贝**：out 只是 payload 的浅拷贝，results 列表是同一个对象 ——
        # 调用方（如缩短重查的返回路径）一改就会污染缓存。
        _cache_put(cache_key, copy.deepcopy(payload))
    out = copy.deepcopy(payload)
    out["cached"] = False
    return out


async def run_fetch(url: str, max_chars: int = 3000) -> dict:
    """抓网页正文纯文本（附正文里的图片地址）。"""
    u = (url or "").strip()
    _assert_public_url(u)  # SSRF：先校验，禁用跟随重定向（见下方 _get 调用）
    cap = _safe_int(max_chars, 3000, 300, 8000)
    started = time.monotonic()
    page = await _get(u, timeout=_get_timeout(10.0), follow_redirects=False)
    # ★ 图片必须在剥标签**之前**取：下面 _clean 会把 <img> 连地址一起抹掉，
    #   抹完再想捞就只剩正文里零散出现的裸链接了。
    imgs = _html_images(page, u) or _page_images(page, u)
    text = _SCRIPT_STYLE.sub(" ", page)
    text = re.sub(r"(?is)<head[^>]*>.*?</head>", " ", text)
    text = _clean(text)
    if not text:
        raise RuntimeError("页面没有可抽取的文本（可能需要登录或为纯前端渲染）")
    return {"url": u, "chars": min(len(text), cap), "text": text[:cap],
            "truncated": len(text) > cap,
            "images": imgs,
            "imageCount": len(imgs),
            "elapsedMs": int((time.monotonic() - started) * 1000)}


async def invoke(name: str, arguments: dict) -> tuple[bool, object, str | None]:
    """统一入口（供 ToolClient.invoke 调用）：(ok, data, error)，永不抛。"""
    args = arguments or {}
    try:
        if name == WEB_SEARCH_TOOL_NAME:
            data = await run_search(str(args.get("query") or ""), args.get("count") or 6,
                                    args.get("top_k"))
            return True, data, None
        if name == WEB_FETCH_TOOL_NAME:
            data = await run_fetch(str(args.get("url") or ""), args.get("max_chars") or 3000)
            return True, data, None
        if name == WEB_IMAGE_SEARCH_TOOL_NAME:
            data = await run_image_search(str(args.get("query") or ""), args.get("count") or 6)
            return True, data, None
        return False, None, f"未知的联网工具：{name}"
    except RuntimeError as exc:
        # 这类失败**必须**原样告诉模型：用户要知道「没联网成功」，而不是「网上没有」
        logger.warning("web tool %s failed: %s", name, exc)
        return False, None, f"联网检索失败：{exc}"
    except Exception as exc:                          # noqa: BLE001
        # L3：原始异常类型/消息只进日志，不外泄给用户（errors.py 同口径）
        logger.warning("web tool %s crashed: %s", name, exc)
        return False, None, "联网检索出现内部错误，请稍后重试"
