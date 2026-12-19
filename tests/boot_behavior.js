// Offline tests of the Mini App splash controller: node tests/boot_behavior.js.
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(process.argv[2]||'index.html','utf8');
const script=html.match(/<script id="gs-boot-init">([\s\S]*?)<\/script>/)[1];
function setup({reduce=false,reject=false}={}){
 let now=0,id=0,played=0,paused=0,src,queue=new Map(),handlers={},vhandlers={};
 const classes=new Set(),boot={hidden:false,classList:{add:k=>classes.add(k),remove:k=>classes.delete(k)}};
 const video={dataset:{src:'gptstudio-boot.mp4'},set src(v){src=v},play(){played++;return{catch(fn){if(reject)fn()}}},pause(){paused++},addEventListener(k,f){vhandlers[k]=f}};
 const document={readyState:'loading',getElementById:k=>k==='gs-boot'?boot:video,addEventListener:(k,f)=>handlers[k]=f,removeEventListener:k=>delete handlers[k]};
 const setTimeout=(fn,ms)=>{queue.set(++id,{fn,at:now+ms});return id};
 vm.runInNewContext(script,{document,window:{matchMedia:()=>({matches:reduce})},Date:{now:()=>now},setTimeout,clearTimeout:i=>queue.delete(i)});
 return {boot,classes,video,handlers,vhandlers,get played(){return played},get paused(){return paused},get src(){return src},
  tick(ms){const end=now+ms;while(true){const next=[...queue].filter(([,v])=>v.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];if(!next)break;now=next[1].at;queue.delete(next[0]);next[1].fn()}now=end},
  ready(){document.readyState='interactive';handlers.DOMContentLoaded()}};
}
{
 const x=setup();assert.equal(x.src,'gptstudio-boot.mp4');assert.equal(x.played,1);
 x.vhandlers.playing();assert(x.classes.has('is-playing'));x.ready();x.tick(4900);assert(!x.boot.hidden);x.vhandlers.ended();assert(x.boot.hidden);assert.equal(x.paused,1);
}
{
 const x=setup({reduce:true});assert.equal(x.played,0);assert.equal(x.src,undefined);x.ready();assert(x.boot.hidden);
}
{
 const x=setup({reject:true});assert(!x.classes.has('is-playing'));x.ready();assert(x.boot.hidden);
}
{
 const x=setup();x.vhandlers.playing();x.vhandlers.error();assert(!x.classes.has('is-playing'));x.ready();assert(x.boot.hidden);
}
{
 const x=setup();x.tick(5200);assert(x.boot.hidden);x.vhandlers.playing();assert(!x.classes.has('is-playing'));assert.equal(x.paused,1);
}
{
 const x=setup();x.handlers.pointerdown();assert(x.boot.hidden);x.ready();x.tick(6000);assert.equal(x.paused,1);
}
{
 const x=setup();x.ready();x.tick(1000);assert(x.boot.hidden);
}
console.log('7 splash controller tests passed');
