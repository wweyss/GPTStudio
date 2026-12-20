"""Headless-browser check (not part of `unittest discover`): three fonts, 24px capsule, glass «Что за бонусы?», 4000-char media prompts,
answer-length pill (Короткий / Средний / Длинный) with the cut-answer switch button, and the revised glossary.

    python tests/ui_length_check.py [--channel msedge] [--shots DIR]

Serves the pages with a mocked API (no network, no paid calls). Needs `pip install playwright` and an installed Edge/Chrome.
"""
import argparse
import http.server
import json
import os
import re
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as u  # noqa: E402

ROOT = u.ROOT


def catalog():
    data = u.catalog()
    for item in data["items"]:
        if item["kind"] == "text":
            item["ceil"] = 80  # start price 2: Короткий до 2, Средний до 10, Длинный до 40
    return data


def api(path):
    if path.startswith("/api/miniapp/catalog"):
        return catalog()
    if re.match(r"/api/miniapp/history/[^/?]+$", path.split("?")[0]):
        return {"ok": True, "item": {"id": "x", "status": "succeeded", "text": "Начало длинного ответа, который оборвался", "stop_reason": "budget_cap", "truncated": True}}
    return u.api(path)


class Handler(u.Handler):
    def do_GET(self):
        path = self.path.split("#")[0].split("?")[0]
        page = {"/glossary": "glossary.html", "/landing": "landing.html"}.get(path)
        if page:
            body, kind = open(os.path.join(ROOT, page), "rb").read(), "text/html; charset=utf-8"
        elif path.startswith("/api/"):
            body, kind = json.dumps(api(self.path)).encode(), "application/json"
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)


def overflow(page):
    return page.evaluate("() => document.documentElement.scrollWidth - innerWidth")


def check_fonts(page, base, fails, tag, shots):
    for path in ("/studio#chat", "/landing", "/glossary"):
        page.goto(base + path)
        page.wait_for_timeout(500)
        if path.startswith("/studio"):
            page.evaluate("() => openProfileMenu()")
            page.wait_for_timeout(200)
            page.evaluate("() => { const b = document.querySelector('.fsw-btn'); if (b) b.click(); }")
            opts = page.locator(".fsw-list button")
        else:
            page.evaluate("() => document.querySelector('.fsw > button').click()")
            opts = page.locator(".fsw .fsl button")
        names = [t.strip() for t in opts.all_inner_texts()]
        if len(names) != 3 or not (names[0].startswith("Классический") and names[1].startswith("Свободный") and names[2].startswith("Комфортный (дислексия)")):
            fails.append(f"{tag} {path}: font options {names}")
            continue
        for i, (attr, family) in enumerate((("", "Roboto"), ("montserrat", "Montserrat"), ("dys", "Andika"))):
            opts.nth(i).click(force=True)
            page.wait_for_timeout(120)
            got = page.evaluate("() => document.documentElement.getAttribute('data-font') || ''")
            ff = page.evaluate("() => getComputedStyle(document.body).fontFamily")
            stored = page.evaluate("() => localStorage.getItem('gs.font')")
            if got != attr or family not in ff or stored != (attr or "roboto"):
                fails.append(f"{tag} {path}: font {family}: attr={got!r} family={ff!r} stored={stored!r}")
            if overflow(page) > 1:
                fails.append(f"{tag} {path}: horizontal overflow {overflow(page)}px with {family}")
            if attr == "dys":
                spacing = page.evaluate("() => { const s = getComputedStyle(document.body); return [s.letterSpacing, s.wordSpacing, s.color]; }")
                if spacing[0] != "normal" or spacing[1] != "0px" or spacing[2] != "rgb(243, 238, 228)":
                    fails.append(f"{tag} {path}: dyslexia spacing/colour {spacing}")
                if shots and path.startswith("/studio"):
                    page.screenshot(path=os.path.join(shots, f"{tag}-fonts.png"))
        page.evaluate("() => { localStorage.setItem('gs.font','roboto'); document.documentElement.removeAttribute('data-font') }")


def check_capsule_and_bonus(page, base, fails, tag, shots):
    page.goto(base + "/studio#chat")
    page.wait_for_selector(".ucomp-bar", state="attached")
    page.evaluate("() => document.querySelector('.ucomposer').classList.remove('introhide')")
    radii = page.evaluate("() => [getComputedStyle(document.querySelector('.ucomp')).borderRadius, getComputedStyle(document.querySelector('.ucomp-bar')).borderRadius]")
    if radii != ["26px", "26px"]:
        fails.append(f"{tag}: capsule radius {radii}")
    page.evaluate("() => openBonusInfo()")
    page.wait_for_selector("dialog.glassdlg[open]")
    st = page.evaluate("""() => { const d = document.querySelector('dialog.glassdlg'), s = getComputedStyle(d);
      return [s.borderRadius, s.backgroundColor, s.backdropFilter || s.webkitBackdropFilter, s.borderTopColor, s.borderTopWidth]; }""")
    if st[0] != "24px" or st[1] != "rgba(14, 16, 22, 0.88)" or "blur(28px)" not in st[2] or "saturate(1.6)" not in st[2] or st[3] != "rgba(255, 255, 255, 0.12)":
        fails.append(f"{tag}: bonus window style {st}")
    page.locator("dialog.glassdlg .cbtn").click()  # mouse click on «×»: no orange rectangular ring
    page.wait_for_timeout(150)
    page.evaluate("() => openBonusInfo()")
    page.wait_for_selector("dialog.glassdlg[open]")
    page.locator("dialog.glassdlg .cbtn").focus()
    ring = page.evaluate("() => { const s = getComputedStyle(document.querySelector('dialog.glassdlg .cbtn')); return [s.outlineStyle, s.outlineColor]; }")
    if ring[0] != "none":
        fails.append(f"{tag}: close button outline {ring}")
    if shots:
        page.screenshot(path=os.path.join(shots, f"{tag}-bonus.png"))
    page.keyboard.press("Escape")
    pill = page.evaluate("() => { const b = document.querySelector('#bonus-info'); if (!b) return null; const s = getComputedStyle(b); return [s.borderRadius, s.backgroundColor]; }")
    page.evaluate("() => document.querySelector('.bp-top') && 0")
    return pill


def check_prompts(page, base, fails, tag, shots):
    u.BODIES.clear()
    page.goto(base + "/studio#images")
    page.wait_for_selector("#st-prompt")
    n = page.evaluate("() => document.getElementById('st-prompt').maxLength")
    if n != 4000:
        fails.append(f"{tag}: media maxLength {n}")
    page.fill("#st-prompt", "k" * 4001)  # a paste over the limit is cut by maxLength
    if page.evaluate("() => document.getElementById('st-prompt').value.length") != 4000:
        fails.append(f"{tag}: 4001 chars were not cut to 4000")
    page.fill("#st-prompt", "k" * 4000)
    page.click("#st-go")
    page.wait_for_timeout(500)
    if not any("k" * 4000 in b for b in u.BODIES):
        fails.append(f"{tag}: the 4000-char media prompt was not sent whole")
    box = page.evaluate("() => { const t = document.getElementById('st-prompt'); return [t.clientHeight, t.scrollHeight, getComputedStyle(t).overflowY, getComputedStyle(t).maxHeight]; }")
    if box[0] > 220 or box[2] not in ("auto", "scroll") or box[3] != "220px":
        fails.append(f"{tag}: textarea box {box}")
    page.goto(base + "/studio#music")
    page.wait_for_selector("#st-prompt")
    if page.evaluate("() => document.getElementById('st-prompt').maxLength") != 500:
        fails.append(f"{tag}: music prompt limit changed")
    page.goto(base + "/studio#editor")
    page.wait_for_selector("#st-prompt")
    if page.evaluate("() => document.getElementById('st-prompt').maxLength") != 4000:
        fails.append(f"{tag}: photo editor prompt limit")


def check_length(page, base, fails, tag, shots):
    u.BODIES.clear()
    page.goto(base + "/studio#chat")
    page.wait_for_selector("#st-prompt")
    page.evaluate("() => document.querySelector('.ucomposer').classList.remove('introhide')")
    pill = page.locator('.pp2[title="Длина ответа"] > .ibtn')
    if "Средний" not in pill.inner_text():
        fails.append(f"{tag}: default length {pill.inner_text()!r}")
    price = lambda: page.inner_text(".uprow").strip()
    if "Стоимость ответа" not in price() or "~" not in price() or "лимит до 10" not in price():
        fails.append(f"{tag}: default (medium) price line {price()!r}")
    pill.click()
    opts = [t.replace("\n", " ") for t in page.locator('.pp2[title="Длина ответа"] .opt').all_inner_texts()]
    if len(opts) != 3 or "до 2" not in opts[0] or "до 10" not in opts[1] or "до 40" not in opts[2]:
        fails.append(f"{tag}: length options {opts}")
    page.locator('.pp2[title="Длина ответа"] .opt[data-v="medium"]').click()
    page.wait_for_timeout(150)
    if "до 10" not in price() or "Средний" not in pill.inner_text():
        fails.append(f"{tag}: medium price/label {price()!r}")
    pill.click()
    page.locator('.pp2[title="Длина ответа"] .opt[data-v="short"]').click()
    # a long paste in «Короткий»: soft hint with a switch button, the text is kept, sending is refused
    page.fill("#st-prompt", "t" * 2500)
    hint = page.locator(".lenhint")
    if not hint.is_visible() or "Средний" not in hint.inner_text():
        fails.append(f"{tag}: no switch hint for 2500 chars in Короткий")
    page.click("#st-go")
    page.wait_for_timeout(300)
    if "лимита" not in page.inner_text("#st-note") or any('name="model"' in b for b in u.BODIES):
        fails.append(f"{tag}: Короткий let a 2500-char text through ({page.inner_text('#st-note')!r})")
    box = page.evaluate("() => { const t = document.getElementById('st-prompt'); return [t.clientHeight, getComputedStyle(t).overflowY]; }")
    page.fill("#st-prompt", "t" * 6500)
    if "Длинный" not in hint.inner_text():
        fails.append(f"{tag}: 6500 chars must suggest Длинный: {hint.inner_text()!r}")
    if box[0] > 220:
        fails.append(f"{tag}: textarea taller than 220px: {box}")
    page.locator(".lenhint .lenswitch").click()
    if pill.inner_text().strip() != "Длинный" or hint.is_visible():
        fails.append(f"{tag}: switch from the hint failed ({pill.inner_text()!r})")
    page.fill("#st-prompt", "t" * 12000)
    if page.evaluate("() => document.getElementById('st-prompt').value.length") != 12000 or hint.is_visible():
        fails.append(f"{tag}: 12000 chars in Длинный")
    page.click("#st-go")
    page.wait_for_timeout(600)
    sent = [b for b in u.BODIES if 'name="model"' in b]
    if not sent or 'name="length"\r\n\r\nlong' not in sent[-1] or "t" * 12000 not in sent[-1]:
        fails.append(f"{tag}: the request must carry length=long and the whole text")
    # the cut-answer plate: «Продолжить» + one-click switch to the next length
    page.locator('.pp2[title="Длина ответа"] > .ibtn').click()
    page.locator('.pp2[title="Длина ответа"] .opt[data-v="short"]').click()
    page.wait_for_selector(".stopplate", timeout=8000)
    plate = page.locator(".stopplate")
    if "выбранный лимит длины" not in plate.inner_text() or "Продолжить с этого места" not in plate.inner_text():
        fails.append(f"{tag}: stop plate text {plate.inner_text()!r}")
    sw = plate.locator(".lenswitch")
    if sw.inner_text().strip() != "Переключить на «Средний»":
        fails.append(f"{tag}: switch button {sw.inner_text()!r}")
    if shots:
        page.screenshot(path=os.path.join(shots, f"{tag}-plate.png"))
    sw.click()
    if pill.inner_text().strip() != "Средний" or not sw.is_disabled():
        fails.append(f"{tag}: the plate switch did not move the pill ({pill.inner_text()!r})")
    if overflow(page) > 1:
        fails.append(f"{tag}: overflow in chat {overflow(page)}px")


def check_glossary(page, base, fails, tag, shots):
    u.BODIES.clear()
    page.goto(base + "/glossary")
    page.wait_for_selector(".term")
    html = page.content()
    if "Fine-tuning" in html or page.locator("#fine-tuning").count():
        fails.append(f"{tag}: Fine-tuning is still in the glossary")
    for gone in ("hallucinations", "token", "context-window", "cfg", "seed", "negative-prompt", "fps", "render", "temperature", "system-prompt", "upload-limit", "license"):
        if page.locator(f"#{gone} .try").count():
            fails.append(f"{tag}: «Попробовать в студии» left on {gone}")
    for kept in ("prompt", "reference", "upscale", "img2img", "reasoning", "generation", "aspect-ratio"):
        if page.locator(f"#{kept} .try").count() != 1:
            fails.append(f"{tag}: «Попробовать в студии» missing on {kept}")
    data = page.evaluate("() => JSON.parse(document.getElementById('terms-data').textContent).map(t => t.id)")
    if "fine-tuning" in data:
        fails.append(f"{tag}: fine-tuning in terms-data")
    page.fill("#q", "zzzzqq")
    page.wait_for_timeout(150)
    if not page.locator("#empty [data-sug]").is_visible():
        fails.append(f"{tag}: no suggest button on an empty search")
    page.fill("#q", "")
    page.locator("#sug-open").scroll_into_view_if_needed()
    page.click("#sug-open")
    page.wait_for_selector("#sdlg[open]")
    st = page.evaluate("() => { const s = getComputedStyle(document.getElementById('sdlg')); return [s.borderRadius, s.backgroundColor, s.backdropFilter || s.webkitBackdropFilter]; }")
    if st[0] != "24px" or "blur(28px)" not in st[2]:
        fails.append(f"{tag}: suggest dialog style {st}")
    page.fill("#sword", "LoRA")
    if shots:
        page.screenshot(path=os.path.join(shots, f"{tag}-suggest.png"))
    page.click("#ssend")
    page.wait_for_timeout(500)
    if not any('"kind": "term_request"' in b.replace('":"', '": "') or '"kind":"term_request"' in b for b in u.BODIES):
        fails.append(f"{tag}: the suggestion was not posted to /api/web/support")
    if overflow(page) > 1:
        fails.append(f"{tag}: glossary overflow")


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    fails = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h}"
            ctx = br.new_context(viewport={"width": w, "height": h})
            ctx.add_init_script("try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}")  # the first-visit tour is not under test
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            for fn in (check_fonts, check_capsule_and_bonus, check_prompts, check_length, check_glossary):
                try:
                    fn(page, base, fails, tag, args.shots)
                except Exception as e:  # a crashed check is a failure, not a skipped one
                    fails.append(f"{tag}: {fn.__name__} crashed: {str(e)[:300]}")
            fails += [f"{tag}: page error {e}" for e in errors]
            ctx.close()
        br.close()
    print(f"{len(fails)} failures")
    for f in fails:
        print("FAIL", f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
