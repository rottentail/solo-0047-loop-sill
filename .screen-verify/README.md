# 双节拍幕 · 双屏同相位浏览器复核

本目录是本次「主屏听声 + 副屏只看画面」需求的可复跑浏览器复核工具，
与产品代码（`../../loopsill/web/`）分离。`verify.mjs` 会自行启动
`python3 -m loopsill serve`（临时数据目录、随机端口），用 Playwright
驱动 Chromium 完成全部场景并产出 `report.json` / `REPORT.md` / `shots/` /
`samples-*.json`。

## 运行

```sh
cd /workspace/.screen-verify
npm install            # 已安装 playwright 时可跳过
npx playwright install chromium
node verify.mjs        # 退出码 0 表示全部检查通过
```

本容器是无 root 的 Debian arm64 最小镜像，Chromium 缺少系统库；
`fetch-libs.py` 把 bookworm arm64 的依赖 deb 解到 `chromium-libs/`，
运行时带：

```sh
export LD_LIBRARY_PATH=$PWD/chromium-libs/lib/aarch64-linux-gnu:$PWD/chromium-libs/usr/lib/aarch64-linux-gnu
node verify.mjs
```

截图中的中文需要 CJK 字体；本机已把 `fonts-wqy-zenhei` 解到
`~/.local/share/fonts`。

## 复核场景（对应任务要求）

1. 主屏点「载入双节拍幕」→「生成预演」，点「打开副屏」弹出真实独立窗口；
   副屏载入同一圈 50 格拼页，暂停态首帧对齐第 1 格，主屏显示「副屏已连接」。
2. 播放中逐帧采样两侧格号：环形距离（49↔0 相邻）一致率、最大偏差、
   共同经历圈末回绕；主屏音频时钟相位持续推进。
3. 暂停再开：暂停后双方停在同一格且 1.3s 内不动；恢复后继续同相位。
4. 拖动：对滑块精确设格 5/20/44/49/0（零基索引）副屏逐格精确跟随；
   一次真实鼠标拖拽；播放中拖到第 13 格并持续同步。
5. 「下一接点」按 `[圈首 0 → 交叠起点 44 → 圈末 49 → 0]` 循环跳转，
   副屏每次跟随。
6. 刷新节奏矩阵：副屏 rAF 被替换为 24/30/60/120 Hz 固定调度，
   并在主屏停于一圈末格（第 50 格）时**晚打开**副屏——断言首绘帧落在
   47–49（零基）、绝不是第 1 格自行起圈；恢复播放后双方共同跨圈且
   `near≥90%、maxDiff≤1`（按相位推导帧比较，与绘制节奏无关）。
7. 无参数直接打开 `/screen`（不走按钮 URL），仅靠 localStorage 描述符/
   快照 + BroadcastChannel 握手追上播放中的当前圈。
8. 副屏渲染循环被冻结 3 秒（等价后台节流，主屏继续走约两圈）后，
   触发 `visibilitychange`/`focus` 重同步，立即追上当前格；
   另做真实标签页前后台切换。
9. 主屏 rAF 30Hz × 副屏 24Hz 的双向异节奏组合，末格加入与播放同步。
10. 全程收集 `pageerror` / console error，要求为零；并断言副屏无
    `<audio>`/播放控件（只看画面）。

## 同步架构要点

- 主屏 `audition.js` 是唯一时钟权威：格号由 Web Audio 缓冲时钟相位经
  `plan.boundaries` 二分得到（与既有口径一致）。
- 协议模块 `loopsill/web/sync-protocol.js` 定义消息、相位锚点外推与
  拼页绘制；`screen-link.js` 是主屏链路（BroadcastChannel + localStorage
  快照 + hello/快照握手 + 在线心跳）；`screen.js` 是副屏页面。
- 副屏没有 AudioContext、没有画格计数器；每帧格号都是
  `f(主屏锚点相位, 本地墙钟)`，因此晚开/切回/任意刷新率都只会追位，
  不会另起一圈。离散拖动/接点/暂停消息携带权威格号做一次性精确落格，
  连续 tick 走相位外推。
