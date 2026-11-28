package cn.aios.boot.runner;

import cn.aios.admin.entity.SysUser;
import cn.aios.admin.mapper.SysUserMapper;
import cn.aios.common.security.DevSecretPlaceholders;
import cn.aios.common.security.SecretStrengthValidator;
import cn.aios.common.security.SecretStrengthValidator.NamedSecret;
import cn.aios.gitee.config.GiteaProperties;
import cn.aios.gitee.config.GiteeProperties;
import cn.aios.security.JwtProperties;
import cn.aios.security.ServiceJwtProperties;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.ApplicationArguments;
import org.springframework.boot.ApplicationRunner;
import org.springframework.core.env.Environment;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.List;

/**
 * 启动自检：校验种子用户 admin 的密码哈希与 "Admin@123" 一致（便于确认 Flyway 种子数据可用），
 * 并对弱密钥 / 占位密钥做 fail-closed（C-1，仅 {@code prod} profile 拒绝启动）。
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class StartupCheckRunner implements ApplicationRunner {

    private static final String SEED_USERNAME = "admin";
    private static final String SEED_PASSWORD = "Admin@123";

    private final SysUserMapper sysUserMapper;
    private final PasswordEncoder passwordEncoder;
    private final Environment environment;
    private final JwtProperties jwtProperties;
    private final ServiceJwtProperties serviceJwtProperties;
    private final GiteeProperties giteeProperties;
    private final GiteaProperties giteaProperties;

    @Override
    public void run(ApplicationArguments args) {
        checkSecrets();
        checkPaymentMock();
        checkConnectorAllowAll();
        checkSeed();
    }

    /**
     * 连接器白名单逃生开关自检（RESTRICTED，2026-11-28）。
     *
     * <p>{@code aios.connector.allow-all-tenants=true} 会让非遗等专项能力跳过平台白名单，
     * 只对 dev/local/test 放行；其余 profile 打开直接拒绝启动 —— 避免生产误配把
     * 「只能非遗租户用」的能力暴露给全部租户。</p>
     */
    private void checkConnectorAllowAll() {
        boolean enabled = Boolean.parseBoolean(
                environment.getProperty("aios.connector.allow-all-tenants", "false"));
        if (enabled && !SecretStrengthValidator.isDevProfile(environment.getActiveProfiles())) {
            throw new IllegalStateException(
                    "非开发 profile 不允许开启连接器白名单逃生开关"
                            + "（aios.connector.allow-all-tenants=true）："
                            + "专项能力（如非遗 scfy）会跳过平台白名单对所有租户放行。"
                            + "请移除该配置，或在 connector_allowed_tenant 中显式授权目标租户。");
        }
    }

    /**
     * 模拟支付通道自检（C4）。
     *
     * <p>Mock 通道的 {@code verifyNotify} 恒 true ⇒ 只要能调通那个端点就等于「免费充值」。
     * 因此非开发 profile 若把 {@code aios.payment.mock-enabled} 打开，直接拒绝启动 ——
     * 配置能改，口径不能忘。</p>
     */
    private void checkPaymentMock() {
        boolean enabled = Boolean.parseBoolean(
                environment.getProperty("aios.payment.mock-enabled", "false"));
        if (enabled && !SecretStrengthValidator.isDevProfile(environment.getActiveProfiles())) {
            throw new IllegalStateException(
                    "非开发 profile 不允许开启模拟支付通道（aios.payment.mock-enabled=true）："
                            + "Mock 通道验签恒通过，开启等于允许任何登录用户免费充值词元。"
                            + "请改为接入真实支付通道。");
        }
    }

    /**
     * 密钥强度自检（C-1，2026-11-28 按 H8 收紧）。
     *
     * <p><b>门控</b>：默认拒绝 —— 只有明确的开发 profile（{@code dev/local/test/default}，
     * 或无激活 profile）才只打 WARN；{@code prod} 与任何未知 profile（{@code staging}、
     * 拼错的名字）都以异常拒绝启动。旧实现「只在 prod 拒绝」让漏配 profile 的部署
     * 带着源码里公开的占位 JWT 密钥上线，等于把签发任意管理员 token 的能力公开。</p>
     */
    private void checkSecrets() {
        List<NamedSecret> secrets = new ArrayList<>();
        secrets.add(new NamedSecret("aios.jwt.secret", jwtProperties.getSecret()));
        secrets.add(new NamedSecret("aios.service-jwt.secret", serviceJwtProperties.getSecret()));
        secrets.add(new NamedSecret("aios.gitee.token-enc-key", giteeProperties.getTokenEncKey()));
        secrets.add(new NamedSecret("aios.gitea.token-enc-key", giteaProperties.getTokenEncKey()));

        List<String> violations = new ArrayList<>(SecretStrengthValidator.validate(secrets));

        // 模型 API Key 落库加密：若四个环境变量候选全空，则使用内置弱 fallback 密钥
        boolean modelKeyConfigured = DevSecretPlaceholders.MODEL_KEY_ENV_CANDIDATES.stream()
                .anyMatch(k -> {
                    String v = environment.getProperty(k);
                    return v != null && !v.isBlank();
                });
        if (!modelKeyConfigured) {
            violations.add("aios.model.key(模型 API Key 加密): 未配置 AIOS_MODEL_KEY_ENC_KEY / "
                    + "AIOS_GITEE_TOKEN_ENC_KEY，使用内置开发 fallback 密钥（弱保护）");
        }

        try {
            SecretStrengthValidator.enforce(violations, environment.getActiveProfiles());
        } catch (IllegalStateException e) {
            // 仅 prod 会走到这里
            throw e;
        }
        if (!violations.isEmpty()) {
            log.warn("检测到弱密钥/占位密钥（非生产环境仅告警，不阻断启动）：\n{}",
                    String.join("\n", violations));
        }
    }

    private void checkSeed() {
        try {
            SysUser admin = sysUserMapper.selectOne(new LambdaQueryWrapper<SysUser>()
                    .eq(SysUser::getUsername, SEED_USERNAME));
            if (admin == null) {
                log.warn("seed user '{}' not found, please run flyway migration", SEED_USERNAME);
                return;
            }
            boolean matched = passwordEncoder.matches(SEED_PASSWORD, admin.getPasswordHash());
            // M3：种子口令是硬编码开发凭据，写进 INFO 日志等于把口令交给任何读日志的人。
            // 只记校验结果与账号状态，不记口令本身。
            log.info("seed user '{}' password check matches = {} (status={})",
                    SEED_USERNAME, matched, admin.getStatus());
            if (!matched) {
                log.warn("seed password mismatch, please regenerate the bcrypt hash in V2__seed.sql");
            }
        } catch (Exception e) {
            log.warn("startup seed check skipped: {}", e.getMessage());
        }
    }
}
