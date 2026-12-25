// Shared website / Telegram view. Only the server knows prompts, prices and available slots.
window.GSVideoPresets = (() => {
  const make = (tag, text) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    return node;
  };
  const labels = {fast:'Быстрый', standard:'Стандарт', premium:'Премиум', hd:'HD'};
  async function mount(host, auth, selected) {
    const request = async (action, fields={}, files=[]) => {
      const session = auth();
      if (!session) throw Error('Откройте студию заново.');
      const body = new FormData();
      for (const [k,v] of Object.entries({action, ...fields, ...session.fields})) body.append(k,v);
      files.forEach(f => body.append('images[]',f));
      const response = await fetch('/api/miniapp/generate', {method:'POST', body,
        credentials:'same-origin', headers:session.headers || {}});
      const result = await response.json();
      if (!result.ok) throw Error(result.error || 'Проверьте данные.');
      return result;
    };
    if (!auth()) return;
    let items;
    try { ({items} = await request('preset_list')); } catch { if(selected)alert('Не удалось загрузить шаблон.');return; }
    if(selected){
      items=items.filter(p=>p.id===selected);
      if(!items.length){alert('Шаблон недоступен. Для двух лиц сначала назначьте роли.');return;}
    }
    if (!items.length || !host.isConnected || !selected && host.querySelector('[data-video-presets]')) return;
    const open = make('button','Видеотренды');
    open.type='button';
    open.dataset.videoPresets='1';
    open.className='btn sm';
    if(!selected)host.append(open);
    const dialog = make('dialog');
    dialog.setAttribute('aria-label','Видеотренды');
    dialog.style.cssText='margin:auto;padding:20px;border:1px solid #ffffff26;border-radius:22px;background:#171820;color:#fafafa;width:min(92vw,460px);max-height:85dvh;overflow:auto;box-sizing:border-box;color-scheme:dark';
    const close = make('button','Закрыть'), title=make('h2','Видеотренды'), form=make('form');
    const card=make('select'), mode=make('select'), caption=make('p'), photos=make('div');
    const message=make('p'), price=make('p'), send=make('button','Создать видео');
    const again=make('button','Повторить с готовыми кадрами');
    close.type=again.type='button';
    again.hidden=true;
    close.onclick=()=>dialog.close();
    close.style.float='right';
    message.role='status';
    card.setAttribute('aria-label','Сюжет');
    mode.setAttribute('aria-label','Качество');
    items.forEach((p,i)=>card.add(new Option(p.title,i)));
    const preview=make('video');
    preview.muted=true;
    preview.loop=true;
    preview.playsInline=true;
    preview.preload='none';
    preview.controls=true;
    preview.style.cssText='max-width:100%;max-height:28dvh;border-radius:14px';
    preview.onerror=()=>{preview.hidden=true;};
    function play(){
      if(document.hidden||!dialog.open||preview.hidden)preview.pause();
      else if(!matchMedia('(prefers-reduced-motion: reduce)').matches)preview.play().catch(()=>{});
    }
    form.append(card,caption,preview,mode,photos,price,make('small','Фото обрабатываются сторонними ИИ-сервисами. Используйте свои снимки или получите согласие участников.'),message,send,again);
    const consent=make('input'), permission=make('label');
    consent.type='checkbox';
    permission.append(consent,' Есть согласие всех участников на замену лиц и обработку фото.');
    form.insertBefore(permission,send);
    dialog.append(close,title,form);
    for(const node of [close,card,mode,send,again]){
      node.style.cssText+=';padding:11px 12px;border-radius:12px;background:#30313f;color:white;font:inherit;border:0;margin:4px 0;cursor:pointer';
      if(node!==close) node.style.width='100%';
    }
    send.style.background='#6844d8';
    dialog.onclose=()=>{
      document.removeEventListener('visibilitychange',play);
      preview.pause();
      if(selected)version++;
      dialog.remove();
    };
    let version=0, quote, rid, draft='', source='', busy=false;
    const selection=()=>({trend:String(items[card.value].id),model:mode.value,...(draft?{draft}:{})});
    function lock(value){
      busy=value;
      for(const field of form.querySelectorAll('input,select')) field.disabled=value;
      send.disabled=value||!quote;
    }
    async function refresh(){
      const n=++version;
      quote=null;
      again.hidden=true;
      send.hidden=false;
      lock(false);
      photos.hidden=!!draft;
      for(const input of photos.querySelectorAll('input')) input.disabled=!!draft;
      send.textContent=draft?'Создать ещё раз':'Создать видео';
      price.textContent='';
      message.textContent=mode.value?'Считаем стоимость…':'Ждём видео с примером движения';
      if(!mode.value){send.hidden=true;return;}
      try {
        const q=await request('preset_quote',selection());
        if(n!==version) return;
        if(q.roles?.length && JSON.stringify(q.roles)!==JSON.stringify(items[card.value].photos.map(f=>f.role)))
          throw Error('Роли изменились. Обновите страницу.');
        quote=q;
        rid=crypto.randomUUID();
        price.textContent=items[card.value].swap?q.seconds+' с · '+q.credits+' 🪙':'Кадры '+(q.credits-q.video)+' + видео '+q.video+' = '+q.credits+' 🪙';
        send.textContent+=' за '+q.credits+' 🪙';
        message.textContent=draft?'Используем сохранённые кадры.':'';
        send.disabled=false;
      } catch(e){if(n===version)message.textContent=e.message;}
    }
    card.onchange=()=>{
      const p=items[card.value];
      consent.checked=false;
      consent.required=!!p.swap;
      permission.hidden=!p.swap;
      mode.hidden=!!p.swap;
      caption.textContent=p.caption;
      preview.pause();
      preview.hidden=!p.preview;
      if(p.preview){
        const src=p.private_url||'/api/public/site-trends/'+Number(p.preview)+'/media';
        preview.poster=p.private_url?'':src+'?part=poster';
        preview.src=src;
        play();
      }
      mode.replaceChildren();
      p.variants.forEach(v=>mode.add(new Option(p.swap?v.model:labels[v.id]+' · '+v.seconds+' с · '+v.resolution+' · '+v.model,v.id)));
      photos.replaceChildren();
      for(const f of p.photos){
        const label=make('label',f.role), input=make('input');
        input.type='file';input.accept='image/jpeg,image/png,image/webp';input.required=f.required;
        input.style.cssText='display:block;width:100%;max-width:100%;margin:7px 0 14px';
        label.append(input);photos.append(label);
      }
      draft=source='';refresh();
    };
    mode.onchange=()=>{draft=source='';refresh();};
    again.onclick=()=>{draft=source;refresh();};
    form.onsubmit=async e=>{
      e.preventDefault();
      if(busy||!quote)return;
      const files=draft?[]:[...photos.querySelectorAll('input')].map(i=>i.files[0]).filter(Boolean);
      const n=version;
      lock(true);
      message.textContent='Загружаем…';
      let result;
      try {
        result=await request('preset_run',{...selection(),...(consent.checked?{clips:'yes'}:{}),request_id:rid,confirmation:quote.confirmation},files);
      } catch(e){
        message.textContent=e.message+' Для обновления цены выберите режим заново.';
        lock(false);
        if(draft)for(const i of photos.querySelectorAll('input'))i.disabled=true;
        return;
      }
      quote=null;
      lock(false);send.hidden=true;
      message.textContent='В очереди. Результат появится в библиотеке.';
      const id=result.generation_id;
      for(let i=0;i<240 && n===version;i++){
        await new Promise(resolve=>setTimeout(resolve,7500));
        if(n!==version || !host.isConnected)return;
        let s;
        try { s=await request('preset_status',{draft:id}); } catch { return; }
        if(n!==version)return;
        if(s.status==='succeeded'){
          source=source||id;
          message.textContent='Готово! Видео в библиотеке.';
          again.hidden=!!items[card.value].swap;return;
        }
        if(['failed','reconciliation'].includes(s.status)){
          message.textContent='Проверьте статус в библиотеке.';return;
        }
      }
    };
    let initialized=false;
    open.onclick=()=>{
      document.body.append(dialog);dialog.showModal();
      document.addEventListener('visibilitychange',play);
      play();
      if(!initialized){initialized=true;card.onchange();}
    };
    if(selected)open.onclick();
  }
  return {mount};
})();
