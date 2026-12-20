"""Headless check (not part of unittest discover): doubled landing ribbon, Trends curtain, Studio start without header, floating cloud in an empty Library.
    python tests/ui_hero_double_check.py [--channel msedge] [--shots DIR]
"""
import argparse, copy, os, sys, threading, http.server
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_pro_gallery_check as g  # noqa: E402

base_check = g.base_check


def run(args):
    from playwright.sync_api import sync_playwright
    base_check.load_cards(None)
    for i in range(28, 101):
        c = copy.deepcopy(g.CARDS[0]); c.update(id=i, title=f"Card {i}", sort_order=i * 10, ref_id=f"x-{i}"); g.CARDS.append(c)
    for c in g.CARDS[:6]:
        c.update(kind='before_after', before_url=c['media_url'].replace('?v=1','?part=before&v=1'))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), g.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    fails, n = [], iter(range(1000))
    if args.shots: os.makedirs(args.shots, exist_ok=True)
    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel) if args.channel else pw.chromium.launch()
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag, mob = f"{w}x{h}", w < 700
            ctx = br.new_context(viewport={"width": w, "height": h}, has_touch=mob, is_mobile=mob); ctx.add_init_script(base_check.SKIP_TOUR)
            p = ctx.new_page(); errs = []; p.on("pageerror", lambda e: errs.append(str(e)))
            f = lambda m: fails.append(f"{tag}: {m}")  # noqa: E731
            shot = lambda s: p.screenshot(path=os.path.join(args.shots, f"{tag}-{s}.png")) if args.shots else None  # noqa: E731
            # 1 landing
            p.goto(base + "/landing", wait_until="domcontentloaded"); p.wait_for_timeout(1500)
            cnt = p.evaluate("() => new Set([...document.querySelectorAll('#trends-flow .tfl:first-child .tc')].map(c=>c.querySelector('.tt,img')&&(c.querySelector('.tt')||{}).textContent)).size")
            tot = p.locator("#trends-flow .tfl:first-child .tc").count()
            if tot < 100 or cnt < 100: f(f"landing unique cards {cnt}/{tot}")
            if p.locator("#trends-flow .ba input:not([disabled])").count(): f("landing compare is still interactive")
            x0 = p.evaluate("() => document.scrollingElement.scrollTop"); p.mouse.wheel(0, 500); p.wait_for_timeout(300)
            if p.evaluate("() => document.scrollingElement.scrollTop") <= x0: f("landing does not scroll natively")
            shot("landing")
            # 2 trends curtain
            g.MODE["history"] = "empty"
            p.goto(base + f"/studio?n={next(n)}#trends", wait_until="domcontentloaded"); p.wait_for_selector(".tmas .tmc", timeout=8000)
            if not p.locator(".tcmp").count(): f("no before/after card in Trends")
            else:
                el = p.locator(".tcmp").first; el.scroll_into_view_if_needed(); b = el.bounding_box()
                p.mouse.move(b["x"] + b["width"] * .5, b["y"] + b["height"] * .5); p.mouse.down(); p.mouse.move(b["x"] + b["width"] * .8, b["y"] + b["height"] * .5, steps=4); p.wait_for_timeout(200); p.mouse.up(); p.wait_for_timeout(100)
                pv = p.evaluate("() => parseFloat(document.querySelector('.tcmp').style.getPropertyValue('--p'))")
                if not 70 < pv < 90: f(f"curtain did not follow the drag: {pv}")
                if "Референс" not in el.inner_text() or "Результат" not in el.inner_text(): f("badges missing")
                shot("trends")
            # 3 studio
            p.goto(base + f"/studio?n={next(n)}#images", wait_until="domcontentloaded"); p.wait_for_selector(".smas .tmc", timeout=8000)
            if "Все тренды" in p.inner_text("main") or p.locator(".lshead").count(): f("studio still has the trends header")
            if p.locator(".smas .tcmp").count(): f("studio has heavy curtains")
            top = p.evaluate("() => document.querySelector('.smas').getBoundingClientRect().top - document.querySelector('.smas-wrap').getBoundingClientRect().top")
            if p.evaluate("() => parseFloat(getComputedStyle(document.querySelector('.smas-wrap')).paddingTop)") != 12: f("studio padding-top != 12")
            sc = p.evaluate("() => { const m=document.querySelector('.smas-wrap'); let e=m; while(e&&e!==document.body){const o=getComputedStyle(e).overflowY; if((o==='auto'||o==='scroll')&&e.scrollHeight>e.clientHeight+10)return e.className||e.tagName; e=e.parentElement} return null }")
            if not sc: f("studio showcase is not scrollable")
            else:
                y0 = p.evaluate("(c) => { const e=document.querySelector('.'+c.split(' ')[0]); return e.scrollTop }", sc); p.mouse.move(w / 2, h / 2); p.mouse.wheel(0, 600); p.wait_for_timeout(400)
                if p.evaluate("(c) => document.querySelector('.'+c.split(' ')[0]).scrollTop", sc) <= y0: f("studio showcase does not scroll under the capsule")
            shot("studio")
            # 4 library cloud
            p.goto(base + f"/studio?n={next(n)}#library", wait_until="domcontentloaded"); p.wait_for_selector(".lempty .lcc", timeout=8000); p.wait_for_timeout(500)
            if p.locator(".lempty-act .btn").count() != 2: f("library empty buttons")
            if "translate3d" not in p.evaluate("() => getComputedStyle(document.querySelector('.lcc>div')).animationName") and not p.evaluate("() => document.querySelector('.lcc>div').getAnimations().length"): f("cloud not animated")
            if p.evaluate("() => document.documentElement.scrollWidth > innerWidth + 1"): f("horizontal overflow in library")
            if "rgba(14, 16, 22, 0.42)" not in p.evaluate("() => getComputedStyle(document.querySelector('.lempty-card')).backgroundColor"): f("library plate is not glass")
            cards = p.locator(".lcc").count()
            if not 10 <= cards <= 12: f(f"orbit cards {cards}")
            d0 = p.evaluate("() => { const c=document.querySelector('.lempty-card').getBoundingClientRect(), r=document.querySelector('.lcc').getBoundingClientRect(); return Math.hypot(r.x+r.width/2-c.x-c.width/2, r.y+r.height/2-c.y-c.height/2) }")
            shot("library")
            p.hover(".lempty-tr"); p.wait_for_timeout(1400)
            d1 = p.evaluate("() => { const c=document.querySelector('.lempty-card').getBoundingClientRect(), r=document.querySelector('.lcc').getBoundingClientRect(); return Math.hypot(r.x+r.width/2-c.x-c.width/2, r.y+r.height/2-c.y-c.height/2) }")
            if d1 >= d0 - 5: f(f"hover does not pull cards ({d0:.0f}->{d1:.0f})")
            shot("library-hover")
            p.click(".lempty-tr"); p.wait_for_timeout(250)
            if not p.locator(".lempty.dive").count(): f("no dive class on click")
            shot("library-dive")
            p.wait_for_selector(".tmas .tmc", timeout=8000)
            if p.evaluate("() => location.hash") != "#trends": f("dive did not open trends")
            g.MODE["history"] = "empty"
            p.click(".tsug"); p.wait_for_selector("dialog.sugglass[open]", timeout=4000); p.wait_for_timeout(400)
            if "26px" not in p.evaluate("() => getComputedStyle(document.querySelector('dialog.sugglass')).borderRadius"): f("suggest dialog not glass")
            if not p.locator(".sugcta").count(): f("suggest empty state has no CTA")
            shot("suggest")
            p.click(".sugcta"); p.wait_for_timeout(400)
            if p.locator("dialog.sugglass").count() or p.evaluate("() => location.hash") != "#images": f("CTA does not open studio")
            g.MODE["history"] = "two"
            p.goto(base + f"/studio?n={next(n)}#library", wait_until="domcontentloaded"); p.wait_for_selector(".lcell", timeout=8000)
            if p.locator(".lcloud").count(): f("cloud visible with works")
            if errs: f(f"js errors {errs}")
            ctx.close()
        br.close()
    print("\n".join(fails) or "ALL OK"); return 1 if fails else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--channel"); ap.add_argument("--shots"); sys.exit(run(ap.parse_args()))
