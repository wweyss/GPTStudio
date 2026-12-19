const assert = require('node:assert/strict');
const vm = require('node:vm');
const html = require('node:fs').readFileSync(require('node:path').join(__dirname,'../app.html'),'utf8');
const src = html.slice(html.indexOf('const GQ={'),html.indexOf("document.addEventListener('click',e=>{if(e.target.closest&&e.target.closest('#gq-btn'))"));
const removed=[], events=[], state={user:{},csrf:'first'};
let respond;
const q=vm.runInNewContext(src+'\nGQ',{
 state,document:{hidden:false,dispatchEvent:e=>events.push(e.type)},Event,AbortController,
 clearTimeout,setTimeout,clearInterval,$:()=>null,sessionStorage:{removeItem:k=>removed.push(k)},
 api:(url,opts)=>respond(url,opts)
});
const list=(...items)=>({ok:true,items});
(async()=>{
 assert.deepEqual(removed,['gs.gq']);
 let release,signal;
 respond=(url,opts)=>new Promise(resolve=>{release=resolve;signal=opts.signal});
 const late=q.poll(true);
 q.add('1','model','private');q.reset();state.csrf='next';
 assert(signal.aborted);
 release(list({id:'1',status:'running'}));await late;
 assert.equal(q.items.size,0);
 respond=()=>list({id:'2',status:'needs_review'});
 await q.poll(true);assert(q.act(q.items.get('2')));
 respond=()=>list({id:'2',status:'failed',refunded:true});
 await q.poll();const job=q.items.get('2');
 assert(job.unseen&&job.refunded&&!q.act(job));
 assert.deepEqual(events,['gs-job-done']);
 q.show(true);assert(!job.unseen);q.reset();
 respond=()=>list({id:'3',status:'queued'});await q.poll(true);
 const fallback=item=>url=>url==='/api/web/queue'?list():item;
 respond=fallback({status:503});await q.poll();assert(q.act(q.items.get('3')));
 respond=fallback({ok:true,item:{id:'3',status:'failed',refunded:true}});
 await q.poll();assert(q.items.get('3').refunded);
 respond=()=>list({id:'4',status:'running'});await q.poll(true);
 respond=fallback({status:404});await q.poll();assert(!q.items.has('4'));
 respond=()=>({status:403});await q.poll(true);assert.equal(q.items.size,0);
 console.log('Web queue session, refund, badge and fallback checks passed');
})().catch(err=>{console.error(err);process.exitCode=1});
