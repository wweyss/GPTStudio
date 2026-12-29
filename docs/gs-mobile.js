;(() => {
  if (
    typeof matchMedia !== 'function' ||
    !window.customElements ||
    !window.IntersectionObserver ||
    !Element.prototype.animate
  )
    return
  const mini = !!document.getElementById('view-home')
  if (mini && typeof showView !== 'function') return
  // Keep the original hero as a fallback and reuse the native studio actions.
  const base = document.querySelector(
    mini ? '#view-home > .hero' : 'main > .hero',
  )
  const workspace = !!document.querySelector('main#view') && !base
  if (!base && !workspace) return
  const mobile = matchMedia('(max-width:899px)')
  const paths = [
    'M3 10 12 3 21 10V21H15V14H9V21H3Z',
    'M12 2C14 9 7 9 8 14Q5 13 5 10C-2 26 25 26 20 11L17 6Q17 10 14 11Q16 5 12 2Z',
    'M12 3V21M3 12H21',
    'M3 12A9 9 0 1 0 6 5L3 8M3 3V8H8M12 7V12L16 14',
    'M16 8A4 4 0 1 1 8 8A4 4 0 1 1 16 8M4 21Q4 14 12 14T20 21',
    'M4 4H20V17H9L4 21Z M8 9H16 M8 12H13',
    'M3 3H21V21H3ZM3 17L9 11L15 17L18 14L21 17M15 8h1',
    'M2 6H15V18H2ZM15 10L22 6V18L15 14',
    'M9 17V5L20 3V15M9 17a3 3 0 1 1-3-3H9M20 15a3 3 0 1 1-3-3H20',
    'M3 18L15 6L18 9L6 21ZM12 9L15 12M6 3V9M3 6H9M19 14V20M16 17H22',
    'M12 21L3 12C-2 4 7 0 12 7C17 0 26 4 21 12Z',
    'M5 12H19M13 6L19 12L13 18',
    'M20 12H4M10 6L4 12L10 18',
    'M12 2V22M3 7L21 17M3 17L21 7M9 4L12 7L15 4M9 20L12 17L15 20',
    'M8 8H20V21H8ZM4 16V3H16',
    'M4 12L10 18L21 6',
    'M16 1L29 8.5V23.5L16 31L3 23.5V8.5ZM16 1V6L25 11L29 8.5M3 8.5L7 11L16 6M7 11V21L3 23.5M7 21L16 26V31M16 26L25 21L29 23.5M25 21V16L16 11L12 13.5V18.5L16 21L20 18.5L16 16',
  ]
  const ic = (n) =>
    '<svg viewBox="0 0 ' +
    (n == 16 ? '32 32' : '24 24') +
    '"><path d="' +
    paths[n] +
    '"/></svg>'
  paths.push(
    'M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0ZM5 11a7 7 0 0 0 14 0M12 18v4M9 22h6',
    'M3 7H7M11 7H21M3 17H13M17 17H21M7 5H11V9H7ZM13 15H17V19H13Z',
  )
  paths.push('M8 5V19M16 5V19', 'M6 4L19 12L6 20Z', 'M6 4V20L2 16M18 20V4L22 8')
  // Preserve Telegram's original navigation if the layout switches to desktop.
  function installDock() {
    const original = mini ? document.querySelector('nav.bottom') : null
    const saved = original ? [...original.childNodes] : []
    const dock = original || document.createElement('div')
    const css = document.createElement('style')
    css.textContent = `
@media (max-width:899px){
 body.gs-docked{--dock-safe:max(env(safe-area-inset-bottom,0px),var(--tg-content-safe-area-inset-bottom,0px));--dock-h:calc(68px + var(--dock-safe))}
 body.gs-docked:not(.gs-mini){padding-bottom:var(--dock-h)}
 body.gs-docked.studiomode #view{height:calc(100dvh - 72px - var(--dock-h))}
 body.gs-docked .libdock{bottom:calc(10px + var(--dock-h))}
 body.gs-docked[data-active-view=trends] .tmas.twall{height:calc(100dvh - 140px - var(--dock-h));min-height:0}
 html:has(body.gs-docked:not(.gs-mini)){overflow-x:clip;max-width:100%}
 body.gs-docked:not(.gs-mini)[data-active-view=trends] main#view{isolation:isolate;position:relative;z-index:0;min-width:0;max-width:100%;overflow-x:clip}
 body.gs-docked:not(.gs-mini)[data-active-view=trends] .tmas.twall{max-width:100%;overflow-x:clip}
 body.gs-docked:not(.gs-mini)[data-active-view=trends] .gs-dock{z-index:1000}
 body.gs-docked .gs-dock{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));align-items:center;gap:0;box-sizing:border-box;position:fixed;inset:auto auto 0 50%;transform:translateX(-50%);width:min(100%,560px);height:var(--dock-h);background:var(--panel,#180f14);border:1px solid var(--line,#402630);border-bottom:none;border-radius:20px 20px 0 0;padding:6px 4px calc(6px + var(--dock-safe));z-index:100;box-shadow:0 -4px 18px #09040847}
 body.gs-docked .gs-dock>button{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;padding:0;min-width:0;width:100%;height:54px;border:none;color:var(--muted,#d4bdc8);background:none;box-shadow:none;font:500 clamp(11px,3vw,13px)/1.15 system-ui,sans-serif;cursor:pointer;touch-action:manipulation;border-radius:15px}
 body.gs-mini .gs-dock{grid-template-columns:1fr .85fr 1.05fr 1fr .85fr}
 body.gs-mini .gs-dock>button{container-type:inline-size;white-space:nowrap}
 .gs-dock .short-label{display:none}
 @container (max-width:7em){
   .gs-dock [data-slot=history]>.full-label{display:none}
   .gs-dock [data-slot=history]>.short-label{display:inline}
 }
 @container (max-width:4.85em){
   .gs-dock :is([data-slot=profile],[data-slot=home])>.full-label{display:none}
   .gs-dock :is([data-slot=profile],[data-slot=home])>.short-label{display:inline}
 }
 body.gs-mini .gs-dock>button[data-slot=history]{white-space:nowrap;letter-spacing:-.2px}
 body.gs-docked .gs-dock>button[aria-current=page]{color:var(--ac-hi,#ff81a5);background:color-mix(in srgb,var(--panel,#180f14) 75%,var(--ac-hi,#ff81a5) 25%);box-shadow:none}
 body.gs-docked .gs-dock>button svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none}
 body.gs-docked .gs-dock>button[data-slot=studio] svg{width:44px;height:44px;padding:10px;box-sizing:border-box;margin-top:-20px;background:linear-gradient(130deg,var(--ac-mid,#ef5486),var(--ac-lo,#ad1549));color:white;border-radius:16px;box-shadow:0 3px 14px color-mix(in srgb,var(--ac-mid,#b71d50) 33%,transparent)}
 body.gs-docked .gs-dock>button:focus-visible{outline:2px solid var(--ac-hi,#ff93b2)}
 body.gs-docked:is(.drawer,.gated,[data-active-view=boot]) .gs-dock,body.gs-docked:has(dialog[open]) .gs-dock{visibility:hidden}
 body.gs-docked .genbar{bottom:var(--dock-h)}
 body.gs-docked .toast{bottom:calc(12px + var(--dock-h))}
}
@media (max-width:899px) and (max-height:520px){
 body.gs-docked:has(textarea:focus,input:focus,[contenteditable=true]:focus){--dock-h:0px}
 body.gs-docked:has(textarea:focus,input:focus,[contenteditable=true]:focus) .gs-dock{display:none}
}`
    document.head.append(css)
    const slots = ['home', 'trends', 'studio', 'history', 'profile']
    const labels = [
      'Главная',
      'Идеи',
      'Создать',
      'Библиотека',
      'Профиль',
    ]
    const targets = [
      '/',
      '/studio#trends',
      '/studio#studio',
      '/studio#library',
      '/studio#profile',
    ]
    function mark() {
      const hash = location.hash.slice(1).split('?')[0]
      const current = mini
        ? view === 'topup'
          ? 'profile'
          : view
        : !workspace
          ? 'home'
          : ['library', 'history'].includes(hash)
            ? 'history'
            : hash === 'trends'
              ? 'trends'
              : ['profile', 'wallet', 'topup', 'bonus'].includes(hash)
                ? 'profile'
                : 'studio'
      dock.querySelectorAll('[data-slot]').forEach((b) => {
        if (b.dataset.slot === current) b.setAttribute('aria-current', 'page')
        else b.removeAttribute('aria-current')
      })
    }
    function visit(i) {
      if (!workspace && i === 0) {
        window.scrollTo(0, 0)
        return
      }
      if (!workspace && window.gsAuth && !window.gsAuth.user) {
        window.gsAuth.open(targets[i])
        return
      }
      if (workspace && i > 0) {
        const hash = targets[i].slice(4)
        if (location.hash === hash) window.scrollTo(0, 0)
        else location.hash = hash
      } else location.assign(targets[i])
    }
    function layout() {
      if (!mobile.matches || (!mini && !workspace)) {
        if (!dock.classList.contains('gs-dock')) return
        if (mini) {
          if (view === 'trends' && location.hash !== '#ideas') showView('home')
          dock.replaceChildren(...saved)
          showView(view)
        } else dock.remove()
        dock.classList.remove('gs-dock')
        document.body.classList.remove('gs-docked', 'gs-mini')
        return
      }
      document.body.classList.add('gs-docked')
      if (mini) document.body.classList.add('gs-mini')
      else {
        dock.setAttribute('role', 'navigation')
        dock.setAttribute('aria-label', 'Главная навигация')
        document.body.append(dock)
      }
      dock.classList.add('gs-dock')
      dock.replaceChildren(
        ...slots.map((slot, i) => {
          const b = document.createElement('button')
          b.type = 'button'
          b.dataset.slot = slot
          if (mini && slot === 'history') {
            b.innerHTML = '<svg aria-hidden="true"><use href="#i-bookshelf"/></svg>'
          } else b.innerHTML = ic(i)
          if (mini) {
            b.setAttribute('aria-label', labels[i])
            const short = ['Домой', 'Идеи', 'Создать', 'Работы', 'Моё']
            for (const [kind, text] of [['short', short[i]], ['full', labels[i]]]) {
              const span = document.createElement('span')
              span.className = kind + '-label'
              span.textContent = text
              b.append(span)
            }
          } else b.append(labels[i])
          if (mini) {
            b.dataset.view = slot
            if (slot === 'studio') b.onclick = (event) => {
              if (view !== 'home' || !host.isConnected) return
              event.stopPropagation()
              launch(null)
            }
          }
          else b.onclick = () => visit(i)
          return b
        }),
      )
      mark()
    }
    mobile.addEventListener('change', layout)
    if (workspace) window.addEventListener('hashchange', mark)
    layout()
  }
  if (workspace) return
  const host = document.createElement('gs-mobile')
  // Bridge the active document theme into the shadow tree (unregistered theme variables may not inherit).
  function syncHostTheme() {
    const cs = getComputedStyle(document.documentElement)
    const bs = getComputedStyle(document.body)
    for (const k of ['--bg','--panel','--panel-hi','--line','--text','--muted','--ac-hi','--ac-mid','--ac-lo','--on-ac']) {
      const v = (mini ? bs.getPropertyValue(k).trim() || cs.getPropertyValue(k).trim() : cs.getPropertyValue(k).trim() || bs.getPropertyValue(k).trim())
      if (v) host.style.setProperty(k,v)
      else host.style.removeProperty(k)
    }
  }
  new MutationObserver(syncHostTheme).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme','data-glow','class']})
  const styles = document.createElement('style')
  styles.textContent = `
gs-mobile{display:none}
@media(min-width:900px) and (prefers-reduced-motion:no-preference){main>.gs-replaced{animation:gs-desktop-enter .25s ease-out}@keyframes gs-desktop-enter{from{opacity:.65;transform:translateY(4px)}to{opacity:1;transform:translateY(0)}}}
@media(max-width:899px){
gs-mobile{display:block;width:100%;max-width:560px;margin:0 auto}
main>.gs-replaced,#view-home>.gs-replaced{display:none!important}
main>gs-mobile{padding:10px 8px 0;box-sizing:border-box;max-width:100%}
@media(min-width:600px){main>gs-mobile{max-width:760px;padding:14px 20px 0}body.gs-docked:not(.gs-mini) .gs-dock{width:min(100%,760px)}}
body.gs-docked:not(.gs-mini) .gs-dock{width:100%;max-width:none}
@media(prefers-reduced-motion:no-preference){main>gs-mobile{animation:gs-mobile-enter .25s ease-out}@keyframes gs-mobile-enter{from{opacity:.65;transform:translateY(4px)}to{opacity:1;transform:translateY(0)}}}
#view-home>gs-mobile{margin-bottom:20px}
body:has(#view-home>gs-mobile){background:var(--bg,#10090d)!important;--accent:var(--ac-hi,#f65b89);--mint:var(--ac-hi,#ff94b3)}
.shell:has(gs-mobile) .header{display:flex;justify-content:center;min-height:44px;padding:0;gap:0}
.shell:has(gs-mobile) .header .balancechip,.shell:has(gs-mobile) .brand small{display:none!important}
.shell:has(gs-mobile) .header .brand{flex:0 0 auto;min-height:44px}
.shell:has(gs-mobile) .brand .mark{display:flex;background:none;border:0;color:var(--ac-hi,#ff7097);box-shadow:none;width:29px;height:29px}
.shell:has(gs-mobile) .brand .mark::before{display:none!important}
main>gs-mobile[data-live]~#trends:not(:target){display:none!important}
.shell:has(gs-mobile) .mark .lgsvg{width:28px;height:28px}
.shell:has(gs-mobile) .brand strong{font-size:20px}
.shell:has(gs-mobile) .pagehead .ny-snow-btn{width:44px;height:44px;margin-top:8px}
main:has(>gs-mobile)>gs-mobile{margin-top:0}

}
`
  document.head.append(styles)
  const el = host.attachShadow({ mode: 'open' }),
    $ = (sel) => el.querySelector(sel)
  const keys = ['text', 'image', 'video', 'music', 'edit'],
    names = ['Чат', 'Фото', 'Видео', 'Музыка', 'Правка']
  const fields = {
    text: 'text-prompt',
    image: 'prompt',
    video: 'prompt',
    edit: 'edit-prompt',
    music: 'music-prompt',
  }
  let key = 'image',
    items = [],
    drafts = {},
    loaded = false
  const reduced = matchMedia('(prefers-reduced-motion: reduce)'),
    pref = { lite: false }
  let stopped = false,
    seen = false,
    anim = null,
    offset = 0

  function sync() {
    if (!anim) return
    if (
      pref.lite ||
      reduced.matches ||
      stopped ||
      !seen ||
      document.hidden ||
      $('dialog[open]')
    )
      anim.pause()
    else anim.play()
  }
  const io = new IntersectionObserver(
    (entries) => {
      for (let x of entries)
        if (x.target == $('.ribbon')) {
          seen = x.isIntersecting
          sync()
        }
    },
    { threshold: 0 },
  )
  document.addEventListener('visibilitychange', sync)
  function stopBelt() {
    let r = $('.ribbon'),
      b = $('.belt')
    if (!r || !b) return
    if (anim) {
      offset =
        (r.scrollLeft +
          r.getBoundingClientRect().left +
          parseFloat(getComputedStyle(r).paddingLeft) -
          b.getBoundingClientRect().left) %
        b.firstElementChild.offsetWidth
      anim.cancel()
      anim = null
      r.scrollLeft = Math.round(offset)
    } else offset = r.scrollLeft
  }
  function flow() {
    let r = $('.ribbon'),
      b = $('.belt'),
      f = $('.flow')
    if (!r) return
    let allow = !(pref.lite || reduced.matches)
    f.disabled = !allow
    f.innerHTML = allow
      ? stopped
        ? ic(20) + 'Пуск'
        : ic(19) + 'Пауза'
      : 'Вручную'
    f.setAttribute(
      'aria-label',
      allow
        ? stopped
          ? 'Запустить ленту'
          : 'Остановить ленту'
        : 'Листайте вручную',
    )
    if (!allow || stopped || anim) return
    const w = b.firstElementChild.offsetWidth
    if (!w) return
    const pos = r.scrollLeft % w
    r.scrollLeft = 0
    anim = b.animate(
      [{ transform: 'translateX(0)' }, { transform: 'translateX(-50%)' }],
      { duration: w * 130, iterations: Infinity, easing: 'linear' },
    )
    anim.currentTime = pos * 130
    sync()
  }
  function hold() {
    if (!anim) return
    stopped = true
    stopBelt()
    flow()
  }
  let drag = null,
    skip = false
  el.addEventListener(
    'pointerdown',
    (e) => {
      skip = false
      const r = e.target.closest('.ribbon')
      if (!r || !e.isPrimary || e.button !== 0) return
      hold()
      if (e.pointerType === 'mouse' && !e.target.closest('.compare'))
        drag = { r, id: e.pointerId, x: e.clientX, left: r.scrollLeft }
    },
    { passive: true },
  )
  el.addEventListener('dragstart', (e) => {
    if (e.target.closest('.ribbon')) e.preventDefault()
  })
  window.addEventListener('pointermove', (e) => {
    if (!drag || drag.id !== e.pointerId) return
    const dx = e.clientX - drag.x
    if (!skip && Math.abs(dx) < 5) return
    if (!skip) {
      skip = true
      drag.r.setPointerCapture(e.pointerId)
      drag.r.classList.add('drag')
    }
    drag.r.scrollLeft = drag.left - dx
  })
  function endDrag() {
    if (drag) {
      drag.r.classList.remove('drag')
      drag = null
    }
  }
  for (const type of ['pointerup', 'pointercancel', 'blur'])
    window.addEventListener(type, endDrag)
  el.addEventListener(
    'click',
    (e) => {
      if (skip && e.detail) {
        e.stopImmediatePropagation()
        e.preventDefault()
        skip = false
      }
    },
    true,
  )
  // Chromium sometimes dispatches the vertical wheel to the parent scroller.
  base.parentElement.addEventListener(
    'wheel',
    (e) => {
      if (e.ctrlKey || e.metaKey || !e.cancelable || !mobile.matches) return
      const r = $('.ribbon')
      const target = el.elementFromPoint(e.clientX, e.clientY)
      if (
        document.elementFromPoint(e.clientX, e.clientY) !== host ||
        !target ||
        !r.contains(target)
      )
        return
      const delta =
        (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) *
        (e.deltaMode === 1 ? 18 : e.deltaMode === 2 ? r.clientWidth : 1)
      if (!delta) return
      hold()
      if (
        (delta < 0 && r.scrollLeft <= 0) ||
        (delta > 0 && r.scrollLeft + r.clientWidth >= r.scrollWidth - 1)
      )
        return
      e.preventDefault()
      r.scrollLeft += delta
    },
    { passive: false },
  )
  el.addEventListener('focusin', (e) => {
    if (e.target.closest('.ribbon') && e.target.matches(':focus-visible'))
      hold()
  })
  el.innerHTML = `<style>
 :host{display:block;color:var(--text,#fff4f7);font:15px/1.35 system-ui,sans-serif;--pad:14px;container-type:inline-size}
 *{box-sizing:border-box}button,textarea,select{color:inherit;font:inherit;border:0;background:none;margin:0;padding:0}
 button,select{min-height:44px;cursor:pointer;touch-action:manipulation}
 svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;vertical-align:middle}
 .root{background:radial-gradient(ellipse at 70% 29%,color-mix(in srgb,var(--ac-mid,#67162f) 32%,transparent),transparent 42%),radial-gradient(ellipse at 0% 32%,color-mix(in srgb,var(--ac-lo,#751939) 38%,transparent),transparent 44%),var(--bg,#10090d);padding:18px var(--pad) 14px;border-radius:22px;text-align:left}
 h1{text-align:center;font-size:clamp(25px,7.6cqw,35px);line-height:1.08;letter-spacing:-1px;margin:0 0 20px}
 b,.flow,svg{color:var(--ac-hi,#ff7097)}
 .box{padding:14px;background:var(--panel,#201218);border:1px solid #ffffff20;border-radius:22px}
 strong{font-size:17px}.tools{display:grid;grid-template-columns:repeat(5,1fr);margin:12px -8px;gap:2px}
 .tools button{font-size:12px;display:grid;place-items:center;gap:4px;padding:8px 0;border-radius:14px}
 .tools svg{color:inherit}.go,[aria-pressed=true]{background:linear-gradient(125deg,var(--ac-mid,#ee547f),var(--ac-lo,#a91444));font-weight:600}
 .upload{width:100%;min-height:44px;margin-bottom:10px;border-radius:14px;background:var(--panel-hi);color:var(--ac-hi);border:1px dashed var(--line);font-size:15px}
 .upload[hidden]{display:none}
 .go,textarea{width:100%;border-radius:16px;padding:13px;font-size:16px}
 textarea{background:var(--bg,#100a0e);border:1px solid #ffffff17;resize:vertical;display:block;margin-bottom:12px;min-height:86px}
 .row{display:flex;align-items:center;justify-content:space-between;margin:13px 0 8px;gap:6px;flex-wrap:wrap}
 .row strong{font-size:19px}.flow,select{border-radius:22px;background:var(--panel-hi,#24171e);padding:0 10px;font-size:13px;border:1px solid #ffffff19}
 .flow svg{width:16px;margin-right:4px}.ribbon{overflow-x:auto;overscroll-behavior-x:contain;touch-action:pan-x pan-y pinch-zoom;scrollbar-width:none;user-select:none;cursor:grab}
 .belt,.group{display:flex;width:max-content}.card{width:clamp(128px,41cqw,190px);aspect-ratio:3/4;border-radius:17px;overflow:hidden;position:relative;margin-right:10px;background:var(--panel-hi,#341b26);cursor:grab}
 .compare{position:relative;width:100%;height:100%;touch-action:pan-y;cursor:ew-resize}
 .compare img{position:absolute;inset:0;pointer-events:none}
 .compare img+img{clip-path:inset(0 calc(100% - var(--split,50%)) 0 0)}
 .compare::after{content:"";position:absolute;inset:0 auto 0 var(--split,50%);width:1.5px;background:white;pointer-events:none}
 .card span{pointer-events:none}
 dialog .compare{height:34dvh}dialog .compare img,dialog video{width:100%;height:34dvh;object-fit:contain}
 dialog .close{z-index:2}
 .card img{width:100%;height:100%;object-fit:cover;pointer-events:none}.card span{position:absolute;inset:auto 0 0;text-align:left;padding:36px 10px 12px;background:linear-gradient(transparent,color-mix(in srgb,var(--bg,#10090d) 96%,transparent));font-size:14px;font-weight:650;overflow-wrap:anywhere}
 [hidden]{display:none!important}.drag *{cursor:grabbing}.note{font-size:14px;color:var(--ac-hi,#ffc2d2)}
 @container(max-width:335px){.root{padding-inline:8px}.box{padding:10px}.tools{grid-template-columns:repeat(6,1fr)}.tools button{grid-column:span 2}.tools button:nth-child(4){grid-column:2/span 2}.row strong{width:100%}}
 dialog{box-sizing:border-box;width:min(94vw,420px);max-height:88dvh;overflow:auto;background:var(--panel,#201218);color:var(--text,#fff4f7);border:1px solid var(--line,#78374c);border-radius:22px;padding:14px}
 dialog::backdrop{background:color-mix(in srgb,var(--bg,#10090d) 74%,transparent)}dialog img{width:100%;max-height:34dvh;object-fit:contain;border-radius:15px}dialog h2{margin:8px 0}dialog textarea{margin:10px 0 0}.close{position:absolute;right:13px;top:13px;border-radius:50%;width:44px;background:var(--panel,#1e1218);font-size:24px}.copy{color:var(--ac-hi,#ff94b3)}
 </style><div class="root"><h1>Все нейросети.<br><b>Одна платформа.</b></h1>
 <div class="box"><strong>Что вы хотите создать?</strong><div class="tools">${names.map((n, i) => '<button type="button" data-k="' + keys[i] + '">' + ic(5 + i) + n + '</button>').join('')}</div>
 ${mini ? '<button type="button" class="upload">＋ Загрузить фото</button><input type="file" hidden multiple accept="image/jpeg,image/png,image/webp">' : ''}
 <textarea rows="2" aria-label="Запрос"></textarea><button type="button" class="go">Создать</button>
 <div class="note" role="status"></div></div>
 <div class="feed" hidden><div class="row"><strong>Идеи</strong><select aria-label="Сортировка идей"><option>Подборка</option><option>По названию</option><option>По нейросети</option></select><button class="flow" type="button"></button></div>
 <div class="ribbon"><div class="belt"></div></div>${mini ? '' : '<a style="display:inline-flex;align-items:center;min-height:44px;color:var(--ac-hi,#ff91b3);text-decoration:none" href="/studio#trends">Все идеи →</a>'}</div></div>`
  if (mini) {
    const snow = document.getElementById('ny-snow-btn'),
      header = document.querySelector('.header')
    const profile = document.querySelector('#view-profile .pagehead')
    function moveSnow() {
      if (!snow || !profile) return
      if (mobile.matches) profile.append(snow)
      else header.insertBefore(snow, header.querySelector('.balancechip'))
    }
    moveSnow()
    mobile.addEventListener('change', moveSnow)
  }
  let oldLite = document.documentElement.classList.contains('gs-lite')
  new MutationObserver(() => {
    if (
      items.length &&
      mobile.matches &&
      document.documentElement.classList.contains('gs-lite') !== oldLite
    ) {
      oldLite = !oldLite
      draw()
    }
  }).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['class'],
  })
  const ta = $('textarea'),
    notice = $('.note')
  function choose(k) {
    key = k
    if (mini) {
      $('.upload').hidden = !['image','edit','video','music'].includes(k)
      $('.upload').textContent=k==='video'?'＋ Стартовое фото или видео MP4':k==='music'?'＋ Запись вокала для Suno':'＋ Загрузить фото'
    }
    el.querySelectorAll('[data-k]').forEach((b) =>
      b.setAttribute('aria-pressed', String(b.dataset.k === k)),
    )
    ta.placeholder = [
      'Задайте вопрос…',
      'Опишите изображение…',
      'Опишите сцену…',
      'Опишите музыку…',
      'Что изменить на фото?',
    ][keys.indexOf(k)]
    ta.maxLength = mini && k === 'edit' ? 10000 : mini && k === 'music' ? 3000 : 1000
    ta.hidden = mini && k === 'music' && !document.getElementById('music-prompt')
    ta.value = drafts[k] || ''
    $('.go').textContent = ta.hidden ? 'Открыть музыку' : 'Создать'
    notice.textContent = ''
  }
  if (mini) {
    // Image and video share a textarea. Match each edit to the current tool.
    for (const id of new Set(Object.values(fields))) {
      document.getElementById(id)?.addEventListener('input', (e) => {
        const mode = id === 'prompt' ? (tool === 'video' ? 'video' : 'image') :
          keys.find(k => fields[k] === id)
        drafts[mode] = e.target.value
        if (key === mode) ta.value = drafts[mode]
      })
    }
  }
  ta.oninput = () => {
    drafts[key] = ta.value
  }
  $('.tools').onclick = (e) => {
    const b = e.target.closest('button')
    if (b) choose(b.dataset.k)
  }
  function launch(t) {
    const k = t ? t.mode : key
    const prompt = t ? t.prompt : ta.value
    if (!mini) {
      if (t) {
        window.openTrendLightbox(t, host, (act) => {
          try {
            sessionStorage.setItem('gs.trend', JSON.stringify(t))
          } catch {}
          const url =
            '/studio#trends?open=' + encodeURIComponent(t.id) + '&act=' + act
          if (window.gsAuth && !window.gsAuth.user) {
            window.closeTrendLightbox(true)
            window.gsAuth.open(url)
          } else location.href = url
        })
        return
      }
      document.querySelector('#pmodes [data-m="' + k + '"]').click()
      const input = document.getElementById('pprompt')
      input.value = prompt
      input.dispatchEvent(new Event('input', { bubbles: true }))
      document.getElementById('pbox').requestSubmit()
      return
    }
    const input = document.getElementById(fields[k])
    const fail = (text) => {
      if (view === 'trends') {
        showToast(text)
        return
      }
      notice.textContent = text
      notice.scrollIntoView({ block: 'nearest' })
    }
    if (
      t &&
      (!t.model ||
        !models.some((m) => m.slot === t.model && m.kind === k && ready(m)))
    ) {
      fail(
        'Эта нейросеть сейчас недоступна в Mini App. Откройте каталог нейросетей.',
      )
      return
    }
    if (input && prompt.length > (k === 'edit' ? 500 : input.maxLength)) {
      fail('Промпт длиннее лимита Mini App. Выберите другую идею.')
      return
    }
    const currentText = (k === 'image' || k === 'video') && ideaKind !== k
      ? ideas[k].prompt : input?.value
    if (
      input &&
      prompt &&
      currentText &&
      currentText !== prompt &&
      !confirm('Заменить текущий текст в студии?')
    )
      return
    if (t) openModel(t.model)
    else {
      setTool(k === 'text' ? 'chat' : k)
      showView('studio')
    }
    if (input && prompt) {
      input.value = prompt
      input.dispatchEvent(new Event('input', { bubbles: true }))
    }
  }
  if (mini) {
    const picker = $('input[type=file]')
    const edit = document.getElementById('edit-prompt')
    $('.upload').onclick = () => {
      if (key === 'edit' && ta.value.length > 500) {
        notice.textContent = 'Для правки фото сократите запрос до 500 символов.'
        return
      }
      if(key==='music'&&!studioItems?.has('suno')){notice.textContent='Suno недоступна';return}
      picker.accept=key==='music'?'.mp3,.wav':key==='video'?'image/jpeg,image/png,image/webp,video/mp4':'image/jpeg,image/png,image/webp'
      picker.multiple=!['music','video'].includes(key)
      picker.click()
    }
    picker.onchange = () => {
      const files = Array.from(picker.files)
      picker.value = ''
      if (!files.length) return
      if(key==='video'||key==='music'){attachSource(key,files[0],ta.value).catch(e=>{notice.textContent=e.message});return}
      if (key === 'image') {
        setTool('image')
        const input = document.getElementById('prompt')
        if (ta.value && input.value && input.value !== ta.value && !confirm('Заменить текущий текст в студии?')) return
        if (!addReferences(files)) return
        if (ta.value) input.value = ta.value
        input.dispatchEvent(new Event('input', { bubbles: true }))
        renderGen()
        showView('studio')
        document.getElementById('gen-select').closest('.box').scrollIntoView({block:'start'})
        return
      }
      if (key !== 'edit') return
      if (ta.value && edit.value && ta.value !== edit.value && !confirm('Заменить текущий текст в фоторедакторе?')) return
      const before = editFiles.length
      addFiles(files)
      if (editFiles.length === before) return
      if (ta.value) edit.value = ta.value
      editPreset = 'custom'
      setTool('edit')
      showView('studio')
      document.getElementById('edit-previews').scrollIntoView({block:'center'})
    }
  }
  $('.go').onclick = () => launch(null)
  function preview(t, container = el) {
    if (!mini) {
      launch(t)
      return
    }
    const dialog = document.createElement('dialog')
    dialog.setAttribute('aria-label', 'Идея')
    dialog.innerHTML =
      '<button class="close" aria-label="Закрыть">×</button><img alt=""><h2></h2><b></b><textarea readonly aria-label="Промпт"></textarea><p></p><button class="copy">Копировать промпт</button><button class="go">В студию</button>'
    const get = (sel) => dialog.querySelector(sel)
    get('img').replaceWith(trendVisual(t, true))
    get('h2').textContent = t.title
    get('b').textContent = t.badge
    get('textarea').value = t.prompt
    if (t.prompt.length > (studioItems ? 4000 : 1000)) {
      get('p').textContent =
        studioItems ? 'Запрос длиннее 4 000 символов. Скопируйте его для редактирования.' : 'Обновите каталог в профиле, чтобы открыть длинный запрос.'
      get('.go').hidden = true
    }
    get('.close').onclick = () => dialog.close()
    get('.copy').onclick = async () => {
      try {
        await navigator.clipboard.writeText(t.prompt)
        get('.copy').textContent = 'Скопировано'
      } catch {
        get('textarea').select()
        get('.copy').textContent = 'Скопируйте выделенный текст'
      }
    }
    get('.go').onclick = () => {
      dialog.close()
      launch(t)
    }
    dialog.onclose = () => {
      dialog.remove()
      sync()
    }
    container.append(dialog)
    dialog.showModal()
    sync()
  }
  // The gallery uses the same validated feed, modal and model checks as Home.
  let gallery = null
  function installGallery() {
    const section = document.createElement('section')
    section.className = 'view'
    section.id = 'view-trends'
    section.hidden = true
    gallery = section.attachShadow({ mode: 'open' })
    gallery.append($('style').cloneNode(true))
    const panel = document.createElement('div')
    panel.innerHTML = `<style>
      :host([hidden]){display:none!important}
      .tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
      .tiles .card{width:100%;margin:0;cursor:pointer}
      .tiles .card img{display:block}
      .row button{color:var(--ac-hi,#ff9aba)}
      .row select{max-width:100%}
      .tiles .card span{font-size:clamp(13px,3.8cqw,16px)}
    </style><div class="row"><h2>Идеи</h2><button type="button">Нейросети →</button></div>
    <div class="row"><select aria-label="Сортировка идей"><option>Подборка</option><option>По названию</option><option>По нейросети</option></select><span role="status">Загрузка…</span></div>
    <div class="tiles"></div><button hidden class="go" type="button">Повторить загрузку</button>`
    gallery.append(panel)
    panel.querySelector('button').onclick = () => showView('models')
    panel.querySelector('select').onchange = fillGallery
    panel.querySelector('.go').onclick = () => {
      loaded = false
      panel.querySelector('.go').hidden = true
      panel.querySelector('[role=status]').textContent = 'Загрузка…'
      mount()
    }
    panel.querySelector('.tiles').onclick = (e) => {
      const card = e.target.closest('[data-id]')
      const trend = card && items.find((t) => t.id === card.dataset.id)
      if (trend) preview(trend, gallery)
    }
    document.getElementById('view-home').after(section)
    views.push('trends')
  }
  function fillGallery() {
    if (!gallery) return
    gallery.querySelector('[role=status]').textContent = items.length
      ? 'Идеи · ' + items.length
      : 'Нет доступных идей'
    gallery.querySelector('.go').hidden = !!items.length
    const grid = gallery.querySelector('.tiles')
    grid.replaceChildren()
    addCards(grid, sortedItems(gallery.querySelector('select')))
  }
  function sortedItems(select) {
    const list = items.slice(),
      sort = select.selectedIndex
    if (sort)
      list.sort((a, b) =>
        a[sort === 1 ? 'title' : 'badge'].localeCompare(
          b[sort === 1 ? 'title' : 'badge'],
          'ru',
        ),
      )
    return list
  }
  function trendVisual(t, expanded = false) {
    const img = new Image()
    img.alt = ''
    img.loading = 'lazy'
    img.decoding = 'async'
    if (t.kind === 'video') {
      const poster = t.media_url + (t.media_url.includes('?') ? '&' : '?') + 'part=poster'
      if (!expanded) {
        img.src = poster
        return img
      }
      const video = document.createElement('video')
      video.controls = video.playsInline = true
      video.poster = poster
      video.src = t.media_url
      return video
    }
    img.src = t.media_url
    if (!t.before_url) return img
    const box = document.createElement('div')
    box.className = 'compare'
    const before = new Image()
    before.loading = 'lazy'
    before.alt = 'До'
    before.src = t.before_url
    box.append(img, before)
    let start = null, moved = false
    const place = (x) => box.style.setProperty('--split', Math.min(100, Math.max(0, x)) + '%')
    box.onpointerdown = (e) => {
      if (!e.isPrimary || e.button !== 0) return
      start = e.clientX
      moved = false
      box.setPointerCapture(e.pointerId)
    }
    box.onpointermove = (e) => {
      if (start === null && e.pointerType !== 'mouse') return
      if (start !== null && Math.abs(e.clientX - start) > 6) moved = true
      const rect = box.getBoundingClientRect()
      place((e.clientX - rect.left) * 100 / rect.width)
    }
    box.onpointercancel = box.onpointerup = () => { start = null }
    box.onclick = (e) => {
      if (moved) e.stopPropagation()
      moved = false
    }
    if (expanded) {
      box.tabIndex = 0
      box.setAttribute('aria-label', 'Сравнить до и после')
      box.onkeydown = (e) => {
        if (!['ArrowLeft', 'ArrowRight'].includes(e.key)) return
        e.preventDefault()
        place(parseFloat(box.style.getPropertyValue('--split') || '50') + (e.key === 'ArrowLeft' ? -5 : 5))
      }
    }
    return box
  }
  function addCards(group, list) {
    for (const t of list) {
      const card = document.createElement('button'),
        label = document.createElement('span')
      card.type = 'button'
      card.className = 'card'
      card.dataset.id = t.id

      label.textContent = t.title.slice(0, 52)
      card.append(trendVisual(t), label)
      group.append(card)
    }
  }
  function draw() {
    stopBelt()
    io.disconnect()
    seen = false
    const group = document.createElement('div')
    group.className = 'group'
    addCards(group, sortedItems($('select')).slice(0, 10))
    const r = $('.ribbon'),
      belt = $('.belt')
    belt.replaceChildren(group)
    $('.feed').hidden = !items.length
    if (!mini) host.toggleAttribute('data-live', !!items.length)
    if (!items.length) return
    pref.lite =
      group.offsetWidth <= r.clientWidth ||
      document.documentElement.classList.contains('gs-lite')
    if (!pref.lite && !reduced.matches) {
      const clone = document.createElement('div')
      clone.className = 'group'
      addCards(clone, sortedItems($('select')).slice(0, 10))
      clone.setAttribute('aria-hidden', 'true')
      clone.querySelectorAll('button').forEach((b) => (b.tabIndex = -1))
      belt.append(clone)
    }
    r.scrollLeft = 0
    io.observe(r)
    flow()
  }
  $('.belt').onclick = (e) => {
    const b = e.target.closest('[data-id]')
    if (b) {
      const t = items.find((t) => t.id === b.dataset.id)
      if (t) preview(t)
    }
  }
  $('.flow').onclick = () => {
    if (anim) hold()
    else {
      stopped = false
      flow()
    }
  }
  $('select').onchange = draw
  reduced.addEventListener('change', () => {
    if (items.length && mobile.matches) draw()
  })
  async function mount() {
    if (!mobile.matches) {
      stopBelt()
      io.disconnect()
      if (!mini && host.isConnected) {
        const input = document.getElementById('pprompt')
        const mode = document.querySelector('#pmodes [data-m="' + key + '"]')
        if (mode && input) { if(mode.getAttribute('aria-pressed')!=='true') mode.click(); input.value = ta.value; input.dispatchEvent(new Event('input',{bubbles:true})) }
      }
      if (mini && view === 'trends') await loadIdeas()
      return
    }
    syncHostTheme()
    if (!mini) {
      const active = document.querySelector('#pmodes [aria-pressed=true],#pmodes [aria-selected=true],#pmodes .active')
      const input = document.getElementById('pprompt')
      if (active && keys.includes(active.dataset.m)) { if(input) drafts[active.dataset.m]=input.value; choose(active.dataset.m) }
    }
    if (!host.isConnected) {
      base.before(host)
      base.classList.add('gs-replaced')
    }
    await loadIdeas()
  }
  async function loadIdeas() {
    if (loaded) {
      if (items.length && mobile.matches) draw()
      return
    }
    loaded = true
    try {
      const res = await fetch('/api/public/site-trends?placement=trend', {
        credentials: 'same-origin',
      })
      if (!res.ok) return
      const d = await res.json()
      if (!d.ok || !Array.isArray(d.items)) return
      items = d.items
        .filter(
          (t) =>
            t &&
            /^\d+$/.test(t.id) &&
            /^\/api\/public\/site-trends\/\d+\/media(?:\?|$)/.test(
              t.media_url,
            ) &&
            (!t.mode || ['image', 'video'].includes(t.mode)) &&
            (!t.kind || ['image', 'before_after', 'video'].includes(t.kind)) &&
            typeof t.prompt === 'string' &&
            t.prompt.trim(),
        )
        .map((t) => ({
          id: String(t.id),
          mode: t.kind === 'video' ? 'video' : 'image',
          kind: t.kind === 'video' ? 'video' : t.before_url ? 'before_after' : 'image',
          before_url: /^\/api\/public\/(?:site-trends\/\d+|trends\/[0-9a-f-]{36})\/media\?part=before(?:&|$)/.test(t.before_url) ? t.before_url : '',
          title: String(t.title || (t.kind === 'video' ? 'Видео' : 'Фото')),
          prompt: t.prompt,
          media_url: t.media_url,
          model: String(t.model || ''),
          badge: String(t.label || t.badge || t.model || ''),
        }))
      if (mobile.matches) draw()
    } catch {
      /* The quick form remains available offline. */
    } finally {
      fillGallery()
    }
  }
  if (mini) installGallery()
  installDock()
  choose('image')
  if (mini && location.hash === '#ideas') showView('trends')
  mobile.addEventListener('change', mount)
  mount()
})()
