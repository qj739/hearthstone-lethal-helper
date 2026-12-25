#!/usr/bin/env python3
"""离线对账：回放历史 Power.log，对我方每个动作比对「模拟预测」与「日志实际结果」。

用法：
    python tools/recon_replay.py <Power.log 或目录> [...] [--out 输出目录]

目录会递归查找 Power.log 与 split_games 下的 *.log。报告写到输出目录
（默认 lethal_misses/recon_offline/<时间>/），最后按「卡牌 + 不一致字段」汇总出现次数。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hdt_python.lethal_miss_audit import miss_reports_dir  # noqa: E402
from hdt_python.power_parser import GameState, PowerLogParser  # noqa: E402
from hdt_python.reconcile import ActionReconciler  # noqa: E402
import hdt_python.spell_board  # noqa: E402,F401
from hdt_python.arena_season_bulk import register_arena_season_gap  # noqa: E402

# 与实时追踪（hdt_tracker）一致：先登记批量接入的卡牌，否则离线回放把它们都当成「未建模」跳过
with contextlib.redirect_stdout(io.StringIO()):
    register_arena_season_gap()


def collect_logs(paths):
    out = []
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out.extend(sorted(p.rglob("Power.log")))
            out.extend(sorted(p.rglob("split_games/**/*.log")))
    seen, uniq = set(), []
    for p in out:
        if p.resolve() not in seen:
            seen.add(p.resolve())
            uniq.append(p)
    return uniq


def replay_file(path: Path, out_dir: Path, *, quiet: bool = True) -> ActionReconciler:
    gs = GameState()
    parser = PowerLogParser(str(path), gs)
    rec = ActionReconciler(gs, report_dir=out_dir)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink) if quiet else contextlib.nullcontext():
        for raw in lines:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            try:
                parser.process_line(line)
            except Exception:
                continue
            rec.on_line(raw)
    rec.flush()  # 最后一个动作可能还在等死亡结算
    rec.flush_stats()
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("paths", nargs="+", help="Power.log 文件或包含日志的目录")
    ap.add_argument("--out", default="", help="报告输出目录")
    ap.add_argument("--verbose", action="store_true", help="显示解析器输出")
    args = ap.parse_args()

    logs = collect_logs(args.paths)
    if not logs:
        print("未找到日志文件")
        return 1
    out_dir = Path(args.out) if args.out else (
        miss_reports_dir() / "recon_offline" / datetime.now().strftime("%Y%m%d_%H%M%S")
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    total = Counter()
    for i, path in enumerate(logs, 1):
        rec = replay_file(path, out_dir, quiet=not args.verbose)
        total.update(rec.stats)
        print(f"[{i}/{len(logs)}] {path.name}: {rec.summary()}")

    print("\n== 汇总 ==")
    print(f"我方动作 {total['actions']}，已对账 {total['checked']}"
          f"（一致 {total['matched']}，不一致 {total['mismatched']}，"
          f"对手牌触发 {total['mismatched_opponent_trigger']}）")
    skips = {k[5:]: v for k, v in total.items() if k.startswith("skip:")}
    print(f"跳过: {skips}")

    idx_path = out_dir / "recon_index.json"
    if idx_path.is_file():
        index = json.loads(idx_path.read_text(encoding="utf-8"))
        rows = sorted(index.items(), key=lambda kv: -kv[1]["count"])
        own = [(sig, r) for sig, r in rows if "|对手:" not in sig]
        opp = [(sig, r) for sig, r in rows if "|对手:" in sig]

        def show(title, items):
            print(f"\n== {title}（按出现次数）==")
            for sig, r in items[:30]:
                extra = f"  对手牌: {sig.split('|对手:', 1)[1]}" if "|对手:" in sig else ""
                print(f"  {r['count']:4d}次  {r['kind']:6s} {r['card_id']:14s} {r['card_name']}"
                      f"  字段: {', '.join(r['fields'])}{extra}  例: {r['last_report']}")

        show("不一致：我方动作", own)
        if opp:
            show("不一致：对手牌触发（不计入我方卡牌）", opp)
    print(f"\n报告目录: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
