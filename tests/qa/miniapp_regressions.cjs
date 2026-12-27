// Behavioural tests for the Mini App script (node tests/miniapp_behavior.js). Runs index.html's <script> in a vm with a DOM stub.
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[2] || require('path').join(__dirname, '../../index.html'), 'utf8');
const script = html.slice(html.indexOf('<script>') + 8, html.indexOf('</script>', html.indexOf('<script>')));

// Initial text / hidden state of every element with an id, taken from the real markup (the page relies on them: balance dash, hidden notices).
const initial = {};
for (const m of html.slice(0, html.indexOf('<script>')).matchAll(/<(\w+)([^>]*?)\bid="([^"]+)"([^>]*)>([^<]*)/g)) {
  initial[m[3]] = {hidden: /(^|\s)hidden(\s|=|$)/.test(m[2] + ' ' + m[4]), text: m[5].replace(/&amp;/g, '&').trim()};
}

function load({search = '', initData = 'init', platform = 'tdesktop', hostname = '', catalog = null} = {}) {
  const els = {};
  const mk = id => {
    const init = initial[id] || {hidden: false, text: ''};
    const e = {textContent: init.text, hidden: init.hidden, value: '', disabled: false, placeholder: '', dataset: {}, style: {}, children: [], attrs: {}, handlers: {},
      classList: {add() {}, remove() {}, toggle() {}, contains: () => false},
      append(...a) { this.children.push(...a) }, replaceChildren(...a) { this.children = a }, setAttribute(k, v) { this.attrs[k] = v },
      removeAttribute(k) { delete this.attrs[k] }, addEventListener(t, f) { this.handlers[t] = f }, focus() {}, dispatchEvent() {}, closest: () => null,
      querySelector: () => null, remove() {}};
    return e;
  };
  const sent = [], posts = [], gets = [], closed = [];
  let entropy = 0;
  class FormData { constructor() { this.items = [] } append(k, v, name) { this.items.push([k, v, name]) } get(k) { return (this.items.find(i => i[0] === k) || [])[1] } getAll(k) { return this.items.filter(i => i[0] === k).map(i => i[1]) } }
  const sandbox = {
    console, TextEncoder, TextDecoder, URLSearchParams, atob, Event, setTimeout: () => 0, clearTimeout: () => {}, Date, JSON, Uint8Array, Math, Number, Object, Array, String, Set, RegExp, Error,
    document: {getElementById: id => els[id] || (els[id] = mk(id)), createElement: () => mk(), createElementNS: () => mk(), querySelectorAll: () => [], addEventListener() {}},
    location: {search, hostname},
    FormData, URL: {createObjectURL: f => 'blob:' + f.name, revokeObjectURL() {}},
    fetch: async (url, opts = {}) => {
      if (!opts.body) { gets.push(url); return catalog ? {ok: true, json: async () => catalog} : {ok: false, json: async () => ({ok: false})} }
      posts.push({url, body: opts.body}); return {ok: true, json: async () => ({ok: true})} },
    crypto: {getRandomValues: a => a.fill(++entropy)},
  };
  const winHandlers = {};
  sandbox.window = sandbox; sandbox.scrollTo = () => {}; sandbox.addEventListener = (t, f) => { winHandlers[t] = f };
  sandbox.Telegram = {WebApp: {platform, initData, initDataUnsafe: {}, sendData: b => sent.push(b), ready() {}, expand() {}, close() { closed.push(1) }, isVersionAtLeast: () => false}};
  const ctx = vm.createContext(sandbox);
  vm.runInContext(script, ctx);
  return {ctx, els, sent, posts, gets, closed, winHandlers, run: code => vm.runInContext(code, ctx)};
}
const b64 = o => Buffer.from(JSON.stringify(o)).toString('base64url');
const profile = c => ({v: 2, id: 7, name: 'Иван', username: 'ivan', paid_credits: 100, bonus_credits: 5, pk: [['p1', 100, 50]], c});
const queue = [];
const test = (name, fn) => { queue.push([name, fn]) };


const PRICED = [['primary',1,0],['sonnet56',9,0],['flux',5,0],['veo',400,0],['wan',200,0],['edit_speed',18,0]];
const web = () => {
  const t = load({search:'?data='+b64(profile(PRICED)),hostname:'miniapp.qa.invalid'});
  t.run('applyProfile()');
  return t;
};

test('QA-01: no unsupported short-duration selector; explicit duration goes to studio', async () => {
  const t=web();
  assert.ok(html.includes('data-dur="0"'));
  assert.ok(!html.includes('data-dur="5"')&&!html.includes('data-dur="10"'));
  t.run("setTool('video');genDur=0");
  assert.strictEqual(t.run('extGen()'),false);
  t.els.prompt.value='QA video';
  await t.run('sendGenerate()');
  assert.strictEqual(t.posts.length,1);
  assert.strictEqual(t.posts[0].body.get('model'),'veo');
  let dest='';
  t.ctx.Telegram.WebApp.openLink=u=>{dest=u};
  t.ctx.fetch=async (url,opts)=>{t.posts.push({url,body:opts.body});return {ok:true,status:201,json:async()=>({ok:true,id:'abcdefghijklmnopqrstuv'})}};
  t.run("genKeys.video='wan';genDur=20");await t.run('sendGenerate()');
  assert.strictEqual(t.posts.length,2);
  assert.strictEqual(t.posts[1].url,'/api/miniapp/handoff');
  assert.strictEqual(t.posts[1].body.get('duration'),'20');
  assert.ok(dest.includes('#video?handoff='));
});

test('QA-02: refreshing profile preserves an available selected model', () => {
  const t=web();
  t.run("setTool('chat');textKey='sonnet56';applyProfile()");
  assert.strictEqual(t.run('textCurrent().slot'),'sonnet56');
});

test('QA-02b: late public catalog cannot overwrite fresh profile', async () => {
  const t=load({hostname:'miniapp.qa.invalid'});
  let release;
  t.ctx.fetch=()=>new Promise(resolve=>{release=resolve});
  const pending=t.run('loadPublicCatalog()');
  t.run("applyProfile("+JSON.stringify(profile(PRICED))+");setTool('chat');textKey='sonnet56'");
  release({ok:true,json:async()=>({ok:true,c:[['primary',99,0]]})});
  await pending;
  assert.strictEqual(t.run('textCurrent().slot'),'sonnet56');
  assert.strictEqual(t.run("models.find(m=>m.slot==='primary').price"),1);
});

test('QA-02c: unavailable selection blocks until explicit replacement', () => {
  const t=web();
  t.run("setTool('chat');textKey='sonnet56';applyProfile("+JSON.stringify(profile([['primary',1,0],['sonnet56',9,2]]))+")");
  assert.strictEqual(t.run('textCurrent()'),null);
  assert.strictEqual(t.run('textKey'),'sonnet56');
  assert.ok(t.els['text-go'].disabled);
  t.run("openModel('primary')");
  assert.strictEqual(t.run('textCurrent().slot'),'primary');
});

test('QA-03: retry after lost HTTP response reuses pending operation ID', async () => {
  const t=web();
  t.run("setTool('image')");
  t.els.prompt.value='QA retry same request';
  t.ctx.fetch=async (url, opts) => {
    t.posts.push({url,body:opts.body});
    throw new Error('simulated lost response');
  };
  await t.run('sendGenerate()');
  await t.run('sendGenerate()');
  assert.strictEqual(t.posts.length,2);
  assert.strictEqual(t.posts[0].body.get('request_id'),t.posts[1].body.get('request_id'));
});

test('QA-03b: accepted request permits intentional identical new submission', async () => {
  const t=web();t.run("setTool('image')");t.els.prompt.value='QA new';
  let unlock;
  t.ctx.setTimeout=(fn,ms)=>{if(ms===1500)unlock=fn};
  await t.run('sendGenerate()');
  t.run('applyProfile()');
  await t.run('sendGenerate()');
  assert.strictEqual(t.posts.length,1);
  assert.ok(t.els['gen-go'].disabled);
  unlock();
  await t.run('sendGenerate()');
  assert.strictEqual(t.posts.length,2);
  assert.ok(t.posts[0].body.get('request_id')!==t.posts[1].body.get('request_id'));
});
test('QA-03c: duplicate acknowledgement stops retry without another paid ID', async () => {
  const t=web();t.run("setTool('image')");t.els.prompt.value='QA duplicate';
  let n=0;t.ctx.fetch=async (url,opts)=>{
    t.posts.push({url,body:opts.body});
    if(++n===1)throw Error('response lost');
    return {ok:false,status:409,json:async()=>({ok:false,code:'request_already_accepted'})};
  };
  await t.run('sendGenerate()');assert.strictEqual(await t.run('sendGenerate()'),true);
  assert.strictEqual(t.posts[0].body.get('request_id'),t.posts[1].body.get('request_id'));
});
test('QA-06: expired auth is never silently replaced or used again', async () => {
  const t=web();t.run("setTool('image')");t.els.prompt.value='QA expired';
  t.ctx.fetch=async (url,opts)=>{t.posts.push({url,body:opts.body});return {ok:false,status:401,json:async()=>({ok:false})}};
  await t.run('sendGenerate()');await t.run('sendGenerate()');
  assert.strictEqual(t.posts.length,1);assert.strictEqual(t.sent.length,0);
  assert.strictEqual(t.run('authExpired'),true);
});
test('QA-04: menu launch text request uses acknowledged transport', async () => {
  const t=web();
  t.ctx.Telegram.WebApp.sendData=()=>{throw new Error('not a keyboard launch')};
  t.run("setTool('chat')");
  t.els['text-prompt'].value='QA text';
  await t.run('sendText()');
  assert.strictEqual(t.posts.length,1);
  assert.strictEqual(t.posts[0].body.get('action'),'text_request');
});

test('QA-05: handoff to studio preserves draft and selected count', async () => {
  const t=web();
  let dest='';
  t.ctx.Telegram.WebApp.openLink=u=>{dest=u};
  t.run("setTool('image');genCount=4");
  t.els.prompt.value='QA draft';
  t.ctx.fetch=async (url,opts)=>{t.posts.push({url,body:opts.body});return {ok:true,status:201,json:async()=>({ok:true,id:'abcdefghijklmnopqrstuv'})}};
  assert.strictEqual(await t.run('sendGenerate()'),true);
  assert.strictEqual(t.posts.length,1);
  assert.strictEqual(t.posts[0].url,'/api/miniapp/handoff');
  assert.strictEqual(t.posts[0].body.get('prompt'),'QA draft');
  assert.strictEqual(t.posts[0].body.get('count'),'4');
  assert.strictEqual(t.posts[0].body.get('model'),'flux');
  assert.strictEqual(dest,'https://gptstudioai.ru/studio#images?handoff=abcdefghijklmnopqrstuv');
});

test('QA-07: image aspect ratio is sent in direct generation', async () => {
  const t=web();t.run("setTool('image');genRatio='16:9'");t.els.prompt.value='QA ratio';
  await t.run('sendGenerate()');
  assert.strictEqual(t.posts.length,1);
  assert.strictEqual(t.posts[0].body.get('ratio'),'16:9');
});
test('QA-08: image aspect ratio survives studio handoff', async () => {
  const t=web();t.run("setTool('image');genCount=4;genRatio='3:4'");t.els.prompt.value='QA ratio handoff';
  t.ctx.Telegram.WebApp.openLink=()=>{};
  t.ctx.fetch=async (url,opts)=>{t.posts.push({url,body:opts.body});return {ok:true,status:201,json:async()=>({ok:true,id:'abcdefghijklmnopqrstuv'})}};
  await t.run('sendGenerate()');
  assert.strictEqual(t.posts[0].url,'/api/miniapp/handoff');
  assert.strictEqual(t.posts[0].body.get('ratio'),'3:4');
});
(async()=>{
  let failed=0;
  for(const [name,fn] of queue){
    try { await fn(); console.log('PASS '+name); }
    catch(e){ failed++; console.error('FAIL '+name+'\n  '+e.message); }
  }
  console.log((queue.length-failed)+' passed, '+failed+' failed');
  process.exitCode=failed?1:0;
})().catch(e=>{console.error(e);process.exitCode=1;});
