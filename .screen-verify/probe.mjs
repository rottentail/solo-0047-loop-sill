import {chromium} from 'playwright';
const browser = await chromium.launch({headless:true, args:['--autoplay-policy=no-user-gesture-required']});
const page = await browser.newPage();
await page.goto('about:blank');
const result = await page.evaluate(async () => {
  const AC = window.AudioContext || window.webkitAudioContext;
  const ctx = new AC();
  await ctx.resume();
  const t0 = ctx.currentTime;
  await new Promise(r => setTimeout(r, 600));
  const t1 = ctx.currentTime;
  return {state: ctx.state, t0, t1, advanced: t1 - t0};
});
console.log('AUDIO CLOCK:', JSON.stringify(result));
await browser.close();
