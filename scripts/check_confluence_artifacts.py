#!/usr/bin/env python3
"""r005 合流产物独立核查：库内两稿出处、选区一致性、环带字节同源。"""
import hashlib
import json
import sqlite3
import sys
from pathlib import Path


def sha(b):
    return hashlib.sha256(b).hexdigest()


def main(root):
    root = Path(root)
    report = json.loads((root / 'reports' / 'confluence-report.json').read_text())
    db = sqlite3.connect(root / 'meeting' / 'projection.sqlite3')
    db.row_factory = sqlite3.Row

    drafts = {r['revision']: json.loads(r['choice']) for r in
              db.execute('SELECT revision, choice FROM draft ORDER BY revision')}
    maps = [dict(r) for r in db.execute(
        'SELECT origin_id, origin_label, origin_revision, merged_revision, handoff_id '
        'FROM origin_map ORDER BY merged_revision')]
    print('会议库 drafts:', drafts)
    print('出处映射:', maps)

    ok = True
    for station in report['stations']:
        sid = station['station_id']
        sel = station['draft']['selection']
        hid = station['handoff']['id']
        mapping = next(m for m in maps if m['origin_id'] == sid)
        merged_rev = mapping['merged_revision']
        if drafts[merged_rev] != sel:
            ok = False
            print(f'FAIL {sid}: 会议稿 {merged_rev} 选区与工位原第 1 稿不一致')
        else:
            print(f'OK {sid}: 会议第 {merged_rev} 稿选区 == 工位原第 1 稿 '
                  f'(offset={sel["offset"]}, overlap={sel["overlap"]})')
        row = db.execute('SELECT bundle FROM handoff WHERE id=?', (hid,)).fetchone()
        if row is None:
            ok = False
            print(f'FAIL {sid}: 会议库缺少环带 {hid[:12]}')
            continue
        meeting_blob = row['bundle']
        # descriptor 的 handoff.path 相对于工位目录，如 handoffs/<id12>.zip
        origin_zip = root / 'stations' / sid / station['handoff']['path']
        if sha(meeting_blob) != station['handoff']['sha256']:
            ok = False
            print(f'FAIL {sid}: 会议库环带字节摘要 != 工位封存回执')
        elif sha(origin_zip.read_bytes()) != station['handoff']['sha256']:
            ok = False
            print(f'FAIL {sid}: 工位目录 ZIP 摘要变化')
        else:
            print(f'OK {sid}: 会议库环带 / 工位 ZIP / 回执三者摘要一致 {hid[:12]}')

    capture_rows = db.execute('SELECT COUNT(*) AS n FROM capture').fetchone()['n']
    print('会议库 capture 行数（共同来源只登记一份）:', capture_rows)
    if capture_rows != 1:
        ok = False
    runs = db.execute('SELECT COUNT(*) AS n FROM merge_run').fetchone()['n']
    print('merge_run 台账行数:', runs)
    db.close()
    print('RESULT:', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else 'r005-confluence'))
