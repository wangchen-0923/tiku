<script setup lang="ts">
/**
 * 教师端应用外壳（AppShell v2 · 精密教研工作台）。
 *
 * 1. 保留左侧四组 11 项一级导航结构与顺序（由 verify_nav_hierarchy.py 守护）；
 * 2. 支持手动切换侧栏展开/收起（1280px 下也可一键展开看全文字）；
 * 3. 增加 44px 轻量上下文顶栏：自动展示面包屑、同域二级分段导航、
 *    Ctrl+K 快速跳转按钮与全局后台任务胶囊。
 */
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'

import CommandPalette from '@/components/ui/CommandPalette.vue'
import Icon from '@/components/ui/Icon.vue'
import type { IconName } from '@/components/ui/icons'
import TaskTray from '@/components/ui/TaskTray.vue'

interface NavItem {
  label: string
  name: string
  prefixes: string[]
  icon: IconName
}

interface NavGroup {
  label: string
  items: NavItem[]
}

interface SubTab {
  label: string
  to: { name: string; params?: Record<string, string | string[]> }
  active: boolean
}

const props = defineProps<{
  userName: string
  roleLabel: string
  canReview: boolean
}>()

defineEmits<{ logout: [] }>()

const route = useRoute()

const cmdOpen = ref(false)
const sidebarPref = ref<'auto' | 'expanded' | 'collapsed'>(
  (localStorage.getItem('zf.shell.sidebar') as 'auto' | 'expanded' | 'collapsed') || 'auto',
)

function toggleSidebar() {
  if (sidebarPref.value === 'collapsed') {
    sidebarPref.value = 'expanded'
  } else if (sidebarPref.value === 'expanded') {
    sidebarPref.value = 'collapsed'
  } else {
    // 1366+ 当前是展开态，点一次收起；1200-1365 当前是收起态，点一次强制展开
    sidebarPref.value = window.innerWidth <= 1365 ? 'expanded' : 'collapsed'
  }
  localStorage.setItem('zf.shell.sidebar', sidebarPref.value)
}

const groups = computed<NavGroup[]>(() => {
  const result: NavGroup[] = [
    {
      label: '工作台',
      items: [
        {
          label: '概览',
          name: 'Home',
          prefixes: ['/'],
          icon: 'home',
        },
      ],
    },
    {
      label: '教学资源',
      items: [
        {
          label: '题库',
          name: 'QuestionList',
          prefixes: ['/questions', '/import'],
          icon: 'questions',
        },
        {
          label: '配图库',
          name: 'FigureLibrary',
          prefixes: ['/figures'],
          icon: 'figures',
        },
        {
          label: '知识库',
          name: 'Knowledge',
          prefixes: ['/knowledge'],
          icon: 'knowledge',
        },
        {
          label: '真题库',
          name: 'ExamLibrary',
          prefixes: ['/exams'],
          icon: 'exams',
        },
      ],
    },
    {
      label: '教学实施',
      items: [
        {
          label: '班级',
          name: 'Classroom',
          prefixes: ['/classrooms'],
          icon: 'classrooms',
        },
        {
          label: '试卷',
          name: 'PaperList',
          prefixes: ['/papers', '/sheets'],
          icon: 'papers',
        },
        {
          label: '作业',
          name: 'AssignmentList',
          prefixes: ['/assignments'],
          icon: 'assignments',
        },
        {
          label: '批改',
          name: 'GradingCenter',
          prefixes: ['/grading', '/sheets/scan'],
          icon: 'grading',
        },
        {
          label: '学情',
          name: 'AnalyticsCenter',
          prefixes: ['/analytics'],
          icon: 'analytics',
        },
      ],
    },
    {
      label: '管理',
      items: [
        ...(props.canReview
          ? [{
              label: '公共题审核',
              name: 'PublicReview',
              prefixes: ['/platform/public-review'],
              icon: 'public-review' as const,
            }]
          : []),
        {
          label: '设置',
          name: 'Settings',
          prefixes: ['/settings', '/admin-assets'],
          icon: 'settings',
        },
      ],
    },
  ]

  return result
})

function isActive(item: NavItem): boolean {
  if (item.name === 'Home') return route.path === '/'
  if (item.name === 'Knowledge') return route.path.startsWith('/knowledge')
  const name = String(route.name || '')
  if (item.name === 'GradingCenter') {
    return (
      route.path.startsWith('/grading') ||
      route.path.startsWith('/sheets/scan') ||
      ['GradingWorkbench', 'AssignmentReview'].includes(name)
    )
  }
  if (item.name === 'AnalyticsCenter') {
    return route.path.startsWith('/analytics') || name === 'AssignmentAnalytics'
  }
  if (item.name === 'PaperList') {
    return (
      route.path.startsWith('/papers') ||
      (route.path.startsWith('/sheets') && !route.path.startsWith('/sheets/scan'))
    )
  }
  if (item.name === 'AssignmentList') {
    return (
      route.path.startsWith('/assignments') &&
      !['GradingWorkbench', 'AssignmentReview', 'AssignmentAnalytics'].includes(name)
    )
  }
  return item.prefixes.some(
    (p) => route.path === p || route.path.startsWith(`${p}/`),
  )
}

const activeGroupAndItem = computed(() => {
  for (const g of groups.value) {
    for (const item of g.items) {
      if (isActive(item)) return { group: g.label, item: item.label, name: item.name }
    }
  }
  return { group: '工作台', item: String(route.meta.title || ''), name: '' }
})

const currentTitle = computed(() => String(route.meta.title || ''))

/** 同域二级分段导航：把分散的二级工作页串联成有机闭环 */
const subTabs = computed<SubTab[]>(() => {
  const path = route.path
  const name = String(route.name || '')

  if (path.startsWith('/knowledge')) {
    return [
      { label: '知识库', to: { name: 'Knowledge' }, active: name === 'Knowledge' },
      { label: '资料入库', to: { name: 'KnowledgeSources' }, active: name === 'KnowledgeSources' },
      { label: '考纲设置', to: { name: 'SyllabusManage' }, active: name === 'SyllabusManage' },
    ]
  }

  if (path.startsWith('/questions') || path.startsWith('/import')) {
    return [
      { label: '题目库', to: { name: 'QuestionList' }, active: name === 'QuestionList' },
      { label: '导题校对', to: { name: 'ImportPaper' }, active: name === 'ImportPaper' || name === 'IngestTraining' },
      { label: '难度打标', to: { name: 'QuestionMarkDifficulty' }, active: name === 'QuestionMarkDifficulty' },
    ]
  }

  if (path.startsWith('/exams')) {
    return [
      { label: '真题库', to: { name: 'ExamLibrary' }, active: name === 'ExamLibrary' },
      { label: '命题规范', to: { name: 'ExamSpec' }, active: name === 'ExamSpec' },
      { label: '考点画像', to: { name: 'ExamProfile' }, active: name === 'ExamProfile' },
    ]
  }

  if (path.startsWith('/papers') || (path.startsWith('/sheets') && !path.startsWith('/sheets/scan'))) {
    return [
      { label: '试卷列表', to: { name: 'PaperList' }, active: path.startsWith('/papers') },
      { label: '答题卡排版', to: { name: 'SheetList' }, active: path.startsWith('/sheets') },
    ]
  }

  if (path === '/grading' || path.startsWith('/sheets/scan')) {
    return [
      { label: '待批总览', to: { name: 'GradingCenter' }, active: name === 'GradingCenter' },
      { label: '扫描导入', to: { name: 'SheetScan' }, active: name === 'SheetScan' },
    ]
  }

  const assignId = route.params.id
  if (
    assignId &&
    ['AssignmentDetail', 'AssignmentReview', 'GradingWorkbench', 'GradingErrorTags', 'AssignmentAnalytics', 'AssignmentPractice'].includes(name)
  ) {
    const params = { id: String(assignId) }
    return [
      { label: '作业详情', to: { name: 'AssignmentDetail', params }, active: name === 'AssignmentDetail' },
      { label: '按题阅卷', to: { name: 'AssignmentReview', params }, active: name === 'AssignmentReview' },
      { label: '按人批改', to: { name: 'GradingWorkbench', params }, active: name === 'GradingWorkbench' },
      { label: '错因核实', to: { name: 'GradingErrorTags', params }, active: name === 'GradingErrorTags' },
      { label: '学情分析', to: { name: 'AssignmentAnalytics', params }, active: name === 'AssignmentAnalytics' },
      { label: '巩固练习', to: { name: 'AssignmentPractice', params }, active: name === 'AssignmentPractice' },
    ]
  }

  return []
})

const initials = computed(() => (props.userName || '师').slice(0, 1))
</script>

<template>
  <div
    class="zfs"
    :class="{
      'zfs--force-expanded': sidebarPref === 'expanded',
      'zfs--force-collapsed':
        sidebarPref === 'collapsed' || (Boolean(route.meta.compactSidebar) && sidebarPref !== 'expanded'),
    }"
  >
    <aside class="zfs__side">
      <div class="zfs__brandrow">
        <RouterLink class="zfs__brand" :to="{ name: 'Home' }" aria-label="知否概览">
          <span class="zfs__mark" aria-hidden="true"><i /></span>
          <span class="zfs__brandtext">
            <b>知否</b>
            <small>精密教研台</small>
          </span>
        </RouterLink>
        <button
          type="button"
          class="zfs__foldbtn"
          title="展开或收起侧栏"
          aria-label="展开或收起侧栏"
          @click="toggleSidebar"
        >
          <Icon name="sidebar-toggle" />
        </button>
      </div>

      <nav class="zfs__nav" aria-label="一级导航">
        <section v-for="group in groups" :key="group.label" class="zfs__group">
          <p class="zfs__grouplabel">{{ group.label }}</p>
          <RouterLink
            v-for="item in group.items"
            :key="item.name"
            class="zfs__link"
            :class="{ 'is-active': isActive(item) }"
            :to="{ name: item.name }"
            :title="item.label"
            :aria-current="isActive(item) ? 'page' : undefined"
          >
            <Icon :name="item.icon" />
            <span class="zfs__linklabel">{{ item.label }}</span>
          </RouterLink>
        </section>
      </nav>

      <div class="zfs__account">
        <RouterLink class="zfs__me" :to="{ name: 'Profile' }" title="个人中心">
          <span class="zfs__avatar" aria-hidden="true">{{ initials }}</span>
          <span class="zfs__metext">
            <b>{{ userName }}</b>
            <small>{{ roleLabel || '教师' }}</small>
          </span>
        </RouterLink>
        <div class="zfs__accountacts">
          <RouterLink class="zfs__accountlink" :to="{ name: 'Billing' }" title="积分与凭证">
            <Icon name="billing" />
            <span>积分与凭证</span>
          </RouterLink>
          <button type="button" class="zfs__accountlink" @click="$emit('logout')">
            <Icon name="logout" />
            <span>退出</span>
          </button>
        </div>
      </div>
    </aside>

    <div class="zfs__right">
      <header class="zfs__topbar">
        <div class="zfs__crumb">
          <span class="zfs__crumbgrp">{{ activeGroupAndItem.group }}</span>
          <template v-if="currentTitle && currentTitle !== activeGroupAndItem.item && activeGroupAndItem.name">
            <span class="zfs__crumbsep" aria-hidden="true">/</span>
            <RouterLink class="zfs__crumblink" :to="{ name: activeGroupAndItem.name }">
              {{ activeGroupAndItem.item }}
            </RouterLink>
          </template>
          <span class="zfs__crumbsep" aria-hidden="true">/</span>
          <span class="zfs__crumbcur">{{ currentTitle || activeGroupAndItem.item }}</span>
        </div>

        <div v-if="subTabs.length" class="zfs__subtabs zf-segmented">
          <RouterLink
            v-for="tab in subTabs"
            :key="tab.label"
            :to="tab.to"
            class="zf-segmented__btn"
            :class="{ 'is-active': tab.active }"
          >
            {{ tab.label }}
          </RouterLink>
        </div>

        <div class="zfs__topacts">
          <button
            type="button"
            class="zfs__cmdbtn"
            @click="cmdOpen = true"
          >
            <Icon name="search" />
            <span class="zfs__cmdlabel">快速跳转</span>
            <kbd class="zf-kbd">Ctrl K</kbd>
          </button>
          <TaskTray />
        </div>
      </header>

      <main class="zfs__main">
        <div class="zfs__content">
          <slot />
        </div>
      </main>
    </div>

    <CommandPalette v-model="cmdOpen" />
  </div>
</template>

<style scoped>
.zfs {
  display: grid;
  grid-template-columns: var(--zf-layout-sidebar) minmax(0, 1fr);
  min-height: 100vh;
  background: var(--zf-bg-page);
}

.zfs__side {
  position: sticky;
  top: 0;
  height: 100vh;
  display: flex;
  flex-direction: column;
  padding: var(--zf-space-4) var(--zf-space-3) var(--zf-space-3);
  background: var(--zf-bg-surface);
  border-right: 1px solid var(--zf-border);
  overflow: auto;
}

.zfs__brandrow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-1);
  margin-bottom: var(--zf-space-5);
}

.zfs__brand {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  min-height: 36px;
  padding: 0 var(--zf-space-2);
  color: var(--zf-text-primary);
  text-decoration: none;
  min-width: 0;
}

.zfs__foldbtn {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  flex: none;
  border: 0;
  border-radius: var(--zf-radius-sm);
  background: transparent;
  color: var(--zf-text-tertiary);
  cursor: pointer;
}

.zfs__foldbtn:hover {
  background: var(--zf-bg-hover);
  color: var(--zf-text-primary);
}

.zfs__mark {
  position: relative;
  width: 28px;
  height: 28px;
  flex: none;
  border: 1.5px solid var(--zf-accent-ink);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}

.zfs__mark i {
  position: absolute;
  right: 5px;
  bottom: 5px;
  width: 8px;
  height: 8px;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-brand);
}

.zfs__brandtext {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}

.zfs__brandtext b {
  font-size: var(--zf-text-lg);
  letter-spacing: 0.06em;
}

.zfs__brandtext small {
  color: var(--zf-text-tertiary);
  font-size: 11px;
  letter-spacing: 0.04em;
}

.zfs__nav {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  padding-right: 2px;
  margin-right: -2px;
}

.zfs__group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.zfs__grouplabel {
  margin: 0 0 var(--zf-space-1);
  padding: 0 var(--zf-space-2);
  color: var(--zf-text-tertiary);
  font-size: 11px;
  font-weight: var(--zf-weight-semibold);
  letter-spacing: 0.06em;
}

.zfs__link {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  min-height: 36px;
  padding: 0 var(--zf-space-2);
  border-radius: var(--zf-radius-md);
  color: var(--zf-text-secondary);
  text-decoration: none;
  font-size: var(--zf-text-sm);
  line-height: 1;
  transition:
    background-color var(--zf-duration-fast) var(--zf-ease-fast),
    color var(--zf-duration-fast) var(--zf-ease-fast);
}

.zfs__link:hover {
  background: var(--zf-bg-hover);
  color: var(--zf-text-primary);
}

.zfs__link:focus-visible,
.zfs__me:focus-visible,
.zfs__accountlink:focus-visible {
  outline: 2px solid var(--zf-brand);
  outline-offset: 2px;
}

.zfs__link.is-active {
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
}

.zfs__link.is-active::before {
  content: "";
  position: absolute;
  top: 7px;
  bottom: 7px;
  left: 0;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background: var(--zf-brand);
}

.zfs__account {
  flex: none;
  margin-top: auto;
  padding-top: var(--zf-space-3);
  border-top: 1px solid var(--zf-border-subtle);
}

.zfs__me {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2);
  border-radius: var(--zf-radius-md);
  color: var(--zf-text-primary);
  text-decoration: none;
}

.zfs__me:hover {
  background: var(--zf-bg-hover);
}

.zfs__avatar {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex: none;
  border-radius: 50%;
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-semibold);
}

.zfs__metext {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.35;
}

.zfs__metext b,
.zfs__metext small {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.zfs__metext b {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-medium);
}

.zfs__metext small {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}

.zfs__accountacts {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: var(--zf-space-1);
}

.zfs__accountlink {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  min-height: 32px;
  padding: 0 var(--zf-space-2);
  border: 0;
  border-radius: var(--zf-radius-md);
  background: transparent;
  color: var(--zf-text-tertiary);
  font: inherit;
  font-size: var(--zf-text-xs);
  text-align: left;
  text-decoration: none;
  cursor: pointer;
}

.zfs__accountlink:hover {
  background: var(--zf-bg-hover);
  color: var(--zf-text-primary);
}

/* ── 右侧主体（上下文顶栏 + 内容区） ── */
.zfs__right {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.zfs__topbar {
  position: sticky;
  top: 0;
  z-index: var(--zf-z-topbar);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  height: var(--zf-layout-ctxbar);
  padding: 0 var(--zf-space-6);
  background: color-mix(in srgb, var(--zf-bg-surface) 92%, transparent);
  backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--zf-border);
}

.zfs__crumb {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  min-width: 0;
  white-space: nowrap;
}

.zfs__crumbgrp {
  color: var(--zf-text-tertiary);
}

.zfs__crumblink {
  color: var(--zf-text-secondary);
  text-decoration: none;
}

.zfs__crumblink:hover {
  color: var(--zf-brand);
  text-decoration: underline;
}

.zfs__crumbsep {
  color: var(--zf-border-strong);
}

.zfs__crumbcur {
  color: var(--zf-text-primary);
  font-weight: var(--zf-weight-semibold);
  overflow: hidden;
  text-overflow: ellipsis;
}

.zfs__subtabs {
  overflow-x: auto;
  scrollbar-width: none;
}

.zfs__subtabs::-webkit-scrollbar {
  display: none;
}

.zfs__topacts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  flex: none;
}

.zfs__cmdbtn {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-2);
  height: 28px;
  padding: 0 var(--zf-space-2) 0 var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
  color: var(--zf-text-secondary);
  font: inherit;
  font-size: var(--zf-text-xs);
  cursor: pointer;
  transition:
    border-color var(--zf-duration-fast) var(--zf-ease-fast),
    color var(--zf-duration-fast) var(--zf-ease-fast);
}

.zfs__cmdbtn:hover {
  border-color: var(--zf-border-strong);
  color: var(--zf-text-primary);
  background: var(--zf-bg-surface);
}

.zfs__main {
  min-width: 0;
  flex: 1;
}

.zfs__content {
  width: 100%;
  max-width: var(--zf-layout-content-max);
  margin: 0 auto;
  padding: var(--zf-space-5) var(--zf-layout-page-padding) var(--zf-space-8);
}

/* 手动强制收起（1366+ 也可腾出空间） */
.zfs--force-collapsed {
  grid-template-columns: var(--zf-layout-sidebar-collapsed) minmax(0, 1fr);
}

.zfs--force-collapsed .zfs__side {
  padding-inline: var(--zf-space-2);
  align-items: center;
}

.zfs--force-collapsed .zfs__brandrow {
  flex-direction: column;
  gap: var(--zf-space-2);
}

.zfs--force-collapsed .zfs__brandtext,
.zfs--force-collapsed .zfs__grouplabel,
.zfs--force-collapsed .zfs__linklabel,
.zfs--force-collapsed .zfs__metext,
.zfs--force-collapsed .zfs__accountlink span {
  display: none;
}

.zfs--force-collapsed .zfs__brand,
.zfs--force-collapsed .zfs__link,
.zfs--force-collapsed .zfs__me,
.zfs--force-collapsed .zfs__accountlink {
  justify-content: center;
  width: 40px;
  padding-inline: 0;
  gap: 0;
}

.zfs--force-collapsed .zfs__nav,
.zfs--force-collapsed .zfs__group,
.zfs--force-collapsed .zfs__accountacts,
.zfs--force-collapsed .zfs__account {
  width: 100%;
  align-items: center;
}

/* 1200–1365：默认只留图标；若用户手动点展开则由 .zfs--force-expanded 放开文字 */
@media (max-width: 1365px) {
  .zfs:not(.zfs--force-expanded) {
    grid-template-columns: var(--zf-layout-sidebar-collapsed) minmax(0, 1fr);
  }

  .zfs:not(.zfs--force-expanded) .zfs__side {
    padding-inline: var(--zf-space-2);
    align-items: center;
  }

  .zfs:not(.zfs--force-expanded) .zfs__brandrow {
    flex-direction: column;
    gap: var(--zf-space-2);
  }

  .zfs:not(.zfs--force-expanded) .zfs__brandtext,
  .zfs:not(.zfs--force-expanded) .zfs__grouplabel,
  .zfs:not(.zfs--force-expanded) .zfs__linklabel,
  .zfs:not(.zfs--force-expanded) .zfs__metext,
  .zfs:not(.zfs--force-expanded) .zfs__accountlink span {
    display: none;
  }

  .zfs:not(.zfs--force-expanded) .zfs__brand,
  .zfs:not(.zfs--force-expanded) .zfs__link,
  .zfs:not(.zfs--force-expanded) .zfs__me,
  .zfs:not(.zfs--force-expanded) .zfs__accountlink {
    justify-content: center;
    width: 40px;
    padding-inline: 0;
    gap: 0;
  }

  .zfs:not(.zfs--force-expanded) .zfs__nav,
  .zfs:not(.zfs--force-expanded) .zfs__group,
  .zfs:not(.zfs--force-expanded) .zfs__accountacts,
  .zfs:not(.zfs--force-expanded) .zfs__account {
    width: 100%;
    align-items: center;
  }

  .zfs:not(.zfs--force-expanded) .zfs__accountlink {
    min-height: 36px;
  }
}

/* 低于 1200：导航移到顶部横向，主内容恢复整宽 */
@media (max-width: 1199px) {
  .zfs,
  .zfs.zfs--force-expanded,
  .zfs.zfs--force-collapsed {
    display: block;
  }

  .zfs__foldbtn {
    display: none;
  }

  .zfs__side {
    position: sticky;
    z-index: var(--zf-z-topbar);
    top: 0;
    width: 100%;
    height: auto;
    padding: var(--zf-space-2) var(--zf-space-4);
    flex-direction: row;
    align-items: center;
    gap: var(--zf-space-4);
    border-right: 0;
    border-bottom: 1px solid var(--zf-border);
    overflow: visible;
  }

  .zfs__brandrow {
    margin: 0;
    flex: none;
  }

  .zfs__brand {
    width: auto;
    margin: 0;
    justify-content: flex-start;
    flex: none;
  }

  .zfs__brandtext {
    display: flex;
  }

  .zfs__brandtext small {
    display: none;
  }

  .zfs__nav {
    flex: 1;
    flex-direction: row;
    align-items: center;
    gap: var(--zf-space-3);
    overflow-x: auto;
    scrollbar-width: none;
  }

  .zfs__nav::-webkit-scrollbar {
    display: none;
  }

  .zfs__grouplabel {
    display: none;
  }

  .zfs__group {
    flex-direction: row;
    width: auto;
    flex: none;
    align-items: center;
  }

  .zfs__link {
    width: auto;
    min-height: 36px;
    gap: var(--zf-space-2);
    padding: 0 var(--zf-space-2);
  }

  .zfs__linklabel {
    display: inline;
  }

  .zfs__account {
    width: auto;
    margin: 0;
    padding: 0;
    border: 0;
    flex: none;
  }

  .zfs__me {
    width: auto;
    padding: 0;
  }

  .zfs__metext,
  .zfs__accountacts {
    display: none;
  }

  .zfs__topbar {
    position: static;
    padding: 0 var(--zf-space-4);
  }
}

@media (max-width: 1120px) {
  .zfs__nav {
    gap: var(--zf-space-1);
  }

  .zfs__linklabel,
  .zfs__cmdlabel {
    display: none;
  }

  .zfs__link {
    width: 36px;
    padding: 0;
    justify-content: center;
  }
}

@media (max-width: 760px) {
  .zfs__side {
    gap: var(--zf-space-2);
  }

  .zfs__brandtext,
  .zfs__crumb {
    display: none;
  }

  .zfs__topbar {
    height: auto;
    min-height: 40px;
    padding: var(--zf-space-2) var(--zf-space-3);
    flex-wrap: wrap;
  }

  .zfs__content {
    padding: var(--zf-space-4) var(--zf-space-3) var(--zf-space-6);
  }
}
</style>
