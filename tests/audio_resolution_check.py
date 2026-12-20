"""Headless-browser check (not part of `unittest discover`): the «Музыка и голос» tab, the global sidebar / mobile player, two Suno tracks and the
1K / 2K / 4K resolution pill with its live coin estimate.

    python tests/audio_resolution_check.py [--channel msedge] [--shots DIR]
Uses the mocked API of ui_composer_check (no network, no paid calls). Screenshots: DIR/preview-*.png (default: the system temp dir).
"""
import argparse
import http.server
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as u  # noqa: E402

_base_api = u.api
JOB = {"action": "generate", "credits": 219, "refunded": False, "created_at": "2026-01-01T10:00:00+00:00", "text": None, "error": None, "status": "succeeded"}
SUNO = dict(JOB, id="00000000-0000-0000-0000-0000000000a1", model="suno", prompt="Лёгкий поп про лето", model_name="Suno",
            files=[{"index": 0, "mime": "audio/mpeg", "name": "a"}, {"index": 1, "mime": "image/jpeg", "name": "c"},
                   {"index": 2, "mime": "audio/mpeg", "name": "b"}, {"index": 3, "mime": "image/jpeg", "name": "c"}],
            tracks=[{"title": "Летний бриз", "lyrics": "Куплет 1\nСтроки песни\n\nПрипев\nЛето, лето"}, {"title": "Летний бриз (версия 2)", "lyrics": "Куплет 1\nДругая версия"}])
VOICE = dict(JOB, id="00000000-0000-0000-0000-0000000000a2", model="voice_tts", prompt="Добро пожаловать в студию", model_name="Озвучка", credits=12,
             files=[{"index": 0, "mime": "audio/mpeg", "name": "v"}], tracks=[])


def api(path):
    if path.startswith("/api/miniapp/catalog"):
        d = _base_api(path)
        for it in d["items"]:
            if it["key"] == "flux31":
                it.update(resolutions=["1K", "2K", "4K"], resprices={"1K": [40], "2K": [80], "4K": [380]})
            if it["key"] == "voice_tts":
                it["voices"] = [{"id": "anna", "name": "Анна", "hint": "тёплый"}, {"id": "ivan", "name": "Иван", "hint": "бас"}]
        return d
    if path.startswith("/api/miniapp/history") and "kind=" in path and ("kind=audio" in path or "kind=music" in path or "kind=voice" in path):
        items = [SUNO, VOICE] if "kind=audio" in path else [SUNO] if "kind=music" in path else [VOICE]
        return {"ok": True, "items": items, "next": None}
    return _base_api(path)


u.api = api


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default=tempfile.gettempdir())
    args = ap.parse_args()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), u.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    fails, shots = [], []

    def check(name, ok):
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            fails.append(name)

    def shot(page, name):
        path = os.path.join(args.shots, f"preview-{name}.png")
        page.screenshot(path=path)
        shots.append(path)

    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        ctx = br.new_context(viewport={"width": 1366, "height": 800})
        ctx.add_init_script(u.SKIP_TOUR)
        pg = ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        # --- resolution pill
        pg.goto(base + "/studio#images")
        pg.wait_for_selector("#st-price")
        pg.wait_for_timeout(300)
        pg.locator('.pp2[title="Количество фото"] > .ibtn').click()
        pg.locator('.pp2[title="Количество фото"] .opt[data-v="1"]').first.click()
        pg.evaluate("() => { const d = state.drafts.images; d.model = 'flux31'; route(); }")
        pg.wait_for_selector('.pp2[title="Разрешение"]')
        res = pg.locator('.pp2[title="Разрешение"]')
        check("resolution pill is visible for FLUX 3.1", res.is_visible())
        price = lambda: int("".join(c for c in pg.inner_text("#st-price") if c.isdigit()))
        check("1K price from resprices", price() == 40)
        res.locator("> .ibtn").click()
        pg.wait_for_timeout(600)
        shot(pg, "resolution-pill")
        res.locator('.opt[data-v="4K"]').first.click()
        pg.wait_for_timeout(150)
        check("4K updates the live estimate", price() == 380 and pg.inner_text('.pp2[title="Разрешение"] > .ibtn').strip().endswith("4K"))
        pg.evaluate("() => { const d = state.drafts.images; d.model = 'flux'; route(); }")
        pg.wait_for_timeout(300)
        check("no pill for a model without tiers", pg.locator('.pp2[title="Разрешение"]').is_hidden() or pg.locator('.pp2[title="Разрешение"]').count() == 0)
        # --- «Музыка и голос»
        pg.goto(base + "/studio#audio")
        pg.wait_for_selector(".plrow")
        pg.wait_for_timeout(1500)
        check("playlist shows 2 Suno tracks + 1 voice row", pg.locator(".plrow").count() == 3)
        check("sidebar has ONE audio entry", pg.locator('aside a[data-k="audio"]').count() == 1 and pg.locator('aside a[data-k="voice"]').count() == 0)
        check("player hidden before anything plays", pg.locator("#gp").is_hidden())
        shot(pg, "music-voice-tab")
        pg.locator(".plrow").first.click()
        pg.hover("aside")  # the desktop sidebar is a 64px rail; its player shows title and controls only while it is expanded
        pg.wait_for_timeout(700)
        check("sidebar player appears with the track title", pg.locator("#gp").is_visible() and "Летний бриз" in pg.inner_text("#gp"))
        pg.locator("#gp .gp-sh").click()
        pg.locator("#gp .gp-rp").click()
        check("shuffle / repeat toggle", pg.locator("#gp .gp-sh").get_attribute("aria-pressed") == "true" and pg.locator("#gp .gp-rp").get_attribute("aria-pressed") == "true")
        pg.locator("#gp .gp-lyr").click()
        pg.wait_for_selector("dialog.gm-dlg[open]")
        check("track overlay with lyrics and quick actions", "Припев" in pg.inner_text("dialog.gm-dlg") and pg.locator("dialog.gm-dlg >> text=Скачать").count() == 1)
        pg.keyboard.press("Escape")
        pg.evaluate("() => { location.hash = '#library'; }")
        pg.wait_for_timeout(500)
        check("player survives a tab change", pg.locator("#gp").is_visible())
        check("library «Все» is visual-only (no audio chips)", pg.locator(".lfil button", has_text="Музыка").count() == 0)
        pg.evaluate("() => { location.hash = '#audio'; }")
        pg.wait_for_selector(".plrow")
        pg.wait_for_timeout(1500)
        shot(pg, "sidebar-player")
        # --- mobile bar
        mob = br.new_context(viewport={"width": 390, "height": 800}, is_mobile=True, has_touch=True)
        mob.add_init_script(u.SKIP_TOUR)
        mp = mob.new_page()
        mp.on("pageerror", lambda e: errors.append(str(e)))
        mp.goto(base + "/studio#audio")
        mp.wait_for_selector(".plrow")
        mp.locator(".plrow").first.click()
        mp.wait_for_timeout(300)
        check("mobile bottom bar is visible", mp.locator("#gp-bar").is_visible())
        shot(mp, "mobile-bar")
        mp.locator("#gp-bar").click()
        mp.wait_for_timeout(200)
        check("tap on the bar opens the full sheet", mp.locator(".gp-sheet").is_visible())
        shot(mp, "mobile-sheet")
        check("no page errors", not errors)
        if errors:
            print(errors)
        br.close()
    print("\n".join(shots))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
