# 环映台 Loop Sill

环映台用于检查展陈素材首尾接缝。把 Y4M 画面和 PCM WAV 拾音登记为一对，可搜索相近接点、观察波形、跨缝试听，再把指定接缝稿封存为可移交环带。

## 启动

需要 Python 3.11 或更新版本和支持 Web Audio 的现代浏览器。Python 端只用标准库，网页无在线依赖。

```sh
python3 -m loopsill serve --port 8787
```

打开 `http://127.0.0.1:8787`。点击「载入青幕摆灯」试放整帧率素材，或点击「载入双节拍幕」试放 30000/1001 格/秒与 44.1 kHz 双声道组合；点击「载入声画取舍对照」可试画面最佳与拾音最佳落在不同平移、近邻又高度相似的分歧素材。测量接缝后可搜索等长候选，再生成预演并跨缝播放。保存一稿后可从历史区打开、封存并下载环带。状态默认保存在 `.loopsill-data`，可用 `--data` 指定其他目录。

## 代表性取舍

一次搜索同时给出两类结果：下方排名表仍是原有等长搜索的前八项，按所选优先项（均衡 / 画面 / 拾音）的综合代价、移动距离及方向排序；上方「代表性取舍」从全部合法平移中另挑少量互不雷同的候选：

- 每个取舍项带 `role`（`picture` 画面优先、`sound` 拾音优先、`balanced` 综合均衡、`alternative` 帕累托折中）和 `sacrifice`（`picture` / `sound` / `balanced`），并附中文标签与一句话说明，逐项展示它保住哪一项、牺牲哪一项；
- 画面最佳与拾音最佳两个极端各保证一项，即使它们在综合排序里被一圈高度相似的近邻挤出前八；
- 位置和声画代价都接近的近邻簇只保留一个代表，其余名额只从声画帕累托前沿按综合质量递补真正不同的折中区域，总数不超过五项；
- 取舍项与排名项一样来自通过覆盖校验的候选，点「采用」即回填四个选区参数并重新测量，保存、预演、封存链路对其完全适用。

`POST /api/captures/{id}/scan` 的响应在原 `rows`、`eligible`、`omitted` 之外新增 `tradeoffs`（并以 `alternatives`、`representatives` 同值别名返回）；每个取舍项含 `selection`、`evidence`、`delta`、`cost`、`picture_cost`、`sound_cost`、`role`、`sacrifice`、`sacrifice_label`、`role_label`、`headline`、`picture_gap`、`sound_gap` 等字段。

## 本地接收与演练

```sh
python3 -m loopsill demo counterbeat ./demo-counterbeat
python3 -m loopsill demo tradeoff ./demo-tradeoff
python3 -m loopsill verify ./loop-example.zip
python3 -m loopsill rehearse ./loop-example.zip ./rehearsal --turns 9
```

`demo` 创建可上传的 `capture.y4m`、`capture.wav` 和建议选区；`tradeoff` 额外创建声画最佳分离的取舍对照素材。`verify` 输出核验后的清单。`rehearse` 创建画面 `rehearsal.y4m`、拾音 `rehearsal.wav` 与每圈样本边界 `rehearsal.json`。生成目录须不存在。输入上限、选区、交叠和时钟规则见项目规格。

`python3 -m loopsill walkthrough preview` 运行一次用完即清理的生产演练。其他演练名为 `ingest`、`measure`、`scan`、`tradeoff`、`save`、`inspect`、`freeze`、`download`、`verify` 和 `rehearse`；`tradeoff` 用声画取舍对照走通三个旧优先项、两个分离最佳的代表回归、近邻去重、牺牲标注与采用后保存合法性。

## 接口

`GET /api/captures` 列出已登记素材。登记使用 `POST /api/captures?label=…`，请求体为 4 字节无符号大端画面长度、画面字节、拾音字节，类型为 `application/octet-stream`。演示用 `POST /api/demos/pendulum` 或 `POST /api/demos/counterbeat`。

在 `/api/captures/{id}` 下，`measure` 和 `preview` 接收直接的 `start`、`end`、`overlap`、`offset` JSON 对象。`scan` 接收 `selection`、`radius`、`focus`，优先项为 `balanced`、`picture` 或 `sound`；响应保留按代价排序的前八 `rows`，并额外返回去重后的代表性取舍 `tradeoffs`（含牺牲维度标注，详见上节）。`waveform` 接收 `selection`、`bins`。`drafts` 接收 `selection` 和 `expected`，首次稿号预期值为 0。`handoffs` 接收待封存的 `revision`；通过 `GET /api/handoffs/{id}` 下载。以 `GET` 读取 `drafts` 和 `handoffs` 列表。`frame/{index}` 读取绝对来源画格的 PNG。`preview/audio` 和 `preview/sheet/{index}` 以四个选区参数查询处理后 WAV 或 PNG 拼页。

独立测试套件延期。合成演练覆盖正常结果及代表性输入错误，服务及离线接收都可在无网络环境运行。
