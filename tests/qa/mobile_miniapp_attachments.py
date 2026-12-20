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
with sync_playwright() as pw:
    kw = {'channel': sys.argv[2]} if sys.argv[2] in ('msedge', 'chrome') else {'executable_path': sys.argv[2]}
    browser = pw.chromium.launch(args=['--no-sandbox'], **kw)
    for w, h in SIZES:
        for theme in sorted(set(THEMES)):
            page = browser.new_page(viewport={'width': w, 'height': h}, is_mobile=w < 700, has_touch=w < 700)
            page.route('**/*', lambda r: r.fulfill(path=root / 'index.html') if r.request.url.endswith('/miniapp') else r.abort())
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.add_init_script(f"localStorage.setItem('gs_theme','{theme}')")
            page.goto('https://local.test/miniapp')
            page.evaluate("document.querySelectorAll('.gs-boot').forEach(e=>e.remove());openModel('gpt4o')")
            page.set_input_files('#att-file', [str(p) for p in sorted(work.iterdir())])
            page.evaluate("document.getElementById('text-prompt').scrollIntoView()")
            m = page.evaluate("""()=>{const de=document.documentElement,r=document.getElementById('att-prev').getBoundingClientRect();
              return {over:de.scrollWidth-innerWidth,right:r.right,items:document.querySelectorAll('#att-prev .att').length,
                      small:[...document.querySelectorAll('#att-prev .arm')].filter(b=>b.getBoundingClientRect().width<36).length}}""")
            if m['over'] > 0 or m['right'] > w + 1 or m['items'] != 4 or m['small'] or errors:
                bad.append((w, theme, m, errors[:1]))
            page.close()
print('checked', len(SIZES) * len(set(THEMES)), 'combinations;', 'FAILURES:' if bad else 'all fine', *bad[:8])
sys.exit(1 if bad else 0)
