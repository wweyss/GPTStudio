"""Headless-browser check of the UI polish pass (not part of `unittest discover`).

    python tests/ui_polish_audit_check.py [--channel msedge] [--shots DIR]

Serves app.html and landing.html with a mocked API (no network, no paid calls) at 1920x1080, 1366x768 and 390x844.
"""
import argparse
import http.server
import json
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import models_catalog as mc  # noqa: E402
import ui_composer_check as base_check  # noqa: E402  (mock catalog + helpers)

STATE = {"history": []}
REVIEW = [{"id": "44444444-4444-4444-8444-444444444444", "model": "Kling", "action": "generate", "prompt": "кот", "credits": 120, "created_at": "2026-12-15T09:30:00+00:00"}]


def api(path):
    if path.startswith("/api/auth/me"):
        d = base_check.api(path)
        d["user"]["is_admin"] = True
        return d
    if path.startswith("/api/miniapp/catalog"):
        d = base_check.api(path)
        for item in d["items"]:
            spec = mc.TEXT_BY_KEY.get(item["key"]) or mc.ALL.get(item["key"])
            if spec is not None and getattr(spec, "reasoning", "none") != "none":
                item["reasoning"] = spec.reasoning
        return d
    if path.startswith("/api/miniapp/history"):
        return {"ok": True, "items": STATE["history"], "next": None}
    if path.startswith("/api/web/topup"):
        return {"ok": True, "bot": "x_bot", "methods": {"stars": True}, "packages": [
            {"key": "a", "credits": 100, "stars": 50, "bonus": 0}, {"key": "b", "credits": 500, "stars": 230, "bonus": 25}, {"key": "c", "credits": 1000, "stars": 440, "bonus": 80}]}
    if path.startswith("/api/web/admin/site-trends"):
        return {"ok": True, "items": [], "models": []}
    if path.startswith("/api/web/admin/review-jobs"):
        return {"ok": True, "items": REVIEW}
    if path.startswith("/api/public/"):
        return {"ok": True, "items": []}
    return base_check.api(path)


class Handler(base_check.Handler):
    def do_GET(self):
        path = self.path.split("#")[0].split("?")[0]
        if path in ("/landing", "/"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(open(os.path.join(ROOT, "landing.html"), "rb").read())
            return
        if path.startswith("/api/") and not path.startswith("/api/auth/me") or path.startswith("/api/auth/me"):
            body = json.dumps(api(self.path)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/favicon.ico":
            self.send_response(404)
            self.end_headers()
            return
        if path == "/studio":
            self.path = "/studio"
        super().do_GET()


def check_app(browser, base, label, size, failures, shots):
    ctx = browser.new_context(viewport=size)
    ctx.add_init_script(base_check.SKIP_TOUR)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e) + " " + str(getattr(e, "stack", ""))[:300]))
    tag = label
    print("checking", label, flush=True)
    shot = lambda n: shots and page.screenshot(path=os.path.join(shots, f"{label}-{n}.png"))

    # --- library: empty state centred, capsule hidden
    STATE["history"] = []
    page.goto(base + "/studio#library")
    page.wait_for_selector(".lempty-card", timeout=5000)
    page.wait_for_timeout(300)
    r = page.evaluate("""() => { const c = document.querySelector('.lempty-card').getBoundingClientRect(), p = document.querySelector('.lib').getBoundingClientRect();
        return {cx: c.left + c.width / 2, px: p.left + p.width / 2, w: c.width, l: c.left, r: c.right, vw: innerWidth}; }""")
    if abs(r["cx"] - r["px"]) > 4 or r["w"] > 481 or r["l"] < 0 or r["r"] > r["vw"] + 1:
        failures.append(f"{tag}: empty library card is not centred / too wide {r}")
    if page.locator(".lempty-card button").count() != 2 or "Здесь хранятся все ваши генерации" not in page.inner_text(".lempty-card"):
        failures.append(f"{tag}: empty library is not a bare glass folder icon with the caption")
    if page.locator(".libdock").count() and page.locator(".libdock").first.is_visible():
        failures.append(f"{tag}: capsule is visible in the library")
    shot("library-empty")
    # populated library: timestamp
    STATE["history"] = [{"id": "00000000-0000-0000-0000-000000000009", "action": "generate", "model": "flux", "prompt": "кот", "status": "succeeded", "credits": 5,
                         "refunded": False, "created_at": "2026-01-01T10:07:00+00:00", "files": [{"index": 0, "mime": "image/png", "name": "a.png"}], "text": None, "error": None}]
    page.goto(base + "/studio#library")
    page.reload()
    page.wait_for_selector(".lcell .ltime", timeout=5000)
    if not page.inner_text(".lcell .ltime").count(":") == 1 or len(page.inner_text(".lcell .ltime")) != 5:
        failures.append(f"{tag}: library time label '{page.inner_text('.lcell .ltime')}'")
    if page.locator(".libdock").count() and page.locator(".libdock").first.is_visible():
        failures.append(f"{tag}: capsule visible in a populated library")
    shot("library-full")

    # --- chat: thinking pill states, length popover, bubble time
    for key, mode, text in (("sonnet56", "toggleable", "🧠 Размышления ▾"), ("r1", "always_on", "🧠 Всегда думает"), ("gpt4o", "none", "🧠 Размышления недоступны")):
        page.goto(base + "/studio#chat")
        page.wait_for_selector(".ucomposer")
        page.evaluate("k => { draftOf('chat').model = k; route() }", key)
        page.wait_for_timeout(500)
        seen = page.eval_on_selector_all(".thinkw > *:not([hidden])", "e => e.map(x => x.textContent.trim())")
        if len(seen) != 1 or text not in seen[0]:
            failures.append(f"{tag}/{key}: think pill shows {seen}, expected {text}")
        if mode == "none" and "без режима размышлений" not in (page.get_attribute(".thinkna", "title") or ""):
            failures.append(f"{tag}: missing tooltip on the unavailable pill")
    page.evaluate("() => { draftOf('chat').model = 'sonnet56'; route() }")
    page.wait_for_timeout(500)
    if page.locator(".wstart").count():
        page.click(".wstart")
        page.wait_for_timeout(300)
    if os.environ.get("DBG"):
        print(page.evaluate("() => [...document.querySelectorAll('.pp2[title=\"Размышления\"]')].map(x => [x.hidden, x.getBoundingClientRect().width, x.closest('.thinkw').hidden, getComputedStyle(x.firstChild).display, getComputedStyle(x.firstChild).visibility])"))
    page.locator('.pp2[title="Размышления"] > .ibtn').click()
    opts = page.eval_on_selector_all('.pp2[title="Размышления"] .opt .ot', "e => e.map(x => x.textContent)")
    if opts != ["Выкл", "Лёгкий", "Средний", "Глубокий"]:
        failures.append(f"{tag}: reasoning levels {opts}")
    page.locator('.pp2[title="Размышления"] .opt[data-v="high"]').click()
    page.wait_for_timeout(200)
    if "Глубокий" not in page.inner_text('.pp2[title="Размышления"] > .ibtn'):
        failures.append(f"{tag}: level not shown on the pill")
    shot("think")
    page.fill("#st-prompt", "привет")
    page.locator('.pp2[title="Длина ответа"] > .ibtn').click()
    page.wait_for_timeout(300)
    st = page.evaluate("""() => { const p = document.querySelector('.pp2.plen .mppanel'), o = p.querySelector('.opt'), cs = getComputedStyle(p), oc = getComputedStyle(o);
        return {z: cs.zIndex, bg: cs.backgroundColor, rad: oc.borderRadius, pad: oc.padding, mar: oc.marginTop, blur: cs.backdropFilter || cs.webkitBackdropFilter}; }""")
    if st["z"] != "9999" or "0.96" not in st["bg"] or st["rad"] != "16px" or st["pad"] != "12px 14px" or st["mar"] != "4px" or "blur(32px)" not in st["blur"]:
        failures.append(f"{tag}: length popover style {st}")
    shot("length")
    page.keyboard.press("Escape")
    html = page.evaluate("""() => { const b = bubble('ai', 'ответ', false, 'sonnet56', {at: '2026-12-15T09:07:00+03:00'}); document.body.append(b); const t = b.querySelector('.mtime');
        const r = t.getBoundingClientRect(), m = b.querySelector('.mbody').getBoundingClientRect(); b.remove(); return {t: t.textContent, right: Math.abs(r.right - m.right) < 20, bottom: Math.abs(r.bottom - m.bottom) < 40}; }""")
    if not (len(html["t"]) == 5 and html["t"][2] == ":" and html["right"] and html["bottom"]):
        failures.append(f"{tag}: bubble time {html}")

    # --- error plate
    page.goto(base + "/studio#chat")
    page.wait_for_selector(".ucomposer")
    geo = page.evaluate("""() => { const host = document.createElement('div'); host.style.cssText = 'position:fixed;inset:60px 10px auto 10px;z-index:5'; document.body.append(host);
        host.append(canvas({id: 'x', status: 'failed', error: 'Сбой', refunded: true, model: 'flux', action: 'generate', prompt: 'кот'}));
        const e = document.querySelector('.cverr').getBoundingClientRect(), x = document.querySelector('.cverr .cvclose').getBoundingClientRect(),
              bs = [...document.querySelectorAll('.cverr-act .cvpill')].map(b => b.getBoundingClientRect());
        return {top: x.top - e.top, right: e.right - x.right, n: bs.length, same: bs.every(b => Math.abs(b.height - bs[0].height) < 1 && Math.abs(b.top - bs[0].top) < 2), inside: bs.every(b => b.left >= e.left && b.right <= e.right)}; }""")
    if abs(geo["top"] - 14) > 2 or abs(geo["right"] - 14) > 2 or not geo["same"] or not geo["inside"] or geo["n"] < 1:
        failures.append(f"{tag}: error plate {geo}")
    shot("error")
    page.evaluate("() => document.querySelector('.cverr').parentElement.remove()")

    # --- top-up dialog
    page.evaluate("() => openTopup()")
    page.wait_for_selector("dialog.topupdlg .pkb")
    page.wait_for_timeout(300)
    ds = page.evaluate("""() => { const d = getComputedStyle(document.querySelector('dialog.topupdlg')), k = getComputedStyle(document.querySelector('.topupdlg .pkb[aria-pressed=true]')), p = getComputedStyle(document.querySelector('.topupdlg .paycap'));
        return {r: d.borderRadius, bg: d.backgroundColor, k: k.borderRadius, glow: k.boxShadow, p: p.borderRadius, blur: d.backdropFilter || d.webkitBackdropFilter}; }""")
    if ds["r"] != "26px" or "0.88" not in ds["bg"] or ds["k"] != "18px" or "251, 191, 36" not in ds["glow"] or float(ds["p"].replace("px", "")) < 20 or "blur(28px)" not in ds["blur"]:
        failures.append(f"{tag}: top-up dialog {ds}")
    shot("topup")
    page.keyboard.press("Escape")

    # --- admin needs_review
    page.goto(base + "/studio#admin")
    page.wait_for_selector(".vseg-b")
    page.click(".vseg-b:has-text('needs_review')")
    page.wait_for_selector(".admrow .btn", timeout=4000)
    if page.inner_text(".admrow .btn") != "Вернуть монетки":
        failures.append(f"{tag}: admin refund button text")
    shot("admin")
    if errors:
        failures.append(f"{tag}: page errors {errors[:3]}")
    ctx.close()


def check_landing(browser, base, label, size, failures, shots):
    ctx = browser.new_context(viewport=size)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e) + " " + str(getattr(e, "stack", ""))[:300]))
    page.goto(base + "/landing")
    page.wait_for_timeout(800)
    foot = page.evaluate("""() => { const g = document.querySelector('footer .fgrid'); return {cols: getComputedStyle(g).gridTemplateColumns.split(' ').length, text: document.querySelector('footer').innerText,
        font: !!document.querySelector('footer .fsw'), line: getComputedStyle(document.querySelector('footer .flegal')).borderTopStyle}; }""")
    want = 1 if size["width"] < 700 else 3
    if foot["cols"] != want or "Контакты" not in foot["text"] or "Разделы" not in foot["text"] or "поддержка пользователей" not in foot["text"].lower() or "общие вопросы" not in foot["text"].lower() or not foot["font"] or foot["line"] != "solid":
        failures.append(f"{label}: footer {foot}")
    page.locator("footer").scroll_into_view_if_needed()
    if shots:
        page.screenshot(path=os.path.join(shots, f"{label}-footer.png"))
    # before / after slider across the whole card
    out = {}
    for name, frac in (("left", 0.02), ("mid", 0.5), ("right", 0.98)):  # synthetic pointer events: the drifting panorama may clip a real card
        page.evaluate("""f => { const c = [...document.querySelectorAll('.tc')].find(x => x.querySelector('.ba')), r = c.getBoundingClientRect();
            c.dispatchEvent(new PointerEvent('pointermove', {clientX: r.left + r.width * f, clientY: r.top + r.height / 2, pointerType: 'mouse', bubbles: true})); }""", frac)
        page.wait_for_timeout(120)
        out[name] = float(page.evaluate("() => parseFloat([...document.querySelectorAll('.tc')].find(x => x.querySelector('.ba')).querySelector('.ba').style.getPropertyValue('--p'))"))
    # the track drifts while hovered only if not paused; use relative values
    if not (out["left"] < 12 and out["right"] > 88 and out["left"] < out["mid"] < out["right"]):
        failures.append(f"{label}: slider range {out}")
    ptr = page.evaluate("() => { const e = [...document.querySelectorAll('.tc')].find(x => x.querySelector('.ba')); return {ba: getComputedStyle(e.querySelector('.ba')).pointerEvents, go: getComputedStyle(e.querySelector('.tgo')).pointerEvents}; }")
    if ptr != {"ba": "none", "go": "auto"}:
        failures.append(f"{label}: pointer-events {ptr}")
    if errors:
        failures.append(f"{label}: landing errors {errors[:3]}")
    ctx.close()


def check_adblock(browser, base, failures):
    ctx = browser.new_context(viewport={"width": 1366, "height": 768})
    page = ctx.new_page()
    page.route("**/favicon.ico?ad=1", lambda route: route.abort())  # what a blocker does to an ad-looking request
    page.goto(base + "/landing")
    page.wait_for_selector("#adb-note", timeout=4000)
    pos = page.evaluate("() => { const r = document.getElementById('adb-note').getBoundingClientRect(); return [innerWidth - r.right, innerHeight - r.bottom]; }")
    if not (pos[0] < 40 and pos[1] < 40):
        failures.append(f"adblock hint is not in the corner: {pos}")
    page.click("#adb-note button")
    page.reload()
    page.wait_for_timeout(1000)
    if page.locator("#adb-note").count():
        failures.append("adblock hint shown again after being closed in the same session")
    ctx.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    failures = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel or None)
        for label, size in (("1920x1080", {"width": 1920, "height": 1080}), ("1366x768", {"width": 1366, "height": 768}), ("390x844", {"width": 390, "height": 844})):
            check_app(browser, base, label, size, failures, args.shots)
            check_landing(browser, base, label, size, failures, args.shots)
        check_adblock(browser, base, failures)
        browser.close()
    print("\n".join(failures) or "ALL UI CHECKS PASSED")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
