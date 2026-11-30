import apiClient from './client'

export interface StatsOverview {
  total_users: number
  total_literatures: number
  total_read_literatures: number
  total_unread_literatures: number
  total_reading_literatures: number
  total_notes: number
  total_presentations: number
}

export interface TrendPoint {
  date: string
  value: number
}

export interface TimeSeriesStats {
  new_users: TrendPoint[]
  new_literatures: TrendPoint[]
  reading_activity: TrendPoint[]
}

export interface AdminUser {
  id: string
  email: string
  username: string | null
  is_admin: boolean
  literature_count: number
  last_login_at: string | null
  created_at: string
  updated_at: string
  recall_sent_types?: string[]
}

export interface AdminUserListResponse {
  total: number
  items: AdminUser[]
}

export interface OperationLog {
  id: string
  user_id: string | null
  user_email: string | null
  action: string
  resource: string | null
  resource_id: string | null
  detail: string | null
  ip_address: string | null
  status: string
  created_at: string
}

export interface OperationLogListResponse {
  total: number
  items: OperationLog[]
}

export interface SystemConfigItem {
  id: string
  key: string
  value: string | null
  category: string
  config_type: string
  label: string | null
  description: string | null
  default_value: string | null
  valid_values: string | null
  example: string | null
  is_critical: boolean
  requires_restart: boolean
  scope: string
  sort_order: number
  updated_at: string
}

export interface SystemConfigListResponse {
  items: SystemConfigItem[]
}

export interface SystemConfigCreatePayload {
  key: string
  value?: string | null
  category?: string
  config_type?: string
  label?: string | null
  description?: string | null
  default_value?: string | null
  valid_values?: string | null
  example?: string | null
  is_critical?: boolean
  requires_restart?: boolean
  scope?: string
  sort_order?: number
}

export interface SystemConfigUpdatePayload {
  value?: string | null
  category?: string
  config_type?: string
  label?: string | null
  description?: string | null
  default_value?: string | null
  valid_values?: string | null
  example?: string | null
  is_critical?: boolean
  requires_restart?: boolean
  scope?: string
  sort_order?: number
}

export interface ConfigChangeLog {
  id: string
  config_key: string
  old_value: string | null
  new_value: string | null
  changed_by: string | null
  changed_at: string
}

export interface ConfigChangeLogListResponse {
  items: ConfigChangeLog[]
}

export function getStatsOverview() {
  return apiClient.get<StatsOverview>('/admin/stats/overview')
}

export function getStatsTimeseries(period: string) {
  return apiClient.get<TimeSeriesStats>('/admin/stats/timeseries', { params: { period } })
}

export function getAdminUsers(params?: {
  skip?: number; limit?: number; search?: string; segment?: string
  min_lits?: number; max_lits?: number
  created_from?: string; created_to?: string
  login_from?: string; login_to?: string
}) {
  return apiClient.get<AdminUserListResponse>('/admin/users', { params })
}

export function updateAdminUser(userId: string, data: { is_admin?: boolean; password?: string }) {
  return apiClient.patch(`/admin/users/${userId}`, data)
}

export function getOperationLogs(params?: { skip?: number; limit?: number; user_id?: string; action?: string }) {
  return apiClient.get<OperationLogListResponse>('/admin/logs', { params })
}

export function getSystemConfigs() {
  return apiClient.get<SystemConfigListResponse>('/admin/config')
}

export function createSystemConfig(data: SystemConfigCreatePayload) {
  return apiClient.post<SystemConfigItem>('/admin/config', data)
}

export function updateSystemConfig(key: string, data: SystemConfigUpdatePayload) {
  return apiClient.put<SystemConfigItem>(`/admin/config/${encodeURIComponent(key)}`, data)
}

export function deleteSystemConfig(key: string) {
  return apiClient.delete(`/admin/config/${encodeURIComponent(key)}`)
}

export function getConfigChangeHistory(key: string) {
  return apiClient.get<ConfigChangeLogListResponse>(`/admin/config/${encodeURIComponent(key)}/history`)
}

// ---------------------------------------------------------------------------
// 系统日志（应用运行日志在线查看，区别于操作审计 /admin/logs）
// ---------------------------------------------------------------------------
export interface SystemLogContentResponse {
  name: string
  total_lines: number
  returned_lines: number
  truncated: boolean
  lines: string[]
}

export function getSystemLogContent(params: {
  name: string
  lines?: number
  level?: string
  keyword?: string
}) {
  return apiClient.get<SystemLogContentResponse>('/admin/system-logs/content', { params })
}

export function getSystemLogBlob(name: string) {
  return apiClient.get<Blob>('/admin/system-logs/download', {
    params: { name },
    responseType: 'blob',
  })
}

export interface SystemLogFileStats {
  name: string
  size_bytes: number
  modified_at: string
  error_count: number
  warning_count: number
}

export interface SystemLogStatsResponse {
  files: SystemLogFileStats[]
  log_level: string
}

export function getSystemLogStats() {
  return apiClient.get<SystemLogStatsResponse>('/admin/system-logs/stats')
}

export function setSystemLogLevel(level: string) {
  return apiClient.post<{ level: string }>('/admin/system-logs/level', { level })
}

export function clearSystemLog(name: string) {
  return apiClient.post<{ name: string; cleared_bytes: number }>('/admin/system-logs/clear', { name })
}

export function deleteSystemLog(name: string) {
  return apiClient.delete<{ message: string }>(`/admin/system-logs/${encodeURIComponent(name)}`)
}


/** 管理员手动向指定用户发送召回邮件（每用户每类型仍限一封） */
export function sendRecallEmails(payload: {
  recall_type: string
  user_ids: string[]
  segment?: string; search?: string
  min_lits?: number; max_lits?: number
  created_from?: string; created_to?: string
  login_from?: string; login_to?: string
}) {
  // 后端立即返回 {queued, skipped, total}，实际发送在后台进行
  return apiClient.post<{ sent: number; failed: number; total: number; errors?: string[] }>(
    '/admin/recall-emails/send',
    payload,
  )
}

export interface NotificationBroadcastPayload {
  target: 'all' | 'users' | 'segment'
  emails?: string[]
  segment?: 'no_engine' | 'has_engine' | 'never_used' | null
  title: string
  content?: string | null
}

export async function previewNotificationBroadcast(payload: NotificationBroadcastPayload) {
  return apiClient.post<{ count: number }>('/admin/notifications/preview', payload)
}

export async function broadcastNotification(payload: NotificationBroadcastPayload) {
  return apiClient.post<{ count: number }>('/admin/notifications/broadcast', payload)
}
