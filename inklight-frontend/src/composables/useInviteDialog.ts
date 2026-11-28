import { ref } from 'vue'

/** 全局共享的邀请弹窗开关：侧边栏额度卡片、翻译弹窗、新手引导都能唤起 */
export const inviteDialogVisible = ref(false)

export function openInviteDialog() {
  inviteDialogVisible.value = true
}
