import { ref } from 'vue'
import axios from 'axios'

/** 公开营销数字（免登录可读，模块级缓存一次即可） */
const inviteReward = ref(2)
let loaded = false

export function usePlatformMeta() {
  if (!loaded) {
    loaded = true
    axios.get('/api/v1/public/quota-info')
      .then((res) => {
        inviteReward.value = res.data.invite_reward_quota ?? 2
      })
      .catch(() => { /* 拉取失败用默认值 2 */ })
  }
  return { inviteReward }
}
