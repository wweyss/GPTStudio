"""Headless-browser check of the full-screen result canvas and the generation-error plate in app.html
(not part of `unittest discover`):  python tests/ui_canvas_check.py [--channel msedge] [--shots DIR]

Mocked API only (no network, no paid calls). Checks at 1920x1080, 1366x768 and 390x844: the finished work fills the studio area
right of the sidebar and above the capsule, the glass micro-buttons appear on hover / tap, «×» closes it, human model names are
shown instead of slot ids, and a failed job shows the reason + «⚑ Пожаловаться на ошибку» (POST kind=job_error).
"""
import argparse
import http.server
import os
import sys
import struct
import threading
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as c  # noqa: E402

def solid_png(w, h, rgb=(70, 100, 170)):
    """A small valid PNG of a given size (no Pillow needed): the canvas must scale a modest picture up to the work area."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


JOB = "00000000-0000-0000-0000-000000000001"
STATE = {"status": "succeeded"}
base_api = c.api


def api(path):
    if path.startswith("/api/miniapp/history"):
        if STATE["status"] == "failed":
            job = {"id": JOB, "action": "generate", "model": "banana_pro", "model_name": "Nano Banana Pro", "prompt": "кот", "status": "failed",
                   "credits": None, "refunded": True, "created_at": "2026-01-01T10:00:00+00:00", "files": [], "text": None,
                   "error": "Нейросеть отклонила запрос по правилам безопасности — так бывает и с безобидными запросами. Переформулируйте описание или выберите другую модель — монетки возвращены на баланс"}
        else:
            job = {"id": JOB, "action": "generate", "model": "banana_pro", "model_name": "Nano Banana Pro", "prompt": "кот", "status": "succeeded",
                   "credits": 80, "refunded": False, "created_at": "2026-01-01T10:00:00+00:00",
                   "files": [{"index": 0, "mime": "image/png", "name": "0.png"}], "text": None, "error": None}
        return {"ok": True, "items": [job] if "kind=image" in path or "limit=24" in path else [], "next": None}
    return base_api(path)


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots")
    args = ap.parse_args()
    c.api = api
    c.PNG = solid_png(640, 480)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), c.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    fails = []

    def check(name, ok, extra=""):
        print(("ok   " if ok else "FAIL ") + name, "" if ok else extra)
        if not ok:
            fails.append(name)

    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel)
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h} "
            mobile = w < 500
            ctx = br.new_context(viewport={"width": w, "height": h}, has_touch=mobile, is_mobile=mobile)
            ctx.add_init_script(c.SKIP_TOUR)
            pg = ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            del c.BODIES[:]
            # ---- success canvas
            STATE["status"] = "succeeded"
            pg.goto(base + "/studio#images")
            pg.wait_for_selector("#st-price")
            pg.fill("#st-prompt", "кот")
            pg.click("#st-go")
            pg.wait_for_selector("#st-feed.cv .cvframe img", timeout=5000)
            pg.wait_for_timeout(500)
            r = pg.evaluate("""() => { const q = s => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect();
                return {l: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width, h: b.height}; };
                return {feed: q('#st-feed'), frame: q('.cvframe'), comp: q('.ucomposer'), side: q('.sidebar, nav.side, #side, aside'), vw: innerWidth, vh: innerHeight} }""")
            check(tag + "canvas fills the work area", r["feed"]["w"] > r["vw"] * (0.9 if mobile else 0.6) and r["feed"]["h"] > r["vh"] * 0.35, str(r["feed"]))
            check(tag + "canvas sits above the capsule", r["feed"]["b"] <= r["comp"]["t"] + 2, f"{r['feed']} {r['comp']}")
            check(tag + "work fits the canvas", r["frame"]["l"] >= r["feed"]["l"] - 1 and r["frame"]["r"] <= r["feed"]["r"] + 1
                  and r["frame"]["t"] >= r["feed"]["t"] - 1 and r["frame"]["b"] <= r["feed"]["b"] + 1, str(r["frame"]))
            if r["side"] and not mobile:
                check(tag + "sidebar not covered", r["feed"]["l"] >= r["side"]["r"] - 2, f"{r['feed']} {r['side']}")
            fill = pg.evaluate("(() => { const f = document.querySelector('.cvframe').getBoundingClientRect(), v = document.querySelector('#st-feed').getBoundingClientRect(); return Math.max(f.width / v.width, f.height / (v.height - 56)) })()")
            check(tag + "a small picture is scaled up to the work area", fill > 0.8, f"fill={fill:.2f}")
            check(tag + "capsule input still usable", pg.locator("#st-prompt").is_visible() and pg.locator("#st-prompt").is_enabled())
            if mobile:
                pg.locator(".cvframe").tap(position={"x": 20, "y": 80})
            else:
                pg.locator(".cvframe").hover()
            pg.wait_for_timeout(400)
            ob = pg.evaluate("""() => { const bar = document.querySelector('.cvbar'); const cs = getComputedStyle(bar);
                const ic = [...bar.querySelectorAll('.cvic')], r = ic.map(b => { const x = b.getBoundingClientRect(), s = getComputedStyle(b); return [Math.round(x.width), Math.round(x.height), s.borderRadius, s.backdropFilter || s.webkitBackdropFilter]; });
                return {op: cs.opacity, n: ic.length, shapes: r, tips: ic.map(b => b.dataset.tip), svg: ic.every(b => b.querySelector('svg')), txt: bar.innerText.trim(),
                        tops: new Set(ic.map(b => Math.round(b.getBoundingClientRect().top))).size, close: !!document.querySelector('.cvclose'),
                        model: (document.querySelector('.cvmodel') || {}).textContent} }""")
            check(tag + "glass icon buttons appear", ob["op"] == "1" and ob["n"] == 5 and all(s[0] == s[1] == 38 and "blur(20px)" in (s[3] or "") and (s[2].startswith("999") or float(s[2][:-2]) >= 19) for s in ob["shapes"]), str(ob))
            check(tag + "icon-only buttons in one row", ob["txt"] == "" and ob["svg"] and ob["tops"] == 1, str(ob))
            check(tag + "button tooltips", ob["tips"] == ["Скачать", "Использовать промпт", "Редактировать / взять за основу", "Копировать промпт", "Поделиться"], str(ob["tips"]))
            check(tag + "model badge", bool(ob["model"]) and "banana_pro" not in ob["model"], str(ob["model"]))
            check(tag + "close button", ob["close"])
            body = pg.inner_text("body")
            check(tag + "no raw slot id on screen", "banana_pro" not in body)
            if args.shots:
                os.makedirs(args.shots, exist_ok=True)
                pg.screenshot(path=os.path.join(args.shots, f"canvas-{w}.png"))
            pg.click(".cvclose")
            pg.wait_for_timeout(300)
            check(tag + "close button returns the empty studio", pg.locator("#st-feed.cv").count() == 0)
            # ---- human model name in the library
            pg.evaluate("location.hash = '#library'")
            pg.wait_for_timeout(900)
            lib = pg.inner_text("body")
            check(tag + "library shows the human model name", "banana_pro" not in lib)
            # ---- error plate
            STATE["status"] = "failed"
            del c.BODIES[:]
            pg.goto(base + "/studio#images")  # a fresh page: the mocked job keeps its id, the dismissed state must not carry over
            pg.reload()
            pg.wait_for_selector("#st-price")
            pg.fill("#st-prompt", "кот")
            pg.click("#st-go")
            pg.wait_for_selector(".cverr", timeout=5000)
            txt = pg.inner_text(".cverr")
            check(tag + "error plate: reason + refund + report button", "фильтром безопасности" in txt and "монетки возвращены" in txt and "Пожаловаться на ошибку" in txt, txt)
            check(tag + "error plate has no «Кредиты»", "Кредиты" not in txt and "banana_pro" not in txt)
            pg.wait_for_timeout(600)  # the canvas fade-in must be over
            if args.shots:
                pg.screenshot(path=os.path.join(args.shots, f"error-{w}.png"))
            del c.BODIES[:]
            pg.click(".cvrep")
            pg.wait_for_timeout(500)
            check(tag + "report posts kind=job_error with the job id", any('"job_error"' in b and JOB in b for b in c.BODIES), str(c.BODIES[-1:]))
            check(tag + "no page errors", not errors, str(errors))
            ctx.close()
        br.close()
    print("FAIL" if fails else "ALL OK")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
