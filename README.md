# 环映台 Loop Sill

环映台用于检查展陈素材首尾接缝。把 Y4M 画面和 PCM WAV 拾音登记为一对，可搜索相近接点、观察波形、跨缝试听，再把指定接缝稿封存为可移交环带。

## 启动

需要 Python 3.11 或更新版本和支持 Web Audio 的现代浏览器。Python 端只用标准库，网页无在线依赖。

```sh
python3 -m loopsill serve --port 8787
```

打开 `http://127.0.0.1:8787`。点击「载入青幕摆灯」试放整帧率素材，或点击「载入双节拍幕」试放 30000/1001 格/秒与 44.1 kHz 双声道组合。测量接缝后可搜索等长候选，再生成预演并跨缝播放。保存一稿后可从历史区打开、封存并下载环带。状态默认保存在 `.loopsill-data`，可用 `--data` 指定其他目录。

## 本地接收与演练

```sh
python3 -m loopsill demo counterbeat ./demo-counterbeat
python3 -m loopsill verify ./loop-example.zip
python3 -m loopsill rehearse ./loop-example.zip ./rehearsal --turns 9
```

`demo` 创建可上传的 `capture.y4m`、`capture.wav` 和建议选区。`verify` 输出核验后的清单。`rehearse` 创建画面 `rehearsal.y4m`、拾音 `rehearsal.wav` 与每圈样本边界 `rehearsal.json`。生成目录须不存在。输入上限、选区、交叠和时钟规则见项目规格。

`python3 -m loopsill walkthrough preview` 运行一次用完即清理的生产演练。其他演练名为 `ingest`、`measure`、`scan`、`save`、`inspect`、`freeze`、`download`、`verify` 和 `rehearse`。

## 相位行为验证（可自动重跑）

画面与 PCM 单路各自能播，并不保证长预演和多圈排练仍同相。`tests/` 下提供一组仅依赖 Python 标准库的行为验证，判断依据是独立预言机 `tests/phase_oracle.py`：它**不导入** `loopsill.clock/plan/sound/repetition`，只按规格用精确有理运算重算 `round_half_up(frame × sample_rate / fps) + offset`、选区编排、逐格画面与逐样本音频参考，并自带最小 Y4M/WAV/ZIP 读取器。

```sh
python3 tests/run_phase_checks.py                  # 完整矩阵 + 变异自检；退出码即结论
scripts/run-phase-checks.sh --json report.json     # 等价 shell 入口，可落结构化报告
python3 -m unittest discover -s tests -v           # 标准 unittest 收集（15 个用例，含预言机独立性守卫）
```

素材由官方「双节拍幕」字节派生（30000/1001 格每秒、44.1 kHz 双声道），矩阵覆盖偏移 `937 / 0 / -937`、交叠 `0 / 2 / 4 / 6`，以及圈长 N=50 时圈末边界精确落在 `73573.5` 的半样本转折；`tests/phase_material.py` 另合成奇步长标记 PCM，在逐格重采样与交叠混合中产生数百个精确 x.5 舍入点，套件断言转折计数并逐样本比对。

每条用例都沿真实生产入口走完全链：`Workbench` 登记 → 保存稿 → 封存 ZIP（`cycle.y4m`、`cycle.wav`、`sill.json`）→ 生产 `verify_handoff` 接收 → `offline.rehearse` 多圈物化；规范用例还经 CLI 子进程执行 `verify` 与 `rehearse`。预言机逐边界、逐画格、逐交错样本裁决，失败时报告**第一条失配边界**的序号、绝对画格坐标、期望/实测样本与偏差，并把首个样本失配映射到具体圈与圈内位置。

靶心不变量是：多圈边界必须取绝对画格时钟 `boundary(N·k)`；把单圈长度 `B = boundary(N)` 逐圈相加的错误模型 `k·B` 在 N=50 族中于**第 2 条圈间边界**首次失配（绝对时钟期望 147147，累积模型得 147148，偏差 +1 样本）。套件内置两个变异负对照：手工构造 naive 逐圈拼接的排练产物、以及把圈末半样本边界向下舍入的篡改封存包，断言验证器分别在边界 #2 与单圈末边界 #50 定位（生产核验同样拒绝篡改包）。最近一次完整运行：8 个素材用例、66 项阶段检查全部通过，2 个变异均被检出。

## 接口

`GET /api/captures` 列出已登记素材。登记使用 `POST /api/captures?label=…`，请求体为 4 字节无符号大端画面长度、画面字节、拾音字节，类型为 `application/octet-stream`。演示用 `POST /api/demos/pendulum` 或 `POST /api/demos/counterbeat`。

在 `/api/captures/{id}` 下，`measure` 和 `preview` 接收直接的 `start`、`end`、`overlap`、`offset` JSON 对象。`scan` 接收 `selection`、`radius`、`focus`，优先项为 `balanced`、`picture` 或 `sound`。`waveform` 接收 `selection`、`bins`。`drafts` 接收 `selection` 和 `expected`，首次稿号预期值为 0。`handoffs` 接收待封存的 `revision`；通过 `GET /api/handoffs/{id}` 下载。以 `GET` 读取 `drafts` 和 `handoffs` 列表。`frame/{index}` 读取绝对来源画格的 PNG。`preview/audio` 和 `preview/sheet/{index}` 以四个选区参数查询处理后 WAV 或 PNG 拼页。

独立自动化相位行为验证已落在 `tests/`（见上文「相位行为验证」），可一键重跑并定位第一条失配边界；合成演练另覆盖正常结果及代表性输入错误，服务及离线接收都可在无网络环境运行。
