# Self-hosted background removal (photo editor, «Удалить фон» → «Быстро»)

Vendored, served by `mini_app.cutout_file` with an explicit allowlist. Loaded only when the tool is used (~15 MB).

| File | Source | License |
|---|---|---|
| `ort.wasm.min.js`, `ort-wasm-simd-threaded.{mjs,wasm}` | npm `onnxruntime-web@1.22.0`, `dist/` | MIT, © Microsoft Corporation |
| `u2netp.onnx` | https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx (md5 `8e83ca70e441ab06c318d82300c84806`) | Apache-2.0, U²-Net by Xuebin Qin et al. (https://github.com/xuebinqin/U-2-Net) |

`worker.js` is ours. Files are cached for 7 days: after an upgrade bump the `?v=` of `gs-cutout.js` and rename changed assets.
RMBG-1.4 is deliberately not used: its license does not allow commercial use.
