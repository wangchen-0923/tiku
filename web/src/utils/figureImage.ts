/**
 * 图片字节 → `blob:` 链接（图库、族编辑器、题目抽屉共用）。
 *
 * ★★ 为什么不能直接 `<img src="/api/v1/media/assets/12/content/">`：
 *   那个端点要 `Authorization` 头（还要按机构过滤），`<img>` 发不出自定义头。
 *   浏览器只会拿回 401，页面表现是「图片全部裂开」，而后端日志里一堆 401 —
 *   看起来像后端权限坏了，其实是前端用法错了。
 *
 * ★★ 为什么要在这里做缓存与并发闸，而不是每个组件各自 `fetch`：
 *
 *   1. **缓存**：一屏 30 张图，翻页回来、抽屉开合、列表重排都会重新
 *      渲染。没有缓存就是同一张图被下载十几次 —— 图库的图是老师手机拍的
 *      原图（几 MB 一张），这个浪费是实打实的。
 *   2. **并发闸**：30 个 `fetch` 同时打出去，后端与浏览器连接池都会抖，
 *      而且**先回来的不是先看到的**（下面的代码按 id 落位，但没有闸门时
 *      首屏要等最慢的一张）。限到 4 路，前面的先出来。
 *
 * ★ 失败**不缓存**：网络抖一下就把「这张图坏了」记一辈子，是最难解释的
 *   一类 bug。失败只清理在途记录，允许重试。
 */

import { fetchBlob } from '@/api/http'

/** 同时最多几路图片请求。★ 别调大：图库首屏是「够用就好」，不是下载器。 */
const MAX_CONCURRENT = 4

/**
 * 图片的取法：**数字**代表「本校某张 asset」，**字符串**代表一个
 * 已经由后端定好的出图路径。
 *
 * ★★ 为什么要允许字符串（这不是为了图省事）：
 *
 *   `assetId` **只在机构内唯一**。A 校自己的 12 号图和平台公共题的
 *   12 号图是两个完全不同的文件，而它们**可能同时出现在同一屏**
 *   —— 公共题详情里既有平台图，切回本校题又是本校图。
 *
 *   所以后端在 `figures[].content_url` 里直接给出该走哪个端点：
 *     本校图   → `/api/v1/media/assets/12/content/`
 *     公共题图 → `/api/v1/media/public-figures/12/content/`
 *   两个 URL 就是两个缓存键，天然不串。前端**不要**自己拼。
 */
export type FigureSource = number | string

/** 本机构出图端点（与 `api/paper.ts#getAssetBlob` 同一个） */
const ORG_ENDPOINT = /^\/api\/v1\/media\/assets\/(\d+)\/content\/$/

/**
 * `FigureSource` → `{ key, url }`。
 *
 * ★ 本机构端点会被**归一化回 `#id`**，和图库传数字的那条路合并：
 *   同一张图不该因为「一个传数字、一个传 URL」就下载两遍。
 *   公共端点不归一化（`#id` 会撞车），它保持完整 URL 当键。
 */
function normalize(source: FigureSource): { key: string; url: string } {
  if (typeof source === 'number') {
    return { key: `#${source}`, url: `/api/v1/media/assets/${source}/content/` }
  }
  const m = ORG_ENDPOINT.exec(source)
  if (m) return { key: `#${m[1]}`, url: source }
  return { key: source, url: source }
}

/** 缓存键 → `blob:` 链接 */
const urls = new Map<string, string>()
/** 缓存键 → 在途请求（同一个键并发请求只发一次） */
const inflight = new Map<string, Promise<string>>()
/** 缓存键 → 上次失败原因（只用于展示，不阻止重试） */
const failures = new Map<string, string>()

let active = 0
const waiting: (() => void)[] = []

function acquire(): Promise<void> {
  if (active < MAX_CONCURRENT) {
    active += 1
    return Promise.resolve()
  }
  // ★ 排队而不是丢弃：丢掉的请求会让「滚到第 20 张」永远空着。
  return new Promise<void>((resolve) => waiting.push(resolve))
}

function release(): void {
  const next = waiting.shift()
  if (next) {
    // 名额直接转交，`active` 不变
    next()
    return
  }
  active -= 1
}

/**
 * 取图片的 `blob:` 链接（带缓存）。
 *
 * ★ 调用方**不要** `URL.revokeObjectURL()`：链接是共享的，revoke 会让
 *   同一张图在别处的 `<img>` 一起变空。统一在 `releaseFigureImages()`
 *   里回收（登出、换机构时）。
 */
export async function loadFigureImage(source: FigureSource): Promise<string> {
  const { key, url } = normalize(source)
  const hit = urls.get(key)
  if (hit) return hit

  const pending = inflight.get(key)
  if (pending) return pending

  const task = (async () => {
    await acquire()
    try {
      const blob = await fetchBlob(url)
      const objectUrl = URL.createObjectURL(blob)
      urls.set(key, objectUrl)
      failures.delete(key)
      return objectUrl
    } catch (e) {
      const msg = e instanceof Error ? e.message : '图片加载失败'
      failures.set(key, msg)
      throw e
    } finally {
      release()
      inflight.delete(key)
    }
  })()

  inflight.set(key, task)
  return task
}

/** 上一次失败原因（没有则为空串）。 */
export function figureImageError(source: FigureSource): string {
  return failures.get(normalize(source).key) ?? ''
}

/** 丢掉某张图的缓存，让它下次重新下载（图片被替换后调用）。 */
export function invalidateFigureImage(source: FigureSource): void {
  const key = normalize(source).key
  const url = urls.get(key)
  if (url) URL.revokeObjectURL(url)
  urls.delete(key)
  failures.delete(key)
}

/**
 * 回收**全部** blob 链接。
 *
 * ★ 必须在登出时调用：缓存里既有「机构内 id」键也有「完整路径」键，
 *   而 `assetId` 只在机构内唯一 —— 甲校的 12 号图与乙校的 12 号图
 *   毫无关系。同一个浏览器换账号登录后不清缓存，会看到上一个机构
 *   留在内存里的图。
 */
export function releaseFigureImages(): void {
  for (const url of urls.values()) URL.revokeObjectURL(url)
  urls.clear()
  failures.clear()
  // 在途请求照常结束（它们的 `urls.set` 落在清空之后，最多多留一张，
  // 下次登录不会命中 —— 因为 `urls` 里没有它）。不 abort 是刻意的：
  // abort 会让调用方的 catch 收到一个没必要报的错。
}
