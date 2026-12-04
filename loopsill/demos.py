from array import array
from fractions import Fraction
from math import pi, sin

from .clock import Clock
from .errors import MediaError
from .pcm import Audio, encode_wav
from .y4m import Video, encode_y4m

DEMO_LABELS = {'pendulum': '青幕摆灯', 'counterbeat': '双节拍幕', 'tradeoff': '声画取舍对照'}
DEMO_ALIASES = {'diverge': 'tradeoff', 'tradeoffs': 'tradeoff', 'split': 'tradeoff'}

# 声画取舍对照的种植位置：画面最佳与拾音最佳落在相距 10 格的两个平移上，
# 且都在界面默认半径 8 内；各自近邻的代价与最佳值高度接近，用来检验
# 代表性取舍的多样性去重。
TRADEOFF_PIC_DELTA = -5
TRADEOFF_SOUND_DELTA = 5
TRADEOFF_BASE = dict(start=28, end=84, overlap=4, offset=0)
TRADEOFF_RADIUS = 24


def demo_frame(index, period, variant, width, height):
    phase = 2 * pi * index / period
    x_light = int(width * (.5 + .32 * sin(phase)))
    y_light = int(height * (.49 - .18 * sin(phase * 2)))
    points = bytearray()
    for y in range(height):
        for x in range(width):
            d2 = (x - x_light) ** 2 + (y - y_light) ** 2
            horizon = 9 if y % 9 == 0 else 0
            shutters = 15 if variant and (x + index * 2) % 38 < 3 else 0
            light = max(0, 161 - d2 // 5)
            points.append(27 + x * 30 // width + horizon + shutters + light)
    size = width * height // 4
    points.extend(bytes([142 + int(14 * sin(phase))]) * size)
    points.extend(bytes([103 + int(11 * sin(phase * 2))]) * size)
    return bytes(points)


def tradeoff_capture():
    """构造画面最佳与拾音最佳分离、且各自近邻高度相似的等长搜索素材。

    画面每格 Y 平面取常量，使首尾亮度差只由两个被比较画格的灰度决定；
    拾音把接缝两侧 10 毫秒窗口按平移逐段对齐，在两个种植平移上分别给出
    全局最小声画代价。所有种植区间在半径 24 内互不重叠，便于精确复核。
    """
    width = height = 32
    frame_count = 120
    rate = Fraction(24, 1)
    sample_rate = 24000
    start = TRADEOFF_BASE['start']
    end = TRADEOFF_BASE['end']
    radius = TRADEOFF_RADIUS
    spf = sample_rate // rate.numerator  # 24fps @24kHz -> 每格 1000 样本

    y_value = {index: 128 for index in range(frame_count)}
    for delta in range(-radius, radius + 1):
        head_index = start + delta
        tail_index = end - 1 + delta
        head_y = 120 + ((delta + radius) * 7) % 60
        picture_bytes = 2 * abs(delta - TRADEOFF_PIC_DELTA)
        y_value[head_index] = head_y
        y_value[tail_index] = max(0, min(255, head_y + picture_bytes))

    frames = tuple(
        bytes([y_value[index]]) * (width * height)
        + bytes([128]) * (width * height // 4) * 2
        for index in range(frame_count)
    )
    video = Video(width, height, rate, frames)

    length = frame_count * spf
    pcm = array('h', (round(1500 * sin(2 * pi * 110 * n / sample_rate)) for n in range(length)))
    window = min(sample_rate // 100, (end - start) * spf)
    for delta in range(-radius, radius + 1):
        head_sample = (start + delta) * spf
        tail_sample = (end + delta) * spf
        head_start, tail_start = head_sample, tail_sample - window
        head = [int(3600 + 240 * sin(2 * pi * i / window)) for i in range(window)]
        if delta == TRADEOFF_SOUND_DELTA:
            tail = list(head)
        elif abs(delta - TRADEOFF_SOUND_DELTA) == 1:
            tail = [value + 180 + 30 * ((i % 7) - 3) for i, value in enumerate(head)]
        elif abs(delta - TRADEOFF_SOUND_DELTA) == 2:
            tail = [value + 700 for value in head]
        else:
            tail = [(-value if i % 2 == 0 else value) + 2200 for i, value in enumerate(head)]
        for i in range(window):
            pcm[head_start + i] = max(-32768, min(32767, head[i]))
            pcm[tail_start + i] = max(-32768, min(32767, tail[i]))

    audio = Audio(sample_rate, 1, pcm)
    return encode_y4m(video, frames), encode_wav(audio), dict(TRADEOFF_BASE)


def demo_capture(kind):
    kind = DEMO_ALIASES.get(kind, kind)
    if kind not in DEMO_LABELS:
        raise MediaError('演示素材不存在', status=404)
    if kind == 'tradeoff':
        return tradeoff_capture()
    alternate = kind == 'counterbeat'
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
