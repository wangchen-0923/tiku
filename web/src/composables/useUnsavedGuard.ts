/**
 * 页面级未保存保护。
 *
 * 同时覆盖两条出口：站内路由离开与浏览器刷新/关闭。
 * 抽屉/弹窗的关闭仍由组件自己的 before-close 调用 confirmDiscard()。
 */
import { ElMessageBox } from 'element-plus'
import { onBeforeUnmount, onMounted, type Ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'

export function useUnsavedGuard(dirty: Ref<boolean>): {
  confirmDiscard: (message?: string) => Promise<boolean>
} {
  async function confirmDiscard(
    message = '有未保存的改动，离开后会丢失。确定离开？',
  ): Promise<boolean> {
    if (!dirty.value) return true
    try {
      await ElMessageBox.confirm(message, '未保存的改动', {
        confirmButtonText: '放弃并离开',
        cancelButtonText: '继续编辑',
        type: 'warning',
      })
      return true
    } catch {
      return false
    }
  }

  onBeforeRouteLeave(async () => (await confirmDiscard()))

  function beforeUnload(e: BeforeUnloadEvent): void {
    if (!dirty.value) return
    e.preventDefault()
    e.returnValue = ''
  }

  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))

  return { confirmDiscard }
}
