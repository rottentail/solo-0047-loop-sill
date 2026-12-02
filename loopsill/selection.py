from dataclasses import asdict, dataclass

from .clock import Clock
from .errors import MediaError, integer, object_fields
from .limits import MAX_OVERLAP, MAX_SECONDS


@dataclass(frozen=True)
class Selection:
    start: int
    end: int
    overlap: int
    offset: int

    def record(self):
        return asdict(self)


def parse_selection(capture, payload):
    object_fields(payload, ('start', 'end', 'overlap', 'offset'))
    max_frame = len(capture.video.frames)
    start = integer(payload['start'], '首格', 0, max_frame - 4)
    end = integer(payload['end'], '末端界线', start + 4, max_frame)
    overlap = integer(payload['overlap'], '交叠格数', 0, min(MAX_OVERLAP, (end - start - 2) // 2))
    limit = capture.audio.sample_rate * MAX_SECONDS
    offset = integer(payload['offset'], '拾音偏移', -limit, limit)
    return Selection(start, end, overlap, offset)


def coverage_report(capture, selection):
    """返回选区在给定偏移下映射到的来源样本区间与覆盖判定（不抛异常）。"""
    clock = source_clock(capture, selection.offset)
    first, last = clock.sample(selection.start), clock.sample(selection.end)
    total = capture.audio.frames
    reasons = []
    if first < 0:
        reasons.append(f'起点样本 {first} 早于拾音起点 0')
    if last > total:
        reasons.append(f'末端样本 {last} 超出拾音长度 {total}')
    return dict(first_sample=first, end_sample=last, audio_frames=total,
                fit=not reasons, slack_before=first, slack_after=total - last,
                reason='；'.join(reasons))


def interpret(capture, payload):
    selection = parse_selection(capture, payload)
    report = coverage_report(capture, selection)
    if not report['fit']:
        raise MediaError(
            f'拾音覆盖不足：所需样本 [{report["first_sample"]}, {report["end_sample"]})，'
            f'实际 [0, {report["audio_frames"]})', status=422)
    return selection


def source_clock(capture, offset):
    return Clock(capture.video.rate, capture.audio.sample_rate, offset)


def available(capture):
    clock = source_clock(capture, 0)
    end = max(i for i in range(len(capture.video.frames) + 1) if clock.sample(i) <= capture.audio.frames)
    if end < 4:
        return None
    return Selection(0, end, min(4, (end - 2) // 2), 0).record()
