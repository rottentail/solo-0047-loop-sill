# 相位行为验证（phase behavioral verification）

这组验证回答一个问题：**画面和 PCM 单看都能播放时，长预演 / 多圈排练是否已经跑相位？**
所有期望都由独立预言机按项目规格重算，不与被测实现共享时钟、编排或渲染代码。

## 运行

```sh
python3 tests/run_phase_checks.py                 # 完整矩阵 + 变异自检，退出码 0/1
scripts/run-phase-checks.sh --json report.json   # 等价 shell 入口（参数透传）
python3 -m unittest discover -s tests -v         # 标准 unittest（15 个用例，含预言机不依赖 loopsill 的 AST 守卫）
```

仅依赖 Python 3.11 标准库；完整运行约 10 秒，中间工件写在临时目录，`--workdir` 可保留。

## 文件

| 文件 | 职责 |
| --- | --- |
| `phase_oracle.py` | 独立判断依据：`Fraction` 精确 half-up 有理时钟、选区/单圈编排推导、独立 Y4M/WAV/ZIP 读取器、独立画面与 PCM 参考渲染、边界/样本第一失配定位器、naive 逐圈累积模型与缺陷工件构造。**不导入 `loopsill` 的任何时钟/计划/声音/重复模块。** |
| `phase_material.py` | 由双节拍幕画面派生的半样本转折富集标记 PCM（44.1 kHz 立体声、与原 WAV 等长）。 |
| `phase_suite.py` | 编排层：调用真实生产入口（`Workbench` 登记/保存/封存、`offline.rehearse`、CLI 子进程 `verify`/`rehearse`），用预言机裁决并产出结构化报告与中文台账；含两个变异负对照。 |
| `test_phase_alignment.py` | unittest 用例：预言机数学、素材活性、8 个素材用例的全链路阶段检查、CLI 子进程、变异检出与首边界定位。 |
| `run_phase_checks.py` | 一键入口：打印台账、可选 `--json`、`--turns`、`--workdir`，失败返回 1。 |

## 覆盖的素材与链路

素材全部派生自官方「双节拍幕」（`30000/1001` fps、44.1 kHz 双声道、82 格）：

- 偏移 `offset`：`937`（官方）、`0`、`-937`；
- 交叠 `overlap`：`0 / 2 / 4 / 6`；
- 半样本转折：N=50 的用例圈末边界精确值为 `73573.5`（half-up 后 73574）；标记 PCM 在重采样/交叠中产生 563 个精确 x.5 舍入点；
- 圈数 9（平移跨度用例 12，`--turns` 可覆盖）。

链路：原输入字节 → 登记 → 保存稿 → 单圈封存 ZIP（`cycle.y4m`/`cycle.wav`/`sill.json`）
→ 生产 `verify_handoff` → `rehearse` 多圈物化 → `rehearsal.y4m`/`rehearsal.wav`/`rehearsal.json`，
规范用例另走 CLI 子进程。

## 如何读失配报告

- 边界级：`locate_boundary_mismatch` 逐序号比较，返回第一条失配的 `index`、
  绝对画格坐标（`index × N`）、`expected`、`actual`、`delta` 与中文 `message`。
  对 N=50 半样本族，naive 逐圈长度模型在**第 2 条圈间边界**首次失配
  （期望 147147 / 实测 147148 / Δ+1，绝对画格 100）。
- 样本级：`locate_sample_mismatch` 定位第一个交错样本，并映射到所属圈、
  圈内样本位置与该圈边界区间。
- 变异自检：套件自行构造「naive 逐圈拼接」排练产物与「圈末半样本向下舍入」
  篡改封存包，必须分别在边界 #2 与单圈末边界 #50 被定位，否则套件自身失败。
