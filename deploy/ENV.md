# AIOS 环境变量配置说明（本地开发 / 生产）

配套文件：

| 文件 | 环境 | 用途 | 入库 |
|---|---|---|---|
| `deploy/.env.development` | 本地开发（单机） | 本机跑全栈，全部 `127.0.0.1`，无 TLS | ✅ 只含占位值 |
| `deploy/.env.production` | 生产 | docker compose / K8s 部署，真实域名 + TLS | ✅ 只含 `CHANGE_ME__` 占位 |
| `.env`（仓库根，gitignore） | 两者皆可 | 放**真实值**的覆盖文件 | ❌ |
| `deploy/.env.example` | — | 早期单文件模板，**已被上面两份取代**（保留仅为兼容旧脚本） | ✅ |

两份文件**键集合与键序完全一致**（各 78 项，`diff` 为空），可直接逐行对照：

```bash
diff <(grep -oE '^[A-Z_]+=' deploy/.env.development) \
     <(grep -oE '^[A-Z_]+=' deploy/.env.production)   # 无输出 = 结构一致
```

## 1. 使用方式

```bash
# ---- 本地开发 ----
cd <repo 根>
set -a && . deploy/.env.development && set +a
bash start-all.sh

# ---- 生产 ----
docker compose --env-file deploy/.env.production -f deploy/docker-compose.yml up -d
# K8s：★敏感 项灌 Secret，其余灌 ConfigMap

# ---- 用真实值覆盖（推荐，模板保持干净）----
cp deploy/.env.development .env      # 在 .env 里填真实密钥；.env 已被 gitignore
```

`start-all.sh` 的 Gitee 端到端回归是**显式 opt-in**，与上面两份文件无关：
`AIOS_GITEE_E2E=1 bash start-all.sh`（内部 source `scripts/gitee-e2e-env.sh`，把服务端接口与用户授权域一并指向桩 `:8090`）。

## 2. 占位约定（两文件共用）

| 写法 | 含义 |
|---|---|
| `CHANGE_ME__xxx` | **必须替换**的敏感值（密钥/密码/凭据）。生产模板里全部敏感项都是这个形态 |
| `DEV_ONLY__xxx` | 仅限本地、**绝不可进生产**的值 |
| `<xxx>` | 按实际环境填写的非敏感值 |
| 留空 | 该能力未启用，代码走内置默认 |

密钥生成：`openssl rand -base64 48`。

## 3. 变量对照表

> 「敏感」列 ★ = 必须替换/保密；— = 非敏感可入库。

### 3.0 运行档位

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| `SPRING_PROFILES_ACTIVE` | Spring profile | `dev` | `prod` | — |
| `AIOS_KB_STORE` | 知识库存储实现 | `mysql` | **`milvus`**（复用外部 Milvus；不可达则后端启动失败） | — |
| `AIOS_REPO_PROVIDER` | 代码托管方，决定读 Gitee 段还是 Gitea 段 | `gitee` | `gitee` | — |

### 3.1 数据库 MySQL 8

> **★ 本部署的 MySQL 在外部主机 `10.0.0.5:13049`（端口非默认），不由 compose 托管** ⇒
> **只改 `.env` 的 §1 那几行**。「生效」列标 ❌ 的键改了不会影响容器里跑的后端。
> ⚠️ 该机口令**以 `$` 结尾** ⇒ 写进 `.env` 时**必须单引号**（`$` 是 compose 插值符）。

| 变量 | 用途 | 本地开发 | 生产（外部实例） | 敏感 | 生效 |
|---|---|---|---|---|---|
| `MYSQL_HOST` / `_PORT` / `_DB` | compose **拼 JDBC 串**用 | `127.0.0.1` / `3306` / `aios` | `10.0.0.5` / **`13049`** / `aios` | — | ✅ |
| `MYSQL_USER` / `MYSQL_PASSWORD` | compose 拼 JDBC 串用的凭据 | `root` / 空 | `aios` / `CHANGE_ME__`（非 root） | ★ | ✅ |
| `SPRING_DATASOURCE_URL` / `_USERNAME` / `_PASSWORD` | 后端 JDBC 串与账号 | `jdbc:mysql://127.0.0.1:3306/aios?…` | 被上面的 `MYSQL_*` **现拼覆盖** | — | ❌ 仅不经 compose 直跑 jar 时有效 |
| `MYSQL_ROOT_PASSWORD` / `MYSQL_DATABASE` | 仅 compose 自建 mysql 时用 | `DEV_ONLY__` / `aios` | 本 compose 不读（无 mysql 服务）⇒ 留空 | ★ | ❌ |

### 3.2 Redis

> 同 MySQL：Redis 在外部主机 `10.0.0.7:6379`，**只改 `.env` 的 §2**。本次 Redis **有口令**（含 `!`，建议单引号）。

| 变量 | 用途 | 本地开发 | 生产（外部实例） | 敏感 | 生效 |
|---|---|---|---|---|---|
| `REDIS_HOST` / `REDIS_PORT` | compose 拼后端 Redis 连接用 | `127.0.0.1` / `6379` | `10.0.0.7` / `6379` | — | ✅ |
| `SPRING_REDIS_PASSWORD` | 密码（无 `requirepass` 才留空） | 空 | `CHANGE_ME__`（**本次必填**） | ★ | ✅ |
| `SPRING_REDIS_DATABASE` | 库号 | `0` | `0` | — | ✅ |
| `SPRING_REDIS_HOST` / `_PORT` | `application.yml` 显式读的两个键 | `127.0.0.1` / `6379` | 由 `REDIS_*` 现拼 | — | ❌（被覆盖） |

### 3.3 鉴权密钥 ★

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| `AIOS_JWT_SECRET` / `JWT_SECRET` | 用户令牌签名（`AIOS_*` 给后端，无前缀给 compose） | `DEV_ONLY__` | `CHANGE_ME__openssl-rand-base64-48` | ★ |
| `AIOS_SERVICE_JWT_SECRET` / `SERVICE_JWT_SECRET` | 后端↔agent 服务间令牌 | `DEV_ONLY__` | 同上，**与 JWT 不同值** | ★ |

> ⚠️ 带 `AIOS_` 前缀与不带前缀的**必须同值**，否则后端签发的令牌 agent 验不过（表现为 401）。
> ⚠️ 轮换即让所有已签发令牌立刻失效（全员重新登录）。

### 3.4 服务地址与运行参数

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| `AIOS_AGENT_BASE_URL` | 后端 → agent | `http://127.0.0.1:8000` | `http://agent:8000` | — |
| `AIOS_SERVER_BASE_URL` | agent → 后端 | `http://127.0.0.1:8080` | `http://server:8080` | — |
| `AIOS_AGENT_HOST_PORT` | agent 发布到宿主的端口（仅绑 `127.0.0.1`） | `8000` | `8000`；宿主 8000 被占用时改（如 `18000`） | — |
| `PUBLIC_BASE_URL` | 对外入口（OAuth 回跳以此为准） | `http://localhost:8080` | `http://10.0.0.3:8080`（单端口，见 §3.10） | — |
| `HOST` / `PORT` | agent 监听 | `0.0.0.0` / `8000` | 同 | — |
| `LOG_LEVEL` | 日志级别 | `INFO` | `INFO` | — |
| `AGENT_STREAM` / `AGENT_PARALLEL_TOOLS` | 流式 / 并行工具 | `true` | `true` | — |
| `AGENT_MAX_CONCURRENCY` | agent 并发上限 | `4` | `8`（按容器规格） | — |
| `AIOS_DEEP_DEADLINE_SECONDS` | 深度思考软截止（秒）；到点停止生成并用快模型兜底，避免 120s 硬护栏报错 | `60` | `60`（想更快可设 `45`） | — |
| `AIOS_DEEP_MAX_TOKENS` | 深度模式单轮生成上限 | `0`=不限 | `0`；**嫌慢就设 `2500~3500`** | 2026-12-10 新增 |
| `AIOS_DEEP_MAX_TOOL_ROUNDS` | 深度模式工具轮上限 | `0`=沿用 4 轮 | `0`；**嫌慢就设 `2~3`** | 2026-12-10 新增 |
| `AIOS_DEEP_REASONING_EFFORT` | 深度模式推理档位 | **`low`** | `low`；要回滚到不压档位就显式设空 | 2026-12-10 新增，**默认改 low** |
| `AIOS_DEEP_FINAL_FAST` | 深度模式两段式：决策轮用推理模型，工具结果已齐的轮次换同厂非推理模型写答案 | **`true`** | `true`；设 `0` 回滚到全程推理模型 | 2026-12-10 新增 |

> **深度模式为什么慢**（2026-12-10 实测，`scripts/_profile_answer_latency.py`）：
> 工坊分布一题 **77.5s 里 69.8s 是最终轮思考**（7338 字思维链），内容是把工具结果
> 逐行重抄一遍再重新加总 —— 那是机械劳动，不是推理；而且手算会出错（同一份数据
> 快速模式答 34、深度模式答 33）。prepare 0.19s、MCP 握手 30~50ms、上游 20~400ms
> 都不是瓶颈。
>
> 两个默认已开的提速项：
> 1. **`AIOS_DEEP_REASONING_EFFORT=low`** —— DeepSeek 官方支持 `low/high/max` 且**默认
>    high**（[官方文档](https://api-docs.deepseek.com/guides/thinking_mode)）。实测思维链
>    7338 → 4512 字，最终轮 69.8s → 48s。
>    ⚠️ 旧实现要求「模型配置里先声明 `reasoning_effort` 字段」才下发，而 Java 下发的
>    providers 里没有该字段 ⇒ **旋钮恒空转**；已改为「显式配了就下发 + 按 base_url 收窄
>    防不认该字段的网关 400」。
> 2. **`AIOS_DEEP_FINAL_FAST=true`（两段式）** —— 决策轮（决定查什么、怎么查）保留推理
>    模型；工具结果已齐的轮次换同厂非推理模型写答案。hub 侧已对合计、代表项目做确定性
>    纠偏，模型只需照抄。用户自带凭据（`model_credential`）时**不换模型**。
>
> 还嫌慢可再叠：`AIOS_DEEP_MAX_TOOL_ROUNDS=2` + `AIOS_DEEP_MAX_TOKENS=3000`
> + `AIOS_DEEP_DEADLINE_SECONDS=45`（**改完 `docker compose up -d agent` 即生效，不用重建镜像**）。
| `PG_DSN` | agent 直连库（当前未用） | 空 | 空 | ★ |

### 3.5 模型

模型网关的注册表键 `KEY` ∈ `echo | minimax | deepseek | dashscope | vllm | ollama`，
另加管理端「模型管理」手动新增的模型（键 = 其 `providerKey`）。
凭据一律走 **`{KEY}_API_KEY` 环境变量**或管理端填写（管理端填写的落库时加密，见 `AIOS_MODEL_KEY_ENC_KEY`）；
**任何 Key 都不写入 `.env.production` 模板**（该文件会被提交）。

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| `MODEL_DEFAULT` | 默认模型。**必须与管理端「模型管理」里的默认项一致**，且**它的 Key 必须已配**（不配会静默降级成「回声」） | 与本机实际用的供应商同名（如 `deepseek`） | 与生产实际用的供应商同名 | — |
| `MINIMAX_API_KEY` | MiniMax Key | 填真实值（`agent/.env`） | `CHANGE_ME__`（**只填进 `.env`**） | ★ |
| `DEEPSEEK_API_KEY` | DeepSeek Key | 空 | `CHANGE_ME__` | ★ |
| `DASHSCOPE_API_KEY` | 通义千问 Key | 空 | `CHANGE_ME__` | ★ |
| `VLLM_BASE_URL` | 本地 vLLM（OpenAI 兼容基址） | `http://127.0.0.1:8000/v1` | `http://vllm:8000/v1` | — |
| `VLLM_API_KEY` | vLLM 鉴权；无鉴权也要给非空占位 | `vllm` | `vllm` | ★ |
| `OLLAMA_BASE_URL` | 本地 Ollama，**必须带 `/v1`** | `http://127.0.0.1:11434/v1` | `http://ollama:11434/v1` | — |
| `OLLAMA_API_KEY` | 同上，非空占位 | `ollama` | `ollama` | ★ |
| `AIOS_MODEL_KEY_ENC_KEY` | 管理端填写的 API Key 的落库加密密钥 | 可留空（回退内置，仅开发） | `CHANGE_ME__`（openssl rand -base64 48） | ★ |

> ⚠️ 历史文档里的 `LOCAL_VLLM_BASE_URL` / `LOCAL_MODEL_NAME` **不是**代码读取的变量（agent 只认
> `{KEY}_BASE_URL` / `{KEY}_MODEL`），照抄会导致配置不生效。
> `AIOS_MODEL_KEY_ENC_KEY` 为空时回退 `AIOS_GITEE_TOKEN_ENC_KEY`，两者都空则用内置开发密钥并打印 WARN。

### 3.6 代码托管方（Gitee / Gitea）

**只填 `AIOS_REPO_PROVIDER` 指向的那一段**；另一段保持 `enabled=false` 且留空。两段结构对称。

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| `AIOS_{GITEE,GITEA}_ENABLED` | 该托管方总开关 | 仅 gitee=`true` | 仅实际用的=`true` | — |
| `…_BASE_URL` | 服务端 REST 基址 | `https://gitee.com/api/v5` | 同（Gitea **必须带 `/api/v1`**） | — |
| `…_WEB_URL` | 网页域 | `https://gitee.com` | 同 | — |
| `…_OAUTH_AUTHORIZE_URL` | **用户浏览器**授权页基址（与服务端域解耦） | `https://gitee.com` | 同 | — |
| `…_CLIENT_ID` / `…_CLIENT_SECRET` | OAuth 应用凭据 | 空 | `CHANGE_ME__` | ★ |
| `…_REDIRECT_URI` | 回调地址，须与登记页**逐字符一致** | `http://127.0.0.1:8080/…/bind/callback` | `https://mall.egoaicloud.com/aios/api/v1/gitee/bind/callback` | — |
| `…_SCOPE` | 授权范围 | Gitee 含 `projects hook` | 同 | — |
| `…_ORG` | 建仓所在组织 | 空＝用户名下 | `<gitee-org>` | — |
| `…_WEBHOOK_BASE_URL` | 反向回调基址 | **空**（本地不可达） | `https://mall.egoaicloud.com/aios` | — |
| `…_WEBHOOK_SECRET` | 回调签名密钥 | 空＝每仓库随机 | `CHANGE_ME__` | ★ |
| `…_TOKEN_ENC_KEY` | 授权令牌 AES-256 加密密钥 | `DEV_ONLY__` | `CHANGE_ME__` | ★ |
| `AIOS_GITEE_BIND_RETURN_URL` | 授权完成后前端回跳 | `http://localhost:5173/` | `https://mall.egoaicloud.com/aios/web/` | — |

> ★ **生产公网入口（2026-10-09 实测确认）**：域名 `mall.egoaicloud.com`（正确拼写 `egoai`，**不是** `egooai`）
> → A `219.151.186.24`；该机 443 证书 SAN 即此域名；openresty 把 `/aios/...` **原样转发**（不剥前缀）到
> `10.0.0.3:8080`。实测 `GET /aios/api/v1/pm/projects` → **401**（已到后端）、
> `GET /aios/api/v1/gitee/webhook/1` → **405**（webhook 路由存在、POST-only）
> ⇒ 回调 `{WEBHOOK_BASE_URL}/api/v1/gitee/webhook/{项目id}` 公网可达。
> 「10.0.0.3 能访问外网」只解决**出方向**（调 Gitee API 建仓/配钩子）；Webhook 是**入方向**，靠这个入口。
| `AIOS_GITEE_SYNC_ENABLED` / `_SYNC_CRON` | 定时校准开关/表达式 | `true` / `0 17 * * * *` | 同 | — |
| `AIOS_GITEA_REPO_NAME_SOURCE` | 仓库标识来源 `AUTO\|NAME\|PATH` | `AUTO` | `AUTO` | — |
| `AIOS_GITEA_INSECURE_SKIP_VERIFY` | 跳过 TLS 校验 | `false` | **必须 `false`** | — |
| `AIOS_GITEA_TRUST_STORE` / `_PASSWORD` / `_TYPE` | 自签证书信任库 | 空 / 空 / `PKCS12` | `<path>` / `CHANGE_ME__` / `PKCS12` | ★ |

> ⚠️ 切 `AIOS_REPO_PROVIDER` 后，**既有令牌解不开是预期行为**（两段各一个加密密钥），需重新授权绑定，不是 bug。

### 3.7 知识库 / 向量库

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| **`AIOS_KB_STORE`** | 存储实现 `mysql` \| `milvus`（**声明在 §0 档位区，勿重复声明**） | `mysql` | **`milvus`** | — |
| `AIOS_KB_EMBEDDING_PROVIDER` | 嵌入实现 `local`（256 维 n-gram 哈希，零依赖、**无需任何嵌入服务**但**无语义**）\| `http`（语义向量，需 Ollama/vLLM） | `local` | **`local`**（本次不部署 Ollama） | — |
| `AIOS_KB_REEMBED_ON_START` | 启动时全量重算切片向量（换 provider / 模型后跑一次，跑完改回 `false`） | `false` | `false` | — |
| `AIOS_KB_EMBEDDING_FORMAT` | 协议形态 `ollama`（`/api/embeddings` 或 `/api/embed`）\| `openai`（`/v1/embeddings`）**（仅 `provider=http` 时读取）** | `ollama` | `ollama` | — |
| `AIOS_KB_EMBEDDING_URL` | 嵌入服务地址（`provider=http` 时必填）**（仅 `provider=http` 时读取）** | 空 | `http://ollama:11434/api/embeddings` | — |
| `AIOS_KB_EMBEDDING_MODEL` | 模型名**（仅 `provider=http` 时读取）** | `bge-small-zh-v1.5` | `quentinz/bge-small-zh-v1.5`（512 维） | — |
| `AIOS_KB_EMBEDDING_DIMS` | 向量维度，**必须与 `AIOS_MILVUS_DIMS` 一致**（`local` 档不读本键：provider 固定 256 维） | `512` | **`256`** | — |
| `AIOS_KB_EMBEDDING_TIMEOUT_MS` | 嵌入请求超时（ms）**（仅 `provider=http` 时读取）** | `15000` | `15000` | — |
| `AIOS_KB_EMBEDDING_API_KEY` | 可选 Bearer 令牌（vLLM 网关常需） | 空 | 空 | ★ |
| `AIOS_MILVUS_URI` | Milvus gRPC 地址 | `http://127.0.0.1:19530` | **复用外部实例** `http://10.0.0.12:19530`（`milvus:19530` 只在 `--profile milvus` 自建栈时用，本部署**不开**该 profile） | — |
| `AIOS_MILVUS_TOKEN` | 鉴权令牌（未开鉴权时留空） | 空 | **空** —— 本环境 Milvus 无鉴权，填了会认证失败 | ★ |
| `AIOS_MILVUS_DATABASE` / `_COLLECTION` | 库名 / 集合名（**名字带版本+维度后缀**，换嵌入模型必须新建集合再回填） | `default` / `kb_chunk_v1` | `default` / **`kb_chunk_v1_256`**（配 `local` 的 256 维） | — |
| `AIOS_MILVUS_DIMS` | 集合维度（**创建后不可改**；与嵌入 provider 输出维度不符时后端**启动失败**，见下 §注 2） | `512` | **`256`** | — |
| `AIOS_MILVUS_METRIC` / `_INDEX` | 距离度量 `COSINE\|IP\|L2` / 索引 `HNSW\|AUTOINDEX\|FLAT` | `COSINE` / `HNSW` | 同 | — |
| `AIOS_MILVUS_HNSW_M` / `_HNSW_EF` | HNSW 建图/检索参数 | `16` / `200` | 同 | — |
| `AIOS_MILVUS_ENABLE_BM25` | 原生 BM25 混合检索（需 Milvus ≥ 2.5；建集合失败自动退回纯稠密并告警） | `true` | `true` | — |
| `AIOS_MILVUS_BACKFILL` | 启动时从 `kb_chunk` 全量回填（首次接入 / 重建索引，跑完改回 `false`） | `false` | `false` | — |
| `AIOS_MILVUS_TIMEOUT_MS` / `_BATCH` | 超时（ms）/ 回填与 upsert 的批量大小 | `10000` / `200` | 同 | — |
| `MILVUS_IMAGE_TAG` | **仅供 compose / k8s 拉镜像**（升 2.6.x 改这里，注意集合是否需重建） | `v2.5.3` | `v2.5.3` | — |

> **以上 22 个键后端已全部真实读取**（`KbProperties`，前缀 `aios.kb`），不再是预留项。
> ⚠️ `AIOS_KB_STORE=milvus` 时 **Milvus 必须在线**，否则后端**启动失败**（决策 D6 fail-fast，不静默降级为空结果）。
> 索引可从 MySQL `kb_chunk` 重建 ⇒ `etcd` / `milvus-minio` / `milvus` 三者数据卷都是**可丢的**；
> **回滚 = 把 `AIOS_KB_STORE` 改回 `mysql`**（无需改代码）。
> 首次切换前先 `AIOS_KB_REEMBED_ON_START=true` 补齐切片向量，再 `AIOS_MILVUS_BACKFILL=true` 回填（顺序不能反），
> 详见 `docs/32-向量库迁移Milvus实施计划.md`。
>
> **本次档位（2026-09-21）：`milvus` + `local` + 256 维 —— 不部署 Ollama 也能真正落进 Milvus。**
> `provider=local` 是**进程内**计算（256 维 char n-gram 哈希），不需要任何嵌入服务，
> 因此切片与向量都照常产出、Milvus 照常接收；代价是向量腿**无语义**，召回主要靠原生 BM25 腿。
> 两条必须知道的约束：
>
> 1. **维度必须三方对齐**：`local` 的输出维度**写死在代码里是 256**（不受 `AIOS_KB_EMBEDDING_DIMS` 影响），
>    所以 `AIOS_MILVUS_DIMS` 也必须是 `256`，且集合名要换成一个 256 维的**新集合**（`kb_chunk_v1_256`）。
> 2. **不存在「静默容忍」**：嵌入 provider 输出维度 ≠ `AIOS_MILVUS_DIMS` 时，后端**启动即失败**并给出该改成什么
>    （`MilvusConfig.assertDimsAgree`）。这是刻意加硬校验——配错时 Milvus 会**一条都不收**、
>    检索永远无命中，而接口全部返回成功，属于最难定位的一类故障。
> 3. 新集合是空的，**首次接入必须手动回填一次** `AIOS_MILVUS_BACKFILL=true`（判据见手册 §6 第 9 条）。

### 3.8 对象存储 MinIO（★★ **当前未被使用** —— 留空即可）

> **2026-09-21 核对结论（可复现）**：应用代码**不使用 MinIO** —— Java / Python / 前端源码里
> 没有 `minio` 字样，也没有 S3 客户端（无 `S3Client` / `amazonaws` / OSS SDK）。
> 文件上传落的是 **server 容器内的本地目录**：`FileController` 的
> `@Value("${aios.upload.dir:./uploads}")`（compose 已固定为 `/app/uploads` 并挂命名卷
> `serveruploads` 持久化），元数据落 `sys_file` 表。
>
> 因此本组变量**改与不改都不影响功能**；且 compose 自带的 `minio` 服务已归入
> `profile: [minio]`，默认 `docker compose up -d` **不会**再起它（历史上它靠
> `server.depends_on: minio(healthy)` 被强制拉起，该依赖已移除）。
> 目标机上别处已有的 MinIO（本次 `172.16.8.249`，控制台 `:9001`）**与本项目无关，不需要接**。

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` | 仅供 `--profile minio` 起**自带** minio 时用 | 留空 | 留空 | ★ |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | server 容器会收到，但**无人读取** | 留空 | 留空 | ★ |
| `MINIO_ENDPOINT` | 同上；真要启用时填 **数据端口** `http://<host>:9000`（**不是**控制台 9001） | 留空 | 留空 | — |

> 想真接入对象存储，必须**同时**做两件事：① 应用侧补 S3 客户端实现 ② `.env` 填上面三个键。
> 只填 `.env` 不会有任何效果（当前没有读取方）。
>
> 若你的本地 `.env.development` 里仍留着旧的 MinIO 值，可以忽略——它不会被任何代码读到。

### 3.9 观测

| 变量 | 用途 | 本地开发 | 生产 | 敏感 |
|---|---|---|---|---|
| `GRAFANA_ADMIN_PASSWORD` | Grafana 管理员密码 | `admin` | `CHANGE_ME__` | ★ |

### 3.10 入口与端口（**单端口档**，2026-09-21 起 / docs/33）

| 项 | 旧「自带 nginx 完整档」（**已取消**） | **现在（单端口）** |
|---|---|---|
| 启动命令 | `docker compose up -d` | `docker compose up -d server agent`（无叠加文件） |
| 服务集合 | server + agent + web + nginx | **只有 server + agent** |
| 对外端口 | `80`（用户端 H5）、`81`（管理端） | **`8080`（唯一入口：H5 + 管理端 + 接口）**、`127.0.0.1:8000`（agent，仅本机排查） |
| H5 / 管理端静态 | 由 nginx 容器提供 | **由 aios-server 自己托管**：`/aios/h5/`、`/aios/web/`（已打进镜像的 `/app/h5`、`/app/web`） |
| 接口路径 | `/api/**` | `/aios/api/**`（新增）+ `/api/**`（**保留**，既有调用方零改动） |
| 需要的镜像 | minio + nginx + aios-server + aios-agent + aios-web（5 个） | **aios-server + aios-agent（2 个）** |
| 前缀与目录变量 | — | `AIOS_WEB_ENABLED` / `AIOS_WEB_PREFIX` / `AIOS_WEB_H5_DIR` / `AIOS_WEB_WEB_DIR`（见生产 env §4.1） |

> `aios-web` 与 `nginx` 两个服务、`ollama` 服务与 `ollamadata` 卷**都已从 `docker-compose.yml` 摘除**；
> `docker-compose.backend.yml` 叠加文件已删除（端口并入主文件）。
> **不需要宿主 nginx**；若仍要用前置网关，把 `/aios/` 整体反代到 `http://<主机>:8080` 即可（见手册 §9.4）。

### 3.11 四川非遗连接器（scfy）

以下变量都有默认值，通常**不用写进 `.env`**；需要灰度/回滚时再显式设置。

| 变量 | 用途 | 默认 | 说明 |
|---|---|---|---|
| `AIOS_SCFY_BASE_URL` | 上游基址 | `https://szbhpt.tsichuan.com/scfy` | 免登录 `/show/*` |
| `AIOS_SCFY_ACCESS_CHECK` | hub 每次调用回调 Java 准入 | `1` | 设 `0` 仅用于纯 hub 进程内验证 |
| `AIOS_MCP_HUB` | agent 是否接入 MCP hub | `false` | 生产需开，否则模型看不到非遗工具 |
| `AIOS_SCFY_SEARCH` | 名称检索走服务端分页 | `1` | 设 `0` 退回只扫前 100 条 |
| `SCFY_SEARCH_PAGE_SIZE` | 每页条数 | `500` | clamp 100–1000；100/页扫传承人会超 8s |
| `SCFY_SEARCH_MAX_PAGES` | 最多页数 | `4` | 覆盖 2000 条 |
| `SCFY_SEARCH_BUDGET_MS` | 单次搜索预算 | `6000` | 超时返回部分并标 `truncated` |
| `SCFY_SEARCH_MAX_RESULTS` | 返回候选上限 | `50` | Agent 再二次过滤到 10–20 |
| `SCFY_CACHE_TTL` | 只读结果缓存 | **`900`** | 秒；设 0 关闭。2026-12-10 由 120 提到 900：非遗名录数据以**天**为单位更新，2 分钟 TTL 意味着用户隔 2 分钟再问就要重新冷启动（冷 0.4~1.5s vs 命中 0.02s） |
| `SCFY_HTTP_TIMEOUT` | 上游单请求超时 | `8` | 秒 |
| `AIOS_ICH_INDEX` | 本地非遗索引路径 | `/app/data/ich_index.sqlite3`（容器） | 由 `scripts/scfy_build_index.py` 生成；缺失时回退 hub |
| `AIOS_ICH_INDEX_ENABLED` | 本地索引开关 | `true` | 设 `0` 强制走 hub 分页搜索 |

> 升级顺序：**先 hub、后 agent**（旧 agent 不调用新工具，向后兼容）。
> 若 agent 先上而 hub 还是旧版，先设 `AIOS_SCFY_SEARCH=0`，否则
> `project_search` / `inheritor_search` 不存在，名称检索会失败。
>
> 本地索引：部署前在仓库根目录运行 `scripts/scfy_build_index.py`（约 14s，生成
> `agent/data/ich_index.sqlite3`）；compose 已把 `agent/data` 只读挂到 `/app/data`。
> 文件缺失时 `ich_search` 自动回退 hub 分页搜索，不会中断问答。
>
> ★ 2026-12-10：上面这些键**现在已全部在 `docker-compose.yml` 里显式透传**
> （`AIOS_SCFY_SEARCH` 在 agent 段；`SCFY_SEARCH_*` / `SCFY_CACHE_TTL` / `SCFY_HTTP_TIMEOUT`
> 六个在 mcp-hub 段）。此前只写进 `.env` 是**空转** —— 容器里读不到，一直吃代码默认值。
> ⚠️ `SCFY_CACHE_TTL` **不要写成空串**：代码是 `float(os.environ.get(...) or 0)`，
> 空串会命中 `or 0` ⇒ 缓存被静默关闭（不报错，上游请求量翻倍）。compose 里已给 `:-120`。

## 4. 前端 env **不在**上面两份文件

Vite 只读**各应用自己的** `.env`；H5 读 `user-client/.env`。后端 env 里写 `VITE_*` 不会生效，故单列于此：

| 文件 | 变量 | 本地开发 | 生产 |
|---|---|---|---|
| `web/apps/shell/.env` | `VITE_PORT` / `VITE_API_TARGET` | `5173` / `http://localhost:8080` | `5173` / `<对外网关地址>` |
| `user-client/.env` | `HOST` / `PORT` / `BACKEND_HOST` / `BACKEND_PORT` | `127.0.0.1` / `5181` / `127.0.0.1` / `8080` | 走容器时 `0.0.0.0` / `5181` / `aios-server` / `8080` |

> 2026-12-09：`demo-ticket`(5174) 与 `demo-dispatch`(5175) 是演示用假系统，已从工程摘除，
> 对应 env 与端口不再存在。

## 5. 两份文件的差异摘要（除敏感值外，只有这几处真的不同）

| 类别 | 本地开发 | 生产 |
|---|---|---|
| 主机名 | `127.0.0.1` / `localhost` | **外部主机 IP**：MySQL `10.0.0.5:13049` / Redis `10.0.0.7:6379` / Milvus `10.0.0.12:19530`；**容器之间**用服务名 `agent` `server`（`minio` 已非默认起，见 §3.8；`ollama` 本次不部署，见 §3.7） |
| 知识库档位 | `mysql` + `local` + 512 维（仅作开发默认） | `milvus` + `local` + **256 维**（不部署 Ollama；集合 `kb_chunk_v1_256`，见 §3.7） |
| 协议 | `http` | 本次 `http`（单端口 `8080`，未接 TLS）；拿到公网域名后再由前置网关终止 TLS |
| 域名 | 本机端口 | 本次直接用 IP `10.0.0.3:8080`（**入口由 aios-server 自己提供**，见 §3.10）；有公网域名时替换 |
| 凭据 | `DEV_ONLY__` / 空 | 全部 `CHANGE_ME__` 占位，部署前逐项替换 |
| TLS | 不涉及 | `AIOS_GITEA_INSECURE_SKIP_VERIFY=false` + 自签 CA 信任库 |
| 并发 | `AGENT_MAX_CONCURRENCY=4` | `8`（按容器规格） |
| 模型 | `echo`（零依赖） | 真实云端/本地模型 |
| 企微连接器目录 | 仓库内 `../data/wecom-cli-bin` / `../data/wecom-cli` | `/data/aioa/wecom-cli-bin` / `/data/aioa/wecom-cli`（**不要互抄**：绝对路径在本地不存在） |
| 企微身份 `WECOM_MOCK` | `1`（无令牌时合成身份，便于演示） | **`0`**（真实身份；缺密钥时 wecom_cli 不可用、`/health` 转 503，故意暴露而不是假装可用） |
| 企微密钥 `WECOM_CONNECTOR_KEY` | 一把**固定开发密钥**（与 `start-all.sh` 同一把；换了本地已扫码授权解不开） | **必填**，`openssl rand -base64 32` 单独生成，**不得复用本地那把**；留空 + `WECOM_MOCK=1` 会退成进程内临时密钥 ⇒ 每次重启所有人的授权都失效 |
| 连接器凭据库 | 本地 `mcp-hub/data/wecom.db`（不进 git） | 容器 `/app/data/wecom.db`，由命名卷 `mcphubdata` 持久化（**不要改 bind mount**：Docker 会以 root 建宿主目录，uid 10001 写不进去） |

## 6. 安全纪律

1. **两份模板只放占位值**，真实密钥写 `.env`（gitignore）或部署平台 Secret；`.env`、`.env.*` 已被忽略，本目录两份模板通过 `.gitignore` 例外**显式入库**。
2. **改密钥后必须重启**后端（`AIOS_*` 均启动期读取）。
3. `AIOS_JWT_SECRET`、`AIOS_SERVICE_JWT_SECRET`、`*_TOKEN_ENC_KEY`、各 API Key 属**高危**项：轮换 `TOKEN_ENC_KEY` 会导致存量授权令牌不可解密，需重新绑定。
4. 生产交付前自查：
   ```bash
   grep -nE 'DEV_ONLY__|CHANGE_ME__' deploy/.env.production   # 每一条都必须是「已替换」或「该能力未启用」
   grep -nE 'localhost|127\.0\.0\.1'  deploy/.env.production   # 应为空（除 PG_DSN 等空值行）
   ```
