package cn.aios.boot.web;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * SSE 关缓冲头判据。
 *
 * <p>回归背景（2026-12-06）：部署后思考过程能显示但不流式，根因是前置网关缓冲 SSE。
 * 后端补 {@code X-Accel-Buffering: no} 让任何一层 nginx 自动关缓冲。
 * 这里钉住「哪些路径才算 SSE」—— 判宽了会给静态资源加 no-transform 破坏缓存，
 * 判窄了则漏掉真正的流式端点、问题复现。</p>
 */
class AiosSseHeaderSupportTest {

    @Test
    void recognizesRunEventsInBothPrefixForms() {
        // 旧口径（无入口前缀）
        assertTrue(AiosSseHeaderSupport.isSseEndpoint("/api/v1/runs/run_20261206_1/events"));
        // 生产口径（前置网关 / 单端口入口前缀）
        assertTrue(AiosSseHeaderSupport.isSseEndpoint("/aios/api/v1/runs/run_20261206_1/events"));
    }

    @Test
    void recognizesResumeAndTasksEndpoints() {
        assertTrue(AiosSseHeaderSupport.isSseEndpoint("/api/v1/runs/run_1/resume"));
        assertTrue(AiosSseHeaderSupport.isSseEndpoint("/aios/api/v1/runs/run_1/resume"));
        assertTrue(AiosSseHeaderSupport.isSseEndpoint("/api/v1/agent/tasks"));
        assertTrue(AiosSseHeaderSupport.isSseEndpoint("/aios/api/v1/agent/tasks"));
    }

    @Test
    void leavesNonSsePathsUntouched() {
        // 普通接口：不能加 no-transform，否则影响既有缓存语义
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/api/v1/auth/login"));
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/aios/api/v1/conversations"));
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/api/v1/runs/run_1/cancel"));
        // 静态入口与素材
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/aios/h5/"));
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/aios/h5/assets/feiyi-panda.webp"));
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/aios/web/"));
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/actuator/health"));
    }

    @Test
    void doesNotMisjudgePathThatMerelyContainsEvents() {
        // ★ 只按 contains("/events") 判会把这些误判成 SSE
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/aios/h5/assets/events.js"));
        assertFalse(AiosSseHeaderSupport.isSseEndpoint("/api/v1/runs/run_1/events-history"));
    }

    @Test
    void toleratesNullAndEmpty() {
        assertFalse(AiosSseHeaderSupport.isSseEndpoint(null));
        assertFalse(AiosSseHeaderSupport.isSseEndpoint(""));
    }

    @Test
    void headerValuesStayStable() {
        // 这三个值是对外契约：改错会让流式重新退化成攒包
        assertEquals("no", AiosSseHeaderSupport.accelBufferingValue());
        assertEquals("no-cache, no-transform", AiosSseHeaderSupport.cacheControlValue());
        assertEquals("keep-alive", AiosSseHeaderSupport.connectionValue());
    }
}
