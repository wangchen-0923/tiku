import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const TOKENS_FILE = path.resolve(__dirname, '../src/styles/tokens.css');

if (!fs.existsSync(TOKENS_FILE)) {
  console.error(`[FAIL] 找不到令牌文件: ${TOKENS_FILE}`);
  process.exit(1);
}

const raw = fs.readFileSync(TOKENS_FILE, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const tokens = new Map();
for (const m of raw.matchAll(/(--zf-[a-z0-9-]+)\s*:\s*([^;]+);/gi)) {
  tokens.set(m[1], m[2].trim());
}

function requireHex(name) {
  if (!tokens.has(name)) {
    throw new Error(`tokens.css 缺少必须的令牌: ${name}`);
  }
  const val = tokens.get(name);
  if (!/^#[0-9a-fA-F]{6}$/.test(val)) {
    throw new Error(`令牌 ${name} 不是合法的 6 位 hex 色值: "${val}"`);
  }
  return val.toUpperCase();
}

function luminance(hex) {
  const rgb = [1, 3, 5]
    .map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
}

function contrast(fgHex, bgHex) {
  const l1 = luminance(fgHex);
  const l2 = luminance(bgHex);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

const assertions = [
  // 文字 × 4 个常用中性底色 (>= 4.5)
  ['--zf-text-primary', '--zf-bg-surface', 4.5, '正文 on 白底'],
  ['--zf-text-primary', '--zf-bg-page', 4.5, '正文 on 页面底'],
  ['--zf-text-primary', '--zf-bg-subtle', 4.5, '正文 on 表头/侧栏底'],
  ['--zf-text-primary', '--zf-bg-hover', 4.5, '正文 on 悬停底'],

  ['--zf-text-secondary', '--zf-bg-surface', 4.5, '次要文字 on 白底'],
  ['--zf-text-secondary', '--zf-bg-page', 4.5, '次要文字 on 页面底'],
  ['--zf-text-secondary', '--zf-bg-subtle', 4.5, '次要文字 on 表头/侧栏底'],
  ['--zf-text-secondary', '--zf-bg-hover', 4.5, '次要文字 on 悬停底'],

  ['--zf-text-tertiary', '--zf-bg-surface', 4.5, '辅助文字 on 白底'],
  ['--zf-text-tertiary', '--zf-bg-page', 4.5, '辅助文字 on 页面底'],
  ['--zf-text-tertiary', '--zf-bg-subtle', 4.5, '辅助文字 on 表头/侧栏底'],
  ['--zf-text-tertiary', '--zf-bg-hover', 4.5, '辅助文字 on 悬停底'],

  // 语义文字 × 白底 & 自家浅底 (>= 4.5)
  ['--zf-success-text', '--zf-bg-surface', 4.5, '成功文字 on 白底'],
  ['--zf-success-text', '--zf-success-bg', 4.5, '成功文字 on 浅绿底'],
  ['--zf-warning-text', '--zf-bg-surface', 4.5, '警告文字 on 白底'],
  ['--zf-warning-text', '--zf-warning-bg', 4.5, '警告文字 on 浅橙底'],
  ['--zf-danger-text', '--zf-bg-surface', 4.5, '危险文字 on 白底'],
  ['--zf-danger-text', '--zf-danger-bg', 4.5, '危险文字 on 浅红底'],
  ['--zf-brand', '--zf-bg-surface', 4.5, '品牌蓝 on 白底'],
  ['--zf-brand', '--zf-brand-subtle', 4.5, '品牌蓝 on 浅蓝底'],

  // 实心标签：白字 × 实心底色 (>= 4.5)
  ['--zf-text-inverse', '--zf-success-solid', 4.5, '白字 on 成功实心'],
  ['--zf-text-inverse', '--zf-warning-solid', 4.5, '白字 on 警告实心'],
  ['--zf-text-inverse', '--zf-danger-solid', 4.5, '白字 on 危险实心'],
  ['--zf-text-inverse', '--zf-brand', 4.5, '白字 on 品牌蓝实心'],

  // 图表分类色 on 白底 (>= 3.0)
  ['--zf-viz-1', '--zf-bg-surface', 3.0, '图表色1 on 白底'],
  ['--zf-viz-2', '--zf-bg-surface', 3.0, '图表色2 on 白底'],
  ['--zf-viz-3', '--zf-bg-surface', 3.0, '图表色3 on 白底'],
  ['--zf-viz-4', '--zf-bg-surface', 3.0, '图表色4 on 白底'],
  ['--zf-viz-5', '--zf-bg-surface', 3.0, '图表色5 on 白底'],

  // 灰阶层次分离度 (>= 1.5)
  ['--zf-text-primary', '--zf-text-secondary', 1.5, 'primary vs secondary 层次差'],
  ['--zf-text-secondary', '--zf-text-tertiary', 1.5, 'secondary vs tertiary 层次差'],
];

let failed = 0;
console.log('=== 设计令牌 WCAG 对比度检查 (contrast-check) ===');
for (const [fgName, bgName, minRatio, label] of assertions) {
  const fg = requireHex(fgName);
  const bg = requireHex(bgName);
  const ratio = contrast(fg, bg);
  const ok = ratio >= minRatio;
  if (!ok) failed += 1;
  const tag = ok ? '[OK]  ' : '[FAIL]';
  console.log(`  ${tag} ${label.padEnd(28)} ${fg} / ${bg} = ${ratio.toFixed(2)} (门槛 >= ${minRatio.toFixed(1)})`);
}

if (failed > 0) {
  console.error(`\n[FAIL] 共 ${failed} 项对比度不达标！`);
  process.exit(1);
}
console.log(`\n[OK] 全部 ${assertions.length} 项对比度断言通过。`);
process.exit(0);
