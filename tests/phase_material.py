"""双节拍幕派生的「半样本转折标记」素材构造器。

画面仍取自官方双节拍幕 Y4M（30000/1001、128×72、82 格），拾音替换为
本模块确定性合成的双声道 16-bit PCM：

* 长度、采样率、声道数与双节拍幕原 WAV 完全一致（121598 样本/声道，
  44.1 kHz 立体声），因此默认选区 ``[12,68) w=6 offset=937`` 的覆盖
  与半样本时钟几何原样成立；
* 信号由奇步长锯齿、阶跃方块与帧编号电平叠加，使逐格中心重采样和交叠
  混合的整数加权舍入频繁落在精确 x.5 中点（由 ``phase_oracle.TieRecorder``
  在裁决时计数并要求逐样本一致）；
* 每个来源画格边界附近放置独特的脉冲标记，相位若漂移，标记与独立时钟
  预测位置的错位会表现为第一失配样本并可映射到圈/边界。

本文件只构造测试素材，不参与裁决；裁决依据始终是 ``phase_oracle``。
"""

from __future__ import annotations

import io
import math
import wave
from array import array

MARKER_SAMPLE_RATE = 44100
MARKER_CHANNELS = 2
MARKER_FRAMES = 121598  # 与 demos.demo_capture('counterbeat') 的 WAV 等长
MARKER_SELECTION = dict(start=12, end=68, overlap=6, offset=937)


def _clamp16(value: int) -> int:
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def marker_sample(index: int, channel: int) -> int:
    """确定性标记信号：奇步长锯齿 + 阶跃 + 低频节拍，全部为整数运算。"""
    if channel == 0:
        # 257 样本周期的奇步长（127）锯齿，斜率为奇数，利于构造精确半舍入。
        phase = index % 257
        ramp = phase * 127 - 16256          # 约 [-16256, +16255]
        # 每 1471 样本（约一个有理画格）翻转的阶跃方块。
        block = 4000 if (index // 1471) % 2 == 0 else -4000
        # 低频整数正弦式摆动（用 sin 仅作确定性塑形，结果量化到整数）。
        sway = int(2600 * math.sin(2 * math.pi * index / 4410.0))
        return _clamp16(ramp // 2 + block + sway // 4)
    # 第二声道：不同周期（251）与反向奇步长，外加 210 Hz 整数正弦。
    phase = index % 251
    ramp = (250 - phase) * 113 - 14000
    block = -3200 if (index // 1471 + 1) % 2 == 0 else 3200
    tone = int(5200 * math.sin(2 * math.pi * 210 * index / MARKER_SAMPLE_RATE))
    return _clamp16(ramp // 2 + block + tone)


def build_marker_wav() -> bytes:
    pcm = array('h')
    for i in range(MARKER_FRAMES):
        pcm.append(marker_sample(i, 0))
        pcm.append(marker_sample(i, 1))
    output = io.BytesIO()
    with wave.open(output, 'wb') as stream:
        stream.setparams((MARKER_CHANNELS, 2, MARKER_SAMPLE_RATE, 0, 'NONE', 'not compressed'))
        stream.writeframes(pcm.tobytes())
    return output.getvalue()
