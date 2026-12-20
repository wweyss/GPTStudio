"""Headless check: .ucomp-bar is display:flex and visible in all 5 modes, 4 viewports, with/without the New-Year (snow) theme.
    python tests/ucomp_bar_check.py [--channel msedge]
"""
import argparse
import http.server
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as u  # noqa: E402

JS = "() => { const e=document.querySelector('.ucomp-bar'); if(!e) return null; const c=getComputedStyle(e); return {d:c.display,h:e.offsetHeight,w:e.offsetWidth,p:!!document.querySelector('.ucomp-bar .upills'),pd:getComputedStyle(document.querySelector('.ucomp-bar .upills')||e).display}; }"


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    args = ap.parse_args()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), u.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    bad, n = [], 0
    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        for w, h in ((1920, 1080), (1366, 768), (1280, 800), (390, 844)):
            for holiday in (False, True):
                pg = br.new_page(viewport={"width": w, "height": h})
                pg.add_init_script(u.SKIP_TOUR)
                pg.goto(base + "/studio#chat")
                pg.wait_for_selector(".ucomposer .ucomp-bar", state="attached")
                if holiday:
                    pg.evaluate("document.body.dataset.holiday='new-year'; document.body.classList.add('snow')")
                for key, _ in u.MODES:
                    pg.evaluate("k => { location.hash = '#' + k }", key)
                    if key == "chat":  # the capsule is hidden on the chat welcome screen until «Начать общение»
                        pg.wait_for_selector(".wstart")
                        pg.click(".wstart")
                    pg.wait_for_selector(".ucomposer .ucomp-bar" if key == "chat" else ".ucomposer .ucomp-bar #st-go")  # chat: the send button shows once text is typed
                    pg.wait_for_timeout(350)
                    r = pg.evaluate(JS)
                    n += 1
                    if not r or r["d"] != "flex" or r["h"] <= 0 or r["w"] <= 0 or not r["p"] or r["pd"] != "flex":
                        bad.append((w, h, holiday, key, r))
                pg.close()
        br.close()
    print(f"{n} checks, {len(bad)} failures")
    for b in bad:
        print("FAIL", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
