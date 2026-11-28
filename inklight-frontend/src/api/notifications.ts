import apiClient from './client'

export interface NotificationItem {
  id: string
  type: string
  title: string
  content: string | null
  is_read: boolean
  created_at: string
}

export interface NotificationListResponse {
  items: NotificationItem[]
  unread_count: number
}

export async function getNotifications() {
  return apiClient.get<NotificationListResponse>('/notifications')
}

export async function markNotificationRead(id: string) {
  return apiClient.post(`/notifications/${encodeURIComponent(id)}/read`)
}

export async function markAllNotificationsRead() {
  return apiClient.post('/notifications/read-all')
}

export async function deleteNotification(id: string) {
  return apiClient.delete(`/notifications/${encodeURIComponent(id)}`)
}
