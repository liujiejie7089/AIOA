<template>
  <div>
    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="连接器授权（平台管理员）"
      description="把专项连接器分配给指定租户：分配后该租户管理员仍需在「连接器配置」里启用；撤销会同步停用其接入，下一次调用立即失效。平台直调开关只代表平台管理员可以用自己的身份调用，不代表租户获得权限。"
      style="margin-bottom: 12px"
    />

    <el-row :gutter="12">
      <el-col :span="5">
        <el-card shadow="never">
          <template #header><span>可分配连接器</span></template>
          <el-menu :default-active="code" @select="selectCode">
            <el-menu-item v-for="c in connectors" :key="c.code" :index="c.code">
              {{ c.name || c.code }}
              <span class="muted small">{{ c.accessMode }}</span>
            </el-menu-item>
          </el-menu>
          <el-empty v-if="!loading && !connectors.length" description="暂无按租户接入的连接器" :image-size="48" />
        </el-card>
      </el-col>

      <el-col :span="19">
        <el-card shadow="never" v-loading="loading">
          <template #header>
            <div class="card-header">
              <span>{{ currentName }} · 已分配租户（{{ assignments.length }}）</span>
              <div>
                <span class="muted small" style="margin-right: 8px">
                  平台直调：{{ platformCall?.enabled ? '已开启' : '已关闭' }}
                </span>
                <el-button text type="primary" size="small" @click="togglePlatformCall">
                  {{ platformCall?.enabled ? '关闭平台直调' : '开启平台直调' }}
                </el-button>
                <el-button type="primary" size="small" @click="openGrant">分配租户</el-button>
              </div>
            </div>
          </template>

          <el-tabs v-model="tab">
            <el-tab-pane label="分配清单" name="list">
              <el-table :data="assignments" stripe size="small">
                <el-table-column label="租户" min-width="150">
                  <template #default="{ row }">{{ row.tenantName || ('#' + row.tenantId) }}</template>
                </el-table-column>
                <el-table-column label="状态" width="110">
                  <template #default="{ row }">
                    <el-tag :type="row.enabled ? 'success' : 'info'" effect="plain" size="small">
                      {{ row.enabled ? '已分配' : '已撤销' }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="租户接入" width="110">
                  <template #default="{ row }">
                    <el-tag :type="row.tenantEnabled ? 'success' : 'warning'" effect="plain" size="small">
                      {{ row.tenantEnabled ? '已启用' : '未启用' }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="分配方式" width="140">
                  <template #default="{ row }">{{ modeText(row.grantMode) }}</template>
                </el-table-column>
                <el-table-column label="原因" min-width="160" prop="reason" />
                <el-table-column label="操作人 / 时间" min-width="150">
                  <template #default="{ row }">
                    <div class="muted small">{{ row.assignedBy ?? '—' }}</div>
                    <div class="muted small">{{ fmt(row.assignedAt) }}</div>
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="140" fixed="right">
                  <template #default="{ row }">
                    <el-button v-if="row.enabled" text type="danger" size="small" @click="doRevoke(row)">撤销</el-button>
                    <el-button v-else text type="primary" size="small" @click="reGrant(row)">重新分配</el-button>
                  </template>
                </el-table-column>
              </el-table>
              <el-empty v-if="!loading && !assignments.length" description="尚无租户被分配此连接器" :image-size="56" />
            </el-tab-pane>

            <el-tab-pane label="授权日志" name="grantLog">
              <el-table :data="grantLogs" stripe size="small">
                <el-table-column label="时间" width="170">
                  <template #default="{ row }">{{ fmt(row.createdAt) }}</template>
                </el-table-column>
                <el-table-column label="动作" width="150" prop="action" />
                <el-table-column label="租户" width="90" prop="tenantId" />
                <el-table-column label="操作人" width="90" prop="actorId" />
                <el-table-column label="原因" min-width="180" prop="reason" />
              </el-table>
            </el-tab-pane>

            <el-tab-pane label="调用审计" name="toolAudit">
              <div style="margin-bottom: 8px">
                <el-radio-group v-model="auditScope" size="small" @change="loadToolAudit">
                  <el-radio-button label="">全部</el-radio-button>
                  <el-radio-button label="PLATFORM">平台直调</el-radio-button>
                  <el-radio-button label="TENANT">租户调用</el-radio-button>
                </el-radio-group>
              </div>
              <el-table :data="toolAudits" stripe size="small">
                <el-table-column label="时间" width="170">
                  <template #default="{ row }">{{ fmt(row.createdAt) }}</template>
                </el-table-column>
                <el-table-column label="调用面" width="100" prop="callerScope" />
                <el-table-column label="归属租户" width="100" prop="effectiveTenantId" />
                <el-table-column label="工具" min-width="180" prop="toolName" />
                <el-table-column label="结果" width="80">
                  <template #default="{ row }">{{ row.ok ? '成功' : '拒绝' }}</template>
                </el-table-column>
                <el-table-column label="说明" min-width="200" prop="error" />
              </el-table>
            </el-tab-pane>
          </el-tabs>
        </el-card>
      </el-col>
    </el-row>

    <el-dialog v-model="grantDlg" title="分配连接器给租户" width="480px">
      <el-form label-width="96px">
        <el-form-item label="目标租户">
          <el-select v-model="form.tenantId" filterable placeholder="按名称或 ID 搜索" style="width: 100%">
            <el-option v-for="t in tenants" :key="t.id" :label="`${t.name || t.code || t.id}（#${t.id}）`" :value="t.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="分配方式">
          <el-radio-group v-model="form.grantMode">
            <el-radio label="ELIGIBILITY_ONLY">仅授权资格</el-radio>
            <el-radio label="PROVISIONED">并代租户启用</el-radio>
          </el-radio-group>
          <div class="muted small">默认只给资格，租户管理员自行启用；代启用会直接把该租户的接入开关打开。</div>
        </el-form-item>
        <el-form-item label="原因">
          <el-input v-model="form.reason" type="textarea" :rows="2" placeholder="会写入授权审计，必填" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="grantDlg = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="doGrant">确认分配</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ApiError } from '@/api'
import {
  listGrantConnectors, listAssignments, grantAssignment, revokeAssignment,
  getPlatformCall, setPlatformCall, listGrantLog, listToolAudit, listPlatformTenants,
  type GrantConnector, type ConnectorAssignment, type PlatformCallState, type TenantOption
} from '@/api/connectorGrant'

function errText(e: unknown, fallback: string) {
  if (e instanceof ApiError) return e.message || fallback
  const d = (e as { response?: { data?: { message?: string } } })?.response?.data
  return d?.message || fallback
}

function fmt(v?: string | null) {
  return v ? String(v).replace('T', ' ').slice(0, 19) : '—'
}

function modeText(m?: string) {
  return m === 'PROVISIONED' ? '资格 + 代启用' : '仅授权资格'
}

const loading = ref(false)
const saving = ref(false)
const connectors = ref<GrantConnector[]>([])
const tenants = ref<TenantOption[]>([])
const assignments = ref<ConnectorAssignment[]>([])
const platformCall = ref<PlatformCallState | null>(null)
const grantLogs = ref<unknown[]>([])
const toolAudits = ref<unknown[]>([])
const code = ref('')
const tab = ref('list')
const auditScope = ref('')
const grantDlg = ref(false)
const form = ref<{ tenantId: number | null; grantMode: 'ELIGIBILITY_ONLY' | 'PROVISIONED'; reason: string }>({
  tenantId: null, grantMode: 'ELIGIBILITY_ONLY', reason: ''
})

const currentName = computed(() =>
  connectors.value.find((c) => c.code === code.value)?.name || code.value || '（未选择）')

async function reload() {
  loading.value = true
  try {
    connectors.value = await listGrantConnectors()
    tenants.value = await listPlatformTenants()
    if (!code.value && connectors.value.length) code.value = connectors.value[0].code
    await loadCurrent()
  } catch (e: unknown) {
    ElMessage.error('授权数据加载失败：' + errText(e, '后端异常'))
  } finally {
    loading.value = false
  }
}

async function loadCurrent() {
  if (!code.value) return
  try {
    const [a, p, g] = await Promise.all([
      listAssignments(code.value), getPlatformCall(code.value), listGrantLog(code.value)
    ])
    assignments.value = a || []
    platformCall.value = p
    grantLogs.value = g || []
    await loadToolAudit()
  } catch (e: unknown) {
    ElMessage.error('连接器授权详情加载失败：' + errText(e, '后端异常'))
  }
}

async function loadToolAudit() {
  if (!code.value) return
  try {
    toolAudits.value = await listToolAudit(code.value, auditScope.value || undefined) || []
  } catch { toolAudits.value = [] }
}

function selectCode(c: string) {
  code.value = c
  loadCurrent()
}

function openGrant() {
  form.value = { tenantId: null, grantMode: 'ELIGIBILITY_ONLY', reason: '' }
  grantDlg.value = true
}

function reGrant(row: ConnectorAssignment) {
  form.value = { tenantId: row.tenantId, grantMode: 'ELIGIBILITY_ONLY', reason: '' }
  grantDlg.value = true
}

async function doGrant() {
  if (!form.value.tenantId) { ElMessage.warning('请选择目标租户'); return }
  if (!form.value.reason.trim()) { ElMessage.warning('请填写分配原因（会写入审计）'); return }
  saving.value = true
  try {
    await grantAssignment(code.value, form.value.tenantId, form.value.reason.trim(), form.value.grantMode)
    ElMessage.success('已分配')
    grantDlg.value = false
    await loadCurrent()
  } catch (e: unknown) {
    ElMessage.error('分配失败：' + errText(e, '后端异常'))
  } finally {
    saving.value = false
  }
}

async function doRevoke(row: ConnectorAssignment) {
  try {
    await ElMessageBox.confirm(
      `撤销后「${row.tenantName || row.tenantId}」立即失去该连接器权限，是否继续？`, '撤销分配',
      { type: 'warning', confirmButtonText: '撤销', cancelButtonText: '取消' })
  } catch { return }
  const reason = await ElMessageBox.prompt('请填写撤销原因（写入审计）', '撤销原因', {
    inputPattern: /\S+/, inputErrorMessage: '原因不能为空', confirmButtonText: '确定', cancelButtonText: '取消'
  }).catch(() => null)
  if (!reason) return
  try {
    await revokeAssignment(code.value, row.tenantId, reason.value)
    ElMessage.success('已撤销')
    await loadCurrent()
  } catch (e: unknown) {
    ElMessage.error('撤销失败：' + errText(e, '后端异常'))
  }
}

async function togglePlatformCall() {
  const next = !platformCall.value?.enabled
  const reason = await ElMessageBox.prompt(
    next ? '开启后平台管理员可用自己的账号直调该连接器' : '关闭后平台管理员将失去直调能力',
    next ? '开启平台直调' : '关闭平台直调',
    { inputPattern: /\S+/, inputErrorMessage: '原因不能为空', confirmButtonText: '确定', cancelButtonText: '取消' }
  ).catch(() => null)
  if (!reason) return
  try {
    platformCall.value = await setPlatformCall(code.value, next, reason.value)
    ElMessage.success('平台直调开关已更新')
    await loadCurrent()
  } catch (e: unknown) {
    ElMessage.error('开关更新失败：' + errText(e, '后端异常'))
  }
}

watch(code, () => loadCurrent())
onMounted(reload)
</script>

<style scoped>
.card-header { display: flex; justify-content: space-between; align-items: center; }
.muted { color: #909399; }
.small { font-size: 12px; }
</style>
