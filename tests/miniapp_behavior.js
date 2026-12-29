// Behavioural tests for the Mini App script (node tests/miniapp_behavior.js). Runs index.html's <script> in a vm with a DOM stub.
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[2] || 'index.html', 'utf8');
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
  class FormData { constructor() { this.items = [] } append(k, v, name) { this.items.push([k, v, name]) } get(k) { return (this.items.find(i => i[0] === k) || [])[1] } getAll(k) { return this.items.filter(i => i[0] === k).map(i => i[1]) } }
  const sandbox = {
    console, TextEncoder, TextDecoder, URLSearchParams, atob, Event, setTimeout, clearTimeout, Date, JSON, Uint8Array, Math, Number, Object, Array, String, Set, RegExp, Error,
    document: {getElementById: id => els[id] || (els[id] = mk(id)), createElement: () => mk(), createElementNS: () => mk(), querySelectorAll: () => [], addEventListener() {}},
    location: {search, hostname},
    FormData, URL: {createObjectURL: f => 'blob:' + f.name, revokeObjectURL() {}},
    fetch: async (url, opts = {}) => {
      if (!opts.body) { gets.push(url); return catalog ? {ok: true, json: async () => catalog} : {ok: false, json: async () => ({ok: false})} }
      posts.push({url, body: opts.body}); return {ok: true, json: async () => ({ok: true})} },
    crypto: {getRandomValues: a => a.fill(7)},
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
let n = 0;
const queue = [];
const test = (name, fn) => { queue.push([name, fn]) };

test('no payload: static catalog is unconfirmed, nothing purchasable, instruction shown, no fake balance', () => {
  const t = load();
  t.run('applyProfile()');
  assert.ok(t.run('models.length') > 0);
  assert.strictEqual(t.run('catalogConfirmed'), false);
  assert.ok(t.run('models.every(m=>m.status==="Доступность уточняется"&&m.unconfirmed&&!ready(m)&&m.price===null)'));
  assert.strictEqual(t.els['no-profile'].hidden, false);
  assert.ok(/\/start/.test(t.els['no-profile'].textContent));
  assert.strictEqual(t.ctx.document.getElementById('big-balance').textContent, '—');
  assert.strictEqual(t.run('priceLabel(models[0])'), 'Цена уточняется в боте');
});

test('no payload: every paid sendData path is blocked', () => {
  const t = load();
  t.run('applyProfile()');
  t.els['prompt'].value = 'cat'; t.els['text-prompt'].value = 'hi'; t.els['assist-model'].value = 'primary';
  t.run('sendGenerate();sendEnhance();sendText()');
  assert.strictEqual(t.run("send({action:'generate',type:'photo',model:'primary',prompt:'x'},{rid:true})"), false);
  assert.strictEqual(t.run("send({action:'enhance_prompt',target_model:'primary',text_model:'primary',idea:'x'},{rid:true})"), false);
  assert.strictEqual(t.sent.length, 0);
});

test('empty catalog array in payload also falls back', () => {
  const t = load({search: '?data=' + b64(profile([]))});
  t.run('applyProfile()');
  assert.strictEqual(t.run('catalogConfirmed'), false);
  assert.ok(t.run('models.every(m=>!ready(m))'));
});

test('confirmed payload keeps real statuses and allows paid send for ready models only', () => {
  const t = load({search: '?data=' + b64(profile([['primary', 2, 0], ['haiku', 3, 1], ['sonnet56', 4, 2]]))});
  t.run('applyProfile()');
  assert.strictEqual(t.run('catalogConfirmed'), true);
  assert.strictEqual(t.els['no-profile'].hidden, true);
  const st = JSON.parse(t.run('JSON.stringify(models.map(m=>[m.slot,m.status]))'));
  assert.deepStrictEqual(st.filter(([k]) => ['primary', 'haiku', 'sonnet56'].includes(k)).sort(), [['sonnet56', 'Недоступна'], ['haiku', 'Скоро'], ['primary', 'Подключено']].sort());
  assert.strictEqual(t.run("send({action:'text_request',model:'primary',prompt:'hi'},{rid:true})"), true);
  assert.strictEqual(t.sent.length, 1);
  assert.strictEqual(t.run("send({action:'text_request',model:'haiku',prompt:'hi'},{rid:true})"), false);
  assert.strictEqual(t.run("send({action:'text_request',model:'nope',prompt:'hi'},{rid:true})"), false);
  assert.strictEqual(t.sent.length, 1);
  assert.strictEqual(t.els['big-balance'].textContent.includes('105'), true);
});

test('sendData size limit still enforced', () => {
  const t = load({search: '?data=' + b64(profile([['primary', 2, 0]]))});
  t.run('applyProfile()');
  assert.strictEqual(t.run("send({action:'text_request',model:'primary',prompt:'я'.repeat(3000)},{rid:true})"), false);
});


const PRICED = [['primary', 1, 0], ['haiku', 2, 0], ['sonnet56', 9, 0], ['flux', 5, 0], ['veo', 400, 0], ['edit_speed', 18, 0], ['edit_quality', 44, 0]];
const web = (extra = {}) => load({search: '?data=' + b64(profile(PRICED)), hostname: 'gptstudioai.ru', ...extra});
const fakeFile = (name, size = 1000, type = 'image/png') => ({name, size, type});

test('compact currency: 🪙 on selects/cards, full "монеток" only for balance and packages', () => {
  const t = load({search: '?data=' + b64(profile(PRICED))});
  t.run('applyProfile()');
  assert.strictEqual(t.run("priceLabel(models.find(m=>m.slot==='primary'))"), 'от 1 🪙');
  assert.strictEqual(t.run("priceLabel(models.find(m=>m.slot==='edit_speed'))"), '18 🪙');
  assert.ok(!script.includes('🟡'));
  assert.ok(/монет/.test(t.els['big-balance'].textContent), t.els['big-balance'].textContent);
  assert.ok(/монет/.test(t.els['paid-balance'].textContent));
  assert.strictEqual(t.els['chip-balance'].textContent, '105 🪙');
  assert.ok(/^100 монеток — 50 ⭐$/.test(t.run("packages.length?document.getElementById('package-list').children[0].children[0].textContent:''")));
});

test('selects: dynamic one-line hint updates on change (engine, price, charge source)', () => {
  const t = load({search: '?data=' + b64(profile(PRICED))});
  t.run('applyProfile()');
  t.run("setTool('image')");
  t.els['gen-select'].value = 'flux'; t.els['gen-select'].handlers.change();
  assert.strictEqual(t.els['gen-hint'].textContent, 'Nano Banana Lite • 5 🪙 — быстрый арт, основной баланс');
  t.run("setTool('video')");
  t.els['gen-select'].value = 'veo'; t.els['gen-select'].handlers.change();
  assert.strictEqual(t.els['gen-hint'].textContent, 'Veo 3.1 Lite • 400 🪙 — кинокачество 4 сек, основной баланс');
  t.run("setTool('chat')");
  t.els['text-select'].value = 'primary'; t.els['text-select'].handlers.change();
  assert.strictEqual(t.els['text-hint'].textContent, 'DeepSeek V4 • от 1 🪙 — быстрые ответы, можно с бонусов');
  t.els['text-select'].value = 'sonnet56'; t.els['text-select'].handlers.change();
  assert.ok(/^Claude Sonnet 5\.6 • от 9 🪙 — .*основной баланс$/.test(t.els['text-hint'].textContent));
  t.els['assist-model'].value = 'haiku'; t.els['assist-model'].handlers.change();
  assert.ok(t.els['assist-hint'].textContent.startsWith('Claude Haiku 5.5 • от 2 🪙 — '));
});

test('photo editor: tier select hint, 8 scenarios, 1-2 photo slots with preview and removal', () => {
  const t = load({search: '?data=' + b64(profile(PRICED))});
  t.run('applyProfile()');
  t.run("setTool('edit')");
  assert.strictEqual(t.els['edit-hint'].textContent, '⚡ Скорость • 18 🪙 — мгновенная правка для соцсетей');
  t.els['edit-tier'].value = 'edit_quality'; t.els['edit-tier'].handlers.change();
  assert.strictEqual(t.els['edit-hint'].textContent, '💎 Качество • 44 🪙 — высокая детализация и ретушь');
  assert.strictEqual(t.run('EDIT_PRESETS.length'), 8);
  assert.strictEqual(t.els['edit-presets'].children.length, 8);
  t.els['edit-files'].handlers.change({target: {files: [fakeFile('a.png'), fakeFile('b.jpg', 10, 'image/jpeg'), fakeFile('c.png')], value: 'x'}});
  assert.strictEqual(t.run('editFiles.length'), 2);  // strictly at most two
  assert.strictEqual(t.els['edit-previews'].children.length, 2);
  assert.strictEqual(t.els['edit-pick'].hidden, true);
  t.run('removeFile(0)');
  assert.strictEqual(t.run('editFiles.length'), 1);
  assert.strictEqual(t.els['edit-pick'].hidden, false);
  t.run('addFiles([{name:"x.gif",size:5,type:"image/gif"},{name:"big.png",size:11*1024*1024,type:"image/png"}])');
  assert.strictEqual(t.run('editFiles.length'), 1);  // wrong type and oversized files are refused
});

test('web service: photo edit goes to POST /api/miniapp/generate as multipart, not sendData', async () => {
  const t = web();
  t.run('applyProfile()');
  t.run("setTool('edit')");
  t.els['edit-tier'].value = 'edit_quality'; t.els['edit-tier'].handlers.change();
  t.run("editPreset='bg'");
  t.els['edit-files'].handlers.change({target: {files: [fakeFile('a.png'), fakeFile('b.png')], value: ''}});
  t.els['edit-prompt'].value = '';
  t.run('sendEdit()');                                  // scenario needs a description
  assert.strictEqual(t.posts.length, 0);
  assert.strictEqual(t.els['edit-error'].hidden, false);
  t.els['edit-prompt'].value = 'пляж';
  await t.run('sendEdit()');
  assert.strictEqual(t.sent.length, 0);
  assert.strictEqual(t.posts.length, 1);
  const {url, body} = t.posts[0];
  assert.strictEqual(url, '/api/miniapp/generate');
  assert.deepStrictEqual([body.get('initData'), body.get('action'), body.get('edit_tier'), body.get('edit_preset'), body.get('prompt')], ['init', 'photo_edit', 'quality', 'bg', 'пляж']);
  assert.strictEqual(body.getAll('images[]').length, 2);
  assert.ok(/^[A-Za-z0-9_-]{8,40}$/.test(body.get('request_id')));
  assert.strictEqual(t.els['toast'].textContent, '✅ Запрос принят! Результат придёт в чат с ботом');
});

test('web service: no photo / unconfirmed catalog / server error never post silently', async () => {
  const t = web();
  t.run('applyProfile()');
  t.run("setTool('edit')");
  t.run('sendEdit()');
  assert.strictEqual(t.posts.length, 0);               // no photo attached
  const none = load({hostname: 'gptstudioai.ru'});
  none.run('applyProfile()');
  none.run("editFiles=[{file:{name:'a.png'},url:'u'}]");
  assert.strictEqual(await none.run("submitWeb({action:'photo_edit'},[],{models:['edit_speed']})"), false);
  assert.strictEqual(none.posts.length, 0);
});

test('web service: generate uses fetch on the own domain and sendData fallback on *.github.io', async () => {
  const t = web();
  t.run('applyProfile()');
  t.run("setTool('image')");
  t.els['prompt'].value = 'cat';
  await t.run('sendGenerate()');
  assert.strictEqual(t.sent.length, 0);
  assert.strictEqual(t.posts[0].body.get('action'), 'generate');
  assert.strictEqual(t.posts[0].body.get('model'), 'flux');
  const gh = load({search: '?data=' + b64(profile(PRICED)), hostname: 'someone.github.io'});
  gh.run('applyProfile()');
  gh.run("setTool('image')");
  gh.els['prompt'].value = 'cat';
  gh.run('sendGenerate()');
  gh.run('applyProfile();sendGenerate()');
  assert.strictEqual(gh.posts.length, 0);
  assert.strictEqual(gh.sent.length, 1);
  assert.strictEqual(JSON.parse(gh.sent[0]).action, 'generate');
  gh.run("setTool('edit')");
  gh.run("editFiles=[{file:{name:'a.png'},url:'u'}]");
  gh.run('sendEdit()');
  assert.strictEqual(gh.posts.length + gh.sent.length, 1);  // photos cannot travel through sendData: only a hint is shown
});

test('catalog sorting: recommended / new / cheapest first; badges for new and recommended models', () => {
  const t = load();
  t.run('applyProfile()');
  t.run("models=[{slot:'a',price:30,rec:false,isNew:false},{slot:'b',price:20,rec:true,isNew:false},{slot:'c',price:10,rec:false,isNew:true},{slot:'d',price:null,rec:false,isNew:false},{slot:'e',price:5,rec:true,isNew:true}]");
  const order = k => t.run("sortKey='" + k + "';sortList(models).map(m=>m.slot).join('')");
  assert.strictEqual(order('rec'), 'beacd');
  assert.strictEqual(order('new'), 'ceabd');
  assert.strictEqual(order('cheap'), 'ecbad');
  assert.strictEqual(t.run("badgeTag({isNew:true,rec:true})"), ' · NEW · 👑');
  assert.strictEqual(t.run("badgeTag({})"), '');
});

test('Mini App references: reject invalid files, remove and submit only selected photos', async () => {
  const t=web({search:'?data='+b64(profile([...PRICED,['banana3',20,0]]))});
  t.run("applyProfile();openModel('banana3')");
  const add=files=>t.els['ref-file'].handlers.change({target:{files}});
  t.els.prompt.value='portrait';
  add([fakeFile('bad.pdf',10,'application/pdf')]);
  add([fakeFile('large.png',11*1024*1024)]);
  add(Array(5).fill(fakeFile('x.png')));
  assert.equal(t.run('genRefs.length'),0);
  const a=fakeFile('a.png'),b=fakeFile('b.png');
  add([a,b]);
  assert.equal(t.els['ref-prev'].children.length,2);
  t.els['ref-prev'].children[0].children[1].onclick();
  t.run("openModel('flux');sendGenerate()");
  assert.equal(t.posts.length,0);
  assert(t.els['gen-go'].disabled);
  t.els['ref-switch'].onclick();
  await t.run('sendGenerate()');
  assert.equal(t.posts[0].body.get('model'),'banana3');
  assert.deepEqual(t.posts[0].body.getAll('images[]'),[b]);
  assert.equal(t.run('genRefs.length'),0);
});
test('Mini App references: batch handoff preserves photos on rejection', async () => {
  const t=web({search:'?data='+b64(profile([['seedream',12,0]]))});
  t.run("applyProfile();openModel('seedream');genCount=2");
  const a=fakeFile('a.png');
  t.els.prompt.value='scene';
  t.els['ref-file'].handlers.change({target:{files:[a]}});
  await t.run('sendGenerate()');
  assert.equal(t.posts[0].url,'/api/miniapp/handoff');
  assert.deepEqual(t.posts[0].body.getAll('images[]'),[a]);
  assert.equal(t.run('genRefs.length'),1);
});

const textWeb = () => { const t = web({search: '?data=' + b64(profile([['primary', 2, 0], ['gpt4o', 5, 0]]))}); t.run("applyProfile();openModel('gpt4o')"); return t };
const pick = (t, ...files) => t.els['att-file'].handlers.change({target: {files, value: 'x'}});
test('Mini App chat attachments: limits, unsupported formats and per-item removal', () => {
  const t = textWeb();
  pick(t, fakeFile('a.png'), fakeFile('b.pdf', 10, 'application/pdf'), fakeFile('c.exe', 10, 'application/octet-stream'), fakeFile('big.docx', 6 * 1024 * 1024, ''), fakeFile('huge.png', 11 * 1024 * 1024));
  assert.deepEqual(t.run('textAtt.map(a=>a.kind+":"+a.file.name)'), ['image:a.png', 'doc:b.pdf']);
  pick(t, fakeFile('d.txt', 5, 'text/plain'), fakeFile('e.md', 5, ''), fakeFile('f.csv', 5, ''));
  assert.equal(t.run('textAtt.length'), 4);   // the fifth file is refused
  t.run('textAtt[1].file.name');
  const x = t.els['att-prev'].children[1].children.find(c => c.className === 'arm');
  x.onclick();
  assert.deepEqual(t.run('textAtt.map(a=>a.file.name)'), ['a.png', 'd.txt', 'e.md']);
});
test('Mini App chat attachments: switching to a model without vision keeps files and blocks the send with an explanation', async () => {
  const t = textWeb();
  t.els['text-prompt'].value = 'что на фото?';
  pick(t, fakeFile('a.png'), fakeFile('n.txt', 5, 'text/plain'));
  t.els['text-select'].value = 'primary'; t.els['text-select'].handlers.change();
  assert.equal(t.run('textAtt.length'), 2);
  assert.equal(t.els['att-switch'].hidden, false);
  assert.ok(/не принимает фото/.test(t.els['att-note'].textContent));
  await t.run('sendText()');
  assert.equal(t.posts.length, 0);
  assert.ok(/не принимает фото/.test(t.els['text-error'].textContent));
  assert.equal(t.els['text-prompt'].value, 'что на фото?');
  t.els['text-select'].value = 'gpt4o'; t.els['text-select'].handlers.change();   // back: nothing was lost
  assert.equal(t.els['att-switch'].hidden, true);
  assert.equal(t.run('textAtt.length'), 2);
});
test('Mini App chat attachments: draft is kept on a server error and cleared only after acceptance', async () => {
  const t = textWeb();
  t.els['text-prompt'].value = 'разбери файлы';
  const a = fakeFile('a.png'), d = fakeFile('n.txt', 5, 'text/plain');
  pick(t, a, d);
  let status = 500;   // unknown outcome: the request id must be reused by the retry
  t.ctx.fetch = async (url, opts) => { t.posts.push({url, body: opts.body}); return {ok: status === 202, status, json: async () => status === 202 ? {ok: true} : {ok: false, error: 'Недостаточно 🪙'}} };
  assert.equal(await t.run('sendText()'), false);
  assert.equal(t.run('textAtt.length'), 2);
  assert.equal(t.els['text-prompt'].value, 'разбери файлы');
  assert.equal(t.run('attLock'), false);
  t.run('webSubmitting=false');
  status = 202;
  assert.equal(await t.run('sendText()'), true);
  const body = t.posts[t.posts.length - 1].body;
  assert.equal(body.get('model'), 'gpt4o');
  assert.deepEqual(body.getAll('images[]'), [a]);
  assert.deepEqual(body.getAll('files[]'), [d]);
  assert.equal(t.posts[0].body.get('request_id'), body.get('request_id'));   // a retry of the same draft reuses its idempotency key
  assert.equal(t.run('textAtt.length'), 0);
  assert.equal(t.els['text-prompt'].value, '');
});
test('Mini App chat attachments: text without files keeps the old multipart request', async () => {
  const t = textWeb();
  t.els['text-prompt'].value = 'привет';
  assert.equal(await t.run('sendText()'), true);
  const body = t.posts[0].body;
  assert.deepEqual([body.getAll('images[]'), body.getAll('files[]')], [[], []]);
});

test('Home references: select by capacity and price, preserve an explicit compatible choice and drafts', () => {
  const t=web();
  t.run(`applyProfile();
    useStudio({studio:[
      {key:'flux',kind:'image',price:1},
      {key:'banana3',kind:'image',price:2,ref:true,maxrefs:1},
      {key:'seedream',kind:'image',price:10,ref:true,maxrefs:4,refprices:[10,11,45]},
      {key:'banana_pro',kind:'image',price:30,ref:true,maxrefs:4},
      {key:'offline',kind:'image',price:1,ref:true,maxrefs:4,unavailable:true}
    ]});profileModels({});setTool('image')`);
  t.ctx.pics=[fakeFile('a.png'),fakeFile('b.png')];
  t.els.prompt.value='portrait';
  assert(t.run('addReferences(pics)'));
  assert.equal(t.run('genCurrent().slot'),'banana_pro');
  t.run("setTool('edit');setTool('image');openModel('seedream')");
  assert.equal(t.run('photoModel(2).slot'),'seedream');
  assert.equal(t.run('editFiles.length'),0);
  assert(!t.run('addReferences([...pics,...pics])'));
  assert.equal(t.run('genRefs.length'),2);
  assert.equal(t.els.prompt.value,'portrait');
  assert.equal(t.posts.length,0);
});

test('HTTP session: no sendData bridge required, no fallback after rejected initData', async () => {
  const token='v1.test.'+'0'.repeat(32);
  const t=web({platform:'unknown',initData:'',search:'?tok='+token+'&data='+b64(profile([...PRICED,['banana_pro',22,0]]))});
  delete t.ctx.Telegram;
  t.run('applyProfile()');
  assert.equal(t.run('httpAuth().token'),token);
  t.ctx.location.hash='#tgWebAppData=bad%26proof';
  t.ctx.pics=[fakeFile('a.png')];
  t.els.prompt.value='portrait';
  t.run("addReferences(pics);setTool('image')");
  const calls=[];
  t.ctx.fetch=async (url,opts)=>{calls.push(opts.body);return {status:401,ok:false,json:async()=>({})}};
  await t.run('sendGenerate()');
  assert.equal(calls[0].get('initData'),'bad&proof');
  assert.equal(calls[0].get('token'),null);
  assert.equal(t.run('webReady()'),false);
  await t.run('sendGenerate()');
  assert.equal(calls.length,1);
  assert.equal(t.run('genRefs.length'),1);
  assert.equal(t.els.prompt.value,'portrait');
  assert.equal(web({initData:'',search:'?tok=invalid'}).run('webReady()'),false);
});

test('Helper sends text only, keeps photos and refuses an empty prompt', async () => {
  const t=web({platform:'unknown',search:'?data='+b64(profile([...PRICED,['banana_pro',22,0]]))});
  t.ctx.pics=[fakeFile('a.png')];
  t.run("applyProfile();addReferences(pics);setTool('image');sendEnhance()");
  assert.equal(t.posts.length,0);
  t.els.prompt.value='portrait';
  t.ctx.fetch=async (url,{body})=>{
    t.posts.push({url,body});
    return {status:200,ok:true,json:async()=>({ok:true,prompt:'Improved',credits:10})};
  };
  await t.run('Promise.all([sendEnhance(),sendEnhance()])');
  assert.equal(t.posts.length,1);
  assert.equal(t.posts[0].body.get('delivery'),'inline');
  assert.equal(t.els['assist-result'].hidden,false);
  assert.equal(t.els['assist-output'].value,'Improved');
  assert.equal(t.els.prompt.value,'portrait');
  t.els['assist-apply'].handlers.click();
  assert.equal(t.els.prompt.value,'Improved');
  assert.equal(t.sent.length,0);
  assert.equal(t.closed.length,0);
  assert.equal(t.posts[0].body.get('action'),'enhance_prompt');
  assert.equal(t.posts[0].body.get('target_model'),'banana_pro');
  assert.equal(t.posts[0].body.getAll('images[]').length,0);
  assert.equal(t.run('genRefs.length'),1);
});

test('Nano Banana Pro: apply improved prompt, then explicitly submit both original references', async () => {
  const t=web();
  t.ctx.document.dispatchEvent=()=>{};
  t.ctx.pics=[fakeFile('portrait.png'),fakeFile('style.png')];
  t.run(`applyProfile();useStudio({studio:[
    {key:'primary',kind:'text',name:'DeepSeek',price:10},
    {key:'flux',kind:'image',name:'Lite',price:73},
    {key:'banana_pro',kind:'image',name:'Nano Banana Pro',price:223,ref:true,maxrefs:4}
  ]});profileModels({});openModel('banana_pro');addReferences(pics);genRatio='3:4';genCount=2;renderGen()`);
  t.els.prompt.value='portrait';
  t.ctx.fetch=async (url,{body})=>{
    t.posts.push(body);
    return {status:200,ok:true,json:async()=>({ok:true,prompt:'Improved',credits:10})};
  };
  await t.run('sendEnhance()');
  assert.equal(t.posts[0].get('delivery'),'inline');
  assert.equal(t.posts[0].getAll('images[]').length,0);
  await t.run('sendGenerate()');
  t.els['assist-apply'].handlers.click();
  assert.equal(t.posts.length,1);
  assert.equal(t.run('genRefs.length'),2);
  assert.equal(t.sent.length+t.closed.length,0);
  await t.run('sendGenerate()');
  assert.equal(t.posts.length,2);
  const body=t.posts[1];
  assert.deepEqual(['action','model','prompt','ratio','count'].map(k=>body.get(k)),
    ['generate','banana_pro','Improved','3:4','2']);
  assert.deepStrictEqual(body.getAll('images[]'),t.ctx.pics);
});

test('Style toggle removes old duplicates, preserves prose and respects prompt limit', () => {
  const t=web();
  t.els.prompt.value='Аниме в кино, Аниме, аниме';
  t.run("toggleStyle('Аниме')");
  assert.equal(t.els.prompt.value,'Аниме в кино');
  t.els.prompt.value='x'.repeat(999);
  t.run("toggleStyle('Аниме')");
  assert.equal(t.els.prompt.value,'x'.repeat(999));
  assert.equal(t.els['style-error'].hidden,false);
});

test('Interrupted inline assistant reuses its id and only polls after acceptance', async () => {
  const t=web();
  t.run("applyProfile();openModel('flux')");
  t.els.prompt.value='portrait';
  t.ctx.setTimeout=fn=>fn();
  t.ctx.fetch=async (url,{body})=>{
    t.posts.push(body);
    if(t.posts.length===1)return {ok:true,status:202,json:async()=>({ok:true,pending:true})};
    if(t.posts.length===2)throw Error('offline');
    return {ok:true,status:200,json:async()=>({ok:true,prompt:'Improved',credits:10})};
  };
  await t.run('sendEnhance()');
  await t.run('sendEnhance()');
  assert.deepEqual(t.posts.map(b=>b.get('delivery')),['inline','status','status']);
  assert.equal(new Set(t.posts.map(b=>b.get('request_id'))).size,1);
  t.els['assist-dismiss'].handlers.click();
  assert.equal(t.els.prompt.value,'portrait');
  assert.equal(t.sent.length,0);
});

test('Music limits follow model and lyrics without truncating drafts', () => {
  const t = load();
  const style = t.els['music-prompt'], words = t.els['music-lyrics'];
  style.value = 'a'.repeat(501);
  words.value = '';
  assert.ok(t.run("musicKey='suno';musicLimits()"));
  words.value = 'lyrics';
  assert.equal(t.run('musicLimits()'), '');
  assert.ok(t.run("musicKey='ace_step';musicLimits()"));
  words.value = 'b'.repeat(601);
  assert.ok(t.run("musicKey='minimax_music';musicLimits()"));
  assert.equal(words.value.length, 601);
  words.value = 'b'.repeat(600);
  style.value = 'a'.repeat(3000);
  assert.equal(t.run('musicLimits()'), '');
});
test('Long ideas use studio HTTP limit only with full catalog', () => {
  const t = load();
  t.run('renderGen()');
  assert.equal(t.els.prompt.maxLength, 1000);
  t.run('studioItems = new Map();renderGen()');
  assert.equal(t.els.prompt.maxLength, 4000);
});

test('Photo and video isolate prompt, style, assistant and errors', async () => {
  const t=web();
  t.run("applyProfile();openModel('flux');$('prompt').value='Photo';toggleStyle('Аниме')");
  t.ctx.fetch=async()=>({ok:true,status:200,json:async()=>({ok:true,prompt:'Improved',credits:1})});
  const pending=t.run('sendEnhance()');
  t.run("$('prompt-error').hidden=false;setTool('chat');openModel('veo')");
  await pending;
  assert.equal(t.els.prompt.value,'');
  assert.ok(t.els['prompt-error'].hidden && t.els['assist-result'].hidden);
  t.run("$('prompt').value='Video';openModel('flux')");
  assert.equal(t.els.prompt.value,'Photo, Аниме');
  assert.equal(t.els['assist-output'].value,'Improved');
  t.run("setTool('video')");
  assert.equal(t.els.prompt.value,'Video');
  assert.ok(t.els['assist-result'].hidden);
});

test('Unavailable model cannot redirect or appear in cheap and bonus results', () => {
  const t=web();
  t.run("applyProfile();openModel('flux');Object.assign(models.find(m=>m.slot==='haiku'),{unavail:true,bonusOk:true});openModel('haiku')");
  assert.equal(t.run('tool'),'image');
  for(const mode of ["sortKey='cheap'","sortKey='rec';bonusOnly=true"]){
    t.run(mode+";renderFilter()");
    assert.ok(!t.els['model-list'].children.some(b=>b.dataset.model==='haiku'));
  }
});

test('Suno submit follows style limits immediately', () => {
  const t=load();
  t.run("musicKey='suno';$('music-prompt').value='a'.repeat(501);musicLimits()");
  assert.ok(t.els['music-go'].disabled);
  t.run("$('music-lyrics').value='words';musicLimits()");
  assert.ok(!t.els['music-go'].disabled);
});

test('Selected model stays unavailable through redraw without losing text',()=>{
  const t=web();
  t.run("applyProfile();openModel('flux');$('prompt').value='keep';models=models.filter(m=>m.slot!=='flux');refreshCatalog()");
  assert.equal(t.run('genCurrent()'),null);
  assert.equal(t.els.prompt.value,'keep');
  assert.ok(t.els['gen-go'].disabled);
});

test('Accepted generation remains locked through profile redraw',async()=>{
  const t=web();
  t.run("applyProfile();openModel('flux');$('prompt').value='keep'");
  await t.run("sendGenerate()");
  t.run("applyProfile();renderGen()");
  assert.ok(t.els['gen-go'].disabled);
  await t.run("sendGenerate()");
  assert.equal(t.posts.length,1);
});

test('Reference warning survives switching tools',()=>{
  const t=web({search:'?data='+b64(profile([...PRICED,['banana3',20,0]]))});
  t.run("applyProfile();openModel('flux');addReferences([{name:'a',type:'image/png',size:10}]);setTool('image')");
  assert.equal(t.els.toast.hidden,false);
});

function pricedStudio(){
  const t=web();t.ctx.document.dispatchEvent=()=>{};
  t.ctx.pd={...profile(PRICED),studio:[
    {key:'flux',kind:'image',price:8,name:'A'},
    {key:'banana3',kind:'image',price:8,name:'B',ref:true,maxrefs:2,refprices:[8,10,20]},
    {key:'edit_speed',kind:'edit',price:8,name:'Speed'},
    {key:'edit_quality',kind:'edit',price:85,name:'Quality'},
    {key:'veo',kind:'video',name:'Video',price:35,group:'qa'},
    {key:'primary',kind:'text',name:'Text',price:1},
    {key:'haiku',kind:'text',name:'Alt',price:2}
  ],segments:[{key:'qa10',group:'qa',price:17}]};
  t.ctx.files=[fakeFile('img.png')];
  t.refresh=()=>t.run("useStudio(pd);applyProfile(pd)");
  t.refresh();return t
}
test('Editor never substitutes a tier and retains the attachment',async()=>{
  const t=pricedStudio();
  t.run("openModel('edit_speed');addFiles(files);$('edit-prompt').value='keep';pd.studio[2].unavailable=true");
  t.refresh();await t.run('sendEdit()');
  assert.equal(t.posts.length,0);assert.ok(t.els['edit-go'].disabled);
  assert.equal(t.run('editFiles.length'),1);assert.equal(t.els['edit-prompt'].value,'keep');
  await t.run("openModel('edit_quality');sendEdit()");
  assert.equal(t.posts[0].body.get('max_credits'),'85')
});
test('Reference price includes count and requires a second click on increase',async()=>{
  const t=pricedStudio();
  t.run("openModel('banana3');$('prompt').value='keep';addReferences(files);genCount=2;renderGen();pd.studio[1].refprices=[8,90,120]");
  t.refresh();await t.run('sendGenerate()');
  assert.equal(t.posts.length,0);assert.equal(t.run('genRefs.length'),1);
  await t.run('sendGenerate()');
  assert.equal(t.posts[0].body.get('max_credits'),'180')
});
test('Implicit photo and chat choices stay pinned while typing',async()=>{
  const t=pricedStudio();
  t.run("setTool('image');$('prompt').value='photo';setTool('chat');$('text-prompt').value='chat';pd.studio[0].unavailable=pd.studio[5].unavailable=true");
  t.refresh();assert.equal(t.run('textCurrent()'),null);
  assert.equal(t.run("setTool('image');genCurrent()"),null);
  await t.run('sendGenerate()');assert.equal(t.posts.length,0)
});
test('Long video follows segment quote and duration',async()=>{
  const t=pricedStudio();
  t.run("openModel('veo');genDur=30;$('prompt').value='clip';renderGen();pd.segments=[{key:'qa10',group:'qa',price:25}]");
  t.refresh();await t.run('sendGenerate()');assert.equal(t.posts.length,0);
  await t.run('sendGenerate()');assert.equal(t.posts[0].body.get('max_credits'),'75')
});
(async () => {
  for (const [name, fn] of queue) { await fn(); n++; console.log('ok -', name) }
  console.log(n + ' JS tests passed');
})().catch(e => { console.error(e); process.exit(1) });
