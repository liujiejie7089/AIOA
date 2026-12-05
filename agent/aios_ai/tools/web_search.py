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

import html as _html
import ipaddress
import json
import logging
import re
import socket
import time
from urllib.parse import quote_plus, urljoin, urlparse

import httpx

logger = logging.getLogger("aios.agent.web_search")

WEB_SEARCH_TOOL_NAME = "web_search"
WEB_FETCH_TOOL_NAME = "web_fetch"
WEB_IMAGE_SEARCH_TOOL_NAME = "web_image_search"
WEB_TOOL_NAMES = (WEB_SEARCH_TOOL_NAME, WEB_FETCH_TOOL_NAME, WEB_IMAGE_SEARCH_TOOL_NAME)

# 浏览器 UA：Bing 对默认 httpx UA 会返回一个没有结果块的精简页（实测 2026-10-30）
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_HEADERS = {
    "User-Agent": _UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
}

_HOSTS = ("https://www.bing.com/search", "https://cn.bing.com/search")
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
            "顶层 relevance 给出本次检索的整体判定（verdict=good/weak/irrelevant）与 advice，"
            "**必须**据此决定是直接作答、改写检索词重查，还是如实说明检索不足。"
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


async def _get(url: str, timeout: float, *, follow_redirects: bool = True) -> str:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=follow_redirects,
                                 trust_env=False, headers=_HEADERS) as client:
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
    "the", "and", "for", "of", "in", "on", "to", "a", "an", "is", "are", "what", "how",
})
# 权威站点后缀（政府 / 教育 / 科研 / 官方组织）。命中只加小额分，不单独定性。
_AUTHORITY_SUFFIXES = (
    "gov.cn", "edu.cn", "ac.cn", "org.cn", "mil.cn", "gov", "edu",
    "who.int", "oecd.org", "ilo.org", "unesco.org",
)
_MAX_TERMS = 12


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
            if len(chunk) == 2 and chunk not in _STOP_TERMS:
                out.append(chunk)
            continue
        for i in range(len(chunk) - 1):
            term = chunk[i:i + 2]
            if term not in _STOP_TERMS:
                out.append(term)
    for w in _WORD_RE.findall(q):
        w = w.lower()
        if len(w) >= 2 and not w.isdigit() and w not in _STOP_TERMS:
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


def _score_result(result: dict, terms: list[str], site: str) -> dict:
    """给单条结果补 score / authority / matchedTerms / siteMatch（不改动原有字段）。"""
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
    if site and not site_match:
        score *= 0.5          # 明确限定了站点却没命中：大幅降权，但不直接丢弃
    out = dict(result)
    out["score"] = round(min(1.0, score), 3)
    out["authority"] = authority
    out["siteMatch"] = site_match
    out["matchedTerms"] = matched[:8]
    return out


def _judge(scored: list[dict]) -> dict:
    """整体判定：good / weak / irrelevant + 给模型的一句话建议。"""
    if not scored:
        return {"verdict": "irrelevant", "max": 0.0, "avg": 0.0, "goodCount": 0,
                "authorityCount": 0,
                "advice": "本轮没有可用结果：必须改写检索词重查，或如实说明未检索到公开资料。"}
    scores = [float(r.get("score") or 0.0) for r in scored]
    mx = max(scores)
    avg = sum(scores) / len(scores)
    good = sum(1 for s in scores if s >= 0.45)
    auth = sum(1 for r in scored if r.get("authority"))
    if mx >= 0.45:
        verdict = "good"
        advice = ("已有切题结果：优先采用 score 高且 authority=true 的条目作答，"
                  "并按数据源名称标注来源；细节不足时对高分行调用 web_fetch。")
    elif mx >= 0.2:
        verdict = "weak"
        advice = ("相关性偏低：改写检索词（核心主题词 + 权威定向词，必要时加 site: 限定）"
                  "再查一轮，最多重试 2 轮；仍不足则按证据不足作答并说明局限。")
    else:
        verdict = "irrelevant"
        advice = ("本轮结果与问题基本无关：不得据此作答，也不得判定「网上没有」——"
                  "必须改写检索词重查（去掉噪声词、换核心主题词、加 site: 权威站点）。")
    return {"verdict": verdict, "max": round(mx, 3), "avg": round(avg, 3),
            "goodCount": good, "authorityCount": auth, "advice": advice}


def _log_eval(query: str, site: str, terms: list[str], scored: list[dict], verdict: dict) -> None:
    """评估日志（用户要求分开打印）：检索词 / 每条打分 / 分支判定理由。"""
    logger.info("[search-eval] 检索词=%s site=%s 词项=%s", query, site or "-", terms)
    for i, r in enumerate(scored, 1):
        logger.info("[search-eval] #%d score=%s authority=%s siteMatch=%s host=%s title=%s",
                    i, r.get("score"), r.get("authority"), r.get("siteMatch"),
                    _host_of(str(r.get("url") or "")) or "-", str(r.get("title") or "")[:60])
    logger.info("[search-eval] 判定=%s max=%s avg=%s good=%s authority=%s 理由=%s",
                verdict.get("verdict"), verdict.get("max"), verdict.get("avg"),
                verdict.get("goodCount"), verdict.get("authorityCount"), verdict.get("advice"))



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
            page = await _get(url, timeout=10.0)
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


async def run_search(query: str, count: int = 6, top_k: int | None = None) -> dict:
    """联网搜索。返回 {...} 或抛 RuntimeError（由 invoke 包装成 ok=False）。

    ``top_k``（2026-12-05）：候选条数上限，1-20。与 ``count`` 并存时取较大者 ——
    兼容既有调用方（只传 count）与新链路（要更多候选再按 score 取舍）。
    """
    q = (query or "").strip()
    if not q:
        raise RuntimeError("搜索词为空")
    limit = _safe_int(count, 6, 1, 10)
    if top_k is not None:
        limit = max(limit, _safe_int(top_k, 8, 1, 20))
    data = await _search_once(q, limit)
    # —— 跑题时的确定性兜底（2026-12-05 真机实测）——
    # 实测 Bing 对多词中文查询会退化成「只按第一个词检索」：「新职业 报告」返回的是
    # 「新」的词典释义，「2026年 就业政策」返回节假日安排。这类结果**不是**「网上没有」，
    # 而是查询形态问题 —— 让模型自己改写要再花一整轮（还可能改错），这里在工具内
    # 先做一次**缩短重查**：取最长的中文词组（最具体的名词短语）单独检索，site: 保留。
    # 只重试一次，且只在 verdict=irrelevant 时触发（弱/好结果不浪费请求）。
    if (data.get("relevance") or {}).get("verdict") == "irrelevant":
        for short in _shorten_queries(q):
            try:
                retry = await _search_once(short, limit)
            except RuntimeError as exc:
                logger.info("[search-eval] 缩短重查失败 query=%s：%s", short, exc)
                continue
            better = float((retry.get("relevance") or {}).get("max") or 0) > \
                float((data.get("relevance") or {}).get("max") or 0)
            logger.info("[search-eval] 缩短重查 %s→%s better=%s verdict=%s",
                        q, short, better, (retry.get("relevance") or {}).get("verdict"))
            if better:
                retry["rewrittenFrom"] = q
                return retry
            # 候选用尽前若已不是「跑题」，就停手，别为提分继续打请求
            if (retry.get("relevance") or {}).get("verdict") != "irrelevant":
                break
    return data


def _shorten_queries(query: str) -> list[str]:
    """跑题时的确定性重查候选（最多 2 个），site: 限定保留。

    实测依据（2026-12-05 真机）：
      · 「2026年 就业政策 补贴」→ 取最长词组「就业政策」⇒ 命中；
      · 「介绍未来5年潜力大的3个新职业」是**无空格长句**，最长词组是「年潜力大的」（噪声），
        而中文核心名词通常落在**句末**（「个新职业」→ 新职业）⇒ 补一个句末候选。
    两个候选按顺序试，一旦不再是「跑题」就停 —— 请求量有界（首查 + 最多 2 次）。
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
    if longest != plain_stripped:
        cands.append(longest)
    # 句末核心词：只在有多个词组时才截（单个词组截尾只会把词切坏）
    if len(chunks) >= 2:
        cands.append(chunks[-1][-3:])
    out: list[str] = []
    for c in cands:
        if len(c) < 2:
            continue
        s = (c + suffix).strip()
        if s != query.strip() and s not in out:
            out.append(s)
    return out[:2]


def _shorten_query(query: str) -> str:
    """第一个重查候选（保留给单测与旧调用点）。"""
    cands = _shorten_queries(query)
    return cands[0] if cands else ""


async def _search_once(q: str, limit: int) -> dict:
    """打一次搜索（含双 host 兜底），返回带打分与判定的结果字典；全失败抛 RuntimeError。"""
    _plain, site = _split_site(q)
    terms = _query_terms(q)
    last = ""
    for host in _HOSTS:
        url = (f"{host}?q={quote_plus(q)}&count={limit}"
               f"&setlang=zh-CN&mkt=zh-CN&form=QBLH")
        try:
            page = await _get(url, timeout=8.0)
        except Exception as exc:                      # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
            continue
        results = _parse_bing(page, limit)
        if results:
            imgs = _page_images(page, "https://www.bing.com")
            # 普通搜索页实测 0 张图（只有站点图标），所以「找图片」类问题再打一次
            # 图片搜索入口。失败不影响正文结果：宁可 images 为空，也不能让整次
            # 网页检索失败 —— 用户问的是资料，图只是附加信息。
            if not imgs and _WANTS_IMAGE.search(q):
                try:
                    pic = await run_image_search(q, limit)
                    imgs = list(pic.get("images") or [])
                except Exception as exc:              # noqa: BLE001
                    logger.warning("web_search 附带图片搜索失败 query=%s：%s", q, exc)
            scored = [_score_result(r, terms, site) for r in results]
            # 高分在前：模型从上往下读，弱模型尤其需要「第一条就是最该用的」。
            scored.sort(key=lambda r: float(r.get("score") or 0.0), reverse=True)
            verdict = _judge(scored)
            _log_eval(q, site, terms, scored, verdict)
            return {"query": q, "engine": urlparse(host).netloc, "count": len(scored),
                    "siteFilter": site,
                    "terms": terms,
                    "relevance": verdict,
                    "results": scored,
                    # images 恒为「可展示地址」：可能来自页面 murl，也可能来自图片搜索的
                    # Bing 缩略图。results[*].image 字段仍保留既有语义，不回归。
                    "images": imgs,
                    "imageCount": len(imgs)}
        last = "结果页里没有可解析的条目（可能被反爬拦截）"
    raise RuntimeError(last or "搜索失败")


async def run_fetch(url: str, max_chars: int = 3000) -> dict:
    """抓网页正文纯文本（附正文里的图片地址）。"""
    u = (url or "").strip()
    _assert_public_url(u)  # SSRF：先校验，禁用跟随重定向（见下方 _get 调用）
    cap = _safe_int(max_chars, 3000, 300, 8000)
    started = time.monotonic()
    page = await _get(u, timeout=10.0, follow_redirects=False)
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
