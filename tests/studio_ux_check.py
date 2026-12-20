"""Headless smoke test of the studio UX (not part of `unittest discover`): model picker tabs, reference upload, ratios, library, ad-block hint.

    python tests/studio_ux_check.py [--channel msedge]
Uses the mocked API of ui_composer_check (no network, no paid calls).
"""
import argparse
import http.server
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as u  # noqa: E402

PNG = u.PNG


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    args = ap.parse_args()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), u.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    fails = []

    def check(name, ok, extra=""):
        print(("ok   " if ok else "FAIL ") + name, extra if not ok else "")
        if not ok:
            fails.append(name)

    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        pg = br.new_page(viewport={"width": 1280, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(base + "/studio#images")
        pg.wait_for_selector("#st-go")
        # --- picker: tabs only switch the list inside the window
        pg.click("#st-model")
        pg.click(".ftabs button:has-text('Видео')")
        check("tab keeps the mode", pg.evaluate("location.hash") == "#images")
        check("window stays open", pg.is_visible(".famp"))
        check("video list shown", pg.locator(".famp .frow, .famp .fh").count() > 0 and "Veo" in pg.inner_text(".famp"))
        check("Qwen family on the text tab", (pg.click(".ftabs button:has-text('Текст')") or True) and "Qwen" in pg.inner_text(".famp"))
        pg.click(".ftabs button:has-text('Картинка')")
        pg.fill(".fsearch", "banana 3")
        pg.click(".famp .frow:has-text('Nano Banana 3')")
        check("picked image model stays in images", pg.evaluate("location.hash") == "#images")
        # --- reference upload + ratio
        pg.wait_for_selector("#st-go")
        check("plus enabled for a reference model", not pg.is_disabled(".ucomp-bar .uplus"))
        pg.click(".ucomp-bar .uplus")
        pg.set_input_files(".uup input[type=file]", {"name": "a.png", "mimeType": "image/png", "buffer": PNG})
        check("thumbnail shown", pg.locator(".uup .uthumbs img").count() == 1)
        pg.click(".pp2:has(button:has-text('1:1')) .ibtn")
        check("ratios are all active", pg.locator(".mppanel .opt:disabled").count() == 0 and pg.locator(".mppanel .opt").count() == 7)
        pg.click(".mppanel .opt:has-text('4:5')")
        pg.fill("#st-prompt", "кот")
        u.BODIES.clear()
        pg.click("#st-go")
        pg.wait_for_timeout(500)
        body = "".join(u.BODIES)
        check("ratio and reference sent", 'name="ratio"' in body and "4:5" in body and 'name="images[]"' in body)
        # model without a reference is disabled
        pg.click("#st-model")
        pg.fill(".fsearch", "Lite")
        pg.click(".famp .frow:has-text('Nano Banana Lite')")
        check("plus disabled for a text-only model", pg.is_disabled(".ucomp-bar .uplus"))
        # --- picking a model of another tab switches the studio
        pg.click("#st-model")
        pg.click(".ftabs button:has-text('Видео')")
        pg.click(".famp .frow:has-text('Veo')")
        pg.wait_for_selector("#st-go")
        check("video model switches the mode", pg.evaluate("location.hash") == "#video")
        # --- library
        pg.goto(base + "/studio#library")
        pg.wait_for_selector(".lcell")
        check("no history panel in the library", pg.locator(".lib .hpanel").count() == 0)
        check("only two tabs and search icon", pg.locator(".ltab").count() == 2 and pg.locator(".lsrch input").is_visible() and pg.locator(".lpill").count() == 1)
        grid = pg.evaluate("() => { const g = document.querySelector('.lgrid'); const c = document.querySelector('.lcell'); return [getComputedStyle(g).gap, c.offsetHeight, getComputedStyle(c).borderTopWidth]; }")
        check("seamless grid", grid[0].startswith("2px") and grid[1] >= 320 and grid[2] == "0px", str(grid))
        pg.hover(".lcell >> nth=1")
        check("three glass buttons", pg.locator(".lcell >> nth=1 >> .cc-col > *").count() == 3)
        pg.click(".lcell >> nth=1 >> .cc-col button[title='Ещё']")
        menu = pg.inner_text(".cc-menu")
        check("context menu items", all(t in menu for t in ("Выбрать", "Изменить", "Поделиться", "Добавить в папку", "Скопировать промпт", "В корзину")), menu)
        pg.keyboard.press("Escape")
        pg.click("body", position={"x": 5, "y": 5})
        pg.hover(".lcell >> nth=1")
        pg.click(".lcell >> nth=1 >> .cc-col button[title^='Взять']")
        pg.wait_for_selector(".libdock .uthumbs img")
        check("photo goes into the studio capsule", pg.is_visible(".libdock .ucomp-bar") and pg.locator(".libdock .umodes button").count() == 5)
        pg.click(".libdock .umodes button:has-text('Текст')")
        pg.wait_for_function("location.hash === '#chat'")
        check("Текст in the library capsule opens the chat", pg.evaluate("location.hash") == "#chat")
        check("no script errors", not errors, str(errors))
        pg.close()
        # --- ad-block hint
        ctx = br.new_context()
        pg = ctx.new_page()
        pg.add_init_script("document.addEventListener('DOMContentLoaded',()=>{const s=document.createElement('style');s.textContent='.adsbox{display:none!important}';document.head.append(s)})")
        pg.goto(base + "/studio#chat")
        pg.wait_for_selector("#adb-note", timeout=3000)
        check("ad-block hint appears", "нет рекламы" in pg.inner_text("#adb-note"))
        pg.click("#adb-note button")
        pg.reload()
        pg.wait_for_timeout(600)
        check("hint stays closed", pg.locator("#adb-note").count() == 0)
        pg.close()
        pg = br.new_page()
        pg.goto(base + "/studio#chat")
        pg.wait_for_timeout(600)
        check("no hint without a blocker", pg.locator("#adb-note").count() == 0)
        br.close()
    print(f"{len(fails)} failures")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
