<template>
  <div>
    <!--
      取数失败要把原因显示出来：旧实现在 403 / 后端报错时静默留空表，
      管理员只看到「什么都没有」，无法区分「确实没数据」和「没权限」。
    -->
    <el-alert
      v-if="errorMsg"
      type="error"
      :closable="false"
      show-icon
      :title="errorMsg"
      style="margin-bottom: 12px"
    />

    <!--
      角色与权限点：同一件事的两面（谁能做什么 / 有哪些动作）。
      原先占两条菜单项，用户要在两个页面之间来回跳才能对上号，现合并为一页两页签。
    -->
    <el-card v-if="section === 'auth'" shadow="never">
      <template #header>
        <div class="card-header">
          <span>角色与权限</span>
          <el-button text type="primary" size="small" :loading="loading" @click="loadSection">刷新</el-button>
        </div>
      </template>
      <el-tabs v-model="authTab">
        <el-tab-pane label="角色" name="roles">
          <el-table v-loading="loading" :data="roles" stripe>
            <el-table-column prop="id" label="ID" width="70" />
            <el-table-column prop="roleCode" label="角色编码" min-width="170" />
            <el-table-column label="角色名称" min-width="130">
              <template #default="{ row }">{{ row.roleName || '—' }}</template>
            </el-table-column>
            <el-table-column label="数据范围" width="110">
              <template #default="{ row }">
                <el-tag size="small" effect="plain" type="info">{{ row.dataScope || '—' }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="权限简介" min-width="300">
              <template #default="{ row }">{{ dataScopeText(row.dataScope) }}</template>
            </el-table-column>
            <template #empty>
              <el-empty description="暂无角色数据" :image-size="60" />
            </template>
          </el-table>
        </el-tab-pane>
        <el-tab-pane label="权限点" name="permissions">
          <el-table v-loading="loading" :data="permissions" stripe>
            <el-table-column prop="id" label="ID" width="70" />
            <el-table-column prop="permCode" label="权限编码" min-width="220" />
            <el-table-column label="权限名称" min-width="200">
              <template #default="{ row }">{{ row.permName || '—' }}</template>
            </el-table-column>
            <el-table-column prop="type" label="类型" width="100" />
            <template #empty>
              <el-empty description="暂无权限点数据" :image-size="60" />
            </template>
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <!-- 功能管理：模块开关与可见范围 -->
    <el-card v-if="section === 'apps'" shadow="never">
      <template #header>
        <div class="card-header">
          <span>功能管理</span>
          <el-button text type="primary" size="small" :loading="loading" @click="loadApps">刷新</el-button>
        </div>
      </template>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="启用/禁用与可见范围保存后立即生效：禁用的模块从用户端「我的应用」隐藏；「仅管理员」模块对普通用户不可见。"
        style="margin-bottom: 10px"
      />
      <el-table v-loading="loading" :data="apps" stripe>
        <el-table-column prop="appCode" label="模块编码" width="120" />
        <el-table-column prop="name" label="名称" min-width="160" />
        <el-table-column label="启用" width="90">
          <template #default="{ row }">
            <el-switch :model-value="row.enabled" @change="(v: boolean) => saveApp(row, { enabled: v })" />
          </template>
        </el-table-column>
        <el-table-column label="可见范围" width="160">
          <template #default="{ row }">
            <el-select
              :model-value="row.visibleScope || 'ALL'"
              size="small"
              @change="(v: 'ALL' | 'ADMIN') => saveApp(row, { visibleScope: v })"
            >
              <el-option label="所有人" value="ALL" />
              <el-option label="仅管理员" value="ADMIN" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column prop="hostType" label="类型" width="100" />
        <template #empty>
          <el-empty description="暂无功能模块" :image-size="60" />
        </template>
      </el-table>
    </el-card>

    <!-- 模型管理：大模型接入配置 -->
    <el-card v-if="section === 'models'" shadow="never">
      <template #header>
        <div class="card-header">
          <span>模型管理</span>
          <div>
            <el-button text type="primary" size="small" :loading="loading" @click="loadModels">刷新</el-button>
            <el-button text type="primary" size="small" :loading="syncing" @click="doSync">同步到模型服务</el-button>
            <el-button text type="primary" size="small" @click="openHistory">配置历史 / 回滚</el-button>
            <el-button type="primary" size="small" @click="openModelDialog()">新增模型</el-button>
          </div>
        </div>
      </template>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="保存/切换默认后自动推送 agent 热加载，无需重启即可生效。默认模型即用户端会话的默认路由。「校验」结果会落库：通过的模型在用户端模型列表置顶并标「已校验」，可直接点选调用；「启动」同样先校验，不通过则保持停用并给出原因。"
        style="margin-bottom: 10px"
      />
      <el-alert
        v-if="keyEncryptionWeak"
        type="warning"
        :closable="false"
        show-icon
        title="未配置 AIOS_MODEL_KEY_ENC_KEY / AIOS_GITEE_TOKEN_ENC_KEY，管理端填写的 API Key 使用内置开发密钥加密（弱保护）。生产环境请在服务端环境变量配置其中之一。"
        style="margin-bottom: 10px"
      />
      <el-table v-loading="loading" :data="models" stripe>
        <el-table-column prop="providerKey" label="标识" width="100" />
        <el-table-column prop="name" label="名称" min-width="110" />
        <el-table-column prop="modelName" label="模型" min-width="130" />
        <el-table-column label="模型类型" min-width="150">
          <template #default="{ row }">
            <div class="cap-tags">
              <el-tag v-for="t in capabilityTags(row)" :key="t.label" size="small" effect="plain"
                      :type="t.type">{{ t.label }}</el-tag>
              <span v-if="!capabilityTags(row).length" class="cell-sub">文本对话</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="本系统" width="100">
          <template #default="{ row }">
            <el-tooltip v-if="row.fitNote" :content="row.fitNote" placement="top">
              <el-tag :type="fitTagType(row.systemFit)" effect="plain" size="small">
                {{ fitLabel(row.systemFit) }}
              </el-tag>
            </el-tooltip>
            <el-tag v-else :type="fitTagType(row.systemFit)" effect="plain" size="small">
              {{ fitLabel(row.systemFit) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="baseUrl" label="接入地址" min-width="150" show-overflow-tooltip />
        <el-table-column label="默认" width="70">
          <template #default="{ row }">
            <el-tag v-if="row.isDefault" type="success" effect="plain" size="small">默认</el-tag>
            <el-button v-else text type="primary" size="small" @click="makeDefault(row)">设默认</el-button>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="80">
          <template #default="{ row }">
            <el-tag :type="row.enabled ? 'success' : 'info'" effect="plain" size="small">
              {{ row.enabled ? '已启用' : '已停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="最近校验" width="135">
          <template #default="{ row }">
            <el-tag v-if="row.lastCheckOk === true" type="success" effect="plain" size="small">通过</el-tag>
            <el-tag v-else-if="row.lastCheckOk === false" type="danger" effect="plain" size="small">未通过</el-tag>
            <el-tag v-else type="info" effect="plain" size="small">未校验</el-tag>
            <div v-if="row.lastCheckAt" class="cell-sub">
              {{ checkTime(row.lastCheckAt) }}
              <span v-if="row.lastCheckLatencyMs != null"> · {{ row.lastCheckLatencyMs }}ms</span>
            </div>
            <div v-if="row.lastCheckMessage && row.lastCheckOk === false" class="cell-sub err">
              {{ row.lastCheckMessage }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="热更新" width="80">
          <template #default="{ row }">
            <el-tag :type="row.syncState === 'PENDING' ? 'warning' : 'success'" effect="plain" size="small">
              {{ row.syncState === 'PENDING' ? '待同步' : '已生效' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="密钥" width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{
              row.apiKeyMasked || (row.apiKeySource === 'ENV' ? '已配置（环境变量）' : '未配置')
            }}</span>
            <el-tag
              size="small"
              effect="plain"
              :type="row.apiKeySource === 'NONE' ? 'danger' : 'info'"
              style="margin-left: 4px"
            >
              {{ row.apiKeySource === 'DB' ? '管理端填写' : row.apiKeySource === 'ENV' ? '环境变量' : '未配置' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <!-- 四个操作按钮必须排成一行：新增「模型类型 / 本系统」两列后列宽被压缩，
                 按钮默认的 margin-left + 换行会把行高撑到两行（实测 rowH=66）。 -->
            <div class="row-ops">
            <el-button
              text
              size="small"
              :type="row.enabled ? 'warning' : 'success'"
              :loading="modelChecking === row.providerKey"
              @click="toggleModel(row, !row.enabled)"
            >
              {{ row.enabled ? '停用' : '启动' }}
            </el-button>
            <el-button
              text
              type="primary"
              size="small"
              :loading="modelChecking === row.providerKey"
              @click="checkModel(row)"
            >
              校验
            </el-button>
            <el-button text type="primary" size="small" @click="openModelDialog(row)">编辑</el-button>
            <el-button text type="danger" size="small" @click="removeModel(row)">删除</el-button>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无模型配置" :image-size="60" />
        </template>
      </el-table>
    </el-card>

    <!-- 模型弹窗 -->
    <el-dialog v-model="modelDialog.visible" :title="modelDialog.form.id ? '编辑模型' : '新增模型'" width="580px">
      <el-form ref="modelFormRef" :model="modelDialog.form" :rules="modelRules" label-position="top">
        <el-form-item label="大模型类型" prop="providerType">
          <el-select v-model="modelDialog.form.providerType" style="width: 100%" @change="applyPreset">
            <el-option v-for="p in modelPresets" :key="p.type" :value="p.type" :label="p.label" />
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            选中后自动带出该厂商的接入地址 / 常用模型名 / 密钥环境变量名；全部改为预设选择，无需手填。
          </div>
        </el-form-item>
        <el-form-item label="模型标识（唯一）" prop="providerKey">
          <el-select v-model="modelDialog.form.providerKey" :disabled="!!modelDialog.form.id"
                     filterable style="width: 100%" @change="onProviderKeyChange">
            <el-option v-for="k in providerKeyOptions" :key="k.value" :value="k.value" :label="k.label" />
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            从平台预设标识中选择，与厂商联动；编辑时不可修改。
          </div>
        </el-form-item>
        <el-form-item label="模型名称" prop="name">
          <el-select v-model="modelDialog.form.name" filterable style="width: 100%">
            <el-option v-for="n in nameOptions" :key="n" :value="n" :label="n" />
          </el-select>
        </el-form-item>
        <el-form-item label="API Base URL" prop="baseUrl">
          <el-select v-model="modelDialog.form.baseUrl" filterable style="width: 100%">
            <el-option v-for="b in baseUrlOptions" :key="b.value" :value="b.value" :label="b.label" />
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            选厂商后自动带出该厂商的兼容地址；自建网关从下面的预设地址里选。
          </div>
        </el-form-item>
        <el-form-item label="后端模型名称（请求体 model）" prop="modelName">
          <el-select v-model="modelDialog.form.modelName" filterable allow-create default-first-option
                     style="width: 100%" placeholder="从常用模型名里选，或直接输入要调用的模型名"
                     @change="onModelNameChange">
            <el-option v-for="m in presetModelOptions" :key="m" :value="m" :label="modelOptionLabel(m)">
              <span>{{ m }}</span>
              <span v-if="fetchedDetailsMap[m]" class="opt-tags">
                <el-tag v-for="t in fetchedDetailsMap[m].tags" :key="t" size="small" effect="plain"
                        :type="t === '无工具调用' ? 'warning' : 'info'">{{ t }}</el-tag>
                <el-tag size="small" effect="plain" :type="fitTagType(fetchedDetailsMap[m].systemFit)">
                  {{ fetchedDetailsMap[m].fitLabel }}
                </el-tag>
              </span>
            </el-option>
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            可直接输入任意模型名（含私有部署 / 厂家新上的模型）；下方候选来自预设，也可点「一键拉取」用当前 Key 从厂商实时获取。
            拉取到的模型会在名字后面标注类型（多模态 / 深度思考 / 图片生成）与是否适用于本系统。
          </div>
          <div style="margin-top: 8px; display: flex; align-items: center; gap: 8px">
            <el-button size="small" :loading="modelFetching" :disabled="modelFetching || !canFetchModels"
                       @click="fetchProviderModels">一键拉取厂商模型</el-button>
            <span style="color: var(--el-text-color-secondary); font-size: 12px">{{ fetchModelHint }}</span>
          </div>
        </el-form-item>
        <el-form-item label="模型能力（可手工修正）">
          <el-checkbox-group v-model="modelDialog.form.caps" @change="onCapsChange">
            <el-checkbox value="multimodal">多模态（图片/文档输入）</el-checkbox>
            <el-checkbox value="reasoning">深度思考（有思维链）</el-checkbox>
            <el-checkbox value="imageGen">图片生成</el-checkbox>
            <el-checkbox value="toolCall">工具调用（本系统联网检索/连接器依赖）</el-checkbox>
          </el-checkbox-group>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            选完模型名会自动按名字推断一次；推断只是默认值（例如自建网关的模型名可能不含 vl/reasoner 字样），请按实际能力修正。
          </div>
        </el-form-item>
        <el-form-item label="是否适用于本系统">
          <el-select v-model="modelDialog.form.systemFit" style="width: 100%">
            <el-option value="SUPPORTED" label="适用于本系统（可正常对话）" />
            <el-option value="PARTIAL" label="部分可用（如不支持工具调用 ⇒ 无联网检索）" />
            <el-option value="UNSUPPORTED" label="不适用于本系统（图片生成/向量/语音类）" />
          </el-select>
          <el-input v-model="modelDialog.form.fitNote" maxlength="255" show-word-limit
                    placeholder="适用性说明（选填，会在列表里以提示展示）" style="margin-top: 6px" />
        </el-form-item>
        <el-form-item label="API Key" prop="apiKey">
          <el-input
            v-model="modelDialog.form.apiKey"
            type="password"
            show-password
            placeholder="留空则只用环境变量；原样保存掩码表示不修改"
          />
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            与环境变量名至少填一个：填了 Key 就加密存库，列表只回掩码；明文仅在内网推送给 agent。
            切换厂商会清空这里，避免把上一个厂商的 Key 带到新配置。
          </div>
        </el-form-item>
        <el-form-item label="密钥环境变量名" prop="apiKeyEnv">
          <el-select v-model="modelDialog.form.apiKeyEnv" filterable style="width: 100%">
            <el-option v-for="e in apiKeyEnvOptions" :key="e" :value="e" :label="e" />
          </el-select>
        </el-form-item>
        <el-form-item label="回答风格（严谨 ←→ 个性化）">
          <el-select v-model="modelDialog.form.temperature" style="width: 100%">
            <el-option v-for="v in sel.temperature" :key="'t' + v" :value="v"
                       :label="paramLabel('temperature', v)" />
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            技术参数 temperature。越靠「严谨」越贴着资料答，越靠「个性化」越爱自由发挥；查资料建议「均衡」。
          </div>
        </el-form-item>
        <el-form-item label="用词范围（保守 ←→ 多样）">
          <el-select v-model="modelDialog.form.topP" style="width: 100%">
            <el-option v-for="v in sel.topP" :key="'p' + String(v)" :value="v"
                       :label="paramLabel('topP', v)" />
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            技术参数 top_p。不确定可留「跟随供应商默认」，不要与回答风格同时调到极端。
          </div>
        </el-form-item>
        <el-form-item label="回答长度（短答 ←→ 长文）">
          <el-select v-model="modelDialog.form.maxTokens" style="width: 100%">
            <el-option v-for="v in sel.maxTokens" :key="'mt' + v" :value="v"
                       :label="paramLabel('maxTokens', v)" />
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            技术参数 max_tokens，指单次最多生成多少字（词元）。太小会答一半就断。
          </div>
        </el-form-item>
        <el-form-item label="话题聚焦（专注 ←→ 爱拓展）">
          <el-select v-model="modelDialog.form.presencePenalty" style="width: 100%">
            <el-option v-for="v in sel.presencePenalty" :key="'pp' + v" :value="v"
                       :label="paramLabel('presencePenalty', v)" />
          </el-select>
        </el-form-item>
        <el-form-item label="重复抑制（不干预 ←→ 强抑制）">
          <el-select v-model="modelDialog.form.frequencyPenalty" :key="'fpSel'" style="width: 100%">
            <el-option v-for="v in sel.frequencyPenalty" :key="'fp' + v" :value="v"
                       :label="paramLabel('frequencyPenalty', v)" />
          </el-select>
        </el-form-item>
        <el-form-item label="可记住的上下文（短 ←→ 长）">
          <el-select v-model="modelDialog.form.maxContext" style="width: 100%">
            <el-option v-for="v in sel.maxContext" :key="'mc' + v" :value="v"
                       :label="paramLabel('maxContext', v)" />
          </el-select>
          <div style="color: var(--el-text-color-secondary); font-size: 12px">
            技术参数 max_context。越大能记住越长的对话，但输入变长会明显变慢、也更贵。
          </div>
        </el-form-item>
        <el-form-item label="等待超时（快失败 ←→ 慢等待）">
          <el-select v-model="modelDialog.form.timeoutSeconds" style="width: 100%">
            <el-option v-for="v in sel.timeoutSeconds" :key="'to' + v" :value="v"
                       :label="paramLabel('timeoutSeconds', v)" />
          </el-select>
        </el-form-item>
        <el-form-item label="重试次数（含首次，仅对可重试错误生效）">
          <el-radio-group v-model="modelDialog.form.retryAttempts">
            <el-radio-button v-for="v in NUM_OPTIONS.retryAttempts" :key="'ra' + v" :value="v">
              {{ v }} 次
            </el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="流式输出">
          <el-radio-group v-model="modelDialog.form.streamEnabled">
            <el-radio-button :value="true">流式（推荐，首字更快）</el-radio-button>
            <el-radio-button :value="false">非流式（兼容不支持 SSE 的网关）</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="启用">
          <el-radio-group v-model="modelDialog.form.enabled">
            <el-radio-button :value="true">启用</el-radio-button>
            <el-radio-button :value="false">停用</el-radio-button>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="modelDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="modelDialog.saving" @click="saveModelForm">保存</el-button>
      </template>
    </el-dialog>

    <!-- 配置历史 / 回滚：每次写操作前留快照，整表替换后立即热更新 -->
    <el-dialog v-model="historyDialog.visible" title="配置历史 / 一键回滚" width="600px">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="每次保存 / 启停 / 删除前都会留一份全量快照。回滚会用所选快照整体替换当前配置，并立即推送给模型服务；回滚前也会为当前状态留一份快照，本身可再撤回。"
      />
      <el-table
        v-loading="historyDialog.loading"
        :data="historyDialog.rows"
        size="small"
        style="margin-top: 10px"
      >
        <el-table-column prop="id" label="#" width="70" />
        <el-table-column label="动作" width="110">
          <template #default="{ row }">{{ reasonText(row.reason) }}</template>
        </el-table-column>
        <el-table-column prop="total" label="模型数" width="90" />
        <el-table-column prop="createdAt" label="时间" min-width="170" />
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button text type="primary" size="small" @click="doRollback(row)">回滚</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无历史版本" :image-size="60" />
        </template>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
/**
 * 平台级基线配置（权限与安全 → 角色 / 权限点；系统配置 → 功能管理 / 模型管理）。
 *
 * <p>这四个子项原本都堆在「人员管理」页里 —— 它们管的是**平台级基线数据与系统配置**
 * （角色字典 / 模块开关 / 大模型接入 / 权限字典），与「员工与账号」没有从属关系。
 * 混在人员页里既让人员页臃肿，也让「模型管理」这类高频配置被埋在页面底部找不着。
 * 现将它们按功能域拆到两个组，各自有独立路由与面包屑。</p>
 *
 * <p>三个路由共用本组件，按 `route.meta.section` 决定渲染哪一块：
 * 「权限与安全 → 角色与权限」（section=auth，页签内含角色 / 权限点两块字典）与
 * 「系统配置 → 功能管理 / 模型管理」（section=apps / models）。
 * 表格 / 接口 / 权限判断全部沿用原实现，只换了承载位置，行为零变化。</p>
 */
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox, type FormInstance } from 'element-plus'
import {
  deleteModel,
  fetchModels,
  inferModelCapability,
  listAllApps,
  listModelHistory,
  listModelPresets,
  listModels,
  listPermissions,
  listRoles,
  rollbackModel,
  saveModel,
  setDefaultModel,
  setModelStatus,
  syncModels,
  testModel,
  updateApp,
  type AppItem,
  type DiscoveredModel,
  type ModelCheckResult,
  type ModelConfigHistoryItem,
  type ModelItem,
  type ModelPreset,
  type SysPermission,
  type SysRole,
} from '@/api/resource'
// 「数据范围 → 一句话简介」的唯一常量入口（铁律 #4：常量只有一个入口）
import { dataScopeText } from '@/constants/permissions'

type Section = 'auth' | 'apps' | 'models'

const route = useRoute()
const section = computed<Section>(() => (route.meta.section as Section) || 'auth')
/** 角色 / 权限点合并成一页后，用页签切换两块表格（默认落在「角色」）。 */
const authTab = ref<'roles' | 'permissions'>('roles')

const loading = ref(false)
const errorMsg = ref('')

/** 与 AdminView 同口径：后端业务失败是 HTTP 200 + code≠0，鉴权失败才是 403/404。 */
function apiError(e: unknown, fallback: string): string {
  const resp = (e as { response?: { status?: number; data?: { message?: string } } })?.response
  if (resp?.data?.message) return resp.data.message
  if (resp?.status === 403) return '当前账号无权查看该配置'
  return (e as { message?: string })?.message || fallback
}

// ---------- 角色 / 权限点（只读字典） ----------
const roles = ref<SysRole[]>([])
const permissions = ref<SysPermission[]>([])

async function loadRoles() {
  loading.value = true
  errorMsg.value = ''
  try {
    roles.value = (await listRoles()) || []
  } catch (e) {
    roles.value = []
    errorMsg.value = apiError(e, '角色列表加载失败')
  } finally {
    loading.value = false
  }
}

async function loadPermissions() {
  loading.value = true
  errorMsg.value = ''
  try {
    permissions.value = (await listPermissions()) || []
  } catch (e) {
    permissions.value = []
    errorMsg.value = apiError(e, '权限点列表加载失败')
  } finally {
    loading.value = false
  }
}

// ---------- 功能管理 ----------
const apps = ref<AppItem[]>([])

async function loadApps() {
  loading.value = true
  errorMsg.value = ''
  try {
    apps.value = (await listAllApps()) || []
  } catch (e) {
    apps.value = []
    errorMsg.value = apiError(e, '功能模块加载失败')
  } finally {
    loading.value = false
  }
}

async function saveApp(row: AppItem, patch: { enabled?: boolean; visibleScope?: 'ALL' | 'ADMIN' }) {
  try {
    const updated = await updateApp(row.appCode, patch)
    Object.assign(row, updated)
    ElMessage.success(`「${row.name}」配置已保存并即时生效`)
  } catch (e) {
    ElMessage.error(apiError(e, '保存失败'))
  }
}

// ---------- 模型管理 ----------
const models = ref<ModelItem[]>([])
const modelPresets = ref<ModelPreset[]>([])
const keyEncryptionWeak = ref(false)
const modelChecking = ref('')
const syncing = ref(false)
const modelFormRef = ref<FormInstance>()
/** 当前弹窗里已经应用过的厂商预设；切换厂商时据此清空上一个厂商的 API Key。 */
let appliedPresetType = ''
const modelRules = {
  providerType: [{ required: true, message: '请选择大模型类型', trigger: 'change' }],
  providerKey: [
    { required: true, message: '请输入模型标识（唯一）', trigger: 'blur' },
    { pattern: /^[A-Za-z0-9_-]+$/, message: '只能包含字母、数字、下划线和连字符', trigger: 'blur' },
  ],
  name: [{ required: true, message: '请输入模型名称', trigger: 'blur' }],
  baseUrl: [
    { required: true, message: '请输入 API Base URL', trigger: 'blur' },
    {
      validator: (_rule: unknown, value: string, callback: (e?: Error) => void) => {
        const v = (value || '').trim()
        if (v && !/^(https?:\/\/|internal:\/\/)/.test(v)) {
          callback(new Error('接口地址需以 http://、https:// 或 internal:// 开头'))
        } else {
          callback()
        }
      },
      trigger: 'blur',
    },
  ],
  modelName: [{ required: true, message: '请选择或输入模型名', trigger: 'change' }],
  apiKey: [
    {
      validator: (_rule: unknown, _value: string, callback: (e?: Error) => void) => {
        const key = (modelDialog.form.apiKey || '').trim()
        const env = (modelDialog.form.apiKeyEnv || '').trim()
        if (!modelDialog.form.id && !key && !env) {
          callback(new Error('请填写 API Key 或密钥环境变量名（至少一项）'))
        } else {
          callback()
        }
      },
      trigger: 'blur',
    },
  ],
}
const modelDialog = reactive({
  visible: false,
  saving: false,
  form: {
    id: 0,
    providerKey: '',
    providerType: 'minimax',
    name: '',
    baseUrl: '',
    modelName: '',
    apiKeyEnv: '',
    apiKey: '',
    temperature: 0.3 as number,
    topP: null as number | null,
    maxTokens: 0 as number,
    presencePenalty: 0 as number,
    frequencyPenalty: 0 as number,
    maxContext: 0 as number,
    timeoutSeconds: 120 as number,
    retryAttempts: 3 as number,
    streamEnabled: true,
    enabled: true,
    /** 能力勾选（V121）：提交时展开成 capMultimodal / capReasoning / capImageGen / capToolCall */
    caps: [] as string[],
    /** 本系统适用性：SUPPORTED / PARTIAL / UNSUPPORTED（V121） */
    systemFit: 'SUPPORTED',
    fitNote: '',
  },
})

/* ---------------------------------------------------------------------------
 * 模型能力标注（V121，2026-12-05 用户要求）
 * 在模型名后面标出类型（多模态 / 深度思考 / 图片生成）与是否适用于本系统。
 * 推断规则只在服务端一份（GET /admin/models/capabilities），前端不重复实现，
 * 避免两边标注不一致。
 * ------------------------------------------------------------------------- */

/** 列表行 → 能力标签（只标「具备」的能力；纯文本对话模型返回空数组）。 */
function capabilityTags(row: ModelItem): { label: string; type: string }[] {
  const tags: { label: string; type: string }[] = []
  if (row.capMultimodal) tags.push({ label: '多模态', type: 'info' })
  if (row.capReasoning) tags.push({ label: '深度思考', type: 'primary' })
  if (row.capImageGen) tags.push({ label: '图片生成', type: 'warning' })
  if (row.capToolCall === false) tags.push({ label: '无工具调用', type: 'danger' })
  return tags
}

function fitLabel(fit?: string): string {
  if (fit === 'UNSUPPORTED') return '不适用'
  if (fit === 'PARTIAL') return '部分可用'
  return '适用'
}

function fitTagType(fit?: string): string {
  if (fit === 'UNSUPPORTED') return 'danger'
  if (fit === 'PARTIAL') return 'warning'
  return 'success'
}

/** 行 → 表单勾选数组。 */
function capsOf(row: ModelItem): string[] {
  const caps: string[] = []
  if (row.capMultimodal) caps.push('multimodal')
  if (row.capReasoning) caps.push('reasoning')
  if (row.capImageGen) caps.push('imageGen')
  // 库里的 null（旧数据）按「支持工具调用」处理，与后端默认一致
  if (row.capToolCall !== false) caps.push('toolCall')
  return caps
}

const historyDialog = reactive({
  visible: false,
  loading: false,
  rows: [] as ModelConfigHistoryItem[],
})

/* ---------------------------------------------------------------------------
 * 市面常用模型名：必须与 user-client/index.html 的 PROVIDER_CATALOG、后端
 * ModelConfigService.PRESETS 三处同源。2026-12-08 前这里私自多写了
 * deepseek-coder / deepseek-v3（DeepSeek 从不提供这两个名字）和已下线的
 * doubao-seed-1.6 / doubao-pro-32k，用户照候选配必然 404。
 * 注：候选存≠账号已开通，最终以「校验」或「一键拉取」结果为准；私有部署继续手输。
 * ------------------------------------------------------------------------- */
const COMMON_MODELS: Record<string, string[]> = {
  deepseek: ['deepseek-chat', 'deepseek-reasoner'],
  dashscope: ['qwen-plus', 'qwen-max', 'qwen-turbo', 'qwen-long', 'qwen3-max'],
  moonshot: ['kimi-k3', 'kimi-k3.1-pro'],
  zhipu: ['glm-4.6', 'glm-4-plus', 'glm-4-air', 'glm-4-flash'],
  minimax: ['MiniMax-M3.1-Flash', 'MiniMax-M3', 'MiniMax-M2.7', 'MiniMax-M2.7-highspeed',
    'MiniMax-M2.5', 'MiniMax-M2.5-highspeed', 'MiniMax-M2.1', 'MiniMax-M2.1-highspeed', 'MiniMax-M2'],
  // 火山方舟：9 个均取自该 Key 的 /v3/models 真实返回（2026-11-27 实测）。
  ark: ['doubao-seed-2-1-pro-260915', 'doubao-seed-2-1-lite-260915',
    'doubao-seed-2-1-turbo-260628', 'doubao-seed-2-0-pro-260215',
    'doubao-seed-2-0-lite-260428', 'doubao-seed-2-0-mini-260428',
    'doubao-seed-character-251128', 'doubao-seed-evolving', 'doubao-smart-router-250928'],
  hunyuan: ['hunyuan-turbos-latest', 'hunyuan-turbo', 'hunyuan-pro'],
  spark: ['4.0Ultra', 'generalv3.5', 'lite'],
  baichuan: ['Baichuan4-Turbo', 'Baichuan4', 'Baichuan3-Turbo'],
  yi: ['yi-lightning', 'yi-large', 'yi-medium'],
  stepfun: ['step-2-16k', 'step-1-256k', 'step-1-8k'],
  siliconflow: ['deepseek-ai/DeepSeek-V3', 'Qwen/Qwen2.5-72B-Instruct', 'Pro/Llama-3.3-70B-Instruct'],
  openai: ['gpt-4o-mini', 'gpt-4o', 'gpt-4.1-mini'],
  gemini: ['gemini-2.0-flash', 'gemini-1.5-pro', 'gemini-1.5-flash'],
  openrouter: ['openai/gpt-4o-mini', 'anthropic/claude-3.5-sonnet', 'google/gemini-2.0-flash-001'],
  groq: ['llama-3.3-70b-versatile', 'llama-3.1-8b-instant'],
  mistral: ['mistral-large-latest', 'mistral-small-latest'],
  xai: ['grok-2-latest', 'grok-beta'],
  vllm: ['Qwen2.5-7B-Instruct', 'Qwen2.5-14B-Instruct', 'Qwen2.5-32B-Instruct'],
  ollama: ['qwen2.5:7b', 'qwen2.5:14b', 'llama3.1:8b'],
  custom: ['qwen-plus', 'deepseek-chat', 'gpt-4o-mini', 'glm-4-flash', 'kimi-k3'],
}

/** 当前所选厂商的常用模型名候选：后端预设 + 前端常用名，去重后供下拉选择。 */
const presetModels = computed(() => {
  const fromServer = modelPresets.value.find(
    (p) => p.type === modelDialog.form.providerType,
  )?.models || []
  const extra = COMMON_MODELS[modelDialog.form.providerType] || []
  return Array.from(new Set([...fromServer, ...extra]))
})

/* ---------------------------------------------------------------------------
 * 全预设表单（2026-11-27）：除 API Key 外，不允许用户自由输入。
 * 选项来自平台预设或下面这批固定档位；编辑老配置时，若库里的值不在档位中，
 * withCurrent() 会临时把它插到列表最前面，保证老配置原样可见、保存不被偷偷改值。
 * ------------------------------------------------------------------------- */
const NUM_OPTIONS = {
  temperature: [0, 0.1, 0.2, 0.3, 0.5, 0.7, 1.0, 1.3, 1.5, 2.0],
  topP: [null, 0.1, 0.3, 0.5, 0.7, 0.8, 0.9, 0.95, 1.0] as (number | null)[],
  maxTokens: [0, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536],
  presencePenalty: [-2, -1, -0.5, 0, 0.5, 1, 2],
  frequencyPenalty: [-2, -1, -0.5, 0, 0.5, 1, 2],
  maxContext: [0, 4096, 8192, 16384, 32768, 65536, 131072, 200000, 1000000],
  timeoutSeconds: [15, 30, 60, 90, 120, 180, 300, 600],
  retryAttempts: [1, 2, 3, 4, 5],
}

/** 自建 / 私有化网关的常见 OpenAI 兼容地址：自定义厂商从下拉里选，不必手填 URL。 */
const EXTRA_BASE_URLS = [
  'http://127.0.0.1:8000/v1',
  'http://127.0.0.1:8001/v1',
  'http://127.0.0.1:11434/v1',
  'http://localhost:11434/v1',
  'http://127.0.0.1:3000/v1',
  'internal://default',
]

function withCurrent<T>(arr: T[], current: T): T[] {
  if ((current as unknown) === '' || arr.includes(current)) return arr
  return [current, ...arr]
}

const sel = computed(() => ({
  temperature: withCurrent(NUM_OPTIONS.temperature, modelDialog.form.temperature),
  topP: withCurrent(NUM_OPTIONS.topP, modelDialog.form.topP),
  maxTokens: withCurrent(NUM_OPTIONS.maxTokens, modelDialog.form.maxTokens),
  presencePenalty: withCurrent(NUM_OPTIONS.presencePenalty, modelDialog.form.presencePenalty),
  frequencyPenalty: withCurrent(NUM_OPTIONS.frequencyPenalty, modelDialog.form.frequencyPenalty),
  maxContext: withCurrent(NUM_OPTIONS.maxContext, modelDialog.form.maxContext),
  timeoutSeconds: withCurrent(NUM_OPTIONS.timeoutSeconds, modelDialog.form.timeoutSeconds),
}))

/**
 * 技术参数 → 人话档位（2026-12-08）：**只改展示 label，不改 value**。
 * 管理员不必知道 temperature / top_p 是什么；保存、热更新、下发给 agent 的值原样不动。
 * 老配置里不在预设档位的值（withCurrent 临时插到最前）回退成裸值，保证不丢。
 */
const PARAM_LABEL: Record<string, Record<string, string>> = {
  temperature: {
    '0': '0 · 极严谨（几乎逐字照资料）',
    '0.1': '0.1 · 严谨',
    '0.2': '0.2 · 偏严谨',
    '0.3': '0.3 · 推荐 · 均衡（准确又自然）',
    '0.5': '0.5 · 略灵活',
    '0.7': '0.7 · 个性化（表达更放开）',
    '1': '1.0 · 创造性强',
    '1.3': '1.3 · 发散（容易跑题）',
    '1.5': '1.5 · 很发散',
    '2': '2.0 · 极发散（不建议用于查资料）',
  },
  topP: {
    'null': '跟随供应商默认（推荐）',
    '0.1': '0.1 · 极保守', '0.3': '0.3 · 保守', '0.5': '0.5 · 偏保守',
    '0.7': '0.7 · 均衡偏稳', '0.8': '0.8 · 均衡', '0.9': '0.9 · 推荐 · 多样',
    '0.95': '0.95 · 开放', '1': '1.0 · 全部候选',
  },
  maxTokens: {
    '0': '0 · 不限制（推荐）', '512': '512 · 极简（一两句）', '1024': '1024 · 简短',
    '2048': '2048 · 中等', '4096': '4096 · 标准回答', '8192': '8192 · 较长（报告/清单）',
    '16384': '16384 · 长文', '32768': '32768 · 超长（更慢）', '65536': '65536 · 极长（最慢）',
  },
  presencePenalty: {
    '-2': '-2 · 强聚焦（只谈已提到的）', '-1': '-1 · 偏聚焦', '-0.5': '-0.5 · 略聚焦',
    '0': '0 · 不干预（推荐）', '0.5': '0.5 · 略拓展', '1': '1 · 偏拓展',
    '2': '2 · 强拓展（容易跑题）',
  },
  frequencyPenalty: {
    '-2': '-2 · 允许重复', '-1': '-1 · 略允许重复', '-0.5': '-0.5 · 轻微',
    '0': '0 · 不干预（推荐）', '0.5': '0.5 · 轻度抑制复读',
    '1': '1 · 中度抑制复读', '2': '2 · 强抑制复读',
  },
  maxContext: {
    '0': '0 · 不限制（按模型上限）', '4096': '4096 · 很短（快）', '8192': '8192 · 短',
    '16384': '16384 · 中等', '32768': '32768 · 推荐', '65536': '65536 · 长',
    '131072': '131072 · 很长（更慢更贵）', '200000': '200000 · 超长',
    '1000000': '1000000 · 极长（最慢最贵）',
  },
  timeoutSeconds: {
    '15': '15 秒 · 快失败', '30': '30 秒 · 偏快', '60': '60 秒 · 推荐',
    '90': '90 秒 · 偏慢', '120': '120 秒 · 复杂问题', '180': '180 秒 · 很慢',
    '300': '300 秒 · 极慢', '600': '600 秒 · 排障用',
  },
}
function paramLabel(kind: string, v: number | null): string {
  const key = String(v)
  return PARAM_LABEL[kind]?.[key] ?? key
}

/** 模型标识：只能从平台预设里选；老配置的自定义 key 也临时列出，避免编辑时显示空白。 */
const providerKeyOptions = computed(() => {
  const rows = modelPresets.value.map((p) => ({ value: p.type, label: `${p.type} — ${p.label}` }))
  const cur = modelDialog.form.providerKey
  return cur && !rows.some((r) => r.value === cur) ? [{ value: cur, label: cur }, ...rows] : rows
})

/** 模型显示名：预设 label；老配置里的自定义名称也保留。 */
const nameOptions = computed(() =>
  withCurrent(modelPresets.value.map((p) => p.label), modelDialog.form.name),
)

/** 接入地址：所有厂商预设地址 + 常见自建网关地址。 */
const baseUrlOptions = computed(() => {
  const urls = Array.from(new Set([
    ...modelPresets.value.map((p) => p.baseUrl).filter(Boolean),
    ...EXTRA_BASE_URLS,
  ]))
  const cur = modelDialog.form.baseUrl
  const rows = urls.map((u) => ({ value: u, label: u }))
  return cur && !rows.some((r) => r.value === cur) ? [{ value: cur, label: cur }, ...rows] : rows
})

/** 密钥环境变量名：所有厂商预设的环境变量名。 */
const apiKeyEnvOptions = computed(() => {
  const envs = Array.from(new Set(modelPresets.value.map((p) => p.apiKeyEnv).filter(Boolean)))
  return withCurrent(envs, modelDialog.form.apiKeyEnv)
})

/** 2026-12-05：所有厂商都允许直接输入模型名，预设只作候选，不再限制只能选。 */
/** 编辑态回显的是掩码（含 ****），不能当明文 Key 发给厂商。 */
function fetchApiKey(): string {
  const key = (modelDialog.form.apiKey || '').trim()
  return key.includes('****') ? '' : key
}
const canFetchModels = computed(() => {
  const base = (modelDialog.form.baseUrl || '').trim()
  return /^(https?:\/\/)/.test(base)
    && !!(fetchApiKey() || (modelDialog.form.apiKeyEnv || '').trim())
})
const modelFetching = ref(false)
const fetchModelHint = ref('')
const fetchedModels = ref<string[]>([])
/** 拉取到的模型 → 能力标注（V121）；下拉里据此在模型名后面显示类型与适用性。 */
const fetchedDetails = ref<DiscoveredModel[]>([])
const fetchedDetailsMap = computed<Record<string, DiscoveredModel>>(() => {
  const map: Record<string, DiscoveredModel> = {}
  for (const d of fetchedDetails.value) map[d.modelName] = d
  return map
})

/** 下拉项文案：拉取过的模型带上标注，纯预设名保持原样。 */
function modelOptionLabel(name: string): string {
  const d = fetchedDetailsMap.value[name]
  if (!d) return name
  const parts = [...d.tags, d.fitLabel]
  return parts.length ? `${name}（${parts.join(' · ')}）` : name
}

/**
 * 模型名变了就重新推断一次能力：模型名是能力的主要线索（reasoner / vl / dall-e …）。
 * 推断走服务端，前端不重复实现规则。
 * 失败只静默保留当前值 —— 标注是辅助信息，不能因为一次接口抖动挡住用户保存。
 */
async function onModelNameChange(name: string) {
  const model = (name || '').trim()
  if (!model) return
  try {
    const d = await inferModelCapability({
      modelName: model,
      providerKey: modelDialog.form.providerKey,
      baseUrl: modelDialog.form.baseUrl,
    })
    modelDialog.form.caps = [
      ...(d.capMultimodal ? ['multimodal'] : []),
      ...(d.capReasoning ? ['reasoning'] : []),
      ...(d.capImageGen ? ['imageGen'] : []),
      ...(d.capToolCall ? ['toolCall'] : []),
    ]
    modelDialog.form.systemFit = d.systemFit || 'SUPPORTED'
    modelDialog.form.fitNote = d.fitNote || ''
  } catch {
    // 保持当前值，不打断用户
  }
}

/** 手工改能力勾选：图片生成 / 去掉工具调用时，适用性要跟着提示，避免自相矛盾。 */
function onCapsChange(caps: string[]) {
  if (caps.includes('imageGen') && !caps.includes('toolCall')) {
    modelDialog.form.systemFit = 'UNSUPPORTED'
    if (!modelDialog.form.fitNote) {
      modelDialog.form.fitNote = '图片生成模型走 /images/generations，不是 chat/completions，配进本系统会必然失败'
    }
  } else if (!caps.includes('toolCall') && modelDialog.form.systemFit === 'SUPPORTED') {
    modelDialog.form.systemFit = 'PARTIAL'
    if (!modelDialog.form.fitNote) {
      modelDialog.form.fitNote = '不支持工具调用：本系统的联网检索 / 连接器 / 表单闸都用不了'
    }
  }
}

/** 常用模型名下拉：预设 + 本轮实时拉取的厂商模型 + 当前值，去重后展示。 */
const presetModelOptions = computed(() =>
  withCurrent(Array.from(new Set([...presetModels.value, ...fetchedModels.value])), modelDialog.form.modelName),
)

/**
 * 一键拉取当前厂商的模型列表：用弹窗里现填的 baseUrl / Key 调厂商 /models，
 * 结果只作为候选合并进下拉，不自动覆盖用户已经输入的模型名。
 */
async function fetchProviderModels() {
  if (!canFetchModels.value || modelFetching.value) return
  modelFetching.value = true
  fetchModelHint.value = '正在拉取…'
  try {
    const resp = await fetchModels({
      providerType: modelDialog.form.providerType,
      baseUrl: modelDialog.form.baseUrl.trim(),
      apiKey: fetchApiKey(),
      apiKeyEnv: modelDialog.form.apiKeyEnv.trim(),
    })
    if (resp.ok === false) {
      fetchedModels.value = []
      fetchedDetails.value = []
      fetchModelHint.value = resp.message || '拉取失败，请检查接入地址与密钥'
    } else {
      fetchedModels.value = (resp.models || []).map((m) => String(m)).filter(Boolean)
      fetchedDetails.value = resp.details || []
      fetchModelHint.value = fetchedModels.value.length
        ? `已拉取 ${fetchedModels.value.length} 个模型（已标注类型与适用性），可点候选直接选用`
        : '厂商未返回可用模型，请检查接入地址与密钥'
    }
  } catch (e: any) {
    fetchedModels.value = []
    fetchedDetails.value = []
    fetchModelHint.value = e?.message || '拉取失败，请检查接入地址与密钥'
  } finally {
    modelFetching.value = false
  }
}

/**
 * 选了另一个预设标识时，把厂商一起切过去并重新套用整组预设。
 * 不做这一步的话，标识写 A、地址 / 模型候选还是 B，用户会把 A 家的 Key 配到 B 家地址上。
 */
function onProviderKeyChange(key: string) {
  const preset = modelPresets.value.find((p) => p.type === key)
  if (preset && preset.type !== modelDialog.form.providerType) {
    modelDialog.form.providerType = preset.type
    applyPreset()
  }
}

/** 最近校验时间：列表里只展示到秒，避免纳秒尾巴把表格撑宽。 */
function checkTime(v?: string | null): string {
  if (!v) return ''
  return v.replace('T', ' ').slice(0, 19)
}

function reasonText(reason: string): string {
  const map: Record<string, string> = {
    SAVE: '保存',
    DELETE: '删除',
    STATUS: '启停',
    DEFAULT: '设默认',
    ROLLBACK: '回滚',
  }
  return map[reason] || reason
}

async function loadModels() {
  loading.value = true
  errorMsg.value = ''
  try {
    models.value = (await listModels()) || []
    const presetResp = await listModelPresets()
    modelPresets.value = presetResp?.presets || []
    keyEncryptionWeak.value = !!presetResp?.keyEncryptionWeak
  } catch (e) {
    models.value = []
    errorMsg.value = apiError(e, '模型列表加载失败')
  } finally {
    loading.value = false
  }
}

/**
 * 选择 / 切换大模型类型时，同步刷新整组厂商相关字段。
 *
 * <p>不能只改 modelName：Base URL、模型候选、密钥环境变量名和 API Key 都属于同一个厂商，
 * 只换一半会让用户把 A 家的 Key 装到 B 家的地址上，校验失败后极难排查。
 * 这里按「上一次应用的厂商」判断真实切换，清空旧 Key 并重置校验态。</p>
 */
function applyPreset() {
  fetchedModels.value = []
  fetchedDetails.value = []
  fetchModelHint.value = ''
  const type = modelDialog.form.providerType
  const preset = modelPresets.value.find((p) => p.type === type)
  const previous = modelPresets.value.find((p) => p.type === appliedPresetType)
  const switched = !!appliedPresetType && appliedPresetType !== type
  if (switched) modelDialog.form.apiKey = ''

  if (!preset) {
    // 全预设表单里没有「手填 URL」入口：自定义厂商给一个自建网关预设地址，保证必填项可满足。
    modelDialog.form.baseUrl = EXTRA_BASE_URLS[0]
    modelDialog.form.modelName = ''
    modelDialog.form.apiKeyEnv = ''
  } else {
    if (!modelDialog.form.id) {
      // 用户没手改（或手改后仍是上一厂商默认值）才覆盖，避免抹掉自定义标识 / 名称。
      if (!modelDialog.form.providerKey || modelDialog.form.providerKey === appliedPresetType) {
        modelDialog.form.providerKey = preset.type
      }
      if (!modelDialog.form.name || modelDialog.form.name === previous?.label) {
        modelDialog.form.name = preset.label
      }
    }
    modelDialog.form.baseUrl = preset.baseUrl || EXTRA_BASE_URLS[0]
    modelDialog.form.modelName = preset.defaultModel
    modelDialog.form.apiKeyEnv = preset.apiKeyEnv || 'CUSTOM_API_KEY'
    modelDialog.form.temperature = preset.temperature
    modelDialog.form.maxContext = preset.maxContext
  }
  appliedPresetType = type
  nextTick(() => modelFormRef.value?.clearValidate())
}

function openModelDialog(row?: ModelItem) {
  if (row) {
    modelDialog.form = {
      id: row.id,
      providerKey: row.providerKey,
      providerType: row.providerType || (row.providerKey === 'echo' ? 'echo' : 'custom'),
      name: row.name,
      baseUrl: row.baseUrl,
      modelName: row.modelName,
      apiKeyEnv: row.apiKeyEnv,
      // 库里的明文永远不下发到前端：这里回显的是掩码，原样保存即表示「不修改密钥」
      apiKey: row.apiKeyMasked || '',
      temperature: row.temperature ?? 0.3,
      topP: row.topP ?? null,
      maxTokens: row.maxTokens ?? 0,
      presencePenalty: row.presencePenalty ?? 0,
      frequencyPenalty: row.frequencyPenalty ?? 0,
      maxContext: row.maxContext ?? 0,
      timeoutSeconds: row.timeoutSeconds ?? 120,
      retryAttempts: row.retryAttempts ?? 3,
      streamEnabled: row.streamEnabled ?? true,
      enabled: !!row.enabled,
      caps: capsOf(row),
      systemFit: row.systemFit || 'SUPPORTED',
      fitNote: row.fitNote || '',
    }
  } else {
    appliedPresetType = ''
    modelDialog.form = {
      id: 0,
      providerKey: '',
      providerType: 'minimax',
      name: '',
      baseUrl: '',
      modelName: '',
      apiKeyEnv: '',
      apiKey: '',
      temperature: 0.3,
      topP: null,
      maxTokens: 0,
      presencePenalty: 0,
      frequencyPenalty: 0,
      maxContext: 0,
      timeoutSeconds: 120,
      retryAttempts: 3,
      streamEnabled: true,
      enabled: true,
      caps: [] as string[],
      systemFit: 'SUPPORTED',
      fitNote: '',
    }
    applyPreset()
  }
  if (row) appliedPresetType = modelDialog.form.providerType
  fetchedModels.value = []
  fetchedDetails.value = []
  fetchModelHint.value = ''
  nextTick(() => modelFormRef.value?.clearValidate())
  modelDialog.visible = true
}

/** 配置历史：每次写操作前的全量快照，用于一键回滚 */
async function openHistory() {
  historyDialog.visible = true
  historyDialog.loading = true
  try {
    historyDialog.rows = (await listModelHistory()) || []
  } catch (e) {
    historyDialog.rows = []
    ElMessage.error(apiError(e, '历史版本加载失败'))
  } finally {
    historyDialog.loading = false
  }
}

async function doRollback(row: ModelConfigHistoryItem) {
  try {
    await ElMessageBox.confirm(
      `将把当前模型配置整体替换为「#${row.id} · ${reasonText(row.reason)} · ${row.total} 个模型」这一版，并立即生效。是否继续？`,
      '回滚确认',
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    const res = await rollbackModel(row.id)
    ElMessage.success(
      res?.synced
        ? `已回滚到 #${row.id}（${res.restored} 个模型），已热更新生效`
        : `已回滚到 #${row.id}（${res?.restored ?? 0} 个模型），但未同步到模型服务，请点「同步到模型服务」重试`,
    )
    historyDialog.visible = false
    await loadModels()
  } catch (e) {
    ElMessage.error(apiError(e, '回滚失败'))
  }
}

async function doSync() {
  syncing.value = true
  try {
    const res = await syncModels()
    if (res?.synced) ElMessage.success(`已同步 ${res.total} 个模型到模型服务，立即生效`)
    else ElMessage.warning('同步未确认成功：模型服务可能不可达，请检查后重试')
    await loadModels()
  } catch (e) {
    ElMessage.error(apiError(e, '同步失败'))
  } finally {
    syncing.value = false
  }
}

async function saveModelForm() {
  try {
    await modelFormRef.value?.validate()
  } catch {
    ElMessage.error('请先修正表单中标红的必填项')
    return
  }

  const payload: Record<string, unknown> = {
    ...modelDialog.form,
    providerKey: modelDialog.form.providerKey.trim(),
    name: modelDialog.form.name.trim(),
    baseUrl: modelDialog.form.baseUrl.trim(),
    modelName: modelDialog.form.modelName.trim(),
    apiKeyEnv: modelDialog.form.apiKeyEnv.trim(),
    apiKey: modelDialog.form.apiKey.trim(),
  }
  // 能力勾选数组 → 后端四个布尔列（V121）。caps 本身不是后端字段，必须删掉，
  // 否则会被当成未知属性忽略（还算好）甚至触发反序列化问题。
  const caps = new Set(modelDialog.form.caps)
  payload.capMultimodal = caps.has('multimodal')
  payload.capReasoning = caps.has('reasoning')
  payload.capImageGen = caps.has('imageGen')
  payload.capToolCall = caps.has('toolCall')
  delete payload.caps
  payload.fitNote = (modelDialog.form.fitNote || '').trim() || null
  if (!modelDialog.form.id && models.value.some((m) => m.providerKey === payload.providerKey)) {
    ElMessage.error(`模型标识「${String(payload.providerKey)}」已存在，请换一个唯一标识`)
    return
  }

  modelDialog.saving = true
  try {
    const saved = await saveModel(payload)
    // 后端会回执是否真的热更新到 agent：落库成功但推送失败时不能报「已生效」
    if (saved?.syncState === 'PENDING') {
      ElMessage.warning('配置已保存，但未同步到模型服务（agent 可能离线）。请稍后点「同步到模型服务」。')
    } else {
      ElMessage.success('模型配置已保存并推送 agent 热加载，立即生效')
    }
    modelDialog.visible = false
    await loadModels()
  } catch (e) {
    ElMessage.error(apiError(e, '保存失败'))
  } finally {
    modelDialog.saving = false
  }
}

async function makeDefault(row: ModelItem) {
  try {
    await setDefaultModel(row.providerKey)
    ElMessage.success(`默认模型已切换为「${row.name}」，立即生效`)
    await loadModels()
  } catch (e) {
    ElMessage.error(apiError(e, '操作失败'))
  }
}

/** 启动 / 停用：启动时后端先做连通性校验，不通过会把原因抛回来（模型保持停用）。 */
async function toggleModel(row: ModelItem, enabled: boolean) {
  modelChecking.value = row.providerKey
  try {
    const res = await setModelStatus(row.providerKey, enabled)
    ElMessage.success(res?.message || (enabled ? '已启用' : '已停用'))
    await loadModels()
  } catch (e) {
    ElMessage.error(apiError(e, enabled ? '启用失败' : '停用失败'))
    await loadModels()
  } finally {
    modelChecking.value = ''
  }
}

/** 只做连通性校验，不改启用状态。 */
async function checkModel(row: ModelItem) {
  modelChecking.value = row.providerKey
  try {
    const res: ModelCheckResult = await testModel(row.providerKey)
    if (res?.ok) {
      ElMessage.success(res.message || '连通性校验通过')
    } else {
      ElMessage.warning(res?.message || '连通性校验未通过')
    }
  } catch (e) {
    ElMessage.error(apiError(e, '校验失败'))
  } finally {
    modelChecking.value = ''
    // 校验结果已落库：必须回拉列表，否则管理端弹完消息就看不到状态，
    // 也无法确认用户端置顶排序所依赖的 last_check_ok 真的写进去了。
    await loadModels()
  }
}

async function removeModel(row: ModelItem) {
  try {
    await ElMessageBox.confirm(
      `确认删除模型「${row.name}」？删除后用户端将不再显示该模型，也无法再调用它。`,
      '删除确认',
      { type: 'warning' },
    )
    const res = await deleteModel(row.providerKey)
    // synced=false 说明 agent 离线、内存里那条还在；但用户端调用已被服务端按库拦住，
    // 所以这不是「删除没生效」，只是「模型服务稍后补推」。
    if (res && res.synced === false) {
      ElMessage.warning('已删除，用户端已无法调用。模型服务当前离线，稍后会自动补推（或点「同步到模型服务」）。')
    } else {
      ElMessage.success('已删除，用户端不再显示该模型')
    }
    await loadModels()
  } catch (e) {
    if ((e as string) !== 'cancel') ElMessage.error(apiError(e, '删除失败'))
  }
}

/** 只拉当前菜单项要用的那一块，别为看不见的页签发请求。 */
function loadSection() {
  switch (section.value) {
    // 角色与权限点合并成一页：两块字典都要拉，页签切换是纯前端行为
    case 'auth':
      return Promise.all([loadRoles(), loadPermissions()])
    case 'apps':
      return loadApps()
    case 'models':
      return loadModels()
  }
}

// 四个路由共用同一个组件实例，onMounted 不会再触发，必须靠 watch 重新取数
watch(section, loadSection)
onMounted(loadSection)
</script>

<style scoped>
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.cell-sub {
  margin-top: 2px;
  color: var(--el-text-color-secondary);
  font-size: 11px;
  line-height: 1.4;
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cell-sub.err { color: var(--el-color-danger); }

/* 模型能力标签（V121）：多个标签换行排布，标签之间留一点间隙 */
.cap-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: center;
}

/* 下拉项里模型名后面的标注：靠右排，不挤占模型名 */
.opt-tags {
  float: right;
  display: inline-flex;
  gap: 4px;
  margin-left: 12px;
}

/* 操作列四个按钮强制单行：el-button 默认带 margin-left，列宽不够时会折成两行 */
.row-ops {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 4px;
}
.row-ops .el-button {
  margin-left: 0;
  margin-right: 0;
  padding-left: 4px;
  padding-right: 4px;
}
</style>
