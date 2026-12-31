<script setup lang="ts">
/**
 * 登录页（精密教研工作台 v2）。
 *
 * - 安全口径保持不变：后端对「用户不存在 / 密码错误」统一返回
 *   AUTH.INVALID_CREDENTIALS，前端原样展示后端 message，不枚举账号；
 * - 登录成功后按 `?redirect=` 跳回原深链接。
 */
import { ElMessage } from 'element-plus'
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const form = reactive({ username: '', password: '' })
const submitting = ref(false)
const isDev = import.meta.env.DEV

async function handleSubmit(): Promise<void> {
  if (!form.username || !form.password) {
    ElMessage.warning('请输入用户名与密码')
    return
  }
  submitting.value = true
  try {
    await auth.login(form.username, form.password)
    ElMessage.success('登录成功')
    const redirect = route.query.redirect
    await router.push(
      typeof redirect === 'string' && redirect ? redirect : { name: 'Home' },
    )
  } catch {
    ElMessage.error(auth.error || '登录失败')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="lg">
    <section class="lg__board">
      <aside class="lg__brandpane" aria-hidden="true">
        <div class="lg__gridbg" />
        <div class="lg__brandinner">
          <div class="lg__logo">
            <span class="lg__mark"><i /></span>
            <span>知否</span>
          </div>

          <div class="lg__hero">
            <h2>中职机械制造技术<br />题库与精准作业平台</h2>
            <div class="lg__flow">
              <span>知识溯源</span>
              <i>→</i>
              <span>导题组卷</span>
              <i>→</i>
              <span>扫卷批改</span>
              <i>→</i>
              <span>学情回流</span>
            </div>
          </div>

          <div class="lg__ruler">
            <span>GB/T 公差公式</span>
            <span>·</span>
            <span>机械制图配图</span>
            <span>·</span>
            <span>OMR 混合阅卷</span>
          </div>
        </div>
      </aside>

      <main class="lg__formpane">
        <div class="lg__formbox">
          <header class="lg__head">
            <h1 class="lg__title">登录工作台</h1>
          </header>

          <el-form label-position="top" @submit.prevent="handleSubmit">
            <el-form-item label="用户名">
              <el-input
                v-model="form.username"
                size="large"
                placeholder="请输入账号"
                autocomplete="username"
                @keyup.enter="handleSubmit"
              />
            </el-form-item>
            <el-form-item label="密码">
              <el-input
                v-model="form.password"
                type="password"
                size="large"
                placeholder="请输入密码"
                show-password
                autocomplete="current-password"
                @keyup.enter="handleSubmit"
              />
            </el-form-item>
            <el-button
              type="primary"
              size="large"
              class="lg__submit"
              :loading="submitting"
              @click="handleSubmit"
            >
              登录
            </el-button>
          </el-form>

          <el-alert
            v-if="auth.error"
            type="error"
            :closable="false"
            show-icon
            class="lg__err"
            :title="auth.error"
          />

          <p v-if="isDev" class="lg__dev">
            本地开发 · 127.0.0.1:8001
          </p>
        </div>
      </main>
    </section>
  </div>
</template>

<style scoped>
.lg {
  min-height: calc(100vh - var(--zf-layout-topbar));
  display: grid;
  place-items: center;
  padding: var(--zf-space-6);
  background: var(--zf-bg-page);
}

.lg__board {
  width: 100%;
  max-width: 920px;
  min-height: 520px;
  display: grid;
  grid-template-columns: 1.05fr 1fr;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xl);
  box-shadow: var(--zf-shadow-lg);
  overflow: hidden;
}

.lg__brandpane {
  position: relative;
  display: flex;
  flex-direction: column;
  padding: var(--zf-space-8);
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
  overflow: hidden;
}

/* 工程制图坐标网格纹理（克制低对比） */
.lg__gridbg {
  position: absolute;
  inset: 0;
  background-image:
    linear-gradient(rgba(255, 255, 255, 0.05) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255, 255, 255, 0.05) 1px, transparent 1px);
  background-size: 28px 28px;
  pointer-events: none;
}

.lg__brandinner {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  height: 100%;
  justify-content: space-between;
}

.lg__logo {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  font-size: var(--zf-text-lg);
  font-weight: var(--zf-weight-semibold);
  letter-spacing: 0.08em;
}

.lg__mark {
  position: relative;
  width: 30px;
  height: 30px;
  border: 1.5px solid rgba(255, 255, 255, 0.72);
  border-radius: var(--zf-radius-md);
}

.lg__mark i {
  position: absolute;
  right: 5px;
  bottom: 5px;
  width: 9px;
  height: 9px;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-brand);
}

.lg__hero h2 {
  margin: 0;
  font-size: 24px;
  font-weight: var(--zf-weight-semibold);
  line-height: 1.45;
  letter-spacing: 0.02em;
}

.lg__flow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-5);
  font-size: var(--zf-text-xs);
  color: rgba(255, 255, 255, 0.8);
}

.lg__flow span {
  padding: 3px 10px;
  border: 1px solid rgba(255, 255, 255, 0.18);
  border-radius: var(--zf-radius-pill);
  background: rgba(255, 255, 255, 0.06);
}

.lg__flow i {
  font-style: normal;
  color: rgba(255, 255, 255, 0.36);
}

.lg__ruler {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  color: rgba(255, 255, 255, 0.52);
  font-family: var(--zf-font-mono);
}

.lg__formpane {
  display: grid;
  place-items: center;
  padding: var(--zf-space-8);
}

.lg__formbox {
  width: 100%;
  max-width: 340px;
}

.lg__head {
  margin-bottom: var(--zf-space-6);
}

.lg__title {
  margin: 0;
  font-size: var(--zf-text-2xl);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-primary);
}

.lg__submit {
  width: 100%;
  margin-top: var(--zf-space-2);
}

.lg__err {
  margin-top: var(--zf-space-4);
}

.lg__dev {
  margin: var(--zf-space-6) 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  font-family: var(--zf-font-mono);
  text-align: center;
}

@media (max-width: 820px) {
  .lg__board {
    grid-template-columns: 1fr;
    max-width: 420px;
    min-height: 0;
  }

  .lg__brandpane {
    padding: var(--zf-space-5) var(--zf-space-6);
  }

  .lg__hero {
    margin-top: var(--zf-space-4);
  }

  .lg__hero h2 {
    font-size: var(--zf-text-xl);
  }

  .lg__flow,
  .lg__ruler {
    display: none;
  }

  .lg__formpane {
    padding: var(--zf-space-6);
  }
}
</style>
