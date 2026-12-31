<script setup lang="ts">
/**
 * 题库悬浮试题篮（PaperCartDock）。
 *
 * 边看题边点击「+ 进卷」，右下角出现轻量化试题篮胶囊；
 * 点击展开抽屉后可调整分值、移除题目，填卷名一键创建草稿卷并直达组卷页。
 */
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { addItems, createPaper, listPapers, type PaperBrief } from '@/api/paper'
import { usePaperCartStore } from '@/stores/paperCart'

const props = defineProps<{
  courses: Array<{ id: number; name: string; code: string }>
  defaultCourseId?: number
}>()

const router = useRouter()
const cart = usePaperCartStore()

const open = ref(false)
const targetMode = ref<'new' | 'append'>('new')
const targetPaperId = ref<number | undefined>(undefined)
const draftPapers = ref<PaperBrief[]>([])
const groupByType = ref(true)
const title = ref('')
const courseId = ref<number | undefined>(props.defaultCourseId)
const creating = ref(false)

const typeGroups = computed(() => {
  const m = new Map<string, { type: string; label: string; count: number; score: number }>()
  for (const it of cart.items) {
    const cur = m.get(it.type) ?? {
      type: it.type,
      label: it.typeLabel || it.type,
      count: 0,
      score: it.score,
    }
    cur.count += 1
    m.set(it.type, cur)
  }
  return [...m.values()]
})

function setTypeScore(type: string, score: number): void {
  const v = Math.max(0.5, Number(score) || 1)
  for (const it of cart.items) {
    if (it.type === type) cart.setScore(it.id, v)
  }
}

watch(
  () => props.defaultCourseId,
  (v) => {
    if (v && !courseId.value) courseId.value = v
  },
  { immediate: true },
)

watch(open, async (v) => {
  if (v) {
    if (!courseId.value) {
      courseId.value = props.defaultCourseId ?? props.courses[0]?.id
    }
    if (!title.value.trim()) {
      const d = new Date()
      const md = `${d.getMonth() + 1}月${d.getDate()}日`
      title.value = `课堂测验（${md}）`
    }
    try {
      const res = await listPapers({ status: 'DRAFT', pageSize: 50 })
      draftPapers.value = res.items.filter((p) => p.can_edit !== false)
      if (!targetPaperId.value && draftPapers.value.length) {
        targetPaperId.value = draftPapers.value[0].id
      }
    } catch {
      draftPapers.value = []
    }
  }
})

async function buildPaper() {
  if (!cart.count) return
  creating.value = true
  try {
    let destId: number
    let destTitle = ''
    const orderedItems = groupByType.value
      ? [...cart.items].sort((a, b) => a.type.localeCompare(b.type))
      : cart.items
    const cnNums = ['一', '二', '三', '四', '五', '六', '七', '八', '九', '十']
    const typeSectionMap = new Map<string, string>()
    if (groupByType.value) {
      let idx = 0
      for (const it of orderedItems) {
        if (!typeSectionMap.has(it.type)) {
          const prefix = cnNums[idx] ?? `${idx + 1}`
          typeSectionMap.set(it.type, `${prefix}、${it.typeLabel || it.type}`)
          idx += 1
        }
      }
    }

    if (targetMode.value === 'append') {
      if (!targetPaperId.value) {
        ElMessage.warning('请选择要追加的草稿卷')
        return
      }
      destId = targetPaperId.value
      destTitle = draftPapers.value.find((p) => p.id === destId)?.title || `#${destId}`
    } else {
      if (!courseId.value) {
        ElMessage.warning('请选择试卷所属课程')
        return
      }
      const cleanTitle = title.value.trim()
      if (!cleanTitle) {
        ElMessage.warning('请填写试卷标题')
        return
      }
      const paper = await createPaper({
        course_id: courseId.value,
        title: cleanTitle,
        purpose: 'PRACTICE',
        compose_mode: 'MANUAL',
      })
      destId = paper.id
      destTitle = paper.title
    }

    await addItems(
      destId,
      orderedItems.map((x) => ({
        question_id: x.id,
        score: x.score,
        section_title: groupByType.value ? typeSectionMap.get(x.type) ?? '' : '',
      })),
    )
    cart.clear()
    open.value = false
    ElMessage.success(
      targetMode.value === 'append'
        ? `已追加到《${destTitle}》`
        : `已创建试卷《${destTitle}》`,
    )
    void router.push({ name: 'PaperCompose', params: { id: destId } })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败')
  } finally {
    creating.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <Transition name="cartpop">
      <div v-if="cart.count > 0" class="pcart-fab">
        <button type="button" class="pcart-pill" @click="open = true">
          <span class="pcart-pill__title">试题篮</span>
          <b class="pcart-pill__num zf-num">{{ cart.count }}</b>
          <span class="pcart-pill__sep">·</span>
          <span class="pcart-pill__score zf-num">{{ cart.totalScore }} 分</span>
          <span class="pcart-pill__go">去组卷 →</span>
        </button>
      </div>
    </Transition>
  </Teleport>

  <el-drawer
    v-model="open"
    title="试题篮"
    size="520px"
    destroy-on-close
  >
    <div class="pcart-body">
      <div class="pcart-summary">
        <div class="pcart-tags">
          <span v-for="t in typeGroups" :key="t.type" class="pcart-chip">
            {{ t.label }} <b class="zf-num">{{ t.count }}</b>
            <el-input-number
              :model-value="t.score"
              :min="0.5"
              :max="50"
              :step="0.5"
              size="small"
              controls-position="right"
              style="width: 68px; margin-left: 4px"
              title="按题型批量改分"
              @change="(v: number | undefined) => setTypeScore(t.type, Number(v || 1))"
            />
            <span class="zf-dim">分/题</span>
          </span>
        </div>
        <button type="button" class="pcart-clear" @click="cart.clear()">清空</button>
      </div>

      <el-form label-position="top" class="pcart-form">
        <el-form-item label="放入方式">
          <el-radio-group v-model="targetMode" size="small">
            <el-radio-button value="new">新建草稿卷</el-radio-button>
            <el-radio-button value="append" :disabled="!draftPapers.length">
              追加到草稿卷（{{ draftPapers.length }}）
            </el-radio-button>
          </el-radio-group>
          <el-checkbox v-model="groupByType" style="margin-left: 12px">
            按题型自动分节
          </el-checkbox>
        </el-form-item>
        <template v-if="targetMode === 'new'">
          <el-form-item label="试卷名称">
            <el-input v-model="title" placeholder="例如：机械基础阶段测验" />
          </el-form-item>
          <el-form-item label="所属课程">
            <el-select v-model="courseId" style="width: 100%" placeholder="选择课程">
              <el-option
                v-for="c in courses"
                :key="c.id"
                :label="`${c.code} · ${c.name}`"
                :value="c.id"
              />
            </el-select>
          </el-form-item>
        </template>
        <el-form-item v-else label="选择草稿卷">
          <el-select v-model="targetPaperId" style="width: 100%" filterable placeholder="选择要追加的草稿卷">
            <el-option
              v-for="p in draftPapers"
              :key="p.id"
              :label="`${p.title}（${p.item_count} 题 / ${Number(p.total_score).toFixed(0)} 分）`"
              :value="p.id"
            />
          </el-select>
        </el-form-item>
      </el-form>

      <ul class="pcart-list">
        <li v-for="(it, idx) in cart.items" :key="it.id" class="pcart-row">
          <span class="pcart-idx zf-num">{{ idx + 1 }}</span>
          <div class="pcart-info">
            <div class="pcart-meta">
              <span class="pcart-type">{{ it.typeLabel }}</span>
              <span class="pcart-id zf-num">#{{ it.id }}</span>
            </div>
            <p class="pcart-stem">{{ it.stemPreview || '（无题干预览）' }}</p>
          </div>
          <el-input-number
            :model-value="it.score"
            :min="0.5"
            :max="50"
            :step="1"
            size="small"
            controls-position="right"
            style="width: 78px"
            @update:model-value="(v: number | undefined) => cart.setScore(it.id, Number(v || 1))"
          />
          <button type="button" class="pcart-del" @click="cart.remove(it.id)">移除</button>
        </li>
      </ul>
    </div>

    <template #footer>
      <div class="pcart-foot">
        <span class="zf-num">
          共 <b>{{ cart.count }}</b> 题 · 合计 <b>{{ cart.totalScore }}</b> 分
        </span>
        <div class="pcart-footacts">
          <el-button @click="open = false">继续选题</el-button>
          <el-button
            type="primary"
            :loading="creating"
            :disabled="!cart.count"
            @click="buildPaper"
          >
            {{ targetMode === 'append' ? '加入该试卷并打开' : '生成草稿卷并排版' }}
          </el-button>
        </div>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.pcart-fab {
  position: fixed;
  right: var(--zf-space-6);
  bottom: var(--zf-space-6);
  z-index: var(--zf-z-overlay);
}

.pcart-pill {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-2);
  height: 44px;
  padding: 0 var(--zf-space-4);
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: var(--zf-radius-pill);
  background: var(--zf-accent-ink);
  color: var(--zf-text-inverse);
  font: inherit;
  font-size: var(--zf-text-sm);
  box-shadow: var(--zf-shadow-lg);
  cursor: pointer;
  transition: background-color var(--zf-duration-fast) var(--zf-ease-fast);
}

.pcart-pill:hover {
  background: var(--zf-accent-ink-hover);
}

.pcart-pill__num {
  display: inline-grid;
  place-items: center;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  border-radius: var(--zf-radius-pill);
  background: var(--zf-brand);
  font-size: var(--zf-text-xs);
}

.pcart-pill__sep {
  opacity: 0.45;
}

.pcart-pill__score {
  color: rgba(255, 255, 255, 0.8);
  font-size: var(--zf-text-xs);
}

.pcart-pill__go {
  margin-left: var(--zf-space-1);
  color: var(--zf-brand-border);
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-medium);
}

.pcart-body {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

.pcart-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}

.pcart-tags {
  display: flex;
  flex-wrap: wrap;
  gap: var(--zf-space-2);
}

.pcart-chip {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.pcart-clear {
  border: 0;
  background: transparent;
  color: var(--zf-danger);
  font: inherit;
  font-size: var(--zf-text-xs);
  cursor: pointer;
}

.pcart-form :deep(.el-form-item) {
  margin-bottom: var(--zf-space-3);
}

.pcart-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.pcart-row {
  display: flex;
  align-items: flex-start;
  gap: var(--zf-space-2);
  padding: var(--zf-space-3);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-surface);
}

.pcart-idx {
  width: 22px;
  flex: none;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  padding-top: 2px;
}

.pcart-info {
  flex: 1;
  min-width: 0;
}

.pcart-meta {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
  font-size: 11px;
  color: var(--zf-text-tertiary);
}

.pcart-type {
  color: var(--zf-brand);
  font-weight: var(--zf-weight-medium);
}

.pcart-stem {
  margin: 4px 0 0;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-primary);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.pcart-del {
  flex: none;
  border: 0;
  background: transparent;
  color: var(--zf-text-tertiary);
  font: inherit;
  font-size: var(--zf-text-xs);
  cursor: pointer;
  padding-top: 4px;
}

.pcart-del:hover {
  color: var(--zf-danger);
}

.pcart-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-3);
  font-size: var(--zf-text-sm);
}

.pcart-footacts {
  display: flex;
  align-items: center;
  gap: var(--zf-space-2);
}

.cartpop-enter-active,
.cartpop-leave-active {
  transition: opacity var(--zf-duration-base) var(--zf-ease-base),
    transform var(--zf-duration-base) var(--zf-ease-base);
}

.cartpop-enter-from,
.cartpop-leave-to {
  opacity: 0;
  transform: translateY(10px);
}
</style>
