"""Headless-browser check (not part of `unittest discover`): clean «Обработка фото» capsule with the «Сценарий ▾» popover, the new models in the
pickers, the pre-launch reference plate and the «Попробовать в другой модели →» button of the error plate.

    python tests/photo_scenario_check.py [--channel msedge] [--shots DIR]

Serves app.html with a mocked API (no network, no paid calls). Needs `pip install playwright` and an installed Edge/Chrome.
"""
import argparse
import http.server
import os
import sys
import threading
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as u  # noqa: E402
import models_catalog as mc  # noqa: E402
from pricing import fixed_price  # noqa: E402

PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
VIEWPORTS = ((1920, 1080), (1366, 768), (390, 844))
SCENARIOS = ["Убрать лишнее", "Удалить фон", "Улучшить качество", "Аниме / 3D стиль", "Изменить одежду", "Изменить лицо", "Изменить фон"]


def catalog():
    """The mocked storefront: the real registry with the audited reference fields (the same helpers as models_catalog.storefront)."""
    items = []
    sellable = {s.key for s in mc.CATALOG if not s.bot_only}
    for spec in mc.CATALOG:
        if spec.bot_only:
            continue
        usd = spec.fallback_usd or Decimal("0.01")
        item = {"key": spec.key, "kind": spec.kind, "name": spec.title, "desc": spec.desc, "glyph": spec.glyph,
                "price": fixed_price(usd, Decimal(90), spec.category) if spec.kind != "text" else 2, "paid_only": spec.paid_only,
                "bonus_ok": spec.bonus_ok, "from": spec.kind == "text", "brand": spec.brand, "hint": spec.hint,
                "recommended": spec.recommended, "is_new": spec.is_new, "ref": spec.ref_image, **mc.ref_caps(spec)}
        if spec.group:
            item["group"], item["seconds"] = spec.group, spec.duration
        alt = mc.suggest_alternative(spec, 1, available=sellable) if spec.kind in ("image", "video", "edit") else None
        if alt:
            item["alt"] = alt
        items.append(item)
    presets = [{"key": k, "label": v[0], "needs_text": v[2]} for k, v in mc.EDIT_ACTIONS.items()]
    return {"ok": True, "items": items, "edit_presets": presets}


u.catalog = catalog


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), u.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    bad = []

    def check(cond, text):
        if not cond:
            bad.append(text)
            print("FAIL:", text)

    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        for w, h in VIEWPORTS:
            tag = f"{w}x{h}"
            pg = br.new_page(viewport={"width": w, "height": h})
            pg.add_init_script(u.SKIP_TOUR)
            shot = (lambda name: pg.screenshot(path=os.path.join(args.shots, f"{name}-{tag}.png"))) if args.shots else (lambda name: None)

            # ---- 1. photo editor: no duplicate pill row, neutral «Сценарий ▾», glass popover
            pg.goto(base + "/studio#editor")
            pg.wait_for_selector(".ucomposer .ucomp-bar")
            pg.wait_for_timeout(400)
            check(pg.locator(".uchips, .uchip").count() == 0, f"{tag}: the duplicate scenario pill row must be gone")
            btn = pg.locator(".presetpill > .ibtn")
            check(btn.inner_text().strip() == "Сценарий ▾", f"{tag}: neutral label, got {btn.inner_text()!r}")
            box = pg.evaluate("() => { const r = document.querySelector('.ucomp-bar').getBoundingClientRect(); return {w: r.width, h: r.height, x: r.x, right: r.right, vw: innerWidth}; }")
            check(box["right"] <= box["vw"] + 1 and box["x"] >= -1, f"{tag}: the capsule bar fits the viewport {box}")
            btn.click()
            pg.wait_for_selector(".presetpill.open .mppanel", state="visible")
            pg.wait_for_timeout(350)
            names = [t.strip() for t in pg.locator(".presetpill .mppanel .opt .ot").all_inner_texts()]
            check(names == SCENARIOS + ["Без сценария (свой запрос)"], f"{tag}: popover items {names}")
            st = pg.evaluate("() => { const c = getComputedStyle(document.querySelector('.presetpill .mppanel')); return {r: c.borderRadius, bg: c.backgroundColor, f: c.backdropFilter || c.webkitBackdropFilter, b: c.borderTopColor + ' ' + c.borderTopWidth}; }")
            check(st["r"] == "24px" and st["bg"] == "rgba(14, 16, 22, 0.88)" and "blur(28px)" in st["f"] and "saturate(1.6)" in st["f"].replace("160%", "1.6"), f"{tag}: glass style {st}")
            vis = pg.evaluate("() => { const r = document.querySelector('.presetpill .mppanel').getBoundingClientRect(); return r.left >= -1 && r.right <= innerWidth + 1 && r.top >= -1; }")
            check(vis, f"{tag}: the popover stays inside the viewport")
            shot("editor-popover")
            pg.locator(".presetpill .opt", has_text="Удалить фон").click()
            check(pg.locator(".presetpill > .ibtn").inner_text().strip() == "Удалить фон ▾", f"{tag}: the chosen scenario shows in the pill")
            pg.locator(".presetpill > .ibtn").click()
            pg.locator(".presetpill .opt", has_text="Без сценария").click()
            check(pg.locator(".presetpill > .ibtn").inner_text().strip() == "Сценарий ▾", f"{tag}: «Без сценария» resets")
            shot("editor-clean")

            # ---- 2. new models are offered
            wanted = {"images": ["GPT Image 2.6 Flash", "GPT Image 2"], "video": ["Veo 3.1", "Veo 3.1 Fast", "Runway Gen-4.5"], "chat": ["Perplexity Sonar", "Perplexity Sonar Pro"]}
            for mode, models in wanted.items():
                pg.goto(base + "/studio#" + mode)
                pg.wait_for_selector(".ucomposer #st-model")
                pg.wait_for_timeout(300)
                names = pg.evaluate("k => state.catalog.filter(i => i.kind === k && !i.unavailable && !i.soon).map(i => i.name)", {"images": "image", "video": "video", "chat": "text"}[mode])
                for name in models:
                    check(name in names, f"{tag}: {mode} lists {name}")
                if mode != "chat" and pg.locator("#st-model").first.is_visible():
                    pg.locator("#st-model").first.click()
                    pg.wait_for_timeout(350)
                    shot(f"models-{mode}")
                    pg.keyboard.press("Escape")

            # ---- 3. pre-launch plate: photos that the model cannot use
            pg.goto(base + "/studio#images")
            pg.wait_for_selector(".ucomposer .ucomp-bar")
            pg.evaluate("""b64 => { const d = draftOf('images'); const bin = atob(b64), a = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) a[i] = bin.charCodeAt(i);
                d.model = 'flux'; d.files = [new File([a], 'p.png', {type: 'image/png'})]; route(); }""", PNG_B64)
            pg.wait_for_selector(".refwarn:not([hidden])")
            check("не принимает фото" in pg.locator(".refwarn .rw-t").inner_text(), f"{tag}: plate explains the model has no references")
            shot("refwarn-images")
            pg.locator(".refwarn .rw-b").click()
            pg.wait_for_timeout(400)
            now = pg.evaluate("() => ({m: draftOf('images').model, n: draftOf('images').files.length})")
            check(now["m"] == "banana_pro" and now["n"] == 1, f"{tag}: the plate switches to a suitable model and keeps the photo {now}")
            check(pg.locator(".refwarn:not([hidden])").count() == 0, f"{tag}: no plate once the model fits")

            pg.goto(base + "/studio#video")
            pg.wait_for_selector(".ucomposer .ucomp-bar")
            pg.evaluate("""b64 => { const d = draftOf('video'); const bin = atob(b64), a = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) a[i] = bin.charCodeAt(i);
                d.model = 'veo31_fast'; d.files = [new File([a], 'p.png', {type: 'image/png'})]; route(); }""", PNG_B64)
            pg.wait_for_selector(".refwarn:not([hidden])")
            check("людьми" in pg.locator(".refwarn .rw-t").inner_text(), f"{tag}: Veo start frame warning")
            shot("refwarn-video")
            pg.locator(".refwarn .rw-b").click()
            pg.wait_for_timeout(400)
            check(pg.evaluate("() => draftOf('video').model") == "seedance_flash", f"{tag}: Veo -> Seedance 2.5 Flash")

            # ---- 4. error plate: «Попробовать в другой модели →» keeps the prompt and the photos
            pg.goto(base + "/studio#video")
            pg.wait_for_selector(".ucomposer .ucomp-bar")
            pg.evaluate("""b64 => { const bin = atob(b64), a = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) a[i] = bin.charCodeAt(i);
                rememberSent('job-1', {files: [new File([a], 'p.png', {type: 'image/png'})], preset: '', ratio: '', count: 1});
                const j = {id: 'job-1', action: 'generate', model: 'veo31_fast', prompt: 'девушка идёт по пляжу', status: 'failed', refunded: true,
                  error: 'Нейросеть отклонила запрос по правилам безопасности — так бывает и с безобидными запросами. Переформулируйте описание или выберите другую модель — монетки возвращены на баланс', files: []};
                const box = document.querySelector('#st-feed'); box.classList.add('cv'); box.hidden = false; box.textContent = ''; box.append(canvas(j)); fitCanvas(box); }""", PNG_B64)
            pg.wait_for_selector(".cvretry")
            check(pg.locator(".cvretry").inner_text().strip() == "Попробовать в другой модели →", f"{tag}: retry button text")
            check(pg.locator(".cvrep").count() == 1, f"{tag}: the complaint button stays")
            pg.wait_for_timeout(900)
            shot("error-plate")
            pg.locator(".cvretry").click()
            pg.wait_for_timeout(500)
            kept = pg.evaluate("() => { const d = draftOf('video'); return {m: d.model, p: d.prompt, n: d.files.length}; }")
            check(kept == {"m": "seedance_flash", "p": "девушка идёт по пляжу", "n": 1}, f"{tag}: one click keeps prompt and photos {kept}")
            pg.close()
        br.close()
    print("OK" if not bad else f"{len(bad)} problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
