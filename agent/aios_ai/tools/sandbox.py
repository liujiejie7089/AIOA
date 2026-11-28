"""受限 Python 沙箱（方案 P3 / C4）：数据分析师专家执行用户/模型生成的数据处理脚本。

安全边界（决策点 3 · 适度）：
  - 白名单 import：仅开放 pandas / numpy / json / math / statistics / datetime / re，
    拒绝 os / sys / subprocess / socket / requests / builtins.open 等（禁止文件、网络、进程）；
  - 禁内置危险函数：open / eval / exec / __import__ / compile / globals / locals 等；
  - 子进程隔离 + 超时 + 内存限制（不污染主进程）；
  - 注入 db 数据源：脚本内可直接用 `df = DATA["<table>"]` 取到后端预取的租户业务数据。

输出：{ok, data(表格/标量), error, duration_ms}。
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass

logger = logging.getLogger("aios.agent.sandbox")

# 白名单 import（模块名）
ALLOWED_IMPORTS = {
    "pandas", "numpy", "json", "math", "statistics", "datetime", "re",
}

# 明确禁止的模块名
BLOCKED_MODULES = {"os", "sys", "subprocess", "socket", "shutil", "pathlib",
                   "requests", "urllib", "http", "ftplib", "pickle", "importlib",
                   "ctypes", "multiprocessing", "threading", "builtins"}

# 禁止的调用名 / 属性名（避免用 __builtins__ 绕过）。
# 同时覆盖「作为函数名调用」与「作为对象属性访问」两种形态：
# 原仅 Name 形调用（如 eval(...)）被拦，属性形（如 pandas.read_pickle /
# os.popen / obj.__subclasses__）漏拦，存在 RCE 越权缺口，这里一并补齐。
BLOCKED_NAMES = {"open", "eval", "exec", "compile", "__import__", "globals", "locals",
                 "vars", "setattr", "delattr", "input", "memoryview",
                 "breakpoint", "exit", "quit", "help",
                 # 反射原语：obj.__class__ 被拦后，getattr(obj, "__class__") 曾可绕过（C1）。
                 # 必须连调用名一起禁，光靠拦 ast.Attribute 挡不住字符串参数形态。
                 "getattr", "hasattr",
                 # 补齐：对象方法 / 属性形态的危险名
                 "read_pickle", "to_pickle", "pickle", "popen", "system", "spawn",
                 "importlib", "os", "sys", "subprocess", "socket", "ctypes",
                 # ★ C5（2026-11-28）：pandas / numpy 自己的读盘入口。
                 #   原来只堵了内置 open 与 pickle，于是 `pandas.read_csv("/proc/self/environ")`
                 #   一行就把进程环境变量（DB 口令、AIOS_JWT_SECRET、上游 key）读成表格返回。
                 #   pandas≈10 个 read_* + numpy 的 fromfile/load/memmap 就够逃逸，故整族封掉。
                 "read_csv", "read_table", "read_fwf", "read_clipboard", "read_excel",
                 "read_json", "read_html", "read_xml", "read_hdf", "read_parquet",
                 "read_feather", "read_orc", "read_sas", "read_spss", "read_stata",
                 "read_sql", "read_sql_query", "read_sql_table", "read_gbq",
                 "ExcelFile", "HDFStore",
                 "fromfile", "load", "loadtxt", "genfromtxt", "memmap", "fromregex",
                 # 写盘同样封掉（RLIMIT_FSIZE=0 是第二道，这里先给出可读的报错）
                 "to_csv", "to_excel", "to_json", "to_hdf", "to_parquet", "to_feather",
                 "to_orc", "to_stata", "to_sql", "to_clipboard", "save", "savez",
                 "savez_compressed", "savetxt", "tofile"}

# 明确禁止的 dunder 属性（防 __subclasses__ / __globals__ / __builtins__ 等 RCE 链）。
# 不按「所有 dunder」一刀切，以免误伤合法脚本里的 __init__ / __len__ 等；
# 仅封锁已知可用于逃逸沙箱的敏感 dunder。
BLOCKED_DUNDERS = {
    "__globals__", "__subclasses__", "__builtins__", "__bases__", "__mro__",
    "__class__", "__code__", "__closure__", "__func__", "__self__",
    "__dict__", "__getattribute__", "__reduce__", "__reduce_ex__",
    "__subclasshook__", "__wrapped__", "__base__", "__basicsize__",
}

# 允许的 AST 节点类型（保守白名单）
ALLOWED_NODES = {
    "Module", "Expr", "Assign", "AnnAssign", "AugAssign", "Name", "Constant", "Load",
    "Store", "BinOp", "UnaryOp", "BoolOp", "Compare", "If", "IfExp", "For", "While",
    "Break", "Continue", "Pass", "Return", "Call", "Attribute", "Subscript", "List",
    "Tuple", "Dict", "Set", "Slice", "ListComp", "DictComp", "SetComp", "GeneratorExp",
    "comprehension", "JoinedStr", "FormattedValue", "keyword", "arguments",
    "Lambda", "Starred", "NamedExpr", "Add", "Sub", "Mult", "Div", "Mod", "Pow",
    "FloorDiv", "MatMult", "LShift", "RShift", "BitOr", "BitXor", "BitAnd", "And", "Or",
    "Not", "UAdd", "USub", "Invert", "Eq", "NotEq", "Lt", "LtE", "Gt", "GtE", "Is", "IsNot",
    "In", "NotIn",
    # import 已在前面单独校验模块白名单，此处放行节点类型
    "Import", "ImportFrom", "alias",
}


@dataclass
class SandboxResult:
    ok: bool
    data: object = None
    error: str | None = None
    duration_ms: int = 0


def _validate_ast(source: str) -> str | None:
    """AST 白名单校验：发现危险结构返回错误描述，安全返回 None。"""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return f"脚本语法错误：{e.msg}（第 {e.lineno} 行）"

    for node in ast.walk(tree):
        # 字符串常量形态的 dunder 绕过：getattr((), "__class__") / n="__globals__"。
        # 写在属性上的 dunder 由 ast.Attribute 拦，但作为字符串参数时它只是 Constant，
        # 必须按内容扫描，否则 BLOCKED_DUNDERS 对反射调用完全失效（C1）。
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for dunder in BLOCKED_DUNDERS:
                if dunder in node.value:
                    return f"禁止字符串中出现危险属性名：{dunder}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name.split(".")[0]
                if name in BLOCKED_MODULES:
                    return f"禁止导入模块：{name}"
                if name not in ALLOWED_IMPORTS:
                    return f"仅允许导入：{', '.join(sorted(ALLOWED_IMPORTS))}（收到 {name}）"
        elif isinstance(node, ast.ImportFrom):
            name = (node.module or "").split(".")[0]
            if name in BLOCKED_MODULES:
                return f"禁止导入模块：{name}"
            if name not in ALLOWED_IMPORTS:
                return f"仅允许导入：{', '.join(sorted(ALLOWED_IMPORTS))}（收到 {name}）"
        if isinstance(node, ast.Attribute):
            attr = node.attr
            if attr in BLOCKED_DUNDERS:
                return f"禁止访问危险属性：{attr}"
            if attr in BLOCKED_NAMES:
                return f"禁止访问危险属性：{attr}"
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in BLOCKED_NAMES:
                return f"禁止调用函数：{func.id}"
            if isinstance(func, ast.Attribute) and func.attr in BLOCKED_NAMES:
                return f"禁止调用函数：{func.attr}"
        if type(node).__name__ not in ALLOWED_NODES:
            return f"不允许的语法结构：{type(node).__name__}"

    return None


# 注入子进程的序列化辅助函数源码（把 pandas/numpy 结果转 JSON 结构）
_SERIALIZE_FN = (
    "def _sbx_serialize(obj):\n"
    "    if obj is None:\n"
    "        return None\n"
    "    if hasattr(obj, 'to_dict'):\n"
    "        try:\n"
    "            d = obj.to_dict(orient='records') if hasattr(obj, 'columns') else obj.to_dict()\n"
    "            return json.loads(json.dumps(d, default=str, ensure_ascii=False))\n"
    "        except Exception:\n"
    "            pass\n"
    "    if hasattr(obj, 'tolist'):\n"
    "        try:\n"
    "            return json.loads(json.dumps(obj.tolist(), default=str, ensure_ascii=False))\n"
    "        except Exception:\n"
    "            pass\n"
    "    if isinstance(obj, (str, int, float, bool, list, dict)):\n"
    "        return obj\n"
    "    return str(obj)\n"
)


#: 环境变量里「绝对不能进沙箱子进程」的名字特征（C5）。
#: 用**特征匹配**而不是白名单：Windows 上 python 少了 SYSTEMROOT/APPDATA/TEMP 之类
#: 结构性变量会从 0.8s 变成 4.5s（实测），白名单太窄会把正常脚本拖到超时。
_SENSITIVE_ENV = re.compile(
    r"(SECRET|TOKEN|PASSWORD|PASSWD|APIKEY|API_KEY|_KEY$|CREDENTIAL|MYSQL|MARIADB|"
    r"DATABASE|DB_URL|DB_HOST|DB_USER|DB_PASS|REDIS|MILVUS|SPRING_|AIOS_|"
    r"OPENAI|DASHSCOPE|ARK_|DOUBAO|HUNYUAN|QWEN|ZHIPU|MOONSHOT|GITEE|GITEA|AUTH)",
    re.IGNORECASE)


def _minimal_env() -> dict:
    """子进程环境变量（C5）：保留结构性变量，剥掉一切像密钥/连接串的项。

    <p>原来的实现是「显式白名单 7 个键」：安全，但把 ``SYSTEMROOT`` / ``APPDATA``
    这类 Windows 结构性变量也剥掉了，实测 ``import pandas`` 从 0.8s 变成 4.5s ——
    直接撞上 5s 超时，正常脚本被误判成「跑飞」。改成**特征黑名单**：名字里带
    SECRET/TOKEN/PASSWORD/KEY/MYSQL/REDIS/SPRING_/AIOS_ 等一律不带过去。</p>
    """
    env = {k: v for k, v in os.environ.items() if not _SENSITIVE_ENV.search(k)}
    # 双保险：无论特征怎么写漏，这几个平台密钥一律显式剔除
    for name in ("AIOS_JWT_SECRET", "AIOS_SERVICE_JWT_SECRET", "AIOS_GITEE_TOKEN_ENC_KEY",
                 "AIOS_GITEA_TOKEN_ENC_KEY", "AIOS_MODEL_KEY_ENC_KEY"):
        env.pop(name, None)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    return env


def _limit_resources(timeout: float):
    """返回 preexec_fn：给子进程钉死内存/CPU/写盘上限（H9）。仅 POSIX 可用。"""

    def _apply():
        try:
            import resource

            mem = 1024 * 1024 * 1024  # 1 GiB：pandas 自身约 200MB，留够一次正常分析
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            cpu = max(1, int(timeout) + 1)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
            # 不允许写任何文件（含 tofile / to_csv 残留）——写盘已由 BLOCKED_NAMES 先拦，
            # 这里是万一绕过去的兜底：超出即 SIGXFSZ。
            resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        except Exception:  # noqa: BLE001 - 限制失败不能阻断脚本执行，超时仍兜底
            pass

    return _apply


def _brief_error(stderr: str) -> str:
    """把子进程 stderr 压成「异常类型：最后一行的消息」，不外泄主机路径/版本（L3）。"""
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    if not lines:
        return "脚本执行出错"
    last = lines[-1]
    kind = "脚本执行出错"
    for ln in reversed(lines):
        if ln.startswith(("Traceback", "  File ")):
            continue
        if ":" in ln:
            kind = ln.split(":", 1)[0].strip() or kind
            last = ln.split(":", 1)[1].strip() or last
            break
    # 去掉可能出现的绝对路径（/home/xxx、C:\xxx），保留可读信息
    last = re.sub(r"([A-Za-z]:\\[^\s'\"]+|/(?:[^\s'\"]+/)+)", "<path>", last)
    return f"{kind}：{last[:200]}"


def run_script(source: str, data: dict, timeout: float = 5.0) -> SandboxResult:
    """在子进程里执行白名单脚本，data 注入为 DATA 全局变量。

    通过 subprocess 隔离：脚本跑飞不拖垮主进程；超时由外层终止。
    """
    start = time.monotonic()
    err = _validate_ast(source)
    if err:
        return SandboxResult(ok=False, error=err)
    data_json = json.dumps(data, default=str, ensure_ascii=False)
    # ★ 2026-11-01 加固：data 走 **stdin**，不再拼进源码。
    #   旧写法是 `DATA = json.loads(r'''<data>''')` + `data.replace("'", "\\'")`。
    #   实测（不是推测）该转义方案的真实后果：
    #     · data 里只要**有一个撇号**（"don't" / `it's` / 英文邮件正文常见），
    #       json 里的 `'` 被改成 `\'`，而外层是 **raw 字符串** ⇒ 字面量里留下 `\'`
    #       ⇒ `json.loads` 报 `Invalid \escape`，**整个数据脚本工具直接失败**。
    #       （反斜杠不受影响：json 里本来就是 `\\`，是合法转义 —— 这点也实测过。）
    #   注：三引号本身也被转义掉了，所以**没有**构成逃逸——但「靠字符串转义把数据塞进代码」
    #   这个方案本身就是脆的，任何一处转义规则对不上就是一个必炸的输入。
    #   改成 stdin 后源码里只剩常量，转义层彻底消失（顺带也免掉了 injection 这类风险）。
    wrapper = (
        "import json, sys\n"
        "DATA = json.loads(sys.stdin.read() or '{}')\n"
        + _SERIALIZE_FN
        + "__RESULT__ = None\n"
        + source + "\n"
        "print('__SANDBOX_RESULT__' + json.dumps(_sbx_serialize(__RESULT__), default=str, ensure_ascii=False))\n"
    )

    try:
        proc = subprocess.run(
            [sys.executable, "-c", wrapper],
            # encoding 必须显式给 UTF-8：不写就用 locale（Windows 是 cp936），
            # 中文数据在开发机上直接 UnicodeDecodeError，而容器里（UTF-8）又完全正常
            # —— 典型的「本地炸、线上好」反过来那一种。
            input=data_json, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            # ★ C5（2026-11-28）：不传 env 时子进程**继承父进程全部环境变量**，
            #   里面有 AIOS_JWT_SECRET / AIOS_SERVICE_JWT_SECRET / DB 口令 / 上游模型 key。
            #   配合「pandas.read_csv 能读 /proc/self/environ」就是一条
            #   沙箱 → 伪造任意租户管理员 token 的完整链路。这里只给最小集合。
            env=_minimal_env(),
            # ★ H9（2026-11-28）：docstring 一直写着「内存限制」，实际只有 timeout。
            #   timeout 拦不住「瞬间吃光内存」。POSIX 下用 rlimit；Windows 无 preexec_fn，
            #   由上层超时兜底（见 _limit_resources 的注释）。
            preexec_fn=_limit_resources(timeout) if os.name == "posix" else None,
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(ok=False, error=f"脚本执行超时（>{timeout}s）",
                             duration_ms=int((time.monotonic() - start) * 1000))
    duration_ms = int((time.monotonic() - start) * 1000)

    if proc.returncode != 0:
        # ★ L3：stderr 原文含主机路径、Python/库版本、被读文件的绝对路径。
        #   旧实现把它前 500 字直接回给模型（进而可能出现在回答里）。
        #   现在只回「异常类型 + 最后一行」，完整内容进日志。
        err_msg = (proc.stderr or proc.stdout or "").strip()
        logger.warning("sandbox child failed rc=%s stderr=%s", proc.returncode, err_msg[:2000])
        return SandboxResult(ok=False, error=_brief_error(err_msg), duration_ms=duration_ms)

    out = proc.stdout or ""
    marker = "__SANDBOX_RESULT__"
    if marker in out:
        payload = out.split(marker, 1)[1].strip()
        try:
            return SandboxResult(ok=True, data=json.loads(payload), duration_ms=duration_ms)
        except json.JSONDecodeError:
            return SandboxResult(ok=True, data=payload, duration_ms=duration_ms)
    return SandboxResult(ok=True, data=out.strip(), duration_ms=duration_ms)
