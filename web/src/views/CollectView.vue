<script setup lang="ts">
/**
 * 手机扫码采集页（`/c/:token`）。
 *
 * 老师扫电脑上的二维码 → 打开这一页 → 对着答题卡举稳 → 自动采集 →
 * 自动识别学号 → 挂到指定扫描批次。**全程不需要点快门**。
 *
 * ★★ 这一页是 `bare + public` 路由：手机上没有教师登录态、也不该有。
 *   身份由 URL 里的采集令牌承载，令牌只放请求头（见 `api/collect.ts`）。
 *
 * ★★ 一个必须当场说清楚的硬前提：`getUserMedia` 只在 **secure context**
 *   可用。手机用 `http://192.168.x.x:5173` 打开是拿不到摄像头的——
 *   浏览器会把 `navigator.mediaDevices` 直接置空。这种情况**必须给出
 *   能照做的文案**（判据 6：不能白屏），而不是显示一个黑框。
 */

import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import {
  assignCollectStudent,
  cardHeadline,
  cardIsPending,
  getCollectCard,
  getCollectRoster,
  getCollectSessionInfo,
  uploadCollectCard,
  type CollectCardStatus,
  type CollectRosterItem,
  type CollectSessionInfo,
} from '@/api/collect'
import CameraStage from '@/components/capture/CameraStage.vue'
import {
  canvasToJpeg,
  checkCapture,
  type Quad,
} from '@/utils/cardAnchorDetect'

interface CapturePayload {
  canvas: HTMLCanvasElement
  quad: Quad
  anchorPx: number
  detectWidth: number
}

interface Shot {
  key: number
  cardId: number | null
  status: CollectCardStatus | null
  uploading: boolean
  error: string
}

const route = useRoute()
const token = computed(() => String(route.params.token || ''))

// ── 环境检查（在挂 camera 之前判，避免先白屏再报错）──
//
// ★ `secure` 只看 `window.isSecureContext`，不再手写 localhost 白名单：
//   浏览器对 `http://localhost` / `http://127.0.0.1` 本来就返回 true，
//   自己再加一条白名单**只会多出一种「白名单说行、浏览器说不行」的分歧**，
//   而且让这个分支没法验证（`scripts/verify_collect_insecure.js` 注入
//   完 `isSecureContext=false` 仍然走不到这里）。
const secure = typeof window !== 'undefined' && window.isSecureContext
/** 给「不是安全连接」那条文案用的真实地址（老师能照着改） */
const pageOrigin = typeof window !== 'undefined' ? window.location.origin : ''
const hasCamera = typeof navigator !== 'undefined'
  && !!navigator.mediaDevices?.getUserMedia

const session = ref<CollectSessionInfo | null>(null)
const loading = ref(true)
const fatal = ref('')
const busy = ref(false)
/** 正在往服务器传（几百毫秒），列表里还没有这一行 */
const capturing = ref(false)
const lastIssue = ref('')
const retakes = ref(0)
const shots = ref<Shot[]>([])
const stageRef = ref<InstanceType<typeof CameraStage> | null>(null)
let shotSeq = 0

const roster = ref<CollectRosterItem[]>([])
const rosterLoaded = ref(false)
const rosterOpen = ref(false)
const rosterTarget = ref<Shot | null>(null)
const rosterKeyword = ref('')

const uploadedCount = computed(() => shots.value.filter((s) => s.cardId).length)
const pendingCount = computed(
  () => shots.value.filter((s) => s.cardId && s.status && cardIsPending(s.status)).length,
)
const needAssignCount = computed(
  () => shots.value.filter((s) => s.status && !s.status.student_id
    && !cardIsPending(s.status) && s.status.status !== 'FAILED').length,
)

const filteredRoster = computed(() => {
  const k = rosterKeyword.value.trim()
  if (!k) return roster.value
  return roster.value.filter(
    (r) => r.name.includes(k) || r.student_no.includes(k),
  )
})

async function loadSession(): Promise<void> {
  loading.value = true
  fatal.value = ''
  try {
    session.value = await getCollectSessionInfo(token.value)
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e)
    fatal.value = /过期|失效|invalid|expired|签名|令牌/i.test(msg)
      ? '这个采集码已经失效（2 小时有效）。请回电脑上重新点「用手机拍」生成新的二维码。'
      : `采集码无效：${msg}`
  } finally {
    loading.value = false
  }
}

void loadSession()

// ── 抓拍 → 质检 → 上传 → 查识别结果 ──

function vibrate(pattern: number | number[]): void {
  try {
    navigator.vibrate?.(pattern)
  } catch { /* 桌面浏览器没有振动，正常现象 */ }
}

async function handleCapture(payload: CapturePayload): Promise<void> {
  if (busy.value) return
  busy.value = true
  lastIssue.value = ''
  try {
    // ① 本地质检：不合格就地拦下，不浪费一次上传
    const issues = checkCapture(payload.canvas, payload.quad, {
      aspect: session.value?.aspect ?? null,
      anchorPx: payload.anchorPx,
      detectWidth: payload.detectWidth,
    })
    if (issues.length) {
      retakes.value += 1
      lastIssue.value = issues[0].message
      vibrate(120)
      return
    }

    // ② 压缩：长边 2000、JPEG 0.85（约 300–600KB）
    const blob = await canvasToJpeg(payload.canvas, 2000, 0.85)
    const file = new File([blob], `card-${Date.now()}.jpg`, {
      type: 'image/jpeg',
    })

    // ③ 上传，弱网重试 2 次
    //
    // ★★ 行**等上传结果回来才插**。第一版是先插一行「正在上传…」，
    //   命中重复图再 splice 掉——结果老师会看到一行闪一下又消失，
    //   「正在上传…」和「这张刚拍过」同时挂在屏幕上（截图 h5_05 抓到过）。
    //   上传本身只要几百毫秒，用统计行里的一句「正在上传…」表达就够了。
    capturing.value = true
    let cardId: number | null = null
    let duplicate = false
    let lastErr = ''
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        const res = await uploadCollectCard(token.value, file)
        cardId = res.card_id
        duplicate = !!res.duplicate
        lastErr = ''
        break
      } catch (e) {
        lastErr = e instanceof Error ? e.message : String(e)
        if (attempt < 2) {
          await new Promise((r) => setTimeout(r, 800 * (attempt + 1)))
        }
      }
    }
    capturing.value = false

    if (!cardId) {
      lastIssue.value = lastErr || '上传失败'
      vibrate([80, 60, 80])
      return
    }
    if (duplicate) {
      // ★ 同一张图不该在列表里堆一行：老师把卡放在桌上盯着屏幕时，
      //   相机会连着拍，几秒钟就刷出 5 行「同一张卡」，看着像拍坏了。
      lastIssue.value = '这张刚拍过（同一张图），已忽略'
      vibrate(60)
      return
    }

    // ★★ 必须 `reactive()` 之后再放进数组。
    //   第一版直接 `unshift` 一个普通对象，后面 `shot.status = st` 改的是
    //   **原始对象**，Vue 的代理收不到通知：请求 200 回来了、数据也赋值了，
    //   卡片行却一直停在「已上传，等待识别…」。
    //   这类 bug 不会报错、不会告警，只能靠真实界面截图抓出来。
    const shot = reactive<Shot>({
      key: ++shotSeq,
      cardId,
      status: null,
      uploading: true,
      error: '',
    })
    shots.value.unshift(shot)
    vibrate(40)
    void pollCard(shot)
  } catch (e) {
    lastIssue.value = e instanceof Error ? e.message : String(e)
  } finally {
    busy.value = false
    // ★ 冷静期 1.2 秒：卡没动的话相机会立刻再拍一次（同一张图），
    //   白传一遍流量、白闪一下提示。老师把卡挪开的时间远大于 1.2 秒。
    window.setTimeout(() => stageRef.value?.resume(), 1200)
  }
}

/**
 * 轮询这一张卡的识别结果。
 *
 * ★ 最多约 60 秒（40 次 × 1.5 秒）。第一版写的是 20 次 × 1.2 秒 = 24 秒，
 *   实测**第一次识别**经常跑不完（识别任务要加载模板、初始化 OCR），
 *   于是老师看到「识别超时」而其实再等十几秒就出结果了——把正常的
 *   等待包装成一次失败，比不显示更糟。
 */
async function pollCard(shot: Shot): Promise<void> {
  if (!shot.cardId) return
  for (let i = 0; i < 40; i += 1) {
    try {
      const st = await getCollectCard(token.value, shot.cardId)
      shot.status = st
      if (!cardIsPending(st)) {
        shot.uploading = false
        // 认出来的学号给一次强振动，老师不用看屏幕也知道拍上了
        vibrate(st.student_id ? [30, 40, 30] : [200])
        return
      }
    } catch {
      // 单次查询失败继续等，不打断拍摄
    }
    await new Promise((r) => setTimeout(r, 1500))
  }
  shot.uploading = false
  shot.error = shot.error
    || '已上传。识别还没出结果——可以接着拍，回电脑上看这张卡的状态'
}

// ── 名册指派 ──

async function openRoster(shot: Shot): Promise<void> {
  rosterTarget.value = shot
  rosterOpen.value = true
  rosterKeyword.value = ''
  if (rosterLoaded.value) return
  try {
    const res = await getCollectRoster(token.value)
    roster.value = res.items
    rosterLoaded.value = true
  } catch (e) {
    lastIssue.value = e instanceof Error ? e.message : String(e)
  }
}

async function pickStudent(item: CollectRosterItem): Promise<void> {
  const shot = rosterTarget.value
  if (!shot?.cardId) return
  try {
    const st = await assignCollectStudent(token.value, shot.cardId, item.student_id)
    shot.status = st
    rosterOpen.value = false
  } catch (e) {
    lastIssue.value = e instanceof Error ? e.message : String(e)
  }
}

onBeforeUnmount(() => {
  roster.value = []
})
</script>

<template>
  <div class="collect">
    <header class="collect__head">
      <div class="collect__title">
        {{ session?.assignment_title || '手机采集' }}
      </div>
      <div class="collect__sub">
        <span v-if="session?.classroom_name">{{ session.classroom_name }}</span>
        <span v-if="session">批次 #{{ session.batch_id }}</span>
        <span>已拍 {{ uploadedCount }} 张</span>
      </div>
    </header>

    <div v-if="loading" class="collect__pad">
      <el-skeleton :rows="4" animated />
    </div>

    <div v-else-if="fatal" class="collect__pad">
      <el-alert type="error" :closable="false" show-icon :title="fatal" />
    </div>

    <!-- ★ 判据 6：http 局域网访问必须给明确文案，不是白屏也不是黑框 -->
    <div v-else-if="!secure" class="collect__pad">
      <el-alert type="warning" :closable="false" show-icon
                title="当前不是安全连接，浏览器不允许网页使用摄像头" />
      <div class="collect__tip">
        <p>手机浏览器只在 <b>https://</b> 页面（或电脑上的 localhost）开放摄像头。
          当前打开的是 <code>{{ pageOrigin }}</code>，手机在这个地址上拿不到摄像头。</p>
        <p>三个办法，任选其一：</p>
        <ol>
          <li>用部署好的正式域名（https）重新扫一次这个码；</li>
          <li>在电脑上开一个 https 隧道（例如 cloudflared），手机走隧道地址；</li>
          <li>先拍照，再用电脑上的「上传扫描件」批量导入。</li>
        </ol>
      </div>
    </div>

    <div v-else-if="!hasCamera" class="collect__pad">
      <el-alert type="error" :closable="false" show-icon
                title="这个浏览器不支持调用摄像头，请用微信/系统浏览器或 Chrome、Safari 打开" />
    </div>

    <template v-else>
      <div class="collect__stage">
        <CameraStage
          ref="stageRef"
          :paused="busy"
          :gate-frames="3"
          @capture="handleCapture"
        />
      </div>

      <div v-if="lastIssue" class="collect__pad">
        <el-alert type="warning" :closable="false" show-icon :title="lastIssue" />
        <!-- ★ 只在真的重拍过时显示计数：重复图的提示挂在同一个位置，
             紧跟着一句「已重拍 0 次」会让人以为提示与重拍有关。 -->
        <p v-if="retakes > 0" class="collect__muted">
          已重拍 {{ retakes }} 次。合格的照片会自动上传，不用点任何按钮。
        </p>
      </div>

      <div class="collect__pad collect__stats">
        <span>已上传 {{ uploadedCount }}</span>
        <span v-if="capturing">正在上传…</span>
        <span v-if="pendingCount">识别中 {{ pendingCount }}</span>
        <span v-if="needAssignCount" class="warn">待指定学生 {{ needAssignCount }}</span>
      </div>

      <ul v-if="shots.length" class="collect__list">
        <li v-for="s in shots" :key="s.key" class="shot">
          <div class="shot__main">
            <template v-if="s.uploading && !s.cardId">正在上传…</template>
            <template v-else-if="s.error">{{ s.error }}</template>
            <template v-else-if="s.status">
              <span class="shot__tone" :class="`t-${cardHeadline(s.status).tone}`">
                {{ cardHeadline(s.status).text }}
              </span>
            </template>
            <template v-else>已上传，等待识别…</template>
          </div>
          <el-button
            v-if="s.status && !s.status.student_id && !cardIsPending(s.status)"
            size="small"
            type="primary"
            plain
            @click="openRoster(s)"
          >
            指定学生
          </el-button>
        </li>
      </ul>

      <p v-if="uploadedCount > 0" class="collect__pad collect__muted">
        拍完直接回电脑上看就行——这边每拍一张，那边批次里就多一张卡。
      </p>
    </template>

    <el-drawer
      v-model="rosterOpen"
      title="这张卡是谁的？"
      direction="btt"
      size="70%"
    >
      <el-input v-model="rosterKeyword" placeholder="搜姓名或学号" clearable
                style="margin-bottom: 12px" />
      <p class="collect__muted" style="margin-bottom: 8px">
        名册里有 {{ filteredRoster.length }} 人。点一下就把这张卡挂到他名下。
      </p>
      <ul class="roster">
        <li v-for="r in filteredRoster" :key="r.student_id">
          <button type="button" class="roster__row" @click="pickStudent(r)">
            <span class="roster__no">{{ r.student_no || '—' }}</span>
            <span class="roster__name">{{ r.name || '（未填姓名）' }}</span>
          </button>
        </li>
      </ul>
    </el-drawer>
  </div>
</template>

<style scoped>
.collect {
  min-height: 100vh;
  background: var(--zf-bg-page, #f5f6f8);
  padding-bottom: 40px;
}

.collect__head {
  padding: 14px 16px 10px;
  background: var(--zf-bg-surface, #fff);
  border-bottom: 1px solid var(--zf-border, #e5e7eb);
}

.collect__title {
  font-size: 16px;
  font-weight: 600;
  color: var(--zf-text-primary, #111827);
}

.collect__sub {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 4px;
  font-size: 12px;
  color: var(--zf-text-tertiary, #6b7280);
}

.collect__pad {
  padding: 12px 16px 0;
}

.collect__stage {
  padding: 12px 12px 0;
}

.collect__stats {
  display: flex;
  gap: 14px;
  font-size: 13px;
  color: var(--zf-text-tertiary, #6b7280);
}

.collect__stats .warn {
  color: #b45309;
  font-weight: 600;
}

.collect__muted {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
  line-height: 1.6;
  margin: 6px 0 0;
}

.collect__tip {
  margin-top: 10px;
  font-size: var(--zf-text-sm);
  line-height: 1.7;
  color: var(--zf-text-primary);
}

.collect__tip code {
  padding: 1px 4px;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-xs);
}

.collect__tip ol {
  margin: 6px 0 0;
  padding-left: 22px;
  /* ★ 全局 reset 把 list-style 去掉了，这里要补回来：
     三条办法没有序号时，读起来像一段话，老师会漏掉后两条。 */
  list-style: decimal;
}

.collect__tip ol li {
  margin: 4px 0;
}

.collect__list {
  list-style: none;
  margin: 10px 0 0;
  padding: 0 16px;
}

.shot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  margin-bottom: 8px;
  background: var(--zf-bg-surface);
  border-radius: var(--zf-radius-md);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
}

.shot__main {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.shot__tone.t-ok { color: var(--zf-success-text); }
.shot__tone.t-warn { color: var(--zf-warning-text); }
.shot__tone.t-bad { color: var(--zf-danger-text); }
.shot__tone.t-muted { color: var(--zf-text-tertiary); }

.shot__muted {
  margin-left: 6px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.roster {
  list-style: none;
  margin: 0;
  padding: 0;
}

.roster__row {
  display: flex;
  gap: 12px;
  width: 100%;
  padding: 12px 4px;
  font-size: var(--zf-text-md);
  text-align: left;
  background: none;
  border: none;
  border-bottom: 1px solid var(--zf-border);
  cursor: pointer;
}

.roster__no {
  width: 96px;
  color: var(--zf-text-tertiary);
  font-variant-numeric: tabular-nums;
}
</style>
