// 本地开发凭据读取器（脚本专用，不含任何口令字面量）。
//
// 优先级：环境变量 → scripts/.devcreds.local（.gitignore 已忽略）→ 空串。
// 截图脚本一律 `require('./devcreds')`，禁止再把口令写进源码；
// 仓库卫生判据 verify_repo_hygiene.py 的 H3 会扫描已知口令字面量。
const fs = require('node:fs');
const path = require('node:path');

function readLocal() {
  const file = path.join(__dirname, '.devcreds.local');
  if (!fs.existsSync(file)) return {};
  const out = {};
  for (const line of fs.readFileSync(file, 'utf8').split(/\r?\n/)) {
    const m = line.match(/^([A-Z0-9_]+)=(.*)$/);
    if (m) out[m[1]] = m[2].trim();
  }
  return out;
}

const local = readLocal();

module.exports = {
  adminUser: process.env.ZF_DEV_ADMIN_USERNAME
    || local.ZF_DEV_ADMIN_USERNAME || 'admin',
  adminPass: process.env.ZF_DEV_ADMIN_PASSWORD
    || local.ZF_DEV_ADMIN_PASSWORD || process.env.PASS || '',
  sysadminUser: process.env.ZF_DEV_SYSADMIN_USERNAME
    || local.ZF_DEV_SYSADMIN_USERNAME || 'sysadmin',
  sysadminPass: process.env.ZF_DEV_SYSADMIN_PASSWORD
    || local.ZF_DEV_SYSADMIN_PASSWORD || '',
};
