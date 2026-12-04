from contextlib import closing, contextmanager
from pathlib import Path
import json
import secrets
import sqlite3

from .errors import MediaError
from .identity import json_bytes

SCHEMA = '''
CREATE TABLE IF NOT EXISTS capture (
    id TEXT PRIMARY KEY, label TEXT NOT NULL, picture BLOB NOT NULL,
    sound BLOB NOT NULL, facts TEXT NOT NULL, suggested TEXT
);
CREATE TABLE IF NOT EXISTS branch (
    capture_id TEXT NOT NULL REFERENCES capture(id),
    id TEXT NOT NULL,
    label TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'trial',
    base_revision INTEGER,
    PRIMARY KEY (capture_id, id)
);
CREATE TABLE IF NOT EXISTS draft (
    capture_id TEXT NOT NULL REFERENCES capture(id), revision INTEGER NOT NULL,
    choice TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    parent_revision INTEGER,
    lineage TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(capture_id, revision)
);
CREATE TABLE IF NOT EXISTS handoff (
    id TEXT PRIMARY KEY, capture_id TEXT NOT NULL, revision INTEGER NOT NULL,
    summary TEXT NOT NULL, bundle BLOB NOT NULL,
    FOREIGN KEY(capture_id, revision) REFERENCES draft(capture_id, revision),
    UNIQUE(capture_id, revision)
);
'''

MAIN_BRANCH = 'main'
MAIN_LABEL = '当前日常线'
TRIAL_PREFIX = 'trial-'


def decode(value):
    return json.loads(value) if value is not None else None


def encode_lineage(lineage):
    return json.dumps(lineage, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / 'projection.sqlite3'
        with self.connect() as db:
            db.execute('PRAGMA journal_mode = WAL')
            db.executescript(SCHEMA)
            self._migrate(db)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.database, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys = ON')
            with db:
                yield db

    def _migrate(self, db):
        """把旧版线性稿库升级为带分支谱系的结构。

        列补齐是幂等的；谱系回填只针对旧库遗留行（lineage 仍为默认 '{}'）。
        新代码写入的稿本自带完整 lineage，每次重开都不得用全局前稿改写分支父链。
        """
        columns = {row['name'] for row in db.execute('PRAGMA table_info(draft)')}
        if 'branch' not in columns:
            db.execute("ALTER TABLE draft ADD COLUMN branch TEXT NOT NULL DEFAULT 'main'")
        if 'parent_revision' not in columns:
            db.execute('ALTER TABLE draft ADD COLUMN parent_revision INTEGER')
        if 'lineage' not in columns:
            db.execute("ALTER TABLE draft ADD COLUMN lineage TEXT NOT NULL DEFAULT '{}'")
        legacy_captures = [row['capture_id'] for row in db.execute(
            "SELECT DISTINCT capture_id FROM draft WHERE lineage = '{}'")]
        for key in legacy_captures:
            db.execute(
                'INSERT OR IGNORE INTO branch (capture_id, id, label, kind, base_revision)'
                ' VALUES (?, ?, ?, ?, NULL)',
                (key, MAIN_BRANCH, MAIN_LABEL, 'main'))
            legacy_rows = db.execute(
                "SELECT revision FROM draft WHERE capture_id = ? AND lineage = '{}'"
                ' ORDER BY revision', (key,)).fetchall()
            previous = None
            for draft in legacy_rows:
                revision = draft['revision']
                lineage = dict(branch=MAIN_BRANCH, branch_label=MAIN_LABEL, kind='main',
                               base_revision=None, parent_revision=previous)
                db.execute('UPDATE draft SET parent_revision = ?, lineage = ?'
                           " WHERE capture_id = ? AND revision = ? AND lineage = '{}'",
                           (previous, encode_lineage(lineage), key, revision))
                previous = revision

    def register(self, capture, picture, sound, label, suggested):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO capture VALUES (?, ?, ?, ?, ?, ?)',
                       (capture.id, label, picture, sound, json_bytes(capture.facts()), json_bytes(suggested)))
        return self.capture_info(capture.id)

    @staticmethod
    def capture_record(row):
        return dict(**decode(row['facts']), label=row['label'], suggested=decode(row['suggested']))

    def captures(self):
        with self.connect() as db:
            return [self.capture_record(row) for row in db.execute('SELECT label, facts, suggested FROM capture ORDER BY rowid DESC')]

    def capture_info(self, key):
        with self.connect() as db:
            row = db.execute('SELECT label, facts, suggested FROM capture WHERE id = ?', (key,)).fetchone()
        if row is None:
            raise MediaError('配对素材不存在', status=404)
        return self.capture_record(row)

    def source_bytes(self, key):
        with self.connect() as db:
            row = db.execute('SELECT picture, sound FROM capture WHERE id = ?', (key,)).fetchone()
        if row is None:
            raise MediaError('配对素材不存在', status=404)
        return row['picture'], row['sound']

    @staticmethod
    def _validate_label(label):
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 80 or not label.strip().isprintable():
            raise MediaError('分支名称须为 1 至 80 个可见字符')
        return label.strip()

    def _branch_map(self, db, key):
        return {row['id']: row for row in db.execute(
            'SELECT id, label, kind, base_revision FROM branch WHERE capture_id = ?', (key,))}

    def _branch_record(self, db, key, branch_id, branch_row=None):
        row = branch_row or db.execute(
            'SELECT id, label, kind, base_revision FROM branch WHERE capture_id = ? AND id = ?',
            (key, branch_id)).fetchone()
        if row is None:
            return None
        count = db.execute(
            'SELECT count(*) AS n, coalesce(max(revision), 0) AS head FROM draft'
            ' WHERE capture_id = ? AND branch = ?', (key, branch_id)).fetchone()
        draft_count, head = count['n'], count['head']
        anchor = head if draft_count else row['base_revision'] or 0
        return dict(id=row['id'], label=row['label'], kind=row['kind'],
                    base_revision=row['base_revision'], head_revision=head,
                    draft_count=draft_count, anchor_revision=anchor)

    def branches(self, key):
        self.capture_info(key)
        with self.connect() as db:
            rows = list(db.execute(
                'SELECT id, label, kind, base_revision FROM branch WHERE capture_id = ? ORDER BY rowid', (key,)))
            result = [self._branch_record(db, key, row['id'], row) for row in rows]
        if not any(item['id'] == MAIN_BRANCH for item in result):
            result.insert(0, dict(id=MAIN_BRANCH, label=MAIN_LABEL, kind='main', base_revision=None,
                                  head_revision=0, draft_count=0, anchor_revision=0))
        return result

    def open_branch(self, key, base_revision, label=None):
        label = self._validate_label(label or f'试放分支 · 基于第 {base_revision} 稿')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            base = db.execute(
                'SELECT revision FROM draft WHERE capture_id = ? AND revision = ?',
                (key, base_revision)).fetchone()
            if base is None:
                raise MediaError('作为分支来源的接缝稿不存在', status=404)
            while True:
                branch_id = TRIAL_PREFIX + secrets.token_hex(5)
                if db.execute('SELECT 1 FROM branch WHERE capture_id = ? AND id = ?',
                              (key, branch_id)).fetchone() is None:
                    break
            db.execute('INSERT INTO branch (capture_id, id, label, kind, base_revision)'
                       ' VALUES (?, ?, ?, ?, ?)',
                       (key, branch_id, label, 'trial', base_revision))
            return self._branch_record(db, key, branch_id)

    def _draft_record(self, row, branch_map):
        lineage = decode(row['lineage']) or {}
        branch_id = row['branch'] or MAIN_BRANCH
        branch_row = branch_map.get(branch_id)
        label = lineage.get('branch_label') or (branch_row['label'] if branch_row else
                                                MAIN_LABEL if branch_id == MAIN_BRANCH else branch_id)
        kind = lineage.get('kind') or (branch_row['kind'] if branch_row else
                                       'main' if branch_id == MAIN_BRANCH else 'trial')
        base_revision = lineage.get('base_revision')
        if base_revision is None and branch_row is not None:
            base_revision = branch_row['base_revision']
        lineage = dict(branch=branch_id, branch_label=label, kind=kind,
                       base_revision=base_revision, parent_revision=row['parent_revision'])
        return dict(revision=row['revision'], selection=decode(row['choice']),
                    branch=branch_id, branch_label=label, kind=kind,
                    parent_revision=row['parent_revision'], base_revision=base_revision,
                    lineage=lineage)

    def drafts(self, key):
        self.capture_info(key)
        with self.connect() as db:
            branch_map = self._branch_map(db, key)
            rows = db.execute(
                'SELECT revision, choice, branch, parent_revision, lineage FROM draft'
                ' WHERE capture_id = ? ORDER BY revision DESC', (key,))
            return [self._draft_record(row, branch_map) for row in rows]

    def draft(self, key, rev):
        with self.connect() as db:
            row = db.execute('SELECT choice FROM draft WHERE capture_id = ? AND revision = ?',
                             (key, rev)).fetchone()
        if row is None:
            raise MediaError('接缝稿不存在', status=404)
        return decode(row[0])

    def draft_meta(self, key, rev):
        with self.connect() as db:
            branch_map = self._branch_map(db, key)
            row = db.execute(
                'SELECT revision, choice, branch, parent_revision, lineage FROM draft'
                ' WHERE capture_id = ? AND revision = ?', (key, rev)).fetchone()
        if row is None:
            raise MediaError('接缝稿不存在', status=404)
        return self._draft_record(row, branch_map)

    def save(self, key, selection, expected, branch=MAIN_BRANCH, base_revision=None, branch_label=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            global_latest = db.execute(
                'SELECT coalesce(max(revision), 0) FROM draft WHERE capture_id = ?', (key,)).fetchone()[0]

            if not branch and base_revision is not None:
                # 一次调用完成「从旧稿开试放分支 + 保存该分支首稿」。
                base = db.execute(
                    'SELECT revision FROM draft WHERE capture_id = ? AND revision = ?',
                    (key, base_revision)).fetchone()
                if base is None:
                    raise MediaError('作为分支来源的接缝稿不存在', status=404)
                label = self._validate_label(branch_label or f'试放分支 · 基于第 {base_revision} 稿')
                branch = TRIAL_PREFIX + secrets.token_hex(5)
                db.execute('INSERT INTO branch (capture_id, id, label, kind, base_revision)'
                           ' VALUES (?, ?, ?, ?, ?)',
                           (key, branch, label, 'trial', base_revision))

            if not branch or branch == MAIN_BRANCH:
                branch = MAIN_BRANCH
                db.execute('INSERT OR IGNORE INTO branch (capture_id, id, label, kind, base_revision)'
                            ' VALUES (?, ?, ?, ?, NULL)', (key, MAIN_BRANCH, MAIN_LABEL, 'main'))
                head = db.execute(
                    'SELECT coalesce(max(revision), 0) FROM draft WHERE capture_id = ? AND branch = ?',
                    (key, MAIN_BRANCH)).fetchone()[0]
                if expected != head:
                    raise MediaError(
                        f'「{MAIN_LABEL}」已有更新，当前可接续第 {head} 稿；'
                        f'本页面持有的预期稿号为第 {expected} 稿（过期编辑已拒绝）', status=409)
                parent = expected if expected > 0 else None
                label, kind, base_rev = MAIN_LABEL, 'main', None
            else:
                branch_row = db.execute(
                    'SELECT id, label, kind, base_revision FROM branch'
                    ' WHERE capture_id = ? AND id = ?', (key, branch)).fetchone()
                if branch_row is None:
                    raise MediaError('试放分支不存在，请先从历史稿开启分支', status=404)
                count_row = db.execute(
                    'SELECT count(*) AS n, coalesce(max(revision), 0) AS head FROM draft'
                    ' WHERE capture_id = ? AND branch = ?', (key, branch)).fetchone()
                draft_count, head = count_row['n'], count_row['head']
                anchor = head if draft_count else branch_row['base_revision']
                if expected != anchor:
                    raise MediaError(
                        f'试放分支「{branch_row["label"]}」已有更新，当前可接续第 {anchor} 稿；'
                        f'本页面持有的预期稿号为第 {expected} 稿（过期编辑已拒绝）', status=409)
                parent = expected
                label, kind, base_rev = branch_row['label'], branch_row['kind'], branch_row['base_revision']

            revision = global_latest + 1
            lineage = dict(branch=branch, branch_label=label, kind=kind,
                           base_revision=base_rev, parent_revision=parent)
            db.execute('INSERT INTO draft (capture_id, revision, choice, branch, parent_revision, lineage)'
                       ' VALUES (?, ?, ?, ?, ?, ?)',
                       (key, revision, json_bytes(selection.record()), branch, parent, encode_lineage(lineage)))
        return dict(revision=revision, selection=selection.record(), branch=branch,
                    branch_label=label, kind=kind, parent_revision=parent,
                    base_revision=base_rev, lineage=lineage)

    def put_handoff(self, summary, blob):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO handoff VALUES (?, ?, ?, ?, ?)',
                       (summary['id'], summary['capture_id'], summary['revision'], json_bytes(summary), blob))
        return self.handoff_by_revision(summary['capture_id'], summary['revision'])

    def handoff_by_revision(self, key, revision):
        with self.connect() as db:
            row = db.execute('SELECT summary FROM handoff WHERE capture_id = ? AND revision = ?', (key, revision)).fetchone()
            return decode(row[0]) if row is not None else None

    def handoffs(self, key):
        self.capture_info(key)
        with self.connect() as db:
            return [decode(row[0]) for row in db.execute(
                'SELECT summary FROM handoff WHERE capture_id = ? ORDER BY revision DESC', (key,))]

    def handoff(self, key):
        with self.connect() as db:
            row = db.execute('SELECT summary, bundle FROM handoff WHERE id = ?', (key,)).fetchone()
        if row is None:
            raise MediaError('封存环带不存在', status=404)
        return decode(row[0]), row[1]
