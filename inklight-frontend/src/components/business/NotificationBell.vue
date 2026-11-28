<template>
  <el-popover
    v-model:visible="panelVisible"
    placement="bottom-end"
    :width="340"
    trigger="click"
    @show="loadList"
  >
    <template #reference>
      <el-badge :value="unreadCount" :hidden="unreadCount <= 0" :max="99">
        <button class="bell-btn" title="通知">
          <el-icon :size="18"><Bell /></el-icon>
        </button>
      </el-badge>
    </template>

    <div class="notif-panel">
      <div class="notif-header">
        <span class="notif-title">通知</span>
        <el-button
          v-if="items.length > 0 && unreadCount > 0"
          link size="small" type="primary" @click="readAll"
        >全部已读</el-button>
      </div>

      <div v-if="items.length === 0" class="notif-empty">暂无通知</div>

      <div v-else class="notif-list">
        <div
          v-for="n in items"
          :key="n.id"
          class="notif-item"
          :class="{ unread: !n.is_read }"
          @click="read(n)"
        >
          <div class="notif-item-title">
            <span class="dot" v-if="!n.is_read"></span>{{ n.title }}
            <el-icon
              class="notif-delete"
              title="删除"
              @click.stop="remove(n)"
            ><Trash2 /></el-icon>
          </div>
          <div v-if="n.content" class="notif-item-content">{{ n.content }}</div>
          <div class="notif-item-time">{{ formatTime(n.created_at) }}</div>
        </div>
      </div>
    </div>
  </el-popover>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { Bell, Trash2 } from 'lucide-vue-next'
import {
  getNotifications, markNotificationRead, markAllNotificationsRead, deleteNotification,
  type NotificationItem,
} from '@/api/notifications'

const panelVisible = ref(false)
const unreadCount = ref(0)
const items = ref<NotificationItem[]>([])
let pollTimer: ReturnType<typeof setInterval> | null = null

async function loadCount() {
  try {
    const res = await getNotifications()
    unreadCount.value = res.data.unread_count
    items.value = res.data.items
  } catch {
    // 静默：轮询失败不打扰用户
  }
}

async function loadList() {
  await loadCount()
}

async function read(n: NotificationItem) {
  if (n.is_read) return
  try {
    await markNotificationRead(n.id)
    n.is_read = true
    unreadCount.value = Math.max(0, unreadCount.value - 1)
  } catch {
    // 忽略
  }
}

async function remove(n: NotificationItem) {
  try {
    await deleteNotification(n.id)
    items.value = items.value.filter(x => x.id !== n.id)
    if (!n.is_read) unreadCount.value = Math.max(0, unreadCount.value - 1)
  } catch {
    // 忽略
  }
}

async function readAll() {
  try {
    await markAllNotificationsRead()
    items.value.forEach((n) => { n.is_read = true })
    unreadCount.value = 0
  } catch {
    // 忽略
  }
}

function formatTime(iso: string) {
  const d = new Date(iso)
  if (isNaN(d.getTime())) return ''
  const now = new Date()
  const diffMs = now.getTime() - d.getTime()
  if (diffMs < 60_000) return '刚刚'
  if (diffMs < 3_600_000) return `${Math.floor(diffMs / 60_000)} 分钟前`
  if (diffMs < 86_400_000) return `${Math.floor(diffMs / 3_600_000)} 小时前`
  return `${d.getMonth() + 1}-${d.getDate()}`
}

onMounted(() => {
  loadCount()
  // 轮询未读数（轻量：一次列表请求兼作未读数拉取）
  pollTimer = setInterval(loadCount, 60_000)
})

onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>

<style scoped>
.bell-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: var(--bg-overlay);
  color: var(--text-secondary);
  cursor: pointer;
  transition: all 0.15s;
}
.bell-btn:hover {
  color: var(--accent-primary);
  border-color: var(--accent-primary);
}
.notif-panel {
  max-height: 380px;
  overflow-y: auto;
}
.notif-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-color);
}
.notif-title {
  font-weight: 600;
  font-size: 14px;
}
.notif-empty {
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
  padding: 24px 0;
}
.notif-item {
  padding: 10px 4px;
  cursor: pointer;
  border-bottom: 1px dashed var(--border-color);
}
.notif-item:last-child {
  border-bottom: none;
}
.notif-item.unread .notif-item-title {
  font-weight: 600;
}
.notif-item-title {
  font-size: 13px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent-primary, #2c6b5e);
  flex-shrink: 0;
}
.notif-item-content {
  font-size: 12px;
  color: var(--text-secondary);
  margin-top: 4px;
  line-height: 1.5;
}
.notif-delete {
  margin-left: auto;
  color: var(--text-muted);
  opacity: 0;
  transition: opacity 0.15s;
  flex-shrink: 0;
}
.notif-delete:hover {
  color: var(--el-color-danger);
}
.notif-item:hover .notif-delete {
  opacity: 1;
}
.notif-item-time {
  font-size: 11px;
  color: var(--text-muted);
  margin-top: 4px;
}
</style>
