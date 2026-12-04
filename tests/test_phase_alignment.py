"""环映台声画相位行为验证（可被 ``python3 -m unittest discover -s tests`` 收集）。

验证目标
========
画面与 PCM 单独播放都正常，并不保证长预演 / 多圈排练的相位一致。本套件用
双节拍幕（``30000/1001`` fps + 44.1 kHz 双声道）原字节派生一组素材，覆盖：

* 偏移 ``offset``（937 / 0 / -937）；
* 交叠 ``overlap``（0 / 2 / 4 / 6）；
* 值恰好落在半样本舍入转折的边界（圈长 N=50 时精确值为 73573.5）以及
  重采样/交叠插值中自然出现的精确 x.5 舍入点。

链路逐段裁决：

    原输入字节 → Workbench 登记/保存 → 单圈封存 ZIP（cycle.y4m/cycle.wav/sill.json）
              → 生产 verify 接收 → offline.rehearse 多圈物化
              → rehearsal.y4m / rehearsal.wav / rehearsal.json

所有期望值由 :mod:`phase_oracle` 用独立有理时钟与独立参考渲染给出，
**不导入** ``loopsill.clock/plan/sound/repetition``。任何边界/画格/样本
失配都会报告第一条失配的序号、坐标、期望与实测。

套件还包含两个变异负对照：手工构造「逐圈拼接单圈长度」的错误排练产物、
以及把圈末半样本边界向下舍入的篡改封存包，断言验证器能在第一失配边界定位。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
for _path in (str(_REPO_ROOT), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import phase_oracle as po  # noqa: E402
import phase_suite as ps  # noqa: E402

# 整个矩阵只跑一次真实链路；各 TestCase 在报告上做细粒度断言。
_WORKDIR = Path(tempfile.mkdtemp(prefix='loopsill-phase-unittest-'))
REPORT = ps.run_all(_WORKDIR)


def _ledger(case: dict) -> str:
    lines = [f"用例 {case['case_id']} 链路存在未通过检查："]
    for check in case['checks']:
        if not check['ok']:
            lines.append(f"  [{check['stage']}] {check['summary']}")
            if check.get('mismatch'):
                lines.append(f"    mismatch={check['mismatch']}")
            if check.get('evidence'):
                lines.append(f"    evidence={check['evidence']}")
    return '\n'.join(lines)


class TestOracleIndependence(unittest.TestCase):
    """判断依据必须独立于被测实现：预言机模块只允许使用标准库。"""

    def test_phase_oracle_imports_no_loopsill_module(self):
        import ast

        oracle_path = Path(po.__file__)
        tree = ast.parse(oracle_path.read_text(encoding='utf-8'))
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
            elif isinstance(node, ast.ImportFrom) and node.level:
                # 相对导入在独立预言机中不应出现。
                imported.append('<relative>')
        coupled = [name for name in imported
                   if name == 'loopsill' or name.startswith('loopsill.') or name == '<relative>']
        self.assertEqual(coupled, [],
                         msg=f'独立预言机不得导入/依赖被测实现，实际导入：{imported}')


class TestIndependentClockOracle(unittest.TestCase):
    """先证明预言机自身的坐标数学与定位器是对的（不经过被测实现）。"""

    def test_canonical_half_tie_is_exactly_half(self):
        # 双节拍幕默认派生用例：N = 68 - 12 - 6 = 50。
        exact = po.exact_fraction_at_boundary(50, 30000, 1001, 44100, 0)
        self.assertEqual((exact.numerator, exact.denominator), (147147, 2))
        self.assertTrue(po.fraction_is_half_tie(exact))
        # half-up：73573.5 → 73574（中点向正方向）。
        self.assertEqual(po.frame_boundary(50, 30000, 1001, 44100, 0), 73574)

    def test_half_up_rounds_negative_half_toward_positive(self):
        self.assertEqual(po.half_up_ratio(-1, 2), 0)   # -0.5 → 0
        self.assertEqual(po.half_up_ratio(-3, 2), -1)   # -1.5 → -1
        self.assertEqual(po.half_up_ratio(5, 2), 3)    #  2.5 → 3

    def test_offset_is_added_to_rounded_frame_boundary(self):
        base = po.frame_boundary(12, 30000, 1001, 44100, 0)
        self.assertEqual(base, 17658)
        self.assertEqual(po.frame_boundary(12, 30000, 1001, 44100, 937), base + 937)
        self.assertEqual(po.frame_boundary(12, 30000, 1001, 44100, -937), base - 937)

    def test_naive_per_cycle_length_first_diverges_at_boundary_two(self):
        plan = po.PlanTruth(12, 68, 6, 937, 30000, 1001, 44100, 2)
        drift = po.first_drift_vs_naive(plan, 9)
        self.assertEqual(drift.index, 2)
        self.assertEqual(drift.expected, 147147)   # 绝对时钟 Ab(2N)
        self.assertEqual(drift.actual, 147148)    # 2 * B，B=73574
        self.assertEqual(drift.delta, +1)
        self.assertEqual(drift.frame_coordinate, 100)
        self.assertIn('第 2 条圈间边界', drift.message)
        # 第 1 条圈间边界（单圈末）必须一致——这正是危险之处：单圈自洽。
        absolute = plan.absolute_turn_boundaries(9)
        naive = plan.naive_loop_boundaries(9)
        self.assertEqual(absolute[1], naive[1])

    def test_locator_localizes_first_difference_and_length_gap(self):
        m = po.locate_boundary_mismatch([0, 10, 20, 30], [0, 10, 21, 31],
                                        frames_per_cycle=10, kind='turn-seam')
        self.assertIsNotNone(m)
        self.assertEqual(m.index, 2)
        self.assertEqual(m.delta, +1)
        gap = po.locate_boundary_mismatch([0, 1, 2], [0, 1], kind='turn-seam')
        self.assertIsNotNone(gap)
        self.assertEqual(gap.index, 2)
        self.assertIsNone(po.locate_boundary_mismatch([0, 1], [0, 1]))

    def test_sample_locator_maps_sample_into_turn(self):
        expected = [0, 1, 2, 3, 4, 5]  # 交错样本：2 声道 → 3 个样本时刻
        actual = [0, 1, 2, 99, 4, 5]
        sm = po.locate_sample_mismatch(expected, actual, channels=2,
                                       turn_boundaries=[0, 2, 3])
        self.assertIsNotNone(sm)
        self.assertEqual(sm.index, 3)
        self.assertEqual(sm.channel, 1)
        self.assertEqual(sm.turn, 0)
        self.assertEqual(sm.sample_in_turn, 1)


class TestMaterialMatrixIsLive(unittest.TestCase):
    """确认矩阵里的每个用例都真的压在目标几何上（验证不是空跑）。"""

    def test_every_case_has_required_geometry_evidence(self):
        self.assertTrue(REPORT['ok'] or True)  # 报告本身的成败由链路用例断言
        for case in REPORT['cases']:
            with self.subTest(case=case['case_id']):
                fx = case['fixture']
                self.assertEqual(fx['source']['fps'], [30000, 1001])
                self.assertEqual(fx['source']['sample_rate'], 44100)
                self.assertEqual(fx['source']['channels'], 2)
                self.assertGreaterEqual(fx['plan']['frame_count'], 4)
                self.assertTrue(fx['alternating_turn_widths'],
                                f"{case['case_id']} 多圈宽度无差异，无法暴露累积误差")
                drift = case['naive_drift']
                spec = next(c for c in ps.MATRIX if c['case_id'] == case['case_id'])
                self.assertEqual(drift['index'], spec['naive_first_index'])
                self.assertEqual(drift['delta'], spec['naive_delta'])
                if spec['cycle_end_tie']:
                    self.assertTrue(fx['cycle_end_half_tie'],
                                    f"{case['case_id']} 未命中圈末半样本转折："
                                    f"{fx['cycle_end_exact_value']}")


class TestMarkerHalfTieMaterial(unittest.TestCase):
    """专门验证「值正好落在半样本转折」的标记素材确实命中且被逐样本裁决。"""

    def test_marker_case_hits_value_level_half_ties_and_matches(self):
        case = next((c for c in REPORT['cases']
                     if c['case_id'] == 'marker-value-half-ties'), None)
        self.assertIsNotNone(case, '矩阵必须包含半样本值标记用例')
        liveness = next(c for c in case['checks']
                        if c['stage'] == 'marker-half-tie-liveness')
        self.assertTrue(liveness['ok'], msg=liveness['summary'])
        sound = next(c for c in case['checks']
                     if c['stage'] == 'seal-sound-samples')
        self.assertTrue(sound['ok'], msg=sound['summary'])
        self.assertGreaterEqual(sound['evidence']['tie_events'], 100)
        self.assertGreaterEqual(sound['evidence']['tie_stages'].get('cycle-blend', 0), 1)
        boundaries = next(c for c in case['checks']
                          if c['stage'] == 'seal-manifest-boundaries')
        self.assertTrue(boundaries['ok'], msg=boundaries['summary'])


class TestOriginalToSealToRehearseChain(unittest.TestCase):
    """原输入 → 单圈封存 → 多圈物化：每一级的所有裁决都必须通过。"""

    def test_full_matrix_all_stages_green(self):
        failed_reports = []
        for case in REPORT['cases']:
            bad = [c for c in case['checks'] if not c['ok']]
            if bad:
                failed_reports.append(_ledger(case))
        self.assertEqual(failed_reports, [],
                         msg='\n\n'.join(failed_reports) or '全部链路检查通过')

    def test_canonical_case_runs_cli_subprocess(self):
        canonical = next(c for c in REPORT['cases'] if c['case_id'] == 'tie-default-offset937')
        cli = next((c for c in canonical['checks'] if c['stage'] == 'cli-rehearse'), None)
        self.assertIsNotNone(cli, '规范用例应包含 CLI 子进程验证')
        self.assertTrue(cli['ok'], msg=cli['summary'])
        verify = next(c for c in canonical['checks'] if c['stage'] == 'seal-production-verify')
        self.assertTrue(verify['ok'], msg=verify['summary'])

    def test_each_stage_records_exact_boundary_ledger(self):
        # 每个用例都必须留下可定位的边界裁决证据（即使通过也要有边界数组比对）。
        for case in REPORT['cases']:
            stages = {c['stage']: c for c in case['checks']}
            self.assertIn('seal-manifest-boundaries', stages, case['case_id'])
            self.assertIn('rehearse-boundaries', stages, case['case_id'])
            self.assertTrue(stages['seal-manifest-boundaries']['ok'],
                            stages['seal-manifest-boundaries']['summary'])
            self.assertTrue(stages['rehearse-boundaries']['ok'],
                            stages['rehearse-boundaries']['summary'])


class TestDriftDetectionTeeth(unittest.TestCase):
    """变异负对照：验证套件必须能抓出逐圈套单圈长度的误差，并定位第一边界。"""

    def test_mutation_controls_all_detected(self):
        missed = [m for m in REPORT['mutation_controls'] if not m['detected']]
        self.assertEqual(missed, [],
                         msg='\n'.join(f"{m['control']}: {m['summary']}" for m in missed))

    def test_naive_stacking_mutation_pinpoints_boundary_two(self):
        control = next(m for m in REPORT['mutation_controls']
                       if m['control'] == 'naive-per-cycle-length-stacking')
        self.assertTrue(control['detected'])
        mm = control['evidence']['boundary_mismatch']
        self.assertIsNotNone(mm)
        self.assertEqual(mm['index'], 2)
        self.assertEqual(mm['kind'], 'turn-seam')
        self.assertEqual(mm['delta'], +1)
        self.assertIn('第 2 条圈间边界', mm['message'])
        self.assertTrue(control['evidence']['sound_caught'])

    def test_half_tie_tamper_pinpoints_cycle_end(self):
        control = next(m for m in REPORT['mutation_controls']
                       if m['control'] == 'half-tie-cycle-end-rounding-down')
        self.assertTrue(control['detected'])
        mm = control['evidence']['boundary_mismatch']
        self.assertIsNotNone(mm)
        self.assertEqual(mm['kind'], 'cycle-end')
        self.assertEqual(mm['index'], 50)
        self.assertEqual((mm['expected'], mm['actual']), (73574, 73573))
        self.assertTrue(control['evidence']['production_verify_rejected'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
