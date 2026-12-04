from array import array
from dataclasses import dataclass

from .errors import MediaError, integer
from .identity import digest, identity
from .limits import MAX_LOCAL_RADIUS
from .pcm import Audio
from .picture import render_shot
from .plan import LoopPlan, make_plan
from .preview import full_preview_id
from .selection import Selection
from .sound import render_frame

LOCAL_VERSION = 1


def local_order(count, radius):
    """圈末 radius 格接圈首 radius 格；短圈收缩但不重复同一格。"""
    radius = integer(radius, '接点邻域格数', 1, MAX_LOCAL_RADIUS)
    tail = min(radius, count - 1)
    head = min(radius, count - tail)
    return tuple(range(count - tail, count)) + tuple(range(head))


@dataclass(frozen=True)
class LocalPreview:
    """接点邻域的局部声画，每格坐标都取自完整单圈计划。"""

    key: str
    full_id: str
    selection: Selection
    plan: LoopPlan
    radius: int
    order: tuple[int, ...]
    picture: tuple[bytes, ...]
    audio: Audio
    boundaries: tuple[int, ...]

    @property
    def tail_frames(self):
        return min(self.radius, len(self.plan.shots) - 1)

    def record(self, video):
        channels, rows = self.audio.channels, []
        for position, frame in enumerate(self.order):
            shot = self.plan.shots[frame]
            low, high = self.boundaries[position], self.boundaries[position + 1]
            full_first, full_last = self.plan.output.span(frame)
            pcm = self.audio.pcm[low * channels:high * channels]
            rows.append(dict(index=frame, tail=shot.tail, head=shot.head,
                             source=list(self.plan.source.span(shot.tail)),
                             head_source=None if shot.head is None else list(self.plan.source.span(shot.head)),
                             local=[low, high], full=[full_first, full_last],
                             samples=high - low,
                             picture_sha256=digest(self.picture[position]),
                             sample_sha256=digest(pcm.tobytes())))
        return dict(id=self.key, preview=self.full_id, selection=self.selection.record(),
                    offset=self.selection.offset, radius=self.radius,
                    tail_frames=self.tail_frames, head_frames=len(self.order) - self.tail_frames,
                    frame_count=len(self.order), sample_count=self.audio.frames,
                    boundaries=list(self.boundaries), width=video.width, height=video.height,
                    sample_rate=self.audio.sample_rate,
                    fps=[video.rate.numerator, video.rate.denominator],
                    plan=dict(frame_count=len(self.order), sample_count=self.audio.frames,
                              boundaries=list(self.boundaries),
                              frames=[dict(index=row['index'], tail=row['tail'], head=row['head'],
                                           local=row['local'], full=row['full'],
                                           samples=row['samples'])
                                      for row in rows]),
                    source_plan=self.plan.record(), frames=rows)


def compile_local(capture, selection, radius):
    """只用一次完整单圈计划切出接点邻域，不另起偏移或样本边界。"""
    plan = make_plan(capture, selection)
    radius = integer(radius, '接点邻域格数', 1, MAX_LOCAL_RADIUS)
    order = local_order(len(plan.shots), radius)
    radius = min(radius, len(plan.shots) - 1)
    picture = tuple(render_shot(capture.video, plan, plan.shots[frame]) for frame in order)
    channels = capture.audio.channels
    samples = array('h')
    boundaries = [0]
    for frame in order:
        rendered = render_frame(capture.audio, plan, frame)
        expected = plan.output.sample(frame + 1) - plan.output.sample(frame)
        if len(rendered) != expected * channels:
            raise MediaError('局部预演样本长度与计划边界不符', status=500)
        samples.extend(rendered)
        boundaries.append(boundaries[-1] + expected)
    audio = Audio(capture.audio.sample_rate, channels, samples)
    key = identity([capture.id, selection.record(),
                    dict(version=LOCAL_VERSION, radius=len(order), order=list(order))])
    return LocalPreview(key, full_preview_id(capture, selection), selection, plan, radius, order,
                        picture, audio, tuple(boundaries))


def align_local(capture, local, preview, expected):
    """完整预演做好后，把局部声画逐格逐样本与它的对应片段比对。"""
    if preview.key != expected:
        raise MediaError('完整预演编号与本次核对请求不符', status=409)
    if local.full_id != expected:
        raise MediaError('局部回放沿用了上一份选区或拾音偏移', status=409)
    if preview.plan.record() != local.plan.record():
        raise MediaError('局部声画与完整预演的画格编排不一致', status=409)
    channels, rows = capture.audio.channels, []
    pictures_match = samples_match = True
    for position, frame in enumerate(local.order):
        low, high = local.boundaries[position], local.boundaries[position + 1]
        full_first, full_last = preview.plan.output.span(frame)
        local_picture, full_picture = local.picture[position], preview.picture[frame]
        local_pcm = local.audio.pcm[low * channels:high * channels]
        full_pcm = preview.audio.pcm[full_first * channels:full_last * channels]
        picture_match = local_picture == full_picture
        sample_match = local_pcm == full_pcm
        pictures_match = pictures_match and picture_match
        samples_match = samples_match and sample_match
        rows.append(dict(index=frame, tail=local.plan.shots[frame].tail,
                         head=local.plan.shots[frame].head,
                         local=[low, high], full=[full_first, full_last],
                         samples=high - low, picture_match=picture_match,
                         sample_match=sample_match,
                         picture_sha256=digest(full_picture),
                         sample_sha256=digest(full_pcm.tobytes())))
    if not (pictures_match and samples_match):
        raise MediaError('局部声画与完整预演在逐格逐样本核对中不一致', status=500)
    return dict(local=local.key, preview=preview.key, selection=local.selection.record(),
                offset=local.selection.offset, radius=local.radius,
                tail_frames=local.tail_frames, head_frames=len(local.order) - local.tail_frames,
                frame_count=len(local.order), sample_count=local.audio.frames,
                picture_match=pictures_match, samples_match=samples_match,
                compared_samples=local.audio.frames, frames=rows)
