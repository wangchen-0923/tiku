<script setup lang="ts">
/**
 * 概览面板：座位表 + 未排座 + 排座工具。
 *
 * ★★ 三个「不静默」都在这一屏里落地（缺一个老师就会做错事）：
 *
 *   1. **草稿与已保存分离** —— 拖动只改本地；草稿条写「N 处改动未保存，
 *      座位表和导出都还用已保存的座位」。不写这句，老师导出完才发现座位是旧的。
 *   2. **同座重复阻断保存** —— 红格 + `×2` + 点名学号，保存按钮灰掉。
 *   3. **排布来源标注** —— 有坐标的是「已排定」，只有座号/学号的是**推算**，
 *      必须在页面顶部说出来。推算不标注，等于让老师以为座位是他排的。
 *
 * ★ 交互有两条路径：拖拽（鼠标）与「点一下选中、再点一下落位」（触屏/键盘）。
 *   只有拖拽的话，平板上排不了座。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import type { SeatPerson } from '@/api/org'
import { useSeatmap } from '@/composables/useSeatmap'
import { masteryTone, type SeatTone } from '@/utils/masteryTone'

import SeatMap from './SeatMap.vue'
import SeatHoverCard from './SeatHoverCard.vue'
import LayoutDialog from './LayoutDialog.vue'
import ExportSeatmapDialog from './ExportSeatmapDialog.vue'
import EmptyState from '@/components/ui/EmptyState.vue'

const props = defineProps<{
  classroomId: number
  classroomName: string
  canManage: boolean
  /** 账号 id → 平均掌握度（已按 min_confidence 过滤，`null` = 数据不足） */
  mastery: Map<number, number | null>
  /** 名册行 id → 该生自己的薄弱知识点（升序）。缺省表示没有 */
  weakByRoster?: Map<number, Array<{ name: string; avg: number; samples: number }>>
  /** 档案抽屉开着 → 座位表改用窄一档的最小宽度，别让右侧两列被裁成半格 */
  dense?: boolean
  /**
   * 收交图层：点座位 = 切换「已交/未交」，而不是打开档案。
   *
   * ★ 为什么用开关而不是新页面：这一层要的正是**空间位置**（谁坐哪、
   *   谁的本子没交），离开座位表就没意义。切页面等于把图扔掉。
   */
  collectMode?: boolean
  /** `student_id → 收交状态`（收交图层上色用；未传则不上色） */
  handIn?: Map<number, 'HANDED' | 'MISSING' | 'UNKNOWN' | 'NOT_IN_LIST'>
}>()

const emit = defineEmits<{
  (e: 'changed'): void
  (e: 'open-roster'): void
  /** 点座位 = 看这个人的档案（父级统一渲染抽屉：名册也要能开同一个） */
  (e: 'open-profile', rosterId: number): void
  /** 收交图层：点座位 → 父级切换该生状态（三态循环） */
  (e: 'toggle-hand-in', rosterId: number): void
  /** 座位表摘要回传给页头计数格 —— 避免同一次数据在页头再取一遍 */
  (e: 'summary', s: { unplaced: number; seated: number; capacity: number } | null): void
  /** 框选结束：回传本次框到的学生（去重，按 roster_id） */
  (e: 'pick-change', rosterIds: number[]): void
}>()

const sm = useSeatmap(computed(() => props.classroomId))

/* ── 框选（收交图层，2026-12-04）──────────────────────────
 *
 * ★★ 为什么是「按住划过去」而不是「点一个选中、再点另一个加选」：
 *   收交登记的真实动作是「这一排都交了」—— 一个班 45 人，逐个点 45 次
 *   才能标一排；划过去一次就是 8 个人。而多选还有一个隐形代价：
 *   选中状态没有任何提示时，老师以为在标状态，其实在攒选择。
 *
 * ★ 单击仍然保留原来的「立即标成目标状态」：划动才进入框选。
 *   判据是**位移 4px**，不是「框到几个格子」—— 手抖 2px 不该把单击变成框选。
 */
const picked = ref<Set<string>>(new Set())
const brush = ref<{ x: number; y: number; moved: boolean; base: Set<string> } | null>(null)
/** 刚框选完的那一下 click 要吞掉：否则松手时会顺手把最后一个格子标了状态 */
let suppressClickUntil = 0

function seatUnder(x: number, y: number): HTMLElement | null {
  const el = document.elementFromPoint(x, y)
  return el instanceof HTMLElement ? el.closest<HTMLElement>('[data-seat]') : null
}

function onMapPointerDown(e: PointerEvent): void {
  if (!props.collectMode) return
  const seat = (e.target as HTMLElement | null)?.closest<HTMLElement>('[data-seat]')
  if (!seat?.dataset.seat) return
  // ★ 有拖拽中的学生时不要抢手势：那是换座，不是收交
  if (dragging.value || selected.value) return
  brush.value = {
    x: e.clientX, y: e.clientY, moved: false,
    base: e.shiftKey ? new Set(picked.value) : new Set(),
  }
  // ★ 捕获指针：划到座位表外面（比如划过侧栏）时仍能收到 move/up，
  //   否则会出现「划一半就断了」。
  ;(e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId)
}

function onMapPointerMove(e: PointerEvent): void {
  const b = brush.value
  if (!b) return
  if (!b.moved) {
    if (Math.hypot(e.clientX - b.x, e.clientY - b.y) < 4) return
    b.moved = true
    // 起步那一格也要算进来，否则从格子边缘划过时会漏掉第一个
    const startKey = seatUnder(b.x, b.y)?.dataset.seat
    const next = new Set(b.base)
    if (startKey) next.add(startKey)
    picked.value = next
  }
  const seat = seatUnder(e.clientX, e.clientY)
  const key = seat?.dataset.seat
  if (!key || picked.value.has(key)) return
  const next = new Set(picked.value)
  next.add(key)
  picked.value = next
}

function onMapPointerUp(): void {
  const b = brush.value
  brush.value = null
  if (!b?.moved) {
    // 没划动 = 单击，交回 onClickCell 走原来的「立即标状态」
    picked.value = new Set(b?.base ?? [])
    return
  }
  suppressClickUntil = Date.now() + 250
  emitPicked()
}

function emitPicked(): void {
  const ids = new Set<number>()
  for (const key of picked.value) {
    const p = sm.occupant.value.get(key)
    if (p) ids.add(p.roster_id)
  }
  emit('pick-change', [...ids])
}

/** 父级应用完批量标记后清空 */
function clearPicks(): void {
  picked.value = new Set()
  emit('pick-change', [])
}

/** 退出收交图层时把框选一起清掉：留着会在下次进来时莫名高亮几个座位 */
watch(() => props.collectMode, (on) => {
  if (!on) clearPicks()
  else onHoverLeave()
})

const dragging = ref<SeatPerson | null>(null)
const selected = ref<SeatPerson | null>(null)
const layoutOpen = ref(false)
const exportOpen = ref(false)

/**
 * 悬停卡片。
 *
 * ★ 延迟 240ms 才出现：鼠标扫过整排座位时不应该闪出一串卡片。
 * ★ 用 `setTimeout` 而不是 CSS `:hover` 延迟 —— 卡片要跟着格子位置算坐标，
 *   纯 CSS 做不到（见 SeatHoverCard 的说明）。
 */
const hover = ref<{
  person: SeatPerson
  slotKey: string
  rect: DOMRect
} | null>(null)
let hoverTimer: ReturnType<typeof setTimeout> | undefined

function onHoverEnter(detail: {
  person: SeatPerson
  slotKey: string
  rect: DOMRect
}): void {
  // 拖拽过程中不弹卡片：手正忙着，卡片只会挡住落点
  if (dragging.value) return
  // ★ 收交图层也不弹：这一层要看的是「谁没交」，而卡片讲的是掌握度、
  //   学号、座号 —— 而且它正好盖住刚划过的几个座位。
  if (props.collectMode) return
  clearTimeout(hoverTimer)
  hoverTimer = setTimeout(() => { hover.value = detail }, 240)
}

function onHoverLeave(): void {
  clearTimeout(hoverTimer)
  hover.value = null
}

onMounted(() => {
  void sm.load()
  // ★ 第三个参数 capture：`scroll` 不冒泡，而座位表内部有横向滚动容器。
  //   不加这句，滚动后卡片会停在原来的屏幕位置 —— 和它描述的人错位。
  window.addEventListener('scroll', onHoverLeave, true)
  // ★ 挂在 window 上而不是容器：划到边缘再松手很常见，
  //   容器收不到 pointerup 就会一直停在「正在框选」。
  window.addEventListener('pointerup', onMapPointerUp)
})

onBeforeUnmount(() => {
  clearTimeout(hoverTimer)
  window.removeEventListener('scroll', onHoverLeave, true)
  window.removeEventListener('pointerup', onMapPointerUp)
})

watch(() => sm.payload.value, (p) => {
  emit('summary', p
    ? { unplaced: p.summary.unplaced, seated: p.summary.seated, capacity: p.summary.capacity }
    : null)
})
watch(() => props.classroomId, () => {
  // ★ 父组件已经做过「丢弃草稿」的确认，这里直接换班
  selected.value = null
  dragging.value = null
  void sm.load()
})

// ── 色阶（按账号的掌握度 → 按名册行的色档）──────────────
const masteryByRoster = computed(() => {
  const m = new Map<number, number | null>()
  for (const p of sm.people.value) {
    m.set(p.roster_id, p.student_id != null
      ? (props.mastery.get(p.student_id) ?? null)
      : null)
  }
  return m
})

const tones = computed(() => {
  const m = new Map<number, SeatTone>()
  // ★ 这里的 `v` 已经过置信度过滤（父组件按 `min_confidence` 算过均值），
  //   所以传 `confidence=1` 只是「不再二次过滤」，不是把数据当成可信。
  for (const [rid, v] of masteryByRoster.value) m.set(rid, masteryTone(v, 1, 0))
  return m
})

const conflictKeys = computed(
  () => new Set(sm.conflicts.value.map((c) => c.key)))

/** 某个人的薄弱知识点（没有就空数组 —— 卡片据此决定要不要那一块）。 */
function weakOf(rosterId: number): Array<{ name: string; avg: number }> {
  return props.weakByRoster?.get(rosterId) ?? []
}

const sources = computed(() => sm.sourceById.value)
/** 已转出但占着座的人（后端单独给，不混在 `people` 里）。 */
const leftSeats = computed(() => sm.payload.value?.left_with_seat ?? [])

// ── 保存按钮的「灰掉」────────────────────────────────────
// ★ `el-button.is-disabled` 在这套主题下**没有可见变化**，必须上 inline style
const saveStyle = computed(() => (sm.canSave.value || !sm.dirty.value
  ? undefined
  : { opacity: '0.42', pointerEvents: 'none' as const }))

// ── 落位 ────────────────────────────────────────────────
function onDrop(slotKey: string): void {
  const person = dragging.value ?? selected.value
  if (!person) return
  const target = sm.occupant.value.get(slotKey)
  const from = sm.draft.value.get(person.roster_id) || ''
  sm.place(person.roster_id, slotKey)
  dragging.value = null
  selected.value = null
  if (target && target.roster_id !== person.roster_id) {
    // ★ 互换要明确说出来：老师看到两个人同时动了，才知道发生了什么
    ElMessage({
      message: `${person.display_name} ↔ ${target.display_name} 已互换`,
      type: 'success',
      duration: 2200,
    })
  } else if (!from) {
    ElMessage({ message: `${person.display_name} 已排到 ${slotKey}`, duration: 1600 })
  }
}

/**
 * 点击格子：**按「有没有选人」分成两种意图**。
 *
 *   有选中（从「未排座」点了一个人）→ 把他放到这一格（触屏/键鼠的点选路径）
 *   没有选中 + 格子上有人         → 打开这个人的档案
 *   没有选中 + 空格子             → 什么都不做
 *
 * ★★ 为什么不是「点一下就选中」（旧实现）：那会让「想看看他是谁」
 *    变成「先选中他」，接着随便点第二个座位就**意外换座**了 ——
 *    而且换座前不会有任何确认。
 */
function onClickCell(slotKey: string): void {
  // 刚划完的那一下 click 不算单击（详见 onMapPointerUp）
  if (Date.now() < suppressClickUntil) return
  const picked = dragging.value ?? selected.value
  if (picked) {
    // 点他自己现在的位置 = 反悔，取消选中（否则会陷入「选了但没地方放」）
    const from = sm.draft.value.get(picked.roster_id) || ''
    if (from && from === slotKey) {
      dragging.value = null
      selected.value = null
      return
    }
    onHoverLeave()
    onDrop(slotKey)
    return
  }
  const here = sm.occupant.value.get(slotKey)
  if (!here) return
  onHoverLeave()
  // ★ 收交图层里点座位 = 登记，不是看档案。同一个手势两种含义，
  //   由当前图层决定，而不是再加一个按钮。
  if (props.collectMode) {
    emit('toggle-hand-in', here.roster_id)
    return
  }
  emit('open-profile', here.roster_id)
}

function onUnplace(): void {
  const person = dragging.value ?? selected.value
  if (!person) return
  sm.place(person.roster_id, null)
  dragging.value = null
  selected.value = null
}

async function doSave(): Promise<void> {
  const ok = await sm.save()
  if (ok) {
    ElMessage.success('座位表已保存')
    emit('changed')
  } else if (sm.error.value) {
    ElMessageBox.alert(sm.error.value, '没能保存', { type: 'warning' })
      .catch(() => {})
  }
}

async function doAuto(order: 'row' | 'col'): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `将按学号重排全班（${order === 'row' ? '横排往后' : '一组到底'}）。\n\n` +
      (sm.dirty.value
        ? `★ 当前有 ${sm.dirtyCount.value} 处未保存的改动会被覆盖。\n\n`
        : '')
      + '讲台两侧**不会**自动安排人 —— 那是最边角的位置，留给你决定。\n'
      + '排完先看看，确认后再点保存。',
      '一键排座',
      { type: 'info', confirmButtonText: '按学号排', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const res = await sm.autoSeat({ order })
  if (res.ok) {
    ElMessage.success(
      res.unplaced > 0
        ? `已排出草稿 · ${res.unplaced} 人没有座位（容量不够）`
        : '已排出草稿 · 确认后点「保存」',
    )
  }
}

async function applyLayout(next: Parameters<typeof sm.applyLayout>[0]): Promise<void> {
  const res = await sm.applyLayout(next)
  if (!res.ok) {
    ElMessage.error(sm.error.value || '排布保存失败')
    return
  }
  layoutOpen.value = false
  emit('changed')
  ElMessage.success('排布已保存')
  if (res.cleared.length) {
    // ★ 作废了什么必须点名，不能只说「部分座位已失效」
    const names = res.cleared.slice(0, 6).map((x) => x.name).join('、')
    ElMessageBox.alert(
      `${res.cleared.length} 个座位超出新排布，已回到「未排座」：\n${names}`
      + (res.cleared.length > 6 ? ' 等' : ''),
      '排布已改小', { type: 'warning' },
    ).catch(() => {})
  }
}

async function releaseLeftSeats(): Promise<void> {
  const list = leftSeats.value
  if (!list.length) return
  try {
    await ElMessageBox.confirm(
      `释放 ${list.length} 位已转出学生的座位：\n`
      + list.map((x) => `${x.name}（${x.seat_key}）`).join('、'),
      '释放座位', { type: 'warning', confirmButtonText: '释放' },
    )
  } catch { return }
  // ★ 已转出的人不在 `people` 里，只能走「保存时把它们置空」——
  //   所以这里逐个调用更新学生接口不现实，改为提示走名册。
  ElMessage.info('请到「名册」里把这些人彻底移除后，座位会自动释放')
  emit('open-roster')
}

/** 供父组件在切班级/切模式前调用。 */
defineExpose({
  confirmDiscard: sm.confirmDiscard,
  reload: sm.load,
  /** 批量标记完成后由父级清掉框选高亮 */
  clearPicks,
})

const summary = computed(() => sm.payload.value?.summary ?? null)
const gap = computed(() => sm.capacityGap.value)
</script>

<template>
  <div v-loading="sm.loading.value" class="ov">
    <!-- ══════ 提示条（每条都对应一件老师必须知道的事）══════ -->
    <el-alert
      v-if="sm.error.value" type="error" :title="sm.error.value"
      show-icon :closable="false"
    />

    <el-alert
      v-if="sm.payload.value?.layout_warning"
      type="warning" show-icon :closable="false"
      :title="sm.payload.value.layout_warning"
    />

    <div
      v-if="sm.payload.value?.layout_source === 'DEFAULT'"
      class="ov__note"
    >
      <span>
        当前用<b>默认排布</b>（5 排 × 4 桌 × 2 人），还没按教室实际设置过。
      </span>
      <el-button
        v-if="canManage" size="small" type="primary" plain
        @click="layoutOpen = true"
      >
        按教室实际调整
      </el-button>
    </div>

    <div v-if="sm.inferredCount.value > 0" class="ov__note ov__note--info">
      <span>
        其中 <b>{{ sm.inferredCount.value }}</b> 个座位的坐标是<b>推算</b>的
        （有座号按座号、没有按学号），不是你排的。拖动后点保存才会变成「已排定」。
      </span>
    </div>

    <div v-if="leftSeats.length" class="ov__note ov__note--warn">
      <span>
        <b>{{ leftSeats.length }}</b> 人已转出但仍占着座位
        （不出现在座位表里）。
      </span>
      <el-button size="small" @click="releaseLeftSeats">处理</el-button>
    </div>

    <div v-if="gap.diff < 0" class="ov__note ov__note--warn">
      <span>
        座位不够：<b>{{ gap.cap }}</b> 座 · 在册 <b>{{ gap.active }}</b> ·
        差 <b>{{ -gap.diff }}</b> 人。可以加排数，或让这些人先站着 ——
        未排座的人不会影响成绩。
      </span>
      <el-button v-if="canManage" size="small" @click="layoutOpen = true">
        加座位
      </el-button>
    </div>

    <!-- ══════ 工具条 ══════ -->
    <div class="ov__tools">
      <div class="ov__tools-l">
        <template v-if="canManage">
          <el-button
            type="primary" size="small" :loading="sm.saving.value"
            :style="saveStyle" @click="doSave"
          >
            保存{{ sm.dirtyCount.value ? `（${sm.dirtyCount.value} 处）` : '' }}
          </el-button>
          <el-button
            v-if="sm.dirty.value" size="small"
            @click="sm.resetDraft()"
          >
            撤销改动
          </el-button>
          <el-dropdown trigger="click" @command="doAuto">
            <el-button size="small" :loading="sm.saving.value">
              一键排座
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="row">横排往后（一排填满再下一排）</el-dropdown-item>
                <el-dropdown-item command="col">一组到底（再换下一组）</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button size="small" @click="layoutOpen = true">桌椅排列</el-button>
        </template>
        <span v-else class="zf-dim">只读 —— 只有班级归属教师或学校账户能排座</span>
      </div>
      <div class="ov__tools-r">
        <span class="zf-dim">
          已坐 {{ summary?.seated ?? 0 }} / {{ summary?.capacity ?? 0 }} 座
        </span>
        <el-button size="small" @click="exportOpen = true">导出座位表</el-button>
      </div>
    </div>

    <!-- ══════ 选中条 ══════ -->
    <!-- ★ 必须有：有选中时「点座位」的语义从「看档案」变成「落位」。
         不把它说出来，老师点座位没弹档案会以为界面坏了。 -->
    <div v-if="selected && !dragging" class="ov__picked">
      <span>
        已选中 <b>{{ selected.display_name }}</b> —— 点一个座位把他放过去，
        再点一次同一格可取消。
      </span>
      <el-button size="small" @click="selected = null">取消选择</el-button>
    </div>

    <!-- ══════ 草稿条 ══════ -->
    <div v-if="sm.dirty.value" class="ov__draft">
      <span>
        <b>{{ sm.dirtyCount.value }}</b> 处改动未保存 ——
        座位表和导出<b>都还用已保存的座位</b>。
      </span>
      <el-button size="small" type="primary" :style="saveStyle" @click="doSave">
        保存
      </el-button>
    </div>

    <!-- ══════ 冲突条 ══════ -->
    <div v-if="sm.conflicts.value.length" class="ov__conflict">
      <b>同一座位有两人，不能保存：</b>
      <span v-for="c in sm.conflicts.value" :key="c.key" class="ov__conflict-item">
        {{ c.key }} — {{ c.names.join('、') }}
      </span>
    </div>

    <!-- ══════ 座位表 ══════ -->
    <div
      v-if="sm.layout.value"
      class="ov__map"
      :class="{ 'ov__map--picking': collectMode }"
      @pointerdown="onMapPointerDown"
      @pointermove="onMapPointerMove"
    >
      <SeatMap
        :layout="sm.layout.value"
        :slots="sm.payload.value?.slots ?? []"
        :occupant="sm.occupant.value"
        :tones="tones"
        :mastery="masteryByRoster"
        :conflicts="conflictKeys"
        :sources="sources"
        :seat-min="dense ? 64 : undefined"
        :picked="picked"
        :pick-mode="collectMode"
        @drop-on="onDrop"
        :hand-in="collectMode ? handIn : undefined"
        @click-cell="onClickCell"
        @hover-enter="onHoverEnter"
        @hover-leave="onHoverLeave"
        @drag-start="(p) => { dragging = p; selected = p }"
      />
      <!-- 悬停卡片：单实例，`fixed` + Teleport（见组件说明） -->
      <SeatHoverCard
        v-if="hover"
        :detail="hover"
        :mastery="masteryByRoster.get(hover.person.roster_id) ?? null"
        :tone="tones.get(hover.person.roster_id) ?? 'na'"
        :source="sources.get(hover.person.roster_id) ?? null"
        :weak-nodes="weakOf(hover.person.roster_id)"
      />
    </div>
    <EmptyState v-else-if="!sm.loading.value" text="这个班还没有座位表 —— 先添加学生，再点「桌椅排列」设定教室。" />

    <!-- ══════ 未排座 ══════ -->
    <div
      class="ov__unplaced"
      :class="{ 'ov__unplaced--active': dragging || selected }"
      @dragover.prevent
      @drop.prevent="onUnplace"
    >
      <!-- ★ 没人未排座时**不写操作提示**：那句「拖到上面的空位，或先点姓名再点座位」
           在空列表旁边是一条走不通的指令（没有姓名条可拖），而且和「全班都有座位」
           说的是同一件事。两条并排出现 = 老师先读到一句做不到的话。 -->
      <template v-if="sm.unplaced.value.length">
        <div class="ov__unplaced-head">
          <b>未排座 {{ sm.unplaced.value.length }} 人</b>
          <span class="zf-dim">拖到上面的空位，或先点姓名再点座位</span>
        </div>
        <div class="ov__chips">
          <span
            v-for="p in sm.unplaced.value" :key="p.roster_id"
            class="ov__chip"
            :class="{ 'ov__chip--on': selected?.roster_id === p.roster_id }"
            draggable="true"
            @dragstart="dragging = p; selected = p"
            @click="selected = selected?.roster_id === p.roster_id ? null : p"
          >
            {{ p.display_name }}
            <i v-if="!p.is_bound" class="ov__chip-dot" aria-hidden="true" />
          </span>
        </div>
      </template>
      <div v-else class="ov__unplaced-head">
        <b>未排座 0 人</b>
      </div>
    </div>

    <!-- ══════ 弹窗 ══════ -->
    <LayoutDialog
      v-if="sm.layout.value"
      v-model="layoutOpen"
      :layout="sm.layout.value"
      :active-count="sm.people.value.length"
      @confirm="applyLayout"
    />
    <ExportSeatmapDialog
      v-model="exportOpen"
      :classroom-id="classroomId"
      :classroom-name="classroomName"
      :layout="sm.layout.value"
      :slots="sm.payload.value?.slots ?? []"
      :occupant="sm.occupant.value"
    />
  </div>
</template>

<style scoped>
.ov { display: flex; flex-direction: column; gap: var(--zf-space-3); }

.ov__note {
  display: flex; align-items: center; justify-content: space-between;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-3);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-secondary);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-border-subtle);
  border-radius: var(--zf-radius-md);
}

.ov__note--info { background: var(--zf-brand-subtle); border-color: var(--zf-brand-border); }
.ov__note--warn { background: #FFF8E6; border-color: #F5D58A; }

.ov__tools {
  display: flex; align-items: center; justify-content: space-between;
  gap: var(--zf-space-3); flex-wrap: wrap;
}
.ov__tools-l, .ov__tools-r {
  display: flex; align-items: center; gap: var(--zf-space-2);
}

.ov__draft {
  display: flex; align-items: center; justify-content: space-between;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-3);
  font-size: var(--zf-text-sm);
  color: var(--zf-brand-deep);
  background: var(--zf-brand-subtle);
  border: 1px solid var(--zf-brand-border);
  border-radius: var(--zf-radius-md);
}

/* 选中条：与草稿条同形但不同色 —— 一个是「还没保存」，一个是「手里拿着人」 */
.ov__picked {
  display: flex; align-items: center; justify-content: space-between;
  gap: var(--zf-space-3);
  padding: var(--zf-space-2) var(--zf-space-3);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  background: var(--zf-bg-subtle);
  border: 1px solid var(--zf-brand-border);
  border-left: 3px solid var(--zf-brand);
  border-radius: var(--zf-radius-md);
}

.ov__conflict {
  display: flex; align-items: center; gap: var(--zf-space-2); flex-wrap: wrap;
  padding: var(--zf-space-2) var(--zf-space-3);
  font-size: var(--zf-text-sm);
  color: var(--zf-danger);
  background: var(--zf-danger-bg);
  border: 1px solid #F3C6C2;
  border-radius: var(--zf-radius-md);
}
.ov__conflict-item {
  padding: 0 var(--zf-space-2);
  background: #fff;
  border-radius: var(--zf-radius-xs);
}

.ov__map {
  padding: var(--zf-space-4);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-lg);
}

.ov__unplaced {
  padding: var(--zf-space-3);
  background: var(--zf-bg-subtle);
  border: 1px dashed var(--zf-border-strong);
  border-radius: var(--zf-radius-md);
  transition: border-color 0.15s, background 0.15s;
}
.ov__unplaced--active { border-color: var(--zf-brand); background: var(--zf-brand-subtle); }

.ov__unplaced-head {
  display: flex; align-items: baseline; gap: var(--zf-space-2);
  font-size: var(--zf-text-sm); margin-bottom: var(--zf-space-2);
}

.ov__chips { display: flex; flex-wrap: wrap; gap: var(--zf-space-2); }
.ov__chips-empty { font-size: var(--zf-text-sm); }

.ov__chip {
  position: relative;
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px var(--zf-space-2);
  font-size: var(--zf-text-sm);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-pill);
  cursor: grab;
  user-select: none;
}
.ov__chip--on { border-color: var(--zf-brand); box-shadow: 0 0 0 2px var(--zf-brand-subtle); }
.ov__chip-dot {
  width: 5px; height: 5px; border-radius: 50%; background: #f59e0b;
}
</style>
