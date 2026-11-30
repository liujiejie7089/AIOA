"""模型调用韧性：多 Key 轮换、Key 冷却、连续失败熔断（docs/102）。

三条机制解决三类问题，**不要混为一谈**：

1. **Key 冷却**（`KeyRing`）：某把 Key 鉴权失败（401/403）后冷却一段时间，
   期间优先使用同一 provider 的备用 Key。
   —— 治「Key 填错 / 被封 / 被限权」。换 Key 就能恢复，与供应商健康无关。

2. **熔断**（`CircuitBreaker`）：同一 provider 连续 N 次**上游故障**后开路，
   冷却期内直接快速失败，不再打上游。
   —— 治「供应商整体挂了」。此时换 Key 也没用，重试只是让每个用户各等几十秒。

3. **降级**（`upstream._fallback_provider`）：主模型彻底失败后按配置切备用模型跑一次。
   —— 治「主力不可用但业务还得继续」。

为什么 Key 冷却与熔断必须分开计数
----------------------------------
若把「Key 填错」也计入 provider 熔断：一个用户把自己的坏 Key 绑到默认模型上，
连错 5 次就能让**所有租户**的默认模型进入熔断 —— 一个人配错，全员受影响。
反过来，供应商 5xx 与具体 Key 无关，按 Key 冷却则永远不触发，等于没有保护。

并发安全
--------
本模块只在 agent 的事件循环线程里被调用，但保留了 `threading.Lock`：
`/internal/v1/complete` 这类同步端点走线程池时也会进来，且将来可能多 worker。
锁内只做字典读写与时间比较，无 await，不会阻塞事件循环。
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable

logger = logging.getLogger("aios.agent.resilience")

# 默认值可用环境变量覆盖（不改代码即可调，运维现场不必重新打包）
DEFAULT_THRESHOLD = 5          # 连续失败多少次开路
DEFAULT_COOLDOWN = 30.0        # 开路后多久允许半开探测（秒）
DEFAULT_KEY_COOLDOWN = 300.0   # 鉴权失败的 Key 冷却多久（秒）

_AUTH_STATUS = frozenset({401, 403})


def _env_num(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return v if v > 0 else default


def fingerprint(key: str) -> str:
    """Key 的指纹（前 16 位 sha256）：日志与内存表里只出现它，不出现明文。

    直接把 Key 当字典 key 也能工作，但任何一次 `print(状态字典)` 就会把密钥
    打进日志；用指纹从源头消除这个风险。
    """
    return hashlib.sha256((key or "").encode("utf-8", "ignore")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Key 冷却表（进程级：跨 run 有效，否则每次 run 都会重新踩同一个坏 Key）
# ---------------------------------------------------------------------------
_KEY_LOCK = threading.Lock()
_KEY_COOLING: dict[str, float] = {}      # fingerprint -> 冷却截止（monotonic）


def _now() -> float:
    return time.monotonic()


def key_cooling(key: str, now: float | None = None) -> bool:
    """该 Key 是否在冷却期内。"""
    fp = fingerprint(key)
    with _KEY_LOCK:
        until = _KEY_COOLING.get(fp)
        if until is None:
            return False
        if (now or _now()) >= until:
            _KEY_COOLING.pop(fp, None)   # 到期即清，避免表无限增长
            return False
        return True


def mark_key_bad(key: str, reason: str = "auth", now: float | None = None) -> None:
    """标记 Key 鉴权失败：冷却期内不再优先使用它。"""
    fp = fingerprint(key)
    cooldown = _env_num("AIOS_MODEL_KEY_COOLDOWN_SECONDS", DEFAULT_KEY_COOLDOWN)
    with _KEY_LOCK:
        _KEY_COOLING[fp] = (now or _now()) + cooldown
    logger.warning("模型 Key %s 鉴权失败（%s）⇒ 冷却 %.0fs，期间优先使用备用 Key",
                   fp, reason, cooldown)


def mark_key_good(key: str) -> None:
    """鉴权通过：清除该 Key 的冷却（可能是误判，例如整段时间上游鉴权服务抖动）。"""
    with _KEY_LOCK:
        _KEY_COOLING.pop(fingerprint(key), None)


def reset_keys() -> None:
    """清空冷却表（测试与运维「一键复位」用）。"""
    with _KEY_LOCK:
        _KEY_COOLING.clear()


def cooling_count(now: float | None = None) -> int:
    """当前处于冷却的 Key 数量（不含明文，仅用于观测）。"""
    stamp = now or _now()
    with _KEY_LOCK:
        expired = [fp for fp, until in _KEY_COOLING.items() if until <= stamp]
        for fp in expired:
            _KEY_COOLING.pop(fp, None)
        return len(_KEY_COOLING)


class KeyRing:
    """一次调用可用的 Key 序列：剔除冷却中的，保持原始优先级。

    候选来源由上游决定（见 `upstream._key_candidates`）：运行期凭证 > 环境变量 >
    `<API_KEY_ENV>_BACKUP` 里的备用 Key（逗号分隔）。
    """

    def __init__(self, keys: Iterable[str], now: float | None = None):
        seen: set[str] = set()
        self._keys: list[str] = []
        self._cooling: list[str] = []
        for raw in keys:
            k = (raw or "").strip()
            if not k or k in seen:
                continue
            seen.add(k)
            (self._cooling if key_cooling(k, now) else self._keys).append(k)

    @property
    def keys(self) -> list[str]:
        """可用 Key（原始顺序）。"""
        return list(self._keys)

    @property
    def cooling(self) -> list[str]:
        """因冷却被跳过的 Key（仅用于日志说明，不含明文）。"""
        return list(self._cooling)

    def __bool__(self) -> bool:
        return bool(self._keys)

    def __len__(self) -> int:
        return len(self._keys)


# ---------------------------------------------------------------------------
# 熔断器
# ---------------------------------------------------------------------------
class CircuitBreaker:
    """按 provider 名计数的连续失败熔断器（closed → open → half-open）。

    * `allow()`：closed 恒放行；open 且未到冷却时间 → 拒绝；冷却结束 → 半开，
      只放**一个**探测请求，其余仍拒绝（避免恢复瞬间被并发打垮）。
    * `record_failure()`：连续失败累加到阈值即开路。
    * `record_success()`：任何一次成功都把计数与开路状态清零。

    只有**上游故障**（5xx/超时/限流）应调用 `record_failure`；鉴权失败走 Key 冷却。
    """

    def __init__(self, clock: Callable[[], float] | None = None):
        self._lock = threading.Lock()
        self._clock = clock or time.monotonic
        self._failures: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}
        self._probing: set[str] = set()

    # ---- 可调参数：每次读取环境变量，便于运行期改（无需重建对象） ----
    @property
    def threshold(self) -> int:
        return int(_env_num("AIOS_MODEL_BREAKER_THRESHOLD", DEFAULT_THRESHOLD))

    @property
    def cooldown(self) -> float:
        return _env_num("AIOS_MODEL_BREAKER_COOLDOWN_SECONDS", DEFAULT_COOLDOWN)

    def allow(self, name: str) -> tuple[bool, str]:
        """(是否放行, 拒绝原因)。拒绝原因只用于日志与错误文案，不含内部细节。"""
        name = (name or "").lower()
        with self._lock:
            opened = self._opened_at.get(name)
            if opened is None:
                return True, ""
            remaining = self.cooldown - (self._clock() - opened)
            if remaining > 0:
                return False, f"熔断中（剩余 {remaining:.0f}s）"
            if name in self._probing:
                return False, "熔断半开：已有探测在途"
            self._probing.add(name)
            logger.info("模型 %s 熔断冷却结束，放行一个探测请求", name)
            return True, ""

    def record_success(self, name: str) -> None:
        name = (name or "").lower()
        with self._lock:
            was = self._failures.pop(name, 0)
            reopened = self._opened_at.pop(name, None) is not None
            self._probing.discard(name)
        if reopened or was:
            logger.info("模型 %s 恢复正常（此前连续失败 %d 次）", name, was)

    def end_probe(self, name: str) -> None:
        """结束一次半开探测，只清理「探测在途」标记（H3）。

        与 record_success/record_failure 的区别：**不增减 failures、不开合熔断器**。
        鉴权失败 / 全 Key 冷却 / 降级这些出口不该算成 provider 故障，但必须释放
        `_probing` —— 否则冷却结束放行的那一次探测无论怎么收口，后续请求都会被
        「已有探测在途」永久拒绝（2026-11-30 审查 H3）。调用幂等。
        """
        with self._lock:
            self._probing.discard((name or "").lower())

    def record_failure(self, name: str) -> None:
        name = (name or "").lower()
        with self._lock:
            self._probing.discard(name)
            n = self._failures.get(name, 0) + 1
            self._failures[name] = n
            if n >= self.threshold and name not in self._opened_at:
                self._opened_at[name] = self._clock()
                tripped = True
            else:
                tripped = False
        if tripped:
            logger.error("模型 %s 连续失败 %d 次 ⇒ 熔断 %.0fs，期间直接快速失败",
                         name, n, self.cooldown)

    def state(self, name: str) -> str:
        """closed / open / half-open —— 供 /health 与排障脚本观测。"""
        name = (name or "").lower()
        with self._lock:
            opened = self._opened_at.get(name)
            if opened is None:
                return "closed"
            if self._clock() - opened < self.cooldown:
                return "open"
            return "half-open"

    def failures(self, name: str) -> int:
        with self._lock:
            return self._failures.get((name or "").lower(), 0)

    def snapshot(self) -> dict[str, dict[str, object]]:
        """全量状态（运维观测；不含任何 Key）。"""
        with self._lock:
            names = set(self._failures) | set(self._opened_at)
        return {n: {"state": self.state(n), "failures": self.failures(n)} for n in sorted(names)}

    def reset(self, name: str | None = None) -> None:
        with self._lock:
            if name is None:
                self._failures.clear()
                self._opened_at.clear()
                self._probing.clear()
            else:
                n = name.lower()
                self._failures.pop(n, None)
                self._opened_at.pop(n, None)
                self._probing.discard(n)


#: 进程级单例：熔断状态必须跨 run 共享，否则每个 run 各自从 0 计数，永远不触发。
BREAKER = CircuitBreaker()


def auth_status(status: int) -> bool:
    """该状态码是否属于「鉴权类」（不重试、换 Key）。"""
    return int(status) in _AUTH_STATUS
