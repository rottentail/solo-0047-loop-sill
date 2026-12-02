"""双源桥接：把一组素材的尾段接到另一组的开场，再回到第一组开头。

一整圈由两块素材交替输出，形成两个接点：

* ``ab``：第一组（原摆灯）尾段接第二组（新拍画面）开场；
* ``ba``：第二组尾端回到第一组开头，收束整圈。

每个输出画格都记录来源映射（来源编号、来源画格、混合权重）。交叠画格
同时保留两侧来源，最外侧交叠格的权重也不会归零，因此任何一段自己的末
记号都不会被接边短音或叠化吞掉。接收方只凭封包清单即可回答某个画格
属于哪组来源，也可以按来源重算交叠样本。
"""

from array import array
from dataclasses import dataclass
from fractions import Fraction

from .clock import Clock, nearest
from .errors import MediaError, integer, object_fields
from .identity import identity
from .limits import MAX_OVERLAP, MAX_SECONDS
from .metrics import luma_difference
from .pcm import Audio
from .selection import source_clock
from .sound import sample_from_span

KIND = 'bridge'
WINDOW_SECONDS = Fraction(1, 100)


@dataclass(frozen=True)
class Piece:
    capture_id: str
    start: int
    end: int
    offset: int

    @property
    def length(self):
        return self.end - self.start

    def record(self):
        return dict(capture=self.capture_id, start=self.start, end=self.end, offset=self.offset)


@dataclass(frozen=True)
class BridgeSpec:
    pieces: tuple[Piece, Piece]
    overlap: int
    sample_rate: int
    channels: int

    def record(self):
        return dict(kind=KIND, overlap=self.overlap, sample_rate=self.sample_rate,
                    channels=self.channels, pieces=[piece.record() for piece in self.pieces])


@dataclass(frozen=True)
class Origin:
    piece: int
    frame: int
    weight: int = 1
    scale: int = 1

    def record(self, spec):
        return dict(capture=spec.pieces[self.piece].capture_id, piece=self.piece,
                    frame=self.frame, weight=[self.weight, self.scale])


@dataclass(frozen=True)
class BridgeShot:
    origins: tuple[Origin, ...]


@dataclass(frozen=True)
class Junction:
    index: int                 # 交叠段起始输出画格
    kind: str                  # 'ab' 或 'ba'
    tail_piece: int
    head_piece: int
    tail_frame: int
    head_frame: int

    def record(self):
        return dict(index=self.index, kind=self.kind, tail_piece=self.tail_piece,
                    head_piece=self.head_piece, tail_frame=self.tail_frame, head_frame=self.head_frame)


@dataclass(frozen=True)
class BridgePlan:
    shots: tuple[BridgeShot, ...]
    junctions: tuple[Junction, Junction]
    spec: BridgeSpec
    sources: tuple[Clock, Clock]
    output: Clock

    def record(self):
        bounds = self.output.boundaries(len(self.shots))
        junction_records = [junction.record() for junction in self.junctions]
        for record in junction_records:
            record['sample'] = bounds[record['index']]
        return dict(kind=KIND, frame_count=len(self.shots), sample_count=bounds[-1], overlap=self.spec.overlap,
                    boundaries=bounds, frame_seconds=_duration(self.output.rate, len(self.shots)),
                    junctions=junction_records,
                    frames=[dict(origins=[origin.record(self.spec) for origin in shot.origins])
                            for shot in self.shots])


def _duration(rate, frames):
    value = Fraction(frames, 1) / rate
    return [value.numerator, value.denominator]


def _common(primary, second):
    if (primary.video.width, primary.video.height) != (second.video.width, second.video.height):
        raise MediaError('桥接素材的画格大小须相同')
    if primary.video.rate != second.video.rate:
        raise MediaError('桥接素材的标称帧率须相同')
    return (max(primary.audio.sample_rate, second.audio.sample_rate),
            max(primary.audio.channels, second.audio.channels))


def _piece(capture, raw, name, overlap):
    object_fields(raw, ('capture', 'start', 'end', 'offset'))
    if raw['capture'] != capture.id:
        raise MediaError(f'{name}的来源编号与路径不符')
    start = integer(raw['start'], f'{name}首格', 0, len(capture.video.frames) - 1)
    end = integer(raw['end'], f'{name}末端界线', start + 1, len(capture.video.frames))
    limit = capture.audio.sample_rate * MAX_SECONDS
    offset = integer(raw['offset'], f'{name}拾音偏移', -limit, limit)
    clock = source_clock(capture, offset)
    first, last = clock.sample(start), clock.sample(end)
    if first < 0 or last > capture.audio.frames:
        raise MediaError(f'{name}的拾音覆盖不足：所需样本 [{first}, {last})，'
                         f'实际 [0, {capture.audio.frames})', status=422)
    if end - start < 2 * overlap + 2:
        raise MediaError(f'{name}在交叠 {overlap} 格后须至少保留两格直通画面')
    return Piece(capture.id, start, end, offset)


def interpret_bridge(primary, second, payload):
    object_fields(payload, ('second', 'pieces', 'overlap'), ('kind',))
    if payload.get('kind', KIND) != KIND:
        raise MediaError('桥接说明的 kind 须为 bridge')
    if payload['second'] != second.id:
        raise MediaError('第二组素材编号与请求不符')
    sample_rate, channels = _common(primary, second)
    pieces = payload['pieces']
    if not isinstance(pieces, list) or len(pieces) != 2:
        raise MediaError('桥接须给出两组来源片段')
    overlap = integer(payload['overlap'], '交叠格数', 0, MAX_OVERLAP)
    left = _piece(primary, pieces[0], '第一组片段', overlap)
    right = _piece(second, pieces[1], '第二组片段', overlap)
    return BridgeSpec((left, right), overlap, sample_rate, channels)


def load_bridge_spec(primary, second, record):
    """从已保存的桥接稿重建说明，并复核来源与媒体仍一致。"""
    object_fields(record, ('kind', 'overlap', 'sample_rate', 'channels', 'pieces'))
    if record['kind'] != KIND:
        raise MediaError('桥接稿类型不符')
    spec = interpret_bridge(primary, second, dict(kind=record['kind'], second=second.id,
                                                  overlap=record['overlap'], pieces=record['pieces']))
    if (record['sample_rate'], record['channels']) != (spec.sample_rate, spec.channels):
        raise MediaError('桥接稿的音频规格与素材不符')
    return spec


def make_bridge_plan(primary, second, spec):
    width = spec.overlap
    left, right = spec.pieces
    direct_left = tuple(BridgeShot((Origin(0, frame),))
                        for frame in range(left.start + width, left.end - width))
    blend_ab = tuple(BridgeShot((Origin(0, left.end - width + i, 2 * width - (2 * i + 1), 2 * width),
                                Origin(1, right.start + i, 2 * i + 1, 2 * width)))
                     for i in range(width))
    direct_right = tuple(BridgeShot((Origin(1, frame),))
                         for frame in range(right.start + width, right.end - width))
    blend_ba = tuple(BridgeShot((Origin(1, right.end - width + i, 2 * width - (2 * i + 1), 2 * width),
                                Origin(0, left.start + i, 2 * i + 1, 2 * width)))
                     for i in range(width))
    shots = direct_left + blend_ab + direct_right + blend_ba
    ab_index = len(direct_left)
    ba_index = (len(direct_left) + width + len(direct_right)) % len(shots)
    junctions = (Junction(ab_index, 'ab', 0, 1, left.end - 1, right.start),
                 Junction(ba_index, 'ba', 1, 0, right.end - 1, left.start))
    return BridgePlan(shots, junctions, spec,
                      (source_clock(primary, left.offset), source_clock(second, right.offset)),
                      Clock(primary.video.rate, spec.sample_rate))


def junction_markers(plan, junction):
    """每个接点自己的来源与末尾记号；交叠两侧权重都保持非零。

    ``tail`` 块记录先出段落在交叠末端的最终画格与最终样本，``head`` 块记录
    接入段落在交叠开端的首画格与首样本。两者都带输出画格与权重，接收方
    可独立确认自己的末尾记号没有被接边短音或叠化吞掉。
    """
    overlap = plan.spec.overlap
    count = len(plan.shots)
    tail_piece = plan.spec.pieces[junction.tail_piece]
    head_piece = plan.spec.pieces[junction.head_piece]
    tail_clock, head_clock = plan.sources[junction.tail_piece], plan.sources[junction.head_piece]
    tail_output = junction.index + overlap - 1 if overlap else (junction.index - 1) % count
    tail_output %= count
    head_output = junction.index % count
    tail_frame = plan.shots[tail_output].origins
    head_frame = plan.shots[head_output].origins
    def marks(origins, piece, fallback_frame):
        for origin in origins:
            if origin.piece == piece:
                return [origin.weight, origin.scale], origin.frame
        return [1, 1], fallback_frame
    tail_weight, tail_origin = marks(tail_frame, junction.tail_piece, junction.tail_frame)
    head_weight, head_origin = marks(head_frame, junction.head_piece, junction.head_frame)
    return dict(
        kind=junction.kind, output_frame=junction.index, output_sample=plan.output.sample(junction.index),
        overlap=overlap, sources=[dict(piece=origin.piece,
                                       capture=plan.spec.pieces[origin.piece].capture_id,
                                       frame=origin.frame, weight=[origin.weight, origin.scale])
                                  for origin in head_frame],
        tail=dict(capture=tail_piece.capture_id, first_frame=tail_piece.start,
                  marker_frame=tail_origin, marker_sample=tail_clock.sample(tail_piece.end) - 1,
                  output_frame=tail_output, weight=tail_weight),
        head=dict(capture=head_piece.capture_id, first_frame=head_piece.start,
                  marker_frame=head_origin, marker_sample=head_clock.sample(head_piece.start),
                  output_frame=head_output, weight=head_weight),
        nonzero=tail_weight[0] > 0 and head_weight[0] > 0,
        first_weight=[head_frame[0].weight, head_frame[0].scale],
        final_weight=[tail_frame[0].weight, tail_frame[0].scale])


def _sample(audio, index, channel):
    source_channel = 0 if audio.channels == 1 else channel
    index = min(max(index, 0), audio.frames - 1)
    return audio.sample(index, source_channel)


def _before_window(audio, end, width, channel):
    return [_sample(audio, end - width + i, channel) for i in range(width)]


def _after_window(audio, start, width, channel):
    return [_sample(audio, start + i, channel) for i in range(width)]


def _compare(left, right):
    if not left or not right:
        return dict(jump=0, window_rms=0)
    jump = abs(left[-1] - right[0]) / 65535
    rms = (sum((a - b) ** 2 for a, b in zip(left, right)) / min(len(left), len(right))) ** .5 / 65535
    return dict(jump=jump, window_rms=rms)


def junction_evidence(tail_capture, head_capture, tail_frame, head_frame, tail_clock, head_clock,
                      channels, sample_rate):
    """接点两侧自己的可听证据：亮度差、逐声道跳变与 10 毫秒窗口差。"""
    span = min(tail_clock.sample(tail_frame + 1) - tail_clock.sample(tail_frame),
               head_clock.sample(head_frame + 1) - head_clock.sample(head_frame))
    width = max(1, min(int(sample_rate * WINDOW_SECONDS), span))
    tail_end = tail_clock.sample(tail_frame + 1)
    head_start = head_clock.sample(head_frame)
    rows = []
    for channel in range(channels):
        left = _before_window(tail_capture.audio, tail_end, width, channel)
        right = _after_window(head_capture.audio, head_start, width, channel)
        row = _compare(left, right)
        row['tail_marker'] = _sample(tail_capture.audio, tail_end - 1, channel) / 65535
        row['head_marker'] = _sample(head_capture.audio, head_start, channel) / 65535
        rows.append(row)
    return dict(luma=luma_difference(tail_capture.video.frames[tail_frame],
                                     head_capture.video.frames[head_frame],
                                     tail_capture.video.width, tail_capture.video.height),
                channels=rows, window_samples=width)


def source_junctions(primary, second, spec):
    """两个接点各自的来源身份、来源画格/样本与未处理读数。"""
    left, right = spec.pieces
    clocks = (source_clock(primary, left.offset), source_clock(second, right.offset))
    rows = {}
    for junction in make_bridge_plan(primary, second, spec).junctions:
        tail_capture, head_capture = ((primary, second) if junction.kind == 'ab' else (second, primary))
        tail_clock, head_clock = clocks[junction.tail_piece], clocks[junction.head_piece]
        evidence = junction_evidence(tail_capture, head_capture, junction.tail_frame, junction.head_frame,
                                     tail_clock, head_clock, spec.channels, spec.sample_rate)
        evidence.update(
            kind=junction.kind, output_frame=junction.index,
            tail=dict(capture=tail_capture.id, frame=junction.tail_frame,
                      first_sample=tail_clock.sample(junction.tail_frame),
                      last_sample=tail_clock.sample(junction.tail_frame + 1) - 1),
            head=dict(capture=head_capture.id, frame=junction.head_frame,
                      first_sample=head_clock.sample(junction.head_frame),
                      last_sample=head_clock.sample(junction.head_frame + 1) - 1))
        rows[junction.kind] = evidence
    return rows


def after_evidence(plan, picture, audio, width, height):
    """成片事实：在每个接点的输出边界重算读数，并复核来源记号仍非零。"""
    count = len(picture)
    window = max(1, min(int(audio.sample_rate * WINDOW_SECONDS), audio.frames))
    rows = []
    for junction in plan.junctions:
        boundary_index = junction.index + plan.spec.overlap
        last_frame = min(boundary_index - 1, count - 1)
        first_frame = boundary_index % count
        boundary_sample = plan.output.sample(boundary_index) % audio.frames
        rows.append(dict(kind=junction.kind, output_frame=junction.index,
                         luma=luma_difference(picture[last_frame], picture[first_frame], width, height),
                         window_samples=window, boundary_sample=boundary_sample,
                         channels=[_compare(_before_window(audio, boundary_sample, window, channel),
                                            _after_window(audio, boundary_sample, window, channel))
                                   for channel in range(audio.channels)],
                         marker=junction_markers(plan, junction)))
    closed = dict(luma=luma_difference(picture[-1], picture[0], width, height), window_samples=window,
                  channels=[_compare(_before_window(audio, audio.frames, window, channel),
                                     _after_window(audio, 0, window, channel))
                            for channel in range(audio.channels)])
    return dict(loop=closed, junctions=rows)


def _source_channel(audio, channel):
    return 0 if audio.channels == 1 else channel


def render_picture(primary, second, plan):
    sources = (primary.video, second.video)
    for shot in plan.shots:
        if len(shot.origins) == 1:
            origin = shot.origins[0]
            yield sources[origin.piece].frames[origin.frame]
            continue
        left, right = shot.origins
        first = sources[left.piece].frames[left.frame]
        other = sources[right.piece].frames[right.frame]
        yield bytes(nearest(a * (left.scale - right.weight) + b * right.weight, left.scale)
                    for a, b in zip(first, other))


def render_sound(primary, second, plan):
    sources = (primary.audio, second.audio)
    samples = array('h')
    for index, shot in enumerate(plan.shots):
        first, last = plan.output.span(index)
        length = last - first
        if len(shot.origins) == 1:
            origin = shot.origins[0]
            audio = sources[origin.piece]
            span = plan.sources[origin.piece].span(origin.frame)
            for channel in range(plan.spec.channels):
                source_channel = _source_channel(audio, channel)
                for position in range(length):
                    samples.append(sample_from_span(audio, span, position, length, source_channel))
            continue
        for position in range(length):
            for channel in range(plan.spec.channels):
                total = 0
                for origin in shot.origins:
                    audio = sources[origin.piece]
                    span = plan.sources[origin.piece].span(origin.frame)
                    value = sample_from_span(audio, span, position, length, _source_channel(audio, channel))
                    total += value * origin.weight
                samples.append(nearest(total, shot.origins[0].scale))
    return Audio(plan.spec.sample_rate, plan.spec.channels, samples)


def render_output(primary, second, plan):
    picture = tuple(render_picture(primary, second, plan))
    audio = render_sound(primary, second, plan)
    return picture, audio


def bridge_key(primary, second, spec):
    return identity([primary.id, second.id, spec.record()])


def frame_origins(manifest, index):
    frames = manifest['output']['plan']['frames']
    integer(index, '输出画格', 0, len(frames) - 1)
    return frames[index]['origins']


def junction_at(manifest, index):
    """接收方查询某画格所属的接点；直通画格返回空列表。"""
    plan = manifest['output']['plan']
    integer(index, '输出画格', 0, plan['frame_count'] - 1)
    overlap = plan['overlap']
    return [junction for junction in plan['junctions']
            if junction['index'] <= index < junction['index'] + overlap]
