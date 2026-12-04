<script setup lang="ts">
/**
 * 教师端应用外壳。
 *
 * ★ 为什么从顶栏改成左侧分组：
 *   顶栏在第 12 个入口时已经横向滚动，入口被右侧姓名压掉且没有提示。
 *   左侧分组把「资源 / 教学实施 / 管理」分层，主内容区不再被导航挤窄。
 *
 * ★ 不照搬参考项目的全站三栏：右侧上下文只在具体工作台内部出现。
 *   本组件只负责一级导航、账号区与主内容槽位，不持有业务状态。
 *
 * ★ 1366px 展开；1200–1365px 只留图标；低于 1200px 转顶部横向导航。
 *   学生端 / 采集端的 bare 页面根本不会挂载本组件。
 */
import { computed } from 'vue'
import { useRoute } from 'vue-router'

interface NavItem {
  label: string
  name: string
  prefixes: string[]
  icon: string
}

interface NavGroup {
  label: string
  items: NavItem[]
}

const props = defineProps<{
  userName: string
  roleLabel: string
  canReview: boolean
}>()

defineEmits<{ logout: [] }>()

const route = useRoute()

const groups = computed<NavGroup[]>(() => {
  const result: NavGroup[] = [
    {
      label: '工作台',
      items: [
        {
          label: '概览',
          name: 'Home',
          prefixes: ['/'],
          icon: 'M3 11.5 12 4l9 7.5M5.5 10v10h13V10',
        },
        {
          label: '任务',
          name: 'TaskCenter',
          prefixes: ['/tasks'],
          icon: 'M5 4h14v16H5zM8 8h8M8 12h8M8 16h5',
        },
      ],
    },
    {
      label: '教学资源',
      items: [
        {
          label: '题库',
          name: 'QuestionList',
          prefixes: ['/questions', '/import', '/figures'],
          icon: 'M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21.5zM4 5.5v16M8 7h8M8 11h6',
        },
        {
          label: '知识体系',
          name: 'Knowledge',
          prefixes: ['/knowledge', '/knowledge/manage', '/knowledge/syllabus'],
          icon: 'M12 3v6M12 9 6 13M12 9l6 4M6 13v6M18 13v6M6 19h12',
        },
        {
          label: '知识库',
          name: 'KnowledgeBase',
          prefixes: ['/knowledge/base'],
          icon: 'M4 5.5A2.5 2.5 0 0 1 6.5 3H20v18H6.5A2.5 2.5 0 0 1 4 18.5zM4 18.5A2.5 2.5 0 0 1 6.5 16H20',
        },
        {
          label: '真题',
          name: 'ExamProfile',
          prefixes: ['/exams'],
          icon: 'M4 4h16v16H4zM8 8h8M8 12h8M8 16h5',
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
          icon: 'M16 20v-1.5a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4V20M9.5 10.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM17 11a3 3 0 1 0 0-6M21 20v-1.5a4 4 0 0 0-3-3.87',
        },
        {
          label: '试卷',
          name: 'PaperList',
          prefixes: ['/papers'],
          icon: 'M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h7',
        },
        {
          label: '作业',
          name: 'AssignmentList',
          prefixes: ['/assignments'],
          icon: 'M7 4h10v3H7zM5 5h2M17 5h2v16H5V5M9 11l1.5 1.5L14 9M9 17h6',
        },
        {
          label: '答题卡',
          name: 'SheetList',
          prefixes: ['/sheets'],
          icon: 'M4 4h16v16H4zM7 8h10M7 12h2M11 12h2M15 12h2M7 16h2M11 16h2M15 16h2',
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
              icon: 'M12 3 4.5 6v5.5c0 4.6 3.1 7.9 7.5 9.5 4.4-1.6 7.5-4.9 7.5-9.5V6zM8.5 12l2.2 2.2 4.8-5',
            }]
          : []),
        {
          label: '设置',
          name: 'Settings',
          prefixes: ['/settings', '/admin-assets'],
          icon: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M7 15v4',
        },
      ],
    },
  ]

  return result
})

function isActive(item: NavItem): boolean {
  if (item.name === 'Home') return route.path === '/'
  if (item.name === 'Knowledge') {
    return route.path.startsWith('/knowledge') &&
      !route.path.startsWith('/knowledge/base')
  }
  return item.prefixes.some(
    (p) => route.path === p || route.path.startsWith(`${p}/`),
  )
}

const initials = computed(() => (props.userName || '师').slice(0, 1))
</script>

<template>
  <div class="zfs">
    <aside class="zfs__side">
      <RouterLink class="zfs__brand" :to="{ name: 'Home' }" aria-label="知否概览">
        <span class="zfs__mark" aria-hidden="true"><i /></span>
        <span class="zfs__brandtext">
          <b>知否</b>
          <small>教学工作台</small>
        </span>
      </RouterLink>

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
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path :d="item.icon" />
            </svg>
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
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M3 7h18v12H3zM3 10h18M7 15h3" />
            </svg>
            <span>积分与凭证</span>
          </RouterLink>
          <button type="button" class="zfs__accountlink" @click="$emit('logout')">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M10 4H5v16h5M14 8l4 4-4 4M9 12h9" />
            </svg>
            <span>退出</span>
          </button>
        </div>
      </div>
    </aside>

    <main class="zfs__main">
      <div class="zfs__content">
        <slot />
      </div>
    </main>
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
  padding: var(--zf-space-5) var(--zf-space-3) var(--zf-space-3);
  background: var(--zf-bg-subtle);
  border-right: 1px solid var(--zf-border);
  overflow: auto;
}

.zfs__brand {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  min-height: 40px;
  padding: 0 var(--zf-space-2);
  margin-bottom: var(--zf-space-6);
  color: var(--zf-text-primary);
  text-decoration: none;
}

.zfs__mark {
  position: relative;
  width: 28px;
  height: 28px;
  flex: none;
  border: 1.5px solid var(--zf-brand);
  border-radius: var(--zf-radius-md);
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
  line-height: 1.3;
}

.zfs__brandtext b {
  font-size: var(--zf-text-lg);
  letter-spacing: 0.08em;
}

.zfs__brandtext small {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
  letter-spacing: 0.08em;
}

.zfs__nav {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  /* ★★ 矮屏（<800px 高）下导航比侧栏还高。原先只写 `min-height: 0`，
     于是导航被 flex 压扁、它的**内容**溢出到下面的账号区上 ——
     表现就是「设置」压在「平台管理员」上（截图实证）。
     正确做法是让导航自己滚、账号区永不被压。 */
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  /* 滚动条出现时不挤动图标：右侧留出它的位置 */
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
  font-weight: var(--zf-weight-medium);
  letter-spacing: 0.06em;
}

.zfs__link {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  min-height: 38px;
  padding: 0 var(--zf-space-2);
  border-radius: var(--zf-radius-sm);
  color: var(--zf-text-secondary);
  text-decoration: none;
  font-size: var(--zf-text-sm);
  line-height: 1;
  transition:
    background var(--zf-duration-fast) var(--zf-ease-fast),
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
  font-weight: var(--zf-weight-medium);
}

.zfs__link.is-active::before {
  content: "";
  position: absolute;
  top: 8px;
  bottom: 8px;
  left: 0;
  width: 2px;
  border-radius: 0 2px 2px 0;
  background: var(--zf-brand);
}

.zfs__link,
.zfs__accountlink {
  transition:
    background var(--zf-duration-fast) var(--zf-ease-fast),
    color var(--zf-duration-fast) var(--zf-ease-fast);
}

.zfs__link svg,
.zfs__accountlink svg {
  width: 18px;
  height: 18px;
  flex: none;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.zfs__account {
  /* ★ 账号区不参与压缩：它被压扁时头像与「退出」会被裁掉一半，
     而那是唯一能退出的地方。 */
  flex: none;
  margin-top: auto;
  padding-top: var(--zf-space-4);
  border-top: 1px solid var(--zf-border);
}

.zfs__me {
  display: flex;
  align-items: center;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2);
  border-radius: var(--zf-radius-sm);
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
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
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
  border-radius: var(--zf-radius-sm);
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

.zfs__accountlink svg {
  width: 16px;
  height: 16px;
}

.zfs__main {
  min-width: 0;
}

.zfs__content {
  width: 100%;
  max-width: var(--zf-layout-content-max);
  margin: 0 auto;
  padding: var(--zf-layout-page-padding);
}

/* 1200–1365：只留图标，避免为了导航把主画布压窄 */
@media (max-width: 1365px) {
  .zfs {
    grid-template-columns: var(--zf-layout-sidebar-collapsed) minmax(0, 1fr);
  }

  .zfs__side {
    padding-inline: var(--zf-space-2);
    align-items: center;
  }

  .zfs__brandtext,
  .zfs__grouplabel,
  .zfs__linklabel,
  .zfs__metext,
  .zfs__accountlink span {
    display: none;
  }

  .zfs__brand,
  .zfs__link,
  .zfs__me,
  .zfs__accountlink {
    justify-content: center;
    width: 40px;
    padding-inline: 0;
    gap: 0;
  }

  .zfs__nav,
  .zfs__group,
  .zfs__accountacts {
    width: 100%;
    align-items: center;
  }

  .zfs__account {
    width: 100%;
  }

  .zfs__accountlink {
    min-height: 36px;
  }
}

/* 低于 1200：导航移到顶部横向，主内容恢复整宽 */
@media (max-width: 1199px) {
  .zfs {
    display: block;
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
    gap: var(--zf-space-4);
    overflow-x: auto;
    scrollbar-width: none;
  }

  .zfs__nav::-webkit-scrollbar {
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
}

/* 1024–1199：横向导航保留图标，不再让文字被截成“公共”这种半截标签。
   入口名仍在 title / aria-label 里，悬停与读屏都能拿到。 */
@media (max-width: 1120px) {
  .zfs__nav {
    gap: var(--zf-space-1);
  }

  .zfs__linklabel {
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

  .zfs__brandtext {
    display: none;
  }

  .zfs__nav {
    gap: var(--zf-space-2);
  }

  .zfs__linklabel {
    display: none;
  }

  .zfs__link {
    width: 36px;
    padding: 0;
    justify-content: center;
  }
}
</style>
