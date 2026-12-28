"""Offline layout check of the Mini App chat attachment tray (PR #156): no horizontal overflow, controls inside the viewport,
every theme. Run: python tests/qa/mobile_miniapp_attachments.py <repo root> <browser path or 'msedge'>. Real iOS/Android Telegram WebViews are NOT covered."""
import re
import sys
import tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(sys.argv[1])
html = (root / 'index.html').read_text(encoding='utf-8')
THEMES = ['default'] + re.findall(r"\['([a-z]+)','[^']+','#[0-9A-Fa-f]{6}'\]", html[html.index('const themes='):][:900])[1:]
SIZES = [(320, 640), (375, 667), (390, 844), (430, 932), (768, 1024), (1024, 768)]
PNG = bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5f645400000000049454e44ae426082')
work = Path(tempfile.mkdtemp())
(work / 'p.png').write_bytes(PNG)
(work / 'a-very-long-document-name-that-must-not-break-the-layout-of-the-composer-at-320px.docx').write_bytes(b'PK')
(work / 'n.txt').write_text('x')
(work / 'x.pdf').write_bytes(b'%PDF')
bad = []
assert len(set(THEMES)) == 12
catalog = [["primary", 1, 0], ["flux", 5, 0]]
profile = dict(v=2, id=7, name="QA", paid_credits=100, bonus_credits=0, balance=100, c=catalog)


def route(r):
    url = r.request.url
    if url == "https://local.test/miniapp":
        return r.fulfill(content_type="text/html; charset=utf-8", body=html)
    if url == "https://local.test/api/miniapp/catalog":
        return r.fulfill(json=dict(ok=True, c=catalog))
    if url == "https://local.test/api/miniapp/profile":
        return r.fulfill(json=dict(ok=True, profile=profile))
    if url.startswith("https://local.test/themes.css"):
        return r.fulfill(path=root / "themes.css", content_type="text/css")
    return r.abort()


def check_nav(page):
    problems = page.locator('.bottom button').evaluate_all("""buttons=>buttons.flatMap(b=>{
        const r=b.getBoundingClientRect(), range=document.createRange();
        range.selectNodeContents(b.lastChild);
        const lines=range.getClientRects(), hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
        return lines.length===1 && lines[0].left>=r.left-1 && lines[0].right<=r.right+1 &&
            r.width>=44 && r.height>=44 && b.contains(hit) ? [] : [[b.textContent,r.x,r.width,lines.length,lines[0]?.left,lines[0]?.right,hit?.tagName]];
    })""")
    assert not problems, (page.viewport_size, problems)

with sync_playwright() as pw:
    kw = {'channel': sys.argv[2]} if sys.argv[2] in ('msedge', 'chrome') else {'executable_path': sys.argv[2]}
    browser = pw.chromium.launch(args=['--no-sandbox'], **kw)
    for w, h in SIZES:
        for theme in sorted(set(THEMES)):
            page = browser.new_page(viewport={'width': w, 'height': h}, is_mobile=w < 700, has_touch=w < 700)
            page.route('**/*', route)
            page.set_default_timeout(4000)
            page.add_init_script("localStorage.setItem('gs_cookie_ok','1');window.Telegram={WebApp:{initData:'test',initDataUnsafe:{user:{id:7}},ready(){},expand(){},isVersionAtLeast(){return false}}}")
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.add_init_script(f"localStorage.setItem('gs_theme','{theme}')")
            page.goto('https://local.test/miniapp')
            page.evaluate("document.querySelectorAll('.gs-boot').forEach(e=>e.remove())")
            page.wait_for_function("document.getElementById('big-balance').textContent.includes('100')")
            assert page.evaluate("document.documentElement.dataset.theme") == theme
            assert page.evaluate("catalogConfirmed && !!textCurrent()"), "Missing confirmed chat catalog"
            if w == 320 and theme == 'default':
                for width, height in [(320,568),(320,844),(360,640),(390,844),(568,320),(844,390)]:
                    page.set_viewport_size(dict(width=width, height=height))
                    check_nav(page)
                page.set_viewport_size(dict(width=w, height=h))
            page.locator('.bottom [data-view=studio]').click()
            page.locator('#studio-tabs [data-tool=chat]').click()
            for selector in ('#view-studio', '#studio-chat', '#text-prompt'):
                page.locator(selector).wait_for(state="visible")
            if w == 320 and theme == 'default':
                for width, height in [(320,568),(320,844),(360,640),(390,844),(568,320),(844,390)]:
                    page.set_viewport_size(dict(width=width, height=height))
                    check_nav(page)
                page.set_viewport_size(dict(width=w, height=h))
            page.set_input_files('#att-file', [str(p) for p in sorted(work.iterdir())])
            page.locator('#att-prev').wait_for(state="visible")
            page.locator('#att-prev .arm').nth(3).wait_for(state="visible")
            page.locator('#att-prev').scroll_into_view_if_needed()
            m = page.evaluate("""()=>{const de=document.documentElement,r=document.getElementById('att-prev').getBoundingClientRect();
              return {over:de.scrollWidth-innerWidth,right:r.right,items:document.querySelectorAll('#att-prev .att').length,
                      small:[...document.querySelectorAll('#att-prev .arm')].filter(b=>Math.min(b.getBoundingClientRect().width,b.getBoundingClientRect().height)<36).length}}""")
            if m['over'] > 0 or m['right'] > w + 1 or m['items'] != 4 or m['small'] or errors:
                bad.append((w, theme, m, errors[:1]))
            page.close()
print('checked', len(SIZES) * len(set(THEMES)), 'combinations;', 'FAILURES:' if bad else 'all fine', *bad[:8])
sys.exit(1 if bad else 0)
