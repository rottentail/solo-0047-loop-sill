import {chromium} from 'playwright';
const browser = await chromium.launch({headless:true, args:['--autoplay-policy=no-user-gesture-required']});
const context = await browser.newContext({viewport:{width:1440,height:900}});
const main = await context.newPage();
const errs=[]; main.on('pageerror',e=>errs.push('main '+e.message));
let popup=null;
context.on('page', p=>{ popup=p; p.on('pageerror',e=>errs.push('popup '+e.message)); });
await main.goto('http://127.0.0.1:8791/', {waitUntil:'domcontentloaded'});
await main.waitForSelector('#preview:not([disabled])', {timeout:15000});
await main.click('#preview');
await main.waitForFunction(()=>window.__loopSill?.hasMedia===true, null, {timeout:30000});
await main.click('#open-screen');
await new Promise(r=>setTimeout(r,1500));
await popup.waitForFunction(()=>window.__screen?.ready && window.__screen.connected, null, {timeout:15000});
// play + pause like scenario 3
await main.click('#play'); await new Promise(r=>setTimeout(r,1200));
await main.click('#play'); await new Promise(r=>setTimeout(r,400));
console.log('paused main frame=', await main.evaluate(()=>__loopSill.frame), 'screen=', await popup.evaluate(()=>__screen.frame));
for (const frame of [5,20,44,49,0]) {
  await main.evaluate((v)=>{ const el=document.querySelector('#seek'); el.value=String(v); el.dispatchEvent(new Event('input',{bubbles:true})); }, frame);
  const poll=[];
  for (let i=0;i<20;i++){ await new Promise(r=>setTimeout(r,100)); const st=await popup.evaluate(()=>window.__screen.state); poll.push(st.frame); if (st.frame===frame) break; }
  const mf = await main.evaluate(()=>__loopSill.frame);
  console.log(`seek ${frame}: main=${mf} screen poll=${JSON.stringify(poll)}`);
}
console.log('ERRORS', JSON.stringify(errs));
await browser.close();
