from pathlib import Path
from mimetypes import guess_type

from .errors import MediaError, object_fields
from .identity import json_bytes, valid_id
from .pcm import encode_wav
from .request import path_number

WEB = Path(__file__).with_name('web')


def result(data, status=200):
    return status, 'application/json; charset=utf-8', json_bytes(data), {}


def media(data, content_type, headers=None):
    return 200, content_type, data, headers or {}


def get(app, req):
    if req.path == '/':
        return media((WEB / 'index.html').read_bytes(), 'text/html; charset=utf-8')
    parts = req.segments
    if len(parts) == 2 and parts[0] == 'static':
        path = WEB / parts[1]
        if path.suffix in ('.css', '.js') and path.is_file():
            return media(path.read_bytes(), guess_type(path.name)[0] or 'text/javascript')
    if parts == ['api', 'captures']:
        return result(app.store.captures())
    if len(parts) == 3 and parts[:2] == ['api', 'handoffs']:
        summary, blob = app.store.handoff(valid_id(parts[2]))
        return media(blob, 'application/zip', {'Content-Disposition': f'attachment; filename="loop-{summary["id"][:12]}.zip"'})
    if len(parts) >= 3 and parts[:2] == ['api', 'captures']:
        key, *route = parts[2:]
        valid_id(key)
        if not route:
            return result(app.store.capture_info(key))
        if route == ['drafts']:
            return result(app.store.drafts(key))
        if route == ['branches']:
            return result(app.store.branches(key))
        if route == ['handoffs']:
            return result(app.store.handoffs(key))
        if len(route) == 2 and route[0] == 'frame':
            return media(app.source_frame(key, path_number(route[1])), 'image/png')
        if route == ['preview', 'audio']:
            return media(encode_wav(app.preview(key, req.selection()).audio), 'audio/wav')
        if len(route) == 3 and route[:2] == ['preview', 'sheet']:
            return media(app.preview_sheet(key, req.selection(), path_number(route[2])), 'image/png')
    raise MediaError('地址不存在', status=404)


def post(app, req):
    parts = req.segments
    if parts == ['api', 'captures']:
        return result(app.register(req.param('label'), *req.upload()), 201)
    if len(parts) == 3 and parts[:2] == ['api', 'demos']:
        return result(app.demo(parts[2]), 201)
    if len(parts) == 4 and parts[:2] == ['api', 'captures']:
        key, mode = parts[2:]
        valid_id(key)
        if mode == 'measure':
            return result(app.measure(key, req.json()))
        if mode == 'scan':
            body = object_fields(req.json(), ('selection', 'radius', 'focus'))
            return result(app.scan(key, body['selection'], body['radius'], body['focus']))
        if mode == 'waveform':
            body = object_fields(req.json(), ('selection', 'bins'))
            return result(app.waveform(key, body['selection'], body['bins']))
        if mode == 'preview':
            return result(app.preview_info(key, req.json()))
        if mode == 'drafts':
            body = object_fields(req.json(), ('selection', 'expected'),
                                 optional=('branch', 'base_revision', 'from_revision', 'branch_from',
                                          'fork_from', 'parent_revision', 'branch_label'))
            branch = body.get('branch')
            base_revision = body.get('base_revision')
            if base_revision is None:
                for alias in ('from_revision', 'branch_from', 'fork_from', 'parent_revision'):
                    if body.get(alias) is not None:
                        base_revision = body[alias]
                        break
            branch_label = body.get('branch_label')
            if isinstance(branch, dict):
                # 兼容 {branch: {base_revision, label}} 的一次性开分支并保存写法
                spec = object_fields(branch, (), optional=('id', 'base_revision', 'from_revision',
                                                            'branch_from', 'fork_from',
                                                            'parent_revision', 'label'))
                if base_revision is None:
                    for alias in ('base_revision', 'from_revision', 'branch_from',
                                   'fork_from', 'parent_revision'):
                        if spec.get(alias) is not None:
                            base_revision = spec[alias]
                            break
                if branch_label is None:
                    branch_label = spec.get('label')
                branch = spec.get('id')
            return result(app.save(key, body['selection'], body['expected'],
                                   branch=branch, base_revision=base_revision,
                                   branch_label=branch_label), 201)
        if mode == 'branches':
            body = object_fields(req.json(), ('base_revision',), optional=('label',))
            return result(app.open_branch(key, body['base_revision'], body.get('label')), 201)
        if mode == 'handoffs':
            body = object_fields(req.json(), ('revision',))
            return result(app.freeze(key, body['revision']), 201)
    raise MediaError('地址不存在', status=404)
