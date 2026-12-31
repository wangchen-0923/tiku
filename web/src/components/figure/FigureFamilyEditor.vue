<script setup lang="ts">
/**
 * 图库 · 图族编辑器。
 *
 * ★★ 整个界面围绕一个事实：**一道题要有 1 张正确画法 + 3 张干扰画法**。
 *   所以槽位是 1+3 而不是「一个成员列表」——老师要能一眼看出
 *   「正确位满了、干扰还缺 2 个」，而不是数一下列表里有几条。
 *
 * ★★ 三个字段**建好就锁**（视图、形体、以及族里的成员身份）：
 *     视图 / 形体 → 族内成员都按旧值校验过，改了等于全部失配
 *   后端会拒（`FIGURE.FAMILY_MISMATCH`），这里把输入框置灰并说明原因 ——
 *   只置灰不给理由，老师会以为界面坏了。
 *
 * ★ 干扰图的「错误类型」是**可选项**，不是必填：
 *   不填照样能出题（四个选项里那张就是错的），填了才能按错法筛
 *   （「这道题只考漏线」）。所以未填时只提示、不拦截。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import * as F from '@/api/figure'
import type {
  DefectKind,
  FamilyDetail,
  FamilyMember,
  FigureAsset,
  FigureRole,
} from '@/api/figure'
import { ApiError } from '@/api/http'
import FigureImage from '@/components/FigureImage.vue'
import FigurePickerDialog from './FigurePickerDialog.vue'
import {
  DEFECT_KIND_OPTIONS,
  VIEW_KIND_LABEL,
} from '@/constants/figure'

const props = defineProps<{
  modelValue: boolean
  familyId: number
  courseId: number | undefined
}>()
const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  changed: []
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const fam = ref<FamilyDetail | null>(null)
const loading = ref(false)
const error = ref('')
const saving = ref(false)

const form = ref({ name: '', subject_shape: '', status: 'ACTIVE', note: '' })

const pickerOpen = ref(false)
const pickRole = ref<FigureRole>('DISTRACTOR')

function errMsg(e: unknown): string {
  if (e instanceof ApiError) return e.message
  return e instanceof Error ? e.message : '请求失败'
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const d = await F.getFamily(props.familyId)
    fam.value = d
    form.value = {
      name: d.name,
      subject_shape: d.subject_shape,
      status: d.status,
      note: d.note,
    }
  } catch (e) {
    error.value = errMsg(e)
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.familyId] as const,
  ([open]) => {
    if (open) void load()
  },
  { immediate: true },
)

const members = computed(() => fam.value?.members ?? [])
const corrects = computed(() => members.value.filter((m) => m.family_role === 'CORRECT'))
const distractors = computed(() =>
  members.value.filter((m) => m.family_role === 'DISTRACTOR'),
)
const others = computed(() =>
  members.value.filter((m) => m.family_role !== 'CORRECT' && m.family_role !== 'DISTRACTOR'),
)

/** 槽位：1 个正确位 + 3 个干扰位（来自后端的 required） */
const correctSlots = computed(() => {
  const need = fam.value?.completeness.required.correct ?? 1
  return Array.from({ length: Math.max(need, corrects.value.length) }, (_, i) => i)
})
const distractorSlots = computed(() => {
  const need = fam.value?.completeness.required.distractor ?? 3
  return Array.from({ length: Math.max(need, distractors.value.length) }, (_, i) => i)
})

/** 锁定的判据：族内已有图 */
const locked = computed(() => members.value.length > 0)
/** 只读态：非创建者不能改别人建的族 */
const readonly = computed(() => fam.value?.can_edit === false)

const excludeIds = computed(() => members.value.map((m) => m.id))

function openPicker(role: FigureRole): void {
  pickRole.value = role
  pickerOpen.value = true
}

async function onPicked(assets: FigureAsset[]): Promise<void> {
  try {
    for (const a of assets) {
      await F.addFamilyMember(props.familyId, {
        asset_id: a.id,
        role: pickRole.value,
      })
    }
    ElMessage.success(`已加入 ${assets.length} 张`)
    await load()
    emit('changed')
  } catch (e) {
    // ★ 加入中途失败（形体不符）时，已经加进去的**不会回滚**。
    //   所以这里立刻重新加载，让界面显示真实状态，而不是停在乐观状态。
    ElMessage.error(errMsg(e))
    await load()
    emit('changed')
  }
}

async function setRole(m: FamilyMember, role: FigureRole): Promise<void> {
  try {
    await F.updateFamilyMember(props.familyId, { asset_id: m.id, role })
    await load()
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function setDefect(m: FamilyMember, value: string): Promise<void> {
  try {
    await F.updateFamilyMember(props.familyId, {
      asset_id: m.id,
      defect_kind: (value || '') as DefectKind | '',
    })
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function removeMember(m: FamilyMember): Promise<void> {
  try {
    await F.removeFamilyMember(props.familyId, m.id)
    await load()
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

async function saveInfo(): Promise<void> {
  if (!form.value.name.trim()) {
    ElMessage.warning('族名不能为空')
    return
  }
  saving.value = true
  try {
    await F.updateFamily(props.familyId, {
      name: form.value.name.trim(),
      // ★ 锁定态下不发送这两个字段：后端会拒，而「拒」不该由一次
      //   正常的保存动作触发。
      ...(locked.value ? {} : { subject_shape: form.value.subject_shape.trim() }),
      status: form.value.status as F.LifecycleStatus,
      note: form.value.note,
    })
    ElMessage.success('已保存')
    await load()
    emit('changed')
  } catch (e) {
    ElMessage.error(errMsg(e))
  } finally {
    saving.value = false
  }
}

async function removeFamily(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '删除族不会删除图片 —— 族里的图会变回普通底图，可以单独使用。',
      '删除图族',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const res = await F.deleteFamily(props.familyId)
    ElMessage.success(`图族已删除，${res.released_members} 张图已退出该族`)
    emit('changed')
    visible.value = false
  } catch (e) {
    ElMessage.error(errMsg(e))
  }
}

const gap = computed(() => fam.value?.completeness.missing ?? [])
</script>

<template>
  <el-drawer v-model="visible" :size="720" title="图族" destroy-on-close>
    <div v-loading="loading" class="fe">
      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />

      <template v-if="fam">
        <el-alert
          v-if="readonly"
          type="info"
          :closable="false"
          show-icon
          title="该图族由其他老师创建，当前为只读模式"
        />
        <!-- ══════════ 完整性 ══════════ -->
        <div class="fe__state" :class="{ 'is-ok': fam.completeness.is_complete }">
          <template v-if="fam.completeness.is_complete">
            够 1 正 3 错，可以在出题时整族选入
          </template>
          <template v-else>
            {{ gap.join('、') }} —— 补齐后才能用于出题
          </template>
        </div>

        <!-- ══════════ 槽位 ══════════ -->
        <div class="fe__sect">
          <div class="fe__sect-head">正确画法</div>
          <div class="fe__slots fe__slots--one">
            <div v-for="i in correctSlots" :key="`c${i}`" class="slot">
              <template v-if="corrects[i]">
                <FigureImage
                  :asset-id="corrects[i].asset_id"
                  :width="corrects[i].width"
                  :height="corrects[i].height"
                  :alt="corrects[i].title"
                />
                <div class="slot__t">{{ corrects[i].title }}</div>
                <div v-if="!readonly" class="slot__ops">
                  <el-button text size="small" type="danger" @click="removeMember(corrects[i])">
                    移出
                  </el-button>
                </div>
              </template>
              <button v-else-if="!readonly" type="button" class="slot slot--empty" @click="openPicker('CORRECT')">
                <span class="slot__plus">+</span>
                <span class="slot__hint">添加正确画法</span>
              </button>
              <div v-else class="slot slot--empty">
                <span class="slot__hint">暂无正确画法</span>
              </div>
            </div>
          </div>
        </div>

        <div class="fe__sect">
          <div class="fe__sect-head">
            干扰画法
            <span class="zf-dim">{{ distractors.length }}/{{ fam.completeness.required.distractor }}</span>
          </div>
          <div class="fe__slots">
            <div v-for="i in distractorSlots" :key="`d${i}`" class="slot">
              <template v-if="distractors[i]">
                <FigureImage
                  :asset-id="distractors[i].asset_id"
                  :width="distractors[i].width"
                  :height="distractors[i].height"
                  :alt="distractors[i].title"
                />
                <div class="slot__t" :title="distractors[i].title">{{ distractors[i].title }}</div>
                <el-select
                  :model-value="distractors[i].defect_kind"
                  size="small"
                  placeholder="错误类型"
                  :disabled="readonly"
                  class="slot__sel"
                  @change="(v: string) => setDefect(distractors[i], v)"
                >
                  <el-option
                    v-for="o in DEFECT_KIND_OPTIONS"
                    :key="o.value"
                    :label="o.label"
                    :value="o.value"
                  />
                </el-select>
                <div v-if="!readonly" class="slot__ops">
                  <el-button text size="small" type="danger" @click="removeMember(distractors[i])">
                    移出
                  </el-button>
                </div>
              </template>
              <button v-else-if="!readonly" type="button" class="slot slot--empty" @click="openPicker('DISTRACTOR')">
                <span class="slot__plus">+</span>
                <span class="slot__hint">添加干扰画法</span>
              </button>
              <div v-else class="slot slot--empty">
                <span class="slot__hint">暂无干扰画法</span>
              </div>
            </div>
          </div>
        </div>

        <!-- ══════════ 角色不明确的成员 ══════════ -->
        <div v-if="others.length" class="fe__sect">
          <div class="fe__sect-head">
            未分配角色
            <span class="zf-dim">{{ others.length }} 张</span>
          </div>
          <p class="fe__hint">
            这些图既不算正确也不算干扰，不会进入选项。给它们指定角色，或移出族。
          </p>
          <div class="fe__others">
            <div v-for="m in others" :key="m.id" class="fe__other">
              <span class="fe__other-t">{{ m.title }}</span>
              <template v-if="!readonly">
                <el-button text size="small" @click="setRole(m, 'CORRECT')">
                  设为正确
                </el-button>
                <el-button text size="small" @click="setRole(m, 'DISTRACTOR')">
                  设为干扰
                </el-button>
                <el-button text size="small" type="danger" @click="removeMember(m)">
                  移出
                </el-button>
              </template>
            </div>
          </div>
        </div>

        <!-- ══════════ 族信息 ══════════ -->
        <div class="fe__sect">
          <div class="fe__sect-head">族信息</div>
          <el-form label-width="72px" label-position="left" :disabled="readonly">
            <el-form-item label="名称">
              <el-input v-model="form.name" maxlength="200" />
            </el-form-item>
            <el-form-item label="视图">
              <el-input :model-value="VIEW_KIND_LABEL[fam.view_kind] ?? fam.view_kind" disabled />
            </el-form-item>
            <el-form-item label="形体">
              <el-input v-model="form.subject_shape" :disabled="locked" maxlength="100" />
              <div class="fe__hint">
                {{
                  locked
                    ? '族内已有图：形体和视图都参与一致性校验，要改请先移出全部成员。'
                    : '族内每张图都要写同样的形体。'
                }}
              </div>
            </el-form-item>
            <el-form-item label="状态">
              <el-select v-model="form.status" style="width: 100%">
                <el-option label="启用" value="ACTIVE" />
                <el-option label="草稿" value="DRAFT" />
                <el-option label="归档" value="ARCHIVED" />
              </el-select>
            </el-form-item>
            <el-form-item label="备注">
              <el-input v-model="form.note" maxlength="200" placeholder="选填" />
            </el-form-item>
          </el-form>
          <div v-if="!readonly" class="fe__row">
            <el-button @click="removeFamily">删除图族</el-button>
            <div class="fe__spacer" />
            <el-button type="primary" :loading="saving" @click="saveInfo">保存</el-button>
          </div>
        </div>
      </template>
    </div>

    <FigurePickerDialog
      v-model="pickerOpen"
      :course-id="courseId"
      :view-kind="fam?.view_kind"
      :subject-shape="fam?.subject_shape"
      :exclude-ids="excludeIds"
      @picked="onPicked"
    />
  </el-drawer>
</template>

<style scoped>
.fe {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
  padding-bottom: var(--zf-space-6);
}

.fe__state {
  padding: var(--zf-space-2) var(--zf-space-3);
  font-size: 13px;
  color: var(--zf-warning);
  background: var(--zf-warning-bg);
  border-radius: var(--zf-radius-sm);
}

.fe__state.is-ok {
  color: var(--zf-success);
  background: var(--zf-success-bg);
}

.fe__sect {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-2);
}

.fe__sect-head {
  display: flex;
  gap: var(--zf-space-2);
  align-items: baseline;
  font-size: 13px;
  font-weight: 500;
  color: var(--zf-text-primary);
}

.fe__slots {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: var(--zf-space-2);
}

.fe__slots--one {
  grid-template-columns: minmax(120px, 160px);
}

.slot {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--zf-space-2);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  min-width: 0;
}

.slot--empty {
  align-items: center;
  justify-content: center;
  min-height: 132px;
  color: var(--zf-text-tertiary);
  cursor: pointer;
  background: var(--zf-bg-subtle);
  border-style: dashed;
}

.slot--empty:hover {
  color: var(--zf-brand);
  border-color: var(--zf-brand-border);
}

.slot__plus {
  font-size: 20px;
  line-height: 1;
}

.slot__hint {
  margin-top: 4px;
  font-size: 12px;
}

.slot__t {
  overflow: hidden;
  font-size: 12px;
  color: var(--zf-text-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.slot__sel {
  width: 100%;
}

.slot__ops {
  display: flex;
  justify-content: flex-end;
}

.fe__hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--zf-text-tertiary);
}

.fe__others {
  display: flex;
  flex-direction: column;
}

.fe__other {
  display: flex;
  gap: var(--zf-space-1);
  align-items: center;
  padding: var(--zf-space-1) 0;
  border-bottom: 1px solid var(--zf-border-subtle);
}

.fe__other:last-child {
  border-bottom: none;
}

.fe__other-t {
  flex: 1;
  overflow: hidden;
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fe__row {
  display: flex;
  gap: var(--zf-space-2);
  align-items: center;
  padding-top: var(--zf-space-2);
}

.fe__spacer {
  flex: 1;
}
</style>
