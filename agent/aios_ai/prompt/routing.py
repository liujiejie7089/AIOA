# -*- coding: utf-8 -*-
"""S1（docs/113）提示词分层路由：只在确定性事实/统计问句上启用 FACT_PROFILE。

设计纪律：
  1. **默认 auto 但判据极窄**：仅「单一非遗域 + 无附件/无历史/无专家职责 + 不涉图片/个人数据」
     时裁掉图片与补充建议长段；任何拿不准的场景一律回落 FULL_PROFILE（逐字等价旧行为）。
  2. 环境变量 ``AIOS_PROMPT_PROFILE`` 可强制 off/full/fact：
     - off/full：全量，排障时用；
     - fact：强制事实档（仅用于受控评测，生产不建议）；
     - auto（默认）：按下列规则判定。
  3. 这里只选 profile，不改写任何规则文字；安全底线由 PromptProfile 自身保证。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from aios_ai.config import settings
from aios_ai.prompt.answer import FACT_PROFILE, FULL_PROFILE, PromptProfile
from aios_ai.tools.intent_filter import detect_mcp_intent

# 问到图片/影像/视频时不能裁掉「图片必须真的放出来」段 —— 裁了等于让用户看不到真实图片。
_IMAGE_RE = re.compile(r"图片|图像|照片|封面|看图|配图|影像|视频|播放|海报|截图", re.IGNORECASE)

# 个人数据/权限类即便误命中非遗词也不缓存，按提示词全量处理更稳妥。
_PERSONAL_RE = re.compile(r"我的|我们(部门|公司)?的?|额度|余额|待办|审批|权限|工资|考勤|打卡|通讯录|联系人", re.IGNORECASE)


def is_fact_question(req: Any, *, ignore_forms: bool = False) -> bool:
    """是否属于「自包含、确定性、无个人数据」的事实/统计问句（S1 与 S2 共用判据）。

    S2 答案缓存必须比 S1 更保守地复用这个判据：两处口径漂移会出现
    「提示词按事实档裁了、缓存却把个性化答案当公共答案存了」这类隐蔽事故。
    """
    # 会改变回答口径的会话级上下文全部排除，保证「事实档」只用于自包含问句。
    if getattr(req, "scope", None) or getattr(req, "expert", None):
        return False
    if getattr(req, "attachments", None) or getattr(req, "attachment_docs", None):
        return False
    if getattr(req, "history", None):
        return False
    # 答案缓存（S2）传 ignore_forms=True：Java 对每个 run 都下发 available_forms，
    # 若因此排除，缓存永远不命中；表单清单已单独进缓存键，不会串答案。
    if not ignore_forms and getattr(req, "available_forms", None):
        return False
    if getattr(req, "form_hint", None) or getattr(req, "handoff", None):
        return False

    text = str(getattr(req, "text", "") or "")
    if not text or len(text) > 500:
        return False
    if _IMAGE_RE.search(text) or _PERSONAL_RE.search(text):
        return False
    # detect_mcp_intent 对跨源汇总返回空集；多域命中也不等于 {"scfy"}，均保持全量。
    return detect_mcp_intent(text) == {"scfy"}


def choose_profile(req: Any, mode: str | None = None) -> PromptProfile:
    """按请求特征选择回答提示词 profile。纯函数（配置读取除外），便于单测。"""
    chosen = (mode if mode is not None else settings.prompt_profile).strip().lower()
    if chosen in ("off", "full", ""):
        return FULL_PROFILE
    if chosen == "fact":
        return FACT_PROFILE
    if chosen != "auto":
        return FULL_PROFILE
    return FACT_PROFILE if is_fact_question(req) else FULL_PROFILE


# —— 系统提示按需注入（2026-12-08）——
# 与 S1（回答段裁剪）不同，这里裁的是 builder.py 里常驻的超长规则段。
# 纪律：**默认全量**，只在能确定性判出「这段必然用不上」时裁；判不准不裁，一律回落 FULL。
# 非遗段自带「连接器不可用→联网兜底」纪律，所以 scfy 单一域问句可以安全裁掉长联网段。
@dataclass(frozen=True)
class SystemPromptProfile:
    name: str
    drop_web: bool = False
    drop_heritage: bool = False
    drop_data: bool = False


FULL_SYSTEM = SystemPromptProfile("full")
LEAN_SCFY = SystemPromptProfile("lean_scfy", drop_web=True)
LEAN_LOCAL = SystemPromptProfile("lean_local", drop_web=True, drop_heritage=True, drop_data=True)

# 整句命中才裁：寒暄、算术、时间询问、用户明说不用联网。
_LOCAL_ONLY_RE = re.compile(
    r"^(?:你好|您好|hi|hello|hey|谢谢|多谢|再见|拜拜|你是谁|你能做什么|你会什么|"
    r"\d+(?:\s*[+\-*/×÷]\s*\d+)+(?:\s*等于几)?|算一下|计算一下|几点了|今天几号|今天日期)"
    r"\s*[。！？!?~～]*$",
    re.IGNORECASE,
)
# 用户明确要外部世界信息 ⇒ 保留长联网段（宁可多留，不可漏留）。
#
# 判据只收「外部世界信号」，**不收最泛的通用动词**（2026-12-08 修正）：
# 早先把「查一下 / 介绍」也算线索，结果最常见的一类非遗问句（「帮我查一下成都的
# 非遗工坊」）被判成要联网 ⇒ 永远回落 FULL，档位形同虚设。这两个词在非遗库里
# 同样成立（数据本身就能答）；而「对比 / 比较 / 排名 / 推荐」保留为线索 ——
# 「对比四川非遗和云南非遗」这类跨库比较确实只能靠联网（scfy 只有四川）。
_WEB_CUE_RE = re.compile(
    r"网上|网络|联网|搜索|搜一下|最新|新闻|政策|行情|价格|榜单|排名|"
    r"推荐|对比|比较|厂商|产品|公司|平台|市场|报告|官网|网址|链接|"
    r"图片|配图|视频|发布会|标准|法规|通知|公示|哪几家",
    re.IGNORECASE,
)


def choose_system_profile(req: Any) -> SystemPromptProfile:
    """选择系统提示档位；只做**删段**，任何拿不准都回落 FULL_SYSTEM。"""
    text = str(getattr(req, "text", "") or "").strip()
    if not text or len(text) > 500:
        return FULL_SYSTEM
    if _LOCAL_ONLY_RE.match(text) or "不用联网" in text or "不要联网" in text:
        return LEAN_LOCAL
    if detect_mcp_intent(text) == {"scfy"} and not _WEB_CUE_RE.search(text):
        return LEAN_SCFY
    return FULL_SYSTEM
