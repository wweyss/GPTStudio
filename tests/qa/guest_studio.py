"""Offline Playwright check: a guest may browse /studio; sign-in is asked only for generation and personal sections.
Run: python tests/qa/guest_studio.py <repo root> <path to Chromium>"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(sys.argv[1])
FILES = {'studio': 'app.html', 'app': 'app.html', 'gs-library.js': 'docs/gs-library.js', 'gs-mobile.js': 'docs/gs-mobile.js',
         'gs-studio.js': 'docs/gs-studio.js', 'gs-music.js': 'docs/gs-music.js', 'gs-music.css': 'docs/gs-music.css', 'themes.css': 'themes.css'}
catalog = [('banana3', 'Nano Banana 3', 'image'), ('gpt_image', 'GPT Image 2', 'image'), ('wan', 'HappyWan', 'video'), ('primary', 'DeepSeek', 'text')]
items = [dict(key=k, name=n, kind=t, price=i + 3, seconds=5 if t == 'video' else 0) for i, (k, n, t) in enumerate(catalog)]
URL = 'https://local.test/studio?utm_source=yandex&utm_medium=cpc&utm_campaign=karty'


def run(browser, label, **ctx):
    page = browser.new_page(**ctx)
    page.set_default_timeout(4000)
    errors, navs = [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('framenavigated', lambda f: navs.append(f.url) if f == page.main_frame else None)

    def respond(route):
        path = route.request.url.split('?')[0].removeprefix('https://local.test/')
        if path in FILES:
            return route.fulfill(path=root / FILES[path])
        if route.request.method == 'POST':
            return route.fulfill(json={'ok': True})
        if not path.startswith('api/'):
            return route.abort()
        data = {'ok': True, 'items': []}
        if path == 'api/auth/methods':
            data['methods'] = {'email': True, 'telegram': False, 'yandex': True, 'google': True}
        if path == 'api/miniapp/catalog':
            data.update(items=items, c=[[x['key'], x['price'], 0] for x in items])
        route.fulfill(json=data)   # api/auth/me carries no user: the visitor is a guest
    page.route('**/*', respond)
    page.add_init_script("localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1');"
                         "sessionStorage.setItem('gs_adblock_hint_closed','1');localStorage.setItem('gs_theme','burgundy')")
    loc = page.locator

    page.goto(URL + '#marketplace')
    page.wait_for_selector('main', state='attached')
    page.wait_for_timeout(1500)
    assert not loc('dialog#auth[open]').count(), label + ': the sign-in dialog must not block a guest on landing in the studio'
    assert 'gated' not in (page.evaluate('document.body.className') or ''), label + ': body must not be gated'
    assert page.evaluate('location.pathname') == '/studio' and 'utm_source=yandex' in page.url, label + ': stayed on /studio with the UTM'
    assert page.evaluate('location.hash') == '#marketplace', label + ': the section anchor is kept'
    assert not any(u.rstrip('/').endswith('local.test') for u in navs), label + ': no redirect to the landing'

    page.goto(URL + '#images')   # the generate button of a guest asks to sign in instead of sending
    page.wait_for_timeout(1500)
    for hashname in ('library', 'profile', 'topup'):
        page.evaluate("h=>{location.hash=h}", hashname)
        page.wait_for_selector('dialog#auth[open]')
        assert page.evaluate('location.hash') == '#studio', label + ': ' + hashname + ' must send a guest back to the studio'
        page.evaluate("document.getElementById('auth').close()")
        assert 'gated' not in page.evaluate('document.body.className'), label + ': closing the dialog leaves the studio'
        assert page.evaluate('location.pathname') == '/studio', label + ': closing the dialog does not leave for the landing'
    page.screenshot(path=str(root / ('guest_studio_%s.png' % label)))
    assert not errors, label + ': page errors: ' + '; '.join(errors)
    print('ok', label)


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=sys.argv[2], args=['--no-sandbox'])
    run(browser, 'desktop', viewport={'width': 1366, 'height': 800})
    run(browser, 'mobile', viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
    browser.close()
