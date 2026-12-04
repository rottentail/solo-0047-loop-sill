# 环映台 Loop Sill

环映台用于检查展陈素材首尾接缝。把 Y4M 画面和 PCM WAV 拾音登记为一对，可搜索相近接点、观察波形、跨缝试听，再把指定接缝稿封存为可移交环带。

## 启动

需要 Python 3.11 或更新版本和支持 Web Audio 的现代浏览器。Python 端只用标准库，网页无在线依赖。

```sh
python3 -m loopsill serve --port 8787
```

打开 `http://127.0.0.1:8787`。点击「载入青幕摆灯」试放整帧率素材，或点击「载入双节拍幕」试放 30000/1001 格/秒与 44.1 kHz 双声道组合。测量接缝后可搜索等长候选，再生成预演并跨缝播放。保存一稿后可从历史区打开、封存并下载环带。状态默认保存在 `.loopsill-data`，可用 `--data` 指定其他目录。

## 双屏放映（主屏听声 · 副屏看画面）

操作台的主屏负责试听，旁边只看画面的副屏用独立浏览器窗口承担：生成预演后点运输条上的「打开副屏」，会打开 `/screen` 页面（可拖到副显示器全屏）；也可以在同一浏览器直接访问 `http://127.0.0.1:8787/screen`。

- **主屏是唯一时钟权威**：画格仍由主屏 Web Audio 缓冲时钟经画格边界推导；副屏没有音频时钟、没有画格计数器，只按主屏下发的相位锚点与本地墙钟外推当前格，绘制节奏与自身刷新率无关。
- 主屏拖动滑块、点「下一接点」（在圈首、交叠起点、圈末等接点格间循环）或播放/暂停，副屏立即跟随；离散跳转携带权威格号一次性精确落格。
- 副屏打开得晚、或从后台/其他标签切回时，会通过 BroadcastChannel 握手与 localStorage 最近快照追上当前圈（含一圈末格附近加入），不会自己从第 1 格重新起圈；页面重新可见、`pageshow`、窗口聚焦都会触发重同步。
- 副屏页面只有画面与一条状态读数条（连接状态、`格号/总格数`、圈内秒数），不含任何音频元素或播放控件。

浏览器复核脚本在 `.screen-verify/verify.mjs`（Playwright），覆盖 24/30/60/120 Hz 不同窗口刷新节奏、暂停再开、末格附近晚加入、后台切回与 30Hz×24Hz 异节奏组合，最近一次结果为 53/53 通过，报告见 `.screen-verify/REPORT.md`。

## 本地接收与演练

```sh
python3 -m loopsill demo counterbeat ./demo-counterbeat
python3 -m loopsill verify ./loop-example.zip
python3 -m loopsill rehearse ./loop-example.zip ./rehearsal --turns 9
```

`demo` 创建可上传的 `capture.y4m`、`capture.wav` 和建议选区。`verify` 输出核验后的清单。`rehearse` 创建画面 `rehearsal.y4m`、拾音 `rehearsal.wav` 与每圈样本边界 `rehearsal.json`。生成目录须不存在。输入上限、选区、交叠和时钟规则见项目规格。

`python3 -m loopsill walkthrough preview` 运行一次用完即清理的生产演练。其他演练名为 `ingest`、`measure`、`scan`、`save`、`inspect`、`freeze`、`download`、`verify` 和 `rehearse`。

## 接口

`GET /api/captures` 列出已登记素材。登记使用 `POST /api/captures?label=…`，请求体为 4 字节无符号大端画面长度、画面字节、拾音字节，类型为 `application/octet-stream`。演示用 `POST /api/demos/pendulum` 或 `POST /api/demos/counterbeat`。

在 `/api/captures/{id}` 下，`measure` 和 `preview` 接收直接的 `start`、`end`、`overlap`、`offset` JSON 对象。`scan` 接收 `selection`、`radius`、`focus`，优先项为 `balanced`、`picture` 或 `sound`。`waveform` 接收 `selection`、`bins`。`drafts` 接收 `selection` 和 `expected`，首次稿号预期值为 0。`handoffs` 接收待封存的 `revision`；通过 `GET /api/handoffs/{id}` 下载。以 `GET` 读取 `drafts` 和 `handoffs` 列表。`frame/{index}` 读取绝对来源画格的 PNG。`preview/audio` 和 `preview/sheet/{index}` 以四个选区参数查询处理后 WAV 或 PNG 拼页。

独立测试套件延期。合成演练覆盖正常结果及代表性输入错误，服务及离线接收都可在无网络环境运行。
