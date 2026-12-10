package cn.aios.integration.scfy;

import cn.aios.integration.scfy.contract.ScfyCatalog;
import cn.aios.integration.scfy.contract.ScfyEndpoint;
import cn.aios.integration.scfy.contract.ScfyParam;
import cn.aios.tool.sdk.AiosTool;
import cn.aios.tool.sdk.AiosToolParam;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Method;
import java.lang.reflect.Parameter;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 契约与工具声明的一致性测试 —— 取代「靠人记得两处同步」。
 *
 * <p>{@code @AiosTool} 是编译期注解，无法引用运行时的 {@link ScfyCatalog}，
 * 所以「接口清单」和「工具参数」必然存在两份文本。既然无法消除重复，
 * 就让<b>不一致直接测试失败</b>：这比在两边都写注释提醒可靠。</p>
 */
class ScfyContractTest {

    private static final List<Class<?>> TOOL_CLASSES = List.of(
            cn.aios.integration.scfy.tools.ScfyInheritorTools.class,
            cn.aios.integration.scfy.tools.ScfyProjectTools.class,
            cn.aios.integration.scfy.tools.ScfyShopTools.class,
            cn.aios.integration.scfy.tools.ScfyEcologyTools.class,
            cn.aios.integration.scfy.tools.ScfyTravelTools.class);

    @Test
    @DisplayName("契约完整性：id 唯一、可用/废弃互斥、必填参数有说明")
    void catalogIsWellFormed() {
        Set<String> ids = new LinkedHashSet<>();
        for (ScfyEndpoint ep : ScfyCatalog.all()) {
            assertTrue(ids.add(ep.id()), "接口 id 重复：" + ep.id());
            assertNotNull(ep.summary(), ep.id() + " 缺少 summary");
            assertFalse(ep.summary().isBlank(), ep.id() + " 的 summary 为空");
            if (ep.mcpAvailable()) {
                for (ScfyParam p : ep.params()) {
                    assertNotNull(p.description(), ep.id() + "." + p.name() + " 缺少 description");
                    assertFalse(p.description().isBlank(), ep.id() + "." + p.name() + " 说明为空");
                    if (p.hasEnums() && p.example() != null) {
                        assertTrue(p.enums().contains(p.example()) || p.name().equals("area")
                                        || p.name().equals("cityName"),
                                ep.id() + "." + p.name() + " 的 example 不在枚举内：" + p.example());
                    }
                }
            } else {
                assertTrue(ep.note() != null && !ep.note().isBlank(),
                        "废弃接口必须写明原因，否则下一个人会重新踩：" + ep.id());
                assertTrue(ep.params().isEmpty(), "废弃接口不应携带参数契约：" + ep.id());
            }
        }
        // 2026-11-20：原 67 个（55 可用 + 12 废弃）来自首轮全量探测；
        // 公网 swagger 复核后新增 14 个确有数据的只读接口（docs/90）。
        // 2026-12-06：api-docs 全量探测 + 双环境复测，再新增 15 个（docs/106），
        //   并把 getPagerTravelImageUrl 从废弃清单移出接入（实测推翻旧结论），
        //   同时新增 7 个实测无数据的废弃登记（含 5 个舆情接口）。
        // 新增接口只入 MCP 目录（MCP_ONLY），Java 工具集/矩阵仍只覆盖原来的 55 个。
        // 覆盖率以端到端矩阵（ScfyMatrixTest）为准：它断言「探到的接口数 == 可用接口数」。
        assertEquals(55, ScfyCatalog.availableCount(),
                "Java 可用接口数应与端到端矩阵实测通过的接口数一致");
        assertEquals(84, ScfyCatalog.mcpAvailableCount(), "MCP 目录应含 55 + 29 个只读接口");
        assertEquals(29, ScfyCatalog.mcpOnly().size(), "仅 MCP 暴露的新增接口数应为 14 + 15");
        assertEquals(18, ScfyCatalog.deprecated().size(), "废弃接口数应与实测废弃清单一致");
        assertEquals(102, ScfyCatalog.all().size(), "契约总数应等于登记的接口总数");
    }

    @Test
    @DisplayName("工坊 cityName 必填性：只有 /areaMapChart 必填（2026-12-11 逐接口实测）")
    void shopCityNameRequiredOnlyForAreaMapChart() {
        int checked = 0;
        for (ScfyEndpoint ep : ScfyCatalog.all()) {
            if (!ep.id().startsWith("shop_")) {
                continue;
            }
            ScfyParam city = ep.params().stream()
                    .filter(p -> p.name().equals("cityName"))
                    .findFirst().orElse(null);
            if (city == null) {
                continue;
            }
            checked++;
            boolean expectRequired = ep.id().equals("shop_area_map_chart");
            assertEquals(expectRequired, city.required(),
                    ep.id() + " 的 cityName 必填性应为 " + expectRequired
                            + "（实测：不传即返回全省数据，只有 /areaMapChart 返回 code=500）");
        }
        assertEquals(13, checked, "13 个 shop 接口都应带 cityName 参数");
    }

    @Test
    @DisplayName("工具声明与契约一致：code 可映射、参数名与必填性完全对齐")
    void toolsMatchCatalog() {
        List<String> problems = new ArrayList<>();

        for (Class<?> clazz : TOOL_CLASSES) {
            for (Method m : clazz.getDeclaredMethods()) {
                AiosTool tool = m.getAnnotation(AiosTool.class);
                if (tool == null) {
                    continue;
                }
                assertTrue(tool.code().startsWith(ScfyAutoConfiguration.TOOL_PREFIX),
                        tool.code() + " 未使用 scfy_ 前缀，一致性对账会漏掉它");
                String endpointId = tool.code().substring(ScfyAutoConfiguration.TOOL_PREFIX.length());
                ScfyEndpoint ep = ScfyCatalog.byId(endpointId);
                if (ep == null) {
                    problems.add(tool.code() + " → 契约中不存在该接口");
                    continue;
                }
                if (!ep.available()) {
                    problems.add(tool.code() + " → 指向已废弃接口");
                    continue;
                }

                // 注解声明的参数（名 → 是否必填）应与契约逐项一致
                Map<String, Boolean> annotated = new LinkedHashMap<>();
                for (Parameter p : m.getParameters()) {
                    AiosToolParam ap = p.getAnnotation(AiosToolParam.class);
                    if (ap != null) {
                        annotated.put(ap.name(), ap.required());
                    }
                }
                Map<String, Boolean> contractual = new LinkedHashMap<>();
                for (ScfyParam p : ep.params()) {
                    contractual.put(p.name(), p.required());
                }
                if (!annotated.equals(contractual)) {
                    problems.add(tool.code() + " 参数不一致：\n      注解=" + annotated
                            + "\n      契约=" + contractual);
                }
            }
        }

        assertTrue(problems.isEmpty(), "工具与契约已漂移：\n  - " + String.join("\n  - ", problems));
    }

    @Test
    @DisplayName("契约覆盖完整：每个可用接口都有且仅有一个工具")
    void everyAvailableEndpointHasExactlyOneTool() {
        Map<String, Integer> counts = new LinkedHashMap<>();
        for (Class<?> clazz : TOOL_CLASSES) {
            for (Method m : clazz.getDeclaredMethods()) {
                AiosTool tool = m.getAnnotation(AiosTool.class);
                if (tool != null) {
                    counts.merge(tool.code(), 1, Integer::sum);
                }
            }
        }
        Set<String> missing = new TreeSet<>();
        for (ScfyEndpoint ep : ScfyCatalog.available()) {
            String code = ScfyAutoConfiguration.TOOL_PREFIX + ep.id();
            Integer n = counts.get(code);
            if (n == null) {
                missing.add(ep.id() + "（" + ep.group() + "）");
            } else {
                assertEquals(1, n, code + " 被声明了多次");
            }
        }
        assertTrue(missing.isEmpty(), "以下可用接口没有对应工具：" + String.join(", ", missing));
    }

    @Test
    @DisplayName("实测校正已固化：参数名/必填/警示三处都能查到依据")
    void correctionsAreRecorded() {
        // 文档写 shopId、实测是 id —— 契约必须是 id，且注明差异
        ScfyEndpoint shopDetail = ScfyCatalog.byId("shop_detail");
        assertNotNull(shopDetail.param("id"), "shop_detail 的参数必须是实测确认的 id");
        assertTrue(shopDetail.param("id").docNote().contains("shopId"),
                "shop_detail 必须记录「文档写 shopId」这一差异");

        // 文档漏标 travelId 必填
        assertTrue(ScfyCatalog.byId("travel_road_type_count").param("travelId").required(),
                "travel_road_type_count 的 travelId 必须标为必填（文档漏标）");
        assertTrue(ScfyCatalog.byId("travel_road_distribute").param("travelId").required(),
                "travel_road_distribute 的 travelId 必须标为必填（文档漏标）");

        // 市州必须用简称：枚举只含简称，不含全称
        ScfyParam area = ScfyCatalog.byId("inheritor_list_by_area").param("area");
        assertTrue(area.enums().contains("甘孜州"), "市州枚举应含简称「甘孜州」");
        assertFalse(area.enums().contains("甘孜藏族自治州"),
                "市州枚举不应含全称 —— 实测全称返回 0 条");

        // level 的静默失效必须记录在案
        assertTrue(ScfyCatalog.byId("project_list_by_area").param("level").docNote().contains("忽略"),
                "project_list_by_area 的 level 必须记录「实测被忽略」");
    }

    @Test
    @DisplayName("2026-12-06 扩充已固化：必填性、参数名与被推翻的旧登记都在契约里")
    void expansionCorrectionsAreRecorded() {
        // 影像明细三接口：参数名必须是 videoId，且必填（不传/传 id 都是 500，不是空集）
        for (String id : List.of("image_video_inheritor_info", "image_video_platform_list",
                "image_video_platform_stats")) {
            ScfyParam videoId = ScfyCatalog.byId(id).param("videoId");
            assertNotNull(videoId, id + " 必须暴露 videoId 参数（实测传 id 会 500）");
            assertTrue(videoId.required(), id + " 的 videoId 必须标为必填");
        }

        // 中医药基地详情：参数名必须是 addrId（传 id 会 500）
        ScfyParam addrId = ScfyCatalog.byId("health_base_detail").param("addrId");
        assertNotNull(addrId, "health_base_detail 必须暴露 addrId（实测传 id 会 500）");
        assertTrue(addrId.required(), "health_base_detail 的 addrId 必须标为必填");

        // 环形接口：area 必填（不传静默 total=0），且枚举必须接受「四川省」
        ScfyParam circularArea = ScfyCatalog.byId("inheritor_type_circular").param("area");
        assertTrue(circularArea.required(), "环形接口的 area 必须标为必填 —— 不传会静默返回 total=0");
        assertTrue(circularArea.enums().contains("四川省"),
                "环形接口的 area 枚举必须含「四川省」（实测可返回全省汇总）");
        assertFalse(circularArea.enums().contains("甘孜藏族自治州"),
                "环形接口的 area 枚举同样只接受市州简称");

        // 保护区图片分页：已从废弃清单移出并接入，且不得暴露被实测忽略的分页参数
        ScfyEndpoint pager = ScfyCatalog.byId("eco_pager_image");
        assertNotNull(pager, "getPagerTravelImageUrl 必须已接入 —— 2026-12-06 实测推翻了旧废弃结论");
        assertTrue(pager.mcpAvailable(), "eco_pager_image 应在 MCP 目录内");
        assertNull(pager.param("pageNum"),
                "eco_pager_image 不得暴露 pageNum —— 实测分页参数恒被忽略，暴露会让模型误以为翻页生效");
        assertNull(pager.param("type"),
                "eco_pager_image 不得暴露 type —— 实测 type/imageType 均被忽略");
        assertTrue(pager.param("ecologicalAreaId").required(),
                "eco_pager_image 的 ecologicalAreaId 必须标为必填（实测不传 500）");
        assertNull(ScfyCatalog.byId("deprecated_eco_pager_image"),
                "旧的 deprecated_eco_pager_image 条目必须已删除 —— 同一接口不能既可用又废弃");

        // reportPeriod 一律 500：不得作为参数暴露在任何接口上
        for (ScfyEndpoint ep : ScfyCatalog.mcpAvailable()) {
            assertNull(ep.param("reportPeriod"),
                    ep.id() + " 不得暴露 reportPeriod —— 实测任何取值都 code=500");
        }
    }

    /**
     * 2026-12-06 用户反馈「DeepSeek/豆包说泸州 254 人，我们系统说 68 人」。
     *
     * 实测把三层数字全部对齐后确认：模型走的是 `getAreaInheritorData?name=泸州市`
     * —— 该参数返回的是**下辖 7 个区县**的行，加总 68；而泸州全市是 94
     * （2 国 + 63 省 + 29 市，26 条记录没有区县归属，区县行统计不到）。
     * 老契约的 example 恰恰写着 `name="四川省"`，等于**主动教模型踩这个坑**
     * （实测 name=四川省 返回 23 行且 all 全为 0）。
     *
     * 本用例把这个纠正钉住：description 必须写明「不要传 name」，且不能再给
     * 「四川省」这个会致癌的示例。
     */
    @Test
    void areaInheritorCountExplainsNamePitfall() {
        ScfyEndpoint ep = ScfyCatalog.byId("inheritor_count_by_area");
        assertNotNull(ep, "inheritor_count_by_area 必须存在");
        ScfyParam name = ep.param("name");
        assertNotNull(name, "本接口仍需保留 name（区县颗粒度查询有真实用法）");
        assertFalse(name.required(), "name 必须可选");
        assertNull(name.example(),
                "name 不得再给示例值 —— 老 example=「四川省」实测返回 23 行且 all 全为 0，"
                        + "模型照抄就会算出 0 人或乱加总");
        String desc = name.description();
        assertTrue(desc.contains("不要传"),
                "name 的 description 必须直说「要市州总数时不要传本参数」，实际：" + desc);
        assertTrue(desc.contains("区县"),
                "必须点明传市州名拿到的是下辖区县行（这是 68 的成因）");
        assertTrue(ep.summary().contains("all"),
                "summary 必须点明「某市州总数 = 该行 all 字段」");

        // 明细列表：level 在本接口完全无反应（传 country 也是 98 条）
        ScfyParam listLevel = ScfyCatalog.byId("inheritor_list_by_area").param("level");
        assertNotNull(listLevel, "level 参数仍保留（上游可能修好），但必须带实测警示");
        assertNull(listLevel.example(),
                "level 不得给示例值 —— 本接口连 country 都不生效，给示例会诱导模型以为筛得动");
        String lvDesc = listLevel.description();
        assertTrue(lvDesc.contains("完全忽略本参数"),
                "必须直说本接口完全忽略 level（不能沿用「只有 country 生效」的通用文案，"
                        + "否则两段说明互相矛盾），实际：" + lvDesc);

        // 项目口径的传承人数与统计口径不一致，必须在描述里点名，避免模型混用/相加
        ScfyEndpoint proj = ScfyCatalog.byId("project_inheritor_count_by_area");
        assertTrue(proj.summary().contains("不一致"),
                "project_inheritor_count_by_area 必须声明传承人口径与 count_by_area 不一致");
    }
}
