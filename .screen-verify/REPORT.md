# 双节拍幕双屏同步 · 浏览器复核报告

时间：2026-12-04T10:58:55.678Z
结果：**53/53 项通过**

| 检查 | 结果 | 细节 |
| --- | --- | --- |
| 双节拍幕预演为 50 格、接点标记 [0,44,49] | ✅ | markers=[0,44,49] |
| 弹窗副屏打开即对齐主屏第 1 格（索引 0） | ✅ | screen frame=0 |
| 主屏指示副屏在线 | ✅ | present=true |
| 副屏页面不含任何音频元素（只看画面） | ✅ |  |
| 主屏音频时钟持续推进 | ✅ | phase 0.000 -> 0.511 |
| 默认节奏播放：双方画格环形差 ≤1 的样本占比 ≥90% 且最大偏差 ≤1 | ✅ | exact=88.0% near=100.0% maxDiff=1 |
| 默认节奏播放：双方都经历圈末回绕（49→0） | ✅ | wrap main=2 screen=2 |
| 暂停后主屏停格不动 | ✅ | 25 -> 25 |
| 暂停后副屏停在同一格 | ✅ | main=25 screen=25/25 |
| 暂停再开后恢复同相位（near≥90%, maxDiff≤1） | ✅ | exact=91.7% near=100.0% maxDiff=1 |
| 暂停拖动到第 6 格，副屏精确跟随 | ✅ | screen=5 |
| 暂停拖动到第 21 格，副屏精确跟随 | ✅ | screen=20 |
| 暂停拖动到第 45 格，副屏精确跟随 | ✅ | screen=44 |
| 暂停拖动到第 50 格，副屏精确跟随 | ✅ | screen=49 |
| 暂停拖动到第 1 格，副屏精确跟随 | ✅ | screen=0 |
| 真实鼠标拖动滑块后副屏跟随（差 ≤1） | ✅ | main=37 screen=37 |
| 播放中拖动到第 13 格，副屏立即跟随 | ✅ | screen=13 |
| 播放中拖动后持续同相位 | ✅ | near=100.0% maxDiff=1 |
| 「下一接点」跳到第 45 格且副屏跟着 | ✅ | main=45 screen=45 |
| 「下一接点」跳到第 50 格且副屏跟着 | ✅ | main=50 screen=50 |
| 「下一接点」跳到第 1 格且副屏跟着 | ✅ | main=1 screen=1 |
| 「下一接点」跳到第 45 格且副屏跟着 | ✅ | main=45 screen=45 |
| [24Hz] 末格附近晚加入：首绘帧在 47–49（实际 50 格） | ✅ | firstFrame=50, joinFrame=50, 打开耗时=356ms |
| [24Hz] 晚加入没有从第 1 格自行起圈 | ✅ | firstFrame=50 |
| [24Hz] 加入后稳定停在末格与主屏一致 | ✅ | screen=50 |
| [24Hz] 播放同步 near≥90% maxDiff≤1 | ✅ | exact=88.2% near=100.0% maxDiff=1 |
| [24Hz] 双方共同跨过圈末回绕 | ✅ | wrap main=2 screen=2 |
| [30Hz] 末格附近晚加入：首绘帧在 47–49（实际 50 格） | ✅ | firstFrame=50, joinFrame=50, 打开耗时=354ms |
| [30Hz] 晚加入没有从第 1 格自行起圈 | ✅ | firstFrame=50 |
| [30Hz] 加入后稳定停在末格与主屏一致 | ✅ | screen=50 |
| [30Hz] 播放同步 near≥90% maxDiff≤1 | ✅ | exact=94.1% near=100.0% maxDiff=1 |
| [30Hz] 双方共同跨过圈末回绕 | ✅ | wrap main=2 screen=2 |
| [60Hz] 末格附近晚加入：首绘帧在 47–49（实际 50 格） | ✅ | firstFrame=50, joinFrame=50, 打开耗时=356ms |
| [60Hz] 晚加入没有从第 1 格自行起圈 | ✅ | firstFrame=50 |
| [60Hz] 加入后稳定停在末格与主屏一致 | ✅ | screen=50 |
| [60Hz] 播放同步 near≥90% maxDiff≤1 | ✅ | exact=92.3% near=100.0% maxDiff=1 |
| [60Hz] 双方共同跨过圈末回绕 | ✅ | wrap main=2 screen=2 |
| [120Hz] 末格附近晚加入：首绘帧在 47–49（实际 50 格） | ✅ | firstFrame=50, joinFrame=50, 打开耗时=356ms |
| [120Hz] 晚加入没有从第 1 格自行起圈 | ✅ | firstFrame=50 |
| [120Hz] 加入后稳定停在末格与主屏一致 | ✅ | screen=50 |
| [120Hz] 播放同步 near≥90% maxDiff≤1 | ✅ | exact=84.3% near=100.0% maxDiff=1 |
| [120Hz] 双方共同跨过圈末回绕 | ✅ | wrap main=2 screen=2 |
| 无参数 /screen 晚开即在播放中追上主屏当前格（环形差 ≤1） | ✅ | main=38 screen=38 |
| 无参数 /screen 晚开即追上当前圈并持续同步 | ✅ | near=100.0% maxDiff=1 |
| 后台期间主屏时钟持续走圈 | ✅ | frame 9 -> 49 |
| 副屏从后台切回后立即追上主屏当前格（环形差 ≤1，未自行起圈） | ✅ | main=49 screen=49 pair={"m":48,"s":48} |
| 切回后恢复持续同相位 | ✅ | near=100.0% maxDiff=1 |
| 真实标签切换后重同步成功（visibility 观测=visible） | ✅ | background visibilityState=visible pair={"m":13,"s":13} |
| 30Hz主屏 + 24Hz副屏：末格(第50格)加入即同步 | ✅ | screen=50 |
| 30Hz × 24Hz 异节奏播放同步 near≥90% maxDiff≤1 | ✅ | exact=89.7% near=100.0% maxDiff=1 wrap=3/3 |
| 30Hz 主屏 rAF 确实被替换为 30Hz 节奏 | ✅ |  |
| 24Hz 副屏 rAF 确实按 24Hz 调度（回调计数>0） | ✅ |  |
| 浏览器全程无未捕获页面错误/控制台错误 | ✅ | 无错误 |
