#!/usr/bin/env python3
"""把 model_config.api_key 的密文从「旧密钥」重加密到「新密钥」。

场景（2026-11-29 生产事故）
--------------------------
上传 `.env` 时把 `AIOS_GITEE_TOKEN_ENC_KEY` 从兜底默认值换成了新的 64 字符密钥，
库里历史密文（AES-256-GCM，`ENC1:` 前缀）全部 `AEADBadTagException: Tag mismatch`：

* 用**旧**默认密钥启动 ⇒ 能解密，但 `StartupCheckRunner` 在 prod 下判定它是已知占位串
  ⇒ 拒绝启动（fail-closed）；
* 用**新**强密钥启动 ⇒ 能通过自检，但历史密文全部解不开。

两条路互斥，唯一解法是「用旧密钥解开、用新密钥重新加密」。

用法（在 deploy/ 目录，.env 里必须是**新**密钥）
-----------------------------------------------
    # 0) 文件级备份（脚本也会自动建表备份，但文件备份更保险）
    cp .env .env.bak.before-reencrypt

    # 1) 预检：只解不写，报告每行能否用旧密钥解开（会自动试所有候选旧密钥）
    python3 ops/reencrypt-model-keys.py --dry-run

    # 2) 执行（自动建 model_config_bak_<时间戳> 备份表后更新）
    python3 ops/reencrypt-model-keys.py --apply

    # 3) 用新密钥重启
    docker compose up -d server agent

密钥来源
--------
* 新密钥：`.env` 的 `AIOS_MODEL_KEY_ENC_KEY` 或 `AIOS_GITEE_TOKEN_ENC_KEY`
  （按 `ModelKeyCodec` 的优先级取第一条非空；被注释时回落到备份文件）。
* 旧密钥：`--old-key` 显式指定；否则自动在下列候选中挑「能解开最多行」的那把 ——
    - `aios-dev-gitee-token-key-please-change`（compose 兜底值，最常见）
    - `aios-model-key-dev-only`（四候选全空时的内置 fallback）
* 明文密钥只在本进程内存中使用，**不打印、不落盘**。

依赖：`pip install cryptography pymysql`。
"""
from __future__ import annotations

import argparse
import base64
import datetime as _dt
import hashlib
import os
import sys
from pathlib import Path

PREFIX = "ENC1:"
IV_BYTES = 12

# 旧密钥候选（按可能性排序）：compose 兜底值 / ModelKeyCodec 内置 fallback
OLD_KEY_CANDIDATES = (
    "aios-dev-gitee-token-key-please-change",
    "aios-model-key-dev-only",
)

ENV_KEYS_NEW = ("AIOS_MODEL_KEY_ENC_KEY", "aios.model.key.enc.key",
                "AIOS_GITEE_TOKEN_ENC_KEY", "aios.gitee.token-enc-key")


def load_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def derive(secret: str) -> bytes:
    """与 ModelKeyCodec.buildKey 完全一致：SHA-256(UTF-8) 作为 AES-256 密钥。"""
    return hashlib.sha256(secret.encode("utf-8")).digest()


def mask(s: str) -> str:
    return "****" if len(s) <= 8 else f"{s[:3]}****{s[-4:]}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--old-key", default=None,
                    help="显式指定旧密钥；缺省自动在候选里探测")
    ap.add_argument("--apply", action="store_true", help="真正写库（默认只预检）")
    ap.add_argument("--dry-run", action="store_true", help="只预检，不写库")
    args = ap.parse_args()

    env = load_env(Path(args.env_file))
    new_key = next((env[k] for k in ENV_KEYS_NEW if env.get(k)), None)
    # 事故现场常见形态：.env 里那把新密钥被注释掉了（注释回落默认值救急），
    # 此时从备份文件找回来，避免用户手工复制 64 位串出错。
    if not new_key:
        for cand in (".env.bak.before-keyfix", ".env.bak.before-reencrypt"):
            if Path(cand).exists():
                alt = load_env(Path(cand))
                new_key = next((alt[k] for k in ENV_KEYS_NEW if alt.get(k)), None)
                if new_key:
                    print(f"（新密钥取自备份文件 {cand}；重加密后请把它恢复到 .env 再启动）")
                    break
    if not new_key:
        print("✗ 找不到新密钥（.env 与备份里 AIOS_MODEL_KEY_ENC_KEY / "
              "AIOS_GITEE_TOKEN_ENC_KEY 均为空）")
        return 2

    # 旧密钥候选先定下来：这些判断不依赖第三方库，应早于导入报错给出更准确的原因
    if args.old_key:
        if args.old_key == new_key:
            print("✗ --old-key 与新密钥相同，没有可重加密的内容")
            return 2
        candidates = [args.old_key]
    elif os.getenv("OLD_MODEL_KEY_ENC_KEY"):
        candidates = [os.environ["OLD_MODEL_KEY_ENC_KEY"]]
    else:
        candidates = list(OLD_KEY_CANDIDATES)
    # 当前密钥本身也作为探测项：它能解开说明「库与 .env 已一致」，无需重加密。
    # 少了这一项，未换过密钥的场景会拿另一把候选硬解，误报「解不开」。
    if new_key not in candidates:
        candidates.append(new_key)

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        import pymysql
    except ImportError as exc:
        print(f"✗ 缺少依赖：{exc}")
        print("  宿主机没有 pip 也能跑，任选一种：")
        print("  A) 用 agent 镜像（自带 pip，推荐；在 deploy/ 目录执行，注意 --no-deps）")
        print('     docker compose run --rm --no-deps -w /ops -v "$PWD:/ops" --entrypoint sh agent -c \\')
        print("       'python -m pip install --quiet pymysql cryptography && \\")
        print("        python /ops/ops/reencrypt-model-keys.py --dry-run'")
        print("  B) 装系统包（Debian/Ubuntu，不需要 pip）")
        print("     apt-get install -y python3-pymysql python3-cryptography")
        print("  C) 补 pip 再装")
        print("     python3 -m ensurepip --upgrade || apt-get install -y python3-pip")
        print("     python3 -m pip install --quiet pymysql cryptography")
        return 2

    new_aes = AESGCM(derive(new_key))
    print(f"新密钥: {mask(new_key)} (len={len(new_key)})")

    host = env.get("MYSQL_HOST", "10.0.0.5")
    port = int(env.get("MYSQL_PORT", "13049"))
    user = env.get("MYSQL_USER", "aioa")
    pwd = env.get("MYSQL_PASSWORD", "")
    db = env.get("MYSQL_DB", "aioa")
    print(f"数据库: {host}:{port}/{db} user={user}")

    conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                           database=db, charset="utf8mb4", autocommit=False)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, provider_key, api_key FROM model_config "
                        "WHERE api_key LIKE %s ORDER BY id", (PREFIX + "%",))
            rows = cur.fetchall()
            print(f"待处理密文行: {len(rows)}")
            if not rows:
                print("没有 ENC1: 密文（可能已是明文/为空），无需处理")
                return 0

            # 逐把旧密钥试解，挑能打开最多行的那把
            best = None
            for cand in candidates:
                aes = AESGCM(derive(cand))
                opened = {}
                for cid, pk, stored in rows:
                    try:
                        packed = base64.b64decode(stored[len(PREFIX):])
                        opened[cid] = aes.decrypt(packed[:IV_BYTES], packed[IV_BYTES:], None)
                    except Exception:  # noqa: BLE001
                        pass
                print(f"  候选密钥 {mask(cand)} (len={len(cand)}) → 可解 {len(opened)}/{len(rows)}")
                if best is None or len(opened) > len(best[1]):
                    best = (cand, opened)
                if len(opened) == len(rows):
                    break

            old_key, opened = best
            if old_key == new_key:
                if len(opened) == len(rows):
                    print("\n✓ 当前密钥已能解开全部密文，库与 .env 一致，无需重加密")
                    return 0
                print(f"\n⚠ 当前密钥可解 {len(opened)}/{len(rows)}，其余行需人工处理")
            print(f"选用旧密钥: {mask(old_key)} (len={len(old_key)})，可解 {len(opened)}/{len(rows)}")
            missing = [(cid, pk) for cid, pk, _ in rows if cid not in opened]
            for cid, pk in missing:
                print(f"  ✗ id={cid} {pk}: 所有候选旧密钥都解不开")

            if args.dry_run or not args.apply:
                print("\n预检完成（未写库）。确认无误后加 --apply 执行。")
                return 0 if not missing else 1
            if missing:
                print("\n✗ 存在解不开的行，已中止以免半新半旧。"
                      "\n  请用 --old-key 指定更早的第三把密钥，或在管理端重填这些模型的 Key。")
                return 1

            stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = f"model_config_bak_{stamp}"
            cur.execute(f"CREATE TABLE `{backup}` AS SELECT * FROM model_config")
            print(f"已备份到表 {backup}")

            for cid, pk, plain in rows:
                if cid not in opened:
                    continue
                iv = os.urandom(IV_BYTES)
                body = new_aes.encrypt(iv, opened[cid], None)
                cur.execute("UPDATE model_config SET api_key=%s WHERE id=%s",
                            (PREFIX + base64.b64encode(iv + body).decode(), cid))
            conn.commit()
            print(f"✓ 已重加密 {len(opened)} 行（备份表 {backup}）")
            print("下一步：确保 .env 里已启用新密钥，然后 docker compose up -d server agent")
            return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
