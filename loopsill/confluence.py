"""工位合流（r005）：两个离线工位的同一对素材在碰面后合流。

每个工位目录都是一个完整的环映台存储（``projection.sqlite3``），各自把同一对
内置素材的第 1 稿（偏移与交叠可以不同）保存并封存为环带 ZIP。合流命令把多个
工位目录导入同一个会议工位目录：

* 共同来源按有序内容对编号复用，会议库中只保留一份来源登记与字节；
* 每条工位稿以 ``(capture_id, origin_id, origin_revision)`` 为出处键幂等导入，
  在会议库内分配稳定的合流稿号，原稿选区与原封包字节原样保留；
* 已导入的出处绝不 UPDATE/覆盖；再次合流时按出处键跳过并校验一致性；
* 两个原环带 ZIP 仍可被 ``loopsill verify`` 独立核验，也可经会议工位的
  历史入口（``/api/captures/{id}/drafts`` 与 ``/api/handoffs/{id}``）打开。

本模块只用标准库，并通过既有生产入口（Workbench / verify / HTTP 服务）操作。
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid
from urllib.request import urlopen

from .demos import DEMO_LABELS, demo_capture
from .errors import MediaError
from .identity import digest, json_bytes
from .store import SCHEMA, Store
from .verify import verify_handoff
from .workbench import Workbench

# 合流扩展表：在既有 capture/draft/handoff schema 之上追加出处与运行台账。
CONFLUENCE_EXTENSION = '''
CREATE TABLE IF NOT EXISTS origin_map (
    capture_id TEXT NOT NULL,
    merged_revision INTEGER NOT NULL,
    origin_id TEXT NOT NULL,
    origin_label TEXT NOT NULL,
    origin_revision INTEGER NOT NULL,
    handoff_id TEXT,
    choice TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    PRIMARY KEY (capture_id, origin_id, origin_revision),
    UNIQUE (capture_id, merged_revision)
);
CREATE TABLE IF NOT EXISTS merge_run (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    stations TEXT NOT NULL,
    detail TEXT NOT NULL
);
'''

SCHEMA_WITH_ORIGIN = SCHEMA + '\n' + CONFLUENCE_EXTENSION

HISTORY_TITLE = '接缝稿与交付'


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def new_run_id():
    return 'merge-' + uuid.uuid4().hex[:12]


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json_bytes(value) + b'\n')
    return path


def copy_bytes_once(path, payload, *, expected_sha=None):
    """把字节落到文件；已存在且摘要一致时复用，摘要冲突则拒绝覆盖。"""
    path = Path(path)
    actual = digest(payload)
    if expected_sha is not None and actual != expected_sha:
        raise MediaError(f'待落盘字节摘要与记录不符：{path}')
    if path.exists():
        if digest(path.read_bytes()) != actual:
            raise MediaError(f'已有材料与导入内容冲突，拒绝覆盖：{path}')
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return True


def is_confluence_root(root):
    """该目录是否为带出处映射的合流会议工位库。"""
    database = Path(root) / 'projection.sqlite3'
    if not database.is_file():
        return False
    try:
        with sqlite3.connect(f'file:{database}?mode=ro', uri=True, timeout=5) as db:
            row = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='origin_map'").fetchone()
        return row is not None
    except sqlite3.Error:
        return False


class ConfluenceStore(Store):
    """会议工位存储：在原 schema 上追加出处映射与合流运行台账。"""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / 'projection.sqlite3'
        with self.connect() as db:
            db.execute('PRAGMA journal_mode = WAL')
            db.executescript(SCHEMA_WITH_ORIGIN)

    def latest_revision(self, key):
        with self.connect() as db:
            return db.execute('SELECT coalesce(max(revision), 0) FROM draft WHERE capture_id = ?',
                              (key,)).fetchone()[0]

    def origin_mapping(self, key, origin_id, origin_revision):
        with self.connect() as db:
            row = db.execute(
                'SELECT merged_revision, handoff_id, choice, imported_at FROM origin_map '
                'WHERE capture_id = ? AND origin_id = ? AND origin_revision = ?',
                (key, origin_id, origin_revision)).fetchone()
        return dict(row) if row is not None else None

    def put_origin_map(self, *, capture_id, merged_revision, origin_id, origin_label,
                       origin_revision, handoff_id, choice, imported_at):
        with self.connect() as db:
            db.execute(
                'INSERT INTO origin_map (capture_id, merged_revision, origin_id, origin_label, '
                'origin_revision, handoff_id, choice, imported_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (capture_id, merged_revision, origin_id, origin_label, origin_revision,
                 handoff_id, json_bytes(choice), imported_at))

    def import_handoff(self, merged_revision, receipt, blob):
        """以会议稿号写入原封包回执与原字节；同编号封包重复导入时忽略。"""
        with self.connect() as db:
            db.execute(
                'INSERT OR IGNORE INTO handoff (id, capture_id, revision, summary, bundle) '
                'VALUES (?, ?, ?, ?, ?)',
                (receipt['id'], receipt['capture_id'], merged_revision,
                 json_bytes(receipt), blob))

    def record_run(self, run_id, started_at, stations, detail):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO merge_run VALUES (?, ?, ?, ?)',
                       (run_id, started_at, json.dumps(list(stations), ensure_ascii=False),
                        json_bytes(detail).decode('utf-8')))

    def drafts(self, key):
        """历史入口稿列表：合流稿号对齐，附带工位出处与原稿号。"""
        self.capture_info(key)
        with self.connect() as db:
            rows = db.execute(
                'SELECT d.revision AS revision, d.choice AS choice, '
                'm.origin_id AS origin, m.origin_label AS origin_label, '
                'm.origin_revision AS origin_revision '
                'FROM draft d LEFT JOIN origin_map m '
                'ON m.capture_id = d.capture_id AND m.merged_revision = d.revision '
                'WHERE d.capture_id = ? ORDER BY d.revision DESC', (key,))
            result = []
            for row in rows:
                item = dict(revision=row['revision'], selection=json.loads(row['choice']))
                if row['origin'] is not None:
                    item.update(origin=row['origin'], origin_label=row['origin_label'],
                                origin_revision=row['origin_revision'])
                result.append(item)
            return result

    def handoffs(self, key):
        """历史入口环带列表：revision 改写为会议稿号以与 drafts 配对，出处保留。"""
        self.capture_info(key)
        with self.connect() as db:
            rows = db.execute(
                'SELECT h.summary AS summary, h.revision AS db_revision, '
                'm.origin_id AS origin, m.origin_label AS origin_label, '
                'm.origin_revision AS origin_revision '
                'FROM handoff h LEFT JOIN origin_map m '
                'ON m.capture_id = h.capture_id AND m.merged_revision = h.revision '
                'WHERE h.capture_id = ? ORDER BY h.revision DESC', (key,))
            result = []
            for row in rows:
                summary = json.loads(row['summary'])
                summary['revision'] = row['db_revision']
                if row['origin'] is not None:
                    summary.update(origin=row['origin'], origin_label=row['origin_label'],
                                    origin_revision=row['origin_revision'])
                result.append(summary)
            return result

    def ledger(self):
        with self.connect() as db:
            maps = [dict(row) for row in db.execute(
                'SELECT capture_id, merged_revision, origin_id, origin_label, '
                'origin_revision, handoff_id, imported_at FROM origin_map ORDER BY merged_revision')]
            runs = [dict(row) for row in db.execute(
                'SELECT run_id, started_at, stations FROM merge_run ORDER BY started_at')]
        entries = []
        for mapping in maps:
            draft = self.draft(mapping['capture_id'], mapping['merged_revision'])
            receipt = self.handoff_by_revision(mapping['capture_id'], mapping['merged_revision'])
            entries.append(dict(
                mapping, selection=draft,
                handoff=(dict(id=receipt['id'], sha256=receipt['sha256'], bytes=receipt['bytes'])
                         if receipt else None)))
        return dict(schema=1, meeting=str(self.root), entries=entries, runs=runs)


class ConfluenceWorkbench(Workbench):
    """面向合流会议目录的工作台，历史读取带出处。"""

    def __init__(self, root):
        from functools import lru_cache

        self.root = Path(root)
        self.store = ConfluenceStore(self.root)
        self._load = lru_cache(maxsize=2)(self._read_source)
        self._preview = lru_cache(maxsize=2)(self._render)
        self._sheet = lru_cache(maxsize=12)(self._render_sheet)

    def confluence_ledger(self):
        return self.store.ledger()


def open_workbench(root):
    return ConfluenceWorkbench(root) if is_confluence_root(root) else Workbench(root)


# ---------------------------------------------------------------------------
# 两套工位目录的实际搭建（内置素材）
# ---------------------------------------------------------------------------

# 两个工位对同一内置素材各自采用的第 1 稿选区。west 沿用内置建议选区；
# east 刻意同时改变偏移与交叠，使“碰面后才发现不同”成为可观察事实。
SCENARIO_CHOICES = {
    'pendulum': {
        'west': None,  # 内置 artwork：[6,63) 叠 5 格 offset 0
        'east': {'start': 6, 'end': 63, 'overlap': 2, 'offset': 1200},
    },
    'counterbeat': {
        'west': None,  # 内置 artwork：[12,68) 叠 6 格 offset 937
        'east': {'start': 12, 'end': 68, 'overlap': 3, 'offset': 2000},
    },
}

STATION_LABELS = {'west': '西工位', 'east': '东工位'}


def scenario_choice(kind, station_id):
    if kind not in DEMO_LABELS:
        raise MediaError('演示素材不存在', status=404)
    override = SCENARIO_CHOICES[kind][station_id]
    if override is not None:
        return dict(override)
    _, _, artwork = demo_capture(kind)
    return dict(artwork)


def build_station(root, station_id, label, kind, choice=None):
    """在 ``root`` 建一个完整离线工位：登记内置同对素材、保存第 1 稿并封存。

    可重跑：已存在第 1 稿时保留原选区与原封包，绝不覆盖。
    返回 (工位描述符, 动作标记)。
    """
    root = Path(root)
    if station_id not in STATION_LABELS and not station_id:
        raise MediaError('工位编号无效')
    picture, sound, artwork = demo_capture(kind)
    wanted = dict(choice) if choice is not None else dict(artwork)
    app = Workbench(root)
    item = app.register(DEMO_LABELS[kind], picture, sound, artwork)
    cid = item['id']

    drafts = app.store.drafts(cid)
    first = next((row for row in drafts if row['revision'] == 1), None)
    draft_created = False
    if first is None:
        saved = app.save(cid, wanted, 0)
        first_choice = saved['selection']
        draft_created = True
    else:
        # 重跑时以工位库里已封存的第 1 稿为准，外部传入的新选区不得改写它。
        first_choice = first['selection']

    summary = app.freeze(cid, 1)
    blob = app.store.handoff(summary['id'])[1]
    zip_name = f"{summary['id'][:12]}.zip"
    zip_rel = Path('handoffs') / zip_name
    zip_path = root / zip_rel
    zip_written = copy_bytes_once(zip_path, blob, expected_sha=summary['sha256'])

    sources_dir = root / 'sources'
    video_written = copy_bytes_once(sources_dir / 'capture.y4m', picture,
                                    expected_sha=digest(picture))
    audio_written = copy_bytes_once(sources_dir / 'capture.wav', sound,
                                    expected_sha=digest(sound))
    write_json(sources_dir / 'selection.json', first_choice)

    descriptor = dict(
        schema=1,
        station_id=station_id,
        label=label or STATION_LABELS.get(station_id, station_id),
        kind=kind,
        built_at=now_iso(),
        data_dir=str(root),
        source=dict(capture_id=cid, label=DEMO_LABELS[kind],
                    video_sha256=item['video_sha256'], audio_sha256=item['audio_sha256'],
                    width=item['width'], height=item['height'], frame_count=item['frame_count'],
                    fps=item['fps'], sample_rate=item['sample_rate'], channels=item['channels']),
        draft=dict(revision=1, selection=first_choice, created=draft_created),
        handoff=dict(id=summary['id'], revision=summary['revision'],
                     sha256=summary['sha256'], bytes=summary['bytes'],
                     path=str(zip_rel).replace(os.sep, '/')),
        artifacts=dict(zip_written=zip_written, video_written=video_written,
                       audio_written=audio_written),
    )
    write_json(root / 'station.json', descriptor)
    return descriptor


def build_two_stations(out, kind='pendulum'):
    out = Path(out)
    west = build_station(out / 'stations' / 'west', 'west', STATION_LABELS['west'],
                         kind, scenario_choice(kind, 'west'))
    east = build_station(out / 'stations' / 'east', 'east', STATION_LABELS['east'],
                         kind, scenario_choice(kind, 'east'))
    if west['source']['capture_id'] != east['source']['capture_id']:
        raise MediaError('两个工位的素材不是同一对有序内容，不能按同来源合流')
    return dict(root=str(out), kind=kind,
                common_capture_id=west['source']['capture_id'],
                stations=[west, east], difference=compare_selections(
                    west['draft']['selection'], east['draft']['selection']))


def compare_selections(a, b):
    fields = ('start', 'end', 'overlap', 'offset')
    rows = {field: {'west': a[field], 'east': b[field],
                    'different': a[field] != b[field]} for field in fields}
    changed = [field for field in fields if rows[field]['different']]
    finding = ('两工位第 1 稿的' + '、'.join(
        {'offset': '拾音偏移', 'overlap': '交叠格数', 'start': '首格', 'end': '末界'}[f]
        for f in changed) + '不同') if changed else '两稿选区完全相同'
    return dict(fields=rows, changed=changed, finding=finding)


# ---------------------------------------------------------------------------
# 合流导入
# ---------------------------------------------------------------------------

def _station_descriptors(root):
    root = Path(root)
    found = []
    for descriptor_path in sorted((root / 'stations').glob('*/station.json')):
        found.append((descriptor_path.parent, json.loads(descriptor_path.read_text())))
    return found


def merge_workspaces(root, station_dirs=None, *, run_id=None, started_at=None):
    """把若干工位目录幂等合流进 ``root/meeting``。可任意重跑。"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    meeting_dir = root / 'meeting'
    app = ConfluenceWorkbench(meeting_dir)
    run_id = run_id or new_run_id()
    started_at = started_at or now_iso()

    if station_dirs is None:
        station_dirs = [path for path, _ in _station_descriptors(root)]
    station_dirs = [Path(path) for path in station_dirs]
    if not station_dirs:
        raise MediaError('没有可合流的工位目录：请先用 confluence build-stations 建工位')

    entries = []
    sources_registered = []
    sources_reused = []
    imported_drafts = skipped_drafts = imported_handoffs = skipped_handoffs = 0
    common_capture_id = None

    for station_dir in station_dirs:
        descriptor_path = station_dir / 'station.json'
        if not descriptor_path.is_file():
            raise MediaError(f'工位目录缺少 station.json 出处描述：{station_dir}')
        descriptor = json.loads(descriptor_path.read_text())
        origin_id = descriptor['station_id']
        origin_label = descriptor.get('label', origin_id)
        station = Workbench(station_dir)
        captures = station.store.captures()
        if len(captures) != 1:
            raise MediaError(f'工位 {origin_id} 应只有一对登记素材，实际 {len(captures)}')
        cap = captures[0]
        cid = cap['id']
        if common_capture_id is None:
            common_capture_id = cid
        elif cid != common_capture_id:
            raise MediaError('待合流工位包含不同的素材对，本次合流要求同一对素材')

        picture, sound = station.store.source_bytes(cid)
        if digest(picture) != cap['video_sha256'] or digest(sound) != cap['audio_sha256']:
            raise MediaError(f'工位 {origin_id} 的来源字节与身份摘要不符')

        # 共同来源复用：会议库已有同一内容编号则只校验、不重复登记。
        try:
            app.store.capture_info(cid)
            source_present = True
        except MediaError:
            source_present = False
        if source_present:
            merged_picture, merged_sound = app.store.source_bytes(cid)
            if digest(merged_picture) != digest(picture) or digest(merged_sound) != digest(sound):
                raise MediaError(f'共同来源 {cid[:12]} 在会议库中的字节与工位原稿冲突')
            sources_reused.append(cid)
        else:
            app.register(cap['label'], picture, sound, cap.get('suggested'))
            sources_registered.append(cid)

        # 共同来源在会议目录中只物化一份（按内容编号分目录）。
        shared_source_dir = meeting_dir / 'sources' / cid
        copy_bytes_once(shared_source_dir / 'capture.y4m', picture,
                        expected_sha=cap['video_sha256'])
        copy_bytes_once(shared_source_dir / 'capture.wav', sound,
                        expected_sha=cap['audio_sha256'])

        # 原稿按稿号升序导入；出处键已存在则跳过并校验，绝不覆盖。
        station_drafts = sorted(station.store.drafts(cid), key=lambda row: row['revision'])
        for draft in station_drafts:
            origin_revision = draft['revision']
            choice = draft['selection']
            mapping = app.store.origin_mapping(cid, origin_id, origin_revision)
            if mapping is not None:
                merged_revision = mapping['merged_revision']
                stored_choice = app.store.draft(cid, merged_revision)
                if stored_choice != choice:
                    raise MediaError(
                        f'出处稿 {origin_id} 第 {origin_revision} 稿与已合流稿不一致，拒绝覆盖')
                status = 'existing'
                skipped_drafts += 1
            else:
                latest = app.store.latest_revision(cid)
                saved = app.save(cid, choice, latest)
                merged_revision = saved['revision']
                status = 'imported'
                imported_drafts += 1

            receipt = station.store.handoff_by_revision(cid, origin_revision)
            handoff_info = None
            bundle_path = None
            if receipt is not None:
                _stored_receipt, blob = station.store.handoff(receipt['id'])
                if digest(blob) != receipt['sha256']:
                    raise MediaError(f'工位 {origin_id} 环带字节与回执摘要不符')
                already = app.store.handoff_by_revision(cid, merged_revision)
                if already is None:
                    app.store.import_handoff(merged_revision, receipt, blob)
                    imported_handoffs += 1
                else:
                    skipped_handoffs += 1
                    if already['id'] != receipt['id']:
                        raise MediaError('同一合流稿号对应了不同环带，拒绝覆盖')
                bundle_dir = meeting_dir / 'bundles'
                bundle_path = bundle_dir / (
                    f"{origin_id}-rev{origin_revision}-{receipt['id'][:12]}.zip")
                bundle_created = copy_bytes_once(bundle_path, blob,
                                                 expected_sha=receipt['sha256'])
                handoff_info = dict(id=receipt['id'], revision=receipt['revision'],
                                    sha256=receipt['sha256'], bytes=receipt['bytes'],
                                    merged_revision=merged_revision,
                                    bundle_path=str(bundle_path), bundle_new_file=bundle_created)

            if mapping is None:
                # 出处映射只在首次导入时写入；重跑绝不更新已有出处行。
                app.store.put_origin_map(
                    capture_id=cid, merged_revision=merged_revision, origin_id=origin_id,
                    origin_label=origin_label, origin_revision=origin_revision,
                    handoff_id=(handoff_info or {}).get('id'), choice=choice,
                    imported_at=now_iso())

            origin_zip = None
            rel = descriptor.get('handoff', {}).get('path')
            if rel:
                candidate = station_dir / rel
                if candidate.is_file():
                    origin_zip = str(candidate)
            entries.append(dict(
                origin=origin_id, origin_label=origin_label,
                station_dir=str(station_dir), capture_id=cid,
                origin_revision=origin_revision, merged_revision=merged_revision,
                status=status, selection=choice,
                handoff=handoff_info, origin_zip=origin_zip))

    detail = dict(imported_drafts=imported_drafts, skipped_drafts=skipped_drafts,
                  imported_handoffs=imported_handoffs, skipped_handoffs=skipped_handoffs,
                  entries=entries)
    app.store.record_run(run_id, started_at, [str(p) for p in station_dirs], detail)

    report = dict(run_id=run_id, started_at=started_at,
                  stations=[p.name for p in station_dirs],
                  meeting=str(meeting_dir), common_capture_id=common_capture_id,
                  sources_registered=sources_registered, sources_reused=sources_reused,
                  imported_drafts=imported_drafts, skipped_drafts=skipped_drafts,
                  imported_handoffs=imported_handoffs, skipped_handoffs=skipped_handoffs,
                  entries=entries)
    write_json(root / 'reports' / 'merge-latest.json', report)
    with (root / 'merge-runs.jsonl').open('a', encoding='utf-8') as handle:
        handle.write(json_bytes(report).decode('utf-8') + '\n')
    return report


# ---------------------------------------------------------------------------
# 独立核验与历史入口打开
# ---------------------------------------------------------------------------

def find_bundle_paths(root):
    root = Path(root)
    paths = []
    for pattern in ('stations/*/handoffs/*.zip', 'meeting/bundles/*.zip', '*.zip'):
        paths.extend(sorted(root.glob(pattern)))
    # 去重（同一文件可能被多个模式命中）并保持顺序。
    unique = []
    seen = set()
    for path in paths:
        resolved = str(path.resolve())
        if resolved not in seen and path.is_file():
            seen.add(resolved)
            unique.append(path)
    return unique


def verify_workspace(root):
    """对工作区内每个原环带与合流副本执行独立接收核验。"""
    from .offline import open_handoff

    root = Path(root)
    results = []
    for path in find_bundle_paths(root):
        blob = path.read_bytes()
        manifest, video, audio = open_handoff(path)
        results.append(dict(
            path=str(path), relative=str(path.relative_to(root)) if _is_relative(path, root) else str(path),
            id=manifest['id'], manifest_revision=manifest['revision'],
            frame_count=len(video.frames), sample_count=audio.frames,
            sha256=digest(blob), bytes=len(blob), verified=True))
    if not results:
        raise MediaError('工作区内没有可核验的环带 ZIP')
    return results


def _is_relative(path, root):
    try:
        Path(path).relative_to(root)
        return True
    except ValueError:
        return False


def exercise_history_entry(root, expected_blobs=None):
    """通过与网页历史区相同的 HTTP 接口打开一个工位库的全部历史稿与环带。

    启动绑定回环的临时服务，依次读取 ``/api/captures``、
    ``/api/captures/{id}/drafts``、``/api/captures/{id}/handoffs`` 并下载
    ``/api/handoffs/{id}``，对下载字节重新执行封包核验并与原字节比对。
    """
    from .server import ProjectionServer

    root = Path(root)
    expected_blobs = expected_blobs or {}
    app = open_workbench(root)
    server = ProjectionServer(('127.0.0.1', 0), app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opened = []
    try:
        base = f'http://127.0.0.1:{server.server_port}'

        def get_json(path):
            with urlopen(base + path, timeout=15) as response:
                return json.loads(response.read().decode('utf-8'))

        captures = get_json('/api/captures')
        for capture in captures:
            cid = capture['id']
            drafts = get_json(f'/api/captures/{cid}/drafts')
            handoffs = get_json(f'/api/captures/{cid}/handoffs')
            by_revision = {item['revision']: item for item in handoffs}
            for draft in drafts:
                receipt = by_revision.get(draft['revision'])
                if receipt is None:
                    opened.append(dict(capture_id=cid, revision=draft['revision'],
                                       selection=draft['selection'], origin=draft.get('origin'),
                                       origin_label=draft.get('origin_label'),
                                       origin_revision=draft.get('origin_revision'),
                                       handoff=None, opened=True))
                    continue
                handoff_id = receipt['id']
                with urlopen(f'{base}/api/handoffs/{handoff_id}', timeout=15) as response:
                    blob = response.read()
                    content_type = response.headers.get('Content-Type', '')
                manifest, video, audio = verify_handoff(blob)
                expected = expected_blobs.get(handoff_id)
                opened.append(dict(
                    capture_id=cid, revision=draft['revision'],
                    selection=draft['selection'], origin=draft.get('origin'),
                    origin_label=draft.get('origin_label'),
                    origin_revision=draft.get('origin_revision'),
                    handoff=dict(id=handoff_id, http_content_type=content_type,
                                 bytes=len(blob), sha256=digest(blob),
                                 manifest_revision=manifest['revision'],
                                 frame_count=len(video.frames), sample_count=audio.frames),
                    bytes_match_origin=(digest(blob) == digest(expected)) if expected is not None else None,
                    opened=True))
        with urlopen(base + '/', timeout=15) as response:
            index_html = response.read().decode('utf-8')
        with urlopen(base + '/static/history.js', timeout=15) as response:
            history_js_status = response.status
            history_js = response.read().decode('utf-8')
        return dict(base=base, root=str(root), confluence=is_confluence_root(root),
                    capture_count=len(captures), opened=opened,
                    index_has_history_entry=HISTORY_TITLE in index_html,
                    history_js_status=history_js_status,
                    history_js_has_origin=('origin_label' in history_js))
    finally:
        server.shutdown()
        thread.join(timeout=5)


def _origin_expected_blobs(root):
    expected = {}
    for station_dir, descriptor in _station_descriptors(root):
        rel = descriptor.get('handoff', {}).get('path')
        hid = descriptor.get('handoff', {}).get('id')
        if rel and hid:
            path = station_dir / rel
            if path.is_file():
                expected[hid] = path.read_bytes()
    for bundle in (root / 'meeting' / 'bundles').glob('*.zip') if (root / 'meeting' / 'bundles').is_dir() else []:
        manifest, _, _ = verify_handoff(bundle.read_bytes())
        expected.setdefault(manifest['id'], bundle.read_bytes())
    return expected


def open_history_report(root):
    """CLI ``confluence history``：从合流历史入口打开两份原结果，并复查各工位入口。"""
    root = Path(root)
    meeting = root / 'meeting'
    if not (meeting / 'projection.sqlite3').is_file():
        if (root / 'projection.sqlite3').is_file():
            meeting = root
        else:
            raise MediaError(f'找不到合流会议目录：{root / "meeting"}')
    expected = _origin_expected_blobs(root if meeting != root else root.parent)
    meeting_history = exercise_history_entry(meeting, expected)

    station_histories = []
    for station_dir, descriptor in _station_descriptors(root if (root / 'stations').is_dir() else meeting.parent):
        station_expected = {descriptor['handoff']['id']:
                             (station_dir / descriptor['handoff']['path']).read_bytes()}
        station_histories.append(dict(
            station=descriptor['station_id'], label=descriptor.get('label'),
            **exercise_history_entry(station_dir, station_expected)))

    report = dict(root=str(root), generated_at=now_iso(),
                  meeting_history=meeting_history, station_histories=station_histories)
    write_json(root / 'reports' / 'history-open.json', report)
    return report


# ---------------------------------------------------------------------------
# 一键演练：实际建两套目录 -> 分阶段合流（含部分存在的第二次导入）-> 核验 -> 历史打开
# ---------------------------------------------------------------------------

def _draft_fingerprint(meeting_dir, cid, merged_revision):
    app = ConfluenceWorkbench(meeting_dir)
    choice = app.store.draft(cid, merged_revision)
    receipt = app.store.handoff_by_revision(cid, merged_revision)
    _, blob = app.store.handoff(receipt['id'])
    return dict(choice_sha256=digest(json_bytes(choice)),
                 handoff_id=receipt['id'], handoff_sha256=digest(blob),
                 choice=choice)


def run_scenario(out, kind='pendulum'):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    started_at = now_iso()

    stations = build_two_stations(out, kind)
    west_desc, east_desc = stations['stations']
    cid = stations['common_capture_id']
    west_dir = out / 'stations' / 'west'
    east_dir = out / 'stations' / 'east'
    meeting_dir = out / 'meeting'

    # 阶段一：只导入西工位（会议库第一次出现该共同来源与第 1 稿）。
    stage_west = merge_workspaces(out, [west_dir], run_id='stage-1-west')
    west_merged_rev = stage_west['entries'][0]['merged_revision']
    west_fp_before = _draft_fingerprint(meeting_dir, cid, west_merged_rev)

    # 阶段二：第二次导入，西工位材料已部分存在、东工位为新材料。
    stage_partial = merge_workspaces(out, [west_dir, east_dir], run_id='stage-2-partial')
    west_fp_after_partial = _draft_fingerprint(meeting_dir, cid, west_merged_rev)
    east_entry = next(e for e in stage_partial['entries'] if e['origin'] == 'east')
    west_entry_partial = next(e for e in stage_partial['entries'] if e['origin'] == 'west')

    # 阶段三：完整重跑，全部出处应命中幂等跳过。
    stage_rerun = merge_workspaces(out, [west_dir, east_dir], run_id='stage-3-rerun')
    west_fp_after_rerun = _draft_fingerprint(meeting_dir, cid, west_merged_rev)

    west_origin_zip = west_dir / west_desc['handoff']['path']
    east_origin_zip = east_dir / east_desc['handoff']['path']
    # 防覆盖结论只取决于不变量：三次读取的西稿选区/环带指纹必须一致，且与工位
    # 原第 1 稿、原 ZIP 回执逐项相同；阶段三整体重跑不得再导入。
    # partial_import/east_imported 只是“全新演练”的叙事计数，重跑已有目录时
    # 两者均为 existing，不影响防覆盖结论。
    invariant_checks = dict(
        west_choice_matches_origin=(west_fp_after_partial['choice'] == west_desc['draft']['selection']),
        west_handoff_matches_origin=(west_fp_after_partial['handoff_sha256']
                                     == west_desc['handoff']['sha256']),
        west_zip_bytes_unchanged=(digest(west_origin_zip.read_bytes()) == west_desc['handoff']['sha256']),
        fingerprints_identical=(
            west_fp_before['choice_sha256'] == west_fp_after_partial['choice_sha256']
            == west_fp_after_rerun['choice_sha256']
            and west_fp_before['handoff_sha256'] == west_fp_after_partial['handoff_sha256']
            == west_fp_after_rerun['handoff_sha256']),
        rerun_all_skipped=(stage_rerun['imported_drafts'] == 0
                           and stage_rerun['imported_handoffs'] == 0),
    )
    preservation = dict(
        west_merged_revision=west_merged_rev,
        partial_import=west_entry_partial['status'] == 'existing',
        east_imported=east_entry['status'] == 'imported',
        fresh_staged_import=(stage_west['imported_drafts'] == 1
                             and stage_partial['imported_drafts'] == 1
                             and stage_partial['skipped_drafts'] == 1),
        **invariant_checks,
    )
    preservation['preserved'] = all(invariant_checks.values())

    verify_results = verify_workspace(out)
    history_report = open_history_report(out)
    meeting_opened = history_report['meeting_history']['opened']
    history_proof = dict(
        meeting_open_count=len(meeting_opened),
        meeting_both_origins=(len(meeting_opened) == 2
                              and {item['origin'] for item in meeting_opened} == {'west', 'east'}),
        meeting_bytes_match_origin=all(item.get('bytes_match_origin') for item in meeting_opened
                                        if item['handoff']),
        station_entries_opened=len(history_report['station_histories']),
        station_each_one_draft=all(len(h['opened']) == 1 for h in history_report['station_histories']),
    )
    history_proof['passed'] = all(history_proof.values())

    report = dict(
        schema=1, task='r005-workstation-confluence', generated_at=now_iso(), started_at=started_at,
        kind=kind, root=str(out.resolve()),
        common_source=dict(capture_id=cid, label=west_desc['source']['label'],
                            video_sha256=west_desc['source']['video_sha256'],
                            audio_sha256=west_desc['source']['audio_sha256'],
                            reused_by=['west', 'east'], meeting_copy=str(meeting_dir / 'sources' / cid)),
        stations=[west_desc, east_desc],
        difference=stations['difference'],
        stages=[stage_west, stage_partial, stage_rerun],
        no_overwrite_proof=preservation,
        verify=verify_results,
        history_open=history_proof,
        history_detail=str(out / 'reports' / 'history-open.json'),
        artifacts=dict(
            station_west=str(west_dir), station_east=str(east_dir), meeting=str(meeting_dir),
            west_zip=str(west_origin_zip), east_zip=str(east_origin_zip),
            merge_report=str(out / 'reports' / 'confluence-report.json'),
            history_report=str(out / 'reports' / 'history-open.json'),
            merge_runs=str(out / 'merge-runs.jsonl')),
        commands=dict(
            rerun_merge=f'python3 -m loopsill confluence merge --root {out}',
            history=f'python3 -m loopsill confluence history --root {out}',
            verify=f'python3 -m loopsill confluence verify-all --root {out}',
            browser_history=f'python3 -m loopsill serve --data {meeting_dir} --port 8787'),
    )
    write_json(out / 'reports' / 'confluence-report.json', report)
    write_scenario_readme(out, report)
    return report


def write_scenario_readme(out, report):
    lines = [
        '# 工位合流演练（r005）',
        '',
        '本目录由 `python3 -m loopsill confluence scenario` 用内置素材实际生成，可整段重跑。',
        '',
        '## 两套离线工位目录',
        '',
        f"- 西工位：`stations/west/`（{report['stations'][0]['label']}，第 1 稿 "
        f"offset={report['stations'][0]['draft']['selection']['offset']}，"
        f"overlap={report['stations'][0]['draft']['selection']['overlap']}）",
        f"  - 工位库 `stations/west/projection.sqlite3`，原环带 `{report['artifacts']['west_zip']}`",
        f"- 东工位：`stations/east/`（{report['stations'][1]['label']}，第 1 稿 "
        f"offset={report['stations'][1]['draft']['selection']['offset']}，"
        f"overlap={report['stations'][1]['draft']['selection']['overlap']}）",
        f"  - 工位库 `stations/east/projection.sqlite3`，原环带 `{report['artifacts']['east_zip']}`",
        '',
        f"碰面比对：{report['difference']['finding']}。",
        '',
        '## 合流会议目录',
        '',
        '- `meeting/projection.sqlite3`：共同来源按同一内容编号只登记一份；两稿带出处映射，',
        '  分配稳定合流稿号 1（西）与 2（东），原选区与原 ZIP 字节不变。',
        '- `meeting/sources/<capture-id>/`：共同来源字节的唯一物化副本。',
        '- `meeting/bundles/`：两份原环带的合流副本（文件名带工位与原稿号）。',
        '- `reports/confluence-report.json`：分阶段合流、防覆盖指纹、核验与历史打开证据。',
        '- `reports/history-open.json`：经历史入口 HTTP 接口打开两份原结果的记录。',
        '- `merge-runs.jsonl`：每次合流的追加运行台账。',
        '',
        '## 重跑与打开',
        '',
        '```sh',
        f"python3 -m loopsill confluence merge --root {out}",
        f"python3 -m loopsill confluence verify-all --root {out}",
        f"python3 -m loopsill confluence history --root {out}",
        f"python3 -m loopsill serve --data {out / 'meeting'} --port 8787",
        '```',
        '',
        '浏览器打开 `http://127.0.0.1:8787`，在「接缝稿与交付」历史区可看到带出处徽标',
        '（西工位·原第 1 稿 / 东工位·原第 1 稿）的两份稿，「打开」载入原选区，',
        '「下载环带」取得与工位封存字节一致的 ZIP；也可用',
        '`python3 -m loopsill verify <zip>` 独立核验任一原环带。',
        '',
        f"防覆盖结论：{'通过' if report['no_overwrite_proof']['preserved'] else '失败'}；"
        f"历史入口打开结论：{'通过' if report['history_open']['passed'] else '失败'}。",
        '',
    ]
    (Path(out) / 'README.md').write_text('\n'.join(lines), encoding='utf-8')
