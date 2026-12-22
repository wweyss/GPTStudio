/* 2D trend engine: a JSON template (static/trends/<dir>/template.json) drives a canvas animation over the user's photo / video.
   A layer is the cut-out pet with keyframes {t, x, y, scale, rot, flipX, ease} (x, y = centre as a fraction of the canvas,
   scale = longest side as a fraction of its width) and an optional sine `bob`. A new trend needs JSON only, no rendering code.
   Everything is rendered on the device; the watermark-free pass is bought on the server (/api/web/trend-export). */
;(() => {
  const EASE = {
    linear: (p) => p,
    inOut: (p) => p * p * (3 - 2 * p),
    outBack: (p) => 1 + 2.70158 * Math.pow(p - 1, 3) + 1.70158 * Math.pow(p - 1, 2),
  }
  const mix = (a, b, p) => a + (b - a) * p

  /* Pose of a layer at time t, or null while it has not appeared yet. Pure. */
  function pose(layer, t) {
    const keys = layer.keys
    if (t < keys[0].t) return null
    let i = 0
    while (i + 1 < keys.length && keys[i + 1].t <= t) i++
    const a = keys[i], b = keys[i + 1] || a
    const p = b === a ? 1 : (EASE[b.ease] || EASE.linear)((t - a.t) / (b.t - a.t))
    const value = (name, fallback) => mix(a[name] ?? fallback, b[name] ?? a[name] ?? fallback, p)
    let flipX = false
    for (let k = 0; k <= i; k++) if (keys[k].flipX !== undefined) flipX = keys[k].flipX
    const out = { x: value('x', 0.5), y: value('y', 0.5), scale: value('scale', 0.3), rot: value('rot', 0), flipX }
    const bob = layer.bob
    if (bob && keys.length > 1 && t >= keys[1].t) {   // the rhythm starts once the sprite has landed
      const wave = Math.sin(2 * Math.PI * bob.hz * (t - keys[1].t) + (bob.phase || 0))
      out.x += (bob.x || 0) * wave
      out.rot += (bob.rot || 0) * wave
    }
    return out
  }

  const sizeOf = (m) => [m.videoWidth || m.naturalWidth || m.width, m.videoHeight || m.naturalHeight || m.height]

  function renderFrame(ctx, tpl, { base, sprite, t, mirror, watermark }) {
    const W = ctx.canvas.width, H = ctx.canvas.height
    ctx.fillStyle = '#000'
    ctx.fillRect(0, 0, W, H)
    if (base) {
      const [w, h] = sizeOf(base)
      if (w && h) {
        const k = Math.max(W / w, H / h)
        ctx.drawImage(base, (W - w * k) / 2, (H - h * k) / 2, w * k, h * k)
      }
    }
    if (sprite) {
      for (const layer of tpl.layers) {
        const at = pose(layer, t)
        if (!at) continue
        const k = (at.scale * W) / Math.max(sprite.width, sprite.height)
        ctx.save()
        ctx.translate(at.x * W, at.y * H)
        ctx.rotate((at.rot * Math.PI) / 180)
        ctx.scale(at.flipX !== !!mirror ? -k : k, k)
        ctx.drawImage(sprite, -sprite.width / 2, -sprite.height / 2)
        ctx.restore()
      }
    }
    if (watermark) {
      ctx.save()
      ctx.font = '600 ' + Math.round(W * 0.03) + 'px system-ui, sans-serif'
      ctx.textAlign = 'right'
      ctx.fillStyle = 'rgba(255,255,255,.72)'
      ctx.shadowColor = 'rgba(0,0,0,.6)'
      ctx.shadowBlur = 8
      ctx.fillText('gptstudioai.ru', W - W * 0.035, H - W * 0.04)
      ctx.restore()
    }
  }

  const canvas = (w, h) => Object.assign(document.createElement('canvas'), { width: Math.max(1, w), height: Math.max(1, h) })

  /* The image shrunk to <= max px and cropped to its visible pixels. */
  function trim(img, max = 640) {
    const [w, h] = sizeOf(img), k = Math.min(1, max / Math.max(w, h))
    const c = canvas(Math.round(w * k), Math.round(h * k)), x = c.getContext('2d', { willReadFrequently: true })
    x.drawImage(img, 0, 0, c.width, c.height)
    const px = x.getImageData(0, 0, c.width, c.height).data
    let l = c.width, t = c.height, r = -1, b = -1
    for (let j = 0; j < c.height; j++)
      for (let i = 0; i < c.width; i++)
        if (px[(j * c.width + i) * 4 + 3] > 24) { l = Math.min(l, i); r = Math.max(r, i); t = Math.min(t, j); b = Math.max(b, j) }
    if (r < 0) return c
    const out = canvas(r - l + 1, b - t + 1)
    out.getContext('2d').drawImage(c, -l, -t)
    return out
  }

  const videoType = () => (window.MediaRecorder && HTMLCanvasElement.prototype.captureStream
    ? ['video/mp4;codecs=avc1.42E01E,mp4a.40.2', 'video/mp4', 'video/webm;codecs=vp9,opus', 'video/webm'].find((x) => MediaRecorder.isTypeSupported(x))
    : undefined)

  function loadImage(src) {
    return new Promise((ok, no) => {
      const img = new Image()
      img.onload = () => ok(img)
      img.onerror = () => no(new Error('image'))
      img.src = src
    })
  }

  function save(blob, name) {
    const url = URL.createObjectURL(blob), a = Object.assign(document.createElement('a'), { href: url, download: name })
    document.body.append(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 30000)
  }

  const h = (tag, props = {}, ...kids) => {
    const n = Object.assign(document.createElement(tag), props)
    n.append(...kids.filter(Boolean))
    return n
  }

  async function mount(root, { id, csrf, signedIn, openAuth, openTopup, coins = '🪙' }) {
    const box = h('div', { className: 'fx' }), note = h('div', { className: 'note fx-note', role: 'status' })
    root.append(box)
    let entry, tpl
    try {
      const index = await (await fetch('/static/trends/index.json')).json()
      entry = index.templates.find((x) => x.id === id) || index.templates[0]
      tpl = await (await fetch('/static/trends/' + entry.dir + '/template.json')).json()
    } catch (e) {
      box.append(h('div', { className: 'note', textContent: 'Не удалось загрузить тренд. Обновите страницу.' }))
      return
    }
    const dir = '/static/trends/' + entry.dir + '/'
    const view = h('canvas', { className: 'fx-canvas', width: tpl.canvas.w, height: tpl.canvas.h })
    view.setAttribute('aria-label', 'Предпросмотр тренда')
    const ctx = view.getContext('2d')
    const s = { base: null, baseUrl: '', pet: null, sprite: null, outline: true, mirror: false, clean: false, busy: false, price: 0, start: performance.now() }

    const rebuild = () => {
      s.sprite = s.pet && (s.outline ? window.GSCutout.outline(s.pet) : s.pet)
    }
    const say = (text) => { note.textContent = text }
    const draw = (t, watermark) => renderFrame(ctx, tpl, { base: s.base, sprite: s.sprite, t, mirror: s.mirror, watermark })
    const tick = (now) => {
      if (!view.isConnected) {
        if (s.base && s.base.pause) s.base.pause()
        if (s.baseUrl) URL.revokeObjectURL(s.baseUrl)
        return
      }
      if (!s.busy && !document.hidden) draw(((now - s.start) / 1000) % tpl.canvas.duration, !s.clean)
      requestAnimationFrame(tick)
    }

    // ---- 1. base photo / video
    const baseInput = h('input', { type: 'file', hidden: true, accept: 'image/jpeg,image/png,image/webp,video/mp4,video/webm' })
    baseInput.onchange = async () => {
      const file = baseInput.files[0]
      baseInput.value = ''
      if (!file) return
      if (file.size > 52428800) return say('Файл больше 50 МБ.')
      const url = URL.createObjectURL(file)
      try {
        let media
        if (file.type.startsWith('video/')) {
          media = h('video', { muted: true, loop: true, playsInline: true, preload: 'auto' })
          await new Promise((ok, no) => { media.onloadeddata = ok; media.onerror = no; media.src = url; media.load() })
          media.play().catch(() => {})
        } else media = await loadImage(url)
        if (s.base && s.base.pause) s.base.pause()
        if (s.baseUrl) URL.revokeObjectURL(s.baseUrl)
        s.base = media
        s.baseUrl = url
        say('')
      } catch (e) {
        URL.revokeObjectURL(url)
        say('Не удалось открыть файл. Подойдут JPG, PNG, WEBP, MP4 или WEBM.')
      }
    }

    // ---- 2. the pet: a preset or the user's photo cut out in the browser
    const petRow = h('div', { className: 'fx-pets', role: 'group' })
    petRow.setAttribute('aria-label', 'Котик')
    const choose = (button) => petRow.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b === button)))
    const usePreset = async (preset, button) => {
      try {
        s.pet = trim(await loadImage(dir + preset.file))
        rebuild()
        choose(button)
      } catch (e) { say('Не удалось загрузить картинку.') }
    }
    tpl.presets.forEach((preset) => {
      const b = h('button', { type: 'button', className: 'fx-pet', title: preset.label }, h('img', { src: dir + preset.file, alt: preset.label }))
      b.setAttribute('aria-pressed', 'false')
      b.onclick = () => usePreset(preset, b)
      petRow.append(b)
    })
    const petInput = h('input', { type: 'file', hidden: true, accept: 'image/jpeg,image/png,image/webp' })
    const own = h('button', { type: 'button', className: 'btn', textContent: 'Загрузить своего питомца', onclick: () => petInput.click() })
    petInput.onchange = async () => {
      const file = petInput.files[0]
      petInput.value = ''
      if (!file) return
      if (file.size > 10485760) return say('Фото питомца — до 10 МБ.')
      own.disabled = true
      say('Вырезаю питомца прямо в браузере… Первый раз загрузится около 15 МБ.')
      try {
        const url = URL.createObjectURL(await window.GSCutout.cutout(file))
        try { s.pet = trim(await loadImage(url)) } finally { URL.revokeObjectURL(url) }
        rebuild()
        choose(null)
        say('')
      } catch (e) {
        say(e && e.user ? e.message : 'Не удалось вырезать питомца. Попробуйте другое фото.')
      }
      own.disabled = false
    }

    const toggle = (label, key) => {
      const b = h('button', { type: 'button', className: 'ibtn' + (s[key] ? ' on' : ''), textContent: label })
      b.setAttribute('aria-pressed', String(s[key]))
      b.onclick = () => {
        s[key] = !s[key]
        b.classList.toggle('on', s[key])
        b.setAttribute('aria-pressed', String(s[key]))
        rebuild()
      }
      return b
    }

    // ---- 3. export
    const ready = () => (s.base && s.sprite ? true : (say('Сначала загрузите фото или видео и выберите котика.'), false))
    const png = h('button', { type: 'button', className: 'btn', textContent: 'Скачать кадр PNG' })
    const video = h('button', { type: 'button', className: 'btn main', textContent: 'Скачать видео' })
    const unlock = h('button', { type: 'button', className: 'btn', hidden: true })

    png.onclick = () => {
      if (s.busy || !ready()) return
      draw(tpl.canvas.duration - 0.5, !s.clean)
      view.toBlob((blob) => (blob ? save(blob, tpl.id + '.png') : say('Не удалось сохранить кадр.')), 'image/png')
    }

    video.onclick = async () => {
      if (s.busy || !ready()) return
      const type = videoType()
      if (!type) return say('Этот браузер не умеет записывать видео. Скачайте кадр PNG или откройте страницу в свежем Chrome / Safari.')
      const Audio = window.AudioContext || window.webkitAudioContext
      const audio = tpl.audio && Audio ? new Audio() : null   // created inside the click: iOS allows sound only then
      s.busy = true
      video.disabled = png.disabled = true
      say('Записываю ' + tpl.canvas.duration + ' секунд… Не сворачивайте вкладку.')
      let stream, source, recorder
      try {
        stream = view.captureStream(tpl.canvas.fps)
        if (audio) {
          try {
            const res = await fetch(dir + tpl.audio)
            if (res.ok) {   // the track is optional
              const out = audio.createMediaStreamDestination()
              source = audio.createBufferSource()
              source.buffer = await audio.decodeAudioData(await res.arrayBuffer())
              source.connect(out)
              out.stream.getAudioTracks().forEach((track) => stream.addTrack(track))
              await audio.resume()
            }
          } catch (e) { source = null }
        }
        if (s.base.play) { s.base.currentTime = 0; await s.base.play().catch(() => {}) }
        const chunks = []
        recorder = new MediaRecorder(stream, { mimeType: type, videoBitsPerSecond: 8000000 })
        recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data) }
        const stopped = new Promise((ok, no) => { recorder.onstop = ok; recorder.onerror = no })
        draw(0, !s.clean)
        recorder.start()
        if (source) source.start()
        const from = performance.now()
        await new Promise((ok, no) => {
          const frame = (now) => {
            const t = Math.max(0, (now - from) / 1000)
            if (document.hidden || !view.isConnected) return no(new Error('hidden'))
            if (t >= tpl.canvas.duration) return ok()
            draw(t, !s.clean)
            requestAnimationFrame(frame)
          }
          requestAnimationFrame(frame)
        })
        recorder.stop()
        await stopped
        const mime = type.split(';')[0]
        save(new Blob(chunks, { type: mime }), tpl.id + (mime === 'video/mp4' ? '.mp4' : '.webm'))
        say('Готово.')
      } catch (e) {
        say('Запись прервана. Не сворачивайте вкладку и попробуйте ещё раз.')
      } finally {
        if (recorder && recorder.state !== 'inactive') recorder.stop()
        if (stream) stream.getTracks().forEach((track) => track.stop())
        if (audio) audio.close()
        s.busy = false
        s.start = performance.now()
        video.disabled = png.disabled = false
      }
    }

    const paint = (state) => {
      s.price = state.price
      s.clean = !!state.unlocked
      unlock.hidden = !state.price || s.clean
      unlock.textContent = 'Убрать водяной знак · ' + state.price + ' ' + coins
    }
    unlock.onclick = async () => {
      if (!signedIn()) return openAuth()
      unlock.disabled = true
      try {
        const res = await fetch('/api/web/trend-export', { method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() }, body: JSON.stringify({ template: tpl.id }) })
        const data = await res.json().catch(() => ({}))
        if (res.ok && data.ok) {
          paint({ price: s.price, unlocked: true })
          say('Водяной знак убран на 24 часа: PNG и видео скачиваются без него.')
        } else {
          say(data.error || 'Не получилось. Попробуйте позже.')
          if (data.code === 'deposit_required' || data.code === 'funds') openTopup()
        }
      } catch (e) { say('Нет связи. Попробуйте ещё раз.') }
      unlock.disabled = false
    }
    if (signedIn()) {
      fetch('/api/web/trend-export?template=' + encodeURIComponent(tpl.id), { credentials: 'same-origin' })
        .then((r) => (r.ok ? r.json() : null)).then((d) => { if (d && d.ok) paint(d) }).catch(() => {})
    }

    box.append(
      h('div', { className: 'fx-stage' }, view),
      h('div', { className: 'card fx-panel' },
        h('h2', { textContent: entry.title }),
        h('p', { className: 'muted', textContent: entry.desc }),
        h('button', { type: 'button', className: 'btn', textContent: '1. Фото или видео 9:16', onclick: () => baseInput.click() }),
        h('h3', { textContent: '2. Котик' }),
        petRow, own,
        h('div', { className: 'fx-row' }, toggle('Белый контур', 'outline'), toggle('Отразить', 'mirror')),
        h('h3', { textContent: '3. Скачать' }),
        h('div', { className: 'fx-row' }, video, png),
        unlock, note, baseInput, petInput))
    usePreset(tpl.presets[0], petRow.querySelector('button'))
    requestAnimationFrame(tick)
  }

  const api = { pose, renderFrame, trim, mount }
  if (typeof module === 'object' && module.exports) module.exports = api
  else window.GSTrend = api
})()
