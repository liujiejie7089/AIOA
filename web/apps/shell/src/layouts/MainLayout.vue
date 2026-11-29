<template>
  <el-container class="layout">
    <el-header class="layout-header" height="56px">
      <div class="brand">
        <el-icon class="brand-icon"><Platform /></el-icon>
        <span class="brand-text">AIOS 智能办公基座</span>
      </div>
      <div class="header-right">
        <!--
          作用域选择器（两级联动）：
            · 平台管理员：先选租户（跨租户运维），再选该租户下的机构；
            · 租户管理员：租户是硬边界，只出机构下拉（本租户全部机构）；
            · 机构成员：机构硬绑定，只显示一个只读标签。
          两者都由 scope 全局态 + 声明式注入表统一驱动（见 api/tenantScope.ts）。
        -->
        <el-select
          v-if="showTenantMenu && canSwitchTenant"
          :model-value="currentTenantId"
          size="small"
          class="tenant-pick"
          placeholder="选择租户"
          @change="onTenantChange"
        >
          <el-option
            v-for="t in tenantOptions"
            :key="t.id"
            :label="`${t.name}（机构 ${t.institutionCount ?? 0}）`"
            :value="t.id"
          />
        </el-select>
        <el-select
          v-if="showInstitutionPick"
          :model-value="currentInstitutionId"
          size="small"
          class="tenant-pick"
          placeholder="选择机构"
          @change="onInstitutionChange"
        >
          <el-option
            v-for="i in institutionOptions"
            :key="i.id"
            :label="i.name ? `${i.name}（${i.code || i.id}）` : `机构 ${i.id}`"
            :value="i.id"
          />
        </el-select>
        <el-tag
          v-else-if="institutionScopeLoaded && institutionScopeKind === 'ORG'"
          size="small"
          type="success"
          effect="plain"
        >
          {{ currentInstitutionName }}
        </el-tag>
        <el-tag v-else-if="showTenantMenu && tenantScopeLoaded" size="small" type="success" effect="plain">
          {{ currentTenantName || auth.tenantName }}
        </el-tag>
        <el-tag v-else size="small" type="info" effect="plain">{{ auth.tenantName }}</el-tag>
        <!--
          消息铃铛（审批通知的**全局可见入口**）：
          后端在审批提交/审批完成时已落 notification 行，但新版「首页」没有任何通知表面
          （菜单里的「消息中心」要主动点进去才看得到，且页内不轮询）⇒ 管理员停留在首页时
          表现为「收不到审批通知」。这里补上未读角标 + 30s 轮询，与消息中心同一接口。
        -->
        <el-badge
          :value="noticeUnread > 99 ? '99+' : noticeUnread"
          :hidden="noticeUnread <= 0"
          class="notice-bell"
        >
          <el-button text circle title="消息中心" @click="goNotifications">
            <el-icon :size="17"><Bell /></el-icon>
          </el-button>
        </el-badge>
        <el-button type="primary" plain size="small" @click="assistant.openDrawer()">
          <el-icon><ChatDotRound /></el-icon>
          <span style="margin-left: 4px">AI 助手</span>
        </el-button>
        <el-dropdown @command="onCommand">
          <span class="user">
            <el-avatar :size="26">{{ initial }}</el-avatar>
            <span class="user-name">{{ auth.displayName }}</span>
            <el-icon><ArrowDown /></el-icon>
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="profile">个人信息</el-dropdown-item>
              <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </el-header>

    <el-container class="layout-body">
      <el-aside class="layout-aside" :width="collapsed ? '64px' : '200px'">
        <el-menu
          class="layout-menu"
          :default-active="menuActive"
          :default-openeds="initialOpenedGroups"
          :collapse="collapsed"
          router
        >
          <!--
            ===== 一级平铺：日常高频，人人都有 =====
            首页 / 我的应用 / 审批中心 / 知识库 / 消息中心 / 模型账号 / 组织与员工
            —— 使用频次最高、且多数角色都要用，保持一级直达，避免「点两次才能进」。
            其中「知识库」下的「主动缓存」是低频运维项，随本组一并展开即可，不再单占一级。
          -->
          <el-menu-item index="/home">
            <el-icon><HomeFilled /></el-icon>
            <template #title>首页</template>
          </el-menu-item>
          <el-sub-menu v-if="apps.menuItems.length" index="apps">
            <template #title>
              <el-icon><Grid /></el-icon>
              <span>我的应用</span>
            </template>
            <el-menu-item v-for="item in apps.menuItems" :key="item.appCode" :index="`/app/${item.appCode}`">
              <template #title>{{ item.appName }}</template>
            </el-menu-item>
          </el-sub-menu>
          <!--
            审批中心：菜单右上角红点 = 「待我处理」条数。
            口径与后端 /workflow/tasks?scope=todo 一致（指派给我 + 已轮到我这一级的 PENDING 节点），
            只取计数不下发明细（见 api/resource.ts workflowTodoSummary）。
          -->
          <el-menu-item index="/approvals" style="position: relative">
            <el-icon><Tickets /></el-icon>
            <template #title>审批中心</template>
            <span
              v-if="todoCount > 0"
              :title="`${todoCount} 条待你处理`"
              style="
                position: absolute;
                right: 10px;
                top: 50%;
                transform: translateY(-50%);
                min-width: 16px;
                height: 16px;
                line-height: 16px;
                padding: 0 4px;
                border-radius: 8px;
                background: #e24b4a;
                color: #fff;
                font-size: 11px;
                text-align: center;
              "
              >{{ collapsed ? '' : todoCount > 99 ? '99+' : todoCount }}</span
            >
          </el-menu-item>
          <!--
            知识库：原「知识库」+「主动缓存」两条一级项合并为一组。
            主动缓存是知识库的三方接入同步任务，与知识库同域；平铺成两条一级项
            既重复又多占一行。收进本组后默认展开，两个入口仍在一级视野内。
            路由 index 不变（/kb、/kb/sync），深链 /kb 时本组自动展开。
          -->
          <el-sub-menu index="kb">
            <template #title>
              <el-icon><Collection /></el-icon>
              <span>知识库</span>
            </template>
            <el-menu-item index="/kb">知识库</el-menu-item>
            <el-menu-item index="/kb/sync">主动缓存</el-menu-item>
          </el-sub-menu>
          <!--
            消息中心（V5x）：对所有已登录角色可见（人人都要看自己的通知），
            故不加 v-if 守卫。通道配置 / 投递记录两个页签由页内 isTenantAdmin 收起，
            菜单 / 路由 meta / 后端三层同源（均不限制角色）。
          -->
          <el-menu-item index="/notifications">
            <el-icon><Bell /></el-icon>
            <template #title>消息中心</template>
          </el-menu-item>
          <!--
            模型账号（docs/71）：路由 meta 无 allowRoles（人人都要管自己的模型 Key 与用量），
            但原菜单挂在仅管理员可见的「运营管理」组里 —— 普通成员路由能进、菜单却找不到。
            现提升为一级项、与「消息中心」同级，让「权限可达」与「入口可见」一致。
            路由与后端权限一字未改。
          -->
          <el-menu-item index="/model-accounts">
            <el-icon><Key /></el-icon>
            <template #title>模型账号</template>
          </el-menu-item>

          <!--
            ===== 以下按「功能相近程度」收进子菜单 =====
            原先是 21 个一级项平铺（含 2 个既有子菜单），菜单上下溢出 1074px、
            必须整页滚动才能看到最后几项。现按域聚合为 7 个组：

              · 知识库     —— 资料检索 + 主动缓存（原两条一级项，同域合并）
              · 智能服务   —— AI 能力载体的定义与接入（数字员工/专家/表单/业务系统/连接器）
              · 成果与项目 —— 平台产出物（成果沉淀 + 项目管理 + 代码入库）
              · 运营管理   —— 用量与成本（经营数据 / 配额 / 计费）
              · 租户与机构 —— 租户级组织与费用（机构/入驻/授权/分摊）
              · 权限与安全 —— 权限与审核治理域（角色/审批流/审计/成员账号/审核记录/内容审核）
              · 系统配置   —— 平台运行配置域（系统参数/仓库/机构参数/功能/模型）

            「组织与员工」为一级项（页内页签含组织与部门 / 人员管理）；
            「模型账号」为一级项（人人可见，管自己的模型 Key）；
            原「平台管理」单子项组已撤销，「内容审核」并入「权限与安全」审核域。

            每个组的可见性 = 其子项可见性的「或」，子项各自仍带原来的 RBAC 守卫；
            路由 index 与 router/index.ts 完全不变（三层同源不受影响）。
          -->

          <!-- 智能服务：数字员工 / 专家配置 / 业务工具 / 业务系统 -->
          <el-sub-menu v-if="showWorkerMenu || showExpertMenu || showTenantMenu" index="svc">
            <template #title>
              <el-icon><Cpu /></el-icon>
              <span>智能服务</span>
            </template>
            <!-- 创建/管理归属：系统管理员 / 租户管理员 / 企业管理员 / 部门负责人 -->
            <el-menu-item v-if="showWorkerMenu" index="/workers">数字员工</el-menu-item>
            <!-- 数字人授权：按部门开席位、按岗位授权（席位吃资源池专家座席） -->
            <el-menu-item v-if="showWorkerMenu" index="/workers/grants">数字人授权</el-menu-item>
            <!-- 专家创建/配置：系统管理员 / 租户管理员 / 企业管理员（不含部门负责人） -->
            <el-menu-item v-if="showExpertMenu" index="/experts">专家配置</el-menu-item>
            <!-- 2026-11-05 按用户要求下线「业务工具」菜单：工具清单是给**智能体**用的，
                 让管理员在页面里逐个点「测试执行」既不是日常工作，也容易误触发写操作。
                 路由本身保留（直连 /tools 仍可排障），只是不再出现在侧边栏。 -->
            <el-menu-item v-if="showTenantMenu" index="/biz-systems">业务系统</el-menu-item>
            <!-- 表单设计器（docs/52 P1）：与路由 meta.allowRoles、后端 PermissionCatalog.FORM_MANAGE（form:manage）共用 FORM_MANAGER_ROLES。 -->
            <el-menu-item v-if="showFormMenu" index="/forms">表单设计器</el-menu-item>
            <!--
              连接器配置：租户接入外部能力（MCP）的开关与凭证，属「能力接入」域，
              原挂在「运营管理」（经营数据/配额/计费）下归属错位，现移入本组。
              守卫沿用 showTenantMenu，与路由 meta.allowRoles=TENANT_SCOPE_ROLES 同源，可见集合不变。
            -->
            <el-menu-item v-if="showTenantMenu" index="/connector-configs">连接器配置</el-menu-item>
            <!-- 平台管理员把专项连接器指定给租户（V120 / docs/106）：与租户自己的接入开关分工不同。 -->
            <el-menu-item v-if="isPlatformAdmin" index="/connector-grants">连接器授权</el-menu-item>
          </el-sub-menu>

          <!-- 成果与项目：成果沉淀 + 项目管理 -->
          <el-sub-menu v-if="showTenantMenu || showPmMenu" index="output">
            <template #title>
              <el-icon><FolderOpened /></el-icon>
              <span>成果与项目</span>
            </template>
            <el-menu-item v-if="showTenantMenu" index="/results">成果沉淀</el-menu-item>
            <!--
              项目管理（PM，V71）：菜单 / 路由 meta.allowRoles / 后端 PermissionCatalog
              三处共用 PM_VIEW_ROLES —— 可见边界由后端数据范围 + 项目内角色收紧。

              ★ 2026-10-03：原「项目与仓库」（V48 Gitee 联动）**已不再是独立一级菜单**。
              代码仓库本就属于「开发项目」的一部分，独立菜单与「项目管理」重复且会让用户
              以为存在两套仓库入口。现在拆成两处（都不再是「浏览仓库」的重复入口）：
                · 日常使用 → 「项目管理 → 开发项目 → 代码仓库」页签（PmProjectDetailView），
                  业务项目**不渲染**该页签（BR-01）；
                · 租户级配置（企业初始化 / 组织 / 令牌 / 校准）→ 「系统配置 → 仓库配置」
                  （/settings/repo-config，页内按租户管理员门控）。
              旧路径 /gitee/projects（全量总览）仍保留、但不进菜单：由开发项目的
              「代码仓库」页签提供入口，既有的深链与两个 V48/V50 哨兵继续可用。
            -->
            <el-menu-item v-if="showPmMenu" index="/pm/projects">项目管理</el-menu-item>
            <!-- 代码自动入库：webhook 入库任务统计 + 提交级入库记录（只对开发项目有意义） -->
            <el-menu-item v-if="showPmMenu" index="/pm/code-sync">代码入库</el-menu-item>
          </el-sub-menu>

          <!-- 运营管理：经营数据 / 配额管理 -->
          <el-sub-menu v-if="showTenantMenu" index="ops">
            <template #title>
              <el-icon><DataAnalysis /></el-icon>
              <span>运营管理</span>
            </template>
            <el-menu-item index="/kpi">经营数据</el-menu-item>
            <el-menu-item index="/quotas">配额管理</el-menu-item>
            <!-- 计费与用量：计量明细 / 四维统计 / 配额与预警 -->
            <el-menu-item index="/billing">计费与用量</el-menu-item>
            <!--
              模型账号已提升为一级项（人人可见）、连接器配置已移入「智能服务」；
              本组收缩为纯粹的「经营数据 / 配额 / 计费」运营域，不再混入账号与能力接入。
            -->
          </el-sub-menu>

          <!-- 租户与机构：仅平台管理员 / 租户管理员可见 -->
          <el-sub-menu v-if="showTenantMenu" index="tenant">
            <template #title>
              <el-icon><OfficeBuilding /></el-icon>
              <span>租户与机构</span>
            </template>
            <!--
              「租户管理」归入本组（它管的就是租户这一层的实体，与机构/入驻/授权/分摊同域），
              原先挂在「平台管理」下属于归类错位。

              ⚠️ 组可见 ≠ 子项可见：本组对租户管理员也渲染（TENANT_SCOPE_ROLES 含 ROLE_TENANT_ADMIN），
              而 /tenants 路由 meta.minTier='platform'。若不给子项守卫，租户管理员会看到
              「租户管理」却点不动或被路由重定向 —— 典型的「能见点不开」。故子项必须带 v-if。
            -->
            <el-menu-item v-if="isPlatformAdmin" index="/tenants">
              <template #title>租户管理</template>
            </el-menu-item>
            <el-menu-item index="/institutions">
              <template #title>机构管理</template>
            </el-menu-item>
            <el-menu-item index="/onboarding">
              <template #title>入驻进度</template>
            </el-menu-item>
            <el-menu-item index="/resource-grants">
              <template #title>资源授权</template>
            </el-menu-item>
            <el-menu-item index="/cost-alloc">
              <template #title>费用分摊</template>
            </el-menu-item>
          </el-sub-menu>

          <!--
            组织与员工（组织人事域）：**一级菜单，不再带二级子项**。

            原形态是一个 `el-sub-menu`，里面装「组织与部门」+「人员管理」两个子项 ——
            用户明确要求「二级菜单不需要，只保留组织与员工」。两者本来就是同一页
            （`OrgAdminView.vue` 的两个页签），拆成两条菜单项等于同一个入口出现两次。
            现在只留一条一级项，落地点仍是 `/org-structure`（页签「组织与部门」），
            点页内「人员管理」页签即到人员名册；旧深链 `/admin` 依旧可用，
            并把它高亮归并到本项（见 menuActive）。

            可见范围沿用 ORG_VIEW_ROLES（并集，含普通成员）；「人员管理」页签再按
            PERSONNEL_VIEW_ROLES 收口（页内判定，与路由 meta.allowRoles 同源）。
          -->
          <el-menu-item v-if="showOrgMenu" index="/org-structure">
            <el-icon><UserFilled /></el-icon>
            <template #title>组织与员工</template>
          </el-menu-item>

          <!--
            权限与安全（权限体系域，原「安全与治理」改名）：
            收进「角色 / 权限点」两块授权基线字典（仅平台管理员），它们与审批流配置、
            审计留痕、审核记录同属「规则与留痕」；原挂在组内的「系统参数」是运行配置
            而非治理规则，已迁往「系统配置」。

            组可见性 = 子项的或；子项各自保留原有 RBAC 守卫。
            TENANT_SCOPE_ROLES 含 ROLE_ADMIN，故平台管理员必然落在本组的可见范围内。
          -->
          <el-sub-menu v-if="showTenantMenu || showReviewRecordMenu" index="gov">
            <template #title>
              <el-icon><SetUp /></el-icon>
              <span>权限与安全</span>
            </template>
            <!--
              角色与权限点合并为一条入口（同一件事的两面：谁能做什么 / 有哪些动作），
              页内用页签切换。原独立菜单项「权限点」已撤，旧深链 /sys-permissions 保留为重定向。
            -->
            <el-menu-item v-if="isPlatformAdmin" index="/sys-roles">角色与权限</el-menu-item>
            <!--
              审批流配置（三期 C-02/A3-9）：租户端可视化配置各业务审批流的「知会对象」。
              可见范围与后端 /tenant/approval-flow-defs（requireTenantAdmin）一致 = TENANT_SCOPE_ROLES。
            -->
            <el-menu-item v-if="showTenantMenu" index="/approval-flows">审批流配置</el-menu-item>
            <el-menu-item v-if="showTenantMenu" index="/audit">操作审计</el-menu-item>
            <!--
              成员账号：自有 / 共享 / 公司三类**登录账号**分开管，可见范围与人员管理同源。
              原「账号管理」与一级项「模型账号」（模型 API Key）名称相近易混，改为「成员账号」以区分。
              路由 /accounts 与守卫不变。
            -->
            <el-menu-item v-if="showOrgMenu" index="/accounts">成员账号</el-menu-item>
            <!-- 审核记录（V36 需求④）：平台管理员看全量，租户管理员看本租户 -->
            <el-menu-item v-if="showReviewRecordMenu" index="/review-records">审核记录</el-menu-item>
            <!--
              内容审核（原「平台管理」组唯一子项）：与「审核记录」同属审核治理域
              （前者待审、后者已审历史），并入本组以消除只有一个子项的冗余分组。
              守卫沿用 isPlatformAdmin，与路由 meta.allowRoles=PLATFORM_ONLY_ROLES 同源。
            -->
            <el-menu-item v-if="isPlatformAdmin" index="/content-reviews">内容审核</el-menu-item>
          </el-sub-menu>

          <!--
            系统配置（平台运行配置域，新组）：
            「系统参数」原先挂在「安全与治理」下是历史错位 —— 它管的是运行参数，
            与「功能管理」（模块开关）、「模型管理」（大模型接入）同类，现合并为一组。

            租户管理员只看得到「系统参数」（路由 minTier=tenant），平台管理员三项全可见；
            组可见性取 showTenantMenu（TENANT_SCOPE_ROLES 含 ROLE_ADMIN，平台管理员已覆盖）。

            2026-10-03：新增「仓库配置」——原「项目与仓库」页里的**租户级配置**
            （企业初始化 / 组织 / 令牌 / 任务统计与校准）搬到这里。它属于运行配置域，
            不属于「成果与项目」；代码仓库的日常使用入口在「项目管理 → 开发项目」里。
            本项条件写 showGiteeMenu 是为了与路由 meta.allowRoles 共用同一常量
            （GITEE_VIEW_ROLES ⊇ TENANT_SCOPE_ROLES，故在本组内恒真，不改变可见集合）。

            2026-10-11（需求二 / docs/44 §2.4）：新增「机构参数（本机构）」——机构管理员
            此前整组被 showTenantMenu 挡住（TENANT_SCOPE_ROLES 不含 ROLE_ORG_ADMIN），看不到「系统配置」。
            现在组可见性放宽为「本组任一子项可见」（showTenantMenu || showOrgConfigMenu），
            「机构参数」单独用 showOrgConfigMenu 控制；机构管理员因此能进本组、但只看到「机构参数」
            一项（系统参数/仓库配置/功能管理/模型管理仍按各自守卫屏蔽），符合「不涉及对方权限的功能不得分配」。
          -->
          <el-sub-menu v-if="showTenantMenu || showOrgConfigMenu" index="syscfg">
            <template #title>
              <el-icon><Tools /></el-icon>
              <span>系统配置</span>
            </template>
            <el-menu-item v-if="showTenantMenu" index="/settings">系统参数</el-menu-item>
            <el-menu-item v-if="showGiteeMenu" index="/settings/repo-config">仓库配置</el-menu-item>
            <!-- 需求二：机构管理员仅此入口；页内与后端按调用者档位收窄（机构管理员只能改本机构）。 -->
            <el-menu-item v-if="showOrgConfigMenu" index="/settings/org-config">机构参数（本机构）</el-menu-item>
            <el-menu-item v-if="isPlatformAdmin" index="/sys-apps">功能管理</el-menu-item>
            <el-menu-item v-if="isPlatformAdmin" index="/sys-models">模型管理</el-menu-item>
          </el-sub-menu>

          <!--
            原「平台管理」组已撤销：其唯一子项「内容审核」并入「权限与安全」审核域，
            避免为单个入口保留一整个分组。平台级入口的可达性由子项守卫保证，不依赖分组。
          -->
        </el-menu>
      </el-aside>

      <el-main class="layout-main">
        <!--
          租户端页面按「当前租户」重新挂载：平台管理员切换租户后，
          机构/入驻/授权/分摊四个页面必须重新取数，否则会留着上一个租户的数据。
          作用域就绪前不放行子路由，避免首帧用「空租户」打一次注定为空的请求。

          sessionActive 是登出闸门：退出登录会先清空登录态，此时必须立即卸下当前页面，
          否则登录态清空会让 showTenantMenu 翻转、:key 又随租户清空而改变，
          两者叠加会把「已登出」的页面重新挂载一次并打出一发注定 401 的请求
          （用户实测「管理端退出登录时报 401」的根因）。
        -->
        <router-view
          v-if="sessionActive && (!showTenantMenu || tenantScopeLoaded) && (!needsInstitutionScope || institutionScopeLoaded)"
          v-slot="{ Component }"
        >
          <!--
            重挂载键必须同时含租户与机构：只带租户时，平台管理员在同一租户内切换机构，
            机构管理 / 组织与部门等页面不会重新取数，会留着上一个机构的数据
            （「选择机构后页面和数据没有随之改变」）。
          -->
          <component :is="Component" :key="`${route.path}@${currentTenantId ?? 0}@${currentInstitutionId ?? 0}`" />
        </router-view>
      </el-main>
    </el-container>
  </el-container>

  <AssistantDrawer />
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import AssistantDrawer from '@/components/assistant/AssistantDrawer.vue'
import { workflowTodoSummary } from '@/api/resource'
import { listNotifications } from '@/api/notifications'
import { useAppsStore } from '@/stores/apps'
import { useAuthStore } from '@/stores/auth'
import { useAssistantStore } from '@/stores/assistant'
import { initBridge, registerAppOrigins } from '@/micro/bridge'
import {
  loadTenantScope,
  resetTenantScope,
  setCurrentTenant,
  tenantState
} from '@/api/tenantScope'
import {
  institutionState,
  loadInstitutionScope,
  setCurrentInstitution
} from '@/api/institutionScope'
import {
  EXPERT_MANAGER_ROLES,
  FORM_MANAGER_ROLES,
  GITEE_VIEW_ROLES,
  PM_VIEW_ROLES,
  ORG_VIEW_ROLES,
  REVIEW_RECORD_ROLES,
  ROLE,
  TENANT_SCOPE_ROLES,
  ORG_CONFIG_ROLES,
  WORKER_MANAGER_ROLES,
  hasAnyRole
} from '@/constants/permissions'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const apps = useAppsStore()
const assistant = useAssistantStore()

const collapsed = ref(false)

// 租户端作用域：平台管理员可切换租户（详见 api/tenantScope.ts）
const tenantOptions = tenantState.tenants
const canSwitchTenant = tenantState.canSwitch
const tenantScopeLoaded = tenantState.loaded
const currentTenantId = tenantState.currentId
const currentTenantName = tenantState.currentName

// 机构作用域：顶部选择器的第二级（详见 api/institutionScope.ts）
const institutionScopeLoaded = institutionState.loaded
const institutionScopeKind = institutionState.scopeKind
const currentInstitutionId = institutionState.currentId
const currentInstitutionName = institutionState.currentName
/**
 * 机构下拉仅在「可切换 + 该作用域下确有多个/若干机构」时出现。
 *
 * <p>过滤依据当前租户：平台管理员的机构清单是跨租户全集（后端注释明写「全局全部启用机构」），
 * 不过滤的话换租户后下拉里仍混着其它租户的机构 —— 那正是用户反馈的「切换租户机构未变」。</p>
 */
const institutionOptions = computed(() => institutionState.optionsOfTenant(tenantState.currentId.value))
const showInstitutionPick = computed(
  () => institutionScopeLoaded.value && institutionState.canSwitch.value && institutionOptions.value.length > 0
)

function onInstitutionChange(id: number) {
  setCurrentInstitution(id)
  const name = institutionState.institutions.value.find((i) => i.id === id)?.name || ''
  ElMessage.success(`已切换到「${name}」`)
}

function onTenantChange(id: number) {
  setCurrentTenant(id)
  const name = tenantState.tenants.value.find((t) => t.id === id)?.name || ''
  // 租户变了，机构必须跟着走：否则「机构」还停在上一个租户的实体上，
  // 后续 /org/* 请求会带着一个不属于本租户的 institutionId（服务端 404），页面直接空掉。
  const opts = institutionState.optionsOfTenant(id)
  setCurrentInstitution(opts[0]?.id ?? null)
  ElMessage.success(`已切换到「${name}」${opts[0]?.name ? ` · ${opts[0].name}` : ''}`)
}

const initial = computed(() => auth.displayName.slice(0, 1).toUpperCase())

/**
 * 菜单按角色可见（RBAC）。
 * 之前所有角色看到完全一样的菜单，导致普通成员也能进「系统管理 / 系统参数 / 业务系统」，
 * 且 V24 的租户端 / 企业端能力没有任何入口 —— 菜单既能见又点不开，是典型的数据锚点缺陷。
 */
const roles = computed(() => auth.roles)
/** 登录态闸门：登出瞬间即卸下当前页面，避免其在无令牌状态下重新挂载并打 401。 */
const sessionActive = computed(() => auth.isLogin)
const isPlatformAdmin = computed(() => hasAnyRole(roles.value, [ROLE.ADMIN]))
const showTenantMenu = computed(() => hasAnyRole(roles.value, TENANT_SCOPE_ROLES))
/**
 * 机构成员（企业管理员 / 部门负责人 / 成员）看本机构；租户管理员与平台管理员
 * 也开放入口——前者需按部门分发数字员工、后者需运维巡检，均为只读或本租户范围。
 *
 * 「组织与员工」现在是一级菜单（单入口，无子项），可见性取 ORG_VIEW_ROLES；
 * 其中的「人员管理」不再是菜单项，而是该页面内的页签，由页内按 PERSONNEL_VIEW_ROLES 收口
 * （与路由 meta.allowRoles 同源 —— 普通成员有「组织与员工」，但看不到「人员管理」页签）。
 */
const showOrgMenu = computed(() => hasAnyRole(roles.value, ORG_VIEW_ROLES))
/** 是否需要在进入页面前解析机构作用域（企业端与租户端页面都要）。 */
const needsInstitutionScope = computed(() => showTenantMenu.value || showOrgMenu.value)

/**
 * 数字员工 / 专家配置的创建与管理权限归属（V33），与后端 PermissionCatalog
 * 和路由 meta.allowRoles 共用同一份常量，避免三处口径漂移：
 * - 数字员工：系统管理员 / 租户管理员 / 企业管理员 / 部门负责人；
 * - 专家配置：系统管理员 / 租户管理员 / 企业管理员（不含部门负责人）。
 */
const showWorkerMenu = computed(() => hasAnyRole(roles.value, WORKER_MANAGER_ROLES))
const showExpertMenu = computed(() => hasAnyRole(roles.value, EXPERT_MANAGER_ROLES))
/** 审核记录（V36 需求④）：平台管理员看全量，租户管理员看本租户。 */
const showReviewRecordMenu = computed(() => hasAnyRole(roles.value, REVIEW_RECORD_ROLES))
/** 项目与仓库（V48 Gitee 联动）：与路由 meta.allowRoles、后端 PermissionCatalog 共用 GITEE_VIEW_ROLES。 */
const showGiteeMenu = computed(() => hasAnyRole(roles.value, GITEE_VIEW_ROLES))
/** 项目管理（PM，V71）：与路由 meta.allowRoles、后端 PermissionCatalog 共用 PM_VIEW_ROLES。 */
const showPmMenu = computed(() => hasAnyRole(roles.value, PM_VIEW_ROLES))
/** 机构参数配置（需求二 / docs/44 §2.4）：平台/租户/机构管理员三档都能进；页内与接口按档位收窄（机构管理员只能改本机构，后端 scopeLocked 钉死）。与路由 meta.allowRoles、后端 PermissionCatalog.ORG_CONFIG_MANAGE 共用 ORG_CONFIG_ROLES。 */
const showOrgConfigMenu = computed(() => hasAnyRole(roles.value, ORG_CONFIG_ROLES))
/** 表单设计器（docs/52 P1）：与路由 meta.allowRoles、后端 PermissionCatalog.FORM_MANAGE（form:manage）共用 FORM_MANAGER_ROLES（= WORKER_MANAGERS：平台/租户/企业管理员 + 部门负责人）。 */
const showFormMenu = computed(() => hasAnyRole(roles.value, FORM_MANAGER_ROLES))

/**
 * 侧边菜单的高亮项。
 *
 * `/admin`（人员管理深链）与 `/org-structure` 共用同一条一级菜单项「组织与员工」，
 * 页面内也只是两个页签 —— 所以 `/admin` 必须**归并**到 `/org-structure` 上高亮，
 * 否则从旧书签进入时菜单里一项都不亮（`_check_menu_scroll.py` 段 2 钉住这一点）。
 */
const MENU_ALIAS: Record<string, string> = { '/admin': '/org-structure' }
const menuActive = computed(() => MENU_ALIAS[route.path] || route.path)

/**
 * 子菜单「默认展开」的组。
 *
 * 菜单分组后，子项默认是收起的：若用户从书签/深链直接进 `/quotas`，
 * 其所属组不展开就会出现「菜单里一项都没高亮」（高亮项被藏在收起的分组里）。
 * 这里按落地路由把所属组展开。
 *
 * `default-openeds` 只作为初始值生效，故按 `route.path` 计算即可 ——
 * 之后用户在菜单里手动展开/收起分组，由组件自身状态接管。
 */
/** 键是路由 path，值是该路由所属分组的 index（用于深链时把所属组默认展开）。 */
const PATH_GROUP: Record<string, string> = {
  // 知识库（原两条一级项合并为子菜单，深链 /kb、/kb/sync 需展开本组）
  '/kb': 'kb',
  '/kb/sync': 'kb',
  // 智能服务（连接器配置已从运营管理移入本组）
  '/workers': 'svc',
  '/workers/grants': 'svc',
  '/experts': 'svc',
  '/tools': 'svc',
  '/biz-systems': 'svc',
  '/connector-configs': 'svc',
  '/connector-grants': 'svc',
  // 成果与项目
  '/results': 'output',
  '/pm/projects': 'output',
  '/pm/code-sync': 'output',
  '/gitee/projects': 'output',
  // 运营管理（模型账号提升为一级项、连接器配置移出后，只剩经营/配额/计费）
  '/kpi': 'ops',
  '/quotas': 'ops',
  '/billing': 'ops',
  // 租户与机构
  '/institutions': 'tenant',
  '/onboarding': 'tenant',
  '/resource-grants': 'tenant',
  '/cost-alloc': 'tenant',
  '/tenants': 'tenant',
  // 组织与员工已改为**一级菜单项**（无子项），故不需要归组展开；
  // 其两个深链 /org-structure、/admin 由 MENU_ALIAS 高亮到同一条一级项上。
  // 权限与安全（内容审核从已撤销的「平台管理」组移入审核域）
  '/sys-roles': 'gov',
  // 旧深链（现在会重定向到 /sys-roles），保留归组以免直达时菜单不展开
  '/sys-permissions': 'gov',
  '/approval-flows': 'gov',
  '/accounts': 'gov',
  '/audit': 'gov',
  '/review-records': 'gov',
  '/content-reviews': 'gov',
  // 表单设计器（docs/52 P1）：同组，深链直达时需展开「智能服务」
  '/forms': 'svc',
  // 系统配置（仓库配置 / 机构参数补齐，深链直达时需展开本组）
  '/settings': 'syscfg',
  '/settings/repo-config': 'syscfg',
  '/settings/org-config': 'syscfg',
  '/sys-apps': 'syscfg',
  '/sys-models': 'syscfg'
}

const initialOpenedGroups = computed<string[]>(() => {
  const p = route.path
  // 项目详情 `/gitee/projects/:id`、子应用 `/app/:code` 均按前缀归组
  // 项目详情 `/pm/projects/:id` 与 `/gitee/projects/:id` 均按前缀归「成果与项目」组，
  // 否则进入详情后菜单组会收起 —— 用户点进项目再想切回列表，得重新展开一次。
  const g = PATH_GROUP[p] || (p.startsWith('/kb/') ? 'kb'
    : p.startsWith('/gitee/') ? 'output'
      : p.startsWith('/pm/') ? 'output'
        : p.startsWith('/app/') ? 'apps' : '')
  return g ? [g] : []
})

/**
 * 「审批中心」未处理红点。
 *
 * <p>只取计数、不拉整棵待办树：红点要轮询，回明细（每单还带 timeline）代价过高。
 * 后端 {@code /workflow/tasks/summary} 与 {@code ?scope=todo} 同口径 ——
 * 「指派给我 + 已轮到我这一级的 PENDING 节点 + 单据未终态」。</p>
 *
 * <p>失败一律熄灭而不是弹错：非审批人拿到 403 属预期，后端不可达也不该打断工作。</p>
 */
const todoCount = ref(0)
let todoTimer: number | undefined

async function refreshTodo() {
  try {
    const s = await workflowTodoSummary()
    todoCount.value = Number(s?.todo || 0)
  } catch {
    todoCount.value = 0
  }
}

// 处理完一单 / 从消息中心返回时要立刻回落，不能等下一次轮询（否则角标看着像没消）
watch(() => route.fullPath, () => {
  void refreshTodo()
  void refreshNotices()
})

/**
 * 「消息」未读角标。
 *
 * <p>与「消息中心」同一接口 `GET /notifications`（按当前用户过滤），只取 limit=1 拿
 * `unread` 计数，代价极小，所以可以 30s 轮询。审批通知就在这批数据里：
 *   · 审批人收到「新审批待处理」  · 发起人收到「审批进度更新」
 * 失败一律熄灭而不是弹错 —— 后端不可达不该打断工作。</p>
 */
const noticeUnread = ref(0)
let noticeTimer: number | undefined

async function refreshNotices() {
  try {
    const res = await listNotifications(1)
    noticeUnread.value = Number(res?.unread || 0)
  } catch {
    noticeUnread.value = 0
  }
}

function goNotifications() {
  void router.push('/notifications')
}

async function onCommand(command: string | number | object) {
  if (command === 'logout') {
    // auth.logout() 同步清空本地会话（触发上面的 sessionActive 闸门卸下当前页面），
    // 随后才 best-effort 通知后端；因此这里不 await 远端往返 —— 后端不通时
    // 最长要等 30s 超时，登出流程不能被它阻塞，本地登出必须立即生效。
    const remote = auth.logout()
    resetTenantScope()
    ElMessage.success('已退出登录')
    void router.replace('/login')
    await remote
  } else if (command === 'profile') {
    router.push('/profile')
  }
}

// 应用注册表一到位就把子应用 origin 收进白名单：在此之前工作台不接收任何桥接消息
watch(
  () => apps.items,
  (items) => registerAppOrigins(items),
  { immediate: true, deep: false }
)

onMounted(async () => {
  initBridge()
  void apps.list()
  // 红点：进入即拉一次，之后每 60s 兜底刷新（另有路由切换时的即时刷新）
  void refreshTodo()
  todoTimer = window.setInterval(() => void refreshTodo(), 60000)
  // 消息未读：进入即拉一次，30s 轮询（通知是「到达型」的，间隔要比待办更短）
  void refreshNotices()
  noticeTimer = window.setInterval(() => void refreshNotices(), 30000)
  // 租户端页面（机构/入驻/授权/分摊）依赖作用域，先解析再放行子路由
  if (showTenantMenu.value) {
    try {
      await loadTenantScope()
    } catch {
      tenantState.loaded.value = true // 失败也要放行，避免页面永久空白
    }
  }
  // 机构作用域：租户端（机构管理）与企业端（组织与部门 / 人员管理）页面都要用
  if (needsInstitutionScope.value) {
    try {
      await loadInstitutionScope()
    } catch {
      institutionState.loaded.value = true
    }
    // 平台管理员默认租户可能带出「本租户暂无启用机构」，此处把机构落到该租户的第一个，
    // 避免首帧拿着上一租户的机构 id 打一发必然 404 的请求。
    if (institutionState.canSwitch.value) {
      const opts = institutionState.optionsOfTenant(tenantState.currentId.value)
      if (currentInstitutionId.value == null || !opts.some((i) => i.id === currentInstitutionId.value)) {
        setCurrentInstitution(opts[0]?.id ?? null)
      }
    }
  }
})

onUnmounted(() => {
  if (todoTimer !== undefined) {
    window.clearInterval(todoTimer)
  }
  if (noticeTimer !== undefined) {
    window.clearInterval(noticeTimer)
  }
})
</script>
