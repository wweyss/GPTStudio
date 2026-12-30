/* GPT Studio marketing tab. Deliberately opt-in: no auto-mount, network or auth
 * logic until the existing admin shell injects its adminCall.
 * Every untrusted string goes through textContent, never innerHTML. */
(function (global) {
  'use strict';
  const base = '/api/admin/marketing';
  const missing = 'Нет данных';
  const labels = [
    ['campaign_name', 'Кампания'], ['platform_name', 'Площадка'],
    ['utm_source', 'Источник'], ['creative_name', 'Креатив'],
    ['published_at', 'Дата'], ['complete_coverage', 'Покрытие'], ['spend_kopecks', 'Расходы, ₽', 'kopecks'],
    ['actual_views', 'Просмотры', 'number'], ['eligible_clicks', 'Переходы', 'number'],
    ['raw_clicks', 'Все переходы', 'number'], ['suspicious_clicks', 'Подозрительные', 'number'],
    ['observed_browsers', 'Браузеры', 'number'], ['new_registrations', 'Новые', 'number'],
    ['existing_reengaged_users', 'Вернувшиеся', 'number'],
    ['activated_users', 'Активации', 'number'], ['new_paying_users', 'Платящие', 'number'],
    ['completed_topups', 'Пополнения', 'number'], ['repeat_paying_users', 'Повторные плательщики', 'number'],
    ['repeat_topups', 'Повторные пополнения', 'number'],
    ['cpm_rub', 'CPM, ₽', 'number'], ['ctr_pct', 'CTR, %', 'number'],
    ['cpc_rub', 'CPC, ₽', 'number'], ['cpl_rub', 'CPL, ₽', 'number'],
    ['cpa_rub', 'CPA, ₽', 'number'], ['cac_rub', 'CAC, ₽', 'number'],
    ['cr_activation_pct', 'CR активации, %', 'number'], ['cr_payment_pct', 'CR оплаты, %', 'number'],
    ['received_rub_kopecks','Поступления RUB, ₽','kopecks'], ['received_stars','Поступления Stars, ⭐','number'],
    ['refunded_rub_kopecks','Возвраты RUB по счетам, ₽','kopecks'], ['refunded_stars','Возвраты Stars по счетам, ⭐','number'],
    ['nominal_paid_rub','Потребление paid (номинал), ₽','number'],
    ['api_actual_usd','API факт, $','number'], ['api_estimated_usd','API оценка, $','number'],
    ['unknown_cost','Нет стоимости API','number'], ['bonus_free_api_usd','Только бонус/бесплатно, $','number'],
    ['api_cost_rub','API по текущему курсу, ₽','number'], ['valuation_usd_rub','Курс ₽/$','number'],
    ['nominal_margin_rub','Оценочная маржа, ₽','number'], ['nominal_result_rub','Оценочный результат, ₽','number'],
    ['nominal_roas_pct','ROAS номинал, %','number'], ['nominal_romi_pct','ROMI сценарий, %','number'],
    ['arppu_rub','ARPPU факт, ₽','number'], ['roas_pct','ROAS факт, %','number'], ['romi_pct','ROMI факт, %','number']
  ];
  const nf = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2});
  const df = new Intl.DateTimeFormat('ru-RU', {
    dateStyle: 'short', timeStyle: 'short', timeZone: 'Europe/Moscow'
  });
  const str = v => v == null || v === '' ? missing : String(v);
  function num(v, scale = 1) {
    return v == null || v === '' || !Number.isFinite(Number(v))
      ? missing : nf.format(Number(v) / scale);
  }
  function parseRubles(raw) {
    const s = String(raw).trim().replace(',', '.');
    if (!s) return null;
    if (!/^\d{1,11}(\.\d{1,2})?$/.test(s)) throw Error('Расходы: укажите рубли и до двух знаков после запятой.');
    const [whole, fraction = ''] = s.split('.');
    const result = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
    if (result > 1e12) throw Error('Слишком большая сумма.');
    return result;
  }
  function parseCount(raw) {
    if (raw === '') return null;
    if (!/^\d{1,13}$/.test(raw) || Number(raw) > 1e12) throw Error('Просмотры: требуется целое неотрицательное число.');
    return Number(raw);
  }
  function sortRows(rows, key, kind, desc) {
    return rows.slice().sort((a, b) => {
      const x = a[key], y = b[key];
      if (x == null || x === '') return y == null || y === '' ? 0 : 1;
      if (y == null || y === '') return -1;
      const order = kind ? Number(x) - Number(y) : String(x).localeCompare(String(y), 'ru');
      return desc ? -order : order;
    });
  }
  function knownSum(rows, key) {
    return rows.length && rows.every(r => r[key] != null && r[key] !== '')
      ? rows.reduce((acc, r) => acc + Number(r[key]), 0) : null;
  }
  function dateText(v) {
    if (!v) return missing;
    const d = new Date(v);
    return Number.isNaN(d.getTime()) ? missing : df.format(d);
  }
  // Input dates and UI labels consistently use Moscow time (UTC+3).
  function moscowLocal(v) {
    if (!v || Number.isNaN(Date.parse(v))) return '';
    return new Date(Date.parse(v) + 10800000).toISOString().slice(0, 16);
  }
  function mount(root, options) {
    if (!root || !options || typeof options.adminCall !== 'function') throw Error('Required admin shell');
    const doc = root.ownerDocument;
    const call = options.adminCall;
    const download = options.download || (path => { global.location.href = path; });
    const copy = options.copy || (value => global.navigator.clipboard.writeText(value));
    const el = (tag, attrs = {}, ...children) => {
      const n = doc.createElement(tag);
      for (const [k,v] of Object.entries(attrs)) {
        if (k === 'text') n.textContent = v;
        else if (['value','disabled','hidden','required','readOnly','checked'].includes(k)) n[k] = v;
        else n.setAttribute(k, v);
      }
      n.append(...children);
      return n;
    };
    const btn = (label, fn, main = false) => {
      const b = el('button', {type:'button', class: main ? 'btn main' : 'btn', text:label});
      b.onclick = fn;
      return b;
    };
    const status = () => el('p', {class:'muted', role:'status', 'aria-live':'polite'});
    const label = (title, node) => el('label', {class:'admf'}, el('span', {text:title}), node);
    const input = (name, type='text', extra={}) => el('input', {name,type,...extra});
    const optional = v => v.trim() || null;
    const setOptions = (select, values, placeholder) => {
      const old = select.value;
      select.replaceChildren(el('option',{value:'',text:placeholder}),
        ...values.map(([value, text]) => el('option',{value,text})));
      if (values.some(([value]) => value === old)) select.value = old;
    };
    async function request(path, method='GET', payload) {
      try {
        const d = await call(base + path, method, payload === undefined ? undefined : JSON.stringify(payload));
        return d || {ok:false,error:'Пустой ответ сервера'};
      } catch (_) { return {ok:false, error:'Не удалось связаться с сервером.'}; }
    }
    const campaignMsg = status(), listMsg = status(), formMsg = status(), reportMsg = status();
    const name = input('campaign_name','text',{maxlength:200,required:true});
    const campaignSubmit = el('button',{type:'submit',class:'btn main',text:'Создать кампанию'});
    const campaignForm = el('form',{class:'card admform'},el('h3',{text:'Новая кампания'}),
      label('Название кампании',name),el('div',{class:'pact'},campaignSubmit),campaignMsg);
    let campaigns = [], placements = [], edit = null, offset = 0, listSeq = 0, reportSeq = 0;
    const fields = {
      campaign_id: el('select',{name:'campaign_id',required:true}),
      platform_name: input('platform_name','text',{maxlength:200,required:true}),
      platform_url: input('platform_url','url',{maxlength:1500}),
      utm_source: input('utm_source','text',{maxlength:100,required:true,placeholder:'telegram / max'}),
      utm_medium: input('utm_medium','text',{maxlength:100,required:true,value:'paid_post'}),
      utm_content: input('utm_content','text',{maxlength:200}),
      utm_term: input('utm_term','text',{maxlength:200}),
      spend_kopecks: input('spend_kopecks','text',{inputmode:'decimal',placeholder:'0,00'}),
      published_at: input('published_at','datetime-local'),
      planned_views: input('planned_views','number',{min:0,max:1e12,step:1}),
      actual_views: input('actual_views','number',{min:0,max:1e12,step:1}),
      creative_name: input('creative_name','text',{maxlength:200}),
      ad_url: input('ad_url','url',{maxlength:1500}),
      comment: el('textarea',{name:'comment',maxlength:2000,rows:3})
    };
    const title = el('h3',{text:'Новое размещение'});
    const submit = el('button',{type:'submit',class:'btn main',text:'Создать размещение'});
    const cancel = btn('Отменить редактирование', () => reset());
    cancel.hidden = true;
    const form = el('form',{class:'card admform'},title,
      ...Object.entries({
        campaign_id:'Кампания',platform_name:'Канал / площадка',platform_url:'Ссылка на площадку',
        utm_source:'UTM source',utm_medium:'UTM medium',utm_content:'UTM content',utm_term:'UTM term',
        spend_kopecks:'Расходы, ₽',published_at:'Публикация (МСК)',
        planned_views:'План просмотров',actual_views:'Факт просмотров',creative_name:'Название креатива',
        ad_url:'Ссылка на публикацию',comment:'Комментарий'
      }).map(([key,text]) => label(text,fields[key])),
      el('div',{class:'pact'},submit,cancel),formMsg);
    const identity = ['campaign_id','utm_source','utm_medium','utm_content','utm_term'];
    const listFilter = el('select',{'aria-label':'Кампания размещений'});
    const list = el('div',{class:'admlist'});
    const pageLabel = el('span',{class:'muted'});
    const prev = btn('Назад',()=> {offset=Math.max(0,offset-20);loadList();});
    const next = btn('Далее',()=> {offset+=20;loadList();});
    const listToolbar = el('div',{class:'admtools'},listFilter,btn('Обновить',()=>loadList()),prev,pageLabel,next);
    const reportCampaign = el('select',{'aria-label':'Кампания отчёта'});
    const reportSource = input('source','text',{maxlength:100,placeholder:'Источник (точное значение)'});
    const reportCreative = input('creative','text',{maxlength:200,placeholder:'Креатив (точное название)'});
    const reportFilter = el('form',{class:'admtools'},label('Кампания',reportCampaign),
      label('Источник',reportSource),label('Креатив',reportCreative),
      el('button',{type:'submit',class:'btn main',text:'Показать отчёт'}));
    let reportRows = [], reportQuery = '', sortKey = 'new_registrations', sortType = 'number', descending = true;
    const reportBody = el('div',{class:'admlist'});
    const cohortMsg=status(), cohortBody=el('div',{class:'admlist'});
    const cohortFrom=input('cohort_from','date',{required:true});
    const cohortTo=input('cohort_to','date',{required:true});
    const cohortForm=el('form',{class:'admtools'},
      label('Регистрации с (МСК)',cohortFrom),label('По (включительно, МСК)',cohortTo),
      el('button',{type:'submit',class:'btn main',text:'Показать когорты'}));
    let cohortSeq=0,cohortQuery='';
    const cohortExport=btn('Скачать CSV когорт',()=>download(base+'/report.csv'+cohortQuery));
    cohortExport.disabled=true;
    const exportBtn = btn('Скачать CSV',()=>download(base+'/performance.csv'+reportQuery));
    exportBtn.disabled = true;exportBtn.className='btn sm';
    root.replaceChildren(el('h2',{text:'Маркетинг'}),campaignForm,form,
      el('h3',{text:'Размещения'}),listToolbar,listMsg,list,
      el('h3',{text:'Эффективность за всё время размещения'}),reportFilter,exportBtn,reportMsg,reportBody,
      el('h3',{text:'Когорты регистраций'}),cohortForm,cohortExport,cohortMsg,cohortBody);
    cohortMsg.textContent='Выберите период регистрации. Генерации и пополнения учитываются до момента формирования отчёта.';

    function reset() {
      edit = null;
      form.reset();
      fields.utm_medium.value = 'paid_post';
      identity.forEach(k => {fields[k].disabled=false;});
      title.textContent='Новое размещение';
      submit.textContent='Создать размещение';
      cancel.hidden=true;
      submit.disabled = !campaigns.length;
    }
    function editPlacement(row) {
      edit = row;
      for (const [k,node] of Object.entries(fields)) {
        const v = row[k];
        node.value = v == null ? '' : k==='spend_kopecks' ? String(v/100)
          : k==='published_at' ? moscowLocal(v) : String(v);
      }
      identity.forEach(k => {fields[k].disabled=true;});
      title.textContent='Изменить размещение';
      submit.textContent='Сохранить';
      cancel.hidden=false;
      formMsg.textContent='';
      title.scrollIntoView({block:'nearest'});
      fields.platform_name.focus();
    }
    function payload() {
      const data = Object.fromEntries(Object.entries(fields).map(([k,node]) => [k,optional(node.value)]));
      data.spend_kopecks=parseRubles(fields.spend_kopecks.value);
      data.planned_views=parseCount(fields.planned_views.value);
      data.actual_views=parseCount(fields.actual_views.value);
      data.published_at=fields.published_at.value ? fields.published_at.value + ':00+03:00' : null;
      if(edit) data.version=edit.version;
      return data;
    }
    async function loadCampaigns() {
      const d = await request('/campaigns');
      if(!d.ok) { campaignMsg.textContent=d.error||'Не удалось загрузить кампании.';return false; }
      campaigns=d.campaigns||[];
      const values=campaigns.map(c=>[c.id,c.name]);
      setOptions(fields.campaign_id,values,'Выберите кампанию');
      setOptions(listFilter,values,'Все кампании');
      setOptions(reportCampaign,values,'Все кампании');
      submit.disabled=!campaigns.length;
      return true;
    }
    function drawList() {
      list.replaceChildren();
      if(!placements.length) list.append(el('p',{class:'muted',text:'Размещений пока нет.'}));
      for(const row of placements) {
        const buttons = el('div',{class:'mktlinks'});
        for(const [key,text] of [['web','Web'],['bot','Telegram Bot'],['miniapp','Mini App']]) {
          const value=row.links && row.links[key];
          if(!value) continue;
          const linkField=input('link_'+key,'text',{value,readOnly:true,'aria-label':'Ссылка '+text});
          const b=btn('Копировать',async()=>{
            try { await copy(value); listMsg.textContent='Ссылка скопирована: '+text; }
            catch (_) { linkField.focus();linkField.select();listMsg.textContent='Скопируйте выделенную ссылку вручную.'; }
          });
          b.className='btn sm';b.setAttribute('aria-label','Копировать '+text);
          buttons.append(el('div',{class:'mktlink'},el('span',{class:'muted',text}),el('div',{class:'mktrow'},linkField,b)));
        }
        list.append(el('div',{class:'card admlist mktplace'},el('b',{text:row.platform_name}),
          el('small',{class:'muted',text:[row.campaign_name||campaigns.find(c=>c.id===row.campaign_id)?.name,row.utm_source,dateText(row.published_at)].filter(Boolean).join(' · ')}),
          el('span',{text:'Расходы: '+num(row.spend_kopecks,100)+' ₽ · Просмотры: '+num(row.actual_views)}),
          buttons,(()=>{const e=btn('Редактировать',()=>editPlacement(row));e.className='btn sm';return e;})()));
      }
      pageLabel.textContent='Страница '+(Math.floor(offset/20)+1);
      prev.disabled=offset===0;
      next.disabled=placements.length<20;
    }
    async function loadList() {
      const seq=++listSeq;
      listMsg.textContent='Загрузка…';
      prev.disabled=next.disabled=true;
      const q = new URLSearchParams({limit:'20',offset:String(offset)});
      if(listFilter.value) q.set('campaign_id',listFilter.value);
      const d=await request('/placements?'+q);
      if(seq!==listSeq) return;
      if(!d.ok) {list.replaceChildren();listMsg.textContent=d.error||'Не удалось загрузить размещения.';return;}
      placements=d.placements||[];
      listMsg.textContent='';
      if(!placements.length && offset>0){offset=Math.max(0,offset-20);return loadList();}
      drawList();
    }
    listFilter.onchange=()=>{offset=0;loadList();};
    campaignForm.onsubmit=async e=>{
      e.preventDefault(); if(campaignSubmit.disabled)return;campaignSubmit.disabled=true;
      try {
        const d=await request('/campaigns','POST',{name:name.value.trim()});
        campaignMsg.textContent=d.ok?'Кампания создана.':d.error||'Ошибка сохранения.';
        if(d.ok){name.value='';await loadCampaigns();if(!edit)fields.campaign_id.value=d.campaign.id;}
      } finally {campaignSubmit.disabled=false;}
    };
    form.onsubmit=async e=>{
      e.preventDefault();if(submit.disabled)return;
      let data;try{data=payload();}catch(err){formMsg.textContent=err.message;return;}
      const path=edit?'/placements/'+encodeURIComponent(edit.id):'/placements';
      submit.disabled=true;
      try {
        const d=await request(path,edit?'PUT':'POST',data);
        formMsg.textContent=d.ok?'Размещение сохранено.':d.error||'Ошибка сохранения.';
        if(d.ok){reset();offset=0;await loadList();await loadReport();}
      } finally {submit.disabled=!campaigns.length;}
    };
    function drawReport() {
      reportBody.replaceChildren();
      if(!reportRows.length){reportBody.append(el('p',{class:'muted',text:'Нет размещений по выбранным фильтрам.'}));return;}
      const totals=el('div',{class:'mktkpis'});
      for(const [key,text,scale] of [
        ['spend_kopecks','Расходы, ₽',100],['actual_views','Просмотры',1],
        ['eligible_clicks','Переходы',1],['new_registrations','Регистрации',1],
        ['activated_users','Активации',1],['new_paying_users','Платящие',1],['repeat_topups','Повторные пополнения',1], ['received_rub_kopecks','Поступления RUB, ₽',100],
        ['received_stars','Поступления Stars, ⭐',1], ['nominal_paid_rub','Потребление paid (номинал), ₽',1],
        ['api_actual_usd','API факт, $',1], ['api_estimated_usd','API оценка, $',1], ['nominal_result_rub','Оценочный результат, ₽',1]
      ]) totals.append(el('div',{class:'card'},el('div',{class:'muted',text}),el('b',{text:num(knownSum(reportRows,key),scale)})));
      const table=el('table',{class:'mkttbl'}),head=el('tr');
      for(const [key,text,kind] of labels){
        const header=el('th',{scope:'col','aria-sort':key===sortKey?(descending?'descending':'ascending'):'none'});
        header.append(btn(text+(key===sortKey?(descending?' ↓':' ↑'):''),()=>{
          descending=sortKey===key?!descending:!!kind;sortKey=key;sortType=kind;drawReport();
        }));head.append(header);
      }
      table.append(el('thead',{},head));
      const body=el('tbody');
      for(const row of sortRows(reportRows,sortKey,sortType,descending)){
        const tr=el('tr');
        for(const [key,,kind] of labels)tr.append(el('td',{text:key==='published_at'?dateText(row[key])
          :key==='complete_coverage'?(row[key]?'Полное':'Неполное'):kind?num(row[key],kind==='kopecks'?100:1):str(row[key])}));
        body.append(tr);
      }
      table.append(body);
      reportBody.append(totals,el('div',{class:'admtt',tabindex:'0','aria-label':'Таблица эффективности'},table),
        el('p',{class:'muted',text:'Переходы исключают подозрительный трафик. Браузеры не равны людям. Старые размещения без полного покрытия не показывают конверсии; CPM может быть известен по ручным расходам и просмотрам. Оплата возможна до первой генерации. RUB и Stars показаны отдельно. Номинальный сценарий: 10 монеток paid = 1 ₽, коэффициент поступлений 0,875, текущий USD/RUB. Это не фактическая прибыль: историческая цена монет, комиссии, отмены потреблённой выручки не подтверждены. Стоимость API при ошибках может отсутствовать; стоимость только бонусных/бесплатных операций уже включена в API. Зачисления администратором в paid также попадают в номинал.'}));
    }
    async function loadReport() {
      const seq=++reportSeq;
      const q=new URLSearchParams();
      if(reportCampaign.value)q.set('campaign_id',reportCampaign.value);
      if(reportSource.value.trim())q.set('source',reportSource.value.trim());
      if(reportCreative.value.trim())q.set('creative',reportCreative.value.trim());
      const query=q.size?'?'+q:'';
      exportBtn.disabled=true;reportRows=[];reportBody.replaceChildren();reportMsg.textContent='Загрузка…';
      const d=await request('/performance'+query);
      if(seq!==reportSeq)return;
      if(!d.ok){reportMsg.textContent=d.error||'Не удалось загрузить отчёт.';return;}
      reportRows=d.placements||[];reportQuery=query;
      reportMsg.textContent='На '+dateText(d.as_of)+' (МСК). Финансовые оценки не равны фактической прибыли.';
      exportBtn.disabled=false;drawReport();
    }
    reportFilter.onsubmit=e=>{e.preventDefault();loadReport();};
    for(const node of [cohortFrom,cohortTo]) node.oninput=()=>{++cohortSeq;cohortExport.disabled=true;cohortBody.replaceChildren();cohortMsg.textContent='Нажмите «Показать когорты» для нового периода.';};
    for(const node of [reportCampaign,reportSource,reportCreative]) node.oninput=()=>{++reportSeq;exportBtn.disabled=true;reportBody.replaceChildren();reportMsg.textContent='Нажмите «Показать отчёт» для новых фильтров.';};
    cohortForm.onsubmit=async e=>{
      e.preventDefault();
      const seq=++cohortSeq;
      cohortExport.disabled=true;cohortBody.replaceChildren();
      const now=new Date(),start=new Date(cohortFrom.value+'T00:00:00+03:00');
      const end=new Date(Math.min(now.getTime(),Date.parse(cohortTo.value+'T00:00:00+03:00')+86400000));
      if(!Number.isFinite(start.getTime())||!Number.isFinite(end.getTime())||start>=end){
        cohortMsg.textContent='Укажите прошедший период регистраций.';return;
      }
      const q='?'+new URLSearchParams({from:start.toISOString(),to:end.toISOString(),observed_to:now.toISOString()});
      cohortMsg.textContent='Загрузка…';
      const d=await request('/report'+q);
      if(seq!==cohortSeq)return;
      if(!d.ok){cohortMsg.textContent=d.error||'Не удалось загрузить когорты.';return;}
      cohortMsg.textContent='Наблюдение до '+dateText(now.toISOString())+' (МСК); платёж может предшествовать активации.';
      cohortQuery=q;cohortExport.disabled=false;
      const rows=d.cohorts||[];
      if(!rows.length){cohortBody.append(el('p',{class:'muted',text:'Нет регистраций по выбранному периоду.'}));return;}
      const cols=[['platform_name','Размещение'],['campaign_name','Кампания'],
        ['new_registrations','Регистрации'],['activated_users','Активации'],
        ['new_paying_users','Платящие'],['repeat_paying_users','Повторные плательщики'],
        ['completed_topups','Пополнения']];
      const table=el('table',{},el('thead',{},el('tr',{},...cols.map(([,text])=>el('th',{scope:'col',text})))),
        el('tbody',{},...rows.map(row=>el('tr',{},...cols.map(([key],i)=>el('td',{text:i===0&&!row.placement_id?'Не определён':i<2?str(row[key]):num(row[key])}))))));
      cohortBody.append(el('div',{class:'admtt',tabindex:'0','aria-label':'Таблица когорт'},table));
    };
    const ready=loadCampaigns().then(()=>Promise.all([loadList(),loadReport()]));
    return {ready};
  }
  const api = {mount, parseRubles, parseCount, sortRows, knownSum};
  if(typeof module==='object'&&module.exports)module.exports=api;
  else global.GPTStudioMarketing=api;
})(typeof window==='undefined'?globalThis:window);
