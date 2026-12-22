/* Single-threaded U²-Netp inference. One run per worker: the session is released and the page terminates the worker, which frees the WASM memory. */
importScripts('ort.wasm.min.js')
ort.env.wasm.numThreads = 1            // no SharedArrayBuffer, so no COOP / COEP headers are needed
ort.env.wasm.wasmPaths = '/static/rmbg/'
onmessage = async (e) => {
  let session
  try {
    session = await ort.InferenceSession.create('u2netp.onnx', { executionProviders: ['wasm'] })
    const feeds = { [session.inputNames[0]]: new ort.Tensor('float32', e.data, [1, 3, 320, 320]) }
    const out = await session.run(feeds)
    const mask = new Float32Array(out[session.outputNames[0]].data)
    postMessage({ mask }, [mask.buffer])
  } catch (err) {
    postMessage({ error: String((err && err.message) || err) })
  } finally {
    if (session) await session.release()
  }
}
