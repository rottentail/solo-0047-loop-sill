from fractions import Fraction
from io import BytesIO
from types import SimpleNamespace
from zipfile import BadZipFile, ZIP_STORED, ZipFile
import json

from .errors import MediaError, integer, object_fields
from .handoff import BRIDGE_VERSION, MANIFEST, PICTURE, SCHEMA_VERSION, SOUND
from .identity import digest, identity, json_bytes, valid_id
from .limits import MAX_BUNDLE_BYTES, MAX_FRAMES
from .metrics import boundary
from .pcm import parse_wav
from .plan import make_plan
from .selection import interpret
from .y4m import parse_y4m


def read_members(blob):
    if len(blob) > MAX_BUNDLE_BYTES:
        raise MediaError('环带文件超过大小上限', status=413)
    try:
        with ZipFile(BytesIO(blob), 'r') as bundle:
            entries = bundle.infolist()
            if len(entries) != 3 or {i.filename for i in entries} != {MANIFEST, PICTURE, SOUND}:
                raise MediaError('环带成员集合不符')
            for item in entries:
                if item.compress_type != ZIP_STORED or item.flag_bits & 1 or item.file_size != item.compress_size:
                    raise MediaError('环带成员必须为未加密的存储成员')
            if sum(i.file_size for i in entries) > len(blob):
                raise MediaError('环带成员长度不符')
            if bundle.getinfo(MANIFEST).file_size > 64 * 1024:
                raise MediaError('环带清单过大')
            return {i.filename: bundle.read(i) for i in entries}
    except (BadZipFile, RuntimeError, OSError, NotImplementedError) as exc:
        raise MediaError('环带文件损坏或读取失败') from exc


def verify_handoff(blob):
    entries = read_members(blob)
    try:
        manifest = json.loads(entries[MANIFEST])
        if type(manifest) is not dict:
            raise MediaError('环带清单字段无效')
        version = manifest.get('version')
        if version == BRIDGE_VERSION:
            return verify_bridge(manifest, entries)
        if version != SCHEMA_VERSION:
            raise MediaError('环带版本或内容编号不符')
        object_fields(manifest, ('id', 'version', 'source', 'selection', 'revision', 'output', 'members'))
        manifest_id = manifest.pop('id')
        if identity(manifest) != manifest_id:
            raise MediaError('环带版本或内容编号不符')
        manifest['id'] = manifest_id
        if json_bytes(manifest) != entries[MANIFEST]:
            raise MediaError('环带清单未采用约定编码')
        integer(manifest['revision'], '接缝稿编号', 1, 2 ** 31 - 1)
        object_fields(manifest['members'], (PICTURE, SOUND))
        for name in (PICTURE, SOUND):
            receipt = manifest['members'][name]
            if receipt != dict(size=len(entries[name]), sha256=digest(entries[name])):
                raise MediaError(f'{name} 的字节摘要不符')
        video, audio = parse_y4m(entries[PICTURE], minimum=3), parse_wav(entries[SOUND])
        verify_facts(manifest, video, audio)
        return manifest, video, audio
    except (UnicodeError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise MediaError('环带清单字段无效') from exc
    except ValueError as exc:
        if isinstance(exc, MediaError):
            raise
        raise MediaError('环带清单字段无效') from exc


def verify_facts(manifest, video, audio):
    source = manifest['source']
    object_fields(source, ('id', 'video_sha256', 'audio_sha256', 'width', 'height', 'frame_count', 'fps',
                           'channels', 'sample_rate', 'sample_count'))
    source_id = identity([valid_id(source['video_sha256']), valid_id(source['audio_sha256'])])
    if source_id != source['id']:
        raise MediaError('来源配对编号不符')
    fps = [video.rate.numerator, video.rate.denominator]
    source_properties = (source['width'], source['height'], source['fps'], source['sample_rate'], source['channels'])
    if source_properties != (video.width, video.height, fps, audio.sample_rate, audio.channels):
        raise MediaError('成片解码事实与来源承诺不符')
    count = integer(source['frame_count'], '来源画格数', 4, MAX_FRAMES)
    audio_frames = integer(source['sample_count'], '来源样本数', 1, 30 * audio.sample_rate)
    capture = SimpleNamespace(video=SimpleNamespace(rate=Fraction(*fps), frames=range(count)),
                              audio=SimpleNamespace(sample_rate=audio.sample_rate, frames=audio_frames))
    selection = interpret(capture, manifest['selection'])
    plan = make_plan(capture, selection).record()
    after = boundary(video, audio, video.frames[0], video.frames[-1], 0, audio.frames)
    output = manifest['output']
    object_fields(output, ('id', 'plan', 'before', 'after', 'width', 'height', 'sample_rate', 'fps'))
    plan_matches = json_bytes(plan) == json_bytes(output['plan'])
    if not plan_matches or plan['frame_count'] != len(video.frames) or plan['sample_count'] != audio.frames:
        raise MediaError('成片画格或样本边界和清单不符')
    if (output['width'], output['height'], output['sample_rate'], output['fps']) != (video.width, video.height, audio.sample_rate, fps):
        raise MediaError('清单成片格式和解码结果不符')
    if output['id'] != identity([source_id, selection.record()]) or output['after'] != after:
        raise MediaError('成片编号或接缝读数不符')


def verify_bridge(manifest, entries):
    """接收端独立核对双源环带：来源、两处接点与交叠画格归属。"""
    object_fields(manifest, ('id', 'version', 'kind', 'sources', 'bridge', 'revision', 'output', 'members'))
    manifest_id = manifest.pop('id')
    if type(manifest['version']) is not int or manifest['version'] != BRIDGE_VERSION:
        raise MediaError('环带版本或内容编号不符')
    if manifest['kind'] != 'bridge':
        raise MediaError('环带类型不符')
    if identity(manifest) != manifest_id:
        raise MediaError('环带版本或内容编号不符')
    manifest['id'] = manifest_id
    if json_bytes(manifest) != entries[MANIFEST]:
        raise MediaError('环带清单未采用约定编码')
    integer(manifest['revision'], '接缝稿编号', 1, 2 ** 31 - 1)
    object_fields(manifest['members'], (PICTURE, SOUND))
    for name in (PICTURE, SOUND):
        receipt = manifest['members'][name]
        if receipt != dict(size=len(entries[name]), sha256=digest(entries[name])):
            raise MediaError(f'{name} 的字节摘要不符')
    video, audio = parse_y4m(entries[PICTURE], minimum=3), parse_wav(entries[SOUND])
    sources = manifest['sources']
    if not isinstance(sources, list) or len(sources) != 2:
        raise MediaError('桥接须声明两组来源')
    for source in sources:
        object_fields(source, ('id', 'video_sha256', 'audio_sha256', 'width', 'height', 'frame_count', 'fps',
                               'channels', 'sample_rate', 'sample_count'))
        if identity([valid_id(source['video_sha256']), valid_id(source['audio_sha256'])]) != source['id']:
            raise MediaError('来源配对编号不符')
        if source['channels'] not in (1, 2):
            raise MediaError('来源声道规格无效')
        if not 1 <= source['sample_rate'] <= 48000:
            raise MediaError('来源采样率无效')
    first, second = sources
    geometry = (video.width, video.height, video.rate.numerator, video.rate.denominator)
    if geometry != (first['width'], first['height']) + tuple(first['fps']):
        raise MediaError('成片解码事实与第一组来源承诺不符')
    if geometry != (second['width'], second['height']) + tuple(second['fps']):
        raise MediaError('两组来源的画格大小或标称帧率不同')
    spec = manifest['bridge']
    object_fields(spec, ('kind', 'overlap', 'sample_rate', 'channels', 'pieces'))
    if spec['kind'] != 'bridge':
        raise MediaError('桥接说明类型不符')
    pieces = spec['pieces']
    if not isinstance(pieces, list) or len(pieces) != 2:
        raise MediaError('桥接须给出两组来源片段')
    output = manifest['output']
    object_fields(output, ('id', 'plan', 'before', 'after', 'width', 'height', 'sample_rate', 'fps'))
    overlap = integer(spec['overlap'], '交叠格数', 0, 32)
    plan = output['plan']
    object_fields(plan, ('kind', 'frame_count', 'sample_count', 'overlap', 'boundaries',
                         'frame_seconds', 'junctions', 'frames'))
    if plan['kind'] != 'bridge' or plan['overlap'] != overlap:
        raise MediaError('成片计划与桥接说明不符')
    frame_count = integer(plan['frame_count'], '成片画格数', 3, MAX_FRAMES * 2)
    if frame_count != len(video.frames):
        raise MediaError('成片画格数与解码结果不符')
    if integer(plan['sample_count'], '成片样本数', 1, 30 * audio.sample_rate) != audio.frames:
        raise MediaError('成片样本边界和清单不符')
    from .clock import Clock
    boundaries = Clock(video.rate, audio.sample_rate).boundaries(frame_count)
    if plan['boundaries'] != list(boundaries):
        raise MediaError('成片音频边界未按绝对画格时钟推导')
    if spec['sample_rate'] != audio.sample_rate or spec['channels'] != audio.channels:
        raise MediaError('桥接音频规格与成片不符')
    if spec['sample_rate'] != max(source['sample_rate'] for source in sources):
        raise MediaError('桥接采样率须取两组来源较大者')
    if spec['channels'] != max(source['channels'] for source in sources):
        raise MediaError('桥接声道数须取两组来源较大者')
    if (output['width'], output['height'], output['sample_rate'], output['fps']) != (
            video.width, video.height, audio.sample_rate, [video.rate.numerator, video.rate.denominator]):
        raise MediaError('清单成片格式和解码结果不符')
    frames = plan['frames']
    if not isinstance(frames, list) or len(frames) != frame_count:
        raise MediaError('成片计划缺少逐格来源映射')
    _verify_origins(frames, pieces, overlap)
    junctions = plan['junctions']
    if not isinstance(junctions, list) or len(junctions) != 2:
        raise MediaError('桥接须记录两个接点')
    for junction in junctions:
        object_fields(junction, ('index', 'kind', 'tail_piece', 'head_piece', 'tail_frame', 'head_frame', 'sample'))
    if junctions[0]['kind'] != 'ab' or junctions[1]['kind'] != 'ba':
        raise MediaError('接点次序须为先 A 到 B 再 B 到 A')
    for junction in junctions:
        if junction['sample'] != boundaries[junction['index']]:
            raise MediaError('接点样本位置未按输出画格边界推导')
    if junctions[1]['index'] != (frame_count - overlap) % frame_count:
        raise MediaError('回环接点须收束在整圈末尾')
    if junctions[0]['index'] != (pieces[0]['end'] - pieces[0]['start']) - 2 * overlap:
        raise MediaError('内部接点位置与第一组片段不符')
    if frame_count != ((pieces[0]['end'] - pieces[0]['start']) + (pieces[1]['end'] - pieces[1]['start'])
                       - 2 * overlap):
        raise MediaError('成片画格数与两段来源片段不符')
    for junction, piece in ((junctions[0], pieces[0]), (junctions[1], pieces[1])):
        if junction['tail_frame'] != piece['end'] - 1:
            raise MediaError('接点尾帧与来源片段不符')
    if junctions[0]['head_frame'] != pieces[1]['start'] or junctions[1]['head_frame'] != pieces[0]['start']:
        raise MediaError('接点头帧与来源片段不符')
    before = output['before']
    object_fields(before, ('ab', 'ba'))
    from .clock import Clock
    clocks = [Clock(video.rate, source['sample_rate'], piece['offset'])
              for source, piece in zip(sources, pieces)]
    for kind, junction in (('ab', junctions[0]), ('ba', junctions[1])):
        evidence = dict(before[kind], _sources=sources, _clocks=clocks)
        _verify_junction_source(evidence, junction, pieces)
    if not isinstance(output['after'], dict) or set(output['after']) != {'loop', 'junctions'}:
        raise MediaError('成片接点证据不完整')
    _verify_after(output['after'], plan, overlap, audio)
    if output['id'] != identity([first['id'], second['id'], spec]):
        raise MediaError('成片编号与两组来源不符')
    return manifest, video, audio



def _verify_junction_source(evidence, junction, pieces):
    sources = evidence.pop('_sources')
    clocks = evidence.pop('_clocks')
    object_fields(evidence, ('kind', 'output_frame', 'tail', 'head', 'luma', 'channels', 'window_samples'))
    if evidence['kind'] != junction['kind'] or evidence['output_frame'] != junction['index']:
        raise MediaError('接点证据与计划位置不符')
    for side, piece_key in (('tail', 'tail'), ('head', 'head')):
        record = evidence[side]
        object_fields(record, ('capture', 'frame', 'first_sample', 'last_sample'))
        index = junction['tail_piece'] if side == 'tail' else junction['head_piece']
        source = sources[index]
        if record['capture'] != source['id']:
            raise MediaError(f'接点 {side} 的来源编号不符')
        if record['frame'] != junction[piece_key + '_frame']:
            raise MediaError(f'接点 {side} 的来源画格不符')
        clock = clocks[index]
        first = clock.sample(record['frame'])
        last = clock.sample(record['frame'] + 1) - 1
        if (record['first_sample'], record['last_sample']) != (first, last):
            raise MediaError(f'接点 {side} 的拾音边界未按来源偏移推导')
        if first < 0 or last >= source['sample_count']:
            raise MediaError(f'接点 {side} 的拾音区间越过来源覆盖')
    if not isinstance(evidence['channels'], list) or not evidence['channels']:
        raise MediaError('接点缺少逐声道读数')
    if len(evidence['channels']) > max(source['channels'] for source in sources):
        raise MediaError('接点声道数超过来源规格')
    for channel in evidence['channels']:
        object_fields(channel, ('jump', 'window_rms', 'tail_marker', 'head_marker'))


def _verify_origins(frames, pieces, overlap):
    for frame in frames:
        object_fields(frame, ('origins',))
        origins = frame['origins']
        if not isinstance(origins, list) or not 1 <= len(origins) <= 2:
            raise MediaError('逐格来源映射无效')
        for origin in origins:
            object_fields(origin, ('capture', 'piece', 'frame', 'weight'))
            if type(origin['piece']) is not int or origin['piece'] not in (0, 1):
                raise MediaError('来源组编号无效')
            if origin['capture'] != pieces[origin['piece']]['capture']:
                raise MediaError('来源画格所属素材与片段声明不符')
            piece = pieces[origin['piece']]
            if (type(origin['frame']) is not int
                    or not piece['start'] <= origin['frame'] < piece['end']):
                raise MediaError('来源画格不在所声明片段内')
            if origin['frame'] >= MAX_FRAMES:
                raise MediaError('来源画格编号越界')
            weight = origin['weight']
            if (not isinstance(weight, list) or len(weight) != 2
                    or not all(type(value) is int for value in weight)
                    or weight[0] <= 0 or weight[1] <= 0 or weight[0] > weight[1]):
                raise MediaError('交叠权重须为两端非零的有理权重')
    if not overlap:
        return
    for junction_index in (pieces[0]['end'] - pieces[0]['start'] - 2 * overlap,
                           (len(frames) - overlap) % len(frames)):
        if junction_index < 0:
            continue
        if junction_index + overlap - 1 >= len(frames):
            raise MediaError('交叠段越过整圈末尾')
        for offset_index in (junction_index, junction_index + overlap - 1):
            if len(frames[offset_index]['origins']) != 2:
                raise MediaError('接边画格须同时保有两组来源')


def _verify_after(after, plan, overlap, audio):
    rows = after['junctions']
    if not isinstance(rows, list) or len(rows) != 2:
        raise MediaError('成片接点读数不完整')
    for row, junction in zip(rows, plan['junctions']):
        object_fields(row, ('kind', 'output_frame', 'luma', 'channels', 'window_samples',
                            'boundary_sample', 'marker'))
        if row['kind'] != junction['kind']:
            raise MediaError('成片接点读数次序不符')
        marker = row['marker']
        object_fields(marker, ('kind', 'output_frame', 'output_sample', 'overlap', 'sources',
                               'tail', 'head', 'nonzero', 'first_weight', 'final_weight'))
        for side in ('tail', 'head'):
            object_fields(marker[side], ('capture', 'first_frame', 'marker_frame', 'marker_sample',
                                         'output_frame', 'weight'))
            if marker[side]['marker_frame'] != junction[side + '_frame']:
                raise MediaError(f'交叠 {side} 的末尾标记画格与接点不符')
            if marker[side]['marker_sample'] < 0 or marker[side]['marker_sample'] >= 2 ** 31:
                raise MediaError(f'交叠 {side} 的末尾标记样本无效')
            if marker[side]['weight'][0] <= 0:
                raise MediaError('交叠末尾标记的权重不能归零')
        if not marker['nonzero'] or min(marker['first_weight'][0], marker['final_weight'][0]) <= 0:
            raise MediaError('交叠不能吞掉任一段自己的末尾标记')
        for source in marker['sources']:
            object_fields(source, ('piece', 'capture', 'frame', 'weight'))
            if source['weight'][0] <= 0 or source['weight'][1] <= 0:
                raise MediaError('交叠来源权重须保持非零')
        if marker['kind'] != junction['kind'] or marker['output_frame'] != junction['index']:
            raise MediaError('交叠标记与接点不符')
        count = len(plan['frames'])
        first_origins = plan['frames'][junction['index']]['origins']
        last_origins = plan['frames'][min(junction['index'] + overlap - 1, count - 1)]['origins']
        for origin in first_origins + last_origins:
            if origin['weight'][0] <= 0:
                raise MediaError('计划里的交叠权重不能归零')
        if marker['first_weight'] != first_origins[0]['weight']:
            raise MediaError('首个交叠画格的权重与计划不符')
        if marker['final_weight'] != last_origins[0]['weight']:
            raise MediaError('末个交叠画格的权重与计划不符')
        if marker['tail']['output_frame'] != ((junction['index'] + overlap - 1) if overlap
                                              else (junction['index'] - 1) % count):
            raise MediaError('先出段的末尾记号位置不符')
        if marker['head']['output_frame'] != junction['index'] % count:
            raise MediaError('接入段的首记号位置不符')
    loop = after['loop']
    object_fields(loop, ('luma', 'channels', 'window_samples'))
    if not loop['channels'] or len(loop['channels']) != audio.channels:
        raise MediaError('整圈接点声道数与成片不符')
