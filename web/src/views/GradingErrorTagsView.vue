<script setup lang="ts">
/**
 * 错因核实（`/grading/:id/error-tags`）。
 */
import { computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'

import ErrorTagVerifyPanel from '@/components/grading/ErrorTagVerifyPanel.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import { useAssignmentStore } from '@/stores/assignment'

const route = useRoute()
const store = useAssignmentStore()

const id = computed(() => Number(route.params.id))

async function load(): Promise<void> {
  if (!id.value) return
  await store.load(id.value)
}

onMounted(load)
watch(id, load)
</script>

<template>
  <div class="zf-stack">
    <PageHeader>
      <template #title>
        错因核实<template v-if="store.detail"> · {{ store.detail.title }}</template>
      </template>
      <template #desc>
        <template v-if="store.detail">
          {{ store.detail.classroom_name }} · {{ store.detail.paper_title }}
        </template>
      </template>
    </PageHeader>

    <ErrorTagVerifyPanel :assignment-id="id" />
  </div>
</template>
