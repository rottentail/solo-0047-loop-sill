"""把回录与封存环带逐格对照，定位空闲、跑相位、漏格与整圈位移。

分析只用回录的公开输入（``recording.y4m``、``recording.wav``、``log.json``）与
封存环带。``truth.json`` 不参与分析，只在演练里交叉核对结论。

判定口径：

1. 每格回录画面压成 8×8 亮度签名，与环带每格比对，取最近者。
2. 若最近距离明显偏高，记为无对应格（例如空闲段、遮挡或黑场）。
3. 内容段内，相位每格应恰好前移一格；距离并列的格记为纹理歧义，先单独标注。
4. 不前进（重复一格）或前进多于一格（漏格）的相邻对，给出可定位的回录格、
   环带格与样本区间。
5. 整圈位移与零位移在内容上完全等价，永远标为未决；只有逐格外部时间证据
   （探灯脉冲、放映机日志、带时间码的录制）才能定论。
"""

from dataclasses import dataclass
from fractions import Fraction

from .clock import nearest
from .errors import MediaError
from .metrics import boundary
from .offline import open_handoff
from .recordings import load_recording

GRID = 8
PICTURE_MARGIN = 1.0
CONTENT_LIMIT = 4.0
ENVELOPE_BINS = 32
ENVELOPE_MARGIN = 40.0


@dataclass(frozen=True)
class Anchor:
    """环带逐格签名、逐格拾音包络与逐格样本边界。"""

    pictures: tuple
    envelopes: tuple
    boundaries: tuple
    width: int
    height: int


def luma_signature(frame, width, height):
    cells = []
    for gy in range(GRID):
        y0 = gy * height // GRID
        y1 = max(y0 + 1, (gy + 1) * height // GRID)
        for gx in range(GRID):
            x0 = gx * width // GRID
            x1 = max(x0 + 1, (gx + 1) * width // GRID)
            total = 0
            count = 0
            for y in range(y0, y1):
                row = y * width
                for x in range(x0, x1):
                    total += frame[row + x]
                    count += 1
            cells.append(total / count)
    return tuple(cells)


def signature_distance(left, right):
    return sum(abs(a - b) for a, b in zip(left, right)) / len(left)


def audio_envelope(audio, first, last, bins=ENVELOPE_BINS):
    first = max(0, min(first, audio.frames))
    last = max(first, min(last, audio.frames))
    width = last - first
    values = []
    if width <= 0:
        return tuple([0.0] * bins)
    bins = max(1, min(bins, width))
    for bucket in range(bins):
        low = first + bucket * width // bins
        high = first + (bucket + 1) * width // bins
        total = 0
        count = 0
        for index in range(low, high):
            total += sum(abs(audio.pcm[index * audio.channels + channel])
                         for channel in range(audio.channels))
            count += 1
        values.append(total / max(1, count * audio.channels))
    return tuple(values)


def envelope_distance(left, right):
    return sum(abs(a - b) for a, b in zip(left, right)) / len(left)


def frame_boundaries(rate, sample_rate, count):
    span = Fraction(sample_rate) / rate
    return tuple(nearest(index * span.numerator, span.denominator) for index in range(count + 1))


def build_anchor(video, audio):
    boundaries = frame_boundaries(video.rate, audio.sample_rate, len(video.frames))
    pictures = tuple(luma_signature(frame, video.width, video.height) for frame in video.frames)
    envelopes = tuple(audio_envelope(audio, boundaries[index], boundaries[index + 1])
                      for index in range(len(video.frames)))
    return Anchor(pictures, envelopes, boundaries, video.width, video.height)


def best_match(anchor, signature, envelope=None):
    """返回最近环带格、最小签名距离、候选格，以及是否仍需外部证据。

    画面距离并列时比较该格拾音包络；包络也并列则返回 unsure=True，
    该格的相位按未决处理，不参与事件定位。
    """
    scores = [signature_distance(signature, item) for item in anchor.pictures]
    best = min(scores)
    candidates = [index for index, value in enumerate(scores) if value <= best + PICTURE_MARGIN]
    if len(candidates) == 1:
        return candidates[0], best, candidates, False
    if envelope is not None:
        ranked = sorted((envelope_distance(envelope, anchor.envelopes[index]), index) for index in candidates)
        first, second = ranked[0], ranked[1]
        if second[0] - first[0] > ENVELOPE_MARGIN:
            return first[1], best, candidates, False
    return candidates[0], best, candidates, True


def typical_distance(items, measure):
    count = len(items)
    return sum(measure(items[index], items[other]) for index in range(count)
               for other in range(index + 1, count)) / max(1, count * (count - 1) / 2)


def texture_period(anchor, limit=0.45):
    """环带画面或拾音自身明显短于整圈的近似重复周期。"""
    found = {}
    for name, items, measure in (('picture', anchor.pictures, signature_distance),
                                 ('sound', anchor.envelopes, envelope_distance)):
        typical = typical_distance(items, measure)
        best = None
        # 相邻格天然最相似，只寻找至少隔 6 格、且明显低于典型距离的周期。
        for lag in range(6, len(items) - 1):
            mean = sum(measure(items[index], items[index + lag])
                       for index in range(len(items) - lag)) / (len(items) - lag)
            if typical > 0 and mean <= typical * limit and (best is None or mean < best[1]):
                best = (lag, mean)
        found[name] = dict(lag=best[0], ratio=round(best[1] / typical, 3)) if best else None
    return found


def analyse(bundle, directory):
    manifest, video, audio = open_handoff(bundle)
    recording_video, recording_audio, log = load_recording(directory)
    if (recording_video.width, recording_video.height) != (video.width, video.height):
        raise MediaError('回录画面尺寸与环带不符')
    if (recording_audio.sample_rate, recording_audio.channels) != (audio.sample_rate, audio.channels):
        raise MediaError('回录拾音格式与环带不符')
    if recording_video.rate != video.rate:
        raise MediaError('回录帧率与环带不符')

    anchor = build_anchor(video, audio)
    cycle = len(video.frames)
    count = len(recording_video.frames)
    boundaries = frame_boundaries(recording_video.rate, recording_audio.sample_rate, count)

    matched = []
    ambiguous = []
    for index in range(count):
        signature = luma_signature(recording_video.frames[index], recording_video.width, recording_video.height)
        envelope = audio_envelope(recording_audio, boundaries[index], boundaries[index + 1])
        frame, distance, candidates, unsure = best_match(anchor, signature, envelope)
        # located 表示画面确有环带对应格；cycle 仅在纹理歧义已决胜时给出。
        located = distance <= CONTENT_LIMIT
        if located and len(candidates) > 1:
            ambiguous.append(dict(frame=index, candidates=candidates, unsure=unsure))
        matched.append(dict(frame=index, located=located, cycle=frame if located and not unsure else None,
                            distance=distance, candidates=candidates if located else []))
    if not any(item['located'] for item in matched):
        raise MediaError('回录与环带没有任何可用对应格')

    # 空闲段在内容之前，内容段之后是收尾；按“首/末个环带对应格”界定。
    usable = [index for index, item in enumerate(matched) if item['located']]
    first, last = usable[0], usable[-1]
    idle_end = first
    events = []
    for index in range(first + 1, last + 1):
        previous, current = matched[index - 1]['cycle'], matched[index]['cycle']
        if previous is None or current is None:
            continue
        delta = (current - previous) % cycle
        if delta == 0:
            events.append(dict(kind='repeat', after=index - 1, at=index, cycle=current, delta=delta,
                               samples=[boundaries[index - 1], boundaries[index]],
                               note='同一格重复输出，内容相位未前移'))
        elif delta > 1:
            events.append(dict(kind='advance', after=index - 1, at=index, cycle=current, delta=delta,
                               samples=[boundaries[index - 1],
                                        min(boundaries[index + 1], recording_audio.frames)],
                               note=f'内容一次性前移 {delta} 格，若仅一处则为一格漏录'))
    # 内容段内能否逐格定位决定结论强度：纹理未决胜的格占比过半时不作事件结论。
    content = [item for item in matched[idle_end:last + 1] if item['located']]
    unresolved = sum(1 for item in content if item['cycle'] is None)
    if content and unresolved > len(content) / 2:
        verdict = 'indeterminate'
    elif any(event['kind'] == 'advance' for event in events):
        verdict = 'dropped-frame'
    elif events:
        verdict = 'drift'
    else:
        verdict = 'clean'

    span = Fraction(recording_audio.sample_rate) / recording_video.rate
    first_sample = nearest(idle_end * span.numerator, span.denominator)
    tail_samples = [min(boundaries[last + 1], recording_audio.frames), recording_audio.frames]
    cycle_samples = nearest(Fraction(cycle) * span.numerator, span.denominator)
    idle_seconds = float(Fraction(first_sample) / recording_audio.sample_rate)
    content_seconds = float(Fraction(boundaries[last + 1] - first_sample) / recording_audio.sample_rate)
    tail_seconds = float(Fraction(recording_audio.frames - tail_samples[0]) / recording_audio.sample_rate)

    return dict(
        cycle=dict(id=manifest['id'], frames=cycle, samples=audio.frames,
                   fps=[video.rate.numerator, video.rate.denominator], sample_rate=audio.sample_rate,
                   channels=audio.channels, cycle_samples=cycle_samples),
        recording=dict(kind=log['kind'], label=log['label'], started_at=log['started_at'],
                       ended_at=log['ended_at'], frames=count, samples=recording_audio.frames,
                       fps=[recording_video.rate.numerator, recording_video.rate.denominator]),
        intervals=dict(
            idle=dict(frames=[0, idle_end], samples=[0, first_sample], seconds=idle_seconds),
            content=dict(frames=[idle_end, last + 1], samples=[first_sample, boundaries[last + 1]],
                         seconds=content_seconds),
            tail=dict(frames=[last + 1, count], samples=tail_samples, seconds=tail_seconds)),
        mapping=[item for item in matched if item['cycle'] is not None],
        unmatched=[item for item in matched if item['cycle'] is None],
        events=events,
        verdict=verdict,
        seam=boundary(video, audio, video.frames[0], video.frames[-1], 0, audio.frames),
        ambiguity=dict(
            whole_turn=dict(
                status='unresolved',
                period_frames=cycle,
                period_samples=cycle_samples,
                period_seconds=float(Fraction(cycle_samples) / recording_audio.sample_rate),
                reason=('环带以一个整圈为周期。放映机跳过、或重复整整一圈之后，回录的每一格'
                        '仍与未发生时的某格相同；起止时刻只能给出总时长，差一个整圈的两段'
                        '回录在内容上无法区分。因此整圈位移既不能被定位，也不能被排除。'
                        '要定论必须有逐格外部时间证据：探灯脉冲、放映机日志或带时间码的录制。')),
            repeated_texture=dict(
                texture=texture_period(anchor),
                total=len(ambiguous),
                frames=[item['frame'] for item in ambiguous[:12]],
                unknown=[item['frame'] for item in ambiguous if item['unsure']][:12],
                candidates={str(item['frame']): item['candidates'] for item in ambiguous[:12]},
                note=('画面存在近似重复纹理时，同一回录格会同时接近多个环带格；'
                      '拾音包络能决胜的记录为已定位，仍并列的记入 unknown，'
                      '不参与相位事件判断，需要外部证据。'))))
