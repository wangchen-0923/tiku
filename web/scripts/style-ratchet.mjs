import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, '..');
const SRC_ROOT = path.join(WEB_ROOT, 'src');
const BASELINE_FILE = path.join(WEB_ROOT, 'style-baseline.json');

/**
 * 显式白名单：
 * - tokens.css：设计令牌唯一事实源，本身必须定义字面 hex/px
 * - element-theme.css：Element Plus 主题变量桥接层，含色阶过渡值与组件覆写
 * - reset.css：浏览器默认样式重置
 */
const EXEMPT_FILES = new Set([
  'src/styles/tokens.css',
  'src/styles/element-theme.css',
  'src/styles/reset.css',
]);

/**
 * fontSizePx 单项白名单：
 * - SheetPreview.vue：A4 答题卡按比例微缩预览，5~9px 为真实纸面微缩字号，不可改为 12px
 */
const EXEMPT_FONT_SIZE_FILES = new Set([
  'src/components/SheetPreview.vue',
]);

const METRIC_CLASS_RE = /^(metric|stat|kpi|statgrid|ir-stat|ac-metric|gc-metrics|gc-card)(__|[-]|$)/;

function walk(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(full));
    else if (entry.name.endsWith('.vue') || entry.name.endsWith('.css')) out.push(full);
  }
  return out;
}

function stripHtmlComments(s) {
  return s.replace(/<!--[\s\S]*?-->/g, '');
}

function stripCssComments(s) {
  return s.replace(/\/\*[\s\S]*?\*\//g, '');
}

function extractSections(content, isCss) {
  if (isCss) {
    return { template: '', style: stripCssComments(content) };
  }
  const tMatches = [...content.matchAll(/<template(?:\s[^>]*)?>([\s\S]*)<\/template>/gi)];
  const template = tMatches.length ? stripHtmlComments(tMatches.map((m) => m[1]).join('\n')) : '';
  const sMatches = [...content.matchAll(/<style(?:\s[^>]*)?>([\s\S]*?)<\/style>/gi)];
  const style = sMatches.length ? stripCssComments(sMatches.map((m) => m[1]).join('\n')) : '';
  return { template, style };
}

function countMetricsInFile(relPath, content) {
  const isCss = relPath.endsWith('.css');
  const { template, style } = extractSections(content, isCss);

  // 1. 字面 hex 色值（排除 url(...) 内部，避免 data:image/svg+xml 等误报）
  const styleNoUrls = style.replace(/url\([^)]*\)/gi, '');
  const hexColors = (styleNoUrls.match(/#[0-9a-fA-F]{3,8}\b/g) || []).length;

  // 2. 字面 font-size: Npx
  const fontSizePx = EXEMPT_FONT_SIZE_FILES.has(relPath)
    ? 0
    : (style.match(/font-size\s*:\s*[\d.]+px\b/gi) || []).length;

  // 3. 字面 border-radius: Npx
  const borderRadiusPx = (style.match(/border-radius\s*:\s*[\d.]+px\b/gi) || []).length;

  // 4. 静态行内 style="..."（严格要求空白或标签名后紧跟 style="，排除 :style=" / v-bind:style="）
  const inlineStyles = (template.match(/(?<=[\s<])style\s*=\s*"[^"]*"/g) || []).length;

  // 5. :deep( 穿透数量
  const deepSelectors = (style.match(/:deep\(/g) || []).length;

  // 6. 自定义 metric 类名（仅扫静态 class="..." 属性内 token）
  let customMetricClasses = 0;
  for (const m of template.matchAll(/(?<=[\s<])class\s*=\s*"([^"]*)"/g)) {
    const tokens = m[1].trim().split(/\s+/).filter(Boolean);
    for (const tk of tokens) {
      if (METRIC_CLASS_RE.test(tk)) customMetricClasses += 1;
    }
  }

  return {
    hexColors,
    fontSizePx,
    borderRadiusPx,
    inlineStyles,
    deepSelectors,
    customMetricClasses,
  };
}

function collect() {
  const files = walk(SRC_ROOT).sort();
  const counts = {
    hexColors: 0,
    fontSizePx: 0,
    borderRadiusPx: 0,
    inlineStyles: 0,
    deepSelectors: 0,
    customMetricClasses: 0,
  };
  const byMetric = {
    hexColors: [],
    fontSizePx: [],
    borderRadiusPx: [],
    inlineStyles: [],
    deepSelectors: [],
    customMetricClasses: [],
  };

  for (const absPath of files) {
    const relPath = path.relative(WEB_ROOT, absPath).replace(/\\/g, '/');
    if (EXEMPT_FILES.has(relPath)) continue;
    const raw = fs.readFileSync(absPath, 'utf8');
    const c = countMetricsInFile(relPath, raw);
    for (const k of Object.keys(counts)) {
      counts[k] += c[k];
      if (c[k] > 0) byMetric[k].push({ file: relPath, count: c[k] });
    }
  }

  for (const k of Object.keys(byMetric)) {
    byMetric[k].sort((a, b) => b.count - a.count || a.file.localeCompare(b.file));
  }
  return { counts, byMetric };
}

const args = process.argv.slice(2);
const doUpdate = args.includes('--update');
const { counts, byMetric } = collect();

if (doUpdate) {
  const payload = {
    updatedAt: new Date().toISOString(),
    exemptFiles: [...EXEMPT_FILES],
    exemptFontSizeFiles: [...EXEMPT_FONT_SIZE_FILES],
    counts,
  };
  fs.writeFileSync(BASELINE_FILE, JSON.stringify(payload, null, 2) + '\n', 'utf8');
  console.log('[OK] 已更新样式棘轮基线:', BASELINE_FILE);
  console.table(counts);
  process.exit(0);
}

if (!fs.existsSync(BASELINE_FILE)) {
  console.error(`[FAIL] 缺少样式基线文件: ${BASELINE_FILE}，请先运行 pnpm lint:style:update`);
  process.exit(1);
}

const baselineRaw = JSON.parse(fs.readFileSync(BASELINE_FILE, 'utf8'));
if (!baselineRaw || typeof baselineRaw.counts !== 'object') {
  console.error(`[FAIL] 基线文件格式非法: ${BASELINE_FILE}`);
  process.exit(1);
}

let failed = false;
let improved = false;
console.log('=== 样式规范棘轮检查 (style-ratchet) ===');
for (const k of Object.keys(counts)) {
  const base = baselineRaw.counts[k];
  if (typeof base !== 'number') {
    console.error(`[FAIL] 基线缺失字段: ${k}`);
    process.exit(1);
  }
  const cur = counts[k];
  const diff = cur - base;
  const tag = diff > 0 ? '[FAIL]' : diff < 0 ? '[DOWN]' : '[OK]  ';
  console.log(`  ${tag} ${k.padEnd(22)} current=${String(cur).padStart(5)}  baseline=${String(base).padStart(5)}  (${diff >= 0 ? '+' : ''}${diff})`);
  if (diff > 0) {
    failed = true;
    console.error(`    ↳ ${k} 超标！违规最多的前 10 个文件：`);
    for (const item of byMetric[k].slice(0, 10)) {
      console.error(`      - ${item.file}: ${item.count}`);
    }
  } else if (diff < 0) {
    improved = true;
  }
}

if (failed) {
  console.error('\n[FAIL] 样式违规数高于基线，请改用 var(--zf-*) 令牌或具名类。');
  process.exit(1);
}
if (improved) {
  console.log('\n[TIP] 部分指标已低于基线，可运行 `pnpm lint:style:update` 收紧基线。');
}
console.log('[OK] 所有样式指标均未超过基线。');
process.exit(0);
