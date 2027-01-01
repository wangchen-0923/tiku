<script setup lang="ts">
/**
 * 全局命令面板（Ctrl+K / Cmd+K）。
 *
 * 按当前登录用户的角色等级与能力位动态过滤可直达页面，
 * 绝不展示无权进入的死链接。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { LEVEL, levelOf } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'

interface CommandEntry {
  key: string
  label: string
  group: string
  keywords: string
  routeName: string
  minLevel?: number
  requires?: string
  requiresOrg?: boolean
}

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
}>()

const router = useRouter()
const auth = useAuthStore()

const query = ref('')
const activeIdx = ref(0)
const inputEl = ref<HTMLInputElement | null>(null)

const ALL_COMMANDS: CommandEntry[] = [
  { key: 'home', label: '概览工作台', group: '工作台', keywords: 'home gailan shouye 首页 待办', routeName: 'Home' },
  { key: 'tasks', label: '异步任务中心', group: '工作台', keywords: 'tasks renwu 进度 后台', routeName: 'TaskCenter', minLevel: LEVEL.TEACHER },
  { key: 'questions', label: '题库管理', group: '教学资源', keywords: 'questions tiku 题目 试题', routeName: 'QuestionList' },
  { key: 'import', label: '导入试卷 / 切题校对', group: '教学资源', keywords: 'import daoru word pdf 识别 切题', routeName: 'ImportPaper' },
  { key: 'difficulty', label: '难度快速打标', group: '教学资源', keywords: 'difficulty nandu 打标 键盘', routeName: 'QuestionMarkDifficulty' },
  { key: 'figures', label: '专业课配图库', group: '教学资源', keywords: 'figures tuku 配图 图片 示意图 零件图 电路图', routeName: 'FigureLibrary' },
  { key: 'knowledge', label: '知识库 · 结构与知识卡', group: '教学资源', keywords: 'knowledge zhishiku 知识点 卡片', routeName: 'Knowledge' },
  { key: 'kb-sources', label: '知识库 · 资料与解析', group: '教学资源', keywords: 'sources ziliao 教材 解析', routeName: 'KnowledgeSources', minLevel: LEVEL.TEACHER },
  { key: 'kb-reviews', label: '知识库 · 重构与新卡审核', group: '教学资源', keywords: 'reviews shenhe 审核 diff', routeName: 'KnowledgeReviews', minLevel: LEVEL.TEACHER },
  { key: 'kb-manage', label: '知识体系结构维护', group: '教学资源', keywords: 'manage jiegou 课程 章节', routeName: 'KnowledgeManage', minLevel: LEVEL.TEACHER },
  { key: 'syllabus', label: '考纲设置', group: '教学资源', keywords: 'syllabus kaogang 范围 标签', routeName: 'SyllabusManage', minLevel: LEVEL.TEACHER },
  { key: 'exams', label: '真题库与 AI 标杆', group: '教学资源', keywords: 'exams zhenti 标杆 真题库', routeName: 'ExamLibrary' },
  { key: 'exam-spec', label: '真题命题规范', group: '教学资源', keywords: 'spec guifan 命题规范 风格', routeName: 'ExamSpec' },
  { key: 'exam-profile', label: '真题考点画像', group: '教学资源', keywords: 'profile huaxiang 考点 画像', routeName: 'ExamProfile' },
  { key: 'exam-entry', label: '真题框选录入', group: '教学资源', keywords: 'entry luru 真题 框选', routeName: 'ExamEntry' },
  { key: 'classroom', label: '班级工作台与座位表', group: '教学实施', keywords: 'classroom banji 座位表 学情', routeName: 'Classroom' },
  { key: 'papers', label: '试卷管理与组卷', group: '教学实施', keywords: 'papers shijuan 组卷 导出 pdf', routeName: 'PaperList' },
  { key: 'assignments', label: '作业列表与布置', group: '教学实施', keywords: 'assignments zuoye 布置 收交', routeName: 'AssignmentList' },
  { key: 'grading', label: '批改中心与阅卷', group: '教学实施', keywords: 'grading pigai 阅卷 错因 核对', routeName: 'GradingCenter' },
  { key: 'analytics', label: '学情中心与趋势', group: '教学实施', keywords: 'analytics xueqing 成绩 趋势 掌握度', routeName: 'AnalyticsCenter' },
  { key: 'sheets', label: '答题卡设计与扫描', group: '教学实施', keywords: 'sheets datika omr 扫描', routeName: 'SheetList' },
  { key: 'public-review', label: '公共题审核队列', group: '管理', keywords: 'public review 公共题库 审核', routeName: 'PublicReview', minLevel: LEVEL.SCHOOL },
  { key: 'teachers', label: '教师账号管理', group: '管理', keywords: 'teachers zhanghao 教师', routeName: 'TeacherAccounts', minLevel: LEVEL.SCHOOL, requiresOrg: true },
  { key: 'admin-assets', label: '教师资产查看', group: '管理', keywords: 'assets zichan 资产管理', routeName: 'AssetManagement', minLevel: LEVEL.SCHOOL },
  { key: 'billing', label: '积分余额与 API 凭证', group: '管理', keywords: 'billing jifen api key 额度', routeName: 'Billing', minLevel: LEVEL.TEACHER },
  { key: 'profile', label: '个人中心', group: '管理', keywords: 'profile geren 密码 账号', routeName: 'Profile' },
  { key: 'settings', label: '系统设置', group: '管理', keywords: 'settings shezhi 设置', routeName: 'Settings' },
]

const permitted = computed(() => {
  const userLevel = levelOf(auth.user?.role)
  const hasOrg = Boolean(auth.user?.org_id)
  return ALL_COMMANDS.filter((c) => {
    if (c.minLevel !== undefined && userLevel < c.minLevel) return false
    if (c.requires && !auth.can(c.requires as never)) return false
    if (c.requiresOrg && !hasOrg) return false
    return true
  })
})

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return permitted.value
  return permitted.value.filter(
    (c) =>
      c.label.toLowerCase().includes(q) ||
      c.group.toLowerCase().includes(q) ||
      c.keywords.toLowerCase().includes(q),
  )
})

watch(
  () => props.modelValue,
  async (open) => {
    if (open) {
      query.value = ''
      activeIdx.value = 0
      await nextTick()
      inputEl.value?.focus()
    }
  },
)

watch(filtered, () => {
  activeIdx.value = 0
})

function close() {
  emit('update:modelValue', false)
}

function go(item: CommandEntry) {
  close()
  void router.push({ name: item.routeName })
}

function onInputKeydown(e: KeyboardEvent) {
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    if (filtered.value.length) {
      activeIdx.value = (activeIdx.value + 1) % filtered.value.length
    }
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    if (filtered.value.length) {
      activeIdx.value =
        (activeIdx.value - 1 + filtered.value.length) % filtered.value.length
    }
  } else if (e.key === 'Enter') {
    e.preventDefault()
    const item = filtered.value[activeIdx.value]
    if (item) go(item)
  } else if (e.key === 'Escape') {
    e.preventDefault()
    close()
  }
}

function onGlobalKeydown(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    emit('update:modelValue', !props.modelValue)
  }
}

onMounted(() => window.addEventListener('keydown', onGlobalKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onGlobalKeydown))
</script>

<template>
  <Teleport to="body">
    <Transition name="cmdp">
      <div
        v-if="modelValue"
        class="cmdp-mask"
        role="dialog"
        aria-modal="true"
        aria-label="快速跳转"
        @click.self="close"
      >
        <div class="cmdp">
          <div class="cmdp__head">
            <svg class="cmdp__icon" viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>
            <input
              ref="inputEl"
              v-model="query"
              type="text"
              class="cmdp__input"
              placeholder="跳转页面或功能（如：题库、导入、阅卷、知识库…）"
              @keydown="onInputKeydown"
            />
            <span class="zf-kbd">ESC</span>
          </div>

          <div class="cmdp__list">
            <button
              v-for="(item, idx) in filtered"
              :key="item.key"
              type="button"
              class="cmdp__row"
              :class="{ 'is-active': idx === activeIdx }"
              @mouseenter="activeIdx = idx"
              @click="go(item)"
            >
              <span class="cmdp__group">{{ item.group }}</span>
              <span class="cmdp__label">{{ item.label }}</span>
              <span class="cmdp__go">↵</span>
            </button>
            <div v-if="!filtered.length" class="cmdp__empty">
              没有匹配的入口
            </div>
          </div>

          <footer class="cmdp__foot">
            <span><kbd class="zf-kbd">↑</kbd> <kbd class="zf-kbd">↓</kbd> 选择</span>
            <span><kbd class="zf-kbd">↵</kbd> 直达</span>
            <span><kbd class="zf-kbd">ESC</kbd> 关闭</span>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.cmdp-mask {
  position: fixed;
  inset: 0;
  z-index: var(--zf-z-dialog);
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 12vh var(--zf-space-4) var(--zf-space-6);
  background: rgba(24, 28, 36, 0.36);
  backdrop-filter: blur(2px);
}

.cmdp {
  width: 100%;
  max-width: 560px;
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-xl);
  box-shadow: var(--zf-shadow-lg);
  overflow: hidden;
}

.cmdp__head {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  padding: var(--zf-space-3) var(--zf-space-4);
  border-bottom: 1px solid var(--zf-border-subtle);
}

.cmdp__icon {
  width: 18px;
  height: 18px;
  flex: none;
  fill: none;
  stroke: var(--zf-text-tertiary);
  stroke-width: 1.75;
  stroke-linecap: round;
}

.cmdp__input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--zf-text-primary);
  font: inherit;
  font-size: var(--zf-text-base);
}

.cmdp__input::placeholder {
  color: var(--zf-text-tertiary);
}

.cmdp__list {
  max-height: 360px;
  overflow-y: auto;
  padding: var(--zf-space-2);
}

.cmdp__row {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  padding: 9px var(--zf-space-3);
  border: 0;
  border-radius: var(--zf-radius-md);
  background: transparent;
  color: var(--zf-text-primary);
  font: inherit;
  font-size: var(--zf-text-sm);
  text-align: left;
  cursor: pointer;
}

.cmdp__row.is-active {
  background: var(--zf-bg-hover);
}

.cmdp__group {
  width: 64px;
  flex: none;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.cmdp__label {
  flex: 1;
  min-width: 0;
  font-weight: var(--zf-weight-medium);
}

.cmdp__go {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  opacity: 0;
}

.cmdp__row.is-active .cmdp__go {
  opacity: 1;
  color: var(--zf-brand);
}

.cmdp__empty {
  padding: var(--zf-space-8) var(--zf-space-4);
  text-align: center;
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-sm);
}

.cmdp__foot {
  display: flex;
  align-items: center;
  gap: var(--zf-space-4);
  padding: var(--zf-space-2) var(--zf-space-4);
  background: var(--zf-bg-subtle);
  border-top: 1px solid var(--zf-border-subtle);
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}

.cmdp-enter-active,
.cmdp-leave-active {
  transition: opacity var(--zf-duration-fast) var(--zf-ease-fast);
}

.cmdp-enter-from,
.cmdp-leave-to {
  opacity: 0;
}
</style>
