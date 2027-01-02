(function(){
'use strict';
if(window.__gsx)return;window.__gsx=1;
const __st=document.createElement('style');__st.textContent='.admprov{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.admprov .tag{opacity:.6}.admprov .tag.on{opacity:1;color:var(--copper2)}.admchain{display:block;margin:2px 0;font-size:13px}.admper{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:flex-start}.admper input[type=date]{width:145px;min-width:0;padding:6px 8px}\n.admfin{display:grid;grid-template-columns:320px 1fr;gap:12px;align-items:start}.admfsum,.admfmain{display:flex;flex-direction:column;gap:10px;min-width:0}.admfin .admrow{padding:6px 10px}.admfin .admch,.admfin .admrk{padding-top:8px;padding-bottom:8px}@media(max-width:900px){.admfin{grid-template-columns:1fr}}\n.admbody{font-size:14px}.admbody .muted,.admbody small{font-size:13px}.admbody{display:flex;flex-direction:column;gap:14px;margin-top:6px}.admlist{display:flex;flex-direction:column;gap:8px}.admrow{display:flex;align-items:center;gap:12px;padding:8px;border:1px solid var(--line);border-radius:14px;background:var(--panel);flex-wrap:wrap}.admrow.off{opacity:.55}\n.admth{position:relative;width:64px;height:80px;flex:none;border-radius:10px;overflow:hidden;background:#17171c}.admth img,.admth video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}.admchip{position:absolute;left:3px;bottom:3px;padding:1px 6px;border-radius:999px;font-size:9.5px;background:rgba(0,0,0,.6);color:#fff}\n.admsupportimg{display:block;max-width:100%;max-height:420px;object-fit:contain;border-radius:10px;margin:6px auto}.admtx{flex:1 1 200px;min-width:0}.admtx .admp{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}.admact{display:flex;gap:6px;flex-wrap:wrap}.admwarn{color:var(--copper2);font-size:12.5px;margin-top:2px}\n.admtools{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}.admtools .vseg{margin:0}\n.admform{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}.admform h3,.admform .pact,.admform .wide{grid-column:1/-1;margin:0}.admf{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted);min-width:0}.admf textarea,.admf input[type=text],.admf input[type=number],.admf select{width:100%}.admf textarea{resize:vertical}\n.admsw{display:flex;gap:6px 18px;flex-wrap:wrap;margin-top:6px}.chk2{display:inline-flex;align-items:center;justify-content:flex-start;gap:8px;font-size:13px;color:var(--text);cursor:pointer;width:auto}.chk2 input{width:auto;flex:none;margin:0;accent-color:var(--copper)}\n.fzone{position:relative;display:flex;align-items:center;gap:10px;min-height:46px;padding:10px 14px;border-radius:14px;border:1px dashed rgba(255,255,255,.22);background:rgba(255,255,255,.04);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);color:var(--muted);cursor:pointer;transition:border-color .2s,background .2s;overflow:hidden}\n.fzone:hover,.fzone.drag{border-color:var(--copper);background:rgba(255,146,63,.08)}.fzone.has{border-style:solid;color:var(--text)}.fzin{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer;font-size:0}.fzi{font-size:16px;opacity:.8}.fzt{font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}\n.admimp{display:flex;flex-direction:column;gap:10px}.admimp h3{margin:0}.admimp p{margin:0}.admrep{display:flex;flex-direction:column;gap:4px;max-height:340px;overflow-y:auto}\n.admsum{font-weight:600;font-size:13.5px;padding:6px 2px}.admsum.ok{color:#8fe3a4}.admln{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 10px;padding:6px 10px;border-radius:10px;background:rgba(255,255,255,.04);font-size:13px}.admln small{grid-column:1/-1;color:var(--muted)}.admln span{color:var(--muted)}\n.admln.create span,.admln.update span,.admln.adopt span{color:#8fe3a4}.admln.error,.admln.conflict{background:rgba(255,90,60,.1)}.admln.error span,.admln.conflict span{color:#ff9d8d}\n.admrep{align-items:flex-start;gap:14px}.admerr{margin:6px 0;padding:8px 10px;border-radius:10px;background:rgba(255,255,255,.06);font:12.5px/1.45 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-word}\n.admch{position:relative;padding:12px;display:flex;flex-direction:column;gap:8px;min-width:0}.admch h3{margin:0;font-size:14px}.admch svg{display:block;width:100%;height:auto;overflow:visible}.admch text{fill:var(--muted);font-size:11px;font-family:inherit}.admch .gl{stroke:var(--line);stroke-width:1}.admch .bar{cursor:pointer}.admch .bar:hover{opacity:.8}\n.admlg{display:flex;gap:6px 14px;flex-wrap:wrap;font-size:12.5px;color:var(--muted)}.admlg i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}\n.admtip{position:fixed;z-index:9999;pointer-events:none;padding:6px 10px;border-radius:10px;background:var(--panel);border:1px solid var(--line);color:var(--text);font-size:12.5px;box-shadow:0 6px 20px rgba(0,0,0,.4);max-width:240px;white-space:pre-line}\n.admrk{display:grid;grid-template-columns:minmax(80px,170px) minmax(0,1fr);gap:4px 10px;align-items:center;font-size:12.5px}.admrk .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.admrk .tr{height:16px;border-radius:6px;background:rgba(127,127,127,.12);position:relative}.admrk .tr b{display:block;height:100%;border-radius:6px;min-width:2px}.admrk .vl{grid-column:1/-1;color:var(--muted);margin:-2px 0 4px}\n.admtt{display:block;overflow-x:auto;max-width:100%}.admtt table{border-collapse:collapse;width:100%;min-width:520px;font-size:13px}.admtt th,.admtt td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}.admtt th:first-child,.admtt td:first-child{text-align:left}.admtt th{color:var(--muted);font-weight:500}\n.admaudit{display:flex;flex-direction:column;gap:12px;min-width:0}.admaudit h3{margin:0}.admaudit .admtools{justify-content:flex-start}.admaudit .vseg{flex-wrap:wrap}.admaudit .btn,.admaudit .vseg-b{min-height:36px}.admaudit-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr));gap:12px}.admaudit-kpi{padding:10px 0;border-bottom:1px solid var(--line);min-width:0}.admaudit-kpi b{display:block;font-size:19px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.admaudit-kpi small{display:block}.admaudit .admtt{min-width:0}.admaudit .admtt th,.admaudit .admtt td{font-size:14px}.admaudit .admtt td:nth-child(2){max-width:230px;white-space:normal;overflow-wrap:anywhere;text-align:left}.admaudit .admtt td:nth-child(3){text-align:left}.admaudit-loss td{color:var(--error,#ff8a80)}.admaudit-low td{color:var(--warn,#ff9f3c)}.admaudit-unknown td{color:var(--muted)}.admaudit .tag{display:inline-block;margin:2px}.admaudit .tag.loss{color:var(--error,#ff8a80)}.admaudit .tag.low_margin,.admaudit .tag.missing_cost,.admaudit .tag.settlement_mismatch{color:var(--warn,#ff9f3c)}.admaudit-time{white-space:normal}.admaudit .admact{align-items:center}@media(max-width:520px){.admaudit .admtools{align-items:stretch}.admaudit .vseg{width:100%}.admaudit .admaudit-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}.mktlinks{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:12px}.mktlink{display:flex;flex-direction:column;gap:4px;min-width:0;font-size:13px}.mktrow{display:flex;gap:6px;align-items:center;min-width:0}.mktrow input{flex:1 1 auto;min-width:0;text-overflow:ellipsis}.mktrow .btn{flex:none;white-space:nowrap}.mktplace>.btn{align-self:flex-start}.mktkpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(150px,100%),1fr));gap:8px}.mktkpis .card{padding:10px 12px;min-width:0}.mktkpis b{font-size:19px;font-variant-numeric:tabular-nums}.mkttbl th .btn{border:0;background:none;padding:0;min-height:0;font-size:13px;font-weight:500;color:var(--muted);white-space:nowrap;border-radius:0}.mkttbl th .btn:hover{color:var(--text)}';document.head.append(__st);
// ---- «🛡 Админка»: the section is only built for administrators; the server re-checks every request
async function adminCall(path,method,body){const h={};if(typeof body==='string')h['Content-Type']='application/json';if(state.csrf)h['X-CSRF-Token']=state.csrf;let r;try{r=await fetch(path,{method,credentials:'same-origin',headers:h,body})}catch(e){return{ok:false,error:'Нет связи с сервисом.'}}
 let d={};try{d=await r.json()}catch(e){}return{status:r.status,...d}}
const ADM_LABELS={},ADM_GROUPS=[['content','Контент',['catalog','subs','pubs','themes']],['support','Поддержка',['asks','desk','reports']],['ops','Операции',['review','bal','limits']],['money','Деньги и цены',['prices','competitors','fin','pedit']],['mkt','Маркетинг',['marketing','refusals']]];
function adminView(v){
 const SO=!!(state.user&&state.user.support_only);
 const blocks=[['catalog','Каталог идей и Hero',adminCatalog],['subs','Заявки пользователей',adminSubmissions],['pubs','Пользовательские публикации',adminPubs],['asks','Поддержка',adminAsks],['desk','Рабочее место поддержки',adminDesk],['review','Задачи на проверке (needs_review)',adminReview],['reports','⚑ Жалобы на ошибки',adminReports],['limits','Лимиты и бюджет',adminLimits],['fin','Расходы и маржа',adminFinance],['bal','Балансы провайдеров',adminBalances],['refusals','Отказы по деньгам',adminFundsRefusals],['prices','Себестоимость и провайдеры',adminPricing],['competitors','Цены: рекомендации и применение',adminCompetitors],['pedit','Фоторедактор: модели',adminPhotoEdit],['themes','Статистика тем оформления',adminThemes]];
 if(!SO&&window.GPTStudioMarketing)blocks.push(['marketing','Маркетинг',box=>window.GPTStudioMarketing.mount(box,{adminCall})]);
 const byId={};blocks.forEach(b=>{if(!SO||b[0]==='desk')byId[b[0]]=b});
 const groups=ADM_GROUPS.map(([g,t,ids])=>[g,t,ids.filter(i=>byId[i])]).filter(g=>g[2].length);
 const gtabs=el('div',{className:'vseg',role:'tablist','aria-label':'Разделы админки'}),tabs=el('div',{className:'vseg admsub',role:'tablist','aria-label':'Блоки админки'}),body=el('div',{className:'admbody'});
 const open=id=>{tabs.querySelectorAll('.vseg-b').forEach(x=>x.classList.toggle('on',x.dataset.id===id));body.textContent='';byId[id][2](body)};
 const showGroup=(g,id)=>{gtabs.querySelectorAll('.vseg-b').forEach(x=>x.classList.toggle('on',x.dataset.id===g[0]));tabs.textContent='';tabs.hidden=g[2].length<2;
  g[2].forEach(i=>{const b=el('button',{type:'button',role:'tab',className:'vseg-b',textContent:ADM_LABELS[i]||byId[i][1]});b.dataset.id=i;b.onclick=()=>open(i);tabs.append(b)});open(id||g[2][0])};
 groups.forEach(g=>{const b=el('button',{type:'button',role:'tab',className:'vseg-b',textContent:g[1]});b.dataset.id=g[0];b.onclick=()=>showGroup(g);gtabs.append(b)});
 gtabs.hidden=groups.length<2;v.append(gtabs,tabs,body);showGroup(groups[0]);if(SO)return;
 adminCall('/api/admin/error-reports','GET').then(d=>{if(d&&d.ok)repBadge(d.unresolved)});
 adminCall('/api/admin/user-publications','GET').then(d=>{if(d&&d.ok)tabLabel('pubs','Пользовательские публикации ('+d.total+')')});adminCall('/api/admin/support-requests','GET').then(d=>{if(d&&d.ok)tabLabel('asks','Поддержка'+(d.new?' ('+d.new+')':''))})}
function tabLabel(id,t){ADM_LABELS[id]=t;const b=document.querySelector('.vseg-b[data-id='+id+']');if(b)b.textContent=t}
// «Заявки пользователей»: works that users offered to the Trends; the decision is made on the server (approve -> public «Идеи», reject -> hidden for good)
async function adminSubmissions(box){const list=el('div',{className:'admlist'}),msg=el('div',{className:'muted',role:'status'});
 box.append(el('p',{className:'muted',textContent:'Готовые работы, которые пользователи предложили в «Идеи». Одобренные появятся в каталоге с пометкой «От пользователей».'}),msg,list);
 const load=async()=>{list.textContent='';msg.textContent='Загрузка…';const d=await adminCall('/api/admin/trend-submissions','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}
  msg.textContent=(d.items||[]).length?'':'Новых заявок нет.';
  (d.items||[]).forEach(t=>{const th=el('div',{className:'admth',role:'button',tabIndex:0,title:'Открыть на весь экран'},t.kind==='video'?el('video',{src:t.media_url,muted:true,preload:'metadata'}):el('img',{src:t.media_url,alt:'',loading:'lazy'}));th.onclick=()=>previewWork(t,th);th.onkeydown=e=>{if(e.key==='Enter')previewWork(t,th)};
   const decide=async ok=>{const r=await adminCall('/api/admin/trend-submissions/'+encodeURIComponent(t.id),'POST',JSON.stringify({decision:ok?'approve':'reject'}));if(r.ok){toast(ok?'Одобрено — работа в Идеях':'Отклонено');load()}else toast(r.error||'Не удалось сохранить решение.')};
   list.append(el('div',{className:'admrow'},th,el('div',{className:'admtx'},el('b',{textContent:t.model+' · '+(t.kind==='video'?'Видео':'Фото')}),el('div',{className:'muted',textContent:relative(t.created_at)}),el('div',{className:'muted admp',textContent:t.prompt}),...(t.inputs&&t.inputs.length?[styleRefRow(t)]:[])),
    el('div',{className:'admact'},el('button',{type:'button',className:'btn sm main',textContent:'Одобрить',onclick:()=>decide(true)}),el('button',{type:'button',className:'btn sm',textContent:'Отклонить',onclick:()=>decide(false)}))))})};
 load()}
// 2+ input photos: the admin sees what the author picked as the public «Референс стиля» and may switch it to another photo or clear it
function styleRefRow(t){const w=el('div',{className:'sref-grid',role:'group','aria-label':'Референс стиля'}),all=[];
 const set=async(v,b)=>{const r=await adminCall('/api/admin/trend-submissions/'+encodeURIComponent(t.id)+'/style-ref','POST',JSON.stringify({style_ref:v}));if(r.ok){all.forEach(x=>x.setAttribute('aria-pressed',String(x===b)));toast('Референс стиля сохранён')}else toast(r.error||'Не удалось сохранить.')};
 t.inputs.forEach((u,n)=>{const b=el('button',{type:'button',className:'sref','aria-pressed':String(t.style_ref===n),'aria-label':'Фото '+(n+1)},el('img',{src:u,alt:'Фото '+(n+1),loading:'lazy'}));b.onclick=()=>set(n,b);all.push(b);w.append(b)});
 const none=el('button',{type:'button',className:'sref none','aria-pressed':String(t.style_ref==null),textContent:'Без фото-референса'});none.onclick=()=>set('none',none);all.push(none);w.append(none);
 return el('div',{},el('div',{className:'muted',textContent:'Референс стиля (публичный): выберите или уберите'}),w)}
function repBadge(n){tabLabel('reports','⚑ Жалобы на ошибки'+(n?' ('+n+')':''))}
// «⚑ Жалобы на ошибки»: complaints sent with «⚑ Пожаловаться на ошибку»; the raw provider error is shown exactly as it was stored
async function adminReports(box){const list=el('div',{className:'admlist'}),msg=el('div',{className:'muted',role:'status'});
 box.append(el('p',{className:'muted',textContent:'Жалобы пользователей на неудавшиеся генерации. Причина — точный ответ провайдера.'}),msg,list);
 const load=async()=>{list.textContent='';msg.textContent='Загрузка…';const d=await adminCall('/api/admin/error-reports','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}
  repBadge(d.unresolved);msg.textContent=(d.items||[]).length?'':'Неразобранных жалоб нет.';
  (d.items||[]).forEach(t=>{const b=el('button',{type:'button',className:'btn sm main',textContent:'Отметить решённым'});
   b.onclick=async()=>{if(b.disabled)return;b.disabled=true;const r=await adminCall('/api/admin/error-reports/'+encodeURIComponent(t.id)+'/resolve','POST','{}');
    if(r.ok){toast('Жалоба отмечена решённой');load()}else{b.disabled=false;toast(r.error||'Не удалось сохранить.')}};
   list.append(el('div',{className:'card admrow admrep'},el('div',{},el('b',{textContent:t.model+' · '+new Date(t.created_at).toLocaleString('ru-RU')}),
    el('div',{className:'muted',textContent:'Аккаунт: '+t.account+' (ID '+t.user_id+') · задача '+t.job_id}),el('div',{className:'admerr',textContent:t.error||'(причина не сохранена)'}),
    el('div',{className:'muted admp',textContent:'Промпт: '+t.prompt})),b))})};
 load()}
async function adminReview(box){const list=el('div',{className:'admlist'}),msg=el('div',{className:'muted',role:'status'});
 box.append(el('p',{className:'muted',textContent:'Генерации, которые ждут дольше 30 минут: монетки зарезервированы. «Вернуть монетки» возвращает резерв пользователю одним нажатием (действие записывается в журнал).'}),msg,list);
 const load=async()=>{list.textContent='';msg.textContent='Загрузка…';const d=await adminCall('/api/admin/review-jobs','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}
  msg.textContent=(d.items||[]).length?'':'Задач на проверке нет.';
  (d.items||[]).forEach(t=>{const b=el('button',{type:'button',className:'btn sm main',textContent:'Вернуть монетки'});
   b.onclick=async()=>{if(b.disabled)return;if(!confirm('Вернуть '+t.credits+' монеток пользователю по этой задаче?'))return;b.disabled=true;const r=await adminCall('/api/admin/review-jobs/'+encodeURIComponent(t.id)+'/refund','POST','{}');
    if(r.ok){toast('Монетки возвращены');load()}else{b.disabled=false;toast(r.error||'Не удалось вернуть.')}};
   list.append(el('div',{className:'card admrow'},el('div',{},el('b',{textContent:t.model+' · '+t.credits+' 🪙'}),el('div',{className:'muted',textContent:relative(t.created_at)+' · '+t.action}),el('div',{className:'muted',textContent:t.prompt||''})),b))})};
 load()}
// «Каталог идей»: ONE list. Every card has two switches — «В витрине Идеи» and «В ротации на главной (Hero)» (both on by default)
async function adminCatalog(box){let models=[],items=[],edit=null,scope='mine';
 const list=el('div',{className:'admlist'}),form=el('form',{className:'admform card'}),msg=el('div',{className:'muted',role:'status'}),tools=el('div',{className:'admtools'});
 const seg=el('div',{className:'vseg',role:'tablist','aria-label':'Чьи карточки'});
 [['mine','Мои карточки'],['all','Все карточки проекта']].forEach(([k,t])=>{const b=el('button',{type:'button',role:'tab',className:'vseg-b'+(k===scope?' on':''),textContent:t});b.onclick=()=>{scope=k;seg.querySelectorAll('.vseg-b').forEach(x=>x.classList.toggle('on',x===b));load()};seg.append(b)});
 const impBtn=el('button',{type:'button',className:'btn sm',textContent:'⬆ Импорт из ZIP / JSON'}),imp=el('section',{className:'admimp card',hidden:true});impBtn.onclick=()=>{imp.hidden=!imp.hidden};
 const rumpelTitle='Танец Румпеля';
 const isRumpel=t=>t.model==='faceswap_multi'&&[rumpelTitle,'Танец Румпель'].includes(t.title);
 const rumpelButton=el('button',{type:'button',className:'btn sm',textContent:'Танец Румпеля',disabled:true});
 tools.append(seg,rumpelButton,impBtn);
 box.append(el('p',{className:'muted',textContent:'Единый каталог: карточка с фото, видео или парой «До / После». Переключатели решают, где она показывается — в разделе «Идеи» и в живой ротации на главной странице (Hero) и стартовом экране Студии.'}),tools,imp,list,form,msg);
 adminImport(imp,()=>load());
 const load=async()=>{const d=await adminCall('/api/admin/site-trends?scope='+scope,'GET');if(!d.ok){list.textContent='';msg.textContent=d.error||'Не удалось загрузить.';return}items=d.items;models=[{key:'faceswap_multi',name:'Замена двух лиц (Видео)',kind:'video',max_prompt:4000},...(d.models||[])];drawList();rumpelButton.disabled=false;return true};
 const F=(label,node,cls)=>el('label',{className:'admf'+(cls?' '+cls:'')},el('span',{textContent:label}),node);
 const zone=(name,accept)=>{const inp=el('input',{type:'file',name,accept,className:'fzin'}),lab=el('span',{className:'fzt',textContent:'Выберите файл или перетащите сюда'}),z=el('label',{className:'fzone'},inp,el('span',{className:'fzi','aria-hidden':'true',textContent:'⬆'}),lab);
  const sync=()=>{lab.textContent=inp.files[0]?inp.files[0].name:'Выберите файл или перетащите сюда';z.classList.toggle('has',!!inp.files[0])};inp.onchange=sync;
  ['dragenter','dragover'].forEach(ev=>z.addEventListener(ev,e=>{e.preventDefault();z.classList.add('drag')}));['dragleave','drop'].forEach(ev=>z.addEventListener(ev,e=>{e.preventDefault();z.classList.remove('drag')}));
  z.addEventListener('drop',e=>{if(e.dataTransfer.files[0]){inp.files=e.dataTransfer.files;sync()}});z.reset=()=>{inp.value='';sync()};z.input=inp;return z};
 const sw=(label,input)=>el('label',{className:'chk2'},input,el('span',{textContent:label}));
 const kind=el('select',{name:'kind'},...[['image','Фото'],['video','Видео'],['before_after','Пара «До / После»']].map(([k,t])=>el('option',{value:k,textContent:t})));
 const media=zone('media','image/jpeg,image/png,image/webp,video/mp4'),before=zone('before','image/jpeg,image/png,image/webp'),drive=zone('drive','video/mp4'),audio=zone('audio','audio/mpeg,audio/mp4,audio/x-m4a,audio/wav,.mp3,.m4a,.wav');
 const title=el('input',{type:'text',name:'title',maxLength:80,required:true,placeholder:'Заголовок'}),badge=el('input',{type:'text',name:'badge',maxLength:30,placeholder:'Бейдж, например Nano Banana Pro'}),
  category=el('input',{type:'text',name:'category',maxLength:40,placeholder:'Категория'}),descr=el('textarea',{name:'description',maxLength:400,rows:2,placeholder:'Описание'}),
  prompt=el('textarea',{name:'prompt',maxLength:4000,rows:7,placeholder:'Промпт для повтора (до 4000 символов)'}),plen=el('div',{className:'muted plen',role:'status'}),order=el('input',{type:'number',name:'sort_order',value:'0',min:-9999,max:9999}),
  model=el('select',{name:'model'},el('option',{value:'',textContent:'— без привязки —'})),
  inTr=el('input',{type:'checkbox',name:'in_trends',checked:true}),inHero=el('input',{type:'checkbox',name:'in_hero',checked:true}),enabled=el('input',{type:'checkbox',name:'enabled',checked:true}),official=el('input',{type:'checkbox',name:'official'});
 const beforeRow=F('Фото «До»',before),mediaRow=F('Файл',media),driveRow=F('Исходник MP4 до 20 МБ · замена лиц 2–30 с, Motion Control 3–30 с',drive),audioRow=F('Аудиодорожка (MP3, M4A или WAV, до 10 МБ; необязательно — подмешивается к готовому видео)',audio),submit=el('button',{type:'submit',className:'btn main',textContent:'Добавить'}),cancel=el('button',{type:'button',className:'btn',textContent:'Отмена',hidden:true});
 const lenSync=()=>{const m=models.find(x=>x.key===model.value),cap=m?m.max_prompt:4000,n=prompt.value.length;plen.textContent=n+' / 4000'+(m&&cap<4000?' · модель «'+m.name+'» принимает до '+cap:'');plen.classList.toggle('over',n>cap)};
 const sameClip=el('input',{type:'checkbox'});
 const copyRow=sw('Использовать исходник и как публичное превью после публикации',sameClip);
 const sync=()=>{const multi=model.value==='faceswap_multi';
  copyRow.hidden=!multi||!!edit;
  if(copyRow.hidden)sameClip.checked=false;
  mediaRow.hidden=sameClip.checked;
  driveRow.hidden=audioRow.hidden=kind.value!=='video';if(model.value==='faceswap_multi')audioRow.hidden=true;beforeRow.hidden=kind.value!=='before_after';mediaRow.firstChild.textContent=kind.value==='before_after'?'Фото «После»':kind.value==='video'?'Видео для витрины (MP4, до 20 МБ)':'Фото (JPG, PNG, WEBP до 8 МБ)'};sameClip.onchange=kind.onchange=sync;prompt.oninput=lenSync;model.onchange=()=>{
  if(model.value==='faceswap_multi'){
   kind.value='video';enabled.checked=false;audio.reset();
   msg.textContent='Загрузите превью и исходник. Сохраните скрытую карточку, затем нажмите «Распознать лица». Промпт не нужен.';
  }else msg.textContent='';
  sync();lenSync();
 };
 const wide=n=>{n.classList.add('wide');return n};
 form.append(el('h3',{textContent:'Новая карточка'}),F('Тип',kind),mediaRow,beforeRow,driveRow,audioRow,wide(copyRow),F('Заголовок',title),F('Бейдж (название нейросети)',badge),F('Категория',category),F('Модель каталога',model),F('Порядок показа',order),wide(F('Описание',descr)),wide(F('Промпт',prompt)),wide(plen),
  wide(el('div',{className:'admsw'},sw('В витрине Идеи',inTr),sw('В ротации на главной (Hero)',inHero),sw('Показывать',enabled),sw('Официальная идея',official))),el('div',{className:'pact'},submit,cancel));
 const fillModels=()=>{const cur=model.value;model.textContent='';model.append(el('option',{value:'',textContent:'— без привязки —'}),...models.filter(m=>m.kind!=='music').map(m=>el('option',{value:m.key,textContent:m.name})));model.value=cur};
 const reset=()=>{edit=null;form.reset();media.reset();before.reset();drive.reset();audio.reset();form.querySelector('h3').textContent='Новая карточка';submit.textContent='Добавить';cancel.hidden=true;sync();lenSync()};
 cancel.onclick=reset;
 const focusCard=id=>{
  const row=list.querySelector('[data-trend-id="'+id+'"]');
  if(row){row.scrollIntoView({block:'center'});row.querySelector('[data-next]')?.focus({preventScroll:true})}
 };
 const openRumpel=async()=>{
  if((edit||title.value||media.input.files.length||drive.input.files.length||prompt.value||descr.value)&&!confirm('Закрыть текущую форму без сохранения?'))return;
  if(scope!=='all'){
   scope='all';
   seg.querySelectorAll('button').forEach((b,i)=>b.classList.toggle('on',i===1));
   if(!await load())return;
  }
  reset();
  const existing=items.find(isRumpel);
  if(existing){focusCard(existing.id);return}
  model.value='faceswap_multi';model.onchange();
  title.value=rumpelTitle;category.value='Танцы';
  descr.value='Кто танцует, а кто смотрит? Выберите по одному фото для танцора и зрителя.';
  form.querySelector('h3').textContent=rumpelTitle+' · скрытая карточка';
  submit.textContent='Сохранить скрытой';cancel.hidden=false;
  form.scrollIntoView({block:'center'});
 };
 rumpelButton.onclick=openRumpel;
 const startEdit=t=>{edit=t;form.querySelector('h3').textContent='Редактирование: '+t.title;submit.textContent='Сохранить';cancel.hidden=false;kind.value=t.kind;title.value=t.title;badge.value=t.badge||'';category.value=t.category||'';descr.value=t.description||'';prompt.value=t.prompt||'';order.value=t.sort_order;fillModels();model.value=t.model||'';
  inTr.checked=!!t.in_trends;inHero.checked=!!t.in_hero;enabled.checked=!!t.enabled;official.checked=!!t.official;media.reset();before.reset();drive.reset();audio.reset();sync();lenSync();form.scrollIntoView({block:'nearest',behavior:'smooth'})};
 form.onsubmit=async e=>{e.preventDefault();msg.textContent='';const fd=new FormData();fd.append('placement','trend');fd.append('kind',kind.value);['title','badge','category','description','prompt','model','sort_order'].forEach(n=>{const f=form.elements[n];if(f)fd.append(n,f.value)});
  fd.append('enabled',enabled.checked?'1':'0');fd.append('official',official.checked?'1':'0');fd.append('in_trends',inTr.checked?'1':'0');fd.append('in_hero',inHero.checked?'1':'0');
  if(sameClip.checked)fd.append('preview_from_drive','1');
  else if(media.input.files[0])fd.append('media',media.input.files[0]);
  if(kind.value==='before_after'&&before.input.files[0])fd.append('before',before.input.files[0]);if(kind.value==='video'&&drive.input.files[0])fd.append('drive',drive.input.files[0]);if(kind.value==='video'&&audio.input.files[0])fd.append('audio',audio.input.files[0]);
  submit.disabled=true;const d=await adminCall(edit?'/api/admin/site-trends/'+edit.id:'/api/admin/site-trends',edit?'PUT':'POST',fd);submit.disabled=false;
  if(d.ok){msg.textContent=edit?'Сохранено.':'Карточка добавлена.';reset();await load();if(d.item?.model==='faceswap_multi')focusCard(d.item.id)}else msg.textContent=d.error||'Не удалось сохранить.'};
 const patch=async(t,fields)=>{const fd=new FormData();Object.entries(fields).forEach(([k,x])=>fd.append(k,String(x)));const d=await adminCall('/api/admin/site-trends/'+t.id,'PUT',fd);if(!d.ok)msg.textContent=d.error||'Не удалось сохранить.';return d.ok};
 const move=async(i,dir)=>{const j=i+dir;if(j<0||j>=items.length)return;const arr=items.slice();[arr[i],arr[j]]=[arr[j],arr[i]];for(let n=0;n<arr.length;n++)if(arr[n].sort_order!==n*10)await patch(arr[n],{sort_order:n*10});await load()};
 const thumb=t=>{const w=el('div',{className:'admth'});if(t.kind==='video')w.append(el('video',{src:t.media_url+'#t=0.1',muted:true,preload:'metadata','aria-hidden':'true'}));else w.append(el('img',{src:t.media_url,alt:'',loading:'lazy',decoding:'async'}));
  if(t.kind==='before_after')w.append(el('span',{className:'admchip',textContent:'До/После'}));return w};
 const toggle=(t,field,label)=>{const c=el('input',{type:'checkbox',checked:!!t[field]});c.onchange=async()=>{c.disabled=true;const ok=await patch(t,{[field]:c.checked?1:0});c.disabled=false;if(ok)t[field]=c.checked;else c.checked=!c.checked};return sw(label,c)};
 // A scan is a separate, explicitly confirmed job. Keep only its local job ID across reloads.
 const preset=async(action,fields)=>{
  const fd=new FormData();
  for(const [key,value] of Object.entries({action:'preset_'+action,...fields}))fd.append(key,value);
  const r=await adminCall('/api/miniapp/generate','POST',fd);
  if(!r.ok)throw Error(r.error||'Не удалось выполнить запрос.');
  return r;
 };
 const scanKey=t=>'face-scan:'+t.id;
 const chooseRoles=(t,draft,result)=>{
  const dlg=el('dialog',{className:'glassdlg','aria-label':'Роли в видео'});
  dlg.style.cssText='margin:auto;width:min(92vw,480px);max-height:88dvh;overflow:auto;padding:20px;border-radius:20px;background:#171820;color:white';
  const picture=el('img',{src:'data:image/jpeg;base64,'+result.sheet,alt:'Найденные лица и их номера'});
  picture.style.width='100%';
  dlg.append(el('h3',{textContent:t.title}),picture);
  const inputs=[0,1].map(i=>{
   const name=el('input',{maxLength:40,placeholder:i?'Например, зритель':'Например, танцор'});
   const id=el('select',{},...result.ids.map(x=>el('option',{value:String(x),textContent:'ID '+x})));
   if(isRumpel(t)){
    name.value=i?'Зритель':'Танцор';
    id.add(new Option('Выберите лицо',''),0);id.selectedIndex=0;
   }else id.selectedIndex=i;
   dlg.append(F('Фото '+(i+1),id),F('Название роли',name));
   return {id,name};
  });
  const save=el('button',{className:'btn',textContent:'Сохранить роли'}),note=el('p',{role:'status'});
  save.onclick=async()=>{
   save.disabled=true;
   try{
    if(inputs.some(x=>x.id.value===''))throw Error('Выберите номер лица для каждой роли.');
    const roles=inputs.map(x=>({id:Number(x.id.value),name:x.name.value.trim()}));
    await preset('bind',{trend:'f'+t.id,draft,clips:JSON.stringify(roles)});
    dlg.close();msg.textContent='Роли сохранены. Проверьте шаблон перед публикацией.';await load();
   }catch(e){note.textContent=e.message}finally{save.disabled=false}
  };
  dlg.append(note,save,el('button',{className:'btn sm',textContent:'Закрыть',onclick:()=>dlg.close()}));
  dlg.onclose=()=>dlg.remove();document.body.append(dlg);dlg.showModal();
 };
 const scan=async(t,button,reuse)=>{
  const label=button.textContent;
  button.disabled=true;
  try{
   let draft=sessionStorage.getItem(scanKey(t));
   if(!reuse||!draft){
    const params={trend:'f'+t.id,model:'scan'};
    const q=await preset('quote',params);
    if(!confirm('Передать исходник «'+t.title+'» в VModel и распознать лица за '+q.credits+' 🪙? Подтвердите, что у вас есть согласие участников.'))return;
    const run=await preset('run',{...params,confirmation:q.confirmation,clips:'yes',request_id:crypto.randomUUID()});
    draft=run.generation_id;sessionStorage.setItem(scanKey(t),draft);
   }
   button.textContent='Распознаём…';
   for(let i=0;i<180;i++){
    const r=await preset('status',{draft});
    if(r.status==='succeeded'){
     if(!r.sheet||r.ids.length<2)throw Error('Для шаблона нужны два различимых лица. Проверьте исходник.');
     chooseRoles(t,draft,r);return;
    }
    if(['failed','reconciliation','cancelled'].includes(r.status))throw Error('Проверьте статус распознавания в библиотеке.');
    await new Promise(resolve=>setTimeout(resolve,4000));
    if(!button.isConnected)return;
   }
   throw Error('Обработка продолжается. Откройте роли позже.');
  }catch(e){alert(e.message)}finally{button.disabled=false;button.textContent=label;if(button.isConnected)drawList()}
 };
 const templateActions=(row,t)=>{
  row.dataset.trendId=t.id;
  const actions=row.querySelector('.admact');
  if(t.model==='faceswap_multi'&&!t.enabled){
   actions.append(el('button',{type:'button',className:'btn sm scan-faces',textContent:'Распознать лица',onclick:e=>scan(t,e.currentTarget,false)}));
   if(sessionStorage.getItem(scanKey(t)))actions.append(el('button',{type:'button',className:'btn sm',textContent:'Открыть роли',onclick:e=>scan(t,e.currentTarget,true)}));
  }
  if(t.model==='faceswap_multi'||(t.model==='faceswap_video'&&t.drive_url)){
   actions.append(el('button',{type:'button',className:'btn sm',textContent:'Проверить шаблон',
    onclick:()=>window.GSVideoPresets.mount(document.body,()=>({headers:{'X-CSRF-Token':state.csrf}}),'f'+t.id)}));
  }
  if(t.model==='faceswap_multi'){
   const next=t.enabled||t.roles_ready?actions.lastElementChild:actions.querySelector('.scan-faces');
   if(next)next.dataset.next='1';
   row.querySelector('.admtx').append(el('div',{className:'muted',textContent:t.roles_ready?'Роли назначены · проверьте шаблон':'Сначала распознайте лица и назначьте роли'}));
  }
 };
 const drawList=()=>{fillModels();lenSync();list.textContent='';if(!items.length){list.append(el('div',{className:'note',textContent:scope==='mine'?'У вас пока нет карточек — добавьте первую ниже или импортируйте ZIP. «Все карточки проекта» показывает каталог целиком.':'Карточек пока нет — на сайте показываются встроенные.'}));return}
  items.forEach((t,i)=>{const info=[t.kind==='before_after'?'До / После':t.kind==='video'?'Видео':'Фото',t.drive_url?'есть видео движения':'',t.audio_url?'есть аудиодорожка':'',t.badge,t.category,t.official?'Официальный':'',t.enabled?'':'скрыта',t.mine?'':'чужая',t.manual?'правилась вручную':''].filter(Boolean).join(' · ');
   const row=el('div',{className:'admrow'+(t.enabled?'':' off')},thumb(t),el('div',{className:'admtx'},el('b',{textContent:t.title}),el('div',{className:'muted',textContent:info}),...(t.disabled_reason?[el('div',{className:'admwarn',textContent:'⚠ '+t.disabled_reason})]:[]),
     el('div',{className:'admsw'},toggle(t,'in_trends','В витрине Идеи'),toggle(t,'in_hero','В ротации на главной (Hero)'))),
    el('div',{className:'admact'},el('button',{type:'button',className:'btn sm',textContent:'↑','aria-label':'Выше',disabled:!i,onclick:()=>move(i,-1)}),el('button',{type:'button',className:'btn sm',textContent:'↓','aria-label':'Ниже',disabled:i===items.length-1,onclick:()=>move(i,1)}),
     el('button',{type:'button',className:'btn sm',textContent:t.enabled?'Скрыть':'Показать',onclick:async()=>{if(await patch(t,{enabled:t.enabled?0:1}))load()}}),el('button',{type:'button',className:'btn sm',textContent:'Изменить',onclick:()=>startEdit(t)}),
     el('button',{type:'button',className:'btn sm',textContent:'Удалить',onclick:async()=>{if(!confirm('Удалить карточку «'+t.title+'»?'))return;const d=await adminCall('/api/admin/site-trends/'+t.id,'DELETE');if(d.ok){if(edit&&edit.id===t.id)reset();load()}else msg.textContent=d.error||'Не удалось удалить.'}})));templateActions(row,t);list.append(row)})};
 sync();
 if(await load()&&new URLSearchParams(location.hash.split('?')[1]).get('template')==='rumpel')await openRumpel();
}
// bulk import: the same file is checked first (dry-run, nothing is written) and only then applied by a second, confirmed request
function adminImport(box,onDone){const file=el('input',{type:'file',accept:'.zip,.json,application/zip,application/json',className:'fzin'}),lab=el('span',{className:'fzt',textContent:'Выберите ZIP с launch_catalog.json или JSON-каталог'}),z=el('label',{className:'fzone'},file,el('span',{className:'fzi','aria-hidden':'true',textContent:'⬆'}),lab);
 const ow=el('input',{type:'checkbox'}),chk=el('label',{className:'chk2'},ow,el('span',{textContent:'Перезаписать карточки, которые правили вручную'})),check=el('button',{type:'button',className:'btn sm',textContent:'Проверить (ничего не записывается)'}),apply=el('button',{type:'button',className:'btn sm main',textContent:'Применить импорт',hidden:true}),out=el('div',{className:'admrep',role:'status'});
 box.append(el('h3',{textContent:'Массовый импорт'}),el('p',{className:'muted',textContent:'Архив проверяется на безопасность, хеши и формат файлов. Повторный импорт не создаёт дублей и не затирает ручные правки без вашего разрешения.'}),z,chk,el('div',{className:'pact'},check,apply),out);
 const ACT={create:'создать',update:'обновить',adopt:'привязать к существующей',skip:'без изменений',conflict:'конфликт',error:'ошибка'};
 const run=async mode=>{if(!file.files[0]){out.textContent='Сначала выберите файл.';return null}const fd=new FormData();fd.append('mode',mode);fd.append('overwrite',ow.checked?'1':'0');fd.append('file',file.files[0]);
  check.disabled=apply.disabled=true;out.textContent=mode==='commit'?'Импорт…':'Проверка…';const d=await adminCall('/api/admin/site-trends/import','POST',fd);check.disabled=apply.disabled=false;return d};
 const show=d=>{out.textContent='';if(d.counts){const c=d.counts;out.append(el('div',{className:'admsum',textContent:'Создать: '+c.create+' · обновить: '+(c.update+(c.adopt||0))+' · без изменений: '+c.skip+' · конфликтов: '+c.conflict+' · ошибок: '+c.error+(c.disabled?' · выключено (нет модели): '+c.disabled:'')}));
   (d.items||[]).forEach(r=>out.append(el('div',{className:'admln '+r.action},el('b',{textContent:'#'+r.ref.replace(/^launch-/,'')+' '+r.title}),el('span',{textContent:ACT[r.action]||r.action}),el('small',{textContent:[r.model_name,r.reason,r.disabled_reason&&'⚠ '+r.disabled_reason].filter(Boolean).join(' · ')}))))}};
 file.onchange=()=>{lab.textContent=file.files[0]?file.files[0].name:'Выберите ZIP с launch_catalog.json или JSON-каталог';z.classList.toggle('has',!!file.files[0]);apply.hidden=true;out.textContent=''};
 check.onclick=async()=>{const d=await run('dry');if(!d)return;if(!d.counts){out.textContent=d.error||'Не удалось проверить файл.';apply.hidden=true;return}show(d);apply.hidden=!!d.counts.error||!(d.counts.create+d.counts.update+d.counts.adopt)};
 apply.onclick=async()=>{if(!confirm('Записать карточки каталога? Действие можно повторить без дублей.'))return;const d=await run('commit');if(!d)return;if(d.ok){show(d);out.prepend(el('div',{className:'admsum ok',textContent:'Готово: записано карточек — '+d.saved}));apply.hidden=true;onDone&&onDone()}else{if(d.counts)show(d);out.prepend(el('div',{className:'admsum',textContent:d.error||'Импорт не выполнен.'}))}}}
// full-screen viewer without «Повторить / Применить» (onAct = null)
function previewWork(t,src,extra){openTrendLightbox({title:(t.model||'Работа')+(t.author?' · '+t.author:''),badge:t.category||'',prompt:t.prompt||'',kind:t.kind==='video'?'video':'image',media_url:t.media_url,mode:t.kind==='video'?'video':'image'},src,null,extra)}
const ASK_KIND={model_request:'Нужна нейросеть',term_request:'Словарь терминов',report:'Жалоба на ответ',job_review:'Проверка задачи',job_error:'Ошибка генерации',ticket:'Обращение'},ASK_COL={new:'#e0a030',in_progress:'#4a9ef0',answered:'#38b27a',auto:'#9b7be8',done:'#7d8590',rejected:'#d65a5a'},ASK_ST={new:'Новая',in_progress:'В работе',answered:'Отвечено',auto:'Автоответ',done:'Готово',rejected:'Отклонена'},AI_CAT={bug:'ошибка',billing:'оплата',howto:'как пользоваться',feedback:'пожелание',spam:'спам'};
// modal with the exact reported message / stuck generation of a ticket (GET /api/admin/support/<id>/context)
function ticketModal(t,onDone){const bg=el('div',{role:'dialog','aria-modal':'true',style:'position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;padding:16px'}),
 box=el('div',{className:'card',style:'max-width:760px;width:100%;max-height:88vh;overflow:auto;padding:18px;background:var(--bg,#14161c);color:var(--text,#eee);border-radius:14px'}),close=()=>{bg.remove();onDone&&onDone()};
 box.append(el('div',{className:'muted',textContent:'Загрузка…'}));bg.append(box);bg.onclick=e=>{if(e.target===bg)close()};document.body.append(bg);
 adminCall('/api/admin/support/'+t.id+'/context','GET').then(d=>{box.textContent='';if(!d.ok){box.append(el('p',{textContent:d.error||'Не удалось загрузить.'}),el('button',{className:'btn',textContent:'Закрыть',onclick:close}));return}
  const row=(k,v)=>v==null||v===''?null:el('div',{style:'margin:3px 0'},el('b',{textContent:k+': '}),el('span',{textContent:String(v)})),tk=d.ticket,j=d.job;
  box.append(el('h3',{textContent:'Обращение №'+tk.id+' · '+(ASK_KIND[tk.kind]||tk.kind)}),row('Пользователь (user_id)',tk.user_id==null?'гость':tk.user_id),row('Telegram ID',tk.telegram_id||'не привязан'),row('Статус',ASK_ST[tk.status]||tk.status),el('div',{className:'admp',style:'white-space:pre-wrap;margin:8px 0',textContent:tk.text}));
  if(j){box.append(el('h4',{textContent:'Задача'}),row('Модель',j.model+(j.actual_model?' ('+j.actual_model+')':'')),row('Стоимость (резерв)',j.cost+' 🪙'),row('task_id провайдера',j.task_id||'нет'),row('Статус у нас / провайдера',j.status+' · '+j.provider_status),row('Создана',new Date(j.created_at).toLocaleString('ru-RU')),
   el('div',{className:'muted',textContent:'Промпт:'}),el('div',{className:'admp',style:'white-space:pre-wrap',textContent:j.prompt}));
   if(j.response)box.append(el('div',{className:'muted',textContent:'Ответ ИИ:'}),el('div',{className:'admp',style:'white-space:pre-wrap',textContent:j.response}));
   (j.files||[]).forEach(f=>{const u='/api/admin/support/'+tk.id+'/file?i='+f.index;box.append(/^image\//.test(f.mime)?el('img',{src:u,alt:'',style:'max-width:100%;border-radius:10px;margin:6px 0'}):/^video\//.test(f.mime)?el('video',{src:u,controls:true,style:'max-width:100%;margin:6px 0'}):el('audio',{src:u,controls:true}))})}
  if((d.chat||[]).length){box.append(el('h4',{textContent:'Диалог вокруг сообщения'}));d.chat.forEach(m=>box.append(el('div',{style:'margin:4px 0;padding:6px 10px;border-radius:10px;background:'+(m.target?'rgba(255,160,60,.22)':'rgba(128,128,128,.12)'),textContent:(m.role==='user'?'Пользователь: ':'ИИ'+(m.model?' ('+m.model+')':'')+': ')+m.text})))}
  if((d.thread||[]).length){box.append(el('h4',{textContent:'Переписка'}));d.thread.forEach(m=>box.append(el('div',{className:'muted',textContent:({user:'Пользователь',admin:'Поддержка',support:'Поддержка',ai:'ИИ-ассистент'}[m.author]||m.author)+' · '+new Date(m.at).toLocaleString('ru-RU')+': '+m.text})))}
  if((d.attachments||[]).length){box.append(el('h4',{textContent:'Скриншоты'}));d.attachments.forEach(a=>{const u='/api/admin/support/'+tk.id+'/attachment/'+a.id,img=el('img',{src:u,alt:'Скриншот к обращению',loading:'lazy',className:'admsupportimg'}),link=el('a',{href:u,target:'_blank',rel:'noopener noreferrer',textContent:'Открыть скриншот'}),status=el('div',{className:'muted',textContent:new Date(a.at).toLocaleString('ru-RU')});img.onerror=()=>{img.remove();link.remove();status.textContent='Скриншот больше недоступен.'};box.append(el('div',{className:'card',style:'margin:6px 0;padding:8px'},status,img,link))})}
  if(j&&!['succeeded','failed'].includes(j.status)&&!j.refunded){const f=el('form',{style:'margin-top:14px;padding:12px;border:1px solid rgba(128,128,128,.3);border-radius:12px'}),url=el('input',{type:'url',placeholder:'https://… ссылка на файл (PNG, JPEG, WebP, MP4, MP3, WAV)',style:'width:100%',maxLength:1500,'aria-label':'Ссылка на результат'}),
   pick=el('select',{style:'width:100%;margin-top:8px','aria-label':'Недавние результаты пользователя'},el('option',{value:'',textContent:'…или выберите из недавних результатов пользователя'})),go=el('button',{className:'btn main',type:'submit',textContent:'Прикрепить результат вручную',style:'margin-top:8px'}),out=el('div',{className:'muted',role:'status',style:'margin-top:6px'});
   f.append(el('h4',{textContent:'Прикрепить результат вручную',style:'margin:0 0 8px'}),url,pick,go,out);
   adminCall('/api/admin/support/'+tk.id+'/assets','GET').then(a=>{(a.items||[]).forEach(i=>pick.append(el('option',{value:i.key,textContent:i.mime.split('/')[0]+' · '+new Date(i.created_at).toLocaleString('ru-RU')+(i.prompt?' · '+i.prompt:'')})))}).catch(()=>{});
   f.onsubmit=async e=>{e.preventDefault();const u=url.value.trim(),k=pick.value;if(!u&&!k){out.textContent='Вставьте ссылку или выберите файл.';return}if(!confirm('Прикрепить файл, уведомить пользователя и закрыть обращение?'))return;go.disabled=true;
    const r=await adminCall('/api/admin/support/'+tk.id+'/attach-result','POST',JSON.stringify(k?{key:k}:{url:u}));go.disabled=false;out.textContent=r.message||r.error||'Готово';if(r.ok){toast('Результат прикреплён');setTimeout(close,900)}};box.append(f)}
  box.append(el('div',{style:'margin-top:12px;text-align:right'},el('button',{className:'btn',textContent:'Закрыть',onclick:close})))})}
const ASK_FILTERS=[['all','Все',()=>true],['human','Нужен человек',t=>['new','in_progress'].includes(t.status)&&!!(t.ai&&t.ai.needs_human||!(t.ai&&t.ai.category))],['jobs','Проблемы с задачами',t=>!!t.has_job||['job_review','job_error'].includes(t.kind)],['answered','Отвеченные',t=>['answered','auto'].includes(t.status)],['closed','Закрытые',t=>['done','rejected'].includes(t.status)]];
async function adminAsks(box){const list=el('div',{className:'admlist'}),msg=el('div',{className:'muted',role:'status'}),auto=el('input',{type:'checkbox','aria-label':'Автоответ ИИ на простые вопросы'}),pills=el('div',{role:'group','aria-label':'Фильтр обращений',style:'display:flex;flex-wrap:wrap;gap:6px;margin:10px 0'});
 let items=[],filter='all';
 auto.onchange=async()=>{const r=await adminCall('/api/admin/support/settings','POST',JSON.stringify({auto_reply:auto.checked}));toast(r.ok?(r.auto_reply?'Автоответ ИИ включён':'Автоответ ИИ выключен'):(r.error||'Не удалось сохранить.'));if(r.ok)auto.checked=!!r.auto_reply};
 box.append(el('p',{className:'muted',textContent:'Обращения из Telegram, сайта и Mini App. Уведомления о новых обращениях и дополнениях приходят администраторам.'}),el('label',{className:'admtools',style:'display:flex;gap:8px;align-items:center'},auto,el('span',{textContent:'Автоответ ИИ на простые вопросы (выкл: ответ ИИ сохраняется как черновик)'})),pills,msg,list);
 const paint=()=>{const pred=(ASK_FILTERS.find(f=>f[0]===filter)||ASK_FILTERS[0])[2];
  pills.textContent='';ASK_FILTERS.forEach(([k,label,fn])=>pills.append(el('button',{type:'button',className:'btn sm'+(k===filter?' main':''),'aria-pressed':String(k===filter),textContent:label+' · '+items.filter(fn).length,onclick:()=>{filter=k;paint()}})));
  list.textContent='';const shown=items.filter(pred);msg.textContent=shown.length?'':(items.length?'В этом разделе пока пусто.':'Заявок пока нет.');
  shown.forEach(t=>{const sel=el('select',{className:'btn sm','aria-label':'Статус заявки'});Object.entries(ASK_ST).forEach(([k,n])=>sel.append(el('option',{value:k,textContent:n,selected:k===t.status})));
   sel.onchange=async()=>{const r=await adminCall('/api/admin/support-requests/'+t.id,'POST',JSON.stringify({status:sel.value}));toast(r.ok?'Статус сохранён':'Не удалось сохранить.');if(r.ok)load()};
   const col=ASK_COL[t.status]||'#7d8590',badge=el('span',{textContent:ASK_ST[t.status]||t.status,style:'display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:700;color:'+col+';background:'+col+'22;border:1px solid '+col+'66;margin-left:6px'});
   const ai=t.ai||{},badges=el('div',{className:'muted'});if(ai.category)badges.append(el('span',{textContent:'🤖 '+(AI_CAT[ai.category]||ai.category)+(ai.needs_human?' · нужен человек':' · простой вопрос')+'  '}));if(t.status==='auto')badges.append(el('b',{textContent:'ИИ-ассистент ответил'}));
   const ta=el('textarea',{rows:3,maxLength:1500,placeholder:'Ответ пользователю…',style:'width:100%;display:none;margin-top:8px'}),send=el('button',{className:'btn main',textContent:'Отправить ответ',style:'display:none'});ta.value=ai.draft||'';
   const act=(label,fn,extra)=>el('button',{className:'btn sm'+(extra||''),type:'button',textContent:label,onclick:async e=>{const b=e.currentTarget;b.disabled=true;try{await fn()}finally{b.disabled=false}}}),row1=el('div',{style:'display:flex;flex-wrap:wrap;gap:6px'}),row2=el('div',{style:'display:flex;flex-wrap:wrap;gap:6px'}),tools=el('div',{className:'admtools',style:'display:grid;gap:6px;margin-top:8px'},row1,row2);
   const post=async(path,body)=>adminCall('/api/admin/support/'+t.id+path,'POST',body==null?'{}':JSON.stringify(body));
   if(t.has_job||t.has_message)row1.append(act('Открыть чат / задачу',()=>ticketModal(t,load)));
   if(t.has_job)row1.append(act('Проверить и прикрепить результат',async()=>{const r=await post('/recheck');toast(r.message||r.error||'Готово');if(r.ok)load()}),act('Отменить и вернуть монеты',async()=>{if(!confirm('Отменить задачу и вернуть 100% монет пользователю?'))return;const r=await post('/refund');toast(r.ok?'Возвращено: '+r.refunded+' 🪙':(r.error||'Не удалось вернуть.'));if(r.ok)load()}));
   row2.append(act('Ответить пользователю',()=>{ta.style.display=send.style.display=ta.style.display==='none'?'':'none';if(ta.style.display==='')ta.focus()}),act('Удалить',async()=>{if(!confirm('Удалить обращение навсегда?'))return;const r=await adminCall('/api/admin/support/'+t.id,'DELETE');toast(r.ok?'Удалено':(r.error||'Не удалось удалить.'));if(r.ok)load()},' danger'));
   send.onclick=async()=>{const v=ta.value.trim();if(v.length<2){toast('Введите ответ.');return}send.disabled=true;const r=await post('/reply',{text:v});send.disabled=false;toast(r.ok?'Ответ отправлен':(r.error||'Не удалось отправить.'));if(r.ok)load()};
   list.append(el('div',{className:'card admrow',style:'flex-wrap:wrap;border-left:4px solid '+col},el('div',{className:'admtx',style:'flex:1;min-width:240px'},el('b',{textContent:'№'+t.id+' · '+(ASK_KIND[t.kind]||t.kind)+' · '+t.author}),badge,el('div',{className:'muted',textContent:new Date(t.created_at).toLocaleString('ru-RU')+(t.model?' · '+t.model:'')+(t.cost!=null?' · '+t.cost+' 🪙':'')}),el('div',{className:'admp',textContent:t.text}),badges,t.reply?el('div',{className:'muted',textContent:'Ответ: '+t.reply}):null,tools,ta,send),sel))})};
 const load=async()=>{msg.textContent='Загрузка…';const d=await adminCall('/api/admin/support-requests','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}
  auto.checked=!!d.auto_reply;items=d.items||[];paint()};load()}
// ---- «Рабочее место поддержки»: 2-pane inbox (left: live queue with waiting time, right: thread + customer card). Open to support moderators (scope support)
const DSK_CSS='.dsk{display:grid;grid-template-columns:300px minmax(0,1fr) 300px;gap:12px;min-height:540px}.dsk-q,.dsk-r,.dsk-c{display:flex;flex-direction:column;gap:8px;min-width:0}.dsk-pills{display:flex;flex-wrap:wrap;gap:6px}.dsk-list{display:flex;flex-direction:column;gap:6px;max-height:600px;overflow:auto}.dsk-item{display:block;width:100%;text-align:left;padding:10px 12px;border:1px solid var(--line);border-radius:14px;background:var(--panel);color:var(--text);font-size:14px;cursor:pointer}.dsk-item.on{border-color:rgba(var(--ac),.35);background:rgba(var(--cu),.16)}.dsk-item .dsk-top{display:flex;justify-content:space-between;gap:8px;font-weight:600}.dsk-item .dsk-pv{color:var(--muted);font-size:13px;margin-top:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dsk-sub{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:4px;color:var(--muted);font-size:12px}.dsk-unread{min-width:20px;padding:1px 7px;border-radius:999px;background:linear-gradient(135deg,var(--copper),var(--copper2));color:var(--on-ac);font-size:12px;font-weight:700;text-align:center;font-variant-numeric:tabular-nums}.dsk-wait{color:var(--copper2);font-variant-numeric:tabular-nums;font-size:12px}.dsk-wait.hot{color:#ff8a80}.dsk-thread{display:flex;flex-direction:column;gap:8px;max-height:420px;overflow:auto;padding:4px 2px}.dsk-m{max-width:86%;padding:8px 12px;border-radius:14px;font-size:14px;white-space:pre-wrap;word-break:break-word;border:1px solid var(--line);background:var(--panel)}.dsk-m.me{align-self:flex-end;background:rgba(var(--cu),.16);border-color:rgba(var(--ac),.35)}.dsk-m small{display:block;color:var(--muted);font-size:12px;margin-top:2px}.dsk-att{display:block;margin-top:6px}.dsk-att img{display:block;max-width:100%;max-height:220px;border-radius:10px;border:1px solid var(--line)}.dsk-ctx{border:1px solid var(--line);border-radius:16px;padding:12px;display:flex;flex-direction:column;gap:6px;font-size:14px;background:var(--panel)}.dsk-ctx b,.dsk-ctx div{overflow-wrap:anywhere}.dsk-bal{font-variant-numeric:tabular-nums}.dsk-job{display:flex;flex-direction:column;gap:4px;padding:8px 0;border-top:1px solid var(--line);font-size:13px;color:var(--muted)}.dsk-job-h{display:flex;justify-content:space-between;gap:8px}.dsk-job.bad b{color:#ff8a80}.dsk-err{color:#ff8a80;font-size:13px;overflow-wrap:anywhere;white-space:pre-wrap}.dsk-send{display:flex;gap:8px;align-items:flex-end}.dsk-send textarea{flex:1;min-height:44px}.dsk-auto{display:flex;align-items:center;gap:8px;margin-bottom:10px;font-size:14px}.dsk-aid{color:var(--muted);font-size:13px}.dsk-back{display:none}@media(max-width:900px){.dsk{grid-template-columns:1fr}.dsk.open .dsk-q{display:none}.dsk:not(.open) .dsk-r,.dsk:not(.open) .dsk-c{display:none}.dsk-back{display:inline-flex}}';
function dskWait(s){s=Math.max(0,s|0);if(s<60)return 'только что';if(s<3600)return Math.floor(s/60)+' мин';if(s<86400)return Math.floor(s/3600)+' ч '+Math.floor(s%3600/60)+' мин';return Math.floor(s/86400)+' дн'}
async function adminDesk(box){if(!document.getElementById('dsk-css')){const st=document.createElement('style');st.id='dsk-css';st.textContent=DSK_CSS;document.head.append(st)}
 const root=el('div',{className:'dsk'}),qpane=el('div',{className:'dsk-q'}),rpane=el('div',{className:'dsk-r'}),cpane=el('div',{className:'dsk-c'}),list=el('div',{className:'dsk-list'}),msg=el('div',{className:'muted',role:'status'}),pills=el('div',{className:'dsk-pills',role:'group','aria-label':'Очередь'});
 let mode='open',cur=null,timer=0,draftFor=null;const me=state.user||{};
 const title=el('b',{textContent:'Выберите диалог слева'}),thread=el('div',{className:'dsk-thread',role:'log','aria-live':'polite'}),info=el('div',{className:'dsk-ctx',hidden:true}),jobs=el('div',{className:'dsk-ctx',hidden:true}),head=el('div',{className:'admtools'}),
  ta=el('textarea',{rows:2,maxLength:1500,placeholder:'Ответ клиенту…','aria-label':'Ответ клиенту'}),send=el('button',{type:'button',className:'btn main',textContent:'Отправить'}),aiNote=el('div',{className:'dsk-aid',hidden:true,textContent:'Черновик ИИ подставлен в поле — проверьте и отправьте или отредактируйте.'}),form=el('div',{className:'dsk-send',hidden:true},ta,send);
 const back=el('button',{type:'button',className:'btn sm dsk-back',textContent:'← Очередь',onclick:()=>{root.classList.remove('open');cur=null;paintQ()}});
 rpane.append(back,head,thread,aiNote,form);cpane.append(info,jobs);
 let items=[];
 const paintQ=()=>{pills.textContent='';[['open','Открытые'],['closed','Закрытые'],['all','Все']].forEach(([m,l])=>pills.append(el('button',{type:'button',className:'btn sm'+(m===mode?' main':''),'aria-pressed':String(m===mode),textContent:l,onclick:()=>{mode=m;cur=null;loadQ()}})));
  list.textContent='';msg.textContent=items.length?'':(mode==='closed'?'Закрытых нет.':'Очередь пуста.');
  items.forEach(t=>{const w=t.waiting,b=el('button',{type:'button',className:'dsk-item'+(cur===t.id?' on':''),'aria-label':'Диалог №'+t.id},
    el('div',{className:'dsk-top'},el('span',{textContent:t.author+(t.channel==='chat'?' · чат':'')}),el('span',{className:'dsk-wait'+(w&&t.waiting_s>900?' hot':''),textContent:w?'ждёт '+dskWait(t.waiting_s):dskWait(t.age_s)})),el('div',{className:'dsk-pv',textContent:(t.last_author==='user'?'':'Вы: ')+t.preview}),
    el('div',{className:'dsk-sub'},el('span',{textContent:'№'+t.id+(t.author_id!=null?' · ID '+t.author_id:'')}),t.unread>0?el('span',{className:'dsk-unread',textContent:String(t.unread),'aria-label':'Непрочитанных: '+t.unread}):null));
   b.onclick=()=>{if(cur!==t.id){ta.value='';aiNote.hidden=true;draftFor=null}cur=t.id;root.classList.add('open');paintQ();loadT()};list.append(b)})};
 const loadQ=async()=>{const d=await adminCall('/api/admin/support/queue'+(mode==='closed'?'?closed=1':mode==='all'?'?all=1':''),'GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}items=d.items||[];tabLabel('desk','Рабочее место поддержки'+(d.waiting?' ('+d.waiting+')':''));paintQ()};
 const loadT=async()=>{const id=cur;if(!id)return;const d=await adminCall('/api/admin/support/'+id+'/desk','GET');if(id!==cur)return;if(!d.ok){title.textContent=d.error||'Не удалось загрузить.';return}
  const stick=thread.scrollHeight-thread.scrollTop-thread.clientHeight<60,t=d.ticket,shut=['done','rejected'].includes(t.status);
  title.textContent='№'+t.id+' · '+(d.user?d.user.label:(t.contact||'Гость'));head.textContent='';
  const st=el('button',{type:'button',className:'btn sm',textContent:shut?'Открыть снова':'Закрыть',onclick:async e=>{e.currentTarget.disabled=true;const r=await adminCall('/api/admin/support-requests/'+t.id,'POST',JSON.stringify({status:shut?'in_progress':'done'}));toast(r.ok?(shut?'Диалог открыт':'Диалог закрыт'):'Не удалось сохранить.');loadQ();loadT()}});
  head.append(back,title,el('span',{className:'tag',textContent:ASK_ST[t.status]||t.status}),st);
  thread.textContent='';d.messages.forEach(m=>thread.append(el('div',{className:'dsk-m'+(m.author==='user'?'':' me')},el('span',{textContent:m.text}),
   m.has_attachment?el('a',{className:'dsk-att',href:'/api/admin/support/'+t.id+'/attachment/'+m.id,target:'_blank',rel:'noopener','aria-label':'Открыть вложение'},el('img',{src:'/api/admin/support/'+t.id+'/attachment/'+m.id,alt:'Вложение',loading:'lazy'})):null,
   el('small',{textContent:({user:'Клиент',admin:'Поддержка',ai:'ИИ'}[m.author]||m.author)+' · '+new Date(m.at).toLocaleString('ru-RU')+(m.source==='telegram'?' · Telegram':'')}))));
  if(stick)thread.scrollTop=thread.scrollHeight;form.hidden=false;
  if(d.ai_draft&&draftFor!==id){draftFor=id;if(!ta.value.trim()){ta.value=d.ai_draft;aiNote.hidden=false}}else if(!d.ai_draft)aiNote.hidden=true;
  info.hidden=false;info.textContent='';jobs.textContent='';jobs.hidden=true;
  if(d.user){const u=d.user;info.append(el('b',{textContent:'Карточка клиента'}),el('div',{textContent:u.label+' · ID '+u.id}),el('div',{className:'muted',textContent:'Telegram: '+(u.telegram_id?u.telegram_id:'—')}),el('div',{className:'muted',textContent:'Email: '+(u.email||'—')}),
    el('div',{className:'dsk-bal',textContent:'Баланс: '+u.paid+' 🪙 платных + '+u.bonus+' 🪙 бонусных'}));
   jobs.hidden=false;jobs.append(el('b',{textContent:'Последние генерации ('+u.jobs.length+')'}));
   if(!u.jobs.length)jobs.append(el('div',{className:'muted',textContent:'Генераций нет.'}));
   u.jobs.forEach(j=>{const bad=j.status==='failed',row=el('div',{className:'dsk-job'+(bad?' bad':'')},el('div',{className:'dsk-job-h'},el('span',{textContent:j.model}),el('b',{textContent:(bad?'ошибка':j.status)+(j.refunded?' · возврат':'')+(j.charged!=null?' · '+j.charged+' 🪙':'')})),el('span',{textContent:new Date(j.at).toLocaleString('ru-RU')}));
    if(bad&&j.error)row.append(el('div',{className:'dsk-err',textContent:j.error}));
    if(j.refundable)row.append(el('button',{type:'button',className:'btn sm',textContent:'Возврат '+j.reserved+' 🪙',onclick:async e=>{if(!confirm('Отменить задачу и вернуть '+j.reserved+' 🪙 клиенту?'))return;e.currentTarget.disabled=true;const r=await adminCall('/api/admin/support/'+t.id+'/jobs/'+j.id+'/refund','POST','{}');toast(r.ok?'Возвращено: '+r.refunded+' 🪙':(r.error||'Не удалось вернуть.'));loadQ();loadT()}}));
    jobs.append(row)})}
  else info.append(el('div',{className:'muted',textContent:'Гость без аккаунта'+(t.contact?' · контакт: '+t.contact:'')}));
  if(d.can_refund)info.append(el('button',{type:'button',className:'btn sm',textContent:'Отменить задачу обращения и вернуть монеты',onclick:async e=>{if(!confirm('Отменить задачу и вернуть 100% монет клиенту?'))return;e.currentTarget.disabled=true;const r=await adminCall('/api/admin/support/'+t.id+'/refund','POST','{}');toast(r.ok?'Возвращено: '+r.refunded+' 🪙':(r.error||'Не удалось вернуть.'));loadQ();loadT()}}))};
 send.onclick=async()=>{const v=ta.value.trim(),id=cur;if(!id||v.length<2){toast('Введите ответ.');return}send.disabled=true;const r=await adminCall('/api/admin/support/'+id+'/reply','POST',JSON.stringify({text:v}));send.disabled=false;if(r.ok){ta.value='';aiNote.hidden=true;toast('Ответ отправлен')}else toast(r.error||'Не удалось отправить.');loadQ();loadT()};
 ta.onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey))send.click()};
 qpane.append(pills,msg,list);
 if(me.is_admin){const mods=el('div',{className:'dsk-ctx'}),inp=el('input',{type:'text',placeholder:'Telegram ID или #WEB-N','aria-label':'Аккаунт модератора'}),add=el('button',{type:'button',className:'btn sm',textContent:'Назначить'}),ml=el('div',{});
  const paintM=d=>{ml.textContent='';(d.items||[]).forEach(m=>ml.append(el('div',{className:'dsk-job'},el('span',{textContent:m.label}),el('button',{type:'button',className:'btn sm',textContent:'Снять',onclick:async()=>{const r=await adminCall('/api/admin/support/moderators','POST',JSON.stringify({remove:String(m.id)}));if(r.ok)paintM(r);else toast(r.error||'Не удалось.')}}))));if(!(d.items||[]).length)ml.append(el('div',{className:'muted',textContent:'Модераторов нет.'}))};
  add.onclick=async()=>{const r=await adminCall('/api/admin/support/moderators','POST',JSON.stringify({add:inp.value.trim()}));if(r.ok){inp.value='';paintM(r);toast('Модератор назначен')}else toast(r.error||'Не удалось.')};
  mods.append(el('b',{textContent:'Модераторы поддержки'}),el('div',{className:'muted',textContent:'Видят только этот раздел: ответы, закрытие диалогов и контекст клиента. Финансы, настройки и тренды недоступны.'}),inp,add,ml);qpane.append(mods);
  adminCall('/api/admin/support/moderators','GET').then(paintM)}
 if(me.is_admin){const auto=el('input',{type:'checkbox','aria-label':'Автоответ ИИ на простые вопросы'});
  auto.onchange=async()=>{const r=await adminCall('/api/admin/support/settings','POST',JSON.stringify({auto_reply:auto.checked}));toast(r.ok?(r.auto_reply?'Автоответ ИИ включён':'Автоответ ИИ выключен'):(r.error||'Не удалось сохранить.'));if(r.ok)auto.checked=!!r.auto_reply};
  adminCall('/api/admin/support/settings','GET').then(r=>{if(r&&r.ok)auto.checked=!!r.auto_reply});box.append(el('label',{className:'dsk-auto'},auto,el('span',{textContent:'Автоответ ИИ на простые вопросы'})))}
 root.append(qpane,rpane,cpane);box.append(root);loadQ();
 timer=setInterval(()=>{if(!box.isConnected){clearInterval(timer);return}if(document.hidden)return;loadQ();loadT()},8000)}
async function adminPubs(box){const list=el('div',{className:'admlist'}),msg=el('div',{className:'muted',role:'status'});
 box.append(el('p',{className:'muted',textContent:'Одобренные работы пользователей в «Идеях». «Снять» возвращает работу автору, «Удалить» убирает её из идей навсегда.'}),msg,list);
 const load=async()=>{list.textContent='';msg.textContent='Загрузка…';const d=await adminCall('/api/admin/user-publications','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}
  msg.textContent=(d.items||[]).length?'':'Публикаций пока нет.';tabLabel('pubs','Пользовательские публикации ('+d.total+')');
  (d.items||[]).forEach(t=>{const th=el('div',{className:'admth',role:'button',tabIndex:0,title:'Открыть на весь экран'},t.kind==='video'?el('video',{src:t.media_url,muted:true,preload:'metadata'}):el('img',{src:t.media_url,alt:'',loading:'lazy'}));
   const off=async hard=>{if(!confirm(hard?'Удалить работу из идей навсегда?':'Снять работу с публикации?'))return;const r=await adminCall('/api/admin/user-publications/'+t.id+(hard?'':'/unpublish'),hard?'DELETE':'POST',hard?undefined:'{}');if(r.ok){toast(hard?'Удалено из идей':'Снято с публикации');load()}else toast(r.error||'Не удалось выполнить.')};
   const acts=[['Снять с публикации',()=>off(false)],['🗑 Удалить',()=>off(true)]];
   th.onclick=()=>previewWork(t,th,acts);th.onkeydown=e=>{if(e.key==='Enter')previewWork(t,th,acts)};
   list.append(el('div',{className:'admrow'},th,el('div',{className:'admtx'},el('b',{textContent:t.model+' · '+t.category}),el('div',{className:'muted',textContent:'Автор: '+t.author+' · '+relative(t.created_at)}),el('div',{className:'muted admp',textContent:t.prompt})),
    el('div',{className:'admact'},el('button',{type:'button',className:'btn sm',textContent:'Снять с публикации',onclick:()=>off(false)}),el('button',{type:'button',className:'btn sm',textContent:'🗑 Удалить',onclick:()=>off(true)}))))})};load()}
async function adminLimits(box){const msg=el('div',{className:'muted',role:'status'}),form=el('div',{className:'admform card'});box.append(form,msg);
 const num=(v,min)=>el('input',{type:'number',min:min||0,value:v}),F=(l,n)=>el('label',{className:'admf'},el('span',{textContent:l}),n);
 const d=await adminCall('/api/admin/limits','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}
 const hl=num(d.hourly_limit,100),tr=num(d.topup_rub,0),bu=num(d.daily_budget_usd,0),off=el('input',{type:'checkbox',checked:!!d.limit_disabled}),who=el('input',{type:'text',placeholder:'ID или #WEB-N',maxLength:24});
 const save=async body=>{const r=await adminCall('/api/admin/limits','POST',JSON.stringify(body));msg.textContent=r.ok?'Сохранено.':(r.error||'Не удалось сохранить.');return r};
 form.append(el('h3',{textContent:'Часовой лимит трат'}),F('Базовый лимит (монеток в час)',hl),F('Снимать лимит навсегда после пополнений от (₽)',tr),F('Дневной бюджет провайдеров ($, 0 — выкл.)',bu),
  el('label',{className:'chk2 wide'},off,el('span',{textContent:'Отключить часовой лимит для всех'})),
  el('div',{className:'pact'},el('button',{type:'button',className:'btn sm main',textContent:'Сохранить',onclick:()=>save({hourly_limit:+hl.value,topup_rub:+tr.value,daily_budget_usd:+bu.value,limit_disabled:off.checked})})),
  el('h3',{textContent:'Снять лимит у пользователя'}),F('Аккаунт',who),el('div',{className:'pact'},el('button',{type:'button',className:'btn sm main',textContent:'Снять лимит',onclick:()=>save({exempt_user:who.value,exempt_on:true})}),el('button',{type:'button',className:'btn sm',textContent:'Вернуть лимит',onclick:()=>save({exempt_user:who.value,exempt_on:false})})))}
async function adminPhotoEdit(box){const msg=el('div',{className:'muted',role:'status',textContent:'Загрузка…'}),form=el('div',{className:'admform card'});box.append(form,msg);
 const d=await adminCall('/api/admin/photo-edit','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}msg.textContent='';
 const rows=Object.entries(d.tiers).map(([t,name])=>{const on=el('input',{type:'checkbox',checked:d.enabled.includes(t)}),def=el('input',{type:'radio',name:'pedef',checked:d.default===t});return {t,on,def,node:el('label',{className:'chk2 wide'},on,def,el('span',{textContent:name}))}});
 const save=async()=>{const enabled=rows.filter(r=>r.on.checked).map(r=>r.t),sel=rows.find(r=>r.def.checked);const r=await adminCall('/api/admin/photo-edit','POST',JSON.stringify({enabled,default:sel&&sel.t}));msg.textContent=r.ok?'Сохранено.':(r.error||'Не удалось сохранить.')};
 form.append(el('h3',{textContent:'Модели в «Обработка фото»'}),el('div',{className:'muted',textContent:'Галочка — модель доступна пользователям, точка — модель по умолчанию.'}),...rows.map(r=>r.node),el('div',{className:'pact'},el('button',{type:'button',className:'btn sm main',textContent:'Сохранить',onclick:save})))}
async function adminPricing(box){const msg=el('div',{className:'muted',role:'status',textContent:'Загрузка…'}),head=el('div',{className:'card admrow'}),tbl=el('div',{className:'admtbl',style:'overflow-x:auto;padding:10px 12px;background:rgba(11,17,29,.86);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);border:1px solid rgba(255,255,255,.08);border-radius:18px;font-size:14px'});
 const btn=el('button',{type:'button',className:'btn main',textContent:'Обновить цены по API и курсу ЦБ'}),kieBtn=el('button',{type:'button',className:'btn',textContent:'Включить Kie для всех сопоставленных',title:'Сохранить в БД все известные Kie-маршруты картинок и видео: у этих моделей в списке провайдеров станет доступен Kie. Цены и активный провайдер не меняются.'});
 const fmt=n=>n==null?'—':(Math.abs(n)<1?n.toFixed(4):n.toFixed(2)),when=t=>t?new Date(t*1000).toLocaleString('ru-RU'):'—';
const kieCall=async body=>{const x=await adminCall('/api/admin/pricing/kie-routes','POST',JSON.stringify(body));if(x.ok){draw(x);toast('Kie-маршруты сохранены.')}else toast(x.error||'Не удалось.');return x};
 const draw=d=>{head.textContent='';const au=el('input',{type:'checkbox',checked:!!d.auto_promo,'aria-label':'Авто-активация скидок провайдеров'});au.onchange=async()=>{const x=await adminCall('/api/admin/pricing/promo','POST',JSON.stringify({auto:au.checked}));if(x.ok)draw(x);else toast(x.error||'Не удалось.')};head.append(el('div',{className:'admtx'},el('b',{textContent:'Курс ЦБ: 1 $ = '+d.cbr_usd.toFixed(2)+' ₽'}),el('div',{className:'muted',textContent:'Последняя синхронизация: '+when(d.synced_at)+' · 10 🪙 = 1 ₽'}),el('div',{className:'admprov',role:'list','aria-label':'Провайдеры'},...(d.providers||[]).map(p=>el('span',{className:'tag'+(p.configured?' on':''),role:'listitem',title:p.configured?'Ключ задан'+(p.proxy?'':' · без Xray'):'Ключ не задан: звено пропускается',textContent:(p.configured?'● ':'○ ')+p.label}))),el('div',{className:'muted',textContent:'Сработал fallback: '+((d.fallbacks||{}).total||0)+' за 24 ч'+(Object.keys((d.fallbacks||{}).by_provider||{}).length?' ('+Object.entries(d.fallbacks.by_provider).map(([k,v])=>k+' '+v).join(', ')+')':'')}),
  d.errors&&d.errors.length?el('div',{className:'muted',textContent:'Не удалось обновить (взяты прошлые значения): '+d.errors.join(', ')}):null,el('label',{style:'display:inline-flex;flex-wrap:nowrap;gap:8px;align-items:center;margin-top:6px;cursor:pointer;line-height:1.3'},(au.style.cssText='flex:none;width:18px;height:18px;margin:0;padding:0',au),el('span',{textContent:'Авто-активация скидок провайдеров',style:'white-space:nowrap'}))));
  const t=el('table',{className:'admt',style:'width:100%;border-collapse:collapse;font-size:14px'}),hr=el('tr');['Модель','Провайдер','БД $ / 🪙','Live $ / 🪙','Дрейф','OpenRouter ($)','Fal ($)','Kie ($)','Скидка провайдера'].forEach(h=>hr.append(el('th',{textContent:h,style:'text-align:left;padding:4px 6px;white-space:nowrap;vertical-align:bottom'})));t.append(el('thead',{},hr));
  const td=(v,x)=>el('td',{style:'padding:4px 6px;white-space:nowrap;vertical-align:middle'+(x||'')},v),tb=el('tbody');
  const two=(a,b)=>el('div',{style:'line-height:1.25'},el('div',{textContent:a}),el('small',{className:'muted',textContent:b}));
  const dot=r=>{const fb=r.source==='fallback',c=r.drift?'#ff9f3c':fb?'#d8b341':'#2fd47a';return el('span',{role:'img','aria-label':fb?'Живой цены нет':r.drift?'Дрейф цены':'Живая цена',title:(fb?'Живой цены нет, действует запасная. ':r.drift?'Цена расходится с живым тарифом. ':'Живая цена. ')+(r.source_label||'')+(r.slug?' · '+r.slug:''),style:'display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;flex:none;background:'+c})};
  const choosePrice=(r,label,info)=>new Promise(res=>{const bg=el('div',{role:'dialog','aria-modal':'true','aria-label':'Цена после смены провайдера',style:'position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;padding:16px'}),
   box=el('div',{className:'card',style:'max-width:460px;width:100%;padding:18px;background:var(--bg,#14161c);color:var(--text,#eee);border-radius:16px;display:grid;gap:10px'}),done=v=>{bg.remove();res(v)};
   const fc=v=>v==null?'—':'🪙 '+v;
   box.append(el('h3',{textContent:r.name+' → '+label,style:'margin:0'}),el('div',{className:'muted',textContent:'Сейчас: '+fc(info.current_credits)+(info.pinned?' (цена зафиксирована)':'')+' · при пересчёте по живому тарифу '+label+': '+fc(info.new_credits)+(info.new_usd!=null?' (≈ $'+info.new_usd+')':'')}));
   const keep=el('button',{type:'button',className:'btn sm',textContent:'Оставить цену '+fc(info.current_credits),disabled:!info.keep_allowed,title:info.keep_allowed?'Пользователи платят столько же, маржа выше':'Текущая цена ниже расчётной: не обеспечит целевую маржу',onclick:()=>done('keep')});
   const rec=el('button',{type:'button',className:'btn sm main',textContent:'Пересчитать → '+fc(info.new_credits),disabled:!info.recalc_allowed,title:info.recalc_allowed?'Цена = живой тариф провайдера + целевая маржа':'У провайдера нет живой цены',onclick:()=>done('recalc')});
   box.append(rec,keep,el('button',{type:'button',className:'btn sm',textContent:'Отмена',onclick:()=>done(null)}));
   if(!info.recalc_allowed)box.append(el('div',{className:'muted',textContent:'У выбранного провайдера нет живой цены: пересчёт недоступен.'}));
   bg.onclick=e=>{if(e.target===bg)done(null)};bg.append(box);document.body.append(bg);rec.disabled?keep.focus():rec.focus()});
  const pinBtn=r=>{if(!r.price_pinned)return null;const b=el('button',{type:'button',className:'btn sm admpin',textContent:'📌 '+r.price_pinned+(r.pin_active?' · снять':' · не действует, снять'),title:r.pin_active?'Цена зафиксирована выше расчётной по живому тарифу. Нажмите, чтобы цена снова следовала тарифу и марже.':'Пин ниже расчётной цены и ничего не делает. Нажмите, чтобы убрать.'});
   b.onclick=async()=>{if(!confirm('Снять зафиксированную цену '+r.price_pinned+' 🪙 у «'+r.name+'»? Цена будет считаться по живому тарифу и марже.'))return;b.disabled=true;const x=await adminCall('/api/admin/pricing/unpin','POST',JSON.stringify({key:r.key}));if(x.ok){draw(x);toast('Фиксация цены снята.')}else{toast(x.error||'Не удалось.');b.disabled=false}};return b};
  const kieId=r=>{if(!r.kie_editable)return '';const b=el('button',{type:'button',className:'btn sm',textContent:r.kie_id?'Kie ✓':'Kie id',title:r.kie_id?'Kie model id: '+r.kie_id+' (нажмите, чтобы изменить; пусто — убрать)':'Задать Kie model id, чтобы включить Kie для этой модели',style:'font-size:13px;padding:2px 8px'});
   b.onclick=async()=>{const v=window.prompt('Kie model id для «'+r.name+'» (пусто — убрать маршрут):',r.kie_id||'');if(v===null)return;b.disabled=true;const x=await kieCall({key:r.key,kie_id:v.trim()});if(!x.ok)b.disabled=false};return b};
  const provSel=r=>{const ps=r.providers||[];if(!ps.length)return r.provider;const cur=r.provider_id;
   const sel=el('select',{'aria-label':'Провайдер модели '+r.name,title:'Переключить провайдера генерации без перезапуска'+(r.provider_pinned?' (выбран вручную)':'')+(r.price_pinned?' · цена зафиксирована: 🪙 '+r.price_pinned:''),style:'padding:3px 6px;max-width:170px;font-size:14px;text-overflow:ellipsis'});
   ps.forEach(p=>sel.append(el('option',{value:p.id,textContent:p.label+(p.note?' · '+p.note:''),selected:p.id===cur,disabled:!p.selectable&&p.id!==cur})));
   sel.disabled=ps.filter(p=>p.selectable).length<2;sel.title+=' · по умолчанию: '+((ps.find(p=>p.id===r.provider_default)||{}).label||r.provider_default);
   sel.onchange=async()=>{const to=sel.value,label=(ps.find(p=>p.id===to)||{}).label||to;sel.disabled=true;const back=()=>{sel.value=cur;sel.disabled=false};
    const pv=await adminCall('/api/admin/models/'+encodeURIComponent(r.key)+'/provider','POST',JSON.stringify({provider:to,preview:true}));
    if(!pv.ok){toast(pv.error||'Не удалось.');back();return}
    const mode=await choosePrice(r,label,pv.preview);if(!mode){back();return}
    const x=await adminCall('/api/admin/models/'+encodeURIComponent(r.key)+'/provider','POST',JSON.stringify({provider:to,price_mode:mode}));
    if(x.ok)draw(x);else{toast(x.error||'Не удалось.');back()}};return sel};
  d.rows.forEach(r=>{const tr=el('tr',{style:r.drift?'background:rgba(255,160,60,.18)':''}),dr=r.drift_pct==null?'—':(r.drift_pct>0?'+':'')+r.drift_pct+'%';
   tr.append(td(el('div',{style:'white-space:normal;max-width:210px;line-height:1.25'},el('div',{style:'display:flex;align-items:center'},dot(r),el('span',{textContent:r.name,title:r.name})),pinBtn(r),el('button',{type:'button',className:'btn sm admchain',textContent:'Цепочка: '+(r.chain_label||'—'),title:'Первый — основной, остальные подключаются при сбое. Нажмите, чтобы изменить',onclick:async()=>{const v=window.prompt('Цепочка провайдеров для «'+r.name+'» через запятую (openrouter, deepseek, requesty, proxyapi, kie, fal; пусто — по умолчанию):',(r.chain||[]).join(', '));if(v===null)return;const x=await adminCall('/api/admin/models/'+encodeURIComponent(r.key)+'/chain','POST',JSON.stringify({chain:v.split(',').map(t=>t.trim().toLowerCase()).filter(Boolean)}));if(x.ok)draw(x);else toast(x.error||'Не удалось.')}}),el('small',{className:'muted',textContent:'Модель: '+(r.slug||'—')+(r.tier_hidden?' · 1K/2K/4K скрыты: нет Kie-маршрута':'')})),''),td(el('div',{style:'display:flex;gap:6px;align-items:center'},provSel(r),kieId(r))),td(two(fmt(r.db_usd),r.db_credits==null?'—':'🪙 '+r.db_credits)),td(two(fmt(r.live_usd),r.live_credits==null?'—':'🪙 '+r.live_credits)),td(dr,r.drift?';font-weight:700':''));
   ['openrouter','fal','kie'].forEach(p=>{const v=r[p+'_usd'],best=v!=null&&r.cheapest===p,c=td(v==null?'—':fmt(v),best?';color:#2fd47a;font-weight:700':'');if(best&&r.savings_pct>0)c.append(el('small',{textContent:' −'+r.savings_pct+'% к '+r.provider,title:'Дешевле активного провайдера ('+r.provider+')'}));if(v!=null&&r.provider.toLowerCase()===p)c.title='Активный провайдер (по нему считается маржа)';tr.append(c)});
   const c=el('td',{style:'padding:4px 6px;white-space:normal;min-width:170px;max-width:240px;vertical-align:middle;line-height:1.3'});
   if(r.promo_pct>0){const std=r.standard_credits,pr=r.promo_credits,on=r.promo_active,b=el('button',{type:'button',className:'btn sm'+(on?' main':''),textContent:on?'Скрыть скидку':'Показать скидку',onclick:async e=>{e.currentTarget.disabled=true;const x=await adminCall('/api/admin/pricing/promo','POST',JSON.stringify({key:r.key,active:!on}));if(x.ok)draw(x);else toast(x.error||'Не удалось.')}});
    b.textContent=on?'Скрыть':'Показать';b.title=on?'Скрыть скидку провайдера':'Показать скидку провайдера';b.style.marginTop='4px';
    c.append(el('div',{},el('b',{textContent:'🔥 -'+r.promo_pct+'% '}),el('span',{className:'muted',textContent:'🪙 '+std+' → '+pr})),b)}
   tr.append(c);tb.append(tr)});t.append(tb);tbl.textContent='';tbl.append(t);msg.textContent='Подсветка — цена в 🪙 расходится с пересчётом по живым тарифам на 5% и больше. Цена и права на баланс считаются на сервере.'};
 const load=async(sync)=>{btn.disabled=true;msg.textContent=sync?'Обновляем…':'Загрузка…';const d=await adminCall(sync?'/api/admin/pricing/sync':'/api/admin/pricing',sync?'POST':'GET',sync?'{}':undefined);btn.disabled=false;if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}draw(d)};
 btn.onclick=()=>load(true);kieBtn.onclick=async()=>{kieBtn.disabled=true;await kieCall({enable_all:true});kieBtn.disabled=false};box.append(el('div',{className:'admtools'},btn,kieBtn),head,msg,tbl);adminPriceTest(box);await load(false)}
async function adminPriceTest(box){const form=el('div',{className:'admform card'}),stats=el('div',{className:'admfsum'}),msg=el('div',{className:'muted',role:'status'});box.append(form,stats,msg);
 const F=(l,n)=>el('label',{className:'admf'},el('span',{textContent:l}),n);
 const draw=d=>{form.textContent='';stats.textContent='';const e=d.experiment||{id:'kie-img-1',active:false,keys:[],arms:d.defaults},id=el('input',{type:'text',value:e.id,maxLength:32,'aria-label':'Идентификатор теста'}),on=el('input',{type:'checkbox',checked:!!e.active}),
   am={};['A','B','C'].forEach(k=>{am[k]=el('input',{type:'number',min:0.4,max:0.9,step:0.01,value:e.arms[k],'aria-label':'Маржа когорты '+k})});
  const ml=el('div',{className:'chips'});const sel=new Set(e.keys);
  d.models.forEach(m=>{const c=el('input',{type:'checkbox',checked:sel.has(m.key)});c.onchange=()=>{c.checked?sel.add(m.key):sel.delete(m.key)};ml.append(el('label',{className:'chk2'},c,el('span',{textContent:m.name+(m.kie?'':' (сейчас не через Kie)')})))});
  const save=async body=>{const r=await adminCall('/api/admin/price-experiment','POST',JSON.stringify(body));if(r.ok){draw(r);msg.textContent='Сохранено.'}else msg.textContent=r.error||'Не удалось сохранить.'};
  form.append(el('h3',{textContent:'A/B-тест цен (картинки через Kie.ai)'}),el('div',{className:'muted',textContent:'Когорта = хэш(тест, user_id) по трём группам. Меняется только целевая маржа формулы; цена в каталоге и в списании одна и та же. Учитываются только модели, которые сейчас идут через Kie.'}),
   F('ID теста',id),F('Маржа A (контроль)',am.A),F('Маржа B',am.B),F('Маржа C',am.C),el('div',{className:'muted',textContent:'Модели:'}),ml,
   el('label',{className:'chk2 wide'},on,el('span',{textContent:'Тест включён'})),
   el('div',{className:'pact'},el('button',{type:'button',className:'btn sm main',textContent:'Сохранить',onclick:()=>save({id:id.value.trim(),active:on.checked,keys:[...sel],arms:{A:am.A.value,B:am.B.value,C:am.C.value}})}),
    d.experiment?el('button',{type:'button',className:'btn sm',textContent:'Удалить тест',onclick:()=>{if(confirm('Удалить тест? Цены вернутся к обычным.'))save({delete:true})}}):null));
  const st=d.stats||{};['A','B','C'].forEach(k=>{const r=st[k]||{},seen=r.seen_users||0,buy=r.buyers||0;
   stats.append(el('div',{className:'card admrow'},el('div',{className:'admtx'},el('b',{textContent:'Когорта '+k+(e.arms[k]?' · маржа '+e.arms[k]:'')}),
    el('div',{className:'muted',textContent:'Увидели цену: '+seen+' · начали генерацию: '+(r.job_users||0)+' · купили: '+buy+(seen?' (конверсия '+(100*buy/seen).toFixed(1)+'%)':'')}),
    el('div',{className:'muted',textContent:'Оплаченных генераций: '+(r.paid_jobs||0)+' · выручка '+(r.coins||0)+' 🪙 · ARPU '+(seen?((r.coins||0)/seen).toFixed(1):'—')+' 🪙 · расход провайдера $'+(r.api_usd||0).toFixed(2)}))))})};
 const d=await adminCall('/api/admin/price-experiment','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить тест цен.';return}draw(d)}
// Rolling read-only settlement watchdog. The 60s poll stops when its tab is removed.
async function adminFundsRefusals(box){const card=el('section',{className:'card admch'}),msg=el('div',{className:'muted',role:'status'}),host=el('div',{}),btn=el('button',{className:'btn sm',type:'button',textContent:'Обновить'});
 const when=s=>new Date(s).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
 function table(heads,rows){const head=el('tr',{},...heads.map(t=>el('th',{textContent:t}))),body=el('tbody',{});rows.forEach(r=>body.append(el('tr',{},...r.map(c=>el('td',{},c)))));return el('table',{},el('thead',{},head),body)}
 function draw(d){host.replaceChildren();
  host.append(el('b',{textContent:'По моделям'}),table(['Модель','Человек','Попыток','Не хватало (медиана), монет','Потом пополнили'],(d.summary||[]).map(s=>[s.model,String(s.users),String(s.attempts),String(s.median_short),String(s.paid_users)])),
   el('b',{textContent:'Последние отказы'}),table(['Когда','Кто','Модель','Нужно / было','Запрос','Попыток','Пополнил'],(d.items||[]).map(r=>[when(r.last_at),r.author,r.model,r.need+' / '+r.have,el('span',{textContent:r.prompt||'—',title:r.prompt}),String(r.attempts),el('span',{className:'tag',textContent:r.paid_after?'● да':'○ нет'})])))}
 async function load(){btn.disabled=true;msg.textContent='Загрузка…';const d=await adminCall('/api/admin/funds-refusals','GET');btn.disabled=false;
  if(d.ok){draw(d);msg.textContent=(d.items||[]).length?'Хранится 30 дней. Одна строка на человека, модель и час; «Попыток» — повторы в этот час. Текст запроса обрезан до 500 символов.':'Пока отказов нет.'}else msg.textContent=d.error||'Не удалось загрузить отказы.'}
 btn.onclick=load;card.append(el('div',{className:'admtools'},el('b',{textContent:'Отказы по деньгам'}),btn),host,msg);box.append(card);load()}
async function adminBalances(box){const card=el('section',{className:'card admch'}),msg=el('div',{className:'muted',role:'status'}),host=el('div',{}),btn=el('button',{className:'btn sm',type:'button',textContent:'Обновить сейчас'});
 const ST={ok:'OK',low:'Низкий',na:'N/A',nokey:'нет ключа',error:'ошибка'};
 function draw(d){host.replaceChildren();const head=el('tr',{},...['Провайдер','Баланс','Порог','Статус'].map(t=>el('th',{textContent:t}))),body=el('tbody',{});
  (d.providers||[]).forEach(r=>body.append(el('tr',{},el('td',{textContent:r.label}),el('td',{textContent:r.balance_usd==null?'—':'$'+r.balance_usd.toFixed(2)}),el('td',{textContent:r.status==='na'||r.status==='nokey'?'—':'$'+r.threshold_usd.toFixed(2)}),el('td',{},el('span',{className:'tag',textContent:(r.status==='ok'?'● ':r.status==='low'?'▼ ':'○ ')+(ST[r.status]||r.status)})))));
  host.append(el('table',{},el('thead',{},head),body))}
 async function load(force){btn.disabled=true;msg.textContent='Загрузка…';const d=await adminCall('/api/admin/provider-balances'+(force?'?refresh=1':''),'GET');btn.disabled=false;
  if(d.ok){draw(d);msg.textContent='N/A — у провайдера нет публичного API баланса. Алерт в Telegram — раз в 6 часов на провайдера.'}else msg.textContent=d.error||'Не удалось загрузить балансы.'}
 btn.onclick=()=>load(true);card.append(el('div',{className:'admtools'},el('b',{textContent:'Балансы провайдеров'}),btn),host,msg);box.append(card);load(false)}
function adminMarginWatchdog(box){
 const card=el('section',{className:'card admaudit'}),tools=el('div',{className:'admtools'}),
  periods=el('div',{className:'vseg',role:'group','aria-label':'Период контроля маржи'}),
  filters=el('div',{className:'vseg',role:'group','aria-label':'Фильтр операций'}),
  kpis=el('div',{className:'admaudit-kpis'}),marks=el('div',{className:'admact'}),
  msg=el('div',{className:'muted admaudit-time',role:'status','aria-live':'polite'}),
  tableHost=el('div',{className:'admtt',tabIndex:0,'aria-label':'Последние расчёты маржи'});
 let period='1h',only='1',timer=null,seq=0;
 const toggle=(group,values,selected,onPick)=>values.forEach(([key,label])=>{
  const b=el('button',{type:'button',className:'vseg-b'+(key===selected?' on':''),'aria-pressed':String(key===selected),textContent:label});
  b.onclick=()=>{group.querySelectorAll('button').forEach(x=>{x.classList.toggle('on',x===b);x.setAttribute('aria-pressed',String(x===b))});onPick(key);load()};group.append(b);
 });
 toggle(periods,[['1h','1 час'],['24h','24 часа']],period,k=>period=k);
 toggle(filters,[['1','Только аномалии'],['0','Все последние 50']],only,k=>only=k);
 const refresh=el('button',{type:'button',className:'btn sm',textContent:'Обновить',onclick:()=>load()});
 tools.append(periods,filters,refresh);
 card.append(el('h3',{textContent:'Контроль маржи (1ч / 24ч)'}),tools,kpis,marks,msg,tableHost,
  el('p',{className:'muted',textContent:'Номинал списаний, включая бонусы, а не денежная выручка. Net учитывает расчётные 12,5% комиссии пополнения; не фактические комиссии или прибыль бизнеса. Оценочную себестоимость и неизвестную цену показываем отдельно.'}));
 box.append(card);
 const nf=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2}),
  usdFmt=new Intl.NumberFormat('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:6}),
  dateFmt=new Intl.DateTimeFormat('ru-RU',{dateStyle:'short',timeStyle:'short',timeZone:'Europe/Moscow'}),
  num=v=>v==null?'Нет данных':nf.format(v),rub=v=>v==null?'Нет данных':num(v)+' ₽',
  usd=v=>v==null?'Нет данных':'$'+usdFmt.format(v),pct=v=>v==null?'Нет данных':num(v)+'%',
  labels={loss:'Убыток',low_margin:'Низкая маржа',missing_cost:'Нет себестоимости',settlement_mismatch:'Расхождение списания'};
 const metric=(t,v,note)=>kpis.append(el('div',{className:'admaudit-kpi'},el('small',{className:'muted',textContent:t}),el('b',{textContent:v}),...(note?[el('small',{className:'muted',textContent:note})]:[])));
 const badge=(flag,count)=>el('span',{className:'tag '+flag,textContent:(labels[flag]||'Аномалия')+': '+count});
 function render(d){
  const s=d.summary;
  kpis.replaceChildren();marks.replaceChildren();tableHost.replaceChildren();
  metric('Операции',num(s.total_requests));
  metric('Списания, номинал',rub(s.revenue_rub),num(s.credits_charged)+' 🪙');
  metric('Расход API',s.api_cost_rub==null?'Нет данных':rub(s.api_cost_rub),
   s.unknown_cost_count?'Известно '+rub(s.known_api_cost_rub)+' · без цены: '+s.unknown_cost_count:
   'Факт '+rub(s.actual_api_cost_rub)+' · оценка '+rub(s.estimated_api_cost_rub));
  metric(s.estimated_cost_count?'Gross-маржа (с оценками)':'Gross-маржа',pct(s.gross_margin_pct),
   'Порог контроля '+pct(d.low_margin_threshold_pct));
  metric('Net-маржа (расчётная)',pct(s.net_margin_pct));
  metric('Net-результат (расчётный)',rub(s.net_profit_rub));
  marks.append(el('span',{className:'tag',textContent:'Аномалий: '+s.anomaly_count}),badge('loss',s.loss_count),
   badge('low_margin',s.low_margin_count),badge('missing_cost',s.missing_cost_count));
  if(s.settlement_mismatch_count)marks.append(badge('settlement_mismatch',s.settlement_mismatch_count));
  msg.textContent='На '+dateFmt.format(new Date(d.to))+' МСК · курс '+num(d.usd_rub)+' ₽/$ · '+d.credit_rub+' ₽/🪙 · обновление каждую минуту. Флаги могут пересекаться.';
  if(!d.rows.length){tableHost.append(el('p',{className:'muted',textContent:s.total_requests?'Аномалий по выбранному фильтру нет.':'Нет завершённых списаний за этот период.'}));return}
  const head=el('tr',{},...['Время (МСК)','Модель','Провайдер','🪙 / ₽','$ / ₽','Gross / Net %','Net ₽','Статус','Job / Ledger ID'].map(t=>el('th',{scope:'col',textContent:t})));
  const body=el('tbody');
  for(const r of d.rows){
   const flags=r.anomalies||[],cls=flags.includes('loss')?'admaudit-loss':flags.includes('low_margin')?'admaudit-low':flags.length?'admaudit-unknown':'';
   const flagCell=el('td',{},...flags.map(f=>el('span',{className:'tag '+f,textContent:labels[f]||'Аномалия'})));
   if(!flags.length)flagCell.textContent='—';
   const id=r.job_id||('ledger #'+r.ledger_id);
   body.append(el('tr',{className:cls},
    el('td',{textContent:dateFmt.format(new Date(r.observed_at))+(r.source==='ledger'?' (резерв)':'')}),
    el('td',{textContent:r.model||'Не определена'}),el('td',{textContent:r.provider_used||'Не определён'}),
    el('td',{textContent:num(r.credits_charged)+' / '+rub(r.revenue_rub)}),
    el('td',{textContent:usd(r.api_usd)+' / '+rub(r.api_cost_rub)+(r.api_usd_estimated?' (оценка)':'')}),
    el('td',{textContent:pct(r.gross_margin_pct)+' / '+pct(r.net_margin_pct)}),
    el('td',{textContent:rub(r.net_profit_rub)}),flagCell,el('td',{},el('code',{textContent:id}))));
  }
  tableHost.append(el('table',{},el('thead',{},head),body));
 }
 async function load(){
  clearTimeout(timer);
  if(!card.isConnected)return;
  const current=++seq;
  if(document.hidden){timer=setTimeout(load,60000);return}
  refresh.disabled=true;
  msg.textContent='Загрузка статистики…';
  // Keep the summary and rows consistent with the currently selected filter.
  kpis.replaceChildren();marks.replaceChildren();tableHost.replaceChildren();
  const d=await adminCall('/api/admin/margin-audit?window='+period+'&only_anomalies='+only,'GET');
  if(current!==seq||!card.isConnected)return;
  refresh.disabled=false;
  if(d.ok&&d.summary&&Array.isArray(d.rows))render(d);
  else msg.textContent=d.error||'Не удалось загрузить контроль маржи.';
  timer=setTimeout(load,60000);
 }
 load();
}
async function adminFinance(box){adminMarginWatchdog(box);const out=el('div',{className:'admfin'}),sums=el('div',{className:'admfsum'}),main=el('div',{className:'admfmain'}),msg=el('div',{className:'muted',role:'status',textContent:'Загрузка…'});
 const iso=t=>new Date(t).toISOString().slice(0,10),from=el('input',{type:'date',value:iso(Date.now()-29*864e5),'aria-label':'С даты'}),to=el('input',{type:'date',value:iso(Date.now()),'aria-label':'По дату'});
 const csv=el('button',{className:'btn',type:'button',textContent:'Скачать отчёт (CSV)'});csv.onclick=()=>{if(!from.value||!to.value||from.value>to.value){msg.textContent='Укажите корректный период.';return}location.href='/api/admin/finance-report.csv?from='+from.value+'&to='+to.value};
 out.append(sums,main);box.append(el('div',{className:'admtools admper'},el('span',{className:'muted',textContent:'Период:'}),from,to,csv),msg,out);
 const d=await adminCall('/api/admin/finance','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}msg.textContent='$ — фактический расход провайдеров по данным ответа; «оценка» — расчётная цена модели, когда провайдер не вернул стоимость.';
 const row=(t,x)=>sums.append(el('div',{className:'card admrow'},el('div',{className:'admtx'},el('b',{textContent:t}),el('div',{className:'muted',textContent:'OpenRouter $'+x.openrouter_usd.toFixed(2)+' · fal.ai $'+x.fal_usd.toFixed(2)+' · Kie.ai $'+(x.kie_usd||0).toFixed(2)+' · всего $'+x.total_usd.toFixed(2)+(x.estimated_usd?' (из них оценка $'+x.estimated_usd.toFixed(2)+')':'')}),
  el('div',{className:'muted',textContent:'Списано монеток: '+x.spent_credits+' · расчётная маржа $'+x.margin_usd.toFixed(2)+(x.topup_stars!=null?' · поступления '+x.topup_stars+' ⭐ (~'+Math.round(x.topup_rub)+' ₽)':'')}))));
 row('Сегодня (МСК)',d.today);row('За всё время',d.all_time);
 if(Array.isArray(d.series)&&d.series.length||Array.isArray(d.models)&&d.models.length){main.append(admSeriesChart(d.series||[]),admModelRank(d.models||[]))}}
// dependency-free SVG charts (theme-aware: only CSS variables); redrawn when the container width changes
const SVGNS='http://www.w3.org/2000/svg',C_OR='var(--copper)',C_FAL='var(--accent2,#6aa8ff)',C_KIE='var(--ok,#5ec27a)',C_MG='var(--copper2)';
function sv(tag,a,...k){const n=document.createElementNS(SVGNS,tag);for(const q in a||{})n.setAttribute(q,a[q]);k.forEach(c=>n.append(c));return n}
function admTip(){let t=document.querySelector('.admtip');if(!t){t=el('div',{className:'admtip',hidden:true,role:'tooltip'});document.body.append(t)}return t}
function admHover(n,text){const t=admTip(),show=e=>{t.textContent=text;t.hidden=false;const x=(e.clientX||n.getBoundingClientRect().left),y=(e.clientY||n.getBoundingClientRect().top);t.style.left=Math.max(4,Math.min(innerWidth-250,x+12))+'px';t.style.top=Math.max(4,y-48)+'px'};
 n.addEventListener('pointerenter',show);n.addEventListener('pointermove',show);n.addEventListener('pointerdown',show);n.addEventListener('pointerleave',()=>{t.hidden=true});n.append(sv('title',{},document.createTextNode(text)))}
function admSeriesChart(series){const box=el('section',{className:'card admch'}),host=el('div',{});
 box.append(el('h3',{textContent:'Расходы по провайдерам и маржа по дням, $'}),el('div',{className:'admlg'},el('span',{},el('i',{style:'background:'+C_OR}),'OpenRouter'),el('span',{},el('i',{style:'background:'+C_FAL}),'fal.ai'),el('span',{},el('i',{style:'background:'+C_KIE}),'Kie.ai'),el('span',{},el('i',{style:'background:'+C_MG}),'Расчётная маржа')),host);
 const draw=()=>{host.textContent='';if(!series.length){host.append(el('div',{className:'muted',textContent:'Пока нет данных за последние дни.'}));return}
  const W=Math.max(280,Math.floor(host.clientWidth||box.clientWidth-24)),H=W<480?200:260,L=40,R=8,T=10,B=26,pw=W-L-R,ph=H-T-B,n=series.length,
   vals=series.flatMap(d=>[(d.openrouter_usd||0)+(d.fal_usd||0)+(d.kie_usd||0),d.margin_usd||0]),mx=Math.max(0.01,...vals),mn=Math.min(0,...vals),rg=mx-mn,y=v=>T+ph*(1-(v-mn)/rg),bw=Math.max(4,Math.min(34,pw/n*0.6)),x=i=>L+pw/n*(i+.5);
  const svg=sv('svg',{viewBox:'0 0 '+W+' '+H,role:'img','aria-label':'Столбцы расходов OpenRouter и fal.ai по дням и линия расчётной маржи, доллары'},sv('title',{},document.createTextNode('Расходы по провайдерам и маржа по дням')));
  for(let k=0;k<=4;k++){const v=mn+rg*k/4,yy=y(v);svg.append(sv('line',{x1:L,x2:W-R,y1:yy,y2:yy,class:'gl'}),(()=>{const t=sv('text',{x:L-5,y:yy+4,'text-anchor':'end'});t.textContent='$'+(rg<5?v.toFixed(2):v.toFixed(0));return t})())}
  const step=Math.ceil(n/(W<480?5:10)),pts=[];
  series.forEach((d,i)=>{const o=d.openrouter_usd||0,f=d.fal_usd||0,k=d.kie_usd||0,tip=d.day+'\nOpenRouter $'+o.toFixed(2)+'\nfal.ai $'+f.toFixed(2)+'\nKie.ai $'+k.toFixed(2)+'\nМаржа $'+(d.margin_usd||0).toFixed(2)+(d.spent_credits!=null?'\nСписано '+d.spent_credits+' 🪙':'');
   const g=sv('g',{class:'bar',tabindex:0}),y0=y(0),yo=y(o),yf=y(o+f),yk=y(o+f+k);
   g.append(sv('rect',{x:x(i)-pw/n/2,y:T,width:pw/n,height:ph,fill:'transparent'}),sv('rect',{x:x(i)-bw/2,y:Math.min(y0,yo),width:bw,height:Math.max(0,Math.abs(y0-yo)),fill:C_OR,rx:2}),sv('rect',{x:x(i)-bw/2,y:Math.min(yo,yf),width:bw,height:Math.max(0,Math.abs(yo-yf)),fill:C_FAL,rx:2}),sv('rect',{x:x(i)-bw/2,y:Math.min(yf,yk),width:bw,height:Math.max(0,Math.abs(yf-yk)),fill:C_KIE,rx:2}));
   admHover(g,tip);svg.append(g);pts.push(x(i)+','+y(d.margin_usd||0));
   if(i%step===0){const t=sv('text',{x:x(i),y:H-8,'text-anchor':'middle'});t.textContent=String(d.day).slice(5);svg.append(t)}});
  svg.append(sv('polyline',{points:pts.join(' '),fill:'none',stroke:C_MG,'stroke-width':2,'stroke-linejoin':'round','pointer-events':'none'}));
  series.forEach((d,i)=>svg.append(sv('circle',{cx:x(i),cy:y(d.margin_usd||0),r:3,fill:C_MG,'pointer-events':'none'})));host.append(svg)};
 let last=0;if(window.ResizeObserver)new ResizeObserver(()=>{const w=Math.round(host.clientWidth);if(w&&w!==last){last=w;draw()}}).observe(host);setTimeout(draw,0);return box}
function admModelRank(models){const box=el('section',{className:'card admch'}),list=el('div',{className:'admrk'});
 box.append(el('h3',{textContent:'Топ нейросетей по расходам за 30 дней'}),list);
 if(!models.length){list.append(el('div',{className:'muted',textContent:'Пока нет данных по моделям.'}));return box}
 const mx=Math.max(0.0001,...models.map(m=>m.usd||0));
 models.forEach(m=>{const c=m.provider==='openrouter'?C_OR:m.provider==='kie'?C_KIE:C_FAL,tip=m.name+' ('+(m.provider==='openrouter'?'OpenRouter':m.provider==='kie'?'Kie.ai':'fal.ai')+')\n$'+(m.usd||0).toFixed(2)+' · '+(m.credits||0)+' 🪙';
  const bar=el('div',{className:'tr',role:'img','aria-label':tip.replace(/\n/g,', ')},el('b',{style:'width:'+Math.max(1,(m.usd||0)/mx*100)+'%;background:'+c}));bar.title=tip;
  list.append(el('div',{className:'nm',textContent:m.name||m.model,title:m.name||m.model}),bar,el('div',{className:'vl',textContent:'$'+(m.usd||0).toFixed(2)+' · '+(m.credits||0)+' 🪙'}))});return box}
// «Статистика тем оформления»: per-theme funnel + the A/B auto-split switch (server decides who sees which theme)
const THEME_NAMES=[['default','Классика'],['burgundy','Бургунди'],['emerald','Изумруд'],['sapphire','Сапфир'],['ruby','Рубин'],['orchid','Орхидея'],['indigo','Индиго'],['platinum','Платина'],['titanium','Titanium'],['crimson','Crimson'],['aqua','Aqua'],['amethyst','Amethyst']];
async function adminThemes(box){const msg=el('div',{className:'muted',role:'status',textContent:'Загрузка…'}),wrap=el('div',{className:'card admch'}),tb=el('div',{className:'admtt'});box.append(msg,wrap);
 const d=await adminCall('/api/admin/theme-stats','GET');if(!d.ok){msg.textContent=d.error||'Не удалось загрузить.';return}msg.textContent='';
 const pc=v=>(v*100).toFixed(1)+'%',tot=d.totals||{},rows=THEME_NAMES.map(([k,t])=>{const x=tot[k]||{},v=x.views||0,r=x.registrations||0,p=x.paid_users||0;
  return[t,v,x.switches||0,r,x.reg_rate!=null?x.reg_rate:(v?r/v:0),p,x.pay_rate!=null?x.pay_rate:(r?p/r:0),Math.round(x.revenue_rub||0)]});
 const tbl=el('table',{},el('thead',{},el('tr',{},...['Тема','Просмотры','Переключения','Регистрации','Конв. в рег.','Оплатили','Конв. в оплату','Выручка ₽'].map(h=>el('th',{scope:'col',textContent:h})))),
  el('tbody',{},...rows.map(r=>el('tr',{},...r.map((c,i)=>el(i?'td':'th',{scope:i?undefined:'row',textContent:i===4||i===6?pc(c):i===7?c.toLocaleString('ru-RU'):String(c)}))))));
 tb.append(tbl);
 const sw=el('input',{type:'checkbox',checked:!!d.auto_split,'aria-label':'Авто-сплит A/B тем для новых посетителей'}),lab=el('label',{className:'chk2'},sw,el('span',{textContent:'Авто-сплит A/B тем для новых посетителей'})),st=el('div',{className:'muted',role:'status'});
 sw.onchange=async()=>{sw.disabled=true;const want=sw.checked,r=await adminCall('/api/admin/theme-split','POST',JSON.stringify({enabled:want}));sw.disabled=false;
  if(r.ok){sw.checked=!!r.auto_split;st.textContent=r.auto_split?'Сплит включён.':'Сплит выключен.'}else{sw.checked=!want;st.textContent=r.error||'Не удалось сохранить.'}};
 const gsel=el('select',{'aria-label':'Фоновое свечение сайта'},el('option',{value:'ribbons',textContent:'Светящиеся 3D-ленты'}),el('option',{value:'classic',textContent:'Классическое облако'})),gst=el('div',{className:'muted',role:'status'});
 gsel.value=d.glow==='classic'?'classic':'ribbons';
 gsel.onchange=async()=>{gsel.disabled=true;const want=gsel.value,r=await adminCall('/api/admin/bg-glow','POST',JSON.stringify({glow:want}));gsel.disabled=false;
  if(r.ok){gsel.value=r.glow;gst.textContent='Сохранено. Посетители увидят новый фон в течение минуты.';try{localStorage.setItem('gs_glow',r.glow);document.documentElement.setAttribute('data-glow',r.glow)}catch(e){}}else{gsel.value=want==='classic'?'ribbons':'classic';gst.textContent=r.error||'Не удалось сохранить.'}};
 const glab=el('label',{className:'chk2'},el('span',{textContent:'Фоновое свечение сайта'}),gsel);
 wrap.append(el('h3',{textContent:'Статистика тем оформления'}),tb,lab,el('div',{className:'muted',textContent:'Когда выключено, все видят «Платина». Когда включено, новые посетители без сохранённой темы делятся поровну между 4 группами: «Платина» (контроль) и 3 темы текущей недели. Каждую неделю набор из 3 тем меняется, за ~4 недели проходят все темы.'}),st,glab,gst)}
// hooks used by the Trends page: extra actions for staff on a card and in its viewer
function trendStaffActs(t,card){const gone=()=>{if(card)card.remove();closeTrendLightbox(true)};
 if(t.source==='user'){const g=t.gid||String(t.id).replace(/^u:/,'');return[['Снять с публикации',async()=>{if(!confirm('Снять работу с публикации?'))return;const r=await adminCall('/api/admin/user-publications/'+g+'/unpublish','POST','{}');r.ok?(gone(),toast('Снято с публикации')):toast(r.error||'Не удалось.')}],
  ['🗑 Удалить из идей',async()=>{if(!confirm('Удалить работу из идей навсегда?'))return;const r=await adminCall('/api/admin/user-publications/'+g,'DELETE');r.ok?(gone(),toast('Удалено из идей')):toast(r.error||'Не удалось.')}]]}
 if(!/^\d+$/.test(String(t.id)))return[];
 return[['Снять с публикации',async()=>{if(!confirm('Снять карточку «'+t.title+'» с публикации?'))return;const fd=new FormData();fd.append('enabled','0');const r=await adminCall('/api/admin/site-trends/'+t.id,'PUT',fd);r.ok?(gone(),toast('Карточка снята с публикации')):toast(r.error||'Не удалось.')}],
  ['🗑 Удалить из идей',async()=>{if(!confirm('Удалить карточку «'+t.title+'» навсегда?'))return;const r=await adminCall('/api/admin/site-trends/'+t.id,'DELETE');r.ok?(gone(),toast('Карточка удалена')):toast(r.error||'Не удалось.')}]]}
if(!(state.user&&state.user.support_only)){PNL.cardMenu=(t,card)=>[['Изменить / Редактировать',()=>{location.hash='#admin'}],...trendStaffActs(t,card)];
PNL.lbActs=(t,card)=>trendStaffActs(t,card);}
async function adminCompetitors(box){
 if(!document.getElementById('cmp-css')){const st=document.createElement('style');st.id='cmp-css';st.textContent='.admcmp{overflow-x:auto;padding:10px 12px;background:rgba(11,17,29,.86);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);border:1px solid rgba(255,255,255,.08);border-radius:18px;font-size:14px}.admcmp table{border-collapse:collapse;width:100%}.admcmp th,.admcmp td{padding:6px 8px;text-align:left;white-space:nowrap;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}.admcmp input.num{width:84px;min-width:0;padding:6px 8px;font-size:14px}.admcmp .cmp-bad{color:#ff8a80}.admcmp .cmp-ok{color:#2fd47a}.admcmp .cmp-promo{color:var(--copper2)}.admcmpbar{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}.admcmpbar label{display:flex;flex-direction:column;gap:4px;font-size:13px}';document.head.append(st)}
 const SRC=[['gptunnel','GPTunneL ₽'],['syntx','Syntx ₽'],['24ai','24AI ₽'],['chad','chad / BotHub ₽'],['proxyapi','ProxyAPI ₽']],CHECK_AT=0.875;
 const msg=el('div',{className:'muted',role:'status',textContent:'Загрузка…'}),info=el('div',{className:'muted'}),wrap=el('div',{className:'admcmp'});
 const inp=(v,w)=>el('input',{type:'number',min:'0',step:'any',value:v,className:'num','aria-label':w});
 const cac=inp('0','Target CAC, ₽'),und=inp('0','Скидка к рынку, %'),opp=inp('','Заказов на плательщика');
 const lab=(t,i)=>el('label',{},el('span',{textContent:t}),i);
 const go=el('button',{type:'button',className:'btn',textContent:'Пересчитать'}),scr=el('button',{type:'button',className:'btn',textContent:'Обновить парсер'}),app=el('button',{type:'button',className:'btn main',textContent:'Применить выбранные',disabled:true});
 const edited={},live=new Map(),f1=n=>n==null||!isFinite(n)?'—':n.toFixed(1),pct=n=>n==null||!isFinite(n)?'—':(n>0?'+':'')+n.toFixed(1)+'%';
 let data=null;
 const calc=r=>{const o=live.get(r.key),c=Math.round(Number(o.inp.value)),cr=data.credit_rub,rev=c*cr,ok=Number.isInteger(c)&&c>0,R=data.rules||{},CHK=R.net_factor||CHECK_AT,MING=R.min_gross_pct==null?50:R.min_gross_pct,MAXR=R.max_raise||3;
  const gross=ok?(rev-r.api_rub)/rev*100:null,net=ok?(rev*CHK-r.api_rub)/(rev*CHK)*100:null,unit=ok?rev/r.units:null;
  let st='ok',txt='OK';if(!ok){st='bad';txt='Введите цену'}else if(c<r.floor||gross<MING){st='bad';txt='Ниже пола '+r.floor}else if(c>r.current*MAXR){st='bad';txt='Больше '+MAXR+'× текущей'}
  o.d.textContent=pct(ok?(c/r.current-1)*100:null);o.m.textContent=r.market_rub&&ok?pct((unit/r.market_rub-1)*100):'—';o.g.textContent=f1(gross)+' / '+f1(net);
  o.s.textContent=txt;o.s.className=st==='ok'?'cmp-ok':'cmp-bad';o.ok=st==='ok'&&c!==r.current;o.pick.disabled=!o.ok;if(!o.ok)o.pick.checked=false;edited[r.key]=c;sync()};
 const remarket=r=>{const o=live.get(r.key),was=r.recommended,u=Number(und.value)||0,mk=r.market_rub;let t=r.formula+(r.cac_load||0);r.market_cr=mk?Math.ceil(mk*r.units*(1-u/100)/data.credit_rub):null;if(r.market_cr!=null)t=Math.min(t,r.market_cr);
  r.recommended=Math.max(r.floor,Math.min(Math.max(Math.ceil(t),Math.ceil(r.current*data.clamp[0])),Math.floor(r.current*data.clamp[1])));
  o.mk.textContent=mk?mk.toFixed(2):'—';o.rc.textContent=r.recommended+(r.cac_load?' (CAC +'+r.cac_load+')':'');if(Number(o.inp.value)===was&&edited[r.key]===was)o.inp.value=r.recommended;calc(r)};
 const sync=()=>{app.disabled=![...live.values()].some(o=>o.pick.checked)};
 // what the batch does in total: how many models get dearer / cheaper, by how much, and the average gross before -> after
 const applySummary=items=>{const R=data.rules||{},cr=data.credit_rub,up=[],dn=[],gb=[],ga=[];let big=null;
  items.forEach(i=>{const r=data.rows.find(x=>x.key===i.key);if(!r)return;const d=(i.credits/r.current-1)*100;(d>0?up:dn).push(d);if(!big||Math.abs(d)>Math.abs(big.d))big={n:r.name,d};
   gb.push((r.current*cr-r.api_rub)/(r.current*cr)*100);ga.push((i.credits*cr-r.api_rub)/(i.credits*cr)*100)});
  const avg=a=>a.length?a.reduce((s,x)=>s+x,0)/a.length:0,sg=v=>(v>0?'+':'')+v.toFixed(1)+'%';
  return 'Применить цены: '+items.length+' шт.\n'+(up.length?'↑ дорожает '+up.length+' (в среднем '+sg(avg(up))+')\n':'')+(dn.length?'↓ дешевеет '+dn.length+' (в среднем '+sg(avg(dn))+')\n':'')+'Средний gross: '+f1(avg(gb))+'% → '+f1(avg(ga))+'%'+(big?'\nСамое большое изменение: '+big.n+' '+sg(big.d):'')+'\n\nИзменения можно откатить в 🕘 «История» (только последнее по модели).'};
 // realised gross of the last 7 days (captured charges vs stored API cost) next to the formula's promise; red below the server's floor
 const actCell=r=>{const a=r.actual||{},R=data.rules||{},td=el('td');if(a.gross!=null){td.textContent=f1(a.gross)+'% ('+a.n+')';td.title='Фактический gross за 7 дней по '+a.n+' операциям';if(a.gross<(R.min_gross_pct==null?50:R.min_gross_pct))td.className='cmp-bad'}else{td.textContent=a.n?'мало данных ('+a.n+')':'—';td.title=a.n?'Нужно минимум 3 операции с известной себестоимостью':'За 7 дней не было платных операций'}return td};
 // history of the model's price changes from the audit journal; only the latest one can be undone (floor-checked on the server)
 const showHistory=async r=>{const x=await adminCall('/api/admin/pricing/history?key='+encodeURIComponent(r.key),'GET');if(!x.ok){toast(x.error||'Не удалось.');return}
  const dlg=el('dialog',{className:'mdlg glassdlg'}),list=el('div',{className:'muted'}),ACT={competitor_price_apply:'Применена цена',price_unpin:'Снята фиксация',price_revert:'Откат'};
  x.items.forEach(i=>{const row=el('div',{className:'admrow'},el('span',{textContent:new Date(i.at).toLocaleString('ru-RU')+' · '+(ACT[i.action]||i.action)+(i.credits!=null?' · 🪙 '+i.credits:'')+(i.mode?' ('+i.mode+')':'')+(i.before?' · было: '+(i.before.credits!=null?'🪙 '+i.before.credits:'—')+(i.before.pin?', пин '+i.before.pin:''):'')}));
   if(i.can_undo)row.append(el('button',{type:'button',className:'btn sm',textContent:'Откатить',onclick:async e=>{if(!confirm('Откатить последнее изменение цены «'+r.name+'»?'))return;e.currentTarget.disabled=true;const y=await adminCall('/api/admin/pricing/revert','POST',JSON.stringify({key:r.key,audit_id:i.id}));if(y.ok){toast('Откат выполнен: 🪙 '+y.credits);dlg.close();load()}else{toast(y.error||'Не удалось.');e.currentTarget.disabled=false}}}));list.append(row)});
  if(!x.items.length)list.textContent='Изменений цены по этой модели ещё не было.';
  dlg.append(el('h2',{textContent:'История цены: '+r.name}),list,el('button',{type:'button',className:'btn',textContent:'Закрыть',onclick:()=>dlg.close()}));dlg.onclose=()=>dlg.remove();document.body.append(dlg);dlg.showModal()};
 const median=a=>{a=a.slice().sort((x,y)=>x-y);const n=a.length;return n?(n%2?a[(n-1)/2]:(a[n/2-1]+a[n/2])/2):null};
 const draw=d=>{data=d;live.clear();wrap.textContent='';const a=d.assumptions||{};
  info.textContent='Заказов на плательщика: '+a.orders_per_payer.toFixed(2)+(a.from_history?' (по истории, '+a.payers+' платящих)':' (вручную/по умолчанию)')+' · средний чек '+Math.round(a.avg_order_rub)+' ₽ · CAC '+(a.cac_covered?'учитывается, нагрузка '+(d.cac_share*100).toFixed(1)+'%':'не учитывается: нет полного покрытия маркетинга')+' · курс '+d.cbr_usd.toFixed(2)+' ₽/$ · коридор '+d.clamp[0]+'–'+d.clamp[1]+'× текущей';
  const head=el('tr',{},...['','Модель','Ед.','Текущая 🪙','Пол 🪙',...SRC.map(x=>x[1]),'Рынок ₽','Рекоменд. 🪙','Моя цена 🪙','Δ к текущей','Δ к рынку','Gross / Net %','Факт 7 дн.','Статус'].map(t=>el('th',{textContent:t}))),tb=el('tbody',{});
  d.rows.forEach(r=>{const pick=el('input',{type:'checkbox','aria-label':'Применить '+r.name,disabled:true}),price=inp(edited[r.key]!=null?edited[r.key]:r.recommended,'Цена '+r.name);price.step='1';
   const o={inp:price,pick,d:el('td'),m:el('td'),g:el('td'),s:el('td'),mk:el('td'),rc:el('td'),ok:false};live.set(r.key,o);
   const rst=el('button',{type:'button',className:'btn sm',textContent:'↺',title:'Вернуть рекомендацию'});rst.onclick=()=>{price.value=r.recommended;delete edited[r.key];calc(r)};const hst=el('button',{type:'button',className:'btn sm',textContent:'🕘',title:'История изменений цены',onclick:()=>showHistory(r)});
   price.oninput=()=>calc(r);o.mk.textContent=r.market_rub?r.market_rub.toFixed(2):'—';o.rc.textContent=r.recommended+(r.cac_load?' (CAC +'+r.cac_load+')':'');pick.onchange=sync;
   const cells=SRC.map(([src])=>{const v=r.sources[src],i=inp(v?v.rub:'',src+' '+r.name);i.step='any';if(v&&v.kind==='manual')i.title='Введено вручную';if(v&&v.promo)i.title='Последнее наблюдение — акция, в расчёт не идёт';
    i.onchange=async()=>{const x=Number(i.value);if(!(x>0))return;const res=await adminCall('/api/admin/competitors','POST',JSON.stringify({source:src,model_key:r.key,price_rub:x}));if(res.ok){toast('Цена конкурента сохранена.');const list=Object.values(Object.assign({},r.sources,{[src]:{rub:x}})).map(z=>z.rub);r.sources[src]={rub:x,kind:'manual'};r.market_rub=median(list);remarket(r)}else toast(res.error||'Не удалось.')};return el('td',{},i)});
   tb.append(el('tr',{},el('td',{},pick),el('td',{textContent:r.name}),el('td',{textContent:r.unit==='sec'?'сек':'фото'}),el('td',{textContent:r.current+(r.pin?' 📌':'')}),el('td',{textContent:r.floor}),...cells,o.mk,o.rc,el('td',{},price,rst,hst),o.d,o.m,o.g,actCell(r),o.s));calc(r)});
  wrap.append(el('table',{},el('thead',{},head),tb));sync()};
 const q=()=>'?cac='+encodeURIComponent(cac.value||0)+'&undercut='+encodeURIComponent(und.value||0)+(opp.value?'&orders_per_payer='+encodeURIComponent(opp.value):'');
 const SRC_NAME=Object.fromEntries(SRC.map(x=>[x[0],x[1].replace(' ₽','')])),
 scrapeLine=l=>{const bs=l.by_source||{},er=l.errors||[],parts=Object.keys(bs).map(k=>{const b=bs[k];return (SRC_NAME[k]||k)+': найдено '+b.parsed+', сохранено '+b.stored+(b.unchanged?' (без изменений '+b.unchanged+')':'')+(b.via==='proxy'?' (через прокси)':'')+(b.skipped_manual?', вручную не тронуто '+b.skipped_manual:'')+(b.errors&&b.errors.length?' — '+b.errors.join('; '):'')});
  return 'Парсер: '+new Date(l.at).toLocaleString('ru-RU')+' · сохранено '+l.stored+(parts.length?' · '+parts.join(' | '):(er.length?' · '+er.join('; '):''))+(l.unmatched&&l.unmatched.length?' · не сопоставлено: '+l.unmatched.join(', '):'')+(l.stored===0&&!er.length&&!Object.keys(l.by_source||{}).some(k=>l.by_source[k].unchanged)?' · страницы прочитаны, но новых цен нет (те же, что уже сохранены, или нет совпадения с моделями)':'')};
 const load=async()=>{msg.textContent='Загрузка…';const d=await adminCall('/api/admin/pricing/recommend'+q(),'GET');if(d.ok){draw(d);const c=await adminCall('/api/admin/competitors','GET'),l=c.ok&&c.last_scrape;msg.textContent=l?scrapeLine(l):'Парсер ещё не запускался.'}else msg.textContent=d.error||'Не удалось загрузить.'};
 go.onclick=load;
 scr.onclick=async()=>{scr.disabled=true;msg.textContent='Читаю цены GPTunneL, 24AI и ProxyAPI…';const d=await adminCall('/api/admin/competitors/scrape','POST','{}');scr.disabled=false;if(d.ok)await load();else msg.textContent=d.error||'Не удалось.'};
 app.onclick=async()=>{const items=[...live.entries()].filter(([k,o])=>o.pick.checked).map(([k,o])=>({key:k,credits:Math.round(Number(o.inp.value))}));if(!items.length||!confirm(applySummary(items)))return;
  app.disabled=true;const d=await adminCall('/api/admin/pricing/apply','POST',JSON.stringify({items}));
  if(d.ok){const bad=d.results.filter(x=>!x.ok);toast('Применено: '+(d.results.length-bad.length)+(bad.length?', отклонено: '+bad.length:''));items.forEach(i=>delete edited[i.key]);await load();if(bad.length)msg.textContent='Отклонено: '+bad.map(x=>x.key+' — '+x.error).join('; ')}else{toast(d.error||'Не удалось.');sync()}};
 box.append(el('div',{className:'card admrow admcmpbar'},lab('Target CAC, ₽',cac),lab('Скидка к рынку, %',und),lab('Заказов на плательщика',opp),go,scr,app),info,msg,wrap);load()}
PNL.views.admin=adminView;PNL.secs.push(['admin','shield','Управление']);

if(PNL.ready)PNL.ready();
})();
