"""相位行为验证套件的编排层。

本模块负责驱动**被测实现**的真实生产入口（``loopsill.workbench`` 登记/保存/
封存、``loopsill.offline.rehearse`` 多圈物化、以及 CLI 子进程），然后调用
:mod:`phase_oracle` 这个独立预言机逐边界、逐画格、逐样本裁决，并把第一条
失配边界的坐标放进报告。

裁决逻辑全部在 ``phase_oracle.py``；本模块只做流水线串联与证据收集。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO_ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import phase_oracle as po  # noqa: E402
import phase_material as pm  # noqa: E402
from loopsill.demos import demo_capture  # noqa: E402
from loopsill.errors import MediaError  # noqa: E402
from loopsill.offline import rehearse  # noqa: E402
from loopsill.verify import verify_handoff  # noqa: E402
from loopsill.workbench import Workbench  # noqa: E402

# 双节拍幕（30000/1001 fps，44.1 kHz 双声道）的官方建议选区。
BASE_SELECTION: dict[str, int] = dict(start=12, end=68, overlap=6, offset=937)

# 素材矩阵：同一对双节拍幕原字节派生，覆盖偏移、交叠与半样本转折族。
# naive_first 是「绝对画格时钟」与「逐圈套单圈长度」两种模型的首个分歧边界，
# 由预言机独立算出；这里同时在测试里固化关键签名以防预言机自身被改坏。
MATRIX: tuple[dict[str, Any], ...] = (
    dict(case_id='tie-default-offset937', title='默认双节拍幕：offset=937, w=6, 圈长 N=50 恰落 73573.5 半样本',
         selection=dict(BASE_SELECTION), turns=9, cli=True,
         naive_first_index=2, naive_delta=1, cycle_end_tie=True),
    dict(case_id='tie-offset-zero', title='零偏移同族 tie：offset=0, w=6, N=50',
         selection=dict(BASE_SELECTION, offset=0), turns=9,
         naive_first_index=2, naive_delta=1, cycle_end_tie=True),
    dict(case_id='tie-span0-56', title='平移跨度到 [0,56)：start=0,end=56,w=6,offset=0, 12 圈',
         selection=dict(start=0, end=56, overlap=6, offset=0), turns=12,
         naive_first_index=2, naive_delta=1, cycle_end_tie=True),
    dict(case_id='overlap-w0', title='无交叠：w=0, N=56，圈末精确值 82402.32',
         selection=dict(BASE_SELECTION, overlap=0), turns=9,
         naive_first_index=2, naive_delta=-1, cycle_end_tie=False),
    dict(case_id='overlap-w2', title='交叠 2 格：w=2, N=54',
         selection=dict(BASE_SELECTION, overlap=2), turns=9,
         naive_first_index=2, naive_delta=-1, cycle_end_tie=False),
    dict(case_id='overlap-w4', title='交叠 4 格：w=4, N=52',
         selection=dict(BASE_SELECTION, overlap=4), turns=9,
         naive_first_index=2, naive_delta=-1, cycle_end_tie=False),
    dict(case_id='offset-negative937', title='负偏移派生：offset=-937 仍完整覆盖',
         selection=dict(BASE_SELECTION, offset=-937), turns=9,
         naive_first_index=2, naive_delta=1, cycle_end_tie=True),
    dict(case_id='marker-value-half-ties',
         title='半样本值标记素材：双节拍幕画面 + 确定性奇步长标记 PCM（563 个精确 x.5 舍入点）',
         selection=dict(BASE_SELECTION), turns=9, material='marker-value-ties',
         naive_first_index=2, naive_delta=1, cycle_end_tie=True,
         min_tie_events=100, min_blend_tie_events=1),
)


@dataclass
class Check:
    stage: str
    ok: bool
    summary: str
    mismatch: dict[str, Any] | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dict(stage=self.stage, ok=self.ok, summary=self.summary,
                    mismatch=self.mismatch, evidence=self.evidence)


@dataclass
class CaseReport:
    case_id: str
    title: str
    selection: dict[str, int]
    turns: int
    ok: bool
    checks: list[Check]
    naive_drift: dict[str, Any]
    fixture: dict[str, Any]
    chain: Any = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return dict(case_id=self.case_id, title=self.title,
                    selection=self.selection, turns=self.turns, ok=self.ok,
                    checks=[c.to_dict() for c in self.checks],
                    naive_drift=self.naive_drift, fixture=self.fixture)


@dataclass
class ControlReport:
    control: str
    detected: bool
    summary: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dict(control=self.control, detected=self.detected,
                    summary=self.summary, evidence=self.evidence)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _mismatch_dict(m: po.BoundaryMismatch | po.SampleMismatch | None) -> dict[str, Any] | None:
    if m is None:
        return None
    return {k: getattr(m, k) for k in getattr(m, '__dataclass_fields__', {})}


def _sample_to_output_frame(plan: po.PlanTruth, sample_per_channel: int) -> int:
    bounds = plan.output_boundaries
    for frame in range(plan.frame_count):
        if bounds[frame] <= sample_per_channel < bounds[frame + 1]:
            return frame
    return plan.frame_count - 1


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
                    encoding='utf-8')


# ---------------------------------------------------------------------------
# 各阶段裁决
# ---------------------------------------------------------------------------


def check_fixture(spec: dict[str, Any], plan: po.PlanTruth,
                  src_y4m: po.Y4MTruth, sample_rate: int, channels: int,
                  src_sample_count: int) -> tuple[Check, dict[str, Any]]:
    """素材活性检查：确认派生素材真的带上了偏移/交叠/半样本转折，避免空转。"""
    sel = spec['selection']
    tie_frame = plan.frame_count
    exact_cycle_end = po.exact_fraction_at_boundary(
        tie_frame, plan.fps_num, plan.fps_den, plan.sample_rate, 0)
    cycle_end_tie = po.fraction_is_half_tie(exact_cycle_end)
    abs_b = plan.absolute_turn_boundaries(spec['turns'])
    widths = [abs_b[k + 1] - abs_b[k] for k in range(spec['turns'])]
    has_alternating_widths = len(set(widths)) > 1
    drift = po.first_drift_vs_naive(plan, spec['turns'])
    evidence = dict(
        source=dict(width=src_y4m.width, height=src_y4m.height,
                    fps=[src_y4m.fps_num, src_y4m.fps_den], frame_count=len(src_y4m.frames),
                    sample_rate=sample_rate, channels=channels,
                    source_sample_count=src_sample_count),
        plan=dict(span_frames=plan.span_frames, direct_count=plan.direct_count,
                  frame_count=plan.frame_count, overlap=plan.overlap, offset=plan.offset,
                  cycle_samples=plan.cycle_samples),
        cycle_end_exact_value=f'{exact_cycle_end.numerator}/{exact_cycle_end.denominator}',
        cycle_end_half_tie=cycle_end_tie,
        turn_widths=widths,
        alternating_turn_widths=has_alternating_widths,
        naive_first_index=drift.index, naive_delta=drift.delta,
    )
    problems = []
    if src_y4m.fps_num != 30000 or src_y4m.fps_den != 1001:
        problems.append('来源帧率不是双节拍幕的 30000/1001')
    if sample_rate != 44100 or channels != 2:
        problems.append('来源拾音不是双节拍幕的 44.1kHz 双声道')
    if sel['overlap'] == 0 and 'overlap' in spec['case_id']:
        pass
    if spec.get('cycle_end_tie') and not cycle_end_tie:
        problems.append(f'该用例要求圈末边界 {exact_cycle_end} 恰为半样本转折，实际不是')
    if not has_alternating_widths:
        problems.append('多圈绝对边界没有出现逐圈宽度差异，无法暴露累积误差')
    if drift.index != spec['naive_first_index'] or drift.delta != spec['naive_delta']:
        problems.append(
            f"预言机漂移签名与固化期望不符：实际首歧边界 #{drift.index} Δ{drift.delta:+d}，"
            f"期望 #{spec['naive_first_index']} Δ{spec['naive_delta']:+d}")
    ok = not problems
    summary = '素材几何齐备：有理时钟、偏移、交叠与半样本转折均已命中' if ok else '素材几何检查失败：' + '；'.join(problems)
    return Check('fixture-geometry', ok, summary, evidence=evidence), evidence


def check_seal_blob(spec: dict[str, Any], plan: po.PlanTruth, blob: bytes,
                    source_picture: bytes, source_sound: bytes,
                    *, run_production_verify: bool = True) -> list[Check]:
    """裁决单圈封存包：清单边界、cycle.y4m 逐格、cycle.wav 逐样本。

    ``source_picture/source_sound`` 是该用例的**原始输入字节**（双节拍幕
    派生材料），独立参考渲染只从它们与规格坐标出发。
    """
    checks: list[Check] = []
    members = po.read_zip_members(blob)
    manifest = json.loads(members['sill.json'].decode('utf-8'))
    expected_bounds = plan.output_boundaries

    # 0) 被测实现自己的接收核验也必须通过（结构/摘要/事实一致性）。
    if run_production_verify:
        try:
            verify_handoff(blob)
            checks.append(Check('seal-production-verify', True,
                                '生产接收端 verify_handoff 接受该环带（结构、摘要、清单事实一致）'))
        except MediaError as exc:
            checks.append(Check('seal-production-verify', False,
                                f'生产接收端拒绝环带：{exc}'))

    # 1) 清单中的输出边界必须与独立时钟逐点一致。
    plan_record = manifest['output']['plan']
    actual_bounds = list(plan_record['boundaries'])
    bm = po.locate_boundary_mismatch(
        expected_bounds, actual_bounds,
        frames_per_cycle=plan.frame_count, kind='cycle-end')
    count_ok = (plan_record.get('frame_count') == plan.frame_count
                and plan_record.get('sample_count') == plan.cycle_samples)
    if bm is None and count_ok:
        checks.append(Check('seal-manifest-boundaries', True,
                            f'清单 {len(actual_bounds)} 条输出边界与独立有理时钟完全一致，'
                            f'单圈 {plan.frame_count} 格 / {plan.cycle_samples} 样本'))
    else:
        detail = bm.message if bm else '边界数组一致但 frame_count/sample_count 声明不符'
        checks.append(Check('seal-manifest-boundaries', False, detail,
                            _mismatch_dict(bm),
                            dict(expected_frame_count=plan.frame_count,
                                  actual_frame_count=plan_record.get('frame_count'),
                                  expected_sample_count=plan.cycle_samples,
                                  actual_sample_count=plan_record.get('sample_count'))))

    # 2) cycle.y4m：独立读取 + 独立画面参考渲染，定位第一失配画格。
    cyc_y4m = po.read_y4m(members['cycle.y4m'])
    src_y4m = po.read_y4m(source_picture)
    exp_picture = po.render_picture_reference(src_y4m.frames, plan)
    first_bad_frame = next((i for i in range(len(exp_picture))
                            if exp_picture[i] != cyc_y4m.frames[i]), None)
    header_ok = (cyc_y4m.width == src_y4m.width and cyc_y4m.height == src_y4m.height
                 and (cyc_y4m.fps_num, cyc_y4m.fps_den) == (plan.fps_num, plan.fps_den)
                 and len(cyc_y4m.frames) == plan.frame_count)
    if first_bad_frame is None and header_ok:
        checks.append(Check('seal-picture-frames', True,
                            f'cycle.y4m {plan.frame_count} 格与独立画面参考逐字节一致'
                            '（直通复制 + 交叠格中心插值）'))
    else:
        shot = plan.shots[first_bad_frame] if first_bad_frame is not None else None
        mapping = (dict(output_frame=first_bad_frame, tail_source_frame=shot.tail,
                        head_source_frame=shot.head, blend_index=shot.blend_index)
                   if shot is not None else None)
        checks.append(Check('seal-picture-frames', False,
                            f'cycle.y4m 第一失配画格为输出格 #{first_bad_frame}；'
                            f'来源映射 {mapping}；头格式一致={header_ok}',
                            evidence=dict(first_bad_frame=first_bad_frame, mapping=mapping,
                                          header_ok=header_ok)))

    # 3) cycle.wav：独立参考音频逐样本裁决，定位第一失配样本及其所属输出格/边界。
    cyc_sr, cyc_ch, cyc_pcm = po.read_wav_pcm(members['cycle.wav'])
    src_sr, src_ch, src_pcm = po.read_wav_pcm(source_sound)
    ties = po.TieRecorder()
    exp_sound = po.render_sound_reference(src_sr, src_ch, src_pcm, plan, ties)
    sm = po.locate_sample_mismatch(exp_sound, cyc_pcm, cyc_ch)
    tie_stages: dict[str, int] = {}
    for event in ties.events:
        tie_stages[event['stage']] = tie_stages.get(event['stage'], 0) + 1
    facts_ok = (cyc_sr == plan.sample_rate and cyc_ch == plan.channels
                and len(cyc_pcm) // cyc_ch == plan.cycle_samples)
    if sm is None and facts_ok:
        checks.append(Check('seal-sound-samples', True,
                            f'cycle.wav {plan.cycle_samples} 样本/声道与独立音频参考逐样本一致；'
                            f'渲染过程命中 {len(ties.events)} 个精确半样本舍入转折 '
                            f'（按阶段 {tie_stages}）',
                            evidence=dict(tie_events=len(ties.events), tie_stages=tie_stages,
                                          expected_samples=len(exp_sound),
                                          actual_samples=len(cyc_pcm))))
    else:
        frame_hint = None
        if sm is not None and sm.index is not None:
            per_channel = sm.index // cyc_ch
            frame_hint = _sample_to_output_frame(plan, per_channel)
        checks.append(Check('seal-sound-samples', False,
                            (f'cycle.wav 第一失配样本：{sm}' if sm else
                             f'cycle.wav 格式/长度不符 facts_ok={facts_ok}'),
                            _mismatch_dict(sm),
                            dict(first_output_frame=frame_hint,
                                 tie_events=len(ties.events), tie_stages=tie_stages,
                                 expected_samples=len(exp_sound),
                                 actual_samples=len(cyc_pcm))))
    return checks


def check_rehearsal_dir(plan: po.PlanTruth, cycle_y4m: po.Y4MTruth,
                        cycle_pcm: list[int], cycle_channels: int,
                        reh_dir: Path, turns: int) -> list[Check]:
    """裁决多圈物化目录：rehearsal.json 边界、rehearsal.y4m 逐圈逐格、rehearsal.wav 逐样本。"""
    checks: list[Check] = []
    reh_json = json.loads((reh_dir / 'rehearsal.json').read_text(encoding='utf-8'))
    abs_bounds = plan.absolute_turn_boundaries(turns)

    bm = po.locate_boundary_mismatch(
        abs_bounds, list(reh_json['turn_samples']),
        frames_per_cycle=plan.frame_count, kind='turn-seam')
    count_ok = reh_json.get('sample_count') == abs_bounds[-1]
    if bm is None and count_ok:
        checks.append(Check('rehearse-boundaries', True,
                            f'rehearsal.json 的 {turns + 1} 条圈边界全部落在绝对画格时钟上，'
                            f'末边界 {abs_bounds[-1]} 样本（逐圈宽度 {[abs_bounds[k+1]-abs_bounds[k] for k in range(turns)]}）'))
    else:
        checks.append(Check('rehearse-boundaries', False,
                            bm.message if bm else '边界一致但 sample_count 声明不符',
                            _mismatch_dict(bm),
                            dict(expected_last=abs_bounds[-1],
                                  actual_sample_count=reh_json.get('sample_count'))))

    # 画面：多圈 Y4M 必须是单圈 cycle.y4m 的逐格重复。
    reh_y4m = po.read_y4m((reh_dir / 'rehearsal.y4m').read_bytes())
    first_bad: tuple[int, int] | None = None
    for turn in range(turns):
        for frame in range(plan.frame_count):
            idx = turn * plan.frame_count + frame
            if idx >= len(reh_y4m.frames) or reh_y4m.frames[idx] != cycle_y4m.frames[frame]:
                first_bad = (turn, frame)
                break
        if first_bad is not None:
            break
    picture_count_ok = len(reh_y4m.frames) == plan.frame_count * turns
    if first_bad is None and picture_count_ok:
        checks.append(Check('rehearse-picture-frames', True,
                            f'rehearsal.y4m {len(reh_y4m.frames)} 格 = {turns} 圈 × '
                            f'{plan.frame_count} 格，与封存 cycle.y4m 逐字节一致'))
    else:
        checks.append(Check('rehearse-picture-frames', False,
                            f'rehearsal.y4m 第一失配画格定位到第 {first_bad[0] + 1} 圈 '
                            f'圈内第 {first_bad[1]} 格（绝对画格 '
                            f'{first_bad[0] * plan.frame_count + first_bad[1]}）'
                            if first_bad else 'rehearsal.y4m 画格总数不符',
                            evidence=dict(first_bad_turn=first_bad[0] if first_bad else None,
                                          first_bad_in_cycle_frame=first_bad[1] if first_bad else None,
                                          expected_frames=plan.frame_count * turns,
                                          actual_frames=len(reh_y4m.frames))))

    # 声音：独立多圈参考（绝对边界 + 逐圈整圈中心重采样）逐样本裁决。
    _, reh_ch, reh_pcm = po.read_wav_pcm((reh_dir / 'rehearsal.wav').read_bytes())
    exp_reh = po.render_rehearsal_reference(cycle_pcm, cycle_channels, plan, turns)
    sm = po.locate_sample_mismatch(exp_reh, reh_pcm, reh_ch, abs_bounds)
    length_ok = len(reh_pcm) // reh_ch == abs_bounds[-1]
    if sm is None and length_ok:
        checks.append(Check('rehearse-sound-samples', True,
                            f'rehearsal.wav {abs_bounds[-1]} 样本/声道与独立多圈参考逐样本一致'))
    else:
        checks.append(Check('rehearse-sound-samples', False,
                            f'rehearsal.wav 第一失配：{sm}' if sm else 'rehearsal.wav 长度不符',
                            _mismatch_dict(sm),
                            dict(expected_samples=len(exp_reh), actual_samples=len(reh_pcm),
                                  turn_boundaries=abs_bounds)))
    return checks


def check_cli_rehearse(zip_path: Path, plan: po.PlanTruth, turns: int,
                      cli_out: Path) -> Check:
    """通过真实 CLI 子进程跑 verify + rehearse，再用预言机裁决其边界。"""
    env = dict(os.environ)
    env['PYTHONPATH'] = str(REPO_ROOT) + os.pathsep + env.get('PYTHONPATH', '')
    verify_proc = subprocess.run(
        [sys.executable, '-m', 'loopsill', 'verify', str(zip_path)],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=120)
    if verify_proc.returncode != 0:
        return Check('cli-verify', False,
                     f'CLI verify 退出码 {verify_proc.returncode}：{verify_proc.stderr.strip()[:300]}')
    if cli_out.exists():
        shutil.rmtree(cli_out)
    proc = subprocess.run(
        [sys.executable, '-m', 'loopsill', 'rehearse', str(zip_path), str(cli_out),
         '--turns', str(turns)],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        return Check('cli-rehearse', False,
                     f'CLI rehearse 退出码 {proc.returncode}：{proc.stderr.strip()[:300]}')
    data = json.loads((cli_out / 'rehearsal.json').read_text(encoding='utf-8'))
    abs_bounds = plan.absolute_turn_boundaries(turns)
    bm = po.locate_boundary_mismatch(abs_bounds, list(data['turn_samples']),
                                     frames_per_cycle=plan.frame_count, kind='turn-seam')
    if bm is None:
        return Check('cli-rehearse', True,
                     f'CLI 子进程 verify+rehearse 成功，{turns} 圈边界与独立时钟一致'
                     f'（末边界 {abs_bounds[-1]}）')
    return Check('cli-rehearse', False, bm.message, _mismatch_dict(bm))


# ---------------------------------------------------------------------------
# 单 case 全链路
# ---------------------------------------------------------------------------


def run_case(spec: dict[str, Any], picture: bytes, sound: bytes, work: Path) -> CaseReport:
    case_dir = work / spec['case_id']
    case_dir.mkdir(parents=True, exist_ok=True)
    selection = dict(spec['selection'])
    src_y4m = po.read_y4m(picture)
    src_sr, src_ch, src_pcm = po.read_wav_pcm(sound)
    plan = po.PlanTruth(selection['start'], selection['end'], selection['overlap'],
                        selection['offset'], src_y4m.fps_num, src_y4m.fps_den,
                        src_sr, src_ch)

    checks: list[Check] = []
    fixture_check, fixture_evidence = check_fixture(spec, plan, src_y4m, src_sr, src_ch,
                                                    len(src_pcm) // src_ch)
    checks.append(fixture_check)

    # 真实生产入口：登记 → 保存稿（预期稿号 0）→ 按 revision 封存。
    app = Workbench(str(case_dir / 'workbench'))
    item = app.register('相位验证派生-' + spec['case_id'], picture, sound, selection)
    draft = app.save(item['id'], selection, 0)
    frozen = app.freeze(item['id'], int(draft['revision']))
    zip_blob = app.store.handoff(frozen['id'])[1]
    zip_path = case_dir / 'cycle.zip'
    zip_path.write_bytes(zip_blob)

    seal_checks = check_seal_blob(spec, plan, zip_blob, picture, sound)
    checks.extend(seal_checks)

    # 标记素材的半样本转折活性门槛：值级 x.5 舍入点必须确实大量出现，
    # 且交叠混合阶段至少有一个，否则该用例属于空转。
    if spec.get('min_tie_events') is not None:
        sound_check = next(c for c in seal_checks if c.stage == 'seal-sound-samples')
        tie_events = int(sound_check.evidence.get('tie_events', 0))
        blend_ties = int(sound_check.evidence.get('tie_stages', {}).get('cycle-blend', 0))
        ok_ties = tie_events >= spec['min_tie_events'] and blend_ties >= spec.get('min_blend_tie_events', 0)
        checks.append(Check(
            'marker-half-tie-liveness', ok_ties,
            (f'标记素材在单圈渲染中产生 {tie_events} 个精确半样本舍入点'
             f'（交叠混合 {blend_ties} 个），达到门槛 '
             f'≥{spec["min_tie_events"]} / 交叠 ≥{spec.get("min_blend_tie_events", 0)}'
             if ok_ties else
             f'半样本转折不足：总 {tie_events}（要求 ≥{spec["min_tie_events"]}），'
             f'交叠 {blend_ties}（要求 ≥{spec.get("min_blend_tie_events", 0)}）'),
            evidence=dict(tie_events=tie_events, blend_tie_events=blend_ties,
                          tie_stages=sound_check.evidence.get('tie_stages'))))

    members = po.read_zip_members(zip_blob)
    cyc_y4m = po.read_y4m(members['cycle.y4m'])
    cyc_sr, cyc_ch, cyc_pcm = po.read_wav_pcm(members['cycle.wav'])

    reh_dir = case_dir / 'rehearsal'
    rehearse(zip_path, reh_dir, spec['turns'])
    checks.extend(check_rehearsal_dir(plan, cyc_y4m, cyc_pcm, cyc_ch, reh_dir,
                                      spec['turns']))

    if spec.get('cli'):
        checks.append(check_cli_rehearse(zip_path, plan, spec['turns'],
                                         case_dir / 'cli-rehearsal'))

    drift = po.first_drift_vs_naive(plan, spec['turns'])
    report = CaseReport(
        case_id=spec['case_id'], title=spec['title'], selection=selection,
        turns=spec['turns'], ok=all(c.ok for c in checks), checks=checks,
        naive_drift={k: getattr(drift, k) for k in getattr(drift, '__dataclass_fields__', {})},
        fixture=fixture_evidence,
        chain=dict(case_dir=case_dir, zip_path=zip_path, zip_blob=zip_blob, plan=plan,
                   members=members, cyc_y4m=cyc_y4m, cyc_pcm=cyc_pcm, cyc_ch=cyc_ch,
                   reh_dir=reh_dir, source_picture=picture, source_sound=sound))
    return report


# ---------------------------------------------------------------------------
# 负对照 / 变异：验证套件本身必须能抓住「逐圈套单圈长度」类缺陷
# ---------------------------------------------------------------------------


def run_mutation_controls(canonical: CaseReport, work: Path) -> list[ControlReport]:
    chain = canonical.chain
    plan: po.PlanTruth = chain['plan']
    turns = canonical.turns
    controls: list[ControlReport] = []

    # 变异 A：把单圈 WAV 原样拼接 T 次、边界写成 k*B —— 逐圈套单圈长度的典型错误。
    mut_dir = work / 'mutation-naive-stacking'
    mut_dir.mkdir(parents=True, exist_ok=True)
    buggy_wav = po.build_naive_rehearsal_wav(chain['members']['cycle.wav'], turns)
    (mut_dir / 'rehearsal.wav').write_bytes(buggy_wav)
    buggy_bounds = po.naive_turn_samples(chain['members']['cycle.wav'], turns)
    _write_json(mut_dir / 'rehearsal.json',
                dict(handoff='mutation-naive', turns=turns, turn_samples=buggy_bounds,
                     frame_count=plan.frame_count * turns,
                     fps=[plan.fps_num, plan.fps_den], sample_rate=plan.sample_rate,
                     sample_count=buggy_bounds[-1]))
    # 画面保持正确重复（该变异只针对音频/边界累积）。
    shutil.copyfile(chain['reh_dir'] / 'rehearsal.y4m', mut_dir / 'rehearsal.y4m')

    reh_checks = check_rehearsal_dir(plan, chain['cyc_y4m'], chain['cyc_pcm'],
                                     chain['cyc_ch'], mut_dir, turns)
    boundary_check = next(c for c in reh_checks if c.stage == 'rehearse-boundaries')
    sound_check = next(c for c in reh_checks if c.stage == 'rehearse-sound-samples')
    bm = boundary_check.mismatch
    boundary_caught = (not boundary_check.ok and bm is not None
                       and bm['index'] == canonical.naive_drift['index']
                       and bm['delta'] == canonical.naive_drift['delta'])
    sound_caught = not sound_check.ok
    detected = boundary_caught and sound_caught
    sound_detail = ''
    if sound_check.mismatch:
        smd = sound_check.mismatch
        sound_detail = (f"；内容级首个样本失配位于交错样本 #{smd['index']}"
                        f"（声道 {smd['channel']}，{smd.get('boundary_hint')}）")
    controls.append(ControlReport(
        'naive-per-cycle-length-stacking', detected,
        ('变异 A（ naive 逐圈拼接）被定位：' + boundary_check.summary
         + (sound_detail if sound_caught else '；但内容级未报警！')),
        dict(boundary_mismatch=bm, sound_mismatch=sound_check.mismatch,
             expected_index=canonical.naive_drift['index'],
             expected_delta=canonical.naive_drift['delta'],
             boundary_caught=boundary_caught, sound_caught=sound_caught)))

    # 变异 B：封存清单把恰好落在半样本转折的单圈末边界舍入成 B-1（丢中点）。
    tampered_blob = _tamper_cycle_end_boundary(chain['zip_blob'], plan)
    seal_checks = check_seal_blob(MATRIX[0], plan, tampered_blob,
                                  chain['source_picture'], chain['source_sound'],
                                  run_production_verify=True)
    bcheck = next(c for c in seal_checks if c.stage == 'seal-manifest-boundaries')
    sm = bcheck.mismatch
    oracle_caught = (not bcheck.ok and sm is not None
                     and sm['kind'] == 'cycle-end' and sm['index'] == plan.frame_count
                     and sm['expected'] == plan.cycle_samples
                     and sm['actual'] == plan.cycle_samples - 1)
    prod_rejected = any(c.stage == 'seal-production-verify' and not c.ok for c in seal_checks)
    controls.append(ControlReport(
        'half-tie-cycle-end-rounding-down', oracle_caught,
        ('变异 B（圈末半样本被向下舍入）被独立预言机定位到单圈末边界 #'
         f'{plan.frame_count}：期望 {plan.cycle_samples}，篡改值 {plan.cycle_samples - 1}'
         + ('；生产核验也拒绝了篡改包' if prod_rejected else '；注意：生产核验未拒绝篡改包')),
        dict(boundary_mismatch=sm, oracle_caught=oracle_caught,
             production_verify_rejected=prod_rejected)))
    return controls


def _tamper_cycle_end_boundary(zip_blob: bytes, plan: po.PlanTruth) -> bytes:
    members = po.read_zip_members(zip_blob)
    manifest = json.loads(members['sill.json'].decode('utf-8'))
    plan_record = manifest['output']['plan']
    plan_record['boundaries'][-1] = plan.cycle_samples - 1
    plan_record['sample_count'] = plan.cycle_samples - 1
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                separators=(',', ':')).encode('utf-8')
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_STORED) as bundle:
        for name, payload in members.items():
            bundle.writestr(name, manifest_bytes if name == 'sill.json' else payload)
    return out.getvalue()


# ---------------------------------------------------------------------------
# 总入口
# ---------------------------------------------------------------------------


def load_counterbeat_bytes() -> tuple[bytes, bytes, dict[str, int]]:
    picture, sound, selection = demo_capture('counterbeat')
    return picture, sound, dict(selection)


def run_all(workdir: str | Path | None = None,
            turns_override: int | None = None) -> dict[str, Any]:
    work = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix='loopsill-phase-'))
    work.mkdir(parents=True, exist_ok=True)
    counterbeat_picture, counterbeat_sound, official_selection = load_counterbeat_bytes()
    # 所有派生素材共用双节拍幕画面；标记用例替换为半样本转折富集的合成拾音。
    materials: dict[str, tuple[bytes, bytes]] = {
        'counterbeat': (counterbeat_picture, counterbeat_sound),
        'marker-value-ties': (counterbeat_picture, pm.build_marker_wav()),
    }

    specs: list[dict[str, Any]] = []
    for spec in MATRIX:
        if turns_override is not None:
            spec = dict(spec, turns=turns_override)
        specs.append(spec)

    cases: list[CaseReport] = []
    canonical = None
    for spec in specs:
        picture, sound = materials[spec.get('material', 'counterbeat')]
        report = run_case(spec, picture, sound, work)
        cases.append(report)
        if spec['case_id'] == MATRIX[0]['case_id']:
            canonical = report
    assert canonical is not None
    mutations = run_mutation_controls(canonical, work)

    report = dict(
        schema='loopsill-phase-verification/1',
        workdir=str(work),
        source=dict(kind='counterbeat-derived',
                    picture_bytes=len(counterbeat_picture),
                    counterbeat_sound_bytes=len(counterbeat_sound),
                    marker_sound_bytes=len(materials['marker-value-ties'][1]),
                    official_selection=official_selection),
        cases=[c.to_dict() for c in cases],
        mutation_controls=[m.to_dict() for m in mutations],
        ok=all(c.ok for c in cases) and all(m.detected for m in mutations),
    )
    return report


def format_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append('=' * 78)
    lines.append('环映台 · 声画相位行为验证（独立有理时钟预言机）')
    lines.append('=' * 78)
    src = report['source']
    lines.append(f"来源：双节拍幕派生 {src['picture_bytes']} 字节 Y4M + "
                 f"{src['counterbeat_sound_bytes']} 字节原 WAV"
                 f"（另构造 {src['marker_sound_bytes']} 字节半样本标记 WAV）；"
                 f"官方选区 {src['official_selection']}")
    for case in report['cases']:
        mark = 'PASS' if case['ok'] else 'FAIL'
        lines.append('-' * 78)
        lines.append(f"[{mark}] {case['case_id']}  turns={case['turns']}")
        lines.append(f"      {case['title']}")
        d = case['naive_drift']
        lines.append(f"      逐圈长度累积签名：{d['message']}")
        for check in case['checks']:
            cm = '  ✓' if check['ok'] else '  ✗'
            lines.append(f"{cm} {check['stage']}: {check['summary']}")
    lines.append('-' * 78)
    lines.append('负对照 / 变异（验证套件的发现能力自检）：')
    for control in report['mutation_controls']:
        mark = 'DETECTED' if control['detected'] else 'MISSED'
        lines.append(f"  [{mark}] {control['control']}: {control['summary']}")
    lines.append('=' * 78)
    lines.append('总体结果：' + ('全部通过（真实链路与独立预言机一致，且两类漂移均被定位）'
                              if report['ok'] else '存在失配或变异未被检出，见上方 ✗ 条目'))
    lines.append(f'工件目录：{report["workdir"]}')
    return '\n'.join(lines)
