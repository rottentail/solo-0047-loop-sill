# 环映台 Loop Sill

环映台用于检查展陈素材首尾接缝。把 Y4M 画面和 PCM WAV 拾音登记为一对，可搜索相近接点、观察波形、跨缝试听，再把指定接缝稿封存为可移交环带。

## 启动

需要 Python 3.11 或更新版本和支持 Web Audio 的现代浏览器。Python 端只用标准库，网页无在线依赖。

```sh
python3 -m loopsill serve --port 8787
```

打开 `http://127.0.0.1:8787`。点击「载入青幕摆灯」试放整帧率素材，或点击「载入双节拍幕」试放 30000/1001 格/秒与 44.1 kHz 双声道组合；点击「载入展厅回响对照」可在双节拍幕的同一画面时钟上演练拾音取证：独立录音晚约 312 个样本，开场一拍带相隔 214 样本的近距回响，右声道还有一次与灯亮无关的单边尖峰。测量接缝后可搜索等长候选，再生成预演并跨缝播放。保存一稿后可从历史区打开、封存并下载环带。状态默认保存在 `.loopsill-data`，可用 `--data` 指定其他目录。

## 对齐取证

「对齐取证」面板把人工观察变成可计算的偏移证据：在来源画格条上点选“看得见灯亮”的画格，再在双声道源波形上点选“听得见敲击”的瞬态（点击会吸附到检出的瞬态），每一组画格—样本配对都给出一个零偏移投票 `样本 - 画格零边界样本`。至少一组配对即可推算，多组投票按容差聚类：

- `POST /api/captures/{id}/evidence` 返回整段双声道峰值桶、检出瞬态（含单边尖峰标记）和灯亮爆发画格。
- `POST /api/captures/{id}/align` 接收 `{marks:[{frame,sample,channel?}], selection?}`，返回推荐偏移、按证据排序的候选簇、近距双响副本、重复脉冲周期别名、单边尖峰清单，以及每个候选在当前选区上的覆盖判定；传 `{"auto": true}` 可由灯亮画格与双侧瞬态全配对自动取证。
- `POST /api/captures/{id}/coverage` 对任意选区返回映射样本区间与 `fit`，不抛覆盖异常；界面在偏移或选区变化后实时显示“可完整预演 / 覆盖不足”。

重复脉冲会让相差一个脉冲周期的偏移同样成立，开场近距回响会产生相隔一个回声间隔的副本；候选表逐条列出支持票数、残差、歧义来源和覆盖徽标，操作员可点「改选并应用」手动改选。应用任何偏移后，接缝区的覆盖状态会立即说明当前选区是否还能完整预演；覆盖不足时预演按钮会被拦下并给出原因，后端 `preview`/`measure` 仍以 422 兜底。

## 本地接收与演练

```sh
python3 -m loopsill demo counterbeat ./demo-counterbeat
python3 -m loopsill demo hall ./demo-hall
python3 -m loopsill verify ./loop-example.zip
python3 -m loopsill rehearse ./loop-example.zip ./rehearsal --turns 9
```

`demo` 创建可上传的 `capture.y4m`、`capture.wav` 和建议选区；`hall`（别名 `echo`、`counterbeat-echo` 等）派生展厅回响对照素材。`verify` 输出核验后的清单。`rehearse` 创建画面 `rehearsal.y4m`、拾音 `rehearsal.wav` 与每圈样本边界 `rehearsal.json`。生成目录须不存在。输入上限、选区、交叠和时钟规则见项目规格。

`python3 -m loopsill walkthrough preview` 运行一次用完即清理的生产演练。其他演练名为 `ingest`、`measure`、`scan`、`save`、`inspect`、`align`、`freeze`、`download`、`verify` 和 `rehearse`；`align` 用展厅对照走通灯亮/敲击配对、偏移聚类、双响与周期歧义、改选后覆盖判定和错误输入拒绝。

## 接口

`GET /api/captures` 列出已登记素材。登记使用 `POST /api/captures?label=…`，请求体为 4 字节无符号大端画面长度、画面字节、拾音字节，类型为 `application/octet-stream`。演示用 `POST /api/demos/pendulum`、`POST /api/demos/counterbeat` 或 `POST /api/demos/hall`（接受 `counterbeat-echo` 等别名）。

在 `/api/captures/{id}` 下，`measure` 和 `preview` 接收直接的 `start`、`end`、`overlap`、`offset` JSON 对象。`coverage` 接收同样四个字段并返回非异常覆盖报告。`evidence` 接收 `bins`，返回全源峰值、瞬态与灯亮画格；`align` 接收 `marks`、可选 `selection` 与 `auto`，返回证据偏移候选与歧义。`scan` 接收 `selection`、`radius`、`focus`，优先项为 `balanced`、`picture` 或 `sound`。`waveform` 接收 `selection`、`bins`。`drafts` 接收 `selection` 和 `expected`，首次稿号预期值为 0。`handoffs` 接收待封存的 `revision`；通过 `GET /api/handoffs/{id}` 下载。以 `GET` 读取 `drafts` 和 `handoffs` 列表。`frame/{index}` 读取绝对来源画格的 PNG。`preview/audio` 和 `preview/sheet/{index}` 以四个选区参数查询处理后 WAV 或 PNG 拼页。

独立测试套件延期。合成演练覆盖正常结果及代表性输入错误，服务及离线接收都可在无网络环境运行。
