#!/usr/bin/env python3
"""环映台相位行为验证的一键入口（可自动重跑）。

用法：

    python3 tests/run_phase_checks.py                 # 跑完整矩阵 + 变异自检，打印台账
    python3 tests/run_phase_checks.py --json report.json
    python3 tests/run_phase_checks.py --turns 15       # 覆盖所有用例的圈数
    python3 -m unittest discover -s tests -v           # 或用标准 unittest 收集

退出码 0 表示真实链路与独立预言机逐边界/逐格/逐样本一致，且两类漂移变异
都被验证器定位；否则退出码为 1，报告中给出第一条失配边界。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
for _path in (str(_ROOT), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import phase_suite as ps  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='环映台声画相位行为验证')
    parser.add_argument('--turns', type=int, default=None,
                        help='覆盖矩阵中所有用例的排练圈数（默认使用各用例固定圈数）')
    parser.add_argument('--json', dest='json_path', type=Path, default=None,
                        help='把结构化报告写入该 JSON 路径')
    parser.add_argument('--workdir', type=Path, default=None,
                        help='保留全部中间工件的目录（默认使用临时目录并在报告中给出路径）')
    args = parser.parse_args(argv)

    report = ps.run_all(args.workdir, turns_override=args.turns)
    print(ps.format_report(report))
    if args.json_path is not None:
        args.json_path.parent.mkdir(parents=True, exist_ok=True)
        args.json_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
            encoding='utf-8')
        print(f'\n结构化 JSON 报告：{args.json_path}')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
