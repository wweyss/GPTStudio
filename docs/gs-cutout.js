/* Background removal in the browser (used by the photo editor; reusable by the 2D trend engine).
   GSCutout.cutout(file, {outline}) -> transparent PNG Blob; GSCutout.outline(canvas) -> canvas with a white sticker border.
   Model and runtime (static/rmbg, ~15 MB) are fetched only on the first use. */
;(() => {
  const SIZE = 320, MAX_SIDE = 1536, MEAN = [0.485, 0.456, 0.406], STD = [0.229, 0.224, 0.225]
  const canvas = (w, h) => Object.assign(document.createElement('canvas'), { width: w, height: h })
  const fail = (msg) => Object.assign(new Error(msg), { user: true })

  function load(file) {
    return new Promise((ok, no) => {
      const url = URL.createObjectURL(file), img = new Image()   // <img> applies the EXIF orientation
      img.onload = () => { URL.revokeObjectURL(url); ok(img) }
      img.onerror = () => { URL.revokeObjectURL(url); no(fail('Не удалось открыть фото.')) }
      img.src = url
    })
  }

  function run(input) {
    return new Promise((ok, no) => {
      const worker = new Worker('/static/rmbg/worker.js')
      const done = (fn, value) => { clearTimeout(timer); worker.terminate(); fn(value) }
      const broken = () => done(no, fail('Не удалось вырезать фон в этом браузере. Выберите «Качество».'))
      const timer = setTimeout(broken, 120000)
      worker.onmessage = (e) => (e.data.mask ? done(ok, e.data.mask) : broken())
      worker.onerror = broken
      worker.postMessage(input, [input.buffer])
    })
  }

  /* White border: the silhouette stamped around a circle of radius r, the subject on top. */
  function outline(src, r = Math.max(4, Math.round(Math.max(src.width, src.height) * 0.012))) {
    const white = canvas(src.width, src.height), w = white.getContext('2d')
    w.drawImage(src, 0, 0)
    w.globalCompositeOperation = 'source-in'
    w.fillStyle = '#fff'
    w.fillRect(0, 0, white.width, white.height)
    const out = canvas(src.width + 2 * r, src.height + 2 * r), c = out.getContext('2d')
    for (let i = 0; i < 48; i++) {
      const a = (i / 48) * 2 * Math.PI
      c.drawImage(white, r + r * Math.cos(a), r + r * Math.sin(a))
    }
    c.drawImage(src, r, r)
    return out
  }

  async function cutout(file, opts = {}) {
    const img = await load(file)
    const k = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight))   // iOS Safari memory limit
    const photo = canvas(Math.max(1, Math.round(img.naturalWidth * k)), Math.max(1, Math.round(img.naturalHeight * k)))
    photo.getContext('2d').drawImage(img, 0, 0, photo.width, photo.height)

    const small = canvas(SIZE, SIZE), s = small.getContext('2d', { willReadFrequently: true })
    s.drawImage(photo, 0, 0, SIZE, SIZE)
    const px = s.getImageData(0, 0, SIZE, SIZE).data
    let peak = 1
    for (let i = 0; i < px.length; i += 4) peak = Math.max(peak, px[i], px[i + 1], px[i + 2])
    const input = new Float32Array(3 * SIZE * SIZE)
    for (let i = 0; i < SIZE * SIZE; i++)
      for (let c = 0; c < 3; c++) input[c * SIZE * SIZE + i] = (px[i * 4 + c] / peak - MEAN[c]) / STD[c]

    const mask = await run(input)
    let lo = Infinity, hi = -Infinity
    for (const v of mask) { if (v < lo) lo = v; if (v > hi) hi = v }
    const alpha = s.createImageData(SIZE, SIZE)
    let kept = 0
    for (let i = 0; i < mask.length; i++) {
      const a = Math.round(((mask[i] - lo) / (hi - lo || 1)) * 255)
      alpha.data[i * 4 + 3] = a
      if (a > 127) kept++
    }
    if (hi < 0.5 || kept < mask.length * 0.005) throw fail('Не нашли объект на фото. Выберите другое фото или «Качество».')
    s.putImageData(alpha, 0, 0)
    const p = photo.getContext('2d')
    p.globalCompositeOperation = 'destination-in'
    p.imageSmoothingQuality = 'high'
    p.drawImage(small, 0, 0, photo.width, photo.height)

    const result = opts.outline ? outline(photo) : photo
    const blob = await new Promise((ok) => result.toBlob(ok, 'image/png'))
    if (!blob || blob.size > 10485760) throw fail('Результат слишком большой. Возьмите фото поменьше.')
    return blob
  }

  window.GSCutout = { cutout, outline }
})()
