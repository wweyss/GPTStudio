// Standalone browser tests. No production network, no real Telegram or paid calls.
const {test, expect} = require('@playwright/test');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.resolve(__dirname, '../../index.html'), 'utf8');
const ORIGIN = 'https://miniapp.qa.invalid';
const catalog = [['primary',1,0],['sonnet56',9,0],['flux',5,0],['veo',400,0],['edit_speed',18,0],['edit_quality',44,0]];
const profile = {v:2,id:7,name:'QA',username:'qa',paid_credits:1000,bonus_credits:5,balance:1005,pk:[['p1',100,50]],c:catalog};

async function boot(page, options={}) {
  const events={requests:[],pageErrors:[],blocked:[]};
  page.on('pageerror', e=>events.pageErrors.push(e.message));
  await page.addInitScript(({platform,auth})=>{
    window.__qa={sent:[],opened:[],closed:0};
    window.Telegram={WebApp:{
      platform,initData:auth,initDataUnsafe:{user:{id:7,first_name:'QA'}},
      ready(){},expand(){},isVersionAtLeast(){return false},
      sendData(s){window.__qa.sent.push(JSON.parse(s))},
      openLink(u){window.__qa.opened.push(u)},close(){window.__qa.closed++}
    }};
  },{platform:options.platform||'tdesktop',auth:options.guest?'':'fake-init-data'});
  // Intercept ALL requests. Never send test traffic to actual services.
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin!==ORIGIN){
      if(u.hostname==='telegram.org' && req.resourceType()==='script')
        return route.fulfill({contentType:'application/javascript',body:'// Telegram SDK replaced by QA mock'});
      events.blocked.push(u.origin);
      return route.abort();
    }
    if(u.pathname==='/miniapp')return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(u.pathname==='/api/miniapp/catalog')return route.fulfill({json:{ok:true,c:catalog}});
    if(u.pathname==='/api/miniapp/profile')return route.fulfill(options.guest?{status:401,json:{ok:false,error:'Not authenticated'}}:{json:{ok:true,profile}});
    if(u.pathname==='/api/miniapp/generate'){
      events.requests.push({body:req.postData()||'',method:req.method()});
      if(options.failFirst && events.requests.length===1)return route.abort('failed');
      if(options.denied)return route.fulfill({status:402,json:{ok:false,error:'Недостаточно монеток'}});
      return route.fulfill({status:202,json:{ok:true}});
    }
    return route.fulfill({status:404,body:''});
  });
  await page.goto(ORIGIN+'/miniapp');
  await expect(page.locator('#no-profile')).toBeHidden();
  if(!options.guest)await expect(page.locator('#big-balance')).toContainText('1005');
  return events;
}
const nav = (page,view)=>page.locator('.bottom [data-view="'+view+'"]').click();
const tab = (page,tool)=>page.locator('#studio-tabs [data-tool="'+tool+'"]').click();
const field = (body,key)=>new RegExp('name="'+key+'"\\r?\\n\\r?\\n([^\\r\\n]*)').exec(body)?.[1];
async function imageRequest(page,prompt='QA cat'){
  await nav(page,'studio');await tab(page,'image');
  await page.locator('#prompt').fill(prompt);
  await page.locator('#gen-go').click();
}
test('navigation, catalog search, draft, profile and topup',async({page})=>{
  const events=await boot(page);
  await nav(page,'models');
  await page.locator('#model-search').fill('Claude');
  await expect(page.locator('#model-list .model')).toHaveCount(1);
  await page.locator('#model-list .model').click();
  await expect(page.locator('#studio-chat')).toBeVisible();
  await tab(page,'image');
  await page.locator('#prompt').fill('QA draft');
  await page.locator('#save-draft').click();
  await expect(page.locator('#draft-list')).toContainText('QA draft');
  await page.locator('#draft-list [data-draft="0"]').click();
  await expect(page.locator('#prompt')).toHaveValue('QA draft');
  await nav(page,'profile');
  await expect(page.locator('#big-balance')).toContainText('1005');
  await page.locator('#view-profile [data-view="topup"]').click();
  await expect(page.locator('#package-list [data-package="p1"]')).toBeVisible();
  await page.locator('#package-list [data-package="p1"]').click();
  await expect(page.locator('#pay-package')).toBeEnabled();
  expect(events.requests).toHaveLength(0);
  expect(events.pageErrors).toEqual([]);
});
test('photo upload limits and valid edit submission',async({page})=>{
  const events=await boot(page);
  await nav(page,'studio');await tab(page,'edit');
  await page.locator('#edit-go').click();
  await expect(page.locator('#edit-error')).toBeVisible();
  const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0uUAAAAASUVORK5CYII=','base64');
  await page.locator('#edit-files').setInputFiles(['a','b','c'].map(n=>({name:n+'.png',mimeType:'image/png',buffer:png})));
  await expect(page.locator('#edit-previews .thumb')).toHaveCount(2);
  await page.locator('#edit-go').click();
  await expect.poll(()=>events.requests.length).toBe(1);
  expect(field(events.requests[0].body,'action')).toBe('photo_edit');
  expect(events.pageErrors).toEqual([]);
});
test('insufficient funds displays backend error, no silent success',async({page})=>{
  const events=await boot(page,{denied:true});
  await imageRequest(page);
  await expect(page.locator('#toast')).toContainText('Недостаточно монеток');
  await expect(page.locator('#gen-go')).toBeEnabled();
  expect(events.requests).toHaveLength(1);
});
test('guest cannot submit a paid request',async({page})=>{
  const events=await boot(page,{guest:true,platform:'unknown'});
  await imageRequest(page);
  await expect(page.locator('#toast')).toBeVisible();
  expect(events.requests).toHaveLength(0);
  expect(await page.evaluate(()=>window.__qa.sent.length)).toBe(0);
});
test('QA-03 retry keeps the original ID after uncertain outcome',async({page})=>{
  const events=await boot(page,{failFirst:true});
  await imageRequest(page);
  await expect(page.locator('#toast')).toContainText('Нет связи');
  await expect(page.locator('#gen-go')).toBeEnabled();
  await page.locator('#gen-go').click();
  await expect.poll(()=>events.requests.length).toBe(2);
  expect(field(events.requests[0].body,'request_id')).toBeTruthy();
  expect(field(events.requests[1].body,'request_id')).toBe(field(events.requests[0].body,'request_id'));
});
for(const size of [{width:320,height:568},{width:390,height:844},{width:768,height:1024},{width:1280,height:800}]){
  test('layout '+size.width+'x'+size.height,async({page})=>{
    await page.setViewportSize(size);
    const events=await boot(page);
    for(const view of ['home','models','studio','history','profile']){
      await nav(page,view);
      await expect(page.locator('#view-'+view)).toBeVisible();
      const overflow=await page.evaluate(()=>({width:innerWidth,scrollWidth:document.documentElement.scrollWidth,offenders:[...document.querySelectorAll('body *')].filter(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.right>innerWidth+1&&getComputedStyle(e).position!=='fixed'}).slice(0,12).map(e=>({tag:e.tagName,id:e.id,cls:typeof e.className==='string'?e.className:'',right:Math.round(e.getBoundingClientRect().right)}))}));
      expect(overflow.scrollWidth,view+' '+JSON.stringify(overflow)).toBeLessThanOrEqual(overflow.width+1);
    }
    await nav(page,'studio');await tab(page,'image');
    await expect(page.locator('#gen-go')).toBeVisible();
    await expect(page.locator('#gen-go')).toBeInViewport();
    expect(events.pageErrors).toEqual([]);
  });
}


// Actual browser studio restoration, with all traffic confined to the virtual QA origin.
const appHtml=fs.readFileSync(path.resolve(__dirname,'../../app.html'),'utf8');
const musicJs=fs.readFileSync(path.resolve(__dirname,'../../docs/gs-music.js'),'utf8');
const locatorId='abcdefghijklmnopqrstuv';
const webCatalog=[
  {key:'flux',kind:'image',name:'Nano Banana Lite',price:5,ref:true},
  {key:'wan',kind:'video',name:'HappyWan',price:100,group:'wan',seconds:5},
  {key:'wan_10',kind:'video',name:'HappyWan',price:200,group:'wan',seconds:10}
];
async function studioBoot(page,kind,draft,{denied=false,history=null}={}){
  const events={reads:[],paid:[],errors:[],hidden:[]};
  page.on('pageerror',e=>events.errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin!==ORIGIN)return route.abort();
    if(u.pathname==='/studio')return route.fulfill({contentType:'text/html; charset=utf-8',body:appHtml});
    if(u.pathname==='/gs-music.js')return route.fulfill({contentType:'application/javascript',body:musicJs});
    if(u.pathname==='/api/auth/me')return route.fulfill({json:{ok:true,user:{name:'QA',paid:1000,bonus:5,providers:['telegram']},csrf:'qa-csrf'}});
    if(u.pathname==='/api/auth/methods')return route.fulfill({json:{ok:true,methods:{telegram:true}}});
    if(u.pathname==='/api/miniapp/catalog')return route.fulfill({json:{ok:true,items:webCatalog,edit_presets:[]}});
    if(history && u.pathname==='/api/miniapp/history')return route.fulfill({json:{ok:true,items:history}});
    if(history && u.pathname.endsWith('/hide')){
      events.hidden.push(u.pathname);
      return route.fulfill({json:{ok:true}});
    }
    if(u.pathname==='/api/miniapp/handoff/read'){
      events.reads.push({body:req.postDataJSON(),csrf:req.headers()['x-csrf-token']});
      return route.fulfill(denied?{status:404,json:{ok:false,error:'Черновик истёк или принадлежит другому аккаунту.'}}:{json:{ok:true,draft}});
    }
    if(u.pathname==='/api/miniapp/generate'){
      events.paid.push(req.postData());
      return route.fulfill({status:500,json:{ok:false,error:'Unexpected paid operation in QA'}});
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[]}});
    return route.fulfill({status:404,body:''});
  });
  if(history){await page.goto(ORIGIN+'/studio#library');return events;}
  await page.goto(ORIGIN+'/studio#'+kind+'?handoff='+locatorId);
  await expect.poll(()=>events.reads.length).toBe(1);
  return events;
}
test('QA-05 browser: image draft restores model, prompt and count without auto charge',async({page})=>{
  const events=await studioBoot(page,'images',{mode:'image',model:'flux',prompt:'private QA image',count:4,duration:0});
  await expect(page.locator('#st-prompt')).toHaveValue('private QA image');
  await expect(page.locator('#st-note')).toContainText('Черновик перенесён');
  expect(await page.evaluate(()=>({model:state.drafts.images.model,count:state.drafts.images.count}))).toEqual({model:'flux',count:4});
  expect(events.reads[0]).toEqual({body:{id:locatorId},csrf:'qa-csrf'});
  expect(page.url()).toBe(ORIGIN+'/studio#images');
  expect(events.paid).toEqual([]);
  expect(events.errors).toEqual([]);
});
test('QA-05 browser: video draft restores the 10s slot, full duration and starting frame',async({page})=>{
  const frame={mime:'image/png',data:'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0uUAAAAASUVORK5CYII='};
  const events=await studioBoot(page,'video',{mode:'video',model:'wan',prompt:'private QA video',count:1,duration:30,frame});
  await expect(page.locator('#st-prompt')).toHaveValue('private QA video');
  await expect(page.locator('#st-note')).toContainText('Черновик перенесён');
  expect(await page.evaluate(()=>({model:state.drafts.video.model,long:state.drafts.video.long,files:state.drafts.video.files.map(f=>f.type)}))).toEqual({model:'wan_10',long:30,files:['image/png']});
  expect(events.paid).toEqual([]);
  expect(events.errors).toEqual([]);
});
test('QA-05 browser: wrong account or expired draft is visible and never auto-submits',async({page})=>{
  const events=await studioBoot(page,'images',null,{denied:true});
  await expect(page.locator('#st-note')).toContainText('принадлежит другому аккаунту');
  await expect(page.locator('#st-prompt')).toHaveValue('');
  expect(page.url()).toContain('handoff='+locatorId);
  expect(events.paid).toEqual([]);
  expect(events.errors).toEqual([]);
});

test('Library selects whole batches, shows state and hides only selected jobs',async({page})=>{
  await page.setViewportSize({width:1280,height:800});
  await page.addInitScript(()=>localStorage.setItem('gptstudio_onboarding_done','1'));
  const history=[2,1,4].map((n,i)=>({id:i+1,action:'image',status:'succeeded',model:'flux',
    prompt:'QA '+i,files:Array.from({length:n},()=>({mime:'image/png'}))}));
  const events=await studioBoot(page,'library',null,{history});
  const cards=page.locator('.lgrid .lcell');
  await expect(cards).toHaveCount(3);
  await cards.first().locator('.bcell').first().click({modifiers:['Control']});
  await expect(cards.first()).toHaveAttribute('aria-pressed','true');
  await expect(cards.first()).toHaveAttribute('data-pick-label','✓ 2 фото');
  await cards.last().click({modifiers:['Shift']});
  await expect(page.locator('.lgrid .lsel')).toHaveCount(3);
  expect(await page.evaluate(()=>String(getSelection()))).toBe('');
  await cards.nth(1).press('Space');
  await expect(cards.nth(1)).toHaveAttribute('aria-pressed','false');
  await cards.last().click();
  await expect(cards.last()).toHaveAttribute('aria-pressed','false');
  await cards.last().click();
  await expect(page.locator('.lselbar')).toContainText('Выбрано: 2');
  await page.locator('.lselbar').getByText('Удалить',{exact:true}).click();
  await expect(cards).toHaveCount(1);
  expect(events.hidden.sort()).toEqual(['/api/history/1/hide','/api/history/3/hide']);
  expect(events.errors).toEqual([]);
});

test('Desktop composer pill sizes and expanded FAQ stay consistent',async({page})=>{
  await page.setViewportSize({width:1440,height:900});
  await page.addInitScript(()=>localStorage.setItem('gptstudio_onboarding_done','1'));
  await studioBoot(page,'images',{mode:'image',model:'flux',prompt:'QA',count:1,duration:0});
  const controls=page.locator('.ucomp-bar :is(.ushow-tg,.upills>.pp2>.ibtn,.enhtog,.uright>.mpick>.mpbtn):visible');
  await expect.poll(()=>controls.count()).toBeGreaterThan(1);
  expect(await controls.evaluateAll(xs=>xs.map(x=>getComputedStyle(x).height).every(h=>h==='36px'))).toBe(true);
  await page.evaluate(()=>location.hash='trends');
  await page.waitForSelector('body[data-active-view=trends]');
  await page.locator('#side').hover();
  const faq=page.locator('#side a[data-k=faq] .lb');
  await expect(faq).toBeVisible();
  expect(await faq.evaluate(n=>Number(getComputedStyle(n.closest('aside')).zIndex)>Number(getComputedStyle(document.body,'::after').zIndex))).toBe(true);
  expect(await faq.evaluate(n=>getComputedStyle(n).userSelect)).toBe('none');
});

for(const [width,height,large] of [[320,640],[320,640,true],[375,667],[393,852]]){
  test('focused photo prompt remains above the CTA at '+width+(large?' large text':''),async({page})=>{
    await page.setViewportSize({width,height});
    const events=await boot(page,{platform:'ios'});
    await nav(page,'studio');await tab(page,'image');
    const prompt=page.locator('#prompt');
    if(large)await page.addStyleTag({content:'#view-studio textarea{line-height:2!important}'});
    const draft='Длинное описание фотографии '.repeat(18);
    await prompt.fill(draft);
    await page.setViewportSize({width,height:height-310});
    await expect.poll(()=>prompt.evaluate(el=>{
      const r=el.getBoundingClientRect(),cta=document.querySelector('#gen-go').getBoundingClientRect();
      return el===document.activeElement && r.top>=0 && r.bottom<=Math.min(cta.top,innerHeight);
    })).toBe(true);
    await expect(prompt).toHaveValue(draft);
    expect(events.requests).toHaveLength(0);
    expect(events.pageErrors).toEqual([]);
  });
}
