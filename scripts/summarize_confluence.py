#!/usr/bin/env python3
"""打印 r005 合流报告的人类可读摘要（供 run-r005-confluence.sh 调用）。"""
import json
import sys
from pathlib import Path


def main(report_path):
    report = json.loads(Path(report_path).read_text(encoding='utf-8'))
    proof = report['no_overwrite_proof']
    history = report['history_open']
    print('共同来源:', report['common_source']['capture_id'][:16], '…')
    print('碰面比对:', report['difference']['finding'])
    for station in report['stations']:
        selection = station['draft']['selection']
        handoff = station['handoff']
        print(f"  - {station['station_id']}: 原第 {station['draft']['revision']} 稿 "
              f"offset={selection['offset']} overlap={selection['overlap']} "
              f"zip={handoff['id'][:12]} bytes={handoff['bytes']}")
    stages = [(stage['run_id'], stage['imported_drafts'], stage['skipped_drafts'])
              for stage in report['stages']]
    print('防覆盖:', 'PASS' if proof['preserved'] else 'FAIL', '| 阶段(运行, 导入稿, 跳过稿):', stages)
    print('独立核验环带数:', len(report['verify']))
    print('历史入口打开:', 'PASS' if history['passed'] else 'FAIL', history)
    return 0 if proof['preserved'] and history['passed'] else 1


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print('用法: summarize_confluence.py <confluence-report.json>', file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
