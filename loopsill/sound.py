from array import array

from .clock import nearest
from .pcm import Audio


def sample_from_span(audio, span, position, length, channel):
    """区间内的中心对齐线性采样，端点夹持。"""
    first, last = span
    width = last - first
    if width == length:
        return audio.sample(first + position, channel)
    scale = 2 * length
    location = (2 * position + 1) * width - length
    left, fraction = divmod(location, scale)
    if left < 0:
        return audio.sample(first, channel)
    if left >= width - 1:
        return audio.sample(last - 1, channel)
    a = audio.sample(first + left, channel)
    b = audio.sample(first + left + 1, channel)
    return nearest(a * (scale - fraction) + b * fraction, scale)


def render_frame(audio, plan, frame):
    """按单圈计划的绝对输出画格渲染一格 PCM，供整圈与局部切段共用。"""
    shot = plan.shots[frame]
    first, last = plan.output.span(frame)
    length = last - first
    tail = plan.source.span(shot.tail)
    samples = array('h')
    if shot.head is None and tail[1] - tail[0] == length:
        samples.extend(audio.pcm[tail[0] * audio.channels:tail[1] * audio.channels])
        return samples
    blend_start = plan.output.sample(len(plan.shots) - plan.overlap) if plan.overlap else 0
    blend_length = plan.output.sample(len(plan.shots)) - blend_start if plan.overlap else 0
    scale = max(1, blend_length - 1)
    head = plan.source.span(shot.head) if shot.head is not None else None
    for position in range(length):
        for channel in range(audio.channels):
            left = sample_from_span(audio, tail, position, length, channel)
            if head is not None:
                right = sample_from_span(audio, head, position, length, channel)
                weight = first - blend_start + position + 1
                if blend_length > 1:
                    weight -= 1
                left = nearest(left * (scale - weight) + right * weight, scale)
            samples.append(left)
    return samples


def render_sound(audio, plan):
    samples = array('h')
    for frame in range(len(plan.shots)):
        samples.extend(render_frame(audio, plan, frame))
    return Audio(audio.sample_rate, audio.channels, samples)
