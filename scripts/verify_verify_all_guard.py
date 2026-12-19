"""run_verify_all 自身的安全门：隔离默认、关键台账水位线、掉行必须非零退出。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import run_verify_all as r  # noqa: E402


ok = fail = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global ok, fail
    if condition:
        ok += 1
        print(f"  PASS {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {detail}")


env = r._env()
check("全量子进程默认隔离机构", env.get("ZF_VERIFY_ISOLATED_ORG") == "1", str(env.get("ZF_VERIFY_ISOLATED_ORG")))
names = {name for name, _app, _label in r.WATERLINE_MODELS}
for required in ("AICallLog", "KnowledgeEntryNode", "KnowledgeEntrySourceSpan"):
    check(f"水位线包含 {required}", required in names)
base = {name: 10 for name in names}
drop = dict(base, AICallLog=9)
dropped = r.diff_waterline(base, drop)
check("AI 台账少一行会报掉行", any(name == "AICallLog" for _l, name, _b, _a in dropped), repr(dropped))
check("行数不变不报", r.diff_waterline(base, dict(base)) == [])
src = (ROOT / "scripts" / "run_verify_all.py").read_text(encoding="utf-8")
check("水位线掉行会阻断整体成功退出", "return 0 if not bad and not dropped else 1" in src)

orchestrator = (ROOT / "scripts" / "verify_ai_orchestrator.py").read_text(encoding="utf-8")
check("orchestrator PG 默认不走真实机构", '_ENGINE != "sqlite" or os.environ.get("ZF_VERIFY_ISOLATED_ORG") == "1"' in orchestrator)
check("orchestrator cleanup 只允许临时机构", "拒绝清理非测试机构" in orchestrator)
parse_src = (ROOT / "scripts" / "verify_knowledge_import_parse.py").read_text(encoding="utf-8")
check("parse 残留清理不能按 task 全选真实 AI 台账", "AICallLog._base_manager.filter(task=TASK))" not in parse_src)
check("parse 残留清理按自己的 batch_ref 前缀认领", "request_payload__batch_ref__startswith=MARKER" in parse_src)

print(f"PASS {ok} / FAIL {fail}")
sys.exit(0 if fail == 0 else 1)
