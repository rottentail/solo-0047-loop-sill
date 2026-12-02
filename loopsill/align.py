"""对齐取证：把“看得见灯亮”的画格与“听得见敲击”的拾音瞬态配成证据，
推导有证据支持的有符号拾音偏移，并暴露近距双响与重复脉冲造成的候选歧义。

坐标约定与 selection/clock 一致：偏移 O 满足
    拾音样本 = Clock(画面帧率, 采样率, offset=O).sample(画格)
即零偏移时钟 ``Clock(rate, sr).sample(frame)`` 加上 O。
"""
from statistics import median

from .clock import Clock
from .errors import MediaError, integer
from .limits import MAX_SECONDS
from .selection import Selection, coverage_report, parse_selection
from .waveform import envelope

VOTE_TOLERANCE = 48          # 同一偏移投票的聚类容差（样本，含取整与点击误差）
ECHO_MIN_GAP = 40            # 近距回响的最小间隔（样本）
ECHO_MAX_GAP = 1200          # 近距回响的最大间隔（约 27 ms @44.1k）
PERIOD_MIN_GAP = 441         # 重复脉冲周期下限（10 ms）
PERIOD_MAX_SECONDS = 2
ALIAS_STEPS = 2              # 每个推荐偏移向外列出的周期别名阶数
MAX_MARKS = 64
AUTO_MAX_TRANSIENTS = 16


def _median(values):
    return int(median(values)) if values else 0


def cluster_votes(values, tolerance):
    """把一维整数投票按间距聚类；每簇给出中位数中心与残差 RMS。"""
    order = sorted(range(len(values)), key=lambda i: values[i])
    groups = []
    for index in order:
        value = int(values[index])
        if groups and value - groups[-1]['max'] <= tolerance:
            group = groups[-1]
            group['indices'].append(index)
            group['values'].append(value)
            group['max'] = value
        else:
            groups.append({'indices': [index], 'values': [value], 'max': value})
    clusters = []
    for group in groups:
        ordered = sorted(group['values'])
        mid = len(ordered) // 2
        if len(ordered) % 2:
            center = ordered[mid]
        else:
            center = (ordered[mid - 1] + ordered[mid]) // 2
        rms = (sum((value - center) ** 2 for value in ordered) / len(ordered)) ** .5
        clusters.append(dict(offset=int(center), support=list(group['indices']),
                             votes=len(ordered), residual_rms=round(rms, 2)))
    clusters.sort(key=lambda c: (-c['votes'], c['residual_rms'], abs(c['offset'])))
    return clusters


def detect_transients(audio):
    """基于样本间突变（起音通量）的轻量瞬态检测。

    返回按样本排序的事件：``sample`` 为突变最强处，``channels`` 为超过阈值的
    声道，``sided`` 表示双声道素材里只在单声道出现（与画面对不上的尖峰）。
    纯标准库、按窗口聚合，上传上限内可在请求内完成。
    """
    channels_total = audio.channels
    total = audio.frames
    win = 128
    stride = 48
    if total < 2:
        return []
    rows = []
    last_start = max(0, total - win)
    starts = list(range(0, last_start + 1, stride))
    if starts[-1] != last_start:
        starts.append(last_start)
    for start in starts:
        per_channel = []
        for channel in range(channels_total):
            step = channels_total
            base = start * channels_total + channel
            segment = audio.pcm[base:(start + win) * channels_total + channel:step]
            flux_peak = 0
            flux_at = start
            amplitude_peak = 0
            previous = audio.sample(start - 1, channel) if start > 0 else 0
            for k, value in enumerate(segment):
                delta = abs(value - previous)
                if delta > flux_peak:
                    flux_peak, flux_at = delta, start + k
                amplitude = abs(value)
                if amplitude > amplitude_peak:
                    amplitude_peak = amplitude
                previous = value
            per_channel.append(dict(flux=flux_peak, sample=flux_at, strength=amplitude_peak))
        rows.append((start + win // 2, per_channel))

    channel_events = []
    for channel in range(channels_total):
        flux_values = sorted(row[1][channel]['flux'] for row in rows)
        floor = flux_values[len(flux_values) // 2]
        threshold = max(600, floor * 6)
        peaks = []
        for index, (_center, per) in enumerate(rows):
            info = per[channel]
            if info['flux'] < threshold:
                continue
            lo, hi = max(0, index - 3), min(len(rows), index + 4)
            if all(info['flux'] >= rows[j][1][channel]['flux'] for j in range(lo, hi)):
                peaks.append((info['sample'], info['flux'], info['strength']))
        peaks.sort()
        merged = []
        for sample, flux, strength in peaks:
            if merged and sample - merged[-1]['sample'] <= 96:
                if flux > merged[-1]['flux']:
                    merged[-1] = dict(sample=sample, flux=flux, strength=strength)
            else:
                merged.append(dict(sample=sample, flux=flux, strength=strength))
        for event in merged:
            channel_events.append(dict(sample=event['sample'], channel=channel,
                                       strength=event['strength'], flux=event['flux']))

    channel_events.sort(key=lambda event: (event['sample'], -event['flux']))
    combined = []
    for event in channel_events:
        if combined and abs(event['sample'] - combined[-1]['sample']) <= 96:
            current = combined[-1]
            current['channels'].append(event['channel'])
            current['strength'] = max(current['strength'], event['strength'])
            if event['flux'] > current['flux']:
                current['sample'] = event['sample']
                current['flux'] = event['flux']
        else:
            combined.append(dict(sample=event['sample'], strength=event['strength'],
                                 flux=event['flux'], channels=[event['channel']]))
    for event in combined:
        event['channels'] = sorted(set(event['channels']))
        event['sided'] = channels_total == 2 and len(event['channels']) == 1
        event.pop('flux', None)
    combined.sort(key=lambda event: event['sample'])
    return combined


def detect_flash_frames(video):
    """从 Y 平面找出现明显白色灯亮爆发的画格（计数接近 255 的像素）。"""
    width, height = video.width, video.height
    plane = width * height
    scores = []
    for frame in video.frames:
        bright = sum(1 for value in frame[:plane] if value >= 252)
        scores.append(bright)
    threshold = max(24, plane // 384)
    return [index for index, score in enumerate(scores) if score >= threshold]


def estimate_period(transients, sample_rate):
    """从双侧（非单边）强瞬态的相邻间隔估计重复脉冲周期，取稳健中位数。"""
    samples = sorted(event['sample'] for event in transients if not event['sided'])
    gaps = []
    for previous, current in zip(samples, samples[1:]):
        gap = current - previous
        if PERIOD_MIN_GAP <= gap <= PERIOD_MAX_SECONDS * sample_rate:
            gaps.append(gap)
    return _median(gaps) if gaps else None


def evidence_brief(capture, bins=420):
    bins = integer(bins, '波形桶数', 16, 512)
    audio = capture.audio
    peaks = envelope(audio, 0, audio.frames, bins)
    return dict(sample_rate=audio.sample_rate, channels=audio.channels,
                audio_frames=audio.frames, bins=len(peaks[0]), peaks=peaks,
                transients=detect_transients(audio),
                flash_frames=detect_flash_frames(capture.video))


def parse_marks(capture, payload):
    if not isinstance(payload, list) or not payload:
        raise MediaError('请至少添加一对“灯亮画格 + 敲击样本”证据', status=400)
    if len(payload) > MAX_MARKS:
        raise MediaError(f'证据对最多 {MAX_MARKS} 组')
    max_frame = len(capture.video.frames) - 1
    total = capture.audio.frames
    zero_clock = Clock(capture.video.rate, capture.audio.sample_rate)
    marks = []
    for position, item in enumerate(payload):
        if not isinstance(item, dict):
            raise MediaError('证据格式无效')
        frame = integer(item.get('frame'), f'第 {position + 1} 组证据的画格', 0, max_frame)
        sample = integer(item.get('sample'), f'第 {position + 1} 组证据的样本', 0, total - 1)
        channel = item.get('channel')
        if channel is not None:
            channel = integer(channel, '证据声道', 0, capture.audio.channels - 1)
        vote = sample - zero_clock.sample(frame)
        marks.append(dict(frame=frame, sample=sample, channel=channel, vote=vote))
    return marks


def auto_pairs(capture, transients, flash_frames):
    """自动取证：把检出的灯亮画格与双侧敲击瞬态做全配对，投票簇即候选偏移。

    重复节拍下同一画格会与相隔整数周期的脉冲配对，因此这里故意保留全部配对，
    让周期歧义以“同票簇”的形式显式出现；单边尖峰不参与声画配对。
    """
    bilateral = [event for event in transients if not event['sided']]
    bilateral = sorted(bilateral, key=lambda event: -event['strength'])[:AUTO_MAX_TRANSIENTS]
    zero_clock = Clock(capture.video.rate, capture.audio.sample_rate)
    pairs = []
    for frame in flash_frames:
        for event in bilateral:
            channels = event['channels']
            channel = channels[0] if len(channels) == 1 else None
            pairs.append(dict(frame=frame, sample=event['sample'], channel=channel,
                              vote=event['sample'] - zero_clock.sample(frame)))
    return pairs


def _candidate_coverage(capture, base_selection, offset):
    if base_selection is None:
        return None
    shifted = Selection(base_selection.start, base_selection.end,
                        base_selection.overlap, offset)
    return coverage_report(capture, shifted)


def solve_alignment(capture, pairs, selection_payload=None):
    """对一组证据配对求解偏移候选，返回可直接序列化的结果。"""
    base_selection = parse_selection(capture, selection_payload) if selection_payload is not None else None
    transients = detect_transients(capture.audio)
    period = estimate_period(transients, capture.audio.sample_rate)
    limit = capture.audio.sample_rate * MAX_SECONDS

    clusters = cluster_votes([pair['vote'] for pair in pairs], VOTE_TOLERANCE)
    candidates = []

    def make(offset, kind, label, **extra):
        offset = int(offset)
        if abs(offset) > limit:
            return None
        candidate = dict(offset=offset, kind=kind, label=label, votes=0, support=[],
                         residual_rms=None, gap_samples=None, period_samples=None,
                         tags=[kind], recommended=False, alias_of=None, step=None,
                         direction=None,
                         coverage=_candidate_coverage(capture, base_selection, offset))
        candidate.update(extra)
        candidates.append(candidate)
        return candidate

    def near(offset, tolerance=VOTE_TOLERANCE):
        """找与假设偏移重合（含聚类容差）的既有候选，用于把歧义标注合并到同一行。"""
        match, distance = None, tolerance + 1
        for candidate in candidates:
            delta = abs(candidate['offset'] - offset)
            if delta <= distance:
                match, distance = candidate, delta
        return match

    for cluster in clusters:
        make(cluster['offset'], 'evidence', '证据投票偏移',
             votes=cluster['votes'], support=cluster['support'],
             residual_rms=cluster['residual_rms'])

    evidence_candidates = [candidate for candidate in candidates if candidate['kind'] == 'evidence']
    recommended = None
    if evidence_candidates:
        recommended = min(evidence_candidates,
                          key=lambda c: (-c['votes'],
                                         c['residual_rms'] if c['residual_rms'] is not None else 1e9,
                                         abs(c['offset'])))
        recommended['recommended'] = True
        recommended['label'] = '推荐偏移 · 证据最集中'

    # 近距双响：每条证据样本附近若还有一个双侧强瞬态，就产生“对齐到回响”的替代偏移。
    echo_votes = []
    for index, pair in enumerate(pairs):
        for event in transients:
            if event['sided']:
                continue
            lag = event['sample'] - pair['sample']
            if ECHO_MIN_GAP <= abs(lag) <= ECHO_MAX_GAP:
                echo_votes.append((pair['vote'] + lag, abs(lag), index))
    echo_gaps = []
    for cluster in cluster_votes([item[0] for item in echo_votes], VOTE_TOLERANCE):
        members = [echo_votes[j] for j in cluster['support']]
        gap = _median([item[1] for item in members])
        echo_gaps.append(gap)
        label = f'近距双响副本（相隔 {gap} 样本）'
        merged = near(cluster['offset'])
        if merged is not None:
            merged['gap_samples'] = gap
            if 'echo' not in merged['tags']:
                merged['tags'].append('echo')
            merged['label'] = f'{merged["label"]} ＋ {label}'
        else:
            make(cluster['offset'], 'echo', label, votes=len(members),
                 support=sorted({item[2] for item in members}),
                 residual_rms=cluster['residual_rms'], gap_samples=gap)

    # 重复脉冲周期别名：从最强证据簇向外平移整数个脉冲周期；
    # 若全配对聚类里已有同位置的周期交叉簇，就把周期标注合并到该证据行。
    if recommended is not None and period:
        for step in range(1, ALIAS_STEPS + 1):
            for direction in (-1, 1):
                alias = recommended['offset'] + direction * step * period
                label = f'重复脉冲周期错位（{direction:+d} × {period} 样本）'
                merged = near(alias)
                if merged is not None:
                    merged['period_samples'] = period
                    if 'periodic' not in merged['tags']:
                        merged['tags'].append('periodic')
                    merged['label'] = f'{merged["label"]} ＋ {label}'
                else:
                    make(alias, 'periodic', label, period_samples=period,
                         alias_of=recommended['offset'], step=step, direction=direction)

    kind_rank = {'evidence': 0, 'echo': 1, 'periodic': 2}
    candidates.sort(key=lambda c: (not c['recommended'],
                                   kind_rank.get(c['kind'], 9),
                                   -c['votes'], c['residual_rms'] is None,
                                   c['residual_rms'] if c['residual_rms'] is not None else 0,
                                   abs(c['offset'])))

    spikes = [dict(sample=event['sample'], channels=event['channels'], strength=event['strength'])
              for event in transients if event['sided']]
    messages = []
    if recommended is not None:
        messages.append(f' {recommended["votes"]} 组证据集中在偏移 {recommended["offset"]:+d} 样本')
    if echo_gaps:
        messages.append(f'开场一拍存在相隔约 {_median(echo_gaps)} 样本的近距回响，可改选回响对齐')
    if period:
        messages.append(f'重复脉冲周期约 {period} 样本，偏移相差整周期时同样成立，需按证据人工改选')
    if spikes:
        messages.append(f'右/单声道另有 {len(spikes)} 个与灯亮无关的单边尖峰，未纳入声画配对')
    ambiguity = dict(
        ambiguous=len(candidates) > 1,
        echo=bool(echo_gaps), echo_gap_samples=_median(echo_gaps) if echo_gaps else None,
        repeated_pulses=period is not None, period_samples=period,
        one_sided_spikes=spikes,
        message='；'.join(messages) if messages else '证据不足以形成多个候选',
    )
    recommended_offset = recommended['offset'] if recommended else None
    coverage = None
    if base_selection is not None and recommended_offset is not None:
        coverage = _candidate_coverage(capture, base_selection, recommended_offset)
    return dict(mode='manual', recommended_offset=recommended_offset,
                ambiguity=ambiguity, candidates=candidates,
                marks=[dict(frame=p['frame'], sample=p['sample'], channel=p['channel'],
                            vote=p['vote']) for p in pairs],
                transients=transients, flash_frames=detect_flash_frames(capture.video),
                coverage=coverage)


def align_evidence(capture, marks_payload, selection_payload=None, auto=False):
    transients = detect_transients(capture.audio)
    flash_frames = detect_flash_frames(capture.video)
    if auto or marks_payload is None:
        pairs = auto_pairs(capture, transients, flash_frames)
        if not pairs:
            raise MediaError('未能从素材自动找到灯亮与敲击对照，请在画格条和波形上手动点选证据',
                              status=422)
        result = solve_alignment(capture, pairs, selection_payload)
        result['mode'] = 'auto'
        # 把推荐簇对应的配对回给前端，便于人工复核、删除或改点。
        best = next((c for c in result['candidates'] if c['recommended']), None)
        if best is not None:
            result['marks'] = [result['marks'][i] for i in best['support']
                               if i < len(result['marks'])]
        return result
    marks = parse_marks(capture, marks_payload)
    return solve_alignment(capture, marks, selection_payload)
