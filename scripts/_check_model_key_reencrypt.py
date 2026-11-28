#!/usr/bin/env python3
"""验收「模型 Key 密文重加密」工具（docs/101 §11.8 恢复方式 D）。

背景：生产 `.env` 换了 `AIOS_GITEE_TOKEN_ENC_KEY` 后，库里 `ENC1:` 密文全部
`AEADBadTagException`。此时形成死锁：

* 旧默认密钥 ⇒ 能解密，但 prod 启动自检判定为已知占位串 ⇒ fail-closed 拒启；
* 新强密钥   ⇒ 通过自检，但历史密文全部解不开。

唯一出路是「旧密钥解开、新密钥重加密」。本脚本保证该工具与 Java 侧
`ModelKeyCodec` 逐字节一致，且不会半途写坏数据。

检查项分两类：
  * 静态契约：常量/算法/防护分支是否在位，且与 Java 源码交叉一致（防单边漂移）；
  * 功能断言：真实跑一次 AES-GCM，验证「换密钥后旧密文必然解不开」这一 bug 语义，
    以及重加密后明文可还原。

用法：python scripts/_check_model_key_reencrypt.py
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))


def text(rel: str) -> str:
    p = ROOT / rel
    return p.read_text(encoding="utf-8") if p.exists() else ""


tool = text("deploy/ops/reencrypt-model-keys.py")
codec = text("server/aios-admin/src/main/java/cn/aios/admin/support/ModelKeyCodec.java")
entity = text("server/aios-admin/src/main/java/cn/aios/admin/entity/ModelConfig.java")
placeholders = text("server/aios-common/src/main/java/cn/aios/common/security/DevSecretPlaceholders.java")

# ---------------------------------------------------------------- 静态契约
check("B1 重加密脚本存在且带 --dry-run / --apply 双闸",
      bool(tool) and "--dry-run" in tool and "--apply" in tool)

check("B2 旧密钥候选覆盖两种真实形态（compose 兜底 + 内置 fallback）",
      "aios-dev-gitee-token-key-please-change" in tool
      and "aios-model-key-dev-only" in tool)

# 交叉断言：候选串必须与 Java 登记处逐字一致，否则「能解开」是假象
check("B3 旧密钥候选与 DevSecretPlaceholders 登记串逐字一致",
      "GITEE_TOKEN_ENC = \"aios-dev-gitee-token-key-please-change\"" in placeholders
      and "MODEL_KEY_FALLBACK = \"aios-model-key-dev-only\"" in placeholders)

check("B4 密文前缀与 IV 长度与 ModelKeyCodec 一致（ENC1: / 12 字节）",
      'PREFIX = "ENC1:"' in tool and "IV_BYTES = 12" in tool
      and 'private static final String PREFIX = "ENC1:"' in codec
      and "private static final int IV_BYTES = 12" in codec)

check("B5 双方都用 SHA-256 收敛密钥（Java MessageDigest / Python hashlib）",
      'MessageDigest.getInstance("SHA-256")' in codec
      and 'hashlib.sha256(secret.encode("utf-8")).digest()' in tool)

check("B6 Java 侧确认不透明封装由 SDK 补齐（AES/GCM/NoPadding + 128 位 tag）",
      "AES/GCM/NoPadding" in codec and "TAG_BITS = 128" in codec
      and "GCMParameterSpec(TAG_BITS, iv)" in codec)

# 数据库列名必须与实体一致，否则生产上 SQL 直接报 Unknown column
check("B7 脚本列名与 ModelConfig 实体一致（id / provider_key / api_key）",
      "SELECT id, provider_key, api_key FROM model_config" in tool
      and '@TableName("model_config")' in entity
      and "private String apiKey;" in entity)

# 防护分支：预检必须早于任何写操作
dry_idx = tool.find("if args.dry_run or not args.apply:")
upd_idx = tool.find('cur.execute("UPDATE model_config SET api_key=%s WHERE id=%s"')
check("B8 --dry-run 分支早于 UPDATE（预检绝不写库）",
      0 <= dry_idx < upd_idx)

check("B9 写库前自动建备份表 model_config_bak_<时间戳>",
      'backup = f"model_config_bak_{stamp}"' in tool
      and 'CREATE TABLE `{backup}` AS SELECT * FROM model_config' in tool)

check("B10 存在解不开的行时整体中止（不产生半新半旧）",
      "if missing:" in tool and "已中止以免半新半旧" in tool)

# 明文不得外泄：只允许输出掩码，print 行不得直接打印明文变量
leak = [ln.strip() for ln in tool.splitlines()
        if "print(" in ln and re.search(r"\bplain\b", ln)]
check("B11 不打印明文 Key（print 行不含 plain）",
      not leak, f"可疑行 {leak}" if leak else "")

# ---------------------------------------------------------------- 功能断言
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    OLD = "aios-dev-gitee-token-key-please-change"
    NEW = "x" * 64
    plain = "sk-ant-真实密钥-含中文-0001".encode()

    def derive(s: str) -> bytes:
        return hashlib.sha256(s.encode("utf-8")).digest()

    def encrypt(secret: str, data: bytes) -> str:
        iv = os.urandom(12)
        body = AESGCM(derive(secret)).encrypt(iv, data, None)
        return "ENC1:" + base64.b64encode(iv + body).decode()

    def decrypt(secret: str, stored: str) -> bytes:
        packed = base64.b64decode(stored[len("ENC1:"):])
        return AESGCM(derive(secret)).decrypt(packed[:12], packed[12:], None)

    legacy = encrypt(OLD, plain)

    # bug 语义：换了密钥，旧密文必然解不开（这是 AEADBadTagException 的来源）
    try:
        decrypt(NEW, legacy)
        new_cannot_open = False
    except Exception:  # noqa: BLE001
        new_cannot_open = True
    check("B12 换密钥后旧密文用新密钥解不开（复现本次故障语义）", new_cannot_open)

    # 旧密钥能解开
    check("B13 旧密钥能还原历史密文", decrypt(OLD, legacy) == plain)

    # 重加密后：新密钥可解、明文一致、旧密钥反而解不开
    rotated = encrypt(NEW, decrypt(OLD, legacy))
    ok_new = decrypt(NEW, rotated) == plain
    try:
        decrypt(OLD, rotated)
        old_still_opens = True
    except Exception:  # noqa: BLE001
        old_still_opens = False
    check("B14 重加密后新密钥可还原明文且密文已更换", ok_new and rotated != legacy)
    check("B15 重加密后旧密钥不再能解开（确认确实换了密钥）", not old_still_opens)

    # 每次加密 IV 随机，同一明文两次密文不同
    check("B16 IV 随机（同明文两次加密结果不同）", encrypt(NEW, plain) != encrypt(NEW, plain))
except ImportError:
    check("B12-B16 功能断言", False, "缺少 cryptography，pip install cryptography 后重跑")

failed = [r for r in results if not r[1]]
for name, ok, detail in results:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -- {detail}" if detail else ""))
print(f"\n{len(results) - len(failed)}/{len(results)} PASS")
sys.exit(1 if failed else 0)
