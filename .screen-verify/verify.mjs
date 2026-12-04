// 双节拍幕 · 主屏/副屏同相位复核脚本（Playwright + Chromium）。
//
// 覆盖用户要求的全部场景：
//  1. 主屏真实「打开副屏」弹窗，默认刷新节奏下逐帧同步；
//  2. 主屏拖动（含真实鼠标拖动与精确设格）副屏跟随；
//  3. 「下一接点」循环跳转 [圈首 0 → 交叠起点 44 → 圈末 49 → 0]，副屏跟随；
//  4. 暂停再开：双方停在同一格，恢复后继续同相位；
//  5. 副屏以 24/30/60/120Hz 不同窗口刷新节奏，在一圈末格(第49格)附近晚加入：
//     首帧必须落在末格附近，绝不从第 0 格自行起圈，并一起跨过圈末；
//  6. 无参数直接打开 /screen（纯 localStorage+握手路径）的晚加入；
//  7. 副屏渲染循环被节流/冻结后从后台切回，能追上当前圈；
//  8. 主屏 30Hz × 副屏 24Hz 的双向不同刷新节奏组合。
//
// 用法: node verify.mjs   （会自行启动 python3 -m loopsill serve）

import {chromium} from 'playwright';
import {spawn} from 'node:child_process';
import {mkdtempSync, mkdirSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import net from 'node:net';

const ROOT = '/workspace';
const SHOT_DIR = join(ROOT, '.screen-verify', 'shots');
mkdirSync(SHOT_DIR, {recursive: true});

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port;
      server.close(() => resolve(port));
    });
    server.on('error', reject);
  });
}

const results = [];
const pageErrors = [];
function check(name, ok, detail = '') {
  results.push({name, ok: Boolean(ok), detail: String(detail)});
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? `  — ${detail}` : ''}`);
}

async function waitFor(fn, {timeout = 12000, interval = 80, label = 'condition'} = {}) {
  const started = Date.now();
  let lastError;
  while (Date.now() - started < timeout) {
    try {
      const value = await fn();
      // 注意画格索引 0 是合法结果，不能用 if (value) 判定。
      if (value !== false && value !== null && value !== undefined) return value;
    } catch (error) {
      lastError = error;
    }
    await sleep(interval);
  }
  throw new Error(`等待超时: ${label}${lastError ? ` (${lastError.message})` : ''}`);
}

// 把页面的 rAF 调度替换为固定节奏的 setTimeout，模拟不同窗口刷新率。
// 暴露 __rafCtl 供检查节奏是否真的生效。作为 Playwright 初始化脚本/evaluate 使用，
// hz 由 Playwright 作为参数传入（闭包变量不会被序列化）。
function rafCadenceInit(hz) {
  const intervalMs = 1000 / hz;
  const win = window;
  let nextId = 1;
  const timers = new Map();
  win.__rafCtl = {hz, calls: 0};
  win.requestAnimationFrame = (callback) => {
    const id = nextId++;
    const timer = setTimeout(() => {
      timers.delete(id);
      win.__rafCtl.calls++;
      callback(performance.now());
    }, intervalMs);
    timers.set(id, timer);
    return id;
  };
  win.cancelAnimationFrame = (id) => {
    const timer = timers.get(id);
    if (timer) { clearTimeout(timer); timers.delete(id); }
  };
}

async function installCadence(page, hz) {
  await page.evaluate(rafCadenceInit, hz);
}

function screenUrl(descriptor) {
  const s = descriptor.selection;
  const query = new URLSearchParams({
    capture: descriptor.captureId,
    label: descriptor.label || '',
    start: String(s.start),
    end: String(s.end),
    overlap: String(s.overlap),
    offset: String(s.offset),
  });
  return `http://127.0.0.1:${PORT}/screen?${query.toString()}`;
}

let PORT;
let serverProcess;
let browser;
let context;
let main;

async function startServer() {
  PORT = await freePort();
  const dataDir = mkdtempSync(join(tmpdir(), 'loopsill-verify-'));
  serverProcess = spawn('python3', ['-m', 'loopsill', 'serve', '--port', String(PORT), '--data', dataDir], {
    cwd: ROOT,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  serverProcess.stdout.on('data', (chunk) => process.stdout.write(`[server] ${chunk}`));
  serverProcess.stderr.on('data', (chunk) => process.stderr.write(`[server-err] ${chunk}`));
  await waitFor(async () => {
    try {
      const response = await fetch(`http://127.0.0.1:${PORT}/api/captures`);
      return response.ok;
    } catch {
      return false;
    }
  }, {timeout: 20000, label: 'server up'});
}

async function stopServer() {
  if (serverProcess) {
    serverProcess.kill('SIGTERM');
    await sleep(300);
    try { serverProcess.kill('SIGKILL'); } catch { /* 已退出 */ }
  }
}

async function shot(page, name) {
  try {
    await page.screenshot({path: join(SHOT_DIR, `${name}.png`)});
  } catch (error) {
    console.log(`截图失败 ${name}: ${error.message}`);
  }
}

async function seekTo(page, frame) {
  await page.evaluate((value) => {
    const el = document.querySelector('#seek');
    el.value = String(value);
    el.dispatchEvent(new Event('input', {bubbles: true}));
  }, frame);
}

async function mainState() {
  return main.evaluate(() => window.__loopSill.state ?? {
    hasMedia: window.__loopSill.hasMedia,
    playing: window.__loopSill.playing,
    frame: window.__loopSill.frame,
    live: window.__loopSill.liveFrame,
    frameCount: window.__loopSill.frameCount,
    markers: window.__loopSill.markers,
    phase: window.__loopSill.phase,
    screenPresent: window.__loopSill.screenPresent,
  });
}

async function screenState(page) {
  return page.evaluate(() => window.__screen.state);
}

async function samplePair(screenPage, ms, interval = 70) {
  const rows = [];
  const started = Date.now();
  while (Date.now() - started < ms) {
    const [m, s] = await Promise.all([mainState(), screenState(screenPage)]);
    rows.push({
      t: Date.now() - started,
      m: m.frame,          // 主屏最近 rAF 实际绘制格
      ml: m.live ?? m.frame, // 主屏按音频时钟此刻推导格
      s: s.frame,          // 副屏最近一次按自身节奏绘制格
      d: s.derivedFrame ?? s.frame, // 副屏按锚点此刻推导格
      mp: m.phase,
      sp: s.phase,
      playing: m.playing,
    });
    await sleep(interval);
  }
  return rows;
}

function circDist(a, b, n) {
  const raw = Math.abs(a - b);
  return Math.min(raw, n - raw);
}

function agreement(rows, frameCount = 50) {
  // sync：两侧都按权威相位“此刻推导”的画格，衡量时钟同相位（与刷新节奏无关）。
  // paint：两侧最近实际上屏的画格，衡量可见跟随（受各自 rAF 节奏量化影响）。
  let exact = 0;
  let near = 0;
  let maxDiff = 0;
  let paintExact = 0;
  let paintNear = 0;
  let paintMaxDiff = 0;
  let wrapMain = 0;
  let wrapScreen = 0;
  let lastM = null;
  let lastS = null;
  const wrapTimesM = [];
  const wrapTimesS = [];
  for (const row of rows) {
    const syncDiff = circDist(row.ml ?? row.m, row.d ?? row.s, frameCount);
    maxDiff = Math.max(maxDiff, syncDiff);
    if (syncDiff === 0) exact++;
    if (syncDiff <= 1) near++;
    const paintDiff = circDist(row.m, row.s, frameCount);
    paintMaxDiff = Math.max(paintMaxDiff, paintDiff);
    if (paintDiff === 0) paintExact++;
    if (paintDiff <= 1) paintNear++;
    if (lastM !== null && row.m < lastM - 10) { wrapMain++; wrapTimesM.push(row.t); }
    if (lastS !== null && row.s < lastS - 10) { wrapScreen++; wrapTimesS.push(row.t); }
    lastM = row.m;
    lastS = row.s;
  }
  const n = rows.length;
  return {
    n,
    exactRate: exact / n,
    nearRate: near / n,
    maxDiff,
    paintExactRate: paintExact / n,
    paintNearRate: paintNear / n,
    paintMaxDiff,
    wrapMain,
    wrapScreen,
    wrapTimesM,
    wrapTimesS,
  };
}

async function waitScreenNear(screenPage, target, tolerance = 1, timeout = 2500) {
  return waitFor(async () => {
    const state = await screenState(screenPage);
    return Math.abs(state.frame - target) <= tolerance ? state.frame : false;
  }, {timeout, interval: 50, label: `screen near frame ${target}`});
}

// 主屏在播放时目标格随时间变化，必须同时采样两侧做环形距离比较。
async function waitPairNear(screenPage, tolerance = 1, timeout = 5000) {
  return waitFor(async () => {
    const [m, s] = await Promise.all([mainState(), screenState(screenPage)]);
    const n = m.frameCount || 50;
    const raw = Math.abs(m.frame - s.frame);
    const circ = Math.min(raw, n - raw);
    return circ <= tolerance ? {m: m.frame, s: s.frame} : false;
  }, {timeout, interval: 60, label: 'main/screen pair aligned'});
}

async function run() {
  await startServer();
  browser = await chromium.launch({
    headless: true,
    args: ['--autoplay-policy=no-user-gesture-required', '--no-first-run', '--no-default-browser-check'],
  });
  context = await browser.newContext({viewport: {width: 1440, height: 900}, locale: 'zh-CN'});
  main = await context.newPage();
  main.on('pageerror', (error) => pageErrors.push(`main: ${error.message}`));
  main.on('console', (msg) => {
    if (msg.type() === 'error') pageErrors.push(`main console: ${msg.text()}`);
  });

  // ---- 载入双节拍幕并生成预演 ----
  await main.goto(`http://127.0.0.1:${PORT}/`, {waitUntil: 'domcontentloaded'});
  await main.waitForSelector('button[data-demo="counterbeat"]');
  await main.click('button[data-demo="counterbeat"]');
  await waitFor(() => main.$eval('#preview', (el) => !el.disabled), {label: '双节拍幕登记完成、生成按钮可用'});
  await main.click('#preview');
  await waitFor(() => main.evaluate(() => window.__loopSill?.hasMedia === true && window.__loopSill.frameCount === 50),
    {timeout: 30000, label: '双节拍幕预演就绪（50 格）'});
  const descriptor = await main.evaluate(() => window.__loopSill.descriptorData);
  check('双节拍幕预演为 50 格、接点标记 [0,44,49]',
    (await mainState()).frameCount === 50 && JSON.stringify((await mainState()).markers) === '[0,44,49]',
    `markers=${JSON.stringify((await mainState()).markers)}`);
  await shot(main, '00-main-preview-ready');

  // ---- 场景 1：真实弹窗打开副屏，暂停态首帧对齐 ----
  const popupPromise = context.waitForEvent('page', {timeout: 10000});
  await main.click('#open-screen');
  const popup = await popupPromise;
  popup.on('pageerror', (error) => pageErrors.push(`popup: ${error.message}`));
  popup.on('console', (msg) => { if (msg.type() === 'error') pageErrors.push(`popup console: ${msg.text()}`); });
  await popup.waitForLoadState('domcontentloaded');
  await waitFor(() => popup.evaluate(() => window.__screen?.ready === true && window.__screen.frameCount === 50),
    {timeout: 20000, label: '弹窗副屏拼页载入'});
  await waitFor(() => popup.evaluate(() => window.__screen.connected === true), {label: '弹窗副屏收到主屏状态'});
  await sleep(400);
  const popupFirst = await screenState(popup);
  check('弹窗副屏打开即对齐主屏第 1 格（索引 0）', popupFirst.frame === 0, `screen frame=${popupFirst.frame}`);
  check('主屏指示副屏在线', await main.evaluate(() => window.__loopSill.screenPresent === true),
    `present=${await main.evaluate(() => window.__loopSill.screenPresent)}`);
  check('副屏页面不含任何音频元素（只看画面）',
    await popup.evaluate(() => document.querySelectorAll('audio').length === 0 && !document.querySelector('#play')));
  await shot(main, '01-main-paused-frame0');
  await shot(popup, '01-screen-popup-frame0');

  // ---- 场景 2：播放中默认节奏逐帧同相位 ----
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === true), {label: '主屏播放'});
  const phaseA = await main.evaluate(() => window.__loopSill.phase);
  await sleep(500);
  const phaseB = await main.evaluate(() => window.__loopSill.phase);
  check('主屏音频时钟持续推进', phaseB > phaseA || phaseB < phaseA - 1, `phase ${phaseA.toFixed(3)} -> ${phaseB.toFixed(3)}`);
  const rowsPlay = await samplePair(popup, 3600, 70);
  const agPlay = agreement(rowsPlay);
  check('默认节奏播放：双方画格环形差 ≤1 的样本占比 ≥90% 且最大偏差 ≤1',
    agPlay.nearRate >= 0.9 && agPlay.maxDiff <= 1,
    `exact=${(agPlay.exactRate * 100).toFixed(1)}% near=${(agPlay.nearRate * 100).toFixed(1)}% maxDiff=${agPlay.maxDiff}`);
  check('默认节奏播放：双方都经历圈末回绕（49→0）', agPlay.wrapMain >= 1 && agPlay.wrapScreen >= 1,
    `wrap main=${agPlay.wrapMain} screen=${agPlay.wrapScreen}`);
  writeJson('samples-play-default.json', rowsPlay);

  // ---- 场景 3：暂停再开 ----
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === false), {label: '主屏暂停'});
  await sleep(250);
  const pausedMain = (await mainState()).frame;
  const pausedScreen = (await screenState(popup)).frame;
  await sleep(1300);
  const pausedMain2 = (await mainState()).frame;
  const pausedScreen2 = (await screenState(popup)).frame;
  check('暂停后主屏停格不动', pausedMain === pausedMain2, `${pausedMain} -> ${pausedMain2}`);
  check('暂停后副屏停在同一格', pausedScreen === pausedMain && pausedScreen2 === pausedMain,
    `main=${pausedMain} screen=${pausedScreen}/${pausedScreen2}`);
  await shot(main, '02-main-paused');
  await shot(popup, '02-screen-paused-aligned');
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === true), {label: '主屏恢复播放'});
  const rowsResume = await samplePair(popup, 2600, 70);
  const agResume = agreement(rowsResume);
  check('暂停再开后恢复同相位（near≥90%, maxDiff≤1）', agResume.nearRate >= 0.9 && agResume.maxDiff <= 1,
    `exact=${(agResume.exactRate * 100).toFixed(1)}% near=${(agResume.nearRate * 100).toFixed(1)}% maxDiff=${agResume.maxDiff}`);
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === false), {label: '再次暂停'});

  // ---- 场景 4：拖动（精确设格 + 真实鼠标拖动 + 播放中拖动）----
  for (const frame of [5, 20, 44, 49, 0]) {
    await seekTo(main, frame);
    const screenFrame = await waitScreenNear(popup, frame, 0, 2000);
    check(`暂停拖动到第 ${frame + 1} 格，副屏精确跟随`, screenFrame === frame, `screen=${screenFrame}`);
  }
  // 真实鼠标在滑块上拖动
  const box = await main.locator('#seek').boundingBox();
  await main.mouse.move(box.x + box.width * 0.08, box.y + box.height / 2);
  await main.mouse.down();
  await main.mouse.move(box.x + box.width * 0.72, box.y + box.height / 2, {steps: 10});
  await main.mouse.up();
  await sleep(350);
  const dragMain = (await mainState()).frame;
  const dragScreen = (await screenState(popup)).frame;
  check('真实鼠标拖动滑块后副屏跟随（差 ≤1）', Math.abs(dragMain - dragScreen) <= 1,
    `main=${dragMain + 1} screen=${dragScreen + 1}`);
  // 播放中拖动到第 13 格
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === true));
  await seekTo(main, 12);
  const follow12 = await waitScreenNear(popup, 12, 1, 2000);
  check('播放中拖动到第 13 格，副屏立即跟随', Math.abs(follow12 - 12) <= 1, `screen=${follow12 + 1}`);
  const rowsDragPlay = await samplePair(popup, 1600, 70);
  const agDrag = agreement(rowsDragPlay);
  check('播放中拖动后持续同相位', agDrag.nearRate >= 0.9 && agDrag.maxDiff <= 1,
    `near=${(agDrag.nearRate * 100).toFixed(1)}% maxDiff=${agDrag.maxDiff}`);
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === false));

  // ---- 场景 5：「下一接点」循环跳转 ----
  await seekTo(main, 10);
  const contactSequence = [44, 49, 0, 44];
  for (const target of contactSequence) {
    await main.click('#next-contact');
    await waitFor(() => main.evaluate((t) => window.__loopSill.frame === t, target),
      {timeout: 2000, label: `main next-contact -> ${target}`});
    const mainFrame = await main.evaluate(() => window.__loopSill.frame);
    const screenFrame = await waitScreenNear(popup, target, 1, 2000);
    check(`「下一接点」跳到第 ${target + 1} 格且副屏跟着`, mainFrame === target && Math.abs(screenFrame - target) <= 1,
      `main=${mainFrame + 1} screen=${screenFrame + 1}`);
  }
  await shot(main, '03-main-next-contact-49');
  await shot(popup, '03-screen-next-contact-49');

  // ---- 场景 6：不同刷新节奏 × 末格附近晚加入 ----
  const cadenceRows = {};
  for (const hz of [24, 30, 60, 120]) {
    // 确定性地把主屏停在一圈末格（索引 49），再让副屏以该节奏晚打开。
    await seekTo(main, 49);
    await sleep(150);
    const cadencePage = await context.newPage();
    cadencePage.on('pageerror', (error) => pageErrors.push(`cadence${hz}: ${error.message}`));
    await cadencePage.addInitScript(rafCadenceInit, hz);
    const openedAt = Date.now();
    await cadencePage.goto(screenUrl(descriptor), {waitUntil: 'domcontentloaded'});
    let firstFrame = -1;
    const joinDeadline = Date.now() + 6000;
    while (Date.now() < joinDeadline) {
      const state = await cadencePage.evaluate(() => window.__screen?.frame ?? -1);
      if (state >= 0) { firstFrame = state; break; }
      await sleep(25);
    }
    await waitFor(() => cadencePage.evaluate(() => window.__screen.ready === true),
      {timeout: 20000, label: `${hz}Hz 副屏载入`});
    await waitFor(() => cadencePage.evaluate(() => window.__screen.connected === true),
      {timeout: 10000, label: `${hz}Hz 副屏连接`});
    await sleep(300);
    const joinState = await screenState(cadencePage);
    check(`[${hz}Hz] 末格附近晚加入：首绘帧在 47–49（实际 ${firstFrame + 1} 格）`,
      firstFrame >= 47 && firstFrame <= 49, `firstFrame=${firstFrame + 1}, joinFrame=${joinState.frame + 1}, 打开耗时=${Date.now() - openedAt}ms`);
    check(`[${hz}Hz] 晚加入没有从第 1 格自行起圈`, firstFrame >= 3, `firstFrame=${firstFrame + 1}`);
    check(`[${hz}Hz] 加入后稳定停在末格与主屏一致`, joinState.frame === 49, `screen=${joinState.frame + 1}`);
    await shot(main, `04-cadence-${hz}-main-at-last`);
    await shot(cadencePage, `04-cadence-${hz}-screen-join-last`);

    // 恢复播放，观察一起跨过圈末并继续同步。
    await main.click('#play');
    await waitFor(() => main.evaluate(() => window.__loopSill.playing === true));
    const rows = await samplePair(cadencePage, 3200, 60);
    cadenceRows[hz] = agreement(rows);
    const ag = cadenceRows[hz];
    check(`[${hz}Hz] 播放同步 near≥90% maxDiff≤1`, ag.nearRate >= 0.9 && ag.maxDiff <= 1,
      `exact=${(ag.exactRate * 100).toFixed(1)}% near=${(ag.nearRate * 100).toFixed(1)}% maxDiff=${ag.maxDiff}`);
    check(`[${hz}Hz] 双方共同跨过圈末回绕`, ag.wrapMain >= 1 && ag.wrapScreen >= 1,
      `wrap main=${ag.wrapMain} screen=${ag.wrapScreen}`);
    writeJson(`samples-cadence-${hz}.json`, rows);
    await shot(cadencePage, `05-cadence-${hz}-playing`);
    await main.click('#play');
    await waitFor(() => main.evaluate(() => window.__loopSill.playing === false));
    await cadencePage.close();
  }

  // ---- 场景 7：无参数直接打开 /screen（晚开，仅靠 localStorage + 握手）----
  await seekTo(main, 22);
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === true));
  await sleep(400);
  const bareScreen = await context.newPage();
  bareScreen.on('pageerror', (error) => pageErrors.push(`bare: ${error.message}`));
  await bareScreen.goto(`http://127.0.0.1:${PORT}/screen`, {waitUntil: 'domcontentloaded'});
  await waitFor(() => bareScreen.evaluate(() => window.__screen.ready === true && window.__screen.connected === true),
    {timeout: 20000, label: '无参数副屏通过存储/握手追上'});
  const bareJoin = await waitPairNear(bareScreen, 1, 5000);
  check('无参数 /screen 晚开即在播放中追上主屏当前格（环形差 ≤1）', Boolean(bareJoin),
    `main=${bareJoin?.m + 1} screen=${bareJoin?.s + 1}`);
  const bareRows = await samplePair(bareScreen, 2200, 70);
  const agBare = agreement(bareRows);
  check('无参数 /screen 晚开即追上当前圈并持续同步', agBare.nearRate >= 0.9 && agBare.maxDiff <= 1,
    `near=${(agBare.nearRate * 100).toFixed(1)}% maxDiff=${agBare.maxDiff}`);
  await shot(bareScreen, '06-bare-screen-late-join');
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === false), {label: '场景6结束暂停主屏'});

  // ---- 场景 8：副屏后台节流后切回，追上当前圈 ----
  const bgScreen = bareScreen; // 复用无参数副屏
  // 主屏重新播放，模拟副屏在后台期间主屏继续走圈。
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === true), {label: '场景8主屏播放'});
  // 给该真实 rAF 页面装一层“冻结开关”：冻结期间渲染回调不再出帧，等价后台节流。
  await bgScreen.evaluate(() => {
    window.__frozenRaf = false;
    const original = window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame = (cb) => original(() => {
      if (!window.__frozenRaf) cb(performance.now());
      else window.requestAnimationFrame(cb);
    });
  });
  await bgScreen.evaluate(() => { window.__frozenRaf = true; });
  const phaseBefore = await mainState();
  await sleep(3000); // 主屏继续走约 1.8 圈
  const phaseAfter = await mainState();
  check('后台期间主屏时钟持续走圈', phaseAfter.frame !== phaseBefore.frame || Math.abs(phaseAfter.phase - phaseBefore.phase) > 0.5,
    `frame ${phaseBefore.frame + 1} -> ${phaseAfter.frame + 1}`);
  // 切回：解除冻结并触发 visibilitychange（与浏览器切回标签页同一路径）
  await bgScreen.evaluate(() => {
    window.__frozenRaf = false;
    Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'visible'});
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
  });
  const bgJoin = await waitPairNear(bgScreen, 1, 5000);
  const bgAfter = await screenState(bgScreen);
  const mainAfterResync = await mainState();
  check('副屏从后台切回后立即追上主屏当前格（环形差 ≤1，未自行起圈）',
    Boolean(bgJoin),
    `main=${mainAfterResync.frame + 1} screen=${bgAfter.frame + 1} pair=${JSON.stringify(bgJoin)}`);
  const bgRows = await samplePair(bgScreen, 2000, 70);
  const agBg = agreement(bgRows);
  check('切回后恢复持续同相位', agBg.nearRate >= 0.9 && agBg.maxDiff <= 1,
    `near=${(agBg.nearRate * 100).toFixed(1)}% maxDiff=${agBg.maxDiff}`);
  await shot(bgScreen, '07-screen-after-background-return');
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === false), {label: '场景8结束暂停主屏'});

  // 真实标签页前后台切换（补充证据；无头环境 visibility 可能不变，仅记录）
  const dummy = await context.newPage();
  await dummy.goto('about:blank');
  await bgScreen.bringToFront();
  await sleep(300);
  await dummy.bringToFront();
  await sleep(2000);
  const visHidden = await bgScreen.evaluate(() => document.visibilityState);
  await bgScreen.bringToFront();
  await sleep(800);
  await bgScreen.evaluate(() => window.__screen.resync());
  const tabJoin = await waitPairNear(bgScreen, 1, 5000);
  check('真实标签切换后重同步成功（visibility 观测=' + visHidden + '）', Boolean(tabJoin),
    `background visibilityState=${visHidden} pair=${JSON.stringify(tabJoin)}`);
  await dummy.close();

  // ---- 场景 9：主屏 30Hz × 副屏 24Hz 双向不同刷新节奏 ----
  // 先在暂停态把主屏停到末格 49，再让 24Hz 副屏加入，确定性核验末格跟随；
  // 随后恢复播放，采样两种异节奏窗口下的持续同相位。
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === true));
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === false));
  await installCadence(main, 30);
  await seekTo(main, 49);
  const dualScreen = await context.newPage();
  dualScreen.on('pageerror', (error) => pageErrors.push(`dual: ${error.message}`));
  await dualScreen.addInitScript(rafCadenceInit, 24);
  await dualScreen.goto(screenUrl(descriptor), {waitUntil: 'domcontentloaded'});
  await waitFor(() => dualScreen.evaluate(() => window.__screen.ready === true && window.__screen.connected === true),
    {timeout: 20000, label: '24Hz 副屏就绪'});
  await waitFor(() => dualScreen.evaluate(() => window.__screen.frame === 49),
    {timeout: 4000, interval: 40, label: '24Hz 副屏末格 49'});
  check('30Hz主屏 + 24Hz副屏：末格(第50格)加入即同步', (await screenState(dualScreen)).frame === 49,
    `screen=${(await screenState(dualScreen)).frame + 1}`);
  await shot(main, '08-main-30hz-paused-last');
  await shot(dualScreen, '08-screen-24hz-join-last');
  await main.click('#play'); // 从末格恢复，双方一起跨圈
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === true));
  const dualRows = await samplePair(dualScreen, 3600, 60);
  const agDual = agreement(dualRows);
  check('30Hz × 24Hz 异节奏播放同步 near≥90% maxDiff≤1', agDual.nearRate >= 0.9 && agDual.maxDiff <= 1,
    `exact=${(agDual.exactRate * 100).toFixed(1)}% near=${(agDual.nearRate * 100).toFixed(1)}% maxDiff=${agDual.maxDiff} wrap=${agDual.wrapMain}/${agDual.wrapScreen}`);
  check('30Hz 主屏 rAF 确实被替换为 30Hz 节奏', await main.evaluate(() => window.__rafCtl?.hz === 30));
  check('24Hz 副屏 rAF 确实按 24Hz 调度（回调计数>0）', await dualScreen.evaluate(() => window.__rafCtl?.calls > 0));
  writeJson('samples-dual-cadence.json', dualRows);
  await shot(main, '09-main-30hz-playing');
  await shot(dualScreen, '09-screen-24hz-playing');
  await main.click('#play');
  await waitFor(() => main.evaluate(() => window.__loopSill.playing === false));
  await dualScreen.close();
  await popup.close().catch(() => {});
  await bgScreen.close().catch(() => {});

  // ---- 页面错误汇总 ----
  check('浏览器全程无未捕获页面错误/控制台错误', pageErrors.length === 0,
    pageErrors.slice(0, 5).join(' | ') || '无错误');
}

function writeJson(name, data) {
  try {
    writeFileSync(join(ROOT, '.screen-verify', name), JSON.stringify(data, null, 1));
  } catch (error) {
    console.log(`写样本失败 ${name}: ${error.message}`);
  }
}

function writeReport(fatal) {
  const passed = results.filter((r) => r.ok).length;
  const total = results.length;
  const report = {
    generatedAt: new Date().toISOString(),
    passed, total,
    fatal: fatal ? String(fatal?.stack || fatal) : null,
    checks: results,
    pageErrors,
  };
  writeFileSync(join(ROOT, '.screen-verify', 'report.json'), JSON.stringify(report, null, 2));
  const lines = [
    '# 双节拍幕双屏同步 · 浏览器复核报告',
    '',
    `时间：${report.generatedAt}`,
    `结果：**${passed}/${total} 项通过**`,
    '',
    '| 检查 | 结果 | 细节 |',
    '| --- | --- | --- |',
    ...results.map((r) => `| ${r.name.replace(/\|/g, '／')} | ${r.ok ? '✅' : '❌'} | ${r.detail.replace(/\|/g, '／')} |`),
  ];
  if (fatal) lines.push('', '## 致命错误', '```', String(fatal?.stack || fatal), '```');
  if (pageErrors.length) lines.push('', '## 页面错误', ...pageErrors.map((e) => `- ${e}`));
  writeFileSync(join(ROOT, '.screen-verify', 'REPORT.md'), lines.join('\n') + '\n');
  console.log(`\n===== ${passed}/${total} checks passed =====`);
}

run()
  .catch((error) => {
    console.error('VERIFY FATAL:', error);
    writeReport(error);
    return stopServer().then(() => browser?.close()).then(() => process.exit(1));
  })
  .then(async () => {
    writeReport(null);
    await context?.close().catch(() => {});
    await browser?.close().catch(() => {});
    await stopServer();
    const failed = results.filter((r) => !r.ok).length;
    process.exit(failed ? 1 : 0);
  });
