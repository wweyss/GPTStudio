"""Headless check of the UI polish (not part of `unittest discover`): fonts, dyslexia mode, prompt-enhance toggle, touch CSS,
model picker, library filters, styles popover, landing before/after + hero cards.

    python tests/ui_polish_check.py [--channel msedge]
Mocked API, no network, no paid calls.
"""
import argparse
import http.server
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as u  # noqa: E402

ROOT = u.ROOT
POSTS = []


class H(u.Handler):
    def do_GET(self):
        if self.path.split("#")[0].split("?")[0] == "/landing":
            body = open(os.path.join(ROOT, "landing.html"), "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def do_POST(self):
        POSTS.append(self.path)
        if self.path.startswith("/api/prompts/enhance"):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps({"ok": True, "prompt": "улучшенный кот", "credits": 1}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_POST()


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    args = ap.parse_args()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    fails = []

    def check(name, ok, extra=""):
        print(("ok   " if ok else "FAIL ") + name, "" if ok else extra)
        if not ok:
            fails.append(name)

    def overlap(a, b):
        return not (a["r"] <= b["l"] or b["r"] <= a["l"] or a["b"] <= b["t"] or b["b"] <= a["t"])

    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h} "
            mobile = w < 900
            ctx = br.new_context(viewport={"width": w, "height": h}, has_touch=mobile, is_mobile=mobile)
            ctx.add_init_script("try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}")  # the first-visit tour is not under test
            pg = ctx.new_page()
            errors, urls = [], []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("request", lambda r: urls.append(r.url))
            pg.goto(base + "/studio#images")
            pg.wait_for_selector("#st-go", state="attached")
            # ---- fonts + touch
            ff = pg.evaluate("getComputedStyle(document.body).fontFamily")
            check(tag + "Roboto default", ff.startswith('Roboto'), ff)
            check(tag + "tap highlight transparent", pg.evaluate("getComputedStyle(document.querySelector('button')).getPropertyValue('-webkit-tap-highlight-color')") in ("rgba(0, 0, 0, 0)", "transparent"))
            check(tag + "buttons: no select / manipulation", pg.evaluate("(()=>{const s=getComputedStyle(document.querySelector('#st-go'));return s.userSelect==='none'&&s.touchAction==='manipulation'})()"))
            if mobile:
                check(tag + "inputs >= 16px", pg.evaluate("parseFloat(getComputedStyle(document.querySelector('#st-prompt')).fontSize)") >= 16)
            # profile menu: font list + dyslexia
            pg.click("#pchip")
            pg.click(".fsw-btn")
            names = pg.locator(".fsw-list button span:first-child").all_inner_texts()
            check(tag + "3 fonts in menu", names == ["Классический", "Свободный", "Комфортный (дислексия)"], str(names))
            pg.click(".fsw-list button:has-text('Свободный')")
            check(tag + "font choice applied + saved", pg.evaluate("document.documentElement.dataset.font==='montserrat'&&localStorage.getItem('gs.font')==='montserrat'"))
            pg.click(".fsw-list button:has-text('Комфортный')")
            st = pg.evaluate("(()=>{const s=getComputedStyle(document.body);return [s.letterSpacing,s.wordSpacing,s.color,s.fontFamily,localStorage.getItem('gs.font')]})()")
            check(tag + "dyslexia font: Andika, warm text, normal spacing", st[0] == "normal" and st[1] == "0px" and st[2] == "rgb(243, 238, 228)" and st[3].startswith('Andika') and st[4] == "dys", str(st))
            check(tag + "dyslexia glyphs loaded (Cyrillic)", pg.evaluate("document.fonts.load('16px Andika','Привет').then(r=>r.length>0)"))
            pg.click(".fsw-list button:has-text('Классический')")
            check(tag + "back to the classic font", pg.evaluate("!document.documentElement.hasAttribute('data-font')"))
            pg.keyboard.press("Escape")
            # ---- enhancer toggle
            pg.fill("#st-prompt", "кот")
            tog = pg.locator(".enhtog .enhpill")
            check(tag + "enhancer off by default", tog.get_attribute("aria-pressed") == "false" and not pg.locator(".enhseg").is_visible())
            p0 = pg.inner_text("#st-price")
            tog.click()
            check(tag + "enhancer on shows segment", pg.locator(".enhseg").is_visible() and "Быстро · 1" in pg.inner_text(".enhseg") and "Креативно · 2" in pg.inner_text(".enhseg"), pg.inner_text(".enhseg"))
            base_price = int("".join(c for c in p0.split("(")[0] if c.isdigit()))
            on_price = int("".join(c for c in pg.inner_text("#st-price").split("(")[0] if c.isdigit()))
            check(tag + "price +1 for gentle", on_price == base_price + 1, f"{base_price}->{on_price}")
            pg.click(".enhseg button:has-text('Креативно')")
            on2 = int("".join(c for c in pg.inner_text("#st-price").split("(")[0] if c.isdigit()))
            check(tag + "price +2 for detailed", on2 == base_price + 2, f"{on2}")
            pg.wait_for_timeout(450)
            e = pg.evaluate("(()=>{const r=s=>{const b=document.querySelector(s).getBoundingClientRect();return {l:b.left,r:b.right,t:b.top,b:b.bottom}};return [r('.enhtog'),r('#st-model'),r('.upills'),r('.ucomp-bar')]})()")
            check(tag + "enhancer does not cover the model picker", not overlap(e[0], e[1]), str(e[:2]))
            check(tag + "enhancer inside viewport", e[0]["r"] <= w + 1 and e[0]["l"] >= 0, str(e[0]))
            POSTS.clear()
            pg.click("#st-go")
            pg.wait_for_timeout(700)
            check(tag + "enhance runs before generation", POSTS[:2] == ["/api/prompts/enhance", "/api/miniapp/generate"], str(POSTS))
            # ---- styles popover
            pg.locator(".pp2:has(button:has-text('Стили')) > .ibtn").click()
            pg.wait_for_timeout(350)
            sp = pg.evaluate("""(()=>{const p=document.querySelector('.stylep'),g=p.querySelector('.sgrid');
              const clip=[...p.querySelectorAll('.sty')].filter(b=>{const s=b.querySelector('span:not(.pvt)');return s.scrollWidth>s.clientWidth+1||s.getBoundingClientRect().right>b.getBoundingClientRect().right+0.5}).length;
              const cs=getComputedStyle(p);return {w:p.getBoundingClientRect().width,sh:g.scrollHeight,ch:g.clientHeight,clip,bg:cs.backgroundColor,sb:getComputedStyle(g).scrollbarWidth,vw:innerWidth,left:p.getBoundingClientRect().left,right:p.getBoundingClientRect().right}})()""")
            check(tag + "styles popover width", min(440, w - 32) - 6 <= sp["w"] <= min(440, w - 32) + 1, str(sp))
            check(tag + "styles popover in viewport", sp["left"] >= -1 and sp["right"] <= w + 1, str(sp))
            check(tag + "styles names not clipped", sp["clip"] == 0, str(sp))
            check(tag + "styles dense dark bg", sp["bg"] == "rgba(14, 15, 20, 0.96)", sp["bg"])
            check(tag + "styles thin scrollbar", sp["sb"] == "thin", sp["sb"])
            if h >= 1000:
                check(tag + "styles grid fits without scrolling", sp["sh"] <= sp["ch"] + 1, str(sp))
            pg.screenshot(path=os.path.join(os.environ.get("TEMP", "."), f"styles_{w}.png"))
            pg.keyboard.press("Escape")
            pg.mouse.click(5, 5)
            # ---- model picker submenu
            pg.click("#st-model")
            pg.wait_for_selector(".famp .frow")
            bg = pg.evaluate("getComputedStyle(document.querySelector('.famp')).backgroundColor")
            check(tag + "picker dense bg", bg == "rgba(14, 15, 20, 0.96)", bg)
            if not mobile:
                pg.click(".ftabs button:has-text('Текст')")
                fam = pg.locator(".famp .frow.fam").first
                fam.hover()
                pg.wait_for_timeout(250)
                check(tag + "submenu opens on hover", pg.is_visible(".famsub"))
                single = pg.locator(".famp .frow:not(.fam)").last
                single.hover()
                pg.wait_for_timeout(250)
                check(tag + "submenu closes on single model hover", not pg.is_visible(".famsub"))
            pg.keyboard.press("Escape")
            pg.mouse.click(5, 5)
            # ---- library
            pg.goto(base + "/studio#library")
            pg.wait_for_selector(".lfil")
            check(tag + "library filters", pg.locator(".lfil button").all_inner_texts() == ["Все", "Фото", "Видео", "Музыка", "Новые", "Старые"])
            urls.clear()
            pg.click(".lfil button:has-text('Фото')")
            pg.wait_for_timeout(300)
            pg.click(".lfil button:has-text('Старые')")
            pg.wait_for_timeout(300)
            check(tag + "filter + order requests", any("kind=photo" in x for x in urls) and any("order=old" in x for x in urls), str(urls[-3:]))
            check(tag + "filters visible", pg.evaluate("(()=>{const b=document.querySelector('.lfil').getBoundingClientRect();return b.width>0&&b.left>=0&&b.right<=innerWidth+1})()"))
            pg.click(".ltab:has-text('Корзина')")
            check(tag + "filters hidden in trash", not pg.is_visible(".lfil"))
            # ---- chat width
            pg.goto(base + "/studio#chat")
            pg.wait_for_selector(".cwrap", state="attached")
            cw = pg.evaluate("(()=>{const s=getComputedStyle(document.querySelector('.cwrap'));return [s.maxWidth,s.paddingLeft,s.marginLeft]})()")
            if w >= 960:
                check(tag + "chat column 1120/36", cw[0] == "1120px" and cw[1] == "36px", str(cw))
            check(tag + "no page errors (app)", not errors, str(errors))
            ctx.close()
            # ---- landing
            ctx = br.new_context(viewport={"width": w, "height": h}, has_touch=mobile, is_mobile=mobile)
            ctx.add_init_script("try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}")  # the first-visit tour is not under test
            pg = ctx.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base + "/landing")
            pg.wait_for_selector(".hero h1")
            ff = pg.evaluate("getComputedStyle(document.body).fontFamily")
            check(tag + "landing Roboto", ff.startswith("Roboto"), ff)
            cards = pg.evaluate("""(()=>{const vis=[...document.querySelectorAll('.hfc')].filter(e=>e.getBoundingClientRect().width>0).map(e=>{const b=e.getBoundingClientRect();return {l:b.left,r:b.right,t:b.top,b:b.bottom}});
              const blk=[document.querySelector('.hero h1'),document.querySelector('.hero p'),document.querySelector('#pbox')].map(e=>{const b=e.getBoundingClientRect();return {l:b.left,r:b.right,t:b.top,b:b.bottom}});return {vis,blk,vw:innerWidth}})()""")
            if w >= 1280:
                check(tag + "4 hero cards", len(cards["vis"]) == 4, str(cards))
                check(tag + "hero cards clear of text", not any(overlap(c, b) for c in cards["vis"] for b in cards["blk"]), str(cards))
                check(tag + "hero cards inside viewport", all(c["l"] >= 0 and c["r"] <= w for c in cards["vis"]), str(cards))
                pg.screenshot(path=os.path.join(os.environ.get("TEMP", "."), f"hero_{w}.png"))
            else:
                check(tag + "hero cards hidden", len(cards["vis"]) == 0)
            if not mobile:
                pg.locator(".fsw > button").first.click()
                check(tag + "landing font menu", pg.locator(".fsw .fsl:visible button[role=radio]").count() == 7 and pg.locator(".fsw .fsl:visible .dysrow").count() == 1)
                pg.keyboard.press("Escape")
                pg.mouse.click(5, 300)
                pg.locator("#trends").scroll_into_view_if_needed()
                pg.wait_for_timeout(500)
                res = pg.evaluate("""(async()=>{const c=[...document.querySelectorAll('#trends-flow .tc.cmp')].find(e=>e.getBoundingClientRect().width>0&&e.getBoundingClientRect().left>=0&&e.getBoundingClientRect().right<=innerWidth);
                  if(!c)return null;const ba=c.querySelector('.ba'),b=c.getBoundingClientRect(),o={};
                  for(const [k,x] of [['left',b.left-30],['right',b.right+30]]){c.dispatchEvent(new PointerEvent('pointermove',{clientX:x,clientY:b.top+20,pointerType:'mouse',bubbles:true}));o[k]=ba.style.getPropertyValue('--p')}
                  return o})()""")
                if res is None:
                    print("skip slider (no compare card in view at this moment)")
                else:
                    check(tag + "before/after travels 0..100", res == {"left": "0%", "right": "100%"}, str(res))
            check(tag + "no page errors (landing)", not errors, str(errors))
            ctx.close()
        br.close()
    print("FAILED: " + ", ".join(fails) if fails else "all UI polish checks passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
