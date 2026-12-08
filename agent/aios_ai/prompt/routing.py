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
from typing import Any

from aios_ai.config import settings
from aios_ai.prompt.answer import FACT_PROFILE, FULL_PROFILE, PromptProfile
from aios_ai.tools.intent_filter import detect_mcp_intent

# 问到图片/影像/视频时不能裁掉「图片必须真的放出来」段 —— 裁了等于让用户看不到真实图片。
_IMAGE_RE = re.compile(r"图片|图像|照片|封面|看图|配图|影像|视频|播放|海报|截图", re.IGNORECASE)

# 个人数据/权限类即便误命中非遗词也不缓存，按提示词全量处理更稳妥。
_PERSONAL_RE = re.compile(r"我的|我们(部门|公司)?的?|额度|余额|待办|审批|权限|工资|考勤|打卡|通讯录|联系人", re.IGNORECASE)


def is_fact_question(req: Any) -> bool:
    """是否属于「自包含、确定性、无个人数据」的事实/统计问句（S1 与 S2 共用判据）。

    S2 答案缓存必须比 S1 更保守地复用这个判据：两处口径漂移会出现
    「提示词按事实档裁了、缓存却把个性化答案当公共答案存了」这类隐蔽事故。
    """
    # 会改变回答口径的会话级上下文全部排除，保证「事实档」只用于自包含问句。
    if getattr(req, "scope", None) or getattr(req, "expert", None):
        return False
    if getattr(req, "attachments", None) or getattr(req, "attachment_docs", None):
        return False
    if getattr(req, "history", None) or getattr(req, "available_forms", None):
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
