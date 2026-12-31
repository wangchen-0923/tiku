<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { reactive, ref } from 'vue'

import * as Q from '@/api/questionbank'
import type { MyTagStat, QuestionCollection } from '@/api/questionbank'

const props = defineProps<{
  collections: QuestionCollection[]
  myTags: MyTagStat[]
  activeCollectionId: number | null
  activeStarred: boolean
  activeTag: string
}>()

const emit = defineEmits<{
  'select-all': []
  'select-starred': []
  'select-collection': [id: number]
  'select-tag': [tag: string]
  'export-collection': [col: QuestionCollection]
  refresh: []
}>()

const showDialog = ref(false)
const editingId = ref<number | null>(null)
const saving = ref(false)

const form = reactive({
  name: '',
  description: '',
  visibility: 'PRIVATE' as Q.CollectionVisibility,
  tagsText: '',
})

function openCreate() {
  editingId.value = null
  form.name = ''
  form.description = ''
  form.visibility = 'PRIVATE'
  form.tagsText = ''
  showDialog.value = true
}

function openEdit(col: QuestionCollection) {
  editingId.value = col.id
  form.name = col.name
  form.description = col.description
  form.visibility = col.visibility
  form.tagsText = col.tags.join(', ')
  showDialog.value = true
}

async function saveCollection() {
  const name = form.name.trim()
  if (!name) {
    ElMessage.warning('请输入题夹名称')
    return
  }
  const tags = form.tagsText
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean)
  saving.value = true
  try {
    if (editingId.value === null) {
      await Q.createCollection({
        name,
        description: form.description.trim(),
        visibility: form.visibility,
        tags,
      })
      ElMessage.success('题夹已创建')
    } else {
      await Q.updateCollection(editingId.value, {
        name,
        description: form.description.trim(),
        visibility: form.visibility,
        tags,
      })
      ElMessage.success('题夹已更新')
    }
    showDialog.value = false
    emit('refresh')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败')
  } finally {
    saving.value = false
  }
}

async function removeCollection(col: QuestionCollection) {
  try {
    await ElMessageBox.confirm(
      `删除题夹「${col.name}」仅移除分组，不会删除题库里的题目本身。`,
      '删除题夹',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
    await Q.deleteCollection(col.id)
    ElMessage.success('题夹已删除')
    if (props.activeCollectionId === col.id) {
      emit('select-all')
    }
    emit('refresh')
  } catch {
    /* cancel */
  }
}

function visibilityLabel(v: Q.CollectionVisibility): string {
  if (v === 'SCHOOL') return '校内'
  if (v === 'PUBLIC') return '公开'
  return ''
}
</script>

<template>
  <aside class="cs-root">
    <div class="cs-section">
      <div class="cs-head">
        <span>题夹</span>
        <el-button link type="primary" size="small" @click="openCreate">
          + 新建
        </el-button>
      </div>

      <button
        type="button"
        class="cs-item"
        :class="{ 'is-active': activeCollectionId === null && !activeStarred && !activeTag }"
        @click="emit('select-all')"
      >
        <span>全部题目</span>
      </button>

      <button
        type="button"
        class="cs-item"
        :class="{ 'is-active': activeStarred }"
        @click="emit('select-starred')"
      >
        <span>★ 星标收藏</span>
      </button>

      <div class="cs-list">
        <div
          v-for="col in collections"
          :key="col.id"
          class="cs-item-row"
          :class="{ 'is-active': activeCollectionId === col.id }"
        >
          <button
            type="button"
            class="cs-item-main"
            @click="emit('select-collection', col.id)"
          >
            <span class="cs-name">{{ col.name }}</span>
            <span v-if="visibilityLabel(col.visibility)" class="cs-vis">
              {{ visibilityLabel(col.visibility) }}
            </span>
            <span class="cs-count">{{ col.question_count }}</span>
          </button>
          <el-dropdown trigger="click" size="small">
            <button type="button" class="cs-more" @click.stop>···</button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item @click="emit('export-collection', col)">
                  导出 Word
                </el-dropdown-item>
                <el-dropdown-item @click="openEdit(col)">
                  编辑 / 共享设置
                </el-dropdown-item>
                <el-dropdown-item divided @click="removeCollection(col)">
                  删除题夹
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>
    </div>

    <div v-if="myTags.length" class="cs-section">
      <div class="cs-head">
        <span>常用标签</span>
        <el-button
          v-if="activeTag"
          link
          size="small"
          @click="emit('select-tag', '')"
        >
          清除
        </el-button>
      </div>
      <div class="cs-tags">
        <button
          v-for="t in myTags"
          :key="t.tag"
          type="button"
          class="cs-tag"
          :class="{ 'is-active': activeTag === t.tag }"
          @click="emit('select-tag', activeTag === t.tag ? '' : t.tag)"
        >
          <span>{{ t.tag }}</span>
          <span class="cs-tag-num">{{ t.count }}</span>
        </button>
      </div>
    </div>

    <el-dialog
      v-model="showDialog"
      :title="editingId === null ? '新建题夹' : '编辑题夹'"
      width="440px"
    >
      <div class="cs-form">
        <div class="cs-field">
          <label>名称</label>
          <el-input v-model="form.name" placeholder="例如：期中重难点汇编" />
        </div>
        <div class="cs-field">
          <label>共享范围</label>
          <el-radio-group v-model="form.visibility">
            <el-radio value="PRIVATE">仅自己</el-radio>
            <el-radio value="SCHOOL">本校教研组直接共享</el-radio>
            <el-radio value="PUBLIC">全平台公开</el-radio>
          </el-radio-group>
        </div>
        <div class="cs-field">
          <label>标签（逗号分隔）</label>
          <el-input v-model="form.tagsText" placeholder="例如：期末, 极限与配合" />
        </div>
        <div class="cs-field">
          <label>说明（选填）</label>
          <el-input v-model="form.description" type="textarea" :rows="2" />
        </div>
      </div>
      <template #footer>
        <el-button @click="showDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveCollection">
          保存
        </el-button>
      </template>
    </el-dialog>
  </aside>
</template>

<style scoped>
.cs-root {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}
.cs-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cs-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: var(--zf-text-xs);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
  padding: 0 var(--zf-space-1);
}
.cs-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.cs-item,
.cs-item-row {
  display: flex;
  align-items: center;
  border-radius: var(--zf-radius-md);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  transition: background-color var(--zf-duration-fast) var(--zf-ease-fast);
}
.cs-item {
  width: 100%;
  border: none;
  background: transparent;
  padding: 7px 8px;
  text-align: left;
  cursor: pointer;
}
.cs-item:hover,
.cs-item-row:hover {
  background: var(--zf-bg-hover);
}
.cs-item.is-active,
.cs-item-row.is-active {
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
  font-weight: var(--zf-weight-semibold);
}
.cs-item-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  border: none;
  background: transparent;
  padding: 7px 8px;
  cursor: pointer;
  color: inherit;
  font-weight: inherit;
  text-align: left;
}
.cs-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cs-vis {
  font-size: var(--zf-text-xs);
  padding: 1px 5px;
  border-radius: var(--zf-radius-sm);
  background: var(--zf-brand-subtle);
  color: var(--zf-brand-deep);
}
.cs-count {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
.cs-more {
  border: none;
  background: transparent;
  padding: var(--zf-space-1) var(--zf-space-2);
  cursor: pointer;
  color: var(--zf-text-tertiary);
}
.cs-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cs-tag {
  display: inline-flex;
  align-items: center;
  gap: var(--zf-space-1);
  padding: 3px 8px;
  border-radius: var(--zf-radius-pill);
  border: 1px solid var(--zf-border);
  background: var(--zf-bg-surface);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  cursor: pointer;
}
.cs-tag.is-active {
  border-color: var(--zf-brand);
  background: var(--zf-brand-subtle);
  color: var(--zf-brand);
}
.cs-tag-num {
  color: var(--zf-text-tertiary);
  font-size: var(--zf-text-xs);
}
.cs-form {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}
.cs-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cs-field label {
  font-size: var(--zf-text-sm);
  font-weight: var(--zf-weight-semibold);
  color: var(--zf-text-secondary);
}
</style>
