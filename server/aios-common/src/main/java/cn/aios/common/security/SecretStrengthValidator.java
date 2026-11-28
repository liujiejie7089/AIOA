package cn.aios.common.security;

import java.util.ArrayList;
import java.util.List;

/**
 * 密钥强度自检（C-1）：占位默认值 / 空 / 过短，一律视为不安全。
 *
 * <p><b>门控纪律</b>：本类是纯逻辑、不依赖 Spring，便于单元测试直接调用。是否「拒绝启动」
 * 由调用方按激活 profile 决定 —— <b>默认拒绝，只有明确的开发 profile（{@code dev} /
 * {@code local} / {@code test} / {@code default} / 无 profile）才只 WARN</b>。
 * 理由：本地开发通常未注入 {@code .env}，若在 dev 上也 fail-closed 会把本地后端打挂；
 * 但反过来「只在 prod 拒绝」等于任何漏配 profile 的部署都带着公开占位密钥上线
 * （2026-11-28 按 H8 收紧）。</p>
 *
 * <p>判据：{@code null / blank / 等于已知占位串 / 长度 < 32（字符）} 任一即违规。</p>
 */
public final class SecretStrengthValidator {

    private SecretStrengthValidator() {
    }

    /** 最短密钥长度（字符）。HMAC-SHA256 / AES-256 至少需要 32 字节。 */
    public static final int MIN_SECRET_LENGTH = 32;

    /** 单个待检密钥（名称仅用于日志/报错，不参与判定）。 */
    public record NamedSecret(String name, String value) {
    }

    /**
     * 对一组密钥做强度校验，返回违规说明列表（空列表 = 全部通过）。
     */
    public static List<String> validate(List<NamedSecret> secrets) {
        List<String> violations = new ArrayList<>();
        if (secrets == null) {
            return violations;
        }
        for (NamedSecret s : secrets) {
            String v = s == null ? null : s.value();
            String name = s == null ? "?" : s.name();
            if (v == null || v.isBlank()) {
                violations.add(name + ": 密钥为空（必须为 >= " + MIN_SECRET_LENGTH + " 字符的有效值）");
                continue;
            }
            if (DevSecretPlaceholders.isKnownPlaceholder(v)) {
                violations.add(name + ": 仍使用占位默认值（" + v + "），生产必须覆盖");
                continue;
            }
            if (v.length() < MIN_SECRET_LENGTH) {
                violations.add(name + ": 长度 " + v.length() + " < " + MIN_SECRET_LENGTH + "（字符）");
            }
        }
        return violations;
    }

    /**
     * 激活 profile 是否代表生产环境。仅当存在一个名为 {@code prod} 的 profile 时返回 true；
     * {@code default/dev/local/test} 及其它一律视为非生产。
     */
    public static boolean isProdProfile(String[] activeProfiles) {
        if (activeProfiles == null) {
            return false;
        }
        for (String p : activeProfiles) {
            if (p != null && "prod".equalsIgnoreCase(p.trim())) {
                return true;
            }
        }
        return false;
    }

    /**
     * 激活 profile 是否代表「可以带弱密钥运行」的本地开发形态。
     *
     * <p>{@code dev / local / test / default} 视为开发；其余（含 {@code prod}、拼错的
     * profile、以及 {@code staging} 这类自定义名）一律不放行。</p>
     */
    public static boolean isDevProfile(String[] activeProfiles) {
        if (activeProfiles == null || activeProfiles.length == 0) {
            // 无激活 profile：Spring 会用 "default"，而本仓 application.yml 把 default 回退成 dev
            return true;
        }
        for (String p : activeProfiles) {
            String n = p == null ? "" : p.trim().toLowerCase(java.util.Locale.ROOT);
            if ("dev".equals(n) || "local".equals(n) || "test".equals(n) || "default".equals(n)) {
                return true;
            }
        }
        return false;
    }

    /**
     * 执行门控：违规非空时**除本地开发 profile 外**一律抛 {@link IllegalStateException} 拒绝启动。
     *
     * <p><b>2026-11-28 收紧（H8）</b>：旧口径是「只有 {@code prod} 才拒绝启动」，于是
     * 任何没设 {@code SPRING_PROFILES_ACTIVE} 或设成 {@code staging} / 拼错名字的部署，
     * 都会带着源码里公开的占位密钥 {@code aios-dev-jwt-secret-please-change-in-production}
     * 正常跑起来 —— 谁都能签名出一个 {@code ROLE_ADMIN} 的 token。
     * 改成「默认拒绝、显式放行」：只有明确的开发 profile 才只 WARN。</p>
     *
     * @param violations 已计算出的违规列表（来自 {@link #validate} 或调用方手工追加）
     * @param activeProfiles 当前激活的 profile 数组
     * @return 传入的 violations（便于链式处理）
     */
    public static List<String> enforce(List<String> violations, String[] activeProfiles) {
        if (violations == null || violations.isEmpty()) {
            return List.of();
        }
        if (!isDevProfile(activeProfiles)) {
            throw new IllegalStateException(
                    "当前 profile 下拒绝以弱密钥/占位密钥启动（只有 dev/local/test 允许），"
                            + "请通过环境变量覆盖以下项：\n"
                            + String.join("\n", violations));
        }
        return violations;
    }
}
