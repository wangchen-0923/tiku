<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { reactive, ref, watch } from 'vue'

import * as I from '@/api/ingest'
import type { AISolverConfig, UsableAICredential } from '@/api/ingest'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  saved: [cfg: AISolverConfig]
}>()

const loading = ref(false)
const saving = ref(false)
const credentials = ref<UsableAICredential[]>([])

const form = reactive<AISolverConfig>({
  multi_ai_enabled: false,
  drawing_svg_enabled: true,
  primary: { credential_id: null, model: '' },
  reviewers: [],
})

async function load() {
  loading.value = true
  try {
    const res = await I.getAISolverConfig()
    credentials.value = res.credentials || []
    form.multi_ai_enabled = Boolean(res.config.multi_ai_enabled)
    form.drawing_svg_enabled = Boolean(res.config.drawing_svg_enabled ?? true)
    form.primary = {
      credential_id: res.config.primary?.credential_id ?? null,
      model: res.config.primary?.model || '',
    }
    form.reviewers = (res.config.reviewers || []).map((r) => ({
      credential_id: r.credential_id ?? null,
      model: r.model || '',
    }))
    if (form.multi_ai_enabled && form.reviewers.length === 0) {
      addReviewer()
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '加载 AI 配置失败')
  } finally {
    loading.value = false
  }
}

function addReviewer() {
  if (form.reviewers.length >= 2) return
  const fallbackCred = credentials.value[1]?.id ?? credentials.value[0]?.id ?? null
  form.reviewers.push({ credential_id: fallbackCred, model: '' })
}

function removeReviewer(idx: number) {
  form.reviewers.splice(idx, 1)
}

async function handleSave() {
  saving.value = true
  try {
    const payload: AISolverConfig = {
      multi_ai_enabled: form.multi_ai_enabled,
      drawing_svg_enabled: form.drawing_svg_enabled,
      primary: { ...form.primary },
      reviewers: form.reviewers.map((r) => ({ ...r })),
    }
    const res = await I.saveAISolverConfig(payload)
    ElMessage.success('AI 复核配置已保存')
    emit('saved', res.config)
    emit('update:modelValue', false)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败')
  } finally {
    saving.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) void load()
  },
)
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="AI 答案与复核模型配置"
    width="560px"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <div v-loading="loading" class="asc-body">
      <div class="asc-row">
        <span class="asc-lbl">多 AI 交叉复核</span>
        <el-switch
          v-model="form.multi_ai_enabled"
          active-text="开启交叉复核"
          inactive-text="单 AI 模式"
        />
      </div>

      <div class="asc-row">
        <span class="asc-lbl">作图题生成参考草图</span>
        <el-switch
          v-model="form.drawing_svg_enabled"
          active-text="生成草图"
          inactive-text="仅文字要点"
        />
      </div>

      <div class="asc-block">
        <div class="asc-block-title">主解模型</div>
        <div class="asc-slot">
          <el-select
            v-model="form.primary.credential_id"
            clearable
            placeholder="默认路由（机构自动选择）"
            style="flex: 1"
          >
            <el-option
              v-for="c in credentials"
              :key="c.id"
              :label="c.label"
              :value="c.id"
            />
          </el-select>
          <el-input
            v-model="form.primary.model"
            placeholder="模型名（留空用凭证默认）"
            style="width: 190px"
          />
        </div>
      </div>

      <div v-if="form.multi_ai_enabled" class="asc-block">
        <div class="asc-block-head">
          <span class="asc-block-title">复核模型（独立作答交叉比对，最多 2 个）</span>
          <el-button
            v-if="form.reviewers.length < 2"
            size="small"
            link
            type="primary"
            @click="addReviewer"
          >
            + 添加复核模型
          </el-button>
        </div>
        <div v-for="(rev, idx) in form.reviewers" :key="idx" class="asc-slot">
          <el-select
            v-model="rev.credential_id"
            clearable
            placeholder="选择 AI 凭证"
            style="flex: 1"
          >
            <el-option
              v-for="c in credentials"
              :key="c.id"
              :label="c.label"
              :value="c.id"
            />
          </el-select>
          <el-input
            v-model="rev.model"
            placeholder="模型名（如 deepseek-chat / qwen-plus）"
            style="width: 190px"
          />
          <el-button
            size="small"
            type="danger"
            link
            @click="removeReviewer(idx)"
          >
            删
          </el-button>
        </div>
      </div>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.asc-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.asc-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 0;
  border-bottom: 1px solid var(--zf-border-subtle);
}
.asc-lbl {
  font-size: 13px;
  font-weight: 500;
  color: var(--zf-text-primary);
}
.asc-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.asc-block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.asc-block-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--zf-text-secondary);
}
.asc-slot {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
