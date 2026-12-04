from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import urlopen
from threading import Thread
import json
import struct
import subprocess
import sys
import wave

from .clock import Clock
from .demos import demo_capture
from .errors import MediaError
from .handoff import PICTURE, archive
from .limits import MAX_OVERLAP
from .offline import open_handoff, rehearse
from .server import ProjectionServer
from .verify import read_members, verify_handoff
from .workbench import Workbench


def require(condition, message):
    if not condition:
        raise MediaError(f'流程检查失败：{message}')


def rejects(action, status):
    try:
        action()
    except (MediaError, HTTPError) as error:
        code = error.status if isinstance(error, MediaError) else error.code
        require(code == status, f'预期拒绝 {status}，实际 {code}')
        return str(error)
    raise MediaError('流程检查失败：未拒绝无效操作')


def ingest(app, _root, item):
    picture, sound, _ = demo_capture('counterbeat')
    repeated = app.register('配对副本', picture, sound)
    error = rejects(lambda: app.register('截断素材', picture[:-1], sound), 400)
    require(repeated['id'] == item['id'] and len(app.store.captures()) == 1, '相同原始字节须复用登记')
    return dict(capture=item['id'], fps=item['fps'], samples=item['sample_count'], error=error)


def measurement(app, _root, item):
    case = item['suggested']
    evidence = app.measure(item['id'], case)
    error = rejects(lambda: app.measure(item['id'], dict(case, start=0, offset=-1)), 422)
    require(len(evidence['channels']) == 2 and evidence['first_sample'] != case['offset'], '读数须保留逐声道与有理时钟')
    return dict(evidence=evidence, error=error)


def search(app, _root, item):
    case = dict(item['suggested'], start=0, end=56)
    result = app.scan(item['id'], case, 8, 'sound')
    rejects(lambda: app.scan(item['id'], case, 25, 'sound'), 400)
    require(result['omitted'] == 8 and result['eligible'] == 9, '移动不得越过来源范围')
    rows = result['rows']
    require(all(row['selection']['end'] - row['selection']['start'] == 56 for row in rows), '搜索须保持原跨度')
    require(sorted(row['cost'] for row in rows) == [row['cost'] for row in rows], '搜索结果按差异排序')
    return dict(eligible=result['eligible'], omitted=result['omitted'], best=rows[0])


def save(app, _root, item):
    key, choice = item['id'], item['suggested']
    first = app.save(key, choice, 0)
    second = app.save(key, dict(choice, overlap=0), first['revision'])
    error = rejects(lambda: app.save(key, choice, 1), 409)
    require(app.store.draft(key, 1) == choice and len(app.store.drafts(key)) == 2, '冲突时旧稿与最新稿保持完整')
    return dict(current=second, previous=first, error=error)


def inspect(app, _root, item):
    key, choice = item['id'], item['suggested']
    preview = app.source_frame(key, choice['start'])
    peaks = app.waveform(key, choice, 32)
    rejects(lambda: app.source_frame(key, item['frame_count']), 400)
    width, height = struct.unpack_from('>II', preview, 16)
    require(width > 0 and height > 0 and len(peaks['peaks']) == 2 and len(peaks['peaks'][0]) == 32, '画格像素和双声道波形须可查看')
    return dict(width=width, height=height, samples=[peaks['first_sample'], peaks['end_sample']], first_peaks=[row[0] for row in peaks['peaks']])


def preview(app, _root, item):
    key, choice = item['id'], item['suggested']
    info = app.preview_info(key, choice)
    flattened = app.preview_info(key, dict(choice, overlap=0))
    plan = info['plan']
    picture = app.preview_sheet(key, choice, 0)
    rejects(lambda: app.preview_sheet(key, choice, info['atlas']['sheets']), 400)
    require(plan['frame_count'] == choice['end'] - choice['start'] - choice['overlap'], '交叠格只压一次')
    require(plan['frame_count'] < flattened['plan']['frame_count'] and plan['frames'][-1]['head'] is not None, '交叠改变输出坐标并保留来源映射')
    require(plan['boundaries'][-1] == app.preview(key, choice).audio.frames and picture.startswith(b'\x89PNG'), '同一计划应物化声音和画面')
    return dict(frame_count=plan['frame_count'], sample_count=plan['sample_count'], last_frame=plan['frames'][-1], before=info['before'], after=info['after'])


def sealed(app, item):
    key = item['id']
    first = app.save(key, item['suggested'], 0)
    return app.freeze(key, first['revision'])


def freeze(app, _root, item):
    summary = sealed(app, item)
    key = item['id']
    app.save(key, dict(item['suggested'], overlap=0), 1)
    require(app.freeze(key, 1) == summary and len(app.store.handoffs(key)) == 1, '更新草稿不能改写第一次封存的结果')
    rejects(lambda: app.freeze(key, 3), 404)
    return summary


def download(app, root, item):
    summary = sealed(app, item)
    reopened = Workbench(root)
    with ProjectionServer(('127.0.0.1', 0), reopened) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}/api/handoffs/'
            with urlopen(base + summary['id'], timeout=5) as response:
                blob = response.read()
                require(response.headers['Content-Type'] == 'application/zip' and blob == app.store.handoff(summary['id'])[1], '重开工位后下载字节须一致')
            rejects(lambda: urlopen(base + '0' * 64, timeout=5), 404)
        finally:
            server.shutdown()
            thread.join()
    return dict(revision=summary['revision'], bytes=len(blob), sha256=summary['sha256'])


def capture_bundle(app, root, item):
    summary = sealed(app, item)
    path = Path(root) / 'cycle.zip'
    path.write_bytes(app.store.handoff(summary['id'])[1])
    return path, summary


def verify(app, root, item):
    path, summary = capture_bundle(app, root, item)
    manifest, video, audio = open_handoff(path)
    members = read_members(path.read_bytes())
    members[PICTURE] = members[PICTURE][:-1]
    path.write_bytes(archive(members))
    error = rejects(lambda: open_handoff(path), 400)
    require(manifest['id'] == summary['id'] and len(video.frames) == summary['frame_count'] and audio.frames == summary['sample_count'], '接收端须独立读出成片时钟')
    return dict(id=summary['id'], frames=len(video.frames), samples=audio.frames, error=error)


def rehearsal(app, root, item):
    path, summary = capture_bundle(app, root, item)
    output = Path(root) / 'rehearsal'
    data = rehearse(path, output, 9)
    _, video, audio = open_handoff(path)
    clock = Clock(video.rate, audio.sample_rate)
    with wave.open(str(output / 'rehearsal.wav'), 'rb') as stream:
        require(stream.getnframes() == clock.sample(len(video.frames) * 9) == data['sample_count'], '实际多圈拾音须落在统一画格时钟')
    require(data['sample_count'] != summary['sample_count'] * 9, '有理帧率演示须区分逐圈舍入与绝对边界')
    rejects(lambda: rehearse(path, Path(root) / 'excess', 97), 400)
    return data


def branch_line(app, root, item):
    """完整复现任务场景：旧第 1 稿已交付，日常线产出第 2 稿，
    另一位技师从第 1 稿开试放分支尝试新交叠；两页过期编辑做并发对照，
    历史须分辨两个后代，封存须明确挑稿，旧第 1 稿下载仍可复核。"""
    key = item['id']
    base = dict(item['suggested'])
    report = {}

    # 第 1 稿：此前已交付（保存 -> 封存 -> 落盘成 ZIP）
    first = app.save(key, base, 0)
    rev1 = first['revision']
    require(rev1 == 1, '首个保存稿号须为 1')
    sealed1 = app.freeze(key, rev1)
    zip1 = Path(root) / 'draft-1.zip'
    blob1 = app.store.handoff(sealed1['id'])[1]
    zip1.write_bytes(blob1)
    manifest1, video1, audio1 = open_handoff(zip1)
    require(manifest1['revision'] == rev1 and manifest1['selection'] == base,
            '旧第 1 稿清单须固定原选区')
    report['draft1_delivered'] = dict(revision=rev1, handoff=sealed1['id'], bytes=len(blob1),
                                      sha256=sealed1['sha256'], frames=len(video1.frames),
                                      samples=audio1.frames)

    # 第 2 稿：今天的日常版本。页面 A 以已见的第 1 稿为锚点保存到当前日常线。
    daily_overlap = max(0, base['overlap'] - 2)
    daily = dict(base, overlap=daily_overlap)
    second = app.save(key, daily, rev1)
    rev2 = second['revision']
    require(rev2 == 2 and second['branch'] == 'main' and second['parent_revision'] == rev1,
            '第 2 稿须是日常线接续第 1 稿的后代')

    # 另一位技师从旧第 1 稿单独开试放分支，试一种与两稿都不同的新交叠。
    legal_max = min(MAX_OVERLAP, (base['end'] - base['start'] - 2) // 2)
    trial_overlap = min(legal_max, base['overlap'] + 4)
    require(trial_overlap not in (base['overlap'], daily_overlap) and trial_overlap >= 0,
            '试放交叠须是合法且不同于既有两稿的新值')
    branch = app.open_branch(key, rev1, label='试放 · 新交叠')
    trial = dict(base, overlap=trial_overlap)
    saved_trial = app.save(key, trial, rev1, branch=branch['id'])
    rev3 = saved_trial['revision']
    require(rev3 == 3, '分支首稿仍取同一素材下全局递增稿号')
    require(saved_trial['branch'] == branch['id']
            and saved_trial['base_revision'] == rev1
            and saved_trial['parent_revision'] == rev1,
            '试稿须挂在基于旧第 1 稿的分支上并能追到来源')

    # 历史里两个后代必须可分辨，且谱系都指回第 1 稿。
    drafts = app.store.drafts(key)
    by_revision = {draft['revision']: draft for draft in drafts}
    require(by_revision[rev2]['branch'] == 'main'
            and by_revision[rev3]['branch'] == branch['id'],
            '日常稿与试稿须分属不同分支')
    require(by_revision[rev3]['lineage']['base_revision'] == rev1
            and by_revision[rev2]['lineage']['parent_revision'] == rev1,
            '两个后代的谱系都须追到第 1 稿')
    branches = {item_['id']: item_ for item_ in app.store.branches(key)}
    require(branches['main']['anchor_revision'] == rev2
            and branches[branch['id']]['base_revision'] == rev1
            and branches[branch['id']]['anchor_revision'] == rev3,
            '分支索引须给出各自锚点与来源稿')
    report['descendants'] = [
        dict(revision=draft['revision'], branch=draft['branch'],
             branch_label=draft['branch_label'], kind=draft['kind'],
             parent_revision=draft['parent_revision'], base_revision=draft['base_revision'],
             overlap=draft['selection']['overlap'])
        for draft in drafts]
    report['branches'] = list(branches.values())

    # 同一素材两个页面上的过期编辑做对照：
    # 两页都还拿着旧锚点；同线并发的过期提交必须 409 且不追加任何稿。
    stale_daily = dict(daily, overlap=daily_overlap + 1)
    stale_trial = dict(trial, overlap=trial_overlap - 1)
    error_daily = rejects(lambda: app.save(key, stale_daily, rev1), 409)
    error_trial = rejects(lambda: app.save(key, stale_trial, rev1, branch=branch['id']), 409)
    require(len(app.store.drafts(key)) == 3, '两处过期编辑都不得产生额外新稿')
    # 对照成功路径：两页分别在各自分支的当前锚点上继续保存，互不覆盖。
    daily_next = app.save(key, daily, rev2)
    trial_next = app.save(key, trial, rev3, branch=branch['id'])
    require(daily_next['revision'] == 4 and daily_next['branch'] == 'main'
            and trial_next['revision'] == 5 and trial_next['branch'] == branch['id'],
            '两条分支须能按各自锚点独立推进')
    report['stale_controls'] = [error_daily, error_trial]

    # 封存必须明确挑一份：未知稿号拒绝；分别封存两个后代；旧第 1 稿重复封存复用原包。
    rejects(lambda: app.freeze(key, 99), 404)
    sealed_daily = app.freeze(key, rev2)
    sealed_trial = app.freeze(key, rev3)
    sealed1_again = app.freeze(key, rev1)
    require(sealed1_again == sealed1, '旧第 1 稿重复封存必须返回同一交付结果')
    require(sealed_daily['revision'] == rev2 and sealed_trial['revision'] == rev3,
            '封存须使用明确指定的稿号')
    zip3 = Path(root) / 'trial-3.zip'
    zip3.write_bytes(app.store.handoff(sealed_trial['id'])[1])
    manifest3, _, _ = open_handoff(zip3)
    require(manifest3['lineage']['branch'] == branch['id']
            and manifest3['lineage']['base_revision'] == rev1,
            '试放封包清单须固定分支来源谱系')
    report['handoffs'] = [
        dict(id=summary['id'], revision=summary['revision'], sha256=summary['sha256'],
             branch=summary.get('branch'), bytes=summary['bytes'])
        for summary in (sealed1, sealed_daily, sealed_trial)]

    # 旧第 1 稿下载仍应复核：重开工位后经 HTTP 下载，字节与封存字节一致，
    # 并用接收工位的离线 CLI 复核 ZIP 内事实。
    reopened = Workbench(root)
    with ProjectionServer(('127.0.0.1', 0), reopened) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/api/handoffs/{sealed1["id"]}'
            with urlopen(url, timeout=5) as response:
                downloaded = response.read()
                require(response.headers['Content-Type'] == 'application/zip', '下载响应须为 ZIP')
            require(downloaded == blob1, '旧第 1 稿下载字节须与封存字节一致')
            verified_manifest, _, _ = verify_handoff(downloaded)
            require(verified_manifest['revision'] == rev1, '下载的旧第 1 稿须通过接收端复核')
        finally:
            server.shutdown()
            thread.join()
    reopened_drafts = {draft['revision']: draft for draft in reopened.store.drafts(key)}
    require(reopened_drafts[rev2]['parent_revision'] == rev1
            and reopened_drafts[rev3]['parent_revision'] == rev1
            and reopened_drafts[rev3]['lineage']['base_revision'] == rev1,
            '重开工位后日常稿与试稿的来源链仍须保持，迁移不得改写分支父链')
    cli = subprocess.run([sys.executable, '-m', 'loopsill', 'verify', str(zip1)],
                         cwd=str(Path(__file__).resolve().parent.parent),
                         capture_output=True, text=True, timeout=60)
    require(cli.returncode == 0, f'CLI 复核旧第 1 稿失败：{cli.stderr.strip()}')
    cli_manifest = json.loads(cli.stdout)
    require(cli_manifest['revision'] == rev1 and cli_manifest['id'] == sealed1['id'],
            '离线核验输出须确认旧第 1 稿编号与封包身份')
    report['draft1_redownload_verify'] = dict(downloaded_bytes=len(downloaded),
                                               cli_revision=cli_manifest['revision'],
                                               cli_id=cli_manifest['id'])
    return report


FLOWS = dict(ingest=ingest, measure=measurement, scan=search, save=save, inspect=inspect,
             preview=preview, freeze=freeze, download=download, verify=verify, rehearse=rehearsal,
             branch=branch_line)


def exercise(name):
    with TemporaryDirectory(prefix='loopsill-walkthrough-') as root:
        app = Workbench(root)
        item = app.demo('counterbeat')
        report = FLOWS[name](app, root, item)
        return dict(workflow=name, result=report)
