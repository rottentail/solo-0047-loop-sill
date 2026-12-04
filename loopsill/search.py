from .errors import MediaError, integer
from .limits import MAX_SCAN_RADIUS
from .metrics import measure
from .selection import interpret

# 三个旧优先项的声画权重，顺序与界面选项保持一致。
FOCUS_WEIGHTS = {'balanced': (1, 1), 'picture': (3, 1), 'sound': (1, 3)}

# 带回的代表性取舍项上限：两个单维最佳锚点 + 综合锚点 + 少量帕累托折中。
TRADEOFF_LIMIT = 5
# 归一化距离不超过该阈值的候选视为“几乎一样”的近邻，只保留一个代表。
NEAR_DISTANCE = 0.22
# 维度代价展宽的下限，避免某一维整体平坦时把微小差异放大成“不同项”。
COST_SPREAD_FLOOR = 0.02
# 相对让步差小于该值时标注为声画均衡。
BALANCED_GAP_TOLERANCE = 0.12

SACRIFICE_LABELS = {
    'picture': '画面',
    'sound': '拾音',
    'balanced': '声画均衡',
}
ROLE_LABELS = {
    'balanced': '综合均衡',
    'picture': '画面优先',
    'sound': '拾音优先',
    'alternative': '折中代表',
}


def audio_cost_of(evidence):
    """拾音代价：各声道（跳变 + 十毫秒窗口均方根）均值的最差声道。"""
    return max((channel['jump'] + channel['window_rms']) / 2
               for channel in evidence['channels'])


def balanced_cost(item):
    return (item['picture_cost'] + item['sound_cost']) / 2


def _anchor_key(dimension):
    if dimension == 'picture':
        return lambda item: (item['picture_cost'], abs(item['delta']), item['delta'])
    if dimension == 'sound':
        return lambda item: (item['sound_cost'], abs(item['delta']), item['delta'])
    return lambda item: (balanced_cost(item), abs(item['delta']), item['delta'])


def _scales(candidates):
    picture_span = max(item['picture_cost'] for item in candidates) - \
        min(item['picture_cost'] for item in candidates)
    sound_span = max(item['sound_cost'] for item in candidates) - \
        min(item['sound_cost'] for item in candidates)
    return max(picture_span, COST_SPREAD_FLOOR), max(sound_span, COST_SPREAD_FLOOR)


def _distance(a, b, radius, picture_scale, sound_scale):
    """位置与两维代价都接近时距离才小，用于识别高度相似的近邻候选。"""
    delta_distance = abs(a['delta'] - b['delta']) / (2 * max(radius, 1))
    picture_distance = abs(a['picture_cost'] - b['picture_cost']) / picture_scale
    sound_distance = abs(a['sound_cost'] - b['sound_cost']) / sound_scale
    return max(delta_distance, picture_distance, sound_distance)


def _pareto_front(candidates):
    """声画两维都不被支配的候选，按画面代价升序扫描记录拾音最优。"""
    ordered = sorted(candidates, key=lambda item: (
        item['picture_cost'], item['sound_cost'], abs(item['delta']), item['delta']))
    front = []
    best_sound = float('inf')
    for item in ordered:
        if item['sound_cost'] < best_sound - 1e-12:
            front.append(item)
            best_sound = item['sound_cost']
    return front


def _annotate(item, roles, picture_best, sound_best, picture_span, sound_span):
    picture_gap = item['picture_cost'] - picture_best
    sound_gap = item['sound_cost'] - sound_best
    picture_ratio = picture_gap / picture_span
    sound_ratio = sound_gap / sound_span
    if abs(picture_ratio - sound_ratio) <= BALANCED_GAP_TOLERANCE:
        sacrifice = 'balanced'
    elif sound_ratio > picture_ratio:
        # 拾音离拾音最佳更远：保住了画面，代价落在声音上。
        sacrifice = 'sound'
    else:
        # 画面离画面最佳更远：保住了拾音，代价落在画面上。
        sacrifice = 'picture'

    if 'picture' in roles and 'sound' in roles:
        role = 'balanced'
    elif 'picture' in roles:
        role = 'picture'
    elif 'sound' in roles:
        role = 'sound'
    elif 'balanced' in roles:
        role = 'balanced'
    else:
        role = 'alternative'

    annotated = dict(item)
    annotated.update(
        balanced_cost=balanced_cost(item),
        roles=list(roles),
        role=role,
        tradeoff=role,
        sacrifice=sacrifice,
        sacrifice_label=SACRIFICE_LABELS[sacrifice],
        role_label=ROLE_LABELS[role],
        picture_gap=picture_gap,
        sound_gap=sound_gap,
        picture_relative_gap=picture_ratio,
        sound_relative_gap=sound_ratio,
    )
    if role == 'picture':
        headline = '画面最佳，取舍落在拾音' if sacrifice == 'sound' else '画面优先的代表性接缝'
    elif role == 'sound':
        headline = '拾音最佳，取舍落在画面' if sacrifice == 'picture' else '拾音优先的代表性接缝'
    elif role == 'balanced':
        headline = '综合分数最佳，声画两侧均衡' if sacrifice == 'balanced' else \
            ('综合锚点，画面让步较大' if sacrifice == 'picture' else '综合锚点，拾音让步较大')
    elif sacrifice == 'balanced':
        headline = '帕累托折中代表，声画差异都不大'
    elif sacrifice == 'picture':
        headline = '帕累托折中代表，偏拾音、画面让步较大'
    else:
        headline = '帕累托折中代表，偏画面、拾音让步较大'
    annotated['headline'] = headline
    return annotated


def select_tradeoffs(candidates, radius, limit=TRADEOFF_LIMIT):
    """从全部合法等长候选中挑少量互不雷同的取舍代表。

    保证画面最佳与拾音最佳两个极端各占一项（即使它们在综合排序里被近邻
    挤出前八）；与已选代表在位置和声画代价上都接近的近邻不重复占位；
    其余名额只从帕累托前沿里按综合质量递补真正不同的折中区域。
    """
    if not candidates:
        return []

    picture_scale, sound_scale = _scales(candidates)
    picture_best = min(candidates, key=_anchor_key('picture'))
    sound_best = min(candidates, key=_anchor_key('sound'))
    balanced_best = min(candidates, key=_anchor_key('balanced'))
    picture_span = max(item['picture_cost'] for item in candidates) - \
        min(item['picture_cost'] for item in candidates)
    sound_span = max(item['sound_cost'] for item in candidates) - \
        min(item['sound_cost'] for item in candidates)
    picture_span = max(picture_span, 1e-12)
    sound_span = max(sound_span, 1e-12)

    picked = []          # 已选代表（候选原字典）
    roles_by_delta = {}  # delta -> 该代表承载的锚点角色

    def nearest_distance(item):
        return min(_distance(item, other, radius, picture_scale, sound_scale)
                   for other in picked)

    def nearest_picked(item):
        return min(picked, key=lambda other:
                   _distance(item, other, radius, picture_scale, sound_scale))

    def seed(item, role):
        delta = item['delta']
        if delta in roles_by_delta:
            roles_by_delta[delta].append(role)
            return
        if picked and nearest_distance(item) <= NEAR_DISTANCE:
            # 与某个已选代表几乎一样：角色并入该簇代表，不让近邻挤走新项。
            roles_by_delta[nearest_picked(item)['delta']].append(role)
            return
        picked.append(item)
        roles_by_delta[delta] = [role]

    # 两个单维最佳是必须带回的取舍极端；综合最佳作为第三条锚点。
    seed(picture_best, 'picture')
    seed(sound_best, 'sound')
    seed(balanced_best, 'balanced')

    # 递补少量帕累托折中：按综合代价优先，且必须与已选代表足够不同。
    frontier = sorted(_pareto_front(candidates),
                      key=lambda item: (balanced_cost(item), abs(item['delta']), item['delta']))
    for item in frontier:
        if len(picked) >= limit:
            break
        if item['delta'] in roles_by_delta:
            continue
        if picked and nearest_distance(item) <= NEAR_DISTANCE:
            continue
        picked.append(item)
        roles_by_delta[item['delta']] = ['alternative']

    tradeoffs = [
        _annotate(item, roles_by_delta[item['delta']],
                  picture_best['picture_cost'], sound_best['sound_cost'],
                  picture_span, sound_span)
        for item in picked
    ]
    tradeoffs.sort(key=lambda item: (item['delta'], abs(item['delta']), item['delta']))
    return tradeoffs


def scan(capture, selection, radius, focus):
    radius = integer(radius, '搜索半径', 1, MAX_SCAN_RADIUS)
    if not isinstance(focus, str) or focus not in FOCUS_WEIGHTS:
        raise MediaError('候选优先项无效')
    picture_weight, sound_weight = FOCUS_WEIGHTS[focus]

    candidates = []
    omitted = 0
    for delta in range(-radius, radius + 1):
        raw = selection.record()
        raw.update(start=selection.start + delta, end=selection.end + delta)
        try:
            proposed = interpret(capture, raw)
        except MediaError:
            omitted += 1
            continue
        evidence = measure(capture, proposed)
        picture_cost = evidence['luma']
        sound_cost = audio_cost_of(evidence)
        cost = (picture_weight * picture_cost + sound_weight * sound_cost) / \
            (picture_weight + sound_weight)
        candidates.append(dict(
            selection=proposed.record(),
            evidence=evidence,
            delta=delta,
            cost=cost,
            picture_cost=picture_cost,
            sound_cost=sound_cost,
        ))

    # 原有等长搜索契约不变：按所选权重的综合代价、移动距离及方向取前八。
    candidates.sort(key=lambda item: (item['cost'], abs(item['delta']), item['delta']))
    rows = candidates[:8]
    tradeoffs = select_tradeoffs(candidates, radius)
    return dict(
        rows=rows,
        eligible=len(candidates),
        omitted=omitted,
        tradeoffs=tradeoffs,
        # 同一组代表性取舍的常用别名，便于工位脚本与接收端按不同口径取用。
        alternatives=tradeoffs,
        representatives=tradeoffs,
    )
