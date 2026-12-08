#!/usr/bin/env bash
# ============================================================
# AIOS 一键启动全部应用（在仓库根目录执行: bash start-all.sh）
# 幂等：按端口探测，已在运行的服务自动跳过；日志写入 logs/
# ============================================================
set -u
cd "$(dirname "$0")"
mkdir -p logs

# 本机运行时（隔离 venv 与 JDK，按需调整）
PY="C:/Users/刘尖尖/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
JAVA="C:/Users/刘尖尖/.jdks/ms-21.0.8/bin/java"
JAR="server/aios-boot/target/aios-boot-0.1.0-SNAPSHOT.jar"

# ---- 单端口静态目录：必须**显式**传给后端 ----
# application.yml 的默认值是**容器内**路径 ${AIOS_WEB_H5_DIR:/app/h5} / ${AIOS_WEB_WEB_DIR:/app/web}，
# 本机没有这两个 env ⇒ 在 Windows 上落到 `C:\app\h5`、`C:\app\web`（不存在）
# ⇒ `/aios/h5/`、`/aios/web/` **全部 404**，而 `/api/v1/**` 照常可用。
# 症状极易被误判成「前端产物没部署」，故此处显式传参并把缺失目录在启动前就喊出来。
ROOT="$(pwd)"
# ★ git bash 的 `pwd` 是 `/c/Users/...` 形式，Windows 上的 Java **认不出**这种路径
#   （会当成当前盘的 `\c\Users\...`）⇒ 交给 JVM 的每个路径都必须过 cygpath -m
#   转成正斜杠的 Windows 形式（`C:/Users/...`）。漏转 = 目录「不存在」⇒ 依旧 404。
winpath() { cygpath -m "$1" 2>/dev/null || echo "$1"; }
H5_DIR="${AIOS_WEB_H5_DIR:-$(winpath "$ROOT/user-client")}"
if [ -n "${AIOS_WEB_WEB_DIR:-}" ]; then
  WEB_DIR="$AIOS_WEB_WEB_DIR"
else
  # 与既有约定一致：管理端产物组装在 %TEMP%\aios-webroot（随系统清理会消失，故下面做存在性检查）
  # 注意 %LOCALAPPDATA% **不含** Temp 这一层，别拿它直接拼。
  if [ -n "${TEMP:-}" ]; then
    TMPROOT="$TEMP"
  elif [ -n "${LOCALAPPDATA:-}" ]; then
    TMPROOT="$LOCALAPPDATA\\Temp"
  else
    TMPROOT="$ROOT"
  fi
  WEB_DIR="$(winpath "$TMPROOT")/aios-webroot"
fi

static_precheck() {
  if [ ! -f "$H5_DIR/index.html" ]; then
    echo "[warn] 用户端 H5 目录缺 index.html：$H5_DIR ⇒ /aios/h5/ 将返回 404"
  fi
  if [ ! -f "$WEB_DIR/index.html" ]; then
    echo "[warn] 管理端目录缺 index.html：$WEB_DIR ⇒ /aios/web/ 将返回 404"
    echo "       从 web/apps/*/dist 重新组装："
    echo "       cp web/apps/shell/dist/index.html \"$WEB_DIR/index.html\" && cp -r web/apps/shell/dist/assets/. \"$WEB_DIR/assets/\""
  fi
}

port_up() { netstat -ano | grep -E ":$1[[:space:]]" | grep -q LISTENING; }

# ---- Gitee 接线：默认生产（授权跳转真的去 gitee.com）----
# 端到端回归需要把服务端接口与授权域指向本地桩 :8090，必须显式 opt-in，
# 否则「为什么没跳到真实 Gitee」就会变成一个查不出来的谜。
if [ "${AIOS_GITEE_E2E:-0}" = "1" ]; then
  # shellcheck disable=SC1091
  . scripts/gitee-e2e-env.sh
  echo "[gitee] 端到端回归接线已启用：服务端接口与授权跳转均指向本地桩 :8090"
  echo "        （用户不会到达真实 Gitee，绑定结果页会显式标注）"
else
  echo "[gitee] 使用生产默认：授权跳转 = https://gitee.com"
  echo "        如需本地桩接线（跑 Gitee 套件）请用：AIOS_GITEE_E2E=1 bash start-all.sh"
fi

# ---- Java 后端 :8080 ----
if port_up 8080; then
  echo "[skip] backend :8080 already running"
else
  if [ ! -f "$JAR" ]; then
    echo "[warn] $JAR 不存在，先执行: cd server && bash mvnw -DskipTests package"
  else
    static_precheck
    echo "[start] backend :8080 (logs/boot.log)"
    echo "        h5-dir =$H5_DIR"
    echo "        web-dir=$WEB_DIR"
    # ⚠️ 必须显式给 --server.port，并清掉 SERVER__PORT：
    #   Spring 的宽松绑定把环境变量 `SERVER__PORT`（双下划线→点）认成 `server.port`。
    #   从 WorkBuddy/IDE 的终端里启动时该变量常被注入成某个临时端口（实测 61302），
    #   而那个端口已被宿主进程占用 ⇒ 后端启动直接失败，报的却是与 8080 毫无关系的
    #   「Port 61302 was already in use」，极容易误判成「8080 被占」。
    unset SERVER__PORT
    "$JAVA" -Dspring.flyway.validate-on-migrate=false -jar "$JAR" \
      --server.port=8080 \
      --aios.web.h5-dir="$H5_DIR" \
      --aios.web.web-dir="$WEB_DIR" > logs/boot.log 2>&1 &
  fi
fi

# ---- Python Agent :8000 ----
# MCP 网关开关：agent 侧 mcp_hub_enabled 默认 False（agent/aios_ai/config.py），
# 不显式打开 ⇒ 永不发 /api/v1/mcp/manifest、永不注入 mcp__* 工具（HTTP 层一切正常，
# 只是模型手里没有邮箱/企微工具）。本脚本会起 :8099 的 hub，所以默认开。
export AIOS_MCP_HUB="${AIOS_MCP_HUB:-true}"
# 问题级答案缓存（S2）：只对「自包含非遗事实问句」生效，租户/模型/数据源版本/连接器开关
# 都进缓存键；10 分钟 TTL 避免口径更新后长期返回旧答案。显式 env 可覆盖或置 0 关闭。
export AIOS_ANSWER_CACHE_TTL="${AIOS_ANSWER_CACHE_TTL:-600}"
# --http 必须显式钉成 httptools：它决定「后端的 h2c 升级请求体会不会丢」——
# 跑 httptools（= uvicorn[standard]，与 deploy/Dockerfile.agent 的生产镜像一致）时会丢，
# 跑 h11 时会被 h11 悄悄兜住。auto 会让这个差异随 venv 是否装了 httptools 而漂移，
# 于是「本地过、生产不过 / 本地掩盖了缺陷」都会发生。宁可启动即报错，也不要静默换实现。
#
# ★ 解释器必须用 agent/.venv，**不能**用上面的通用 PY：
#   ASR（语音识别）依赖 faster-whisper（agent/pyproject.toml 的必装依赖），它只装在 agent/.venv 里。
#   用 PY（envs/default）起 agent 时语音接口会直接 503「未安装 faster-whisper」，
#   现象是「电脑端语音也用不了」——本机曾长期如此。agent/.venv 同时装有 httptools，
#   故下面的 --http httptools 依旧成立（两个包都已实测确认存在）。
#   缺了不静默退化：启动前明确喊出来，避免「以为语音能用」。
ASR_PY="$ROOT/agent/.venv/Scripts/python.exe"
if [ ! -f "$ASR_PY" ]; then
  echo "[warn] 找不到 $ASR_PY ⇒ 本地语音识别（ASR）将不可用（改回通用 PY 启动 agent）。"
  echo "       重建：python -m venv agent/.venv && agent/.venv/Scripts/python.exe -m pip install -e agent"
  ASR_PY="$PY"
elif ! "$ASR_PY" -c "import faster_whisper" >/dev/null 2>&1; then
  echo "[warn] $ASR_PY 里没有 faster-whisper ⇒ 本地语音识别（ASR）将不可用。"
  echo "       修复：\"$ASR_PY\" -m pip install faster-whisper"
fi
if port_up 8000; then
  echo "[skip] agent :8000 already running"
else
  echo "[start] agent :8000 (logs/agent.log, --http httptools)"
  ( cd agent && "$ASR_PY" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --http httptools ) > logs/agent.log 2>&1 &
fi

# ---- mcp-hub :8099（MCP 网关，无状态，不落盘）----
# 四川非遗（scfy）只读连接器默认直连官网域名（免登录只读接口）；
# 本机 16060 的数据库会间歇性断连，仅排障时显式设置本变量覆盖。
export AIOS_SCFY_BASE_URL="${AIOS_SCFY_BASE_URL:-https://szbhpt.tsichuan.com/scfy}"
# 按租户接入准入校验（docs/92 阶段 4）：hub 每次 tools/call 前回调 Java
# /api/v1/mcp/access/scfy/check 判租户是否接入。默认 1（开启）；设 0 可回滚到
# 平台级统一接入，无需改代码或 DB。纯 hub 进程内验证脚本会自行设 0。
export AIOS_SCFY_ACCESS_CHECK="${AIOS_SCFY_ACCESS_CHECK:-1}"
# hub → Java 的回调地址（生产 compose 里是 http://server:8080，见 docker-compose.yml）。
export AIOS_SERVER_BASE_URL="${AIOS_SERVER_BASE_URL:-http://127.0.0.1:8080}"
# 用 agent/.venv 的解释器（已装 mcp==1.30.0）。可用 AIOS_SERVER_BASE_URL 指定 Java 地址（默认 :8080）。
# 注意：不改脚本里既有的其它启动逻辑。
# 连接器共享底座（mcp-hub/mcp_hub/wecom/：加密/身份/SQLite，见 docs/64）本地开发态：
#   WECOM_MOCK=1           开 Mock 身份（不调用 Java /auth/me，合成 tenant/user）+ mock 密钥
#   WECOM_CONNECTOR_KEY    本地开发固定密钥；**生产部署必须更换**（openssl rand -base64 32），
#                          且 WECOM_MOCK=0（缺密钥会 fail fast，见 wecom/crypto.py）
# 注：旧的 wechat_work（自建应用 OAuth）与 wecom_group（群机器人）已物理删除，见 docs/64 §9.7。
# ★ 默认 1（虚拟企业，演示用）；真机联调改成可覆盖：`WECOM_MOCK=0 bash start-all.sh`
#   写死 1 的后果：每次真机联调都要回来改脚本，且容易误判「配了凭据却没生效」。
export WECOM_MOCK="${WECOM_MOCK:-1}"
export WECOM_CONNECTOR_KEY="gq1+vvFpy3g49RyV4KqB5SQtyzOTbNUzu7eRVe7mjvs="
# 服务间令牌密钥：hub 用它把「某用户已授权」回写 Java /internal/v1/connectors/**（docs/63 §9.2）。
# 必须与 Java aios.service-jwt.secret 一致（默认值见 DevSecretPlaceholders.SERVICE_JWT）。
# **生产必须换**：openssl rand -base64 32，两端同步改；未设置时 hub 会跳过状态同步并告警
#（后果是 manifest 闸门看不到连接，AI 拿不到企微工具）。
export AIOS_SERVICE_JWT_SECRET="${AIOS_SERVICE_JWT_SECRET:-aios-dev-service-jwt-secret-please-change}"

# ---- 企业微信 CLI 连接器（扫码绑定，一人一账号；见 docs/64）----
# hub 通过官方 `wecom-cli` 子进程访问企微，凭据按用户隔离在
#   <AIOS_WECOM_CLI_ROOT>/<tenantId>/<userId>/personal/credentials.enc
# 默认 root = <仓库>/data/wecom-cli，一般不用改。
#
# ★ AIOS_WECOM_CLI_SHARED_PROFILE 是**开发/演示专用兜底**：当某用户还没扫过码时，
#   复用这份已授权的目录。没有它，单机开发机上「一人一账号」根本没法验（一台机器上
#   只有一个人能扫一次码，第二个账号永远是未绑定）。
#   代价很明确：多个 AIOS 用户会读到同一个人的企微数据 —— 所以只在 WECOM_MOCK=1 时给默认值，
#   真机/生产（WECOM_MOCK=0）必须是空，否则等于把所有账号的企微数据串给一个人。
if [ "${WECOM_MOCK}" = "1" ] && [ -z "${AIOS_WECOM_CLI_SHARED_PROFILE:-}" ]; then
  _wbshare="C:/Users/刘尖尖/.workbuddy/connectors/850c2d93-bc0f-4c01-aa27-268f566a6535/wecom-cli/personal"
  if [ -f "$_wbshare/credentials.enc" ]; then
    export AIOS_WECOM_CLI_SHARED_PROFILE="$_wbshare"
    echo "[warn] 企微 CLI 连接器启用共享授权目录兜底（仅演示）：$_wbshare"
    echo "       要验证「一人一账号」真实隔离，清空该变量后在「连接器」里各自扫码"
  fi
  unset _wbshare
fi

if port_up 8099; then
  echo "[skip] mcp-hub :8099 already running"
else
  echo "[start] mcp-hub :8099 (logs/mcp-hub.log)"
  ( cd mcp-hub && "$ASR_PY" run.py ) > logs/mcp-hub.log 2>&1 &
fi

# ---- 用户端 H5 :5181（读 user-client/.env）----
if port_up 5181; then
  echo "[skip] user-client :5181 already running"
else
  echo "[start] user-client :5181 (logs/user-client.log)"
  ( cd user-client && "$PY" serve.py ) > logs/user-client.log 2>&1 &
fi

# ---- 管理端三应用 :5173/5174/5175（各自读 .env）----
if port_up 5173; then
  echo "[skip] web apps already running"
else
  echo "[start] web apps shell/ticket/dispatch (logs/web-dev.log)"
  ( cd web && pnpm -r --parallel dev ) > logs/web-dev.log 2>&1 &
fi

echo ""
echo "AIOS 全部应用（等 10~20s 后端就绪）："
echo "  用户端 H5     http://127.0.0.1:5181   账号 zhangsan/User@123 或 admin/Admin@123"
echo "  管理端 shell  http://localhost:5173   账号 admin/Admin@123"
echo "  工单应用      http://localhost:5174"
echo "  调度应用      http://localhost:5175"
echo "  Java 后端     http://localhost:8080   健康: /actuator/health"
echo "  Agent 服务    http://localhost:8000   健康: /health"
