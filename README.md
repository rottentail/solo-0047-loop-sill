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

## 工位合流（两个离线工位碰面）

两个离线工位可以各自把**同一对内置素材**的第 1 稿封存，但两稿的拾音偏移与交叠格数可以不同。`confluence` 命令把这种碰面做成可重跑的合流：

```sh
# 一键：用内置「青幕摆灯」实际建出 west/east 两套工位目录，
# 各自保存 offset/overlap 不同的第 1 稿并封存，再分阶段合流、核验、从历史入口打开。
./scripts/run-r005-confluence.sh r005-confluence

# 或分步使用：
python3 -m loopsill confluence build-stations --root r005-confluence   # 建两套工位目录
python3 -m loopsill confluence merge --root r005-confluence            # 幂等合流（可任意重跑）
python3 -m loopsill confluence verify-all --root r005-confluence         # 核验全部原环带与副本
python3 -m loopsill confluence history --root r005-confluence            # 经历史入口 HTTP 接口打开两稿
python3 -m loopsill walkthrough confluence                             # 临时目录里的不变量演练
```

合流目录布局：`stations/<west|east>/` 是两个完整离线工位（各自的 `projection.sqlite3`、`sources/`、`handoffs/*.zip`、`station.json` 出处描述）；`meeting/` 是合流会议工位，共同来源按有序内容对编号只登记一份（`meeting/sources/<capture-id>/`），两份稿以 `(capture_id, origin, origin_revision)` 出处键导入并分配稳定合流稿号（西=1、东=2），原选区与原 ZIP 字节原样保留在 `meeting/projection.sqlite3` 与 `meeting/bundles/`。

防覆盖语义：出处映射只在首次导入时写入；再次导入已部分存在的材料时按出处键跳过并逐字段、逐摘要校验，绝不 UPDATE 或覆盖任一稿。演练分三阶段（只导西工位 → 西+东的“部分存在”第二次导入 → 整体重跑），报告 `r005-confluence/reports/confluence-report.json` 记录前后指纹、阶段计数与核验结果；`merge-runs.jsonl` 追加每次合流台账。

交接后从历史入口打开两份原结果：

```sh
python3 -m loopsill serve --data r005-confluence/meeting --port 8787
# 浏览器打开 http://127.0.0.1:8787
# 「接缝稿与交付」历史区列出带「出处 西工位 · 原第 1 稿 / 出处 东工位 · 原第 1 稿」
# 徽标的两份稿；「打开」载入各自原选区（含偏移），「下载环带」取得与工位封存
# 字节一致的 ZIP；顶部「工位合流台账」来自 GET /api/confluence/ledger。
```

两份原环带也始终可独立核验：`python3 -m loopsill verify r005-confluence/stations/west/handoffs/*.zip`（东工位同理），不依赖合流库。

## 接口

`GET /api/captures` 列出已登记素材。登记使用 `POST /api/captures?label=…`，请求体为 4 字节无符号大端画面长度、画面字节、拾音字节，类型为 `application/octet-stream`。演示用 `POST /api/demos/pendulum` 或 `POST /api/demos/counterbeat`。

在 `/api/captures/{id}` 下，`measure` 和 `preview` 接收直接的 `start`、`end`、`overlap`、`offset` JSON 对象。`scan` 接收 `selection`、`radius`、`focus`，优先项为 `balanced`、`picture` 或 `sound`。`waveform` 接收 `selection`、`bins`。`drafts` 接收 `selection` 和 `expected`，首次稿号预期值为 0。`handoffs` 接收待封存的 `revision`；通过 `GET /api/handoffs/{id}` 下载。以 `GET` 读取 `drafts` 和 `handoffs` 列表。合流会议工位额外提供 `GET /api/confluence/ledger`，返回各稿的工位出处、合流稿号、选区与环带摘要；`serve --data <meeting>` 检测到出处表时自动启用带出处的历史读取。`frame/{index}` 读取绝对来源画格的 PNG。`preview/audio` 和 `preview/sheet/{index}` 以四个选区参数查询处理后 WAV 或 PNG 拼页。

独立测试套件延期。合成演练覆盖正常结果及代表性输入错误，服务及离线接收都可在无网络环境运行。
