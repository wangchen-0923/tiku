<script setup lang="ts">
/**
 * 应用外壳分流。
 *
 * 1. 登录后的教师端：AppShell（左侧分组导航 + 主内容）
 * 2. 登录页 / 404：保留品牌顶栏，不显示业务导航
 * 3. 学生答题 / 手机采集：完全 bare，不挂任何教师端外壳
 *
 * ★ 学生不是这个应用的用户，不能给他看「概览 / 题库 / 试卷」；
 * ★ 登录页仍保留品牌顶栏，避免看起来像跳到了另一个应用。
 */
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AppShell from '@/components/ui/AppShell.vue'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const bare = computed(() => Boolean(route.meta.bare))
const simplePage = computed(
  () => route.name === 'Login' || route.name === 'NotFound',
)

/** 登录后的正常教师页面才使用完整应用外壳。 */
const useAppShell = computed(
  () => auth.isAuthenticated && !bare.value && !simplePage.value,
)

const showTopbar = computed(() => !bare.value)

const displayName = computed(
  () => auth.user?.real_name || auth.user?.username || '',
)

const roleLabel = computed(() =>
  auth.roleLabel === displayName.value ? '' : auth.roleLabel,
)

function handleLogout(): void {
  auth.logout()
  void router.push({ name: 'Login' })
}
</script>

<template>
  <AppShell
    v-if="useAppShell"
    :user-name="displayName"
    :role-label="roleLabel"
    :can-review="auth.can('platform.public.review')"
    @logout="handleLogout"
  >
    <RouterView />
  </AppShell>

  <div v-else class="zf-shell">
    <header v-if="showTopbar" class="zf-topbar">
      <RouterLink class="zf-topbar__brand" :to="{ name: 'Home' }">
        知否
        <small>中职机械制造技术</small>
      </RouterLink>
      <div class="zf-topbar__spacer" />
      <div class="zf-topbar__right">
        <template v-if="auth.isAuthenticated">
          <RouterLink class="zf-navlink zf-topbar__me" :to="{ name: 'Profile' }">
            {{ displayName }}
            <span v-if="roleLabel" class="zf-dim">· {{ roleLabel }}</span>
          </RouterLink>
          <el-button size="small" @click="handleLogout">退出</el-button>
        </template>
        <RouterLink
          v-else-if="!bare && route.name !== 'Login'"
          class="zf-navlink"
          :to="{ name: 'Login' }"
        >
          登录
        </RouterLink>
      </div>
    </header>

    <main class="zf-main" :class="{ 'zf-main--bare': bare }">
      <RouterView />
    </main>
  </div>
</template>

<style scoped>
.zf-topbar__spacer {
  flex: 1;
}
</style>
