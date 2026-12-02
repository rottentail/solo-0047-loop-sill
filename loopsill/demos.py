from array import array
from fractions import Fraction
from math import pi, sin

from .clock import Clock
from .errors import MediaError
from .pcm import Audio, encode_wav
from .y4m import Video, encode_y4m

DEMO_LABELS = {'pendulum': '青幕摆灯', 'counterbeat': '双节拍幕', 'hall': '展厅回响对照'}

# 别名：任务口径里“由双节拍幕派生的展厅对照”可能以这些名字被入口调用。
DEMO_ALIASES = {
    'echo': 'hall',
    'hall-echo': 'hall',
    'hall-reverb': 'hall',
    'counterbeat-echo': 'hall',
    'counterbeat-hall': 'hall',
    'counterbeat-control': 'hall',
    'evidence': 'hall',
}

# 展厅独立录音相对画面零边界的有符号偏移：慢约三百个样本。
HALL_OFFSET = 312
# 同一拍的两声：开场主敲之后相隔很近的回响（44.1 kHz 下约 4.9 ms）。
HALL_ECHO_GAP = 214
HALL_ECHO_LEVEL = 0.5
# 五次“灯亮 + 敲击”节拍，画格间距 16（约 0.534 秒），构成重复脉冲序列。
HALL_BEAT_FRAMES = (5, 21, 37, 53, 69)
# 右声道独有的、与画面无关的尖峰所在画格坐标附近。
HALL_SPIKE_FRAME = 13
HALL_SPIKE_EXTRA = 700
HALL_FLASH_X = 102
HALL_FLASH_Y = 14


def resolve_demo_kind(kind):
    return DEMO_ALIASES.get(kind, kind)


def demo_frame(index, period, variant, width, height, flashes=()):
    phase = 2 * pi * index / period
    x_light = int(width * (.5 + .32 * sin(phase)))
    y_light = int(height * (.49 - .18 * sin(phase * 2)))
    flash_frames = set(flashes)
    points = bytearray()
    for y in range(height):
        for x in range(width):
            d2 = (x - x_light) ** 2 + (y - y_light) ** 2
            horizon = 9 if y % 9 == 0 else 0
            shutters = 15 if variant and (x + index * 2) % 38 < 3 else 0
            light = max(0, 161 - d2 // 5)
            value = 27 + x * 30 // width + horizon + shutters + light
            if index in flash_frames:
                flash_d2 = (x - HALL_FLASH_X) ** 2 + (y - HALL_FLASH_Y) ** 2
                value = min(255, value + max(0, 235 - flash_d2 // 2))
            points.append(value)
    size = width * height // 4
    points.extend(bytes([142 + int(14 * sin(phase))]) * size)
    points.extend(bytes([103 + int(11 * sin(phase * 2))]) * size)
    return bytes(points)


def _mix_knock(pcm, channels, sample_rate, start, level=1.0, pan=(1.0, 1.0), seed=7):
    """在 start 样本处混入一次确定性的敲击瞬态（高频 tick + 低频 body + 噪声）。"""
    total = len(pcm) // channels
    length = 300
    state = seed & 0xFFFF
    for k in range(length):
        index = start + k
        if index < 0 or index >= total:
            break
        decay_tick = 1.0 if k < 4 else max(0.0, 1 - k / 26)
        tick = 11500 * sin(2 * pi * 2600 * k / sample_rate) * decay_tick * (1 if k < 60 else max(0.0, 1 - (k - 60) / 120))
        body = 12500 * sin(2 * pi * 148 * k / sample_rate) * max(0.0, 1 - k / 52)
        # 起始处的强单样本冲击，保证瞬态检测把敲击起点钉在种植样本上。
        impulse = 19000 if k == 0 else 0
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        noise = ((state >> 16) / 32768.0 - 1.0) * 2600 * max(0.0, 1 - k / 18)
        value = level * (impulse + tick + body + noise)
        base = index * channels
        for channel in range(channels):
            gain = pan[channel] if channels == 2 else 1.0
            mixed = pcm[base + channel] + round(value * gain)
            if mixed > 32767:
                mixed = 32767
            elif mixed < -32768:
                mixed = -32768
            pcm[base + channel] = mixed


def _mix_right_spike(pcm, sample_rate, start):
    """只在右声道放一次极短尖峰；左声道保持原样，且没有对应灯亮画格。"""
    channels = 2
    total = len(pcm) // channels
    for k in range(48):
        index = start + k
        if not 0 <= index < total:
            break
        envelope = max(0.0, 1 - k / 10) ** 2
        value = 29000 * envelope * sin(2 * pi * 6800 * k / sample_rate)
        at = index * channels + 1
        mixed = pcm[at] + round(value)
        pcm[at] = max(-32768, min(32767, mixed))


def _hall_audio(clock, sample_rate, length):
    channels = 2
    pcm = array('h', [0]) * (length * channels)
    # 低电平展厅环境底床（双声道略有差异），不掩盖敲击瞬态。
    for i in range(length):
        left = 300 * sin(2 * pi * 55 * i / sample_rate) + 170 * sin(2 * pi * 110 * i / sample_rate + 1.3)
        right = 280 * sin(2 * pi * 55.7 * i / sample_rate + .4) + 150 * sin(2 * pi * 110.6 * i / sample_rate + 2.1)
        pcm[i * channels] = round(left)
        pcm[i * channels + 1] = round(right)
    beat_samples = [clock.sample(frame) + HALL_OFFSET for frame in HALL_BEAT_FRAMES]
    for order, sample in enumerate(beat_samples):
        _mix_knock(pcm, channels, sample_rate, sample, level=1.0, pan=(1.0, .92), seed=11 + order)
        if order == 0:
            # 开场一拍带两声很近的回响：主敲之后 HALL_ECHO_GAP 样本的弱回声。
            _mix_knock(pcm, channels, sample_rate, sample + HALL_ECHO_GAP, level=HALL_ECHO_LEVEL,
                       pan=(.8, 1.0), seed=29)
    spike_sample = clock.sample(HALL_SPIKE_FRAME) + HALL_OFFSET + HALL_SPIKE_EXTRA
    _mix_right_spike(pcm, sample_rate, spike_sample)
    return pcm


def hall_capture():
    """由双节拍幕的画面与时钟派生：同帧率/采样率/尺寸/格数，
    但拾音换成“慢几百样本 + 开场双响 + 右声道单边尖峰”的展厅对照。"""
    rate = Fraction(30000, 1001)
    sample_rate = 44100
    width, height, frame_count = 128, 72, 82
    frames = tuple(demo_frame(i, 29, True, width, height, flashes=HALL_BEAT_FRAMES)
                   for i in range(frame_count))
    video = Video(width, height, rate, frames)
    clock = Clock(rate, sample_rate)
    length = clock.sample(frame_count) + HALL_OFFSET + 4800
    pcm = _hall_audio(clock, sample_rate, length)
    artwork = dict(start=2, end=78, overlap=6, offset=HALL_OFFSET)
    return encode_y4m(video, frames), encode_wav(Audio(sample_rate, 2, pcm)), artwork


def demo_capture(kind):
    canonical = resolve_demo_kind(kind)
    if canonical == 'hall':
        return hall_capture()
    if canonical not in DEMO_LABELS:
        raise MediaError('演示素材不存在', status=404)
    alternate = canonical == 'counterbeat'
    rate = Fraction(30000, 1001) if alternate else Fraction(24)
    sample_rate = 44100 if alternate else 24000
    width, height, frame_count = (128, 72, 82) if alternate else (128, 72, 76)
    period = 29 if alternate else 24
    frames = tuple(demo_frame(i, period, alternate, width, height) for i in range(frame_count))
    video = Video(width, height, rate, frames)
    clock = Clock(rate, sample_rate)
    pad = 937 if alternate else 0
    length = clock.sample(frame_count) + pad
    pcm = array('h')
    cycle = clock.sample(31 if alternate else period)
    for i in range(length):
        time = (i - pad) / sample_rate
        phase = ((i - pad) % cycle) / cycle
        envelope = .48 + .42 * sin(2 * pi * phase)
        click = 4700 * (1 - phase * 180) if phase < 1 / 180 else 0
        pcm.extend((round(10500 * envelope * sin(2 * pi * 150 * time) + click),
                    round(9000 * envelope * sin(2 * pi * 210 * time + .6) - click / 3)))
    artwork = (dict(start=12, end=68, overlap=6, offset=pad) if alternate
               else dict(start=6, end=63, overlap=5, offset=0))
    return encode_y4m(video, frames), encode_wav(Audio(sample_rate, 2, pcm)), artwork
