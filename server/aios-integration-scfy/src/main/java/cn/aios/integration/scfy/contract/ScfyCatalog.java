package cn.aios.integration.scfy.contract;

import cn.aios.integration.scfy.core.ScfyEnums;

import java.util.List;
import java.util.Map;
import java.util.function.Function;
import java.util.stream.Collectors;

/**
 * scfy 接口清单的<b>唯一事实源</b>。
 *
 * <p>内容来源：接口文档（833 行）+ 2026-09-23 生产西昌环境全量实测（67 个 {@code /show/*} 接口）；
 * 2026-11-20 公网 swagger（964 条定义 / 115 个 GET {@code /show/*}）复核后，
 * 新增 14 个公网确有数据的只读接口（影像展 / 品牌活动 / 舆情热词与城市榜 / 中医药基地 /
 * 项目传承人分等级计数），排除缓存写操作、重复 shopv2 与公网无数据的接口。
 * 合并规则见 {@link ScfyEndpoint}。探测脚本可重跑：
 * {@code scripts/_probe_fy_show.py}（全量）、{@code scripts/_probe_fy_show2.py}（真实 ID 复测）。</p>
 *
 * <h3>2026-12-06 扩充（api-docs 全量探测 + 双环境复测）</h3>
 * <p>依据 {@code http://192.168.0.205:16060/scfy/v2/api-docs}（964 paths）全量探测，
 * 再用真实 id 在<b>内网与公网双环境</b>逐个复测（{@code scripts/_probe_scfy_api_docs.py}、
 * {@code _probe_scfy_new_endpoints.py}、{@code _probe_scfy_recheck.py}、
 * {@code _probe_scfy_deep.py}、{@code _probe_scfy_params.py}），
 * 新增 <b>15 个</b>双环境都确有数据的只读接口，覆盖四个此前完全空白的领域：
 * 传习设施、抢救性记录、影像明细（按 videoId 下钻）、项目统计环形。</p>
 *
 * <p><b>本轮实测推翻了两处历史登记，务必不要按旧结论回退</b>：
 * <ol>
 *   <li>{@code getPagerTravelImageUrl} 此前登记为「只返回 pager、没有任何数据列表字段」。
 *       2026-12-06 实测：{@code pager.list} 有真实图片行（内网 totalCount=105 / 公网 55），
 *       含 data_name / data_id / image_url / area_short_name / type。旧结论已失效，
 *       该接口已从废弃清单<b>移出并接入</b>。</li>
 *   <li>{@code getEcologicalAreaImageUrl} 此前登记为「type 错配即 code=500
 *       Incorrect result size」。2026-12-06 实测<b>不再 500</b>：type=1/2/4/5 返回空
 *       imageList、type=3 返回 1 条。因 type 取值语义仍无文档、数据量极小，
 *       维持不接入，但废弃原因已按新实测改写。</li>
 * </ol>
 * 上游修过 bug 而契约没跟上，是「登记了废弃就再没人复查」的直接代价 ——
 * 这也是本轮把探测脚本留在仓库里的原因：结论可重跑，不必再靠记忆。</p>
 *
 * <h3>为什么废弃项也要登记</h3>
 * <p>「废弃」和「还没做」是两件事。把不可用接口连同<b>不可用的原因</b>一起写进清单，
 * 下一个人（或下一轮的我）才不会重新踩一遍、也不会误以为只是漏了。
 * 不登记的话，对方再发一版文档，这些坑会原样复活。</p>
 */
public final class ScfyCatalog {

    private ScfyCatalog() {
    }

    // ==================== 参数构造器 ====================
    // 复用同一份实测结论，避免每个接口各自复述一遍导致口径漂移。

    /** 市州参数：实测必须用简称。 */
    private static ScfyParam area(String desc, boolean required) {
        return new ScfyParam("area", required, "string",
                desc + "。" + ScfyEnums.CITY_NAME_WARNING,
                ScfyEnums.CITIES, "成都市",
                "文档示例为全称「甘孜藏族自治州」，实测返回 0 条（不报错）；正确值「甘孜州」返回 291 条");
    }

    /** 等级参数：整档静默失效，警示必须随身携带。 */
    private static ScfyParam level(boolean required) {
        return new ScfyParam("level", required, "string",
                "等级筛选。" + ScfyEnums.LEVEL_FILTER_WARNING,
                ScfyEnums.LEVELS, "country",
                "实测只有 country 生效；un/province/city/county 返回未过滤结果");
    }

    /**
     * 等级参数（**本接口实测完全忽略它**）。
     *
     * 不能沿用 {@link #level(boolean)} 的通用文案 —— 那句说「只有 country 生效」，
     * 而本接口连 country 都不生效（2026-12-06 实测：泸州 level=country / level=province /
     * 不传，totalCount 均为 98）。两段矛盾的说明同时给到模型，比不给更糟。
     */
    private static ScfyParam levelInert() {
        return new ScfyParam("level", false, "string",
                "等级筛选。**本接口完全忽略本参数**：传 country/province/city/county 与不传返回完全相同的结果，"
                        + "不要用它按级别筛选；要按级别统计请改用 scfy_inheritor_count_by_area",
                ScfyEnums.LEVELS, null,
                "泸州市实测：level=country / level=province / 不传，totalCount 均为 98");
    }

    private static ScfyParam pageNum() {
        return new ScfyParam("pageNum", false, "integer",
                "页码，缺省 1", null, "1", null);
    }

    private static ScfyParam pageSize() {
        return new ScfyParam("pageSize", false, "integer",
                "每页条数，缺省 10，上限 100", null, "10", null);
    }

    /** 市州名（不带 area 语义、仅作筛选的接口用的别名参数）。 */
    private static ScfyParam cityName(boolean required) {
        return new ScfyParam("cityName", required, "string",
                "市州名称。" + ScfyEnums.CITY_NAME_WARNING,
                ScfyEnums.CITIES, "成都市",
                "文档未说明简称/全称；经同类接口实测，同样必须用简称");
    }

    /**
     * 市州名（**本接口实测必填**）。
     *
     * <p>2026-12-11 逐接口实测（{@code mcp-hub/_probe_shop_cityname.py}）：13 个 shop 接口里
     * 12 个不传 cityName 即返回全省数据，只有 {@code /areaMapChart} 返回 {@code code=500}。
     * 故这一个接口不能沿用 {@link #cityName(boolean)} 的通用文案 —— 那句
     * 「不传该参数表示全省数据」在这里是假的。</p>
     */
    private static ScfyParam cityNameRequired() {
        return new ScfyParam("cityName", true, "string",
                "市州名称。" + ScfyEnums.CITY_NAME_WARNING_REQUIRED,
                ScfyEnums.CITIES, "成都市",
                "2026-12-11 实测：不传该参数上游返回 code=500"
                        + "（其余 12 个 shop 接口不传是全省数据）");
    }

    /**
     * 行政区划编码形态的 {@code area} 参数。
     * <p>参数名一样是 {@code area}，但取值语义与市州简称完全不同：
     * 实测传简称一律返回全零（不报错），传 12 位编码才有数据。
     * 用 {@code type="areaCode"} 让校验器按格式拦截，
     * 否则「传了简称 → 返回空 → 被当成『这个地方没有非遗资源』」会伪装成结论。</p>
     */
    private static ScfyParam areaCode() {
        return new ScfyParam("area", false, "areaCode",
                "行政区划编码（12 位，如 510105000000=青羊区、510100000000=成都市）。"
                        + "不是市州简称 —— 传「青羊区」「成都市」这类简称实测返回全零且不报错；"
                        + "编码可由 tourist_county_list 接口取得（返回 id=编码、short_name=名称）",
                null, "510105000000",
                "文档只写参数名 area、未说取值形态。实测：简称全零 / 6 位编码（510100）也全零 / "
                        + "12 位编码返回真实数据；不传返回全省（省级项目 35 项）");
    }

    /** 影像类型：0=影像征集（默认），1=影像展播；两套统计口径不同。 */
    private static ScfyParam imageType() {
        return new ScfyParam("imageType", false, "string",
                "影像类型：0=影像征集（默认），1=影像展播。两套统计口径不同，不传按 0 处理",
                List.of("0", "1"), "1", null);
    }

    /** 排行类接口的取前 N 条。 */
    private static ScfyParam topNum() {
        return new ScfyParam("topNum", false, "integer",
                "返回条数，不传由服务端决定", null, "5", null);
    }

    /** 排行/统计类的取前 N 条（文档类型是 string，不能传 integer）。 */
    private static ScfyParam limitNum() {
        return new ScfyParam("limitNum", false, "string",
                "取前多少条数据，不传即不限制", null, "5", null);
    }

    /**
     * 影像明细的 videoId。
     * <p>实测：三个影像明细接口（inheritorInfo / platformList / platformStatistical）
     * 不传或传错参数名一律 <b>code=500</b>（不是空集），传 {@code id} 同样 500 ——
     * 只有 {@code videoId} 生效。id 取自 {@code image_stat_list} 的 {@code dataList[].id}。</p>
     */
    private static ScfyParam videoId() {
        return new ScfyParam("videoId", true, "string",
                "影像 id，取自 image_stat_list 返回的 dataList[].id。"
                        + "必须先调 image_stat_list 拿到真实 id，不能凭空构造",
                null, "1000002",
                "实测参数名必须是 videoId：传 id 或不传都返回 code=500（不是空集），"
                        + "与文档一致但失败形态是 500 而非空数组");
    }

    /**
     * 中医药基地详情的 addrId。
     * <p>实测参数名必须是 {@code addrId}：传 {@code id} 返回 code=500。</p>
     */
    private static ScfyParam addrId() {
        return new ScfyParam("addrId", true, "string",
                "基地 id，取自 health_base_list 返回的 dataList[].addr_id",
                null, "1",
                "实测参数名必须是 addrId：传 id 或不传都返回 code=500");
    }

    /**
     * 项目统计环形接口的 area —— <b>必填，且「四川省」是合法值</b>。
     *
     * <p>与通用 {@link #area} 有两处关键差异，不能复用：
     * <ol>
     *   <li><b>必填</b>：不传虽然 code 正常，但恒返回 {@code total=0}（静默空集），
     *       模型会误以为「这个领域没有数据」。</li>
     *   <li><b>接受「四川省」</b>：传「四川省」返回全省汇总（实测 139 / 494 条），
     *       而通用 area 枚举里没有这个值。</li>
     * </ol>
     * 市州仍必须用简称：实测「甘孜州」返回 28 条、「甘孜藏族自治州」返回 0 条。</p>
     */
    private static ScfyParam circularArea() {
        List<String> values = new java.util.ArrayList<>(ScfyEnums.CITIES);
        values.add("四川省");
        return new ScfyParam("area", true, "string",
                "统计范围：市州简称，或「四川省」表示全省汇总。"
                        + "市州必须用简称（如 甘孜州 / 阿坝州 / 凉山州），不要用全称"
                        + "（甘孜藏族自治州 会返回 0 条且不报错）。"
                        + "本组接口 area 必填 —— 不传会静默返回 total=0（不报错），"
                        + "要查全省请显式传「四川省」",
                values, "成都市",
                "文档未标注必填；实测不传恒返回 total=0 且不报错（静默空集）。"
                        + "另实测传「四川省」可返回全省汇总，与其它接口「不传即全省」不同，"
                        + "故此处不能沿用通用的「不传表示全省」文案");
    }

    // ==================== 废弃原因 ====================
    // 必须声明在 ALL 之前：ALL 的条目引用了这两个常量。
    // 虽然纯字面量拼接属编译期常量、当前不会踩静态初始化顺序陷阱，
    // 但只要有人把其中之一改成方法调用或非字面量表达式，就会静默变成 null 并把原因写丢。

    private static final String DEPRECATED_SHOP_DATA =
            "生产实测 code=500：relation \"t_shop\" does not exist（Kingbase8 人大金仓）。"
                    + "已用真实工坊 id=140 复测，仍 500 —— 与参数无关，是该 Controller 查询的库表不在当前 schema。"
                    + "同栏目 /show/shop/* 同类数据正常返回（工坊数据本身存在），故本组为环境性缺陷，整组不接入。";

    private static final String DEPRECATED_SHOPS_V2 =
            "文档仅称「与 /show/shop 结构相同，作为 v2 版本」，但未说明 v1 是否下线、新接入应用哪个。"
                    + "在差异与生命周期明确之前，按「不确定即废弃」处理 —— 只接入 /show/shop 一套，避免同一数据两条工具路径。";

    private static final String PUBLIC_IMAGE_NOTE =
            "2026-11-20 公网域名抽样 code=0；部分市州/类型组合可能返回空对象（空结果不等于错误）。";

    private static final String PUBLIC_OPINION_NOTE =
            "舆情统计不是非遗名录统计，回答时须注明口径；2026-11-20 公网域名抽样 code=0 且有真实数据。";

    // ---------- 2026-12-06 新增废弃原因 ----------

    private static final String DEPRECATED_NMCH_PROJECT_CIRCULAR =
            "2026-12-06 双环境实测：area 取「成都市 / 甘孜州 / 阿坝州 / 凉山州 / 绵阳市 / 宜宾市 / 四川省」"
                    + "与不传，共 8 种组合**全部 total=0、data 为空数组**，内网与公网一致。"
                    + "同组的 getInheritorTypeCircular 传同样的 area 都能返回真实数据（成都 11 / 甘孜 28 / 全省 139），"
                    + "说明参数形态没错、是该接口自身查不到数据。按「实测无数据即不接入」处理；"
                    + "要查名录项目请改用 nmch_project_type_circular_info_list（成都 160 / 全省 494）。";

    private static final String DEPRECATED_SHOW_IMAGE_LIST =
            "2026-12-06 双环境实测：imageType=0 与 =1 两种组合均返回 totalCount=0、dataList 为空数组，"
                    + "内网与公网一致 —— 接口调用成功（code=0）但库里没有展播影像明细。"
                    + "注意「调用成功 + 空列表」最容易被误当成「参数传错了」，故在此登记实测结论：参数没错，就是没数据。";

    private static final String DEPRECATED_OPINION_EMPTY =
            "2026-12-06 双环境实测：接口调用成功（code=0）但所有列表字段均为空"
                    + "（positiveList / negativeList / volumeTrendList / warnDataList / "
                    + "OriginRankingList / provinceDataList / proportion 全为 list[0]，"
                    + "positiveNum / negativeNum / warnDataCount 均为 0），内网与公网一致。"
                    + "舆情模块很可能未接入真实数据源。已接入的 opinion_top_keywords / opinion_top_cities "
                    + "有真实数据，说明不是整个模块坏了，而是这几个接口无数据 —— 保留前两者即可。";

    private static final String DEPRECATED_REPORT_PERIOD =
            "2026-12-06 实测：reportPeriod 传 2023 / 2024 / 1 / all 四个值**一律 code=500**"
                    + "（同接口不传该参数则 code=0 且有数据），内网与公网一致。"
                    + "属上游对该参数的处理缺陷。处理方式不是把接口整体废弃，而是不暴露 reportPeriod 参数 —— "
                    + "传习设施与抢救性记录的无参形态数据完整可用。";

    // ==================== 清单 ====================

    private static final List<ScfyEndpoint> ALL = List.of(

            // ---------- 传承人（/show/inheritor）----------
            ScfyEndpoint.available("inheritor_list_by_area", "传承人", "/show/inheritor", "/getInheritorListByArea",
                    "按市州/区县查非遗传承人明细列表，回答「某地有哪些传承人」。"
                            + "返回的 totalCount 是**明细条数**（泸州市 98），与统计接口 getAreaInheritorData（94）"
                            + "可能差几条，问总数请优先用 scfy_inheritor_count_by_area。",
                    // area 实测可省：不传返回全省 1821 条（文档标为必填，实测非必填）；
                    // 另实测 area 传**区县名**也能过滤（合江县 16 条 / 江阳区 10 条），故不要写成「只能传市州」。
                    List.of(area("传承人所属市州或区县名；不传返回全省", false).withDocNote(
                                    "实测也可传区县名（合江县 16 条、江阳区 10 条），"
                                            + "但要某市州总数不要用本接口的 totalCount 硬说，"
                                            + "统计口径请用 scfy_inheritor_count_by_area"),
                            levelInert(),
                            pageNum(), pageSize())),
            ScfyEndpoint.available("inheritor_detail", "传承人", "/show/inheritor", "/getInheritorDetail",
                    "查单个传承人的详情（简介、级别、出生、视频等）。需先由列表接口拿到 id。",
                    List.of(new ScfyParam("id", true, "string",
                            "传承人 id，取自 inheritor_list_by_area 返回的 dataList[].id。"
                                    + "注意该 id 形如 UUID_级别后缀，不是纯数字",
                            null, "6df60302-f201-4fee-8758-e93d0e4c3112_country", null))),
            ScfyEndpoint.available("inheritor_type_data", "传承人", "/show/inheritor", "/getInheritorTypeData",
                    "查传承人按项目门类的数量分布，回答「哪些门类的传承人多」。",
                    List.of(level(true))),
            ScfyEndpoint.available("inheritor_gender_data", "传承人", "/show/inheritor", "/getGenderNumDataByLevel",
                    "查传承人男女性别数量，回答「男女比例」「女性传承人有多少」。",
                    List.of(level(true))),
            ScfyEndpoint.available("inheritor_birthday_data", "传承人", "/show/inheritor", "/getInheritorBirthday",
                    "查传承人年龄段/出生年代分布，回答「传承人年龄结构」。",
                    List.of(level(true))),
            ScfyEndpoint.available("inheritor_education_data", "传承人", "/show/inheritor", "/getInheritorWhcd",
                    "查传承人学历（文化程度）分布，按国家级/省级两组返回。",
                    List.of(level(true))),
            ScfyEndpoint.available("inheritor_count_by_area", "传承人", "/show/inheritor", "/getAreaInheritorData",
                    "查传承人分档数量（国家级/省级/市级/县级/合计）。"
                            + "**不传 name 时返回 21 个市州的行**，某市州的传承人总数就是该行 all 字段；"
                            + "传 name=市州名时返回的是该市**下辖区县**的行，加总会比全市少"
                            + "（泸州：7 个区县加总 68，全市 94 —— 有 26 条记录没有区县归属）。"
                            + "这是回答「某市/全省有多少传承人」的唯一权威口径。",
                    List.of(new ScfyParam("name", false, "string",
                            "**要某市州的传承人总数时不要传本参数**：传 name=泸州市 得到的是其下辖 7 个区县的行，"
                                    + "加总只有 68，而该市全市为 94（26 条记录未分配区县，区县行统计不到）。"
                                    + "正确做法：不传 name，从返回的 21 行里取 short_name=泸州市 那一行的 all 字段。"
                                    + "只有明确要「区县颗粒度分布」时才传市州名。"
                                    + "**尤其不要传 name=四川省**：实测返回 23 行且 all 全为 0。",
                            null, null,
                            "传市州名 → 返该市下辖区县行（泸州 7 行加总 68 ≠ 全市 94）；"
                                    + "传四川省 → 23 行 all=0；不传 → 21 市州行（正确）"))),
            ScfyEndpoint.available("inheritor_yhwd_data", "传承人", "/show/inheritor", "/getYhwdInheritorData",
                    "查「云上非遗」/非遗工坊相关的传承人分布（按市州，含联合国级到县级五档）。",
                    List.of()),
            ScfyEndpoint.available("inheritor_video", "传承人", "/show/inheritor", "/viewVideo",
                    "查传承人视频播放地址。exist=false 表示该传承人暂无视频，不是错误。",
                    List.of(new ScfyParam("inheritorId", true, "string",
                            "传承人 id，取自 inheritor_list_by_area", null, "6df60302-..._country", null))),

            // ---------- 项目（/show/project）----------
            ScfyEndpoint.available("project_list_by_area", "项目", "/show/project", "/getProjectListByArea",
                    "按条件查非遗项目列表，回答「有哪些非遗项目」。不传 area 返回全省 1411 条。",
                    // 本接口的 level 与别处不同：它是「完全被忽略」而非「只有 country 生效」——
                    // 传 country 与不传同为全省 1411 条。故不能沿用 level() 的通用文案。
                    List.of(area("项目所属市州；不传返回全省", false),
                            level(false).withDocNote("实测本接口完全忽略 level：传 country 与不传同为全省 1411 条。"
                                    + "按等级统计请改用 scfy_project_count_by_area"),
                            pageNum(), pageSize())),
            ScfyEndpoint.available("project_detail", "项目", "/show/project", "/getProjectDetail",
                    "查单个非遗项目详情（保护单位、传承人、简介）。需先由列表拿到 project_base_id。",
                    List.of(new ScfyParam("id", true, "string",
                            "项目 id（project_base_id），取自 project_list_by_area 返回的 dataList[].project_base_id，"
                                    + "形如 2-UN-1 / 2-GJ-92",
                            null, "2-UN-1", null))),
            ScfyEndpoint.available("project_type_data", "项目", "/show/project", "/getProjectTypeData",
                    "查非遗项目按十大类（传统技艺/传统戏剧/民俗…）的数量分布。level 必填。",
                    List.of(level(true))),
            ScfyEndpoint.available("project_batch_data", "项目", "/show/project", "/getProjectBatchData",
                    "查非遗项目按批次的分布，返回国家级/省级 × 折线/柱状四组数据。",
                    List.of(area("限定市州；不传为全省", false))),
            ScfyEndpoint.available("project_count_by_area", "项目", "/show/project", "/getProjectCountByArea",
                    "查指定市州各等级项目数量 —— 这是查看「联合国级」等档位数量的正确入口。",
                    List.of(area("市州", true))),
            ScfyEndpoint.available("project_area_summary", "项目", "/show/project", "/getAreaProjectData",
                    "查全省各市州项目数量汇总（含联合国级 un_project / 国家级 / 省级 / 市级 / 县级 / all 六档）。",
                    List.of(new ScfyParam("name", false, "string",
                            "固定传「四川省」表示全省汇总；通常无需传", null, "四川省", null))),
            ScfyEndpoint.available("project_yhwd_data", "项目", "/show/project", "/getYhwdProjectData",
                    "查「云上非遗」/非遗工坊相关项目分布（按市州，六档：联合国/国家/省/市/县/区）。",
                    List.of()),
            ScfyEndpoint.available("project_video", "项目", "/show/project", "/viewVideo",
                    "查非遗项目视频播放地址。exist=false 表示暂无视频。",
                    List.of(new ScfyParam("projectBaseId", true, "string",
                            "项目 id（project_base_id）", null, "2-UN-1", null))),

            // ---------- 工坊（/show/shop）----------
            // 2026-12-11（坑 208）：本段原先 13 个接口的 cityName 全是 required，而参数描述
            // 又写着「不传该参数表示全省数据」—— schema 与描述自相矛盾。hub 的 _make_tool_fn
            // 按 required 决定参数有没有默认值 ⇒ 生成的 inputSchema 强制模型必须传
            // ⇒ 模型层面**无法一次查全省**，只能逐市州枚举 ⇒ 用户拿到「4 个市州」的表
            // 却以为是全省（静默覆盖不全，不报错）。
            // 逐接口实测（mcp-hub/_probe_shop_cityname.py）：12 个不传即返回全省数据，
            // 只有 /areaMapChart 返回 code=500 ⇒ 那一个改用 cityNameRequired()。
            ScfyEndpoint.available("shop_table", "工坊", "/show/shop", "/shopTable",
                    "查非遗工坊/店铺列表（含销量、平台、项目名），回答「成都有哪些非遗工坊」。",
                    List.of(cityName(false))),
            ScfyEndpoint.available("shop_pie_and_stores", "工坊", "/show/shop", "/pieChartAndStores",
                    "查工坊数量 + 按项目类型的饼图分布。",
                    List.of(cityName(false))),
            ScfyEndpoint.available("shop_category_sum", "工坊", "/show/shop", "/categorySum",
                    "查工坊经营类别汇总（线上线下销售额、老字号数量、各档传承人数量）。",
                    List.of(cityName(false))),
            ScfyEndpoint.available("shop_bar_chart", "工坊", "/show/shop", "/barChart",
                    "查工坊在各电商平台的销量柱状图。",
                    List.of(cityName(false))),
            ScfyEndpoint.available("shop_map_chart", "工坊", "/show/shop", "/mapChart",
                    "查工坊按市州/区县的地图分布。",
                    List.of(cityName(false), new ScfyParam("areaName", false, "string",
                            "区县名，用于下钻到区县（如 锦江区）", null, "锦江区", null))),
            ScfyEndpoint.available("shop_area_map_chart", "工坊", "/show/shop", "/areaMapChart",
                    "查工坊在区域维度（type1/2/3 三档）的地图分布。",
                    List.of(cityNameRequired())),
            ScfyEndpoint.available("shop_sales_and_amount", "工坊", "/show/shop", "/salesAndSalesAmount",
                    "查指定市州工坊的总销售额与销售量。",
                    List.of(cityName(false), new ScfyParam("areaName", false, "string",
                            "区县名，可选", null, "锦江区", null))),
            ScfyEndpoint.available("shop_detail", "工坊", "/show/shop", "/shopDetail",
                    "查单个工坊/店铺详情（线上店铺、简介、传承人）。",
                    List.of(cityName(false), new ScfyParam("id", true, "string",
                            "工坊 id，取自 shop_table 返回的 list[].id",
                            null, "140",
                            "文档写参数名为 shopId，实测必填参数名是 id —— 传 shopId 会报 "
                                    + "Required String parameter 'id' is not present"))),
            ScfyEndpoint.available("shop_inheritor", "工坊", "/show/shop", "/shopInheritor",
                    "查某个工坊关联的传承人。",
                    List.of(cityName(false), new ScfyParam("id", true, "string",
                            "工坊 id", null, "140",
                            "文档写 shopId，实测必填 id"))),
            ScfyEndpoint.available("shop_sales", "工坊", "/show/shop", "/shopSales",
                    "查某个工坊的销量（线上/线下销售额与数量）。",
                    List.of(cityName(false), new ScfyParam("id", true, "string",
                            "工坊 id", null, "140",
                            "文档写 shopId，实测必填 id"))),
            ScfyEndpoint.available("shop_project_type_pie", "工坊", "/show/shop", "/shopProjectTypePieChart",
                    "查某工坊的项目类型饼图。",
                    List.of(cityName(false), new ScfyParam("id", true, "string",
                            "工坊 id", null, "140",
                            "文档只说必填 cityName，实测还必填 id（漏标）"))),
            ScfyEndpoint.available("shop_sales_num_pie", "工坊", "/show/shop", "/shopSalesAndNumPieChart",
                    "查某工坊按平台的销售数量与销售额饼图。",
                    List.of(cityName(false), new ScfyParam("id", true, "string",
                            "工坊 id", null, "140",
                            "文档只说必填 cityName，实测还必填 id（漏标）"))),
            ScfyEndpoint.available("shop_address_distribution", "工坊", "/show/shop", "/addrDistribution",
                    "查工坊地址分布（含经纬度、行政区划层级）与账号层级统计。",
                    List.of(cityName(false))),

            // ---------- 文化生态保护区（/show/ecologicalArea）----------
            ScfyEndpoint.available("eco_area_count", "保护区", "/show/ecologicalArea", "/getAreasNum",
                    "查文化生态保护区数量（按国家级/省级返回）。",
                    List.of()),
            ScfyEndpoint.available("eco_area_top_list", "保护区", "/show/ecologicalArea", "/getAreasTopFewList",
                    "查文化生态保护区列表（含名称、级别、经纬度、简介），回答「有哪些保护区」。",
                    List.of(new ScfyParam("topNum", false, "integer",
                            "返回条数，缺省返回全部", null, "10", null))),
            ScfyEndpoint.available("eco_city_round", "保护区", "/show/ecologicalArea", "/getCityRoundByAreaId",
                    "查某个保护区的地理边界坐标（用于地图描边）。",
                    List.of(new ScfyParam("ecologicalAreaId", true, "string",
                            "保护区 id，取自 eco_area_top_list 的 areasTopFewList[].ecologicalarea_id",
                            null, "5f199a336e2e44efab9c5541f4138fe9", null))),
            ScfyEndpoint.available("eco_road_data", "保护区", "/show/ecologicalArea", "/getEcologicalAreaRoadData",
                    "查保护区内项目/集聚区/体验基地的分页数据。",
                    List.of(new ScfyParam("ecologicalAreaId", true, "string", "保护区 id", null, null, null),
                            new ScfyParam("areaId", true, "string",
                                    "区域编码（city_code，形如 510100000000）", null, "510100000000", null),
                            pageNum(), pageSize())),
            ScfyEndpoint.available("eco_road_distribute", "保护区", "/show/ecologicalArea", "/getRoadDistributeData",
                    "查保护区内资源的分布统计（项目/集聚区/体验基地三组）。",
                    List.of(new ScfyParam("ecologicalAreaId", true, "string", "保护区 id", null, null, null),
                            new ScfyParam("areaId", true, "string", "区域编码 city_code", null, "510100000000", null))),
            ScfyEndpoint.available("eco_all_image", "保护区", "/show/ecologicalArea", "/getAllTravelImageUrl",
                    "查保护区的全部图片（实测用真实 id 可返回非空 imageList）。",
                    List.of(new ScfyParam("ecologicalAreaId", true, "string", "保护区 id", null, null, null))),
            ScfyEndpoint.available("eco_details", "保护区", "/show/ecologicalArea", "/getDetailsData",
                    "查保护区某条数据的详情（名称、类型、地址、简介、图片）。",
                    List.of(new ScfyParam("type", true, "string", "对象类型编码", null, "1",
                                    "实测 type=1 与 5 返回同一条真实数据（青城山--都江堰旅游景区，area_type=5A），"
                                            + "type=2/3/4 返回空对象 {} 且 code=0。文档未说明取值含义，"
                                            + "故不臆造枚举，只把实测可用值写入说明"),
                            new ScfyParam("dataId", true, "string", "对象 id", null, "1",
                                    "实测传不存在的 id 同样返回空对象 {} 且 code=0"))),
            ScfyEndpoint.available("eco_nmch_base", "保护区", "/show/ecologicalArea", "/getNmchBaseData",
                    "查非遗体验基地列表（保护区口径）。"
                            + "实测本前缀下恒为空列表（调用成功、code=0、无数据），"
                            + "体验基地数据请改用 travel_nmch_base（实测 21 个城市、约 405 个字段值）。",
                    List.of()),
            ScfyEndpoint.available("eco_nmch_popup", "保护区", "/show/ecologicalArea", "/getNmchBasePopupData",
                    "查非遗体验基地弹窗详情（简介、产品）。",
                    List.of(new ScfyParam("cityCode", true, "string",
                            "城市编码（city_code，形如 510100000000）", null, "510100000000", null))),
            ScfyEndpoint.available("eco_tourist_county_list", "保护区", "/show/ecologicalArea", "/getTouristCountyList",
                    "查非遗旅游重点县列表（含名称、经纬度），这是获取合法 areaId 的入口。",
                    List.of()),
            ScfyEndpoint.available("eco_tourist_county_data", "保护区", "/show/ecologicalArea", "/getTouristCountyData",
                    "查某个县/市州的非遗资源汇总（代表性传承人、非遗项目、名录项目）。"
                            + "area 收行政区划编码，编码可由 eco_tourist_county_list 取得。",
                    List.of(areaCode())),

            // ---------- 旅游线路（/show/travel）----------
            ScfyEndpoint.available("travel_route_top_list", "旅游", "/show/travel", "/getRoutesTopFewList",
                    "查非遗旅游线路列表（含名称、封面图），回答「有哪些非遗旅游线路」。",
                    List.of(new ScfyParam("topNum", false, "integer",
                            "返回条数，缺省返回全部", null, "10", null))),
            ScfyEndpoint.available("travel_city_round", "旅游", "/show/travel", "/getCityRoundByTravelId",
                    "查某条旅游线路的地理边界坐标与中心点。",
                    List.of(new ScfyParam("travelId", true, "string",
                            "线路 id，取自 travel_route_top_list 的 routesTopFewList[].travel_id",
                            null, "43c4f5188de54c46b2b03094ff1e5da0", null))),
            ScfyEndpoint.available("travel_road_type_count", "旅游", "/show/travel", "/getTravelRoadTypeCount",
                    "查旅游线路沿线的资源类型数量统计（项目/区域/基地）。",
                    List.of(new ScfyParam("travelId", true, "string",
                            "线路 id", null, null,
                            "文档标注「必填参数：—」，实测必填 travelId（漏标）"))),
            ScfyEndpoint.available("travel_road_by_type", "旅游", "/show/travel", "/getTravelRoadDataByType",
                    "查某条线路下指定类型的资源分页列表。",
                    List.of(new ScfyParam("type", true, "string", "资源类型编码", null, "1", null),
                            new ScfyParam("travelId", true, "string",
                                    "线路 id", null, null,
                                    "文档只标了 type，实测还必填 travelId（漏标）"))),
            ScfyEndpoint.available("travel_road_data", "旅游", "/show/travel", "/getTravelRoadData",
                    "查某条线路的完整资源分页数据（项目/集聚区/体验基地三组）。",
                    List.of(new ScfyParam("travelId", true, "string", "线路 id", null, null, null),
                            new ScfyParam("areaId", false, "string", "区域编码，可选", null, "510100000000", null),
                            pageNum(), pageSize())),
            ScfyEndpoint.available("travel_road_detail", "旅游", "/show/travel", "/getTravelRoadDataDetail",
                    "查线路中某条资源的详情（简介、图片、路线）。",
                    List.of(new ScfyParam("dataId", true, "string",
                            "资源 id，取自 travel_road_by_type 返回的 dataList[].project_base_id"
                                    + "（形如 05760cdf947f4f32968cf79d3c695b2b）",
                            null, "05760cdf947f4f32968cf79d3c695b2b",
                            "实测传不存在的 id（如 1）返回空对象 {} 且 code=0 —— 空结果不等于「资源没有详情」"),
                            new ScfyParam("type", true, "string", "资源类型编码", null, "1",
                                    "实测 type 被忽略：1/2/3/4 返回同一份详情"))),
            ScfyEndpoint.available("travel_road_distribute", "旅游", "/show/travel", "/getTravelRoadDistributeData",
                    "查某条线路的资源分布统计。",
                    List.of(new ScfyParam("travelId", true, "string",
                            "线路 id", null, null,
                            "文档标注「必填参数：—」，实测必填 travelId（漏标）"))),
            ScfyEndpoint.available("travel_image", "旅游", "/show/travel", "/getTravelImageUrl",
                    "查某条线路下某一类对象的图片地址（含图片名）。",
                    List.of(new ScfyParam("travelId", true, "string", "线路 id", null, null, null),
                            new ScfyParam("type", true, "string",
                                    "图片对象类型：2=项目图片、3=体验基地图片",
                                    List.of("2", "3"), "2",
                                    "文档未给取值。实测 type 实质必填：不传、或传 1/4/5 都返回空 imageList "
                                            + "（不报错）；type=2 返回该线路的项目图片（实测 155 条）、"
                                            + "type=3 返回体验基地图片（实测 9 条），且不同 travelId 返回不同结果"))),
            ScfyEndpoint.available("travel_all_image", "旅游", "/show/travel", "/getAllTravelImageUrl",
                    "查某条线路的全部图片（实测可返回非空 imageList）。",
                    List.of(new ScfyParam("travelId", true, "string", "线路 id", null, null, null))),
            ScfyEndpoint.available("travel_details", "旅游", "/show/travel", "/getDetailsData",
                    "查线路中某条数据的详情。",
                    List.of(new ScfyParam("type", true, "string", "对象类型编码", null, "1",
                                    "与保护区同名的 getDetailsData 返回结构完全一致；实测 type=1/5 有数据、"
                                            + "2/3/4 返回空对象 {} 且 code=0，取值含义文档未说明"),
                            new ScfyParam("dataId", true, "string", "对象 id", null, "1", null))),
            ScfyEndpoint.available("travel_nmch_base", "旅游", "/show/travel", "/getNmchBaseData",
                    "查非遗体验基地列表（旅游口径，实测 21 条，比保护区口径更全）。",
                    List.of()),
            ScfyEndpoint.available("travel_nmch_popup", "旅游", "/show/travel", "/getNmchBasePopupData",
                    "查非遗体验基地弹窗详情（旅游口径）。",
                    List.of(new ScfyParam("cityCode", true, "string",
                            "城市编码 city_code", null, "510100000000", null))),
            ScfyEndpoint.available("travel_tourist_county_list", "旅游", "/show/travel", "/getTouristCountyList",
                    "查非遗旅游重点县列表（旅游口径）。",
                    List.of()),
            ScfyEndpoint.available("travel_tourist_county_data", "旅游", "/show/travel", "/getTouristCountyData",
                    "查某个县/市州的非遗资源汇总（旅游口径）。"
                            + "area 收行政区划编码，编码可由 travel_tourist_county_list 取得。",
                    List.of(areaCode())),

            // ---------- 2026-11-20 新增：公网域名 + /show/* 抽样可用（docs/90）----------
            // 只接入「code=0 且确有数据」的只读接口；缓存读写、重复 shopv2、
            // 公网上无数据的影像明细/抢救性记录一律不接（理由见 docs/90）。
            ScfyEndpoint.mcpOnly("project_inheritor_count_by_area", "项目", "/show/project",
                    "/getProjectInhreirotCountByArea",
                    "按市州查非遗项目与传承人的分等级数量（国家级/省级/市级/县级）。"
                            + "注意：本接口的**传承人**口径与 scfy_inheritor_count_by_area 不一致"
                            + "（泸州：本接口 国8/省79/市29，另一接口 国2/省63/市29），"
                            + "「有多少传承人」请用 scfy_inheritor_count_by_area，本接口只在要**项目数**时用。",
                    List.of(new ScfyParam("name", false, "string",
                            "市州名（如 泸州市）；不传返回全省汇总", null, "泸州市",
                            "公网实测传区县名（古蔺县）返回 code=3 业务错误；"
                                    + "查县域名额请用 travel_tourist_county_data / eco_tourist_county_data。"
                                    + "传承人数与 getAreaInheritorData 口径不同，不要混用或相加")),
                    "2026-11-20 公网抽样：name=泸州市 返回 9 档真实计数；不传返回全省计数。"),

            // 影像展（/show/image）—— 统计类接口公网有真实数据
            ScfyEndpoint.mcpOnly("image_category_stats", "影像展", "/show/image", "/categoryPieChart",
                    "查影像展影像总数与项目门类分布（饼图），可限定市州。",
                    List.of(cityName(false), imageType()), PUBLIC_IMAGE_NOTE),
            ScfyEndpoint.mcpOnly("image_city_collect_stats", "影像展", "/show/image", "/cityCollectStatistics",
                    "查影像展各市州征集影像数量排行。",
                    List.of(imageType(), limitNum()), PUBLIC_IMAGE_NOTE),
            ScfyEndpoint.mcpOnly("image_inheritor_project_stats", "影像展", "/show/image", "/inheritorAndProject",
                    "查影像展涉及的传承人/项目数量、展播播放量与影像总时长，可限定市州。",
                    List.of(cityName(false), imageType()), PUBLIC_IMAGE_NOTE),
            ScfyEndpoint.mcpOnly("image_net_platform_stats", "影像展", "/show/image", "/netPlatformStatistics",
                    "查影像展网络平台播放量排行。",
                    List.of(cityName(false), imageType()), PUBLIC_IMAGE_NOTE),
            ScfyEndpoint.mcpOnly("image_tv_platform_stats", "影像展", "/show/image", "/tvPlatformStatistics",
                    "查影像展 TV 平台播放量排行。",
                    List.of(cityName(false), imageType()), PUBLIC_IMAGE_NOTE),
            ScfyEndpoint.mcpOnly("image_platform_play", "影像展", "/show/image", "/platformPlay",
                    "查影像展总播放量（单个数值）。",
                    List.of(cityName(false), imageType()), PUBLIC_IMAGE_NOTE),
            ScfyEndpoint.mcpOnly("image_report_unit_stats", "影像展", "/show/image", "/reportUnitStatistics",
                    "查影像展影像报送单位排行。",
                    List.of(imageType(), limitNum()), PUBLIC_IMAGE_NOTE),
            ScfyEndpoint.mcpOnly("image_stat_list", "影像展", "/show/image", "/statisticalList",
                    "查影像展统计列表（按市州），可限定市州。",
                    List.of(cityName(false), imageType()), PUBLIC_IMAGE_NOTE),

            // 品牌活动（/show/acivity）
            ScfyEndpoint.mcpOnly("heritage_activity_by_year", "品牌活动", "/show/acivity", "/getHeritageData",
                    "查某年文化遗产日活动的活动数、参与项目/传承人数、销售额等。",
                    List.of(new ScfyParam("year", false, "string",
                            "年份（如 2023）；不传返回当前已发布年度", null, "2023", null)),
                    "返回 description 是 HTML 富文本，回答时应提取纯文本要点，不要原样输出标签。"),
            ScfyEndpoint.mcpOnly("heritage_activity_years", "品牌活动", "/show/acivity", "/getHeritageYearList",
                    "查已有文化遗产日数据的年份列表，作为按年查询的入口。",
                    List.of(topNum()), "2026-11-20 公网抽样返回 2023/2022/2021/2020。"),

            // 舆情（/show/opinion）—— 只接公网确有数据的两项，缓存类接口不接
            ScfyEndpoint.mcpOnly("opinion_top_keywords", "舆情", "/show/opinion", "/getTopKey",
                    "查非遗网络舆情热门关键词排行。",
                    List.of(new ScfyParam("showUser", false, "boolean",
                            "是否展示用户维度，缺省 false", null, "false", null), topNum()),
                    PUBLIC_OPINION_NOTE),
            ScfyEndpoint.mcpOnly("opinion_top_cities", "舆情", "/show/opinion", "/getTopNumCity",
                    "查非遗网络舆情数量最多的市州排行。",
                    List.of(topNum()), PUBLIC_OPINION_NOTE),

            // 工坊补充（/show/shop）
            ScfyEndpoint.mcpOnly("health_base_list", "工坊", "/show/shop", "/healthDemonstrationBaseList",
                    "查中医药健康旅游示范基地列表（名称、地址、所在市州）。",
                    List.of(pageNum(), pageSize()), "2026-11-20 公网抽样 totalCount=10，非空。"),

            // ==================== 2026-12-06 新增：api-docs 探测 + 双环境复测（docs/106）====================
            // 四个此前完全空白的领域：传习设施 / 抢救性记录 / 影像明细 / 项目统计环形。
            // 全部经内网 192.168.0.205:16060 与公网 szbhpt.tsichuan.com 双环境用真实 id 复测，
            // 两条链路都返回真实数据才接入；内网数据普遍更全（见各条 note）。
            // 探测脚本可重跑：scripts/_probe_scfy_*.py。

            // ---------- 传习设施（/show/learningFacilities）----------
            // 该组接口无需任何参数即可返回全省数据。reportPeriod 参数一律 500，故意不暴露。
            ScfyEndpoint.mcpOnly("learning_facilities_num", "传习设施", "/show/learningFacilities",
                    "/getLearningFacilitiesNum",
                    "查全省非遗传习设施总量（示范经典/传习所/传习基地/体验基地/非遗工坊等分项与合计），"
                            + "回答「四川有多少传习设施」。",
                    List.of(),
                    "2026-12-06 双环境实测无参可用：返回 sfjd/cxs/cxjd/tyjd/fygftj/szfyg/all 七项，"
                            + "all=124200。" + DEPRECATED_REPORT_PERIOD),
            ScfyEndpoint.mcpOnly("learning_facilities_area_count", "传习设施", "/show/learningFacilities",
                    "/getLearningFacilitiesAreaCountList",
                    "查 21 个市州的非遗传习设施分项数量，回答「哪个市州传习设施最多」。",
                    List.of(),
                    "2026-12-06 双环境实测无参可用：返回 21 个市州 × 6 个分项（如成都 "
                            + "sfjd=5/cxs=6/cxjd=1/tyjd=29/fygftj=130）。" + DEPRECATED_REPORT_PERIOD),

            // ---------- 抢救性记录（/show/rescue）----------
            // 抢救性记录 = 对高龄传承人的数字化抢救，是此前完全没有覆盖的领域。
            ScfyEndpoint.mcpOnly("rescue_num", "抢救性记录", "/show/rescue", "/getRescueNum",
                    "查抢救性记录的国家级/省级数量，回答「四川抢救性记录做了多少」。",
                    List.of(),
                    "2026-12-06 双环境实测无参可用：province_total=211、country_total=46。"
                            + DEPRECATED_REPORT_PERIOD),
            ScfyEndpoint.mcpOnly("rescue_record_type_list", "抢救性记录", "/show/rescue", "/getRecordTypeList",
                    "查抢救性记录按项目门类的数量分布（曲艺/民俗等），回答「哪类非遗抢救性记录最多」。",
                    List.of(),
                    "2026-12-06 双环境实测无参可用：返回 10 个门类，含 province_value/country_value 两档。"),
            ScfyEndpoint.mcpOnly("rescue_people_and_fund", "抢救性记录", "/show/rescue",
                    "/getRecordPeopleAndFundList",
                    "查各市州抢救性记录的传承人数与投入经费，回答「哪个市州投入最多」。",
                    List.of(),
                    "2026-12-06 双环境实测无参可用：返回 24 条（市州 + 区县），含 "
                            + "people_num_province/country 与 fund_province/country。"),
            ScfyEndpoint.mcpOnly("rescue_object_data", "抢救性记录", "/show/rescue", "/getRecordObjectData",
                    "查被抢救传承人的民族/年龄段/性别分布，回答「被抢救的传承人是什么结构」。",
                    List.of(),
                    "2026-12-06 双环境实测无参可用：返回 recordNationList（58 条民族）、"
                            + "recordAgeList（7 个年龄段）、recordGenderList（2 条）。"),
            ScfyEndpoint.mcpOnly("rescue_outcome_list", "抢救性记录", "/show/rescue", "/getOutComeList",
                    "查抢救性记录成果排行（按传承人姓名与成果数量），回答「谁的抢救成果最多」。",
                    List.of(),
                    "2026-12-06 双环境实测无参可用：返回 10 条 name+num（如 汪国芳 3.98）。"),

            // ---------- 影像明细（/show/image，按 videoId 下钻）----------
            // 此前只接了影像展的统计类接口；这三项是「某一条影像的明细」，需要 videoId。
            // videoId 取自已接入的 image_stat_list 的 dataList[].id。
            ScfyEndpoint.mcpOnly("image_video_inheritor_info", "影像展", "/show/image", "/inheritorInfo",
                    "查某条非遗影像的详情（影像名、门类、所属市州/区县、涉及项目与传承人、"
                            + "格式、分辨率、时长、报送单位）。需先由 image_stat_list 拿到 videoId。",
                    List.of(videoId()),
                    "2026-12-06 双环境实测 videoId=1000002 返回完整 15 个字段"
                            + "（videoName=白玉-藏刀锻造）。不传或传 id 均 code=500。"),
            ScfyEndpoint.mcpOnly("image_video_platform_list", "影像展", "/show/image", "/platformList",
                    "查某条非遗影像在各播出平台的上线情况（平台名、状态、类型、链接）。",
                    List.of(videoId()),
                    "2026-12-06 双环境实测 videoId=1000002 返回 10 个平台（含 广电TV/电信IPTV 等）。"),
            ScfyEndpoint.mcpOnly("image_video_platform_stats", "影像展", "/show/image", "/platformStatistical",
                    "查某条非遗影像的 TV/网络播放量与总播放量。",
                    List.of(videoId()),
                    "2026-12-06 双环境实测 videoId=1000002：tvPlayData 2 条、netPlayData 8 条、playTotal=2978。"),

            // ---------- 保护区图片分页（/show/ecologicalArea）----------
            // 2026-12-06 实测推翻旧登记：pager.list 有真实图片行（旧结论说「没有任何数据列表字段」）。
            ScfyEndpoint.mcpOnly("eco_pager_image", "保护区", "/show/ecologicalArea", "/getPagerTravelImageUrl",
                    "查某个文化生态保护区内资源的图片分页列表（含资源名、资源 id、图片地址、所属区县），"
                            + "回答「这个保护区有哪些图片」。需先由 eco_area_top_list 拿到 ecologicalAreaId。",
                    List.of(new ScfyParam("ecologicalAreaId", true, "string",
                            "保护区 id，取自 eco_area_top_list 的 areasTopFewList[].ecologicalarea_id",
                            null, "5f199a336e2e44efab9c5541f4138fe9",
                            "实测必填（文档漏标）：不传返回 code=500 "
                                    + "「Required String parameter 'ecologicalAreaId' is not present」")),
                    "2026-12-06 双环境实测推翻 2026-11-20 的废弃登记：pager.list 有真实图片行"
                            + "（内网 totalCount=105 / 公网 55），字段含 data_name/data_id/image_url/"
                            + "area_short_name/type。**分页与类型参数全部被忽略**：实测传 pageNum=2、"
                            + "pageSize=50、type=1/2/3、imageType=2 均恒返回 pageNumber=1 / pageSize=5，"
                            + "故契约只暴露 ecologicalAreaId —— 暴露无效参数会让模型以为翻页生效了。"),
            // ---------- 中医药基地详情（/show/shop）----------
            ScfyEndpoint.mcpOnly("health_base_detail", "工坊", "/show/shop",
                    "/healthDemonstrationBaseDetail",
                    "查单个中医药健康旅游示范基地的详情（名称、等级、经纬度、类型、所在市州、"
                            + "详情条目）。需先由 health_base_list 拿到 addrId。",
                    List.of(addrId()),
                    "2026-12-06 双环境实测 addrId=1 返回 天府红谷·耕读桃源（含 detail 3 条）、"
                            + "addrId=2 返回 中国苍溪药文化博览园。传 id 或不传均 code=500。"),

            // ---------- 项目统计环形（/nmch/projectStatistics）----------
            // 注意这组接口前缀不是 /show/*，且回包没有 code 字段（成功即 data 直出）。
            // area 必填且接受「四川省」；市州必须简称。
            ScfyEndpoint.mcpOnly("inheritor_type_circular", "项目统计", "/nmch/projectStatistics",
                    "/getInheritorTypeCircular",
                    "查指定市州（或全省）统计口径下的传承人档案行"
                            + "（姓名、性别、民族、出生年月、从业门类、关联项目、保护单位、区县、批次），"
                            + "回答「这个市州纳统的传承人有哪些」。",
                    List.of(circularArea()),
                    "2026-12-06 双环境实测：成都市 11 条 / 甘孜州 28 / 阿坝州 24 / 凉山州 21 / 全省 139。"
                            + "**内网比公网全**（成都内网 11 vs 公网 5）。"
                            + "注意本接口返回的是**传承人档案行**（含 id_card/telephone/address 等个人字段，"
                            + "由 MCP hub 统一脱敏），不是项目清单；`name` 字段恒为「类别」、不具区分意义。"
                            + "要查名录项目清单请用 nmch_project_type_circular_info_list。"
                            + "**每行含数千字的项目简介长文，单次全量调用可达 20 万字符** —— "
                            + "问「有哪些」类问题请优先用分页版的 inheritor_type_circular_info_list。"),
            ScfyEndpoint.mcpOnly("inheritor_type_circular_info_list", "项目统计", "/nmch/projectStatistics",
                    "/getInheritorTypeCircularInfoList",
                    "查指定市州（或全省）统计口径下的传承人明细分页列表"
                            + "（传承人姓名、门类、关联项目、所属区县、录入年份、批次）。",
                    List.of(circularArea(), pageNum(), pageSize()),
                    "2026-12-06 双环境实测：成都市 total=11、甘孜州 28、全省 139；"
                            + "分页参数生效（pageSize=3 时返回 3 条）。内网比公网全（成都内网 11 vs 公网 5）。"),
            ScfyEndpoint.mcpOnly("nmch_project_type_circular_info_list", "项目统计", "/nmch/projectStatistics",
                    "/getNmchProjectTypeCircularInfoList",
                    "查指定市州（或全省）的非遗名录项目明细分页列表"
                            + "（项目名、门类、编号、批次、保护单位、所属区县），"
                            + "回答「这个市州有哪些名录项目」。这是查名录项目最全的入口。",
                    List.of(circularArea(), pageNum(), pageSize()),
                    "2026-12-06 双环境实测：成都市 total=160、甘孜州 40、阿坝州 79、全省 494；"
                            + "分页参数生效。**本接口是 getNmchProjectTypeCircular 的可用替代** —— "
                            + "后者各种 area 组合恒 total=0（见废弃清单）。"),

            // ==================== 废弃项（登记原因，不注册为工具）====================

            ScfyEndpoint.deprecated("deprecated_shop_data_type_scale", "工坊(废弃)", "/show/data", "/shopTypeScale",
                    "工坊类型规模统计", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shop_data_left_rect", "工坊(废弃)", "/show/data", "/leftRectScale",
                    "工坊左区矩形统计", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shop_data_left_bar", "工坊(废弃)", "/show/data", "/leftBarScale",
                    "工坊左区柱状统计", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shop_data_right_map", "工坊(废弃)", "/show/data", "/rightMapDistribution",
                    "工坊地图分布", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shop_data_detail", "工坊(废弃)", "/show/data", "/shopDetail/{id}",
                    "工坊详情（路径参数版）", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shop_data_infos", "工坊(废弃)", "/show/data", "/shopInfos",
                    "工坊列表（data 口径）", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shop_data_sale_stat", "工坊(废弃)", "/show/data", "/saleStat",
                    "工坊销售统计", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shop_data_plat_sale", "工坊(废弃)", "/show/data", "/platSaleStat",
                    "工坊平台销售统计", DEPRECATED_SHOP_DATA),
            ScfyEndpoint.deprecated("deprecated_shopv2_table", "工坊v2(废弃)", "/show/shopv2", "/shopTable",
                    "工坊列表 v2", DEPRECATED_SHOPS_V2),
            ScfyEndpoint.deprecated("deprecated_shopv2_pie", "工坊v2(废弃)", "/show/shopv2", "/pieChartAndStores",
                    "工坊饼图 v2", DEPRECATED_SHOPS_V2),
            ScfyEndpoint.deprecated("deprecated_eco_area_image", "保护区(废弃)", "/show/ecologicalArea",
                    "/getEcologicalAreaImageUrl",
                    "保护区指定对象图片",
                    "type 取值语义至今无文档说明，且数据量极小，不足以支撑「按 type 取图」这个能力。"
                            + "2026-12-06 双环境实测**推翻了 2026-11-20 的旧结论**：不再出现 "
                            + "code=500「Incorrect result size: expected 1, actual 0」，"
                            + "而是 type=1/2/4/5 返回空 imageList、type=3 返回 1 条（调用成功 code=0）。"
                            + "上游显然修过这个缺陷，但 type 仍无文档、数据仍只有 1 条，"
                            + "维持不接入 —— 图片需求请改用 eco_all_image（7 条）或 eco_pager_image（105 条）。"),
            // 2026-12-06：原 deprecated_eco_pager_image（getPagerTravelImageUrl）已从废弃清单移出并接入为
            // eco_pager_image —— 实测 pager.list 有真实图片行（内网 105 / 公网 55），旧结论「没有任何数据列表字段」失效。
            // 这里不再保留该废弃项，避免同一个接口在清单里既是可用又是废弃。

            // ---------- 2026-12-06 新增废弃项 ----------
            ScfyEndpoint.deprecated("deprecated_nmch_project_type_circular", "项目统计(废弃)",
                    "/nmch/projectStatistics", "/getNmchProjectTypeCircular",
                    "非遗名录项目环形统计", DEPRECATED_NMCH_PROJECT_CIRCULAR),
            ScfyEndpoint.deprecated("deprecated_show_image_list", "影像展(废弃)", "/show/image",
                    "/getShowImageList", "影像展播影像明细分页", DEPRECATED_SHOW_IMAGE_LIST),
            ScfyEndpoint.deprecated("deprecated_opinion_data", "舆情(废弃)", "/show/opinion",
                    "/opinionData", "舆情正负面统计", DEPRECATED_OPINION_EMPTY),
            ScfyEndpoint.deprecated("deprecated_opinion_volume_trend", "舆情(废弃)", "/show/opinion",
                    "/opinionVolumeTrend", "舆情声量趋势", DEPRECATED_OPINION_EMPTY),
            ScfyEndpoint.deprecated("deprecated_opinion_warn_data", "舆情(废弃)", "/show/opinion",
                    "/opinionWarnData", "舆情预警数据", DEPRECATED_OPINION_EMPTY),
            ScfyEndpoint.deprecated("deprecated_opinion_origin_map", "舆情(废弃)", "/show/opinion",
                    "/originMap", "舆情来源地分布", DEPRECATED_OPINION_EMPTY),
            ScfyEndpoint.deprecated("deprecated_opinion_proportion_media", "舆情(废弃)", "/show/opinion",
                    "/proportionMedia", "舆情媒体占比", DEPRECATED_OPINION_EMPTY)
    );

    private static final Map<String, ScfyEndpoint> BY_ID =
            ALL.stream().collect(Collectors.toUnmodifiableMap(ScfyEndpoint::id, Function.identity()));

    /** 全部契约（含废弃）。 */
    public static List<ScfyEndpoint> all() {
        return ALL;
    }

    /** 可用接口 —— 工具注册与测试矩阵都以此为准。 */
    public static List<ScfyEndpoint> available() {
        return ALL.stream().filter(ScfyEndpoint::available).toList();
    }

    /** 可在 MCP hub 暴露的可用接口（含仅 MCP 的 14 个新增接口）。 */
    public static List<ScfyEndpoint> mcpAvailable() {
        return ALL.stream().filter(ScfyEndpoint::mcpAvailable).toList();
    }

    /** 仅 MCP 暴露、没有 Java @AiosTool 的接口。 */
    public static List<ScfyEndpoint> mcpOnly() {
        return ALL.stream().filter(e -> e.status() == ScfyEndpoint.Status.MCP_ONLY).toList();
    }

    /** 废弃接口（含原因），用于生成「为什么没接入」清单。 */
    public static List<ScfyEndpoint> deprecated() {
        return ALL.stream().filter(e -> e.status() == ScfyEndpoint.Status.DEPRECATED).toList();
    }

    public static ScfyEndpoint byId(String id) {
        return BY_ID.get(id);
    }

    public static long availableCount() {
        return available().size();
    }

    /** MCP 工具目录数量：55 个 Java+ MCP 接口 + 29 个仅 MCP 接口。 */
    public static long mcpAvailableCount() {
        return mcpAvailable().size();
    }
}
