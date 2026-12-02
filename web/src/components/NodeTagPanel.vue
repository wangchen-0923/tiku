<script setup lang="ts">
/**
 * 知识点的「个性标签」面板（批次 C · 方案第 4 条）。
 *
 * ★★ 为什么做成独立组件：
 *
 *   知识体系管理页已经 1600+ 行，标签又要「展示 + 多选 + 新建 + 删除」
 *   四件事。塞进页面里会让那一页更难读，而且标签区与「结构编辑」是
 *   两种操作（一个是改教材骨架，一个是记自己的口味），混在一起
 *   容易让老师以为删标签会动知识点。
 *
 * ★ 三条边界直接写在界面上，不藏着：
 *   1. 标签只属于**你自己**（别人看不见你的，你也看不见别人的）；
 *   2. 只能挂**你有写权限**的知识点（公共课程库要先挂载出副本）；
 *   3. 公共题库的题挂在来源机构的树上，**你的标签对它无效** ——
 *      所以「按标签出题」只覆盖自己建的题与自己下载的题。
 */
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref, watch } from 'vue'

import * as K from '@/api/knowledge'
import EmptyState from '@/components/ui/EmptyState.vue'

const props = defineProps<{ nodeId: number; nodeName?: string }>()
const emit = defineEmits<{ changed: [tags: K.KnowledgeTag[]] }>()

/** 我的全部标签（带 node_count） */
const all = ref<K.KnowledgeTag[]>([])
/** 当前节点已挂的标签 */
const current = ref<K.KnowledgeTag[]>([])
const loading = ref(false)
const saving = ref(false)

const dlg = ref(false)
const picked = ref<number[]>([])
const newName = ref('')
const newColor = ref<string>(K.TAG_COLORS[0])
const creating = ref(false)

const currentIds = computed(() => current.value.map((t) => t.id))

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

async function loadCurrent(): Promise<void> {
  if (!props.nodeId) return
  loading.value = true
  try {
    current.value = await K.getNodeTags(props.nodeId)
  } catch (e) {
    current.value = []
    ElMessage.error(`标签加载失败：${errMsg(e)}`)
  } finally {
    loading.value = false
  }
}

async function openDialog(): Promise<void> {
  picked.value = [...currentIds.value]
  dlg.value = true
  try {
    all.value = await K.listTags()
  } catch (e) {
    ElMessage.error(`标签列表加载失败：${errMsg(e)}`)
  }
}

async function save(): Promise<void> {
  saving.value = true
  try {
    const tags = await K.setNodeTags(props.nodeId, picked.value)
    current.value = tags
    emit('changed', tags)
    dlg.value = false
    ElMessage.success(
      tags.length ? `已保存 ${tags.length} 个标签` : '已清空这个知识点的标签',
    )
  } catch (e) {
    ElMessage.error(`保存失败：${errMsg(e)}`)
  } finally {
    saving.value = false
  }
}

async function create(): Promise<void> {
  const name = newName.value.trim()
  if (!name) {
    ElMessage.warning('先给标签起个名字')
    return
  }
  creating.value = true
  try {
    const t = await K.createTag({ name, color: newColor.value })
    newName.value = ''
    all.value = [...all.value, t]
    // ★ 新建后**自动勾上**：老师点「新建」的意图就是「给这个知识点加这个标」，
    //   再让他自己勾一次是多一步无意义操作。
    picked.value = [...picked.value, t.id]
    ElMessage.success(`已新建标签「${t.name}」`)
  } catch (e) {
    ElMessage.error(`新建失败：${errMsg(e)}`)
  } finally {
    creating.value = false
  }
}

async function removeTag(t: K.KnowledgeTag): Promise<void> {
  try {
    // ★ 文案必须说清「知识点不受影响」——老师最怕删个标签把考点删了。
    await ElMessageBox.confirm(
      `删除标签「${t.name}」会移除它下面 ${t.node_count ?? 0} 个知识点的这个标记，`
      + '知识点与题目都不受影响。确定删除？',
      '删除标签',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await K.deleteTag(t.id)
    all.value = all.value.filter((x) => x.id !== t.id)
    picked.value = picked.value.filter((x) => x !== t.id)
    current.value = current.value.filter((x) => x.id !== t.id)
    emit('changed', current.value)
    ElMessage.success('已删除标签')
  } catch (e) {
    ElMessage.error(`删除失败：${errMsg(e)}`)
  }
}

function tagStyle(t: K.KnowledgeTag): Record<string, string> {
  return t.color ? { color: t.color, borderColor: t.color } : {}
}

watch(() => props.nodeId, () => {
  dlg.value = false
  void loadCurrent()
}, { immediate: true })
</script>

<template>
  <div class="tp">
    <div class="tp__head">
      <span class="tp__title">个性标签</span>
      <el-button size="small" text type="primary" :disabled="loading" @click="openDialog">
        管理
      </el-button>
    </div>

    <div class="tp__chips">
      <el-tag
        v-for="t in current"
        :key="t.id"
        size="small"
        effect="plain"
        :style="tagStyle(t)"
      >
        {{ t.name }}
      </el-tag>
      <span v-if="!current.length" class="zf-dim">
        还没打标签。标签是你自己的分类，用来按口味组卷。
      </span>
    </div>

    <p class="zf-dim tp__note">
      标签只属于你；公共题库的题挂在来源机构的知识树上，<b>标签对它无效</b>，
      所以按标签出题只覆盖「自己建的题 + 自己下载的题」。
    </p>

    <el-dialog
      v-model="dlg"
      :title="`个性标签${nodeName ? ' · ' + nodeName : ''}`"
      width="440px"
      append-to-body
    >
      <div v-loading="loading">
        <el-checkbox-group v-if="all.length" v-model="picked" class="tp__picks">
          <div v-for="t in all" :key="t.id" class="tp__pick">
            <el-checkbox :value="t.id">
              <span :style="{ color: t.color || undefined }">{{ t.name }}</span>
              <span class="zf-dim tp__count">
                {{ t.node_count ?? 0 }} 个知识点
              </span>
            </el-checkbox>
            <el-button
              text
              size="small"
              type="danger"
              @click="removeTag(t)"
            >
              删除
            </el-button>
          </div>
        </el-checkbox-group>
        <EmptyState v-else text="你还没有标签。在下面新建第一个（例如「重点」「易错」「实训必考」）。" />

        <div class="tp__create">
          <el-input
            v-model="newName"
            size="small"
            maxlength="50"
            placeholder="新标签名"
            style="width: 180px"
            @keyup.enter="create"
          />
          <div class="tp__colors">
            <button
              v-for="c in K.TAG_COLORS"
              :key="c"
              type="button"
              class="tp__color"
              :class="{ 'tp__color--on': newColor === c }"
              :style="{ background: c }"
              :title="c"
              @click="newColor = c"
            />
          </div>
          <el-button size="small" :loading="creating" @click="create">
            新建
          </el-button>
        </div>
      </div>

      <template #footer>
        <el-button size="small" @click="dlg = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="save">
          保存
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.tp { margin-top: 12px; }
.tp__head {
  display: flex; align-items: center; justify-content: space-between;
  margin-bottom: 6px;
}
.tp__title {
  font-size: var(--zf-text-sm); font-weight: 600;
  color: var(--zf-text-primary);
}
.tp__chips { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.tp__note {
  margin: 8px 0 0; font-size: var(--zf-text-xs);
  line-height: 1.6; color: var(--zf-text-tertiary);
}
.tp__picks { display: flex; flex-direction: column; gap: 2px; }
.tp__pick { display: flex; align-items: center; justify-content: space-between; }
.tp__count { margin-left: 6px; font-size: var(--zf-text-xs); }
.tp__create {
  display: flex; align-items: center; gap: 8px;
  margin-top: 14px; padding-top: 12px;
  border-top: 1px dashed var(--zf-border);
}
.tp__colors { display: flex; gap: 4px; }
.tp__color {
  width: 18px; height: 18px; border-radius: 50%;
  border: 2px solid transparent; cursor: pointer; padding: 0;
}
.tp__color--on { border-color: var(--zf-text-primary); }
</style>
