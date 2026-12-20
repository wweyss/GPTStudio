"""Headless check of the v3 workspace UI (fonts, price window, composer, mic/send swap, attachments, selection plate, message
actions, «Мои чаты» in the sidebar, model families). Not part of `unittest discover`.

    python tests/ui_v3_check.py [--channel msedge] [--shots DIR]
"""
import argparse
import http.server
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as base  # noqa: E402

CHAT = {"ok": True, "current": "7", "items": [{"id": "7", "title": "Тестовый диалог", "count": 2, "updated_at": "2026-01-01T10:00:00+00:00"},
                                               {"id": "8", "title": "Второй чат", "count": 4, "updated_at": "2026-01-02T10:00:00+00:00"}]}
MSGS = {"ok": True, "items": [
    {"id": "1", "role": "user", "content": "Привет, расскажи про Python", "model": "gpt4o", "created_at": "2026-01-01T10:00:00+00:00"},
    {"id": "2", "role": "assistant", "content": "Python — язык программирования.\n```py\nprint(1)\n```\nПодробнее позже.", "model": "gpt4o",
     "created_at": "2026-01-01T10:00:01+00:00"}]}
orig_api = base.api


def api(path):
    if path.startswith("/api/web/dialogs") and "/messages" in path:
        return MSGS
    if path.startswith("/api/web/dialogs"):
        return CHAT
    out = orig_api(path)
    if path.startswith("/api/miniapp/catalog"):
        for i in out["items"]:
            if i["kind"] == "text":
                i["ceil"] = 40
                i["vision"] = i["key"] in ("gpt4o", "claude")
    if path.startswith("/api/auth/me"):
        out["user"]["paid"], out["user"]["bonus"] = 12, 3
    return out


base.api = api


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), base.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    fails = []

    def check(ok, msg):
        if not ok:
            fails.append(msg)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel or None)
        for label, size in (("1920", (1920, 1080)), ("1366", (1366, 768)), ("390", (390, 844))):
            ctx = browser.new_context(viewport={"width": size[0], "height": size[1]})
            ctx.add_init_script("try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}")  # the first-visit tour is not under test
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url + "/studio#chat")
            page.wait_for_selector(".msg.ai", timeout=5000)
            page.wait_for_timeout(500)
            shot = lambda name: args.shots and page.screenshot(path=os.path.join(args.shots, f"{label}-{name}.png"))
            os.makedirs(args.shots or ".", exist_ok=True)
            mobile = size[0] < 900
            # empty input: mic is where the send button is, send collapsed
            send_w = page.evaluate("document.querySelector('#st-go').getBoundingClientRect().width")
            check(send_w < 2, f"{label}: send button not collapsed when empty ({send_w})")
            check(page.locator(".umic").is_visible(), f"{label}: mic hidden")
            page.fill("#st-prompt", "привет")
            page.wait_for_timeout(400)
            send_w = page.evaluate("document.querySelector('#st-go').getBoundingClientRect().width")
            mic_r = page.evaluate("document.querySelector('.umic').getBoundingClientRect().right")
            send_l = page.evaluate("document.querySelector('#st-go').getBoundingClientRect().left")
            check(send_w > 30 and mic_r <= send_l + 1, f"{label}: send did not appear to the right of the mic ({send_w},{mic_r},{send_l})")
            # price window
            price = page.inner_text(".uprow")
            check("Стоимость" in price or "Максимум" in price, f"{label}: price line {price!r}")
            check("до 40" in price or "по остатку" in price, f"{label}: no window in {price!r}")
            # text starts at the + button
            tl = page.evaluate("document.querySelector('#st-prompt').getBoundingClientRect().left + parseFloat(getComputedStyle(document.querySelector('#st-prompt')).paddingLeft)")
            pl = page.evaluate("document.querySelector('.uplus').getBoundingClientRect().left")
            check(abs(tl - pl) <= 6, f"{label}: text left {tl} vs plus left {pl}")
            # no right column; chats in the sidebar on desktop
            check(page.locator(".cdrawer").count() == 0, f"{label}: right column still exists")
            if not mobile:
                check(page.locator("#side #side-chats .ditem").count() == 2, f"{label}: chats missing in sidebar")
                check(not page.locator("#side-toggle").is_visible(), f"{label}: vertical handle visible")
            check(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), f"{label}: horizontal overflow")
            # price line fully above the window bottom
            pb = page.evaluate("document.querySelector('.uprow').getBoundingClientRect().bottom")
            check(pb <= size[1] - 4, f"{label}: price line clipped ({pb} > {size[1]})")
            # attachments
            page.set_input_files("input[type=file]", [{"name": "a.txt", "mimeType": "text/plain", "buffer": b"hello"}])
            page.wait_for_timeout(200)
            check(page.locator(".achip").count() == 1, f"{label}: attachment chip missing")
            page.locator(".achip button").click()
            check(page.locator(".achip").count() == 0, f"{label}: chip not removed")
            # message actions + selection plate
            if not mobile:
                msg = page.locator(".msg.ai").first
                msg.hover()
                page.wait_for_timeout(300)
                w0 = page.evaluate("document.querySelector('.msg.ai .mbtn').getBoundingClientRect().width")
                page.locator(".msg.ai .mbtn").first.hover()
                page.wait_for_timeout(450)
                w1 = page.evaluate("document.querySelector('.msg.ai .mbtn').getBoundingClientRect().width")
                check(w0 <= 30 and w1 > 60, f"{label}: action button does not expand ({w0}->{w1})")
                page.evaluate("""() => { const t = document.querySelector('.msg.ai .mtxt'); const r = document.createRange(); r.selectNodeContents(t);
                    const s = getSelection(); s.removeAllRanges(); s.addRange(r); }""")
                page.mouse.move(400, 300)
                page.mouse.down()
                page.mouse.up()
                page.evaluate("() => { const t = document.querySelector('.msg.ai .mtxt'); const r = document.createRange(); r.selectNodeContents(t); const s = getSelection(); s.removeAllRanges(); s.addRange(r); document.dispatchEvent(new MouseEvent('mouseup', {bubbles: true})); }")
                page.wait_for_timeout(300)
                check(page.locator(".selbar").count() == 1, f"{label}: selection plate missing")
                shot("selection")
            # fonts
            page.evaluate("setFont('manrope')")
            check(page.evaluate("getComputedStyle(document.body).fontFamily").startswith('"Manrope"') or "Manrope" in page.evaluate("getComputedStyle(document.body).fontFamily"), f"{label}: font did not switch")
            page.evaluate("setFont('onest')")
            shot("chat")
            # models
            page.evaluate("location.hash = '#models'")
            page.wait_for_selector(".fcard")
            check(page.locator(".fam-tabs button").count() == 5, f"{label}: tabs")
            check(page.locator(".fcard", has_text="Временно").count() == 0, f"{label}: unavailable shown")
            check(page.locator(".fcard .fpill").count() > 5, f"{label}: version pills missing")
            shot("models")
            # images mode: enhance pill, styles
            page.evaluate("location.hash = '#images'")
            page.wait_for_selector(".enhtog")
            page.wait_for_timeout(300)
            check("·" not in page.inner_text(".enhtog .enhpill"), f"{label}: stray dot in enhance pill")
            shot("images")
            check(not errors, f"{label}: page errors {errors}")
            page.close()
        browser.close()
    print("\n".join(fails) or "ALL OK")
    sys.exit(1 if fails else 0)


main()
