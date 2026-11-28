#!/usr/bin/env python3
"""验收 agent SSE 流超时加固（docs/101 附带修复）。

背景：Java 读 agent SSE 的 WebClient 默认 responseTimeout=30s，而 agent 单次 MCP
工具调用上限也是 30s（tools/client.py）。hub 慢一次，Java 就先超时下发
AGENT_STREAM_ERROR，界面表现为「思考已完成、正文生成中断」。

本脚本只做静态契约检查（不连服务），确保六处改动同时在位：属性默认值、
WebClient 连接器、yml 引用、compose 透传、错误日志可诊断、文档留痕。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))


def text(rel: str) -> str:
    p = ROOT / rel
    return p.read_text(encoding="utf-8") if p.exists() else ""


props = text("server/aios-chat/src/main/java/cn/aios/chat/config/AgentProperties.java")
cfg = text("server/aios-chat/src/main/java/cn/aios/chat/config/ChatConfig.java")
yml = text("server/aios-boot/src/main/resources/application.yml")
compose = text("deploy/docker-compose.yml")
run = text("server/aios-chat/src/main/java/cn/aios/chat/service/RunService.java")
doc = text("docs/101-生产502事故复盘与MySQL配置排查-2026-11-28.md")

check("A1 AgentProperties 声明 responseTimeoutSeconds 默认 300",
      "private long responseTimeoutSeconds = 300L" in props)
check("A2 ChatConfig 显式创建 ReactorClientHttpConnector",
      "new ReactorClientHttpConnector(httpClient)" in cfg)
check("A3 ChatConfig 使用 responseTimeout(Duration.ofSeconds(seconds))",
      "responseTimeout(Duration.ofSeconds(seconds))" in cfg)
check("A4 application.yml 引用 AIOS_AGENT_RESPONSE_TIMEOUT_SECONDS 默认 300",
      "response-timeout-seconds: ${AIOS_AGENT_RESPONSE_TIMEOUT_SECONDS:300}" in yml)
check("A5 compose server.environment 显式透传该变量（否则 .env 空转）",
      "AIOS_AGENT_RESPONSE_TIMEOUT_SECONDS: ${AIOS_AGENT_RESPONSE_TIMEOUT_SECONDS:-300}" in compose)
check("A6 AGENT_STREAM_ERROR 日志带异常类名（区分超时/重置/非2xx）",
      'error.getClass().getSimpleName()' in run and "agent run {} failed (type={})" in run)
check("A7 docs/101 记录实测真因（agent 容器未启动）与第二层 MODEL_STREAM_ERROR",
      "Failed to resolve 'agent'" in doc
      and "MODEL_STREAM_ERROR" in doc
      and "docker compose up -d agent" in doc)

up = text("agent/aios_ai/llm/upstream.py")
keytest = text("agent/tests/test_api_key_ascii.py")
check("A8 upstream 有 _assert_ascii_key 且两条请求路径都在重试循环外调用",
      "def _assert_ascii_key" in up
      and "MODEL_AUTH_FAILED" in up
      and up.count("_assert_ascii_key(api_key)") == 2)
check("A9 中文 Key 回归单测存在（含不泄露明文断言）",
      "超级密钥" in keytest and 'not in str(payload)' in keytest
      and "test_stream_path_rejects_before_any_http_call" in keytest)
check("A10 docs/101 记录 UnicodeEncodeError 真因与管理端 traceId 排查",
      "UnicodeEncodeError" in doc and "04bee2cc19b4496b" in doc
      and "d36b2a6b1c84e4" in doc)

svc = text("server/aios-admin/src/main/java/cn/aios/admin/service/ModelConfigService.java")
fallback_test = text("server/aios-admin/src/test/java/cn/aios/admin/service/ModelConfigDecryptFallbackTest.java")
check("A11 模型 Key 解密失败按行降级（不拖垮列表/推送）",
      "private String decryptOrNull(" in svc
      and "filter(java.util.Objects::nonNull)" in svc
      and "listViewsDegradesUndecryptableRow" in fallback_test
      and "pushSkipsUndecryptableRow" in fallback_test)
check("A12 docs/101 记录 AEADBadTagException 与密钥恢复命令",
      "AEADBadTagException" in doc and "AIOS_GITEE_TOKEN_ENC_KEY" in doc
      and ".oldenv" in doc)

failed = [r for r in results if not r[1]]
for name, ok, detail in results:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -- {detail}" if detail else ""))
print(f"\n{len(results) - len(failed)}/{len(results)} PASS")
sys.exit(1 if failed else 0)
