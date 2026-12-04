import argparse
from pathlib import Path
import sys

from .demos import DEMO_LABELS
from .errors import MediaError
from .identity import json_bytes
from .offline import export_demo, open_handoff, rehearse
from .server import serve


def add_confluence_cli(cli):
    confluence = cli.add_parser('confluence', help='两个离线工位的可重跑合流')
    actions = confluence.add_subparsers(dest='confluence_action', required=True)

    scenario = actions.add_parser('scenario', help='用内置素材实际建两套工位目录并完成合流演练')
    scenario.add_argument('--out', type=Path, default=Path('r005-confluence'))
    scenario.add_argument('--kind', choices=sorted(DEMO_LABELS), default='pendulum')

    build = actions.add_parser('build-stations', help='用内置素材搭建两套离线工位目录（各自封存第 1 稿）')
    build.add_argument('--root', type=Path, default=Path('r005-confluence'))
    build.add_argument('--kind', choices=sorted(DEMO_LABELS), default='pendulum')

    merge = actions.add_parser('merge', help='把工位目录幂等合流进会议目录（可重跑，不覆盖原稿）')
    merge.add_argument('--root', type=Path, default=Path('r005-confluence'))
    merge.add_argument('--station', type=Path, action='append', default=[],
                       help='显式指定工位目录；缺省发现 root/stations/*')

    verify = actions.add_parser('verify-all', help='独立核验工作区内全部原环带与合流副本')
    verify.add_argument('--root', type=Path, default=Path('r005-confluence'))

    history = actions.add_parser('history', help='从历史入口（HTTP 历史接口）打开两份原结果')
    history.add_argument('--root', type=Path, default=Path('r005-confluence'))


def main():
    cli = argparse.ArgumentParser(description='本地展陈环播声画接缝工位')
    commands = cli.add_subparsers(dest='action', required=True)
    run = commands.add_parser('serve', help='启动浏览器工作台')
    run.add_argument('--data', type=Path, default=Path('.loopsill-data'))
    run.add_argument('--port', type=int, default=8787)
    demo = commands.add_parser('demo', help='生成可登记的演示素材')
    demo.add_argument('kind', choices=DEMO_LABELS)
    demo.add_argument('output', type=Path)
    verify = commands.add_parser('verify', help='离线核验一圈环带')
    verify.add_argument('bundle', type=Path)
    repeat = commands.add_parser('rehearse', help='物化多圈排练文件')
    repeat.add_argument('bundle', type=Path)
    repeat.add_argument('output', type=Path)
    repeat.add_argument('--turns', required=True, type=int)
    walkthrough = commands.add_parser('walkthrough', help='用合成素材演练一个生产流程')
    from .walkthrough import FLOWS, exercise
    walkthrough.add_argument('workflow', choices=FLOWS)
    add_confluence_cli(commands)
    args = cli.parse_args()
    try:
        if args.action == 'serve':
            if not 0 <= args.port <= 65535:
                raise MediaError('端口须在 0 到 65535 之间')
            serve(args.data, args.port)
            return 0
        if args.action == 'demo':
            report = export_demo(args.output, args.kind)
        elif args.action == 'verify':
            report, _, _ = open_handoff(args.bundle)
        elif args.action == 'rehearse':
            report = rehearse(args.bundle, args.output, args.turns)
        elif args.action == 'walkthrough':
            report = exercise(args.workflow)
        elif args.action == 'confluence':
            from .confluence import (build_two_stations, merge_workspaces,
                                     open_history_report, run_scenario, verify_workspace)
            if args.confluence_action == 'scenario':
                report = run_scenario(args.out, args.kind)
            elif args.confluence_action == 'build-stations':
                report = build_two_stations(args.root, args.kind)
            elif args.confluence_action == 'merge':
                stations = [path.resolve() for path in args.station] or None
                report = merge_workspaces(args.root, stations)
            elif args.confluence_action == 'verify-all':
                report = dict(root=str(args.root), bundles=verify_workspace(args.root))
            elif args.confluence_action == 'history':
                report = open_history_report(args.root)
            else:  # pragma: no cover - argparse required=True 已保证
                raise MediaError('未知的合流操作')
        else:  # pragma: no cover - argparse required=True 已保证
            raise MediaError('未知命令')
        print(json_bytes(report).decode('utf-8'))
    except (OSError, MediaError) as exc:
        print(f'环映台：{exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
