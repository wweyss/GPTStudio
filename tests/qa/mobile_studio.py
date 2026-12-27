"""Offline Playwright tests. Run with repository root and path to Chromium."""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(sys.argv[1])
catalog = [('banana3', 'Nano Banana 3', 'image'), ('gpt_image','GPT Image 2','image'),
           ('wan','HappyWan','video'), ('veo','Veo','video'), ('primary','DeepSeek','text')]
items = [dict(key=k, name=n, kind=t, price=i+3, seconds=5 if t=='video' else 0)
         for i,(k,n,t) in enumerate(catalog)]
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=sys.argv[2], args=['--no-sandbox'])
    for mini in (True,False):
        page = browser.new_page(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
        page.set_default_timeout(2300)
        errors,posts,helper=[],[],[]
        page.on('pageerror',lambda e: errors.append(str(e)))
        def respond(route):
            path = route.request.url.split('?')[0].removeprefix('https://local.test/')
            file = {'miniapp':'index.html','app':'app.html','studio':'app.html','gs-library.js':'docs/gs-library.js','gs-mobile.js':'docs/gs-mobile.js','gs-studio.js':'docs/gs-studio.js','gs-music.js':'docs/gs-music.js','gs-music.css':'docs/gs-music.css','themes.css':'themes.css'}.get(path)
            if file:
                return route.fulfill(path=root/file)
            if path=='api/miniapp/generate' and mini:
                data=route.request.post_data_buffer
                helper.append(data)
                return route.fulfill(json={'ok': True, 'prompt': 'Новый портрет у моря', 'credits': 10})
            if route.request.method=='POST':
                if path=='api/miniapp/profile' and helper:return route.fulfill(json={'ok':False})
                if path=='api/web/theme-event':return route.fulfill(json={'ok':True})
                posts.append(path)
                return route.abort()
            if not path.startswith('api/'):
                return route.abort()
            data={'ok':True,'items':[]}
            if path=='api/auth/me':
                data['user']={'name':'Tester','id':42,'paid':500}
            if path=='api/miniapp/catalog':
                data.update(items=items,c=[[x['key'],x['price'],0] for x in items])
            route.fulfill(json=data)
        page.route('**/*',respond)
        page.add_init_script("localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1');sessionStorage.setItem('gs_adblock_hint_closed','1');localStorage.setItem('gs_theme','burgundy')")
        page.goto('https://local.test/'+('miniapp' if mini else 'studio#images'))
        loc=page.locator
        def tap(s):
            loc(s).first.tap()
        if mini:
            tap('.gs-dock [data-slot=studio]')
        opts='.gs-options:visible' if mini else '.lib-settings-btn:visible'
        loc(opts).wait_for()
        assert loc('.gs-options:visible').count()==(1 if mini else 0)
        ta=loc('#prompt' if mini else '.ubody textarea')
        ta.fill('Портрет на берегу моря')
        ta.blur()
        tap(opts)
        if mini:
            chip = loc('[data-chip="Кинематографичный свет"]')
            for active in (True, False, True):
                chip.tap()
                assert chip.get_attribute('aria-pressed') == str(active).lower()
                assert ta.input_value().count('Кинематографичный свет') == int(active)
            tap('.gs-done')
            assert 'Кинематографичный свет' in loc(opts).inner_text()
            tap(opts)
            assert chip.get_attribute('aria-pressed')=='true'
            chip.tap()
            tap('[data-count="2"]')
            tap('.gs-done')
        else:
            tap('.upills .pcount .ibtn')
            tap('.upills .pcount [data-v="2"]')
            tap(opts)
            assert not loc('.upills').first.is_visible()
        assert '2' in (loc(opts).inner_text() if mini else loc('.upills .pcount .ibtn').text_content())
        tap('#gen-select-pick .mpbtn' if mini else '#st-model')
        loc('.gs-sheet[open]').wait_for()
        tap('.gs-sheet .mpo:nth-child(2)' if mini else '.gs-sheet .frow:has-text("GPT Image 2")')
        loc('.gs-sheet').wait_for(state='detached')
        assert 'GPT Image 2' in loc('#gen-select-pick .mpbtn' if mini else '#st-model').inner_text()
        assert '2' in (loc(opts).inner_text() if mini else loc('.upills .pcount .ibtn').text_content())
        assert ta.input_value()=='Портрет на берегу моря'
        if mini:
            page.evaluate("window.Telegram={WebApp:{initData:'test-only'}}")
            tap('#assist-go')
            loc('#assist-result').wait_for()
            assert ta.input_value()=='Портрет на берегу моря'
            assert loc('#assist-output').input_value()=='Новый портрет у моря'
            assert len(helper)==1 and b'enhance_prompt' in helper[0] and b'inline' in helper[0] and b'images[]' not in helper[0]
            tap('#assist-apply')
            assert ta.input_value()=='Новый портрет у моря'
            assert len(helper)==1
            tap('#studio-tabs [data-tool=video]')
        else:
            page.evaluate("location.hash='video'")
            page.wait_for_url('**/studio#video')
        tap(opts)
        if mini:
            tap('[data-dur="20"]')
            page.keyboard.press('Escape')
            loc('.gs-sheet').wait_for(state='detached')
            tap(opts)
        else:
            assert loc('.upills').first.is_visible()
            tap(opts)
            assert not loc('.upills').first.is_visible()
        page.set_viewport_size({'width':1100,'height':800})
        loc('.gs-sheet').wait_for(state='detached')
        assert not loc(opts).count()
        assert loc('#dur-row' if mini else '.ucomposer .pp2 .ibtn').first.is_visible()
        assert not errors,errors
        assert not posts,posts
        print('ok',mini)
        page.close()
