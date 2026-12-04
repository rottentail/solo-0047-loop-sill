import {chromium} from 'playwright';
const browser = await chromium.launch({headless:true, args:['--autoplay-policy=no-user-gesture-required']});
const context = await browser.newContext({viewport:{width:1024,height:576}});
const page = await context.newPage();
const errs=[]; page.on('pageerror', e=>errs.push(e.message));
const url='http://127.0.0.1:8791/screen?capture=8e97c06bc8f6b260f8e07434d7fc18d4d8e233b6a18cc4c3f9aa1c89549ae53e&start=12&end=68&overlap=6&offset=937';
await page.goto(url, {waitUntil:'networkidle'});
await page.waitForFunction(()=>window.__screen?.ready, null, {timeout:15000});
await new Promise(r=>setTimeout(r,800));
const metrics = await page.evaluate(()=>{
  const q=s=>{const el=document.querySelector(s); if(!el) return null; const r=el.getBoundingClientRect(); const cs=getComputedStyle(el); return {rect:{x:r.x,y:r.y,w:r.width,h:r.height}, display:cs.display, position:cs.position, flex:cs.flex, height:cs.height, visibility:cs.visibility, overflow:cs.overflow};};
  return {inner:[window.innerWidth,window.innerHeight], body:q('body'), stage:q('.screen-stage'), bar:q('.screen-bar'), canvas:q('#screen-canvas'), barText:document.querySelector('#screen-status-text')?.textContent, frameText:document.querySelector('#screen-frame')?.textContent, ready:document.body.dataset.ready};
});
console.log(JSON.stringify(metrics,null,1));
console.log('ERRS', errs);
await page.screenshot({path:'/workspace/.screen-verify/shots/layout-screen.png'});
await browser.close();
