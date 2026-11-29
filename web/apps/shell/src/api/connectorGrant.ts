import { http, unwrap } from './index'

/**
 * 平台管理员「非遗连接器指定给租户使用」（V120 / docs/106）。
 *
 * 与 `/connector-access`（租户自己启用）严格分工：这里只由平台管理员调用，
 * 后端每个端点都做 ROLE_ADMIN 判据；撤销时同步停用目标租户的接入行，立即生效。
 */

export interface GrantConnector {
  code: string
  name: string
  accessMode: string
  platformCallEnabled: boolean
}

export interface ConnectorAssignment {
  id: number
  connectorCode: string
  tenantId: number
  tenantName?: string
  enabled: boolean
  grantMode?: 'ELIGIBILITY_ONLY' | 'PROVISIONED'
  reason?: string
  assignedBy?: number | null
  assignedAt?: string | null
  revokedBy?: number | null
  revokedAt?: string | null
  /** 租户侧是否已启用接入：分配了资格 ≠ 租户已能调用 */
  tenantEnabled?: boolean
}

export interface PlatformCallState {
  code: string
  enabled: boolean
  updatedBy?: number | null
  updatedAt?: string | null
}

export interface TenantOption {
  id: number
  code?: string
  name?: string
  status?: string
}

export function listGrantConnectors() {
  return http.get('/admin/connector-grant/connectors').then((r) => unwrap<GrantConnector[]>(r))
}

export function listAssignments(code: string) {
  return http.get(`/admin/connector-grant/${code}/assignments`).then((r) => unwrap<ConnectorAssignment[]>(r))
}

export function grantAssignment(code: string, tenantId: number, reason: string,
                                grantMode: 'ELIGIBILITY_ONLY' | 'PROVISIONED') {
  return http.put(`/admin/connector-grant/${code}/assignments/${tenantId}`, { grantMode, reason })
    .then((r) => unwrap<ConnectorAssignment>(r))
}

export function revokeAssignment(code: string, tenantId: number, reason: string) {
  return http.request({
    method: 'delete',
    url: `/admin/connector-grant/${code}/assignments/${tenantId}`,
    data: { reason }
  }).then((r) => unwrap<ConnectorAssignment>(r))
}

export function getPlatformCall(code: string) {
  return http.get(`/admin/connector-grant/${code}/platform-call`).then((r) => unwrap<PlatformCallState>(r))
}

export function setPlatformCall(code: string, enabled: boolean, reason: string) {
  return http.put(`/admin/connector-grant/${code}/platform-call`, { enabled, reason })
    .then((r) => unwrap<PlatformCallState>(r))
}

export function listGrantLog(code: string, limit = 50) {
  return http.get(`/admin/connector-grant/${code}/grant-log`, { params: { limit } })
    .then((r) => unwrap<unknown[]>(r))
}

export function listToolAudit(code: string, scope: string | undefined, limit = 50) {
  return http.get(`/admin/connector-grant/${code}/tool-audit`, { params: { scope, limit } })
    .then((r) => unwrap<unknown[]>(r))
}

/** 平台租户列表（后端 /admin/tenants 已限 ROLE_ADMIN）。 */
export function listPlatformTenants() {
  return http.get('/admin/tenants').then((r) => unwrap<TenantOption[]>(r))
}
