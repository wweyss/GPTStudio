// Mobile presentation only. The existing controls own drafts, prices and submission.
;(() => {
  const mini = document.getElementById('view-studio')
  const workspace = document.getElementById('view')
  if (
    (!mini && !workspace) ||
    !window.HTMLDialogElement?.prototype.showModal ||
    !window.matchMedia
  )
    return
  const narrow = matchMedia('(max-width:899px)')
  const style = document.createElement('style')
  style.textContent = `
@media (max-width:899px){

 #view-studio .pagehead{margin:4px 0 12px;padding:0}
 #view-studio .pagehead h1{margin:0 0 4px;letter-spacing:-.7px}
 #view-studio .box{margin-bottom:10px}
 #view-studio #prompt{height:clamp(92px,12dvh,118px);min-height:92px}
 #view-studio .muted,#view-studio .selecthint{margin:6px 0 0}
 #gen-bar #gen-go{display:block;line-height:1.35;font-size:15px;padding:10px 12px;border-radius:16px}
 #view-studio .pagehead .eyebrow{display:none}
 #view-studio .pagehead h1{font-size:24px}
 #view-studio .box{border-radius:20px;background:var(--panel);border:1px solid var(--line);padding:12px}
 #view-studio textarea,#view-studio select,#view-studio .mpbtn,#view-studio .filepick{border-radius:16px;background:var(--bg);color:var(--text);border:1px solid var(--line);font-size:16px;min-height:48px}
 #view-studio .mpbtn{display:flex;width:100%;justify-content:flex-start}
 #view-studio .mpbtn .mpc{margin-left:auto}
 #view-studio button,#gen-bar button{min-height:44px}
 #studio-tabs{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));border-radius:18px;background:var(--panel);padding:5px;gap:3px}
 #studio-tabs button{display:flex;align-items:center;justify-content:center;flex-direction:column;gap:5px;font:500 12px/1.2 system-ui;min-width:0;white-space:normal;padding:7px 0;border-radius:14px;color:var(--muted)}
 #studio-tabs svg,.gs-options svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none}
 #studio-tabs button[aria-pressed=true],#gen-bar button:not(:disabled),#view-studio .cta:not(:disabled),.gs-sheet .optrow button[aria-pressed=true]{background:linear-gradient(125deg,var(--ac-mid),var(--ac-lo));color:var(--on-ac);border-color:transparent;box-shadow:none}
 #gen-bar{background:linear-gradient(transparent,var(--bg) 15%);border:none}
 #gen-bar button,#view-studio .cta{border-radius:16px;min-height:48px}
 .gs-options{display:flex;align-items:center;gap:10px;justify-content:flex-start;text-align:left;width:100%;min-height:48px;padding:12px 14px;margin:0 0 14px;background:var(--panel);color:var(--text);border-radius:16px;border:1px solid var(--line);cursor:pointer;font:600 15px/1.3 system-ui}
 .gs-options span{flex:1;min-width:0}.gs-options svg,.gs-options b{color:var(--ac-hi)}.gs-options small{display:block;color:var(--muted);font-size:13px;font-weight:400;margin-top:3px;overflow-wrap:anywhere}
 .gs-options[hidden],.gs-stashed{display:none!important}
 .ucomposer:not(.libdock) .gs-options{background:var(--panel,#21151c);border-color:var(--line,#422736);color:var(--text,#fff);padding:9px 12px;margin:6px 0}
 .ucomposer .gs-options small{color:var(--muted,#d8bac7)}
 .ucomposer .gs-options svg,.ucomposer .gs-options b{color:var(--copper,#ff79a1)}
 .ucomposer:not(.libdock) .ubody textarea{font-size:16px}
 .ucomposer:not(.libdock) .mpbtn{min-height:44px;border-radius:16px}
 .ucomposer:not(.libdock){max-height:calc(100dvh - 82px - var(--dock-h,68px));overflow-y:auto;overscroll-behavior:contain}
 .ucomposer:not(.libdock):has(.enhtog.open){overflow:visible}
 body:has(.gs-sheet[open]){overflow:hidden}
 dialog.gs-sheet{box-sizing:border-box;position:fixed;inset:auto 0 0;margin:0 auto;width:min(100%,560px);max-width:100%;height:auto;max-height:88dvh;overflow:auto;overscroll-behavior:contain;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:26px 26px 0 0;padding:0 14px calc(14px + max(env(safe-area-inset-bottom,0px),var(--tg-content-safe-area-inset-bottom,0px)));box-shadow:0 -10px 40px #0006}
 .gs-sheet::backdrop{background:#070306a8}
 .gs-sheet .gs-top{display:flex;align-items:center;justify-content:space-between;position:sticky;top:0;z-index:5;background:var(--panel);padding:12px 0;gap:8px;font:700 20px/1.2 system-ui}
 .gs-sheet .gs-close,.gs-sheet .gs-done{min-height:44px;min-width:44px;border-radius:16px;background:var(--panel-hi,var(--panel));color:white;border:0;cursor:pointer;font:500 22px system-ui}
 .gs-sheet .gs-done{width:100%;margin-top:12px;background:linear-gradient(120deg,var(--ac-mid),var(--ac-lo));color:var(--on-ac);font-size:16px;font-weight:600;min-height:48px}
 .gs-sheet .gs-group{font:500 14px/1.4 system-ui;color:var(--muted);margin:12px 0 7px}
 .gs-sheet #gen-opts{border:none;background:none;box-shadow:none;padding:0}
 .gs-sheet button,.gs-sheet .filepick{min-height:44px}
 .gs-sheet .optrow,.gs-sheet .chips{display:flex;gap:6px;flex-wrap:wrap}
 .gs-sheet .optrow button,.gs-sheet .chips button,.gs-sheet .filepick{border-radius:14px;padding:8px 12px;background:var(--panel-hi,var(--panel));border:1px solid var(--line);color:white}
 .gs-sheet .optrow button{flex:auto}
 .gs-sheet .mpick,.gs-sheet .pp2{display:block;position:static;width:100%;max-width:none;white-space:normal}
 .gs-sheet .mpick>.mpbtn,.gs-sheet .pp2:not(.open)>.mppanel,.gs-sheet .pph{display:none!important}
 .gs-sheet .pp2>.ibtn{display:flex;width:100%;justify-content:flex-start;align-items:center;gap:10px;min-height:48px;border-radius:15px;background:var(--panel-hi,var(--panel));color:white;border:1px solid var(--line);padding:10px 14px;white-space:normal;text-align:left;font-size:15px}
 .gs-sheet .pp2>.ibtn::after{content:'⌄';margin-left:auto;color:var(--ac-hi)}
 .gs-sheet .pp2>.ibtn svg{width:20px;height:20px}
 .gs-sheet .pp2.open>.mppanel,.gs-sheet .mpick.open>.mppanel{display:flex!important;flex-direction:column;position:static!important;inset:auto!important;margin:6px 0;width:100%!important;max-width:100%!important;height:auto!important;max-height:none!important;transform:none!important;opacity:1!important;visibility:visible!important;pointer-events:auto!important;overflow:visible;box-shadow:none;border:0;border-radius:16px;background:var(--bg);color:white;box-sizing:border-box}
 .gs-sheet .mpo,.gs-sheet .opt{border-radius:14px;min-height:48px}
 .gs-sheet :is(.mpo,.opt,.sty).sel{background:rgba(var(--ac),.16);border-color:var(--ac-hi)}
 .gs-sheet .fsearch{font-size:16px;min-height:44px}
 .gs-sheet .famsub:not([hidden]){position:static!important;max-width:100%;width:100%;transform:none!important}
 .gs-sheet .mplist,.gs-sheet .fbody{max-height:52dvh;overflow:auto}
 .gs-sheet .sgrid{grid-template-columns:repeat(3,minmax(0,1fr));width:100%}
 .gs-sheet [hidden]{display:none!important}
 @media(prefers-reduced-motion:no-preference){.gs-sheet[open]{animation:gs-rise .19s ease-out}@keyframes gs-rise{from{transform:translateY(25%);opacity:.5}}}
}
@media(min-width:900px){.gs-options{display:none!important}}
`
  document.head.append(style)
  const button = (name, cls) => {
    const b = document.createElement('button')
    b.type = 'button'
    b.className = cls
    b.textContent = name
    return b
  }
  let dismiss = null
  // Borrow the real controls while the sheet is open. They keep their input,
  // file handles, server-dependent restrictions and bound event handlers.
  function openSheet(title, controls, trigger, isPicker = false) {
    if (dismiss || !controls.length) return
    const dlg = document.createElement('dialog')
    dlg.className = 'gs-sheet'
    dlg.setAttribute('aria-label', title)
    const top = document.createElement('div')
    top.className = 'gs-top'
    const close = button('×', 'gs-close')
    close.setAttribute('aria-label', 'Закрыть')
    top.append(title, close)
    dlg.append(top)
    const positions = controls.map(([node, name]) => {
      const location = document.createComment('mobile control')
      node.before(location)
      if (name) {
        const label = document.createElement('div')
        label.className = 'gs-group'
        label.textContent = name
        dlg.append(label)
      }
      node.classList.remove('gs-stashed')
      dlg.append(node)
      return [location, node]
    })
    if (!isPicker) {
      const done = button('Готово', 'gs-done')
      done.onclick = () => dismiss?.()
      dlg.append(done)
    }
    const observer = new MutationObserver(() => {
      if (
        !positions.every(([slot]) => slot.isConnected) ||
        (isPicker && !controls[0][0].classList.contains('open'))
      )
        finish()
    })
    function finish() {
      if (dismiss !== finish) return
      dismiss = null
      observer.disconnect()
      for (const [slot, node] of positions) {
        if (!isPicker) node.classList.add('gs-stashed')
        if (node.classList.contains('mpick')) {
          node.classList.remove('open')
          node.querySelector('.mpbtn')?.setAttribute('aria-expanded', 'false')
        } else node.close?.()
        slot.replaceWith(node)
      }
      if (dlg.open) dlg.close()
      dlg.remove()
      if (trigger.isConnected) trigger.focus({ preventScroll: true })
    }
    dismiss = finish
    observer.observe(mini || workspace, { childList: true, subtree: true })
    if (isPicker)
      observer.observe(controls[0][0], {
        attributes: true,
        attributeFilter: ['class'],
      })
    close.onclick = finish
    dlg.onclose = finish
    dlg.onclick = (e) => {
      if (e.target === dlg && e.clientY < dlg.getBoundingClientRect().top)
        finish()
    }
    document.body.append(dlg)
    dlg.showModal()
  }
  document.addEventListener(
    'click',
    (e) => {
      if (!narrow.matches || dismiss) return
      const btn = e.target.closest('.mpbtn')
      const root = btn?.closest(
        '#view-studio .mpick, .ucomposer:not(.libdock) .mpick',
      )
      if (!root) return
      // Native model pickers toggle their open state in their own click handler.
      setTimeout(() => {
        if (
          narrow.matches &&
          root.isConnected &&
          root.classList.contains('open')
        )
          openSheet('Нейросеть', [[root]], btn, true)
      })
    },
    true,
  )
  const icon = (d) =>
    '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="' + d + '"/></svg>'
  function settings() {
    const b = button('', 'gs-options')
    b.setAttribute('aria-haspopup', 'dialog')
    b.innerHTML =
      icon('M3 7H7M11 7H21M3 17H13M17 17H21M7 5H11V9H7ZM13 15H17V19H13Z') +
      '<span>Настройки<small></small></span><b aria-hidden="true">›</b>'
    return b
  }
  const id = (x) => document.getElementById(x)
  if (mini) {
    const tabs = id('studio-tabs')
    const labels = {
      image: ['Фото', 'M3 3H21V21H3ZM3 17L9 11L15 17L18 14L21 17M15 8h1'],
      chat: ['Чат', 'M4 4H20V17H9L4 21Z M8 9H16 M8 12H13'],
      video: ['Видео', 'M2 6H15V18H2ZM15 10L22 6V18L15 14'],
      music: [
        'Музыка',
        'M9 17V5L20 3V15M9 17a3 3 0 1 1-3-3H9M20 15a3 3 0 1 1-3-3H20',
      ],
      edit: [
        'Правка',
        'M3 18L15 6L18 9L6 21ZM12 9L15 12M6 3V9M3 6H9M19 14V20M16 17H22',
      ],
    }
    const originals = [...tabs.children].map((b) => [b, b.innerHTML])
    const opts = id('gen-opts'),
      chips = id('chips'),
      b = settings()
    opts.before(b)
    const video = () => !id('opt-video').hidden
    function update() {
      const selected = opts.querySelector(
        (video() ? '#dur-row' : '#count-row') + ' [aria-pressed=true]',
      )
      b.querySelector('small').textContent = video()
        ? 'Видео · ' +
          selected.textContent +
          (id('frame-prev').children.length ? ' · кадр добавлен' : '')
        : 'Фото · ' + selected.textContent + ' · стили'
    }
    b.onclick = () =>
      openSheet(
        'Настройки',
        video() ? [[opts]] : [[opts], [chips, 'Добавить стиль в запрос']],
        b,
      )
    new MutationObserver(update).observe(opts, {
      subtree: true,
      attributes: true,
      childList: true,
    })
    function layout() {
      dismiss?.()
      opts.classList.toggle('gs-stashed', narrow.matches)
      chips.classList.toggle('gs-stashed', narrow.matches)
      for (const [tab, html] of originals) {
        const [label, d] = labels[tab.dataset.tool]
        tab.innerHTML = narrow.matches ? icon(d) + label : html
      }
      update()
    }
    narrow.addEventListener('change', layout)
    layout()
  } else {
    let last = null,
      controlObserver = null
    function enhance() {
      const form = workspace.querySelector('.ucomposer:not(.libdock)')
      if (form === last) return
      dismiss?.()
      controlObserver?.disconnect()
      last = form
      if (!form) return
      const group = form.querySelector('.upills')
      if (!group) return
      const nodes = [
        ...group.querySelectorAll(':scope > .pp2, :scope > .thinkw > .pp2'),
      ]
      if (!nodes.length) return
      const b = settings()
      form.querySelector('.ucomp-bar').before(b)
      const choices = () =>
        nodes.filter((n) => !n.hidden && n.style.display !== 'none')
      const update = () => {
        const visible = choices()
        b.hidden = !visible.length
        b.querySelector('small').textContent = visible
          .map(
            (n) =>
              (n.classList.contains('pcount') ? '× ' : '') +
              n.querySelector('.ibtn').textContent.trim(),
          )
          .filter(Boolean)
          .join(' · ')
      }
      b.onclick = () =>
        openSheet(
          'Настройки',
          choices().map((n) => [
            n,
            n.heading ||
              n.title ||
              (n.classList.contains('stylepp') ? 'Стиль' : 'Параметры'),
          ]),
          b,
        )
      controlObserver = new MutationObserver(update)
      for (const n of nodes) {
        n.classList.add('gs-stashed')
        controlObserver.observe(n, {
          attributes: true,
          childList: true,
          subtree: true,
          characterData: true,
        })
      }
      update()
    }
    new MutationObserver(enhance).observe(workspace, { childList: true })
    narrow.addEventListener('change', () => dismiss?.())
    enhance()
  }
})()
