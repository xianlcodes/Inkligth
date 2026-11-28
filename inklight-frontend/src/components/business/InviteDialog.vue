<template>
  <el-dialog
    v-model="visible"
    :title="`邀请好友 · 免费额度 +${inviteReward} 篇`"
    width="440px"
  >
    <div class="invite-dialog">
      <p class="invite-tip">
        每成功邀请 1 位好友注册研墨，你的免费翻译额度
        <strong>+{{ inviteReward }} 篇</strong>（好友注册成功后立即到账）
      </p>

      <div class="invite-code-box" v-loading="loading">
        <template v-if="myCode">
          <div class="code-label">我的邀请码</div>
          <div class="code-value">{{ myCode }}</div>
          <div class="invite-actions">
            <el-button type="primary" size="small" @click="copyText(myCode)">复制邀请码</el-button>
            <el-button size="small" @click="copyText(inviteLink)">复制注册链接</el-button>
          </div>
        </template>
        <template v-else>
          <el-button type="primary" size="small" :loading="generating" @click="generate">
            生成我的邀请码
          </el-button>
        </template>
      </div>

      <div v-if="invitedUsers.length > 0" class="invited-list">
        <div class="invited-title">已邀请好友（{{ invitedUsers.length }}）</div>
        <div v-for="(u, idx) in invitedUsers" :key="idx" class="invited-item">
          <span class="invited-email">{{ maskEmail(u.email) }}</span>
          <el-tag size="small" type="success" effect="plain">已到账</el-tag>
        </div>
      </div>
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  getInvitations, generateInvitationCode,
  type InvitedUser,
} from '@/api/invitation'
import { useAuthStore } from '@/stores/auth'
import { usePlatformMeta } from '@/composables/usePlatformMeta'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ (e: 'update:modelValue', val: boolean): void }>()

const visible = computed({
  get: () => props.modelValue,
  set: (val) => emit('update:modelValue', val),
})

const authStore = useAuthStore()
const { inviteReward } = usePlatformMeta()

const loading = ref(false)
const generating = ref(false)
const myCode = ref('')
const inviteLink = ref('')
const invitedUsers = ref<InvitedUser[]>([])

watch(visible, async (v) => {
  if (!v) return
  loading.value = true
  try {
    const data = await getInvitations()
    myCode.value = data.codes[0]?.code || ''
    inviteLink.value = myCode.value
      ? `${location.origin}/register?invite=${myCode.value}`
      : ''
    invitedUsers.value = data.invited_users
  } catch {
    // 列表拉取失败不阻塞弹窗
  } finally {
    loading.value = false
  }
})

async function generate() {
  generating.value = true
  try {
    const data = await generateInvitationCode()
    myCode.value = data.code
    inviteLink.value = `${location.origin}/register?invite=${data.code}`
    ElMessage.success('邀请码已生成')
  } catch (e: any) {
    const raw = e.response?.data?.detail
    ElMessage.error(typeof raw === 'string' ? raw : raw?.message || '生成失败')
  } finally {
    generating.value = false
  }
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制')
  } catch {
    ElMessage.error('复制失败，请手动选择复制')
  }
}

function maskEmail(email: string) {
  if (!email.includes('@')) return email
  const [name, domain] = email.split('@')
  return `${name.slice(0, 2)}***@${domain}`
}
</script>

<style scoped>
.invite-tip {
  margin: 0 0 14px;
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.6;
}
.invite-tip strong {
  color: var(--accent-primary);
  font-size: 15px;
}
.invite-code-box {
  border: 1px dashed var(--border-color);
  border-radius: 10px;
  padding: 16px;
  text-align: center;
  background: var(--bg-tertiary);
}
.code-label {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 6px;
}
.code-value {
  font-size: 26px;
  font-weight: 700;
  letter-spacing: 4px;
  color: var(--accent-primary);
  margin-bottom: 12px;
}
.invite-actions {
  display: flex;
  justify-content: center;
  gap: 8px;
}
.invited-list {
  margin-top: 14px;
}
.invited-title {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 6px;
}
.invited-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 4px;
  font-size: 13px;
  border-bottom: 1px dashed var(--border-color);
}
.invited-item:last-child {
  border-bottom: none;
}
.invited-email {
  color: var(--text-secondary);
}
</style>
