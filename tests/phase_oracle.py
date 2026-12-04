"""独立相位/边界预言机（behavioral phase oracle）。

本模块是「环映台」相位行为验证的判断依据，刻意**不导入**
``loopsill.clock`` / ``loopsill.plan`` / ``loopsill.sound`` /
``loopsill.repetition`` / ``loopsill.selection`` 等被测时钟与编排实现。
所有期望值只来自项目规格（``PROJECT_SPEC.md``、``README.md`` 的「源素材与坐标」
一节），并用 ``fractions.Fraction`` 做精确有理运算；容器（Y4M / WAV / ZIP /
JSON）也由本模块自带的最小读取器解析。

核心不变量
----------
画格边界到拾音样本的映射（规格原文）::

    boundary(frame) = round_half_up(frame * sample_rate / fps) + offset

其中 ``fps = num / den`` 为有理帧率，舍入为**中点向正方向**（half-up）。
多圈物化必须在**绝对画格坐标**上取边界 ``boundary(N * turn + f)``，
而不是把单圈长度 ``B = boundary(N)`` 逐圈相加（``k * B``）。后者在有理
帧率下会把每圈的舍入误差逐圈累积，本预言机的 :func:`locate_boundary_drift`
专门定位第一种这样的失配边界。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
import math
import struct
import wave
import zipfile
from pathlib import Path
from typing import Iterable, Sequence

# ---------------------------------------------------------------------------
# 精确舍入与有理时钟
# ---------------------------------------------------------------------------


def round_half_up(value: Fraction) -> int:
    """精确的 half-up 舍入：恰在 .5 的中点向 +∞ 方向进一。"""
    return math.floor(value + Fraction(1, 2))


def half_up_ratio(numerator: int, denominator: int) -> int:
    """整数比的 half-up 舍入（分母必须为正），供逐字节/逐样本插值使用。"""
    if denominator <= 0:
        raise ValueError('denominator must be positive')
    return (2 * numerator + denominator) // (2 * denominator)


def frame_boundary(frame: int, fps_num: int, fps_den: int,
                   sample_rate: int, offset: int = 0) -> int:
    """规格定义的画格边界：``rh(frame * sr / fps) + offset``。

    注意 offset 是整数样本，加在舍入之后；对整数 offset 而言与先加后舍等价，
    这里严格按规格的书写顺序实现。
    """
    if fps_den <= 0 or sample_rate <= 0:
        raise ValueError('clock parameters must be positive')
    rounded = round_half_up(Fraction(frame * sample_rate * fps_den, fps_num))
    return rounded + offset


@dataclass(frozen=True)
class ClockTruth:
    """独立重写的有理画格时钟。"""

    fps_num: int
    fps_den: int
    sample_rate: int
    offset: int = 0

    def sample(self, frame: int) -> int:
        return frame_boundary(frame, self.fps_num, self.fps_den,
                              self.sample_rate, self.offset)

    def span(self, frame: int) -> tuple[int, int]:
        return self.sample(frame), self.sample(frame + 1)

    def boundaries(self, frames: int) -> list[int]:
        return [self.sample(i) for i in range(frames + 1)]

    @property
    def samples_per_frame_exact(self) -> Fraction:
        """每画格样本数的精确有理数（用于判断是否存在半样本转折）。"""
        return Fraction(self.sample_rate * self.fps_den, self.fps_num)


def fraction_is_half_tie(value: Fraction) -> bool:
    """有理值是否恰好落在 x.5 的舍入中点（如 73573.5 = 147147/2）。

    对任意（含未约简）整数表示 n/d 成立的判据：``2n`` 是 ``d`` 的奇数倍，
    即 ``2n/d`` 为奇数整数。
    """
    twice = 2 * value.numerator
    if twice % value.denominator != 0:
        return False
    return (twice // value.denominator) % 2 == 1


def exact_fraction_at_boundary(frame: int, fps_num: int, fps_den: int,
                               sample_rate: int, offset: int = 0) -> Fraction:
    """边界映射在舍入前的精确值（含 offset），用于识别半样本转折。"""
    return Fraction(frame * sample_rate * fps_den, fps_num) + offset


# ---------------------------------------------------------------------------
# 选区 / 单圈编排的独立推导
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ShotTruth:
    """一个输出画格到来源画格的映射（与被测 plan.Shot 同语义，但独立定义）。"""

    tail: int
    head: int | None = None
    blend_index: int = 0

    @property
    def is_blend(self) -> bool:
        return self.head is not None


@dataclass(frozen=True)
class PlanTruth:
    """从选区规格独立推导的单圈计划。"""

    start: int
    end: int
    overlap: int
    offset: int
    fps_num: int
    fps_den: int
    sample_rate: int
    channels: int

    def __post_init__(self) -> None:
        if not (0 <= self.start < self.end):
            raise ValueError('bad selection span')
        span = self.end - self.start
        if self.overlap < 0 or self.overlap * 2 + 2 > span:
            raise ValueError('overlap violates the at-least-two-direct-frames rule')

    @property
    def span_frames(self) -> int:
        return self.end - self.start

    @property
    def direct_count(self) -> int:
        """``[start+w, end-w)`` 直通画格数。"""
        return self.end - self.start - 2 * self.overlap

    @property
    def frame_count(self) -> int:
        """输出圈长（画格）= 原跨度减去交叠格数 w。"""
        return self.end - self.start - self.overlap

    @property
    def overlap_at(self) -> int:
        return self.direct_count

    @property
    def output_clock(self) -> ClockTruth:
        # 输出圈的本地时钟零边界对应输出第 0 格，offset 恒为 0。
        return ClockTruth(self.fps_num, self.fps_den, self.sample_rate, 0)

    @property
    def source_clock(self) -> ClockTruth:
        return ClockTruth(self.fps_num, self.fps_den, self.sample_rate, self.offset)

    @property
    def shots(self) -> tuple[ShotTruth, ...]:
        w = self.overlap
        direct = tuple(ShotTruth(i) for i in range(self.start + w, self.end - w))
        blend = tuple(
            ShotTruth(tail=self.end - w + i, head=self.start + i, blend_index=i)
            for i in range(w)
        )
        return direct + blend

    @property
    def output_boundaries(self) -> list[int]:
        return self.output_clock.boundaries(self.frame_count)

    @property
    def cycle_samples(self) -> int:
        """单圈封存 WAV 每声道样本数 = 输出时钟在 N 格处的边界。"""
        return self.output_clock.sample(self.frame_count)

    def absolute_turn_boundaries(self, turns: int) -> list[int]:
        """多圈绝对画格时钟边界：在 ``N*k`` 个输出画格处取边界。"""
        n = self.frame_count
        return [self.output_clock.sample(n * k) for k in range(turns + 1)]

    def naive_loop_boundaries(self, turns: int, cycle_length: int | None = None) -> list[int]:
        """错误模型：把单圈长度 B 逐圈相加（逐圈套单圈长度）。"""
        b = self.cycle_samples if cycle_length is None else cycle_length
        return [k * b for k in range(turns + 1)]


# ---------------------------------------------------------------------------
# 独立容器读取（不经过 loopsill.y4m / loopsill.pcm）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Y4MTruth:
    width: int
    height: int
    fps_num: int
    fps_den: int
    frames: tuple[bytes, ...]

    @property
    def frame_size(self) -> int:
        return self.width * self.height * 3 // 2


def read_y4m(data: bytes) -> Y4MTruth:
    """最小严格 Y4M 读取器：只接受本项目交付的 4:2:0 JPEG 逐行形式。"""
    if not data.startswith(b'YUV4MPEG2 '):
        raise ValueError('not a Y4M stream')
    header_end = data.index(b'\n')
    header = data[:header_end].decode('ascii')
    tags: dict[str, str] = {}
    for token in header.split()[1:]:
        tags[token[0]] = token[1:]
    width, height = int(tags['W']), int(tags['H'])
    fps_num, fps_den = (int(x) for x in tags['F'].split(':'))
    if tags.get('I', 'p') != 'p':
        raise ValueError('only progressive Y4M is supported')
    color = tags.get('C', '420jpeg')
    if color not in ('420', '420jpeg'):
        raise ValueError(f'unsupported chroma {color}')
    frame_size = width * height * 3 // 2
    frames: list[bytes] = []
    pos = header_end + 1
    while pos < len(data):
        if data[pos:pos + 6] != b'FRAME\n':
            raise ValueError(f'malformed FRAME marker at byte {pos}')
        pos += 6
        if pos + frame_size > len(data):
            raise ValueError('truncated Y4M frame')
        frames.append(bytes(data[pos:pos + frame_size]))
        pos += frame_size
    if not frames:
        raise ValueError('Y4M has no frames')
    return Y4MTruth(width, height, fps_num, fps_den, tuple(frames))


def read_wav_pcm(data: bytes) -> tuple[int, int, list[int]]:
    """用标准库 wave 读取 16-bit PCM，返回 (sample_rate, channels, 交错样本)。"""
    import io

    with wave.open(io.BytesIO(data), 'rb') as stream:
        sample_rate = stream.getframerate()
        channels = stream.getnchannels()
        width = stream.getsampwidth()
        if width != 2 or stream.getcomptype() != 'NONE':
            raise ValueError('only 16-bit PCM WAV is supported')
        raw = stream.readframes(stream.getnframes())
    if len(raw) % 2:
        raise ValueError('odd PCM payload')
    samples = list(struct.unpack('<%dh' % (len(raw) // 2), raw))
    return sample_rate, channels, samples


def read_zip_members(blob: bytes) -> dict[str, bytes]:
    import io

    with zipfile.ZipFile(io.BytesIO(blob), 'r') as bundle:
        return {name: bundle.read(name) for name in bundle.namelist()}


# ---------------------------------------------------------------------------
# 独立参考渲染：画面（格中心线性插值 + 交叠权重）
# ---------------------------------------------------------------------------


def render_picture_reference(source_frames: Sequence[bytes], plan: PlanTruth) -> tuple[bytes, ...]:
    """按规格的「YUV 以格中心线性插值」独立重放单圈画面。

    直通格逐字节复制来源帧；交叠第 i 格在 w 格交叠段的格中心位置取权重
    ``head=(2i+1)/(2w)``、``tail=(2w-(2i+1))/(2w)``，逐字节 half-up。
    """
    rendered: list[bytes] = []
    scale = 2 * plan.overlap
    for shot in plan.shots:
        left = source_frames[shot.tail]
        if shot.head is None:
            rendered.append(bytes(left))
            continue
        right = source_frames[shot.head]
        head_weight = 2 * shot.blend_index + 1
        tail_weight = scale - head_weight
        out = bytearray(len(left))
        for idx, (a, b) in enumerate(zip(left, right)):
            out[idx] = half_up_ratio(a * tail_weight + b * head_weight, scale)
        rendered.append(bytes(out))
    return tuple(rendered)


# ---------------------------------------------------------------------------
# 独立参考渲染：PCM（输出有理格边界逐格中心重采样 + 整段交叠线性混合）
# ---------------------------------------------------------------------------


class TieRecorder:
    """记录插值舍入恰好落在半样本中点的位置，证明素材确实压在转折上。"""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def rounding(self, numerator: int, denominator: int,
                 context: dict) -> int:
        if denominator > 0 and (2 * numerator) % denominator == 0 and (
                numerator * 2 // denominator) % 2 == 1:
            # numerator/denominator 恰为 k + 1/2
            self.events.append(dict(context, numerator=numerator,
                                    denominator=denominator))
        return half_up_ratio(numerator, denominator)


def _resample_span_reference(pcm: Sequence[int], first: int, width: int,
                             position: int, length: int, channel: int,
                             channels: int, ties: TieRecorder | None,
                             context: dict) -> int:
    """区间 ``[first, first+width)`` 中心对齐线性重采样到 ``length`` 个输出位。

    与规格描述一致：输出位 p 的中心映射到源坐标
    ``(p + 1/2) * width / length - 1/2``；端点夹持；中点 half-up。
    """
    if width == length:
        return pcm[(first + position) * channels + channel]
    scale = 2 * length
    location = (2 * position + 1) * width - length
    left, fraction = divmod(location, scale)
    if left < 0:
        return pcm[first * channels + channel]
    if left >= width - 1:
        return pcm[(first + width - 1) * channels + channel]
    a = pcm[(first + left) * channels + channel]
    b = pcm[(first + left + 1) * channels + channel]
    numerator = a * (scale - fraction) + b * fraction
    if ties is not None:
        return ties.rounding(numerator, scale, context)
    return half_up_ratio(numerator, scale)


def render_sound_reference(source_rate: int, source_channels: int,
                           source_pcm: Sequence[int], plan: PlanTruth,
                           ties: TieRecorder | None = None) -> list[int]:
    """独立重放单圈 PCM，返回交错 int16 样本列表。"""
    out_clock = plan.output_clock
    src_clock = plan.source_clock
    overlap_at = plan.overlap_at
    blend_start = out_clock.sample(overlap_at)
    blend_length = out_clock.sample(plan.frame_count) - blend_start
    result: list[int] = []
    for frame_index, shot in enumerate(plan.shots):
        first, last = out_clock.span(frame_index)
        length = last - first
        tail_first, tail_last = src_clock.span(shot.tail)
        tail_width = tail_last - tail_first
        head_span = src_clock.span(shot.head) if shot.head is not None else None
        if shot.head is None and tail_width == length:
            start_idx = tail_first * source_channels
            end_idx = tail_last * source_channels
            result.extend(source_pcm[start_idx:end_idx])
            continue
        for position in range(length):
            for channel in range(source_channels):
                ctx = dict(stage='cycle', frame=frame_index, position=position,
                          channel=channel, role='tail' if shot.head is None else 'blend-tail')
                left_value = _resample_span_reference(
                    source_pcm, tail_first, tail_width, position, length,
                    channel, source_channels, ties, ctx)
                value = left_value
                if shot.head is not None and head_span is not None:
                    head_first, head_last = head_span
                    head_width = head_last - head_first
                    ctx_h = dict(stage='cycle', frame=frame_index, position=position,
                                 channel=channel, role='blend-head',
                                 blend_index=shot.blend_index)
                    right_value = _resample_span_reference(
                        source_pcm, head_first, head_width, position, length,
                        channel, source_channels, ties, ctx_h)
                    weight = first - blend_start + position + 1
                    if blend_length > 1:
                        weight -= 1
                    blend_scale = max(1, blend_length - 1)
                    numerator = left_value * (blend_scale - weight) + right_value * weight
                    ctx_b = dict(stage='cycle-blend', frame=frame_index,
                                 position=position, channel=channel,
                                 blend_index=shot.blend_index, weight=weight)
                    if ties is not None:
                        value = ties.rounding(numerator, blend_scale, ctx_b)
                    else:
                        value = half_up_ratio(numerator, blend_scale)
                result.append(value)
    return result


def render_rehearsal_reference(cycle_pcm: Sequence[int], cycle_channels: int,
                               plan: PlanTruth, turns: int,
                               ties: TieRecorder | None = None) -> list[int]:
    """独立重放多圈物化的音频时间线。

    每圈 k 占据**绝对**边界区间 ``[Ab(Nk), Ab(N(k+1)))``，宽度 ``w_k``；
    当 ``w_k == B`` 时整圈直通，否则把整圈单圈 PCM 作为一个区间中心重采样到
    ``w_k``（与项目「按绝对画格时钟调整每圈音频样本数」的规则一致）。
    """
    boundaries = plan.absolute_turn_boundaries(turns)
    cycle_length = plan.cycle_samples
    result: list[int] = []
    for turn in range(turns):
        first, last = boundaries[turn], boundaries[turn + 1]
        width = last - first
        if width == cycle_length:
            result.extend(cycle_pcm)
            continue
        for position in range(width):
            for channel in range(cycle_channels):
                ctx = dict(stage='rehearsal', turn=turn, position=position,
                           channel=channel)
                result.append(_resample_span_reference(
                    cycle_pcm, 0, cycle_length, position, width,
                    channel, cycle_channels, ties, ctx))
    return result


# ---------------------------------------------------------------------------
# 失配定位
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BoundaryMismatch:
    """第一条边界失配的完整定位信息。"""

    index: int                 # 边界序号 k（0 为起点；k≥1 表示第 k 条圈间/画格边界）
    expected: int
    actual: int
    delta: int                 # actual - expected
    frame_coordinate: int      # 该边界对应的绝对画格坐标
    kind: str                  # 'turn-seam' / 'cycle-end' / 'frame-boundary'
    message: str


def locate_boundary_mismatch(expected: Sequence[int], actual: Sequence[int],
                             fps_num: int | None = None,
                             fps_den: int | None = None,
                             frames_per_cycle: int | None = None,
                             kind: str = 'boundary') -> BoundaryMismatch | None:
    """逐边界比较，返回**第一条**失配边界（长度不同也能定位）。"""
    count = min(len(expected), len(actual))
    for index in range(count):
        if expected[index] != actual[index]:
            frame_coordinate = index * frames_per_cycle if frames_per_cycle else index
            if kind == 'turn-seam':
                label = f'第 {index} 条圈间边界（第 {index} 圈末 / 第 {index + 1} 圈初，绝对画格 {frame_coordinate}）'
            elif kind == 'cycle-end':
                label = f'单圈末边界（输出画格 {frame_coordinate}）'
            else:
                label = f'边界 #{index}（画格坐标 {frame_coordinate}）'
            delta = actual[index] - expected[index]
            message = (f'{label} 最先失配：预言机期望样本 {expected[index]}，'
                       f'实测 {actual[index]}，偏差 {delta:+d} 样本')
            return BoundaryMismatch(index, expected[index], actual[index], delta,
                                    frame_coordinate, kind, message)
    if len(expected) != len(actual):
        index = count
        frame_coordinate = index * frames_per_cycle if frames_per_cycle else index
        longer = '实测' if len(actual) > len(expected) else '期望'
        message = (f'边界序列长度不一致：期望 {len(expected)} 条，实测 {len(actual)} 条；'
                   f'共有边界全部一致，{longer}序列在边界 #{index} 之后多出条目')
        return BoundaryMismatch(index,
                                expected[index] if index < len(expected) else -1,
                                actual[index] if index < len(actual) else -1,
                                0, frame_coordinate, kind, message)
    return None


@dataclass(frozen=True)
class SampleMismatch:
    index: int
    channel: int
    expected: int
    actual: int
    turn: int | None
    sample_in_turn: int | None
    boundary_hint: str


def locate_sample_mismatch(expected: Sequence[int], actual: Sequence[int],
                           channels: int, turn_boundaries: Sequence[int] | None = None
                           ) -> SampleMismatch | None:
    """逐交错样本比较，定位第一个失配样本并映射到所属圈与圈间边界区间。"""
    count = min(len(expected), len(actual))
    for index in range(count):
        if expected[index] != actual[index]:
            channel = index % channels
            frame_sample = index // channels
            turn = None
            in_turn = None
            hint = '无多圈边界表'
            if turn_boundaries:
                for k in range(len(turn_boundaries) - 1):
                    if turn_boundaries[k] <= frame_sample < turn_boundaries[k + 1]:
                        turn = k
                        in_turn = frame_sample - turn_boundaries[k]
                        hint = (f'第 {k + 1} 圈样本区间 '
                                f'[{turn_boundaries[k]}, {turn_boundaries[k + 1]})，'
                                f'圈内样本 {in_turn}')
                        break
                else:
                    hint = f'样本 {frame_sample} 落在全部圈边界之后'
            return SampleMismatch(index, channel, expected[index], actual[index],
                                  turn, in_turn, hint)
    if len(expected) != len(actual):
        return SampleMismatch(count, count % channels,
                              expected[count] if count < len(expected) else 0,
                              actual[count] if count < len(actual) else 0,
                              None, None,
                              f'样本总数不一致：期望 {len(expected)}，实测 {len(actual)}')
    return None


def first_drift_vs_naive(plan: PlanTruth, turns: int,
                          cycle_length: int | None = None) -> BoundaryMismatch:
    """计算「绝对时钟」与「逐圈套单圈长度」两种边界模型的首个分歧。

    这是本验证套件的靶心：它给出一个不依赖被测实现的缺陷签名，
    任何把多圈物化退化为 ``turn * cycle_length`` 的改动都会在此被定位。
    """
    absolute = plan.absolute_turn_boundaries(turns)
    naive = plan.naive_loop_boundaries(turns, cycle_length)
    mismatch = locate_boundary_mismatch(
        absolute, naive, plan.fps_num, plan.fps_den,
        frames_per_cycle=plan.frame_count, kind='turn-seam')
    if mismatch is None:
        # 有理时钟在该圈数下恰好没有累积误差（整数帧率等情形）——这不是错误，
        # 但调用方应选择能暴露漂移的素材/圈数。
        return BoundaryMismatch(0, absolute[0], naive[0], 0, 0, 'turn-seam',
                                '两种边界模型在给定圈数下完全一致（无累积误差可暴露）')
    return mismatch


# ---------------------------------------------------------------------------
# 缺陷工件构造（负对照 / 变异）：测试自己制造「逐圈套单圈长度」的错误产物
# ---------------------------------------------------------------------------


def build_naive_rehearsal_wav(cycle_wav: bytes, turns: int) -> bytes:
    """把单圈 WAV 字节按 ``turns`` 次原样拼接——即典型的逐圈长度累积错误。"""
    sample_rate, channels, _ = read_wav_pcm(cycle_wav)
    # 直接拼接 data chunk 的 PCM 载荷，保留同一个 WAV 头
    import io
    import wave

    with wave.open(io.BytesIO(cycle_wav), 'rb') as stream:
        pcm = stream.readframes(stream.getnframes())
    out = io.BytesIO()
    with wave.open(out, 'wb') as target:
        target.setparams((channels, 2, sample_rate, 0, 'NONE', 'not compressed'))
        target.writeframes(pcm * turns)
    return out.getvalue()


def naive_turn_samples(cycle_wav: bytes, turns: int) -> list[int]:
    _, channels, samples = read_wav_pcm(cycle_wav)
    per_channel = len(samples) // channels
    return [k * per_channel for k in range(turns + 1)]
