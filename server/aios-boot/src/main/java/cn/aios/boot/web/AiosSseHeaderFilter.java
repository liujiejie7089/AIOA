package cn.aios.boot.web;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;

/**
 * 给 SSE 响应补上「关代理缓冲」的头，使**任何一层** nginx 都不再攒包。
 *
 * <h2>解决什么</h2>
 * 2026-12-06 现场：部署后思考过程能显示但不流式（事件攒到最后一次性到达）。
 * 真凶是用户自装的前置网关默认 {@code proxy_buffering on}，而它<b>不在本仓库管辖范围内</b>
 * （生产入口 {@code https://mall.egoaicloud.com/aios/h5/}，仓库的 nginx 容器并未启用）。
 * 在「只改本项目」的约束下，杠杆是 nginx 会遵守上游返回的 {@code X-Accel-Buffering: no}。
 *
 * <h2>为什么必须「先置头、再放行」</h2>
 * 响应头一旦随首个字节提交就不可再改。SseEmitter 是异步的，流式帧可能在
 * {@code chain.doFilter} 返回之前就已发出，所以必须在放行**之前**把头置好。
 *
 * <h2>顺序</h2>
 * 本过滤器只读 URI、不改写请求，故与前缀剥离过滤器顺序无关；注册在
 * {@link AiosWebPrefixConfig}，order 取 {@code Integer.MIN_VALUE + 1}（紧随剥离过滤器），
 * 保证在任何业务处理之前完成置头。
 */
public class AiosSseHeaderFilter extends OncePerRequestFilter {

    @Override
    protected void doFilterInternal(HttpServletRequest request,
                                    HttpServletResponse response,
                                    FilterChain chain) throws ServletException, IOException {
        // 用 getRequestURI()：剥离过滤器可能已换成不带前缀的路径，两种形态都要能命中
        // （AiosSseHeaderSupport 内部按 "/api/" 定位，两种都覆盖）。
        if (AiosSseHeaderSupport.isSseEndpoint(request.getRequestURI())) {
            // setHeader 而非 addHeader：同名头只留一个，避免重复。
            response.setHeader("X-Accel-Buffering", AiosSseHeaderSupport.accelBufferingValue());
            response.setHeader("Cache-Control", AiosSseHeaderSupport.cacheControlValue());
            response.setHeader("Connection", AiosSseHeaderSupport.connectionValue());
        }
        chain.doFilter(request, response);
    }
}
