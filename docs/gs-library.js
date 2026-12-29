// Mobile companion to the existing Mini App. No generation or payment calls.
;(() => {
  if (
    typeof showView !== 'function' ||
    !document.getElementById('view-history')
  )
    return
  const mobile = matchMedia('(max-width:899px)')
  const make = (tag, text, cls) => {
    const n = document.createElement(tag)
    if (text) n.textContent = text
    if (cls) n.className = cls
    return n
  }
  const button = (label, fn) => {
    const b = make('button', label, 'outline')
    b.type = 'button'
    b.onclick = fn
    return b
  }
  const style = make(
    'style',
    `
 .gs-extra{display:none}
 #view-history .gs-extra{display:block}
 #view-history.gs-works .pagehead>p{display:none}
 #view-history .gs-extra [hidden]{display:none!important}
 #view-history.gs-works #draft-list,#view-history.gs-works #clear-drafts{display:none}
 #view-history .gs-work :is(img,video,audio){max-width:100%;max-height:56vh}
 @media(max-width:899px){
 .gs-mini .gs-extra{display:block}
 .gs-mini .gs-extra [hidden]{display:none!important}
 .gs-mini :is(#view-profile,#view-history,#view-models) .eyebrow,
 .gs-mini :is(#view-profile,#view-history,#view-models) .pagehead>p,
 .gs-mini #view-profile .rowline:is(:nth-child(2),:last-child){display:none}
 .gs-mini #view-profile .pagehead{display:flex;align-items:center;justify-content:space-between}
 .gs-mini #view-profile details summary{min-height:44px;line-height:44px;cursor:pointer}
 .gs-mini #view-profile .avatar,.gs-mini #model-list .model .logo,.gs-mini #model-list .model .tag:not(.off){background:rgba(var(--ac),.16);color:var(--ac-hi)}
 .gs-mini #model-list .model .tag{font-size:12px}
 .gs-mini .pagehead h1{font-size:26px;letter-spacing:-.9px}
 .gs-mini :is(#view-history,#view-models,#view-profile,#view-topup){padding-bottom:calc(var(--dock-h) + 18px);overflow-wrap:anywhere}
 .gs-mini :is(#view-history,#view-models,#view-profile,#view-topup) :is(button,input,select){min-height:44px;border-radius:15px}
 .gs-mini :is(#view-history,#view-models,#view-profile,#view-topup) :is(.box,.model,.tabs,.notice,.gs-work){background:var(--panel);border:1px solid var(--line);border-radius:19px;color:var(--text)}
 .gs-mini :is(#view-history,#view-models,#view-profile,#view-topup) :is(.outline,select,input,.balance-part){background:var(--bg);border:1px solid var(--line);color:var(--text);padding:10px 12px}
 .gs-mini :is(#view-history,#view-models,#view-profile,#view-topup) :is(.cta,button[aria-pressed=true]){background:linear-gradient(110deg,var(--ac-mid),var(--ac-lo));color:var(--on-ac);border-color:transparent}
 .gs-mini #view-profile .box:has(#big-balance){background:linear-gradient(145deg,rgba(var(--ac),.16),var(--panel) 65%)}
 .gs-mini #view-profile :is(.bigbalance,.balance-part b),.gs-mini #view-models .price-note,.gs-mini #view-topup .textlink{color:var(--ac-hi)}
 .gs-mini #view-profile .profilecard>div:last-child{min-width:0}
 .gs-mini .gs-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:10px 0}
 .gs-mini .gs-row>*{flex:1 1 auto;min-width:0}
 .gs-mini .gs-row button{font-size:13px;font-weight:650}
 .gs-mini #view-models :is(.sortbar,.tabs){scrollbar-width:none}
 .gs-mini #view-models .sortbar{flex-wrap:nowrap;overflow-x:auto}
 .gs-mini #view-models .sortbar button{flex:none}
 .gs-mini #view-models .model{display:grid;grid-template-columns:42px minmax(0,1fr);align-items:start;padding:14px;gap:8px 12px}
 .gs-mini #model-list .model .tag{grid-column:2;justify-self:start}
 .gs-mini #model-list .model small{font-size:13px;line-height:1.4}
 .gs-mini #model-list .model b{font-size:16px}
 .gs-mini #view-history.gs-works :is(#draft-list,#clear-drafts){display:none}
 .gs-studio-links{display:none}
 .gs-mini .gs-studio-links{display:flex;margin:8px 0 12px}
 .gs-mini .gs-work{padding:15px;margin-top:12px}
 .gs-mini #view-history :is(.gs-extra,.gs-row,.gs-work,form,details){min-width:0;max-width:100%;box-sizing:border-box}
 .gs-mini #view-history .gs-row{flex-wrap:wrap}
 .gs-mini #view-history .gs-row :is(input,select,button){min-width:0;max-width:100%}
 .gs-mini #view-history .gs-work :is(p,a,small,summary){overflow-wrap:anywhere;word-break:break-word}
 .gs-mini #view-history .gs-work :is(img,video,audio){max-width:100%}
 .gs-mini .gs-work small,.gs-mini .gs-caption{display:block;font-size:13px;line-height:1.5;color:var(--muted);margin:6px 0}
 .gs-mini .gs-work p{font-size:15px;white-space:pre-wrap;max-height:12em;overflow:auto;user-select:text}
 .gs-mini .gs-work :is(img,video,audio){display:block;width:100%;max-height:56vh;object-fit:contain;border-radius:14px}
 .gs-mini .gs-work summary{padding:12px 0;cursor:pointer;color:var(--ac-hi)}
 .gs-mini .gs-work a{display:block;padding:14px 0;color:var(--ac-hi)}
 .gs-mini .gs-row input{width:100%}
 }
 `,
  )
  document.head.append(style)
  const profile = $('view-profile'),
    history = $('view-history'),
    tabs = $('model-tabs')
  const extra = (parent, before) => {
    const box = make('div', '', 'gs-extra')
    parent.insertBefore(box, before)
    return box
  }
  const refresh = button('Обновить баланс', async () => {
    refresh.disabled = true
    try {
      const ok = await loadServerProfile()
      showToast(ok ? 'Баланс обновлён' : 'Открой приложение заново из бота', ok)
    } finally {
      refresh.disabled = false
    }
  })
  const shortcuts = make('div', '', 'gs-row')
  shortcuts.append(
    refresh,
    button('Нейросети', () => showView('models')),
  )
  extra(
    profile,
    profile.querySelector('.profilecard').nextElementSibling,
  ).append(shortcuts)
  const info = profile.querySelector('#balance-note + .notice')
  const detail = make('details', '', 'gs-extra')
  detail.append(make('summary', 'Как работают бонусы?'))
  if (info) info.before(detail)
  const available = button('Доступные', null)
  available.dataset.filter = 'ready'
  const studio = $('view-studio')
  const studioLinks = make('div', '', 'gs-row gs-studio-links')
  studioLinks.append(button('Мои работы', () => {switchTab(true);showView('history')}))
  studio.querySelector('.pagehead').after(studioLinks)
  const box = extra(history, $('draft-list'))
  const createLinks = make('div', '', 'gs-row gs-studio-links')
  createLinks.append(button('Создать', () => showView('studio')))
  box.append(createLinks)
  const switches = make('div', '', 'gs-row'),
    works = make('div'),
    form = make('form', '', 'gs-row')
  const search = make('input'),
    kind = make('select')
  search.type = 'search'
  search.placeholder = 'Поиск по запросу'
  search.maxLength = 100
  search.setAttribute('aria-label', 'Поиск по запросу')
  kind.setAttribute('aria-label', 'Тип работы')
  for (const [value, title] of Object.entries({
    '': 'Все работы',
    photo: 'Фото',
    edit: 'Правка',
    video: 'Видео',
    text: 'Чат',
    music: 'Музыка',
    voice: 'Голос',
  }))
    kind.add(new Option(title, value))
  const submit = make('button', 'Найти', 'outline')
  submit.type = 'submit'
  form.append(search, kind, submit)
  const list = make('div'),
    status = make('div', '', 'gs-caption'),
    more = button('Показать ещё', () => load(next))
  status.setAttribute('role', 'status')
  works.append(
    make(
      'div',
      'Здесь хранятся генерации из студии и медиа из чата бота.',
      'gs-caption',
    ),
    form,
    list,
    status,
    more,
  )
  const draftsHint = make(
    'div',
    'Черновики этой сессии видны только здесь.',
    'gs-caption',
  )
  const saved = button('Работы', () => switchTab(true)),
    draft = button('Черновики', () => switchTab(false))
  switches.append(saved, draft)
  box.append(switches, works, draftsHint)
  let selected = true,
    next = null,
    controller,
    criteria
  const urls = new Set()
  function clear() {
    controller?.abort()
    urls.forEach((url) => URL.revokeObjectURL(url))
    urls.clear()
    list.replaceChildren()
    more.hidden = true
    next = null
    status.textContent = ''
  }
  async function post(data, file = false) {
    const initData = (typeof launchData==='function'?launchData():window.Telegram?.WebApp?.initData)
    if (!initData || authExpired)
      throw Error('Для просмотра работ открой приложение в Telegram заново.')
    const res = await fetch('/api/miniapp/history' + (file ? '/file' : ''), {
      method: 'POST',
      credentials: 'omit',
      redirect: 'error',
      signal: controller.signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ initData, ...data }),
    })
    if (res.status === 401)
      throw Error('Сессия истекла. Открой приложение в Telegram заново.')
    if (res.status === 403) throw Error('Сначала отправь боту /start.')
    if (!res.ok)
      throw Error(file ? 'Файл недоступен.' : 'Библиотека временно недоступна.')
    return file ? res.blob() : res.json()
  }
  function media(item, file, card) {
    const label =
      'Открыть ' +
      ({ audio: 'аудио', video: 'видео', image: 'фото' }[
        file.mime.split('/')[0]
      ] || 'файл') +
      (item.files.length > 1 ? ' ' + (file.index + 1) : '')
    const b = button(label, async () => {
      b.disabled = true
      b.textContent = 'Загрузка…'
      try {
        const blob = await post({ id: item.id, index: file.index }, true)
        if (!b.isConnected) return
        const url = URL.createObjectURL(blob)
        urls.add(url)
        const tag = { image: 'img', audio: 'audio', video: 'video' }[
          blob.type.split('/')[0]
        ]
        const link = make('a', 'Скачать файл')
        link.href = url
        link.download = file.name || 'gptstudio'
        if (tag) {
          const player = make(tag)
          player.controls = true
          player.playsInline = true
          player.alt = 'Результат'
          player.src = url
          b.before(player)
          if (tag === 'img') {
            const expand = make('button', 'На весь экран', 'outline')
            expand.type = 'button'
            expand.onclick = player.onclick = () => {
              const d = make('dialog', '', 'attlb')
              const image = make('img')
              image.src = url
              image.alt = 'Результат'
              const bar = make('div', '', 'viewer-bar')
              const close = make('button', 'Закрыть', 'outline')
              const zoom = make('button', 'Увеличить', 'outline')
              close.type = zoom.type = 'button'
              zoom.onclick = image.onclick = () => {
                zoom.textContent = d.classList.toggle('zoomed') ? 'Вписать' : 'Увеличить'
              }
              close.onclick = () => d.close()
              d.onclose = () => d.remove()
              bar.append(close, zoom)
              d.append(bar, image)
              document.body.append(d)
              d.showModal()
            }
            b.before(expand)
          }
        }
        b.replaceWith(link)
      } catch (e) {
        b.disabled = false
        b.textContent = label
        showToast('Не удалось открыть файл', false)
      }
    })
    card.append(b)
  }
  function render(item) {
    const card = make('article', '', 'gs-work')
    const state = {
      succeeded: 'Готово',
      failed: 'Ошибка',
      queued: 'В очереди',
      running: 'В работе',
      cancelled: 'Отменено',
      needs_review: 'На проверке',
      reconciliation: 'На проверке',
    }
    card.append(
      make('strong', item.model_name || item.model),
      make(
        'small',
        new Date(item.created_at).toLocaleString('ru-RU', {
          dateStyle: 'short',
          timeStyle: 'short',
        }) +
          ' · ' +
          (state[item.status] || 'В обработке'),
      ),
      make('p', item.prompt),
    )
    if (item.text) {
      const d = make('details')
      d.append(
        make('summary', item.truncated ? 'Ответ (неполный)' : 'Ответ'),
        make('p', item.text),
      )
      card.append(d)
    }
    if (item.watermarked)
      card.append(make('small', 'Пробная работа с водяным знаком'))
    for (const file of item.files) media(item, file, card)
    const actions = make('div', '', 'gs-row')
    if (item.prompt)
      actions.append(
        button('Скопировать', async () => {
          try {
            await navigator.clipboard.writeText(item.prompt)
            showToast('Запрос скопирован', true)
          } catch {
            showToast('Выдели текст запроса вручную', false)
          }
        }),
      )
    const m = models.find((x) => x.slot === item.model && ready(x))
    const field =
      m &&
      {
        image: 'prompt',
        video: 'prompt',
        text: 'text-prompt',
        edit: 'edit-prompt',
      }[m.kind]
    if (field && item.prompt && item.prompt.length <= $(field).maxLength)
      actions.append(
        button('В студию', () => {
          const t = $(field)
          if (!models.some((x) => x.slot === item.model && ready(x)))
            return showToast('Нейросеть недоступна', false)
          if (
            t.value &&
            t.value !== item.prompt &&
            !confirm('Заменить текущий запрос в студии?')
          )
            return
          openModel(item.model)
          t.value = item.prompt
          t.dispatchEvent(new Event('input', { bubbles: true }))
        }),
      )
    card.append(actions)
    list.append(card)
  }
  async function load(cursor) {
    if (!cursor) {
      clear()
      controller = new AbortController()
      criteria = { kind: kind.value, q: search.value.trim() }
    }
    const signal = controller.signal
    more.hidden = true
    status.textContent = 'Загрузка…'
    try {
      const data = await post({ ...criteria, cursor: cursor || '' })
      if (signal.aborted) return
      if (!data.ok || !Array.isArray(data.items)) throw Error()
      data.items.forEach(render)
      next = data.next
      more.hidden = !next
      more.textContent = 'Показать ещё'
      status.textContent = list.childElementCount
        ? ''
        : 'Работ по этому запросу пока нет.'
    } catch (e) {
      if (signal.aborted) return
      status.textContent =
        (e.name === 'Error' && e.message) || 'Не удалось загрузить работы.'
      more.textContent = 'Повторить'
      more.hidden = false
    }
  }
  function switchTab(value) {
    selected = value
    works.hidden = !value
    draftsHint.hidden = value
    history.classList.toggle('gs-works', value)
    saved.setAttribute('aria-pressed', String(value))
    draft.setAttribute('aria-pressed', String(!value))
    if (value && !history.hidden) load()
    else clear()
  }
  form.onsubmit = (e) => {
    e.preventDefault()
    search.blur()
    load()
  }
  kind.onchange = () => load()
  function layout() {
    const small = mobile.matches
    if (small) {
      available.setAttribute('aria-pressed', String(filter === 'ready'))
      tabs.firstElementChild.after(available)
      if (info) detail.append(info)
    } else {
      if (filter === 'ready') {
        filter = 'all'
        renderFilter()
      }
      available.remove()
      if (info) detail.after(info)
    }
    switchTab(selected)
  }
  new MutationObserver(() => switchTab(selected)).observe(history, {
    attributes: true,
    attributeFilter: ['hidden'],
  })
  if(new URLSearchParams(location.search).get('library')==='1')window.addEventListener('DOMContentLoaded',()=>showView('history'))
  mobile.addEventListener('change', layout)
  layout()
})()

// Shared website queue in Telegram: independent of the legacy bot submission path.
;(() => {
  const header = document.querySelector('.shell > .header')
  const historyView = document.getElementById('view-history')
  if (!header || !historyView || typeof showView !== 'function' ||
      typeof isWeb !== 'function' || !isWeb() || !(typeof launchData==='function'?launchData():window.Telegram?.WebApp?.initData)) return
  const el = (tag, text, cls) => {
    const n = document.createElement(tag)
    if (text) n.textContent = text
    if (cls) n.className = cls
    return n
  }
  const styles = el('style', `
    .gs-queue-button{position:relative;flex:none;width:44px;height:44px;display:grid;place-items:center;border:1px solid var(--line);border-radius:14px;background:var(--panel);color:var(--text);margin-left:auto}
    .gs-queue-button svg{width:21px;height:21px}
    .gs-queue-badge{position:absolute;top:-3px;right:-3px;min-width:18px;height:18px;padding:0 4px;display:grid;place-items:center;border-radius:20px;background:var(--ac-mid);color:var(--on-ac);font-size:10px;font-weight:700}
    .gs-queue-button [hidden],.gs-queue-panel[hidden]{display:none!important}
    .gs-queue-panel{position:fixed;z-index:9000;top:calc(68px + var(--tg-content-safe-area-inset-top,0px));right:max(12px,calc((100vw - 540px)/2));width:min(360px,calc(100vw - 24px));max-height:calc(100dvh - 106px - var(--tg-content-safe-area-inset-top,0px));overflow:auto;overscroll-behavior:contain;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:18px;padding:14px;box-shadow:0 16px 48px #0007}
    .gs-queue-head,.gs-queue-row{display:flex;align-items:center;justify-content:space-between;gap:12px}
    .gs-queue-head button,.gs-queue-panel>button{min-height:44px;padding:8px 12px;border:1px solid var(--line);border-radius:12px}
    .gs-queue-row{padding:10px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
    .gs-queue-row small,.gs-queue-note{color:var(--muted);font-size:12px}
    .gs-queue-note{margin:8px 0}
    @media(max-width:899px){.shell:has(gs-mobile) .header{position:relative}.shell:has(gs-mobile) .header .gs-queue-button{position:absolute;right:4px;top:50%;transform:translateY(-50%);margin:0}}
    @media(max-width:360px){.header:has(.gs-queue-button) .brand{gap:4px}.header:has(.gs-queue-button) .brand strong{font-size:15px}}
  `)
  document.head.append(styles)
  const trigger = el('button', '', 'gs-queue-button')
  trigger.type = 'button'
  trigger.setAttribute('aria-label', 'Список генераций')
  trigger.setAttribute('aria-expanded', 'false')
  trigger.setAttribute('aria-controls', 'gs-shared-queue')
  trigger.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 6h13M7 12h13M7 18h13M3 6h.01M3 12h.01M3 18h.01"/></svg>'
  const badge = el('span', '', 'gs-queue-badge')
  badge.hidden = true
  trigger.append(badge)
  header.insertBefore(trigger, header.querySelector('.balancechip'))
  const panel = el('section', '', 'gs-queue-panel')
  panel.id = 'gs-shared-queue'
  panel.hidden = true
  panel.setAttribute('aria-label', 'Список генераций')
  const head = el('div', '', 'gs-queue-head')
  const close = el('button', 'Закрыть')
  close.type = 'button'
  head.append(el('strong', 'Список генераций'), close)
  const note = el('p', 'Готовые работы открой в библиотеке.', 'gs-queue-note')
  const status = el('p', '', 'gs-queue-note')
  status.setAttribute('role', 'status')
  const list = el('div')
  const library = el('button', 'В историю')
  library.type = 'button'
  panel.append(head, note, status, list, library)
  document.body.append(panel)
  const states = {queued:'В очереди', running:'Генерируем…', reconciliation:'Проверяем результат', needs_review:'Требует проверки', succeeded:'Готово', failed:'Ошибка'}
  const active = s => ['queued','running','reconciliation','needs_review'].includes(s)
  let timer, inFlight = null, currentProof = '', blockedProof = '', items = []
  function render() {
    const n = items.filter(x => active(x.status)).length
    badge.hidden = n === 0
    badge.textContent = String(n)
    list.replaceChildren()
    for (const x of items) {
      const row = el('div', '', 'gs-queue-row')
      row.append(el('b', x.model_name || 'Нейросеть'), el('small', x.status === 'failed' && x.refunded ? 'Ошибка · монеты возвращены' : (states[x.status] || 'Статус неизвестен')))
      list.append(row)
    }
  }
  function show(on) {
    panel.hidden = !on
    trigger.setAttribute('aria-expanded', String(on))
    if (on) poll()
    else if (!items.some(x => active(x.status))) clearTimeout(timer)
  }
  trigger.onclick = () => show(panel.hidden)
  close.onclick = () => {show(false);trigger.focus()}
  library.onclick = () => {show(false);showView('history')}
  document.addEventListener('keydown', e => {if (e.key === 'Escape' && !panel.hidden) {show(false);trigger.focus()}})
  document.addEventListener('click', e => {if (!panel.hidden && !panel.contains(e.target) && !trigger.contains(e.target)) show(false)})
  function schedule(delay) {clearTimeout(timer);if (!document.hidden) timer = setTimeout(poll, delay)}
  async function poll() {
    clearTimeout(timer)
    if (document.hidden || inFlight) return
    const proof = (typeof launchData==='function'?launchData():window.Telegram?.WebApp?.initData)
    if (!proof || (typeof authExpired !== 'undefined' && authExpired)) {
      items = [];render();status.textContent = 'Открой приложение заново из Telegram.';return
    }
    if (proof !== currentProof) {currentProof = proof;blockedProof = '';items = [];render()}
    if (proof === blockedProof) return
    const c = new AbortController()
    inFlight = c
    let retry = false
    const timeout = setTimeout(() => c.abort(), 12000)
    try {
      const res = await fetch('/api/miniapp/queue', {method:'POST', credentials:'omit', redirect:'error', signal:c.signal,
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({initData:proof})})
      if ((typeof launchData==='function'?launchData():window.Telegram?.WebApp?.initData) !== proof || (typeof authExpired !== 'undefined' && authExpired)) {items = [];render();return}
      if (res.status === 401 || res.status === 403) {
        blockedProof = proof;items = [];render();status.textContent = res.status === 401 ? 'Открой приложение заново из Telegram.' : 'Сначала отправь боту /start.';return
      }
      if (!res.ok) throw Error('queue unavailable')
      const body = await res.json()
      if (!body.ok || !Array.isArray(body.items)) throw Error('queue invalid')
      if ((typeof launchData==='function'?launchData():window.Telegram?.WebApp?.initData) !== proof || (typeof authExpired !== 'undefined' && authExpired)) {items = [];render();return}
      items = body.items.filter(x => x && typeof x.id === 'string' && typeof x.status === 'string')
      render();status.textContent = items.length ? '' : 'Пока нет задач.'
    } catch (e) {
      retry = !document.hidden
      status.textContent = 'Не удалось обновить очередь. Повторим автоматически.'
    } finally {
      clearTimeout(timeout);inFlight = null
      if (blockedProof !== proof && (!panel.hidden || items.some(x => active(x.status)) || retry)) {
        schedule(retry ? 30000 : panel.hidden ? 15000 : 4000)
      }
    }
  }
  document.addEventListener('visibilitychange', () => {if (document.hidden) {clearTimeout(timer);inFlight?.abort()} else poll()})
  document.addEventListener('gs-job-accepted', () => schedule(500))
  poll()
})()
