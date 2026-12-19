// Node-only regression test for the independent read-only queue companion.
const vm=require('vm'), fs=require('fs'), assert=require('assert');
const source=fs.readFileSync('docs/gs-library.js','utf8').split('// Shared website queue in Telegram:')[1].split('\n').slice(1).join('\n');
function mount(proof, fetcher) {
  const elements=[], listeners={},scheduled=new Map();let requests=[],timer=0;
  function el(tag) {
    const n={tag,children:[],textContent:'',hidden:false,attrs:{},
      setAttribute(k,v){this.attrs[k]=v},append(...a){this.children.push(...a)},replaceChildren(...a){this.children=a},
      insertBefore(a){this.children.push(a)},querySelector(){return null},contains(e){return this===e||this.children.includes(e)},focus(){}};
    elements.push(n);return n;
  }
  const header=el('header'),history=el('section'),head=el('head'),body=el('body');
  const document={head,body,hidden:false,querySelector:()=>header,getElementById:()=>history,createElement:el,addEventListener:(k,v)=>listeners[k]=v};
  const window={Telegram:{WebApp:{initData:proof}}};
  vm.runInNewContext(source,{document,window,showView(){},isWeb:()=>true,AbortController,
    setTimeout:(fn,delay)=>{scheduled.set(++timer,delay);return timer},clearTimeout:id=>scheduled.delete(id),fetch:async(url,opts)=>{requests.push({url,opts});return fetcher()}});
  return {elements,requests,header,body,window,listeners,scheduled};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
 const unauth=mount('',()=>{throw Error('must not fetch')});assert.equal(unauth.requests.length,0);
 const m=mount('signed-proof',()=>({ok:true,status:200,json:async()=>({ok:true,items:[
   {id:'1',model_name:'Image',status:'running'},
   {id:'2',model_name:'Video',status:'failed',refunded:true}]})}));
 await tick();assert.equal(m.requests.length,1);
 assert.equal(m.requests[0].url,'/api/miniapp/queue');assert.equal(m.requests[0].opts.credentials,'omit');
 assert.deepEqual(JSON.parse(m.requests[0].opts.body),{initData:'signed-proof'});
 const badge=m.elements.find(e=>e.className==='gs-queue-badge');assert.equal(badge.textContent,'1');assert(!badge.hidden);
 assert(m.elements.some(e=>e.textContent==='Ошибка · монеты возвращены'));
 const fail=mount('signed-proof',()=>({ok:false,status:401}));await tick();
 assert(fail.elements.some(e=>e.textContent==='Открой приложение заново из Telegram.'));
 fail.elements.find(e=>e.className==='gs-queue-button').onclick();await tick();assert.equal(fail.requests.length,1);
 const idle=mount('signed-proof',()=>({ok:true,status:200,json:async()=>({ok:true,items:[]})}));
 await tick();assert.equal(idle.scheduled.size,0);
 assert.deepEqual([...m.scheduled.values()],[15000]);
 const button=idle.elements.find(e=>e.className==='gs-queue-button');
 button.onclick();await tick();assert.deepEqual([...idle.scheduled.values()],[4000]);
 button.onclick();assert.equal(idle.scheduled.size,0);
 assert.equal(fail.scheduled.size,0);
 console.log('Mini App shared queue UI: 4 scenarios passed');
})().catch(err=>{console.error(err);process.exitCode=1});
