"""从已核验环带合成接收工位的三种回录样例。

放映机在回录开始后先空转若干格再进入环带。回录设备按自己的画格与样本时钟
连续写文件，录制记录只给出开始与结束时刻，不给出每格时刻。

三种样例各只改变一处事实：

* ``drift``：设备时钟比放映机快，同一条缝上偶尔重复一格，整段累积数格相位。
* ``dropped-frame``：设备漏写一格画面与该格拾音，此后内容相位前移一格。
* ``skipped-turn``：放映机瞬间前移整整一圈。因为一圈就是环带的完整周期，
  屏幕上看到的画面与正常播放逐格相同，回录文件不含任何可定位的痕迹。

第三种样例因此是内容分析无法定位的反例：没有外部逐格时间证据时，整圈位移
与没有位移在内容上完全等价。``truth.json`` 只供演练核对，不参与分析。
"""

from array import array
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
import random
from shutil import rmtree

from .clock import nearest
from .errors import MediaError, object_fields
from .identity import json_bytes, json_loads
from .offline import open_handoff
from .pcm import Audio, encode_wav, parse_wav
from .y4m import Video, encode_y4m, parse_y4m

LEADER_FRAMES = 24
CAPTURE_FRAMES = 352
STARTED = datetime(2026, 12, 4, 20, 0, 0, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Scenario:
    kind: str
    label: str
    skew: Fraction
    drop_at: int | None
    skip_at: int | None
    seed: int


SCENARIOS = (
    Scenario('drift', '缓慢跑相位', Fraction(-1, 128), None, None, 11),
    Scenario('dropped-frame', '少录一格', Fraction(0), 188, None, 23),
    Scenario('skipped-turn', '跳过整圈', Fraction(0), None, 150, 37),
)
SCENARIO_LABELS = {item.kind: item.label for item in SCENARIOS}
CLEAN = Scenario('clean', '连续对照', Fraction(0), None, None, 37)


def stamp(moment):
    return moment.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def nearest_fraction(value):
    """与 clock.nearest 同一舍入规则，接受 Fraction 值。"""
    return nearest(value.numerator, value.denominator)


def wall_frame(scenario, index):
    """设备第 index 格落在放映机画格坐标上的位置。"""
    return nearest_fraction(Fraction(index) * (1 + scenario.skew))


def wall_sample(scenario, index):
    """设备第 index 个样本落在放映机样本坐标上的位置。"""
    return nearest_fraction(Fraction(index) * (1 + scenario.skew))


def idle_picture(width, height, rng):
    luma = bytes(18 + rng.randint(-2, 2) for _ in range(width * height))
    chroma = bytes(128 + rng.randint(-1, 1) for _ in range(width * height // 2))
    return luma + chroma


def sensor_noise(frame, rng, amount=3):
    return bytes(min(255, max(0, value + rng.randint(-amount, amount))) for value in frame)


def synthesize(video, audio, scenario, capture_frames=CAPTURE_FRAMES, leader_frames=LEADER_FRAMES):
    """生成回录画面、拾音、录制记录与仅供演练核对的事实摘要。"""
    rate = video.rate
    width, height = video.width, video.height
    cycle_frames, cycle_samples = len(video.frames), audio.frames
    sample_rate, channels = audio.sample_rate, audio.channels
    rng = random.Random(scenario.seed)
    span = Fraction(sample_rate) / rate
    leader_samples = nearest_fraction(Fraction(leader_frames) * span)
    audio_capture = nearest_fraction(Fraction(capture_frames) * span)
    jump_sample = (nearest_fraction(Fraction(scenario.skip_at) * span)
                   if scenario.skip_at is not None else None)

    # 设备与放映机共用同一振荡比：画格与样本按同一比例映射到放映机时间轴。
    pictures = []
    for index in range(capture_frames):
        coordinate = wall_frame(scenario, index)
        if jump_sample is not None and index >= scenario.skip_at:
            coordinate += cycle_frames  # 放映机瞬间跳过一整个圈
        pictures.append(idle_picture(width, height, rng) if coordinate < leader_frames
                        else sensor_noise(video.frames[(coordinate - leader_frames) % cycle_frames], rng))

    pcm = array('h')
    for index in range(audio_capture):
        coordinate = wall_sample(scenario, index)
        if jump_sample is not None and index >= jump_sample:
            coordinate += cycle_samples  # 与画面同一次整圈前移
        for channel in range(channels):
            if coordinate < leader_samples:
                pcm.append(rng.randint(-24, 24))
            else:
                base = audio.pcm[(coordinate - leader_samples) % cycle_samples * channels + channel]
                pcm.append(min(32767, max(-32768, base + rng.randint(-18, 18))))

    # 漏格在设备侧一次删掉一格画面和对应的一段拾音，其后两路相位一致地前移。
    removed_pictures = []
    removed_samples = None
    if scenario.drop_at is not None:
        removed_pictures = [scenario.drop_at]
        first_sample = nearest_fraction(Fraction(scenario.drop_at) * span)
        last_sample = nearest_fraction(Fraction(scenario.drop_at + 1) * span)
        removed_samples = (min(first_sample, len(pcm) // channels),
                           min(last_sample, len(pcm) // channels))
        del pcm[removed_samples[0] * channels:removed_samples[1] * channels]
    kept = [frame for index, frame in enumerate(pictures) if index not in removed_pictures]

    recording = Video(width, height, rate, tuple(kept))
    recorded = Audio(sample_rate, channels, pcm)
    # 设备连续走了 capture_frames 格；振荡比改变它覆盖的放映机时长。
    duration = Fraction(capture_frames) / rate * (1 + scenario.skew)
    log = dict(version=1, kind=scenario.kind, label=scenario.label,
               started_at=stamp(STARTED), ended_at=stamp(STARTED + timedelta(seconds=float(duration))),
               frame_rate=[rate.numerator, rate.denominator], sample_rate=sample_rate,
               note='接收工位设备回录；只记起止时刻，不记每格时刻')
    truth = dict(kind=scenario.kind, label=scenario.label, leader=leader_frames,
                 capture_frames=capture_frames, skew=[scenario.skew.numerator, scenario.skew.denominator],
                 drop_at=scenario.drop_at, skip_at=scenario.skip_at,
                 frame_count=len(kept), sample_count=recorded.frames,
                 frame_gap=[scenario.drop_at, scenario.drop_at + 1] if scenario.drop_at is not None else None,
                 sample_gap=list(removed_samples) if removed_samples else None,
                 cycle_frames=cycle_frames, cycle_samples=cycle_samples,
                 observable=scenario.kind != 'skipped-turn')
    return encode_y4m(recording, kept), encode_wav(recorded), log, truth


def load_recording(directory):
    """读一份回录样例，返回画面、拾音与录制记录。"""
    root = Path(directory)
    try:
        picture = (root / 'recording.y4m').read_bytes()
        sound = (root / 'recording.wav').read_bytes()
        log = json_loads((root / 'log.json').read_bytes())
    except FileNotFoundError as exc:
        raise MediaError('回录目录缺少必要的 recording.y4m、recording.wav 或 log.json', status=404) from exc
    object_fields(log, ('version', 'kind', 'label', 'started_at', 'ended_at', 'frame_rate', 'sample_rate'),
                  optional=('note',))
    if log['version'] != 1:
        raise MediaError('录制记录版本不符')
    return parse_y4m(picture, minimum=2), parse_wav(sound), log


def write_recordings(bundle, output):
    """在一个不存在的新目录生成三种回录样例和总索引。"""
    _, video, audio = open_handoff(bundle)
    root = Path(output)
    if root.exists():
        raise MediaError('输出目录已存在，请换一个位置')
    root.mkdir(parents=True)
    entries = []
    try:
        for scenario in SCENARIOS:
            directory = root / scenario.kind
            directory.mkdir()
            picture, sound, log, truth = synthesize(video, audio, scenario)
            (directory / 'recording.y4m').write_bytes(picture)
            (directory / 'recording.wav').write_bytes(sound)
            (directory / 'log.json').write_bytes(json_bytes(log) + b'\n')
            (directory / 'truth.json').write_bytes(json_bytes(truth) + b'\n')
            entries.append(dict(kind=scenario.kind, label=scenario.label, directory=scenario.kind,
                                frames=truth['frame_count'], samples=truth['sample_count'],
                                started_at=log['started_at'], ended_at=log['ended_at'],
                                observable=truth['observable']))
    except OSError:
        rmtree(root)
        raise
    (root / 'index.json').write_bytes(json_bytes(dict(version=1, scenarios=entries)) + b'\n')
    return dict(version=1, scenarios=entries)
