"""Offline check: python tests/qa/mobile_nav.py . /path/to/chromium"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(sys.argv[1])
def check_mini_labels(page, dock):
    for enlarged in (False, True):
        style = page.add_style_tag(content=".gs-dock>button{font-size:14px!important}") if enlarged else None
        for w, h in [(320,568),(320,844),(360,640),(390,844),(568,320),(844,390)]:
            page.set_viewport_size(dict(width=w, height=h))
            page.evaluate("() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())))")
            problems = dock.evaluate("""d=>[...d.children].flatMap(b=>{
              const spans=[...b.querySelectorAll('span')].filter(s=>s.getClientRects().length);
              if(spans.length!==1)return [[b.dataset.slot,spans.length]];
              const range=document.createRange(), r=b.getBoundingClientRect();
              range.selectNodeContents(spans[0]);
              const lines=range.getClientRects(), hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
              return lines.length===1 && lines[0].left>=r.left-1 && lines[0].right<=r.right+1 &&
                lines[0].bottom<=r.bottom+1 && r.width>=44 && r.height>=44 && b.contains(hit) &&
                r.left>=0 && r.right<=innerWidth+1 && b.getAttribute('aria-label') ? [] :
                [[b.dataset.slot,spans[0].textContent,r.width,lines[0]?.width,hit?.tagName]];
            })""")
            assert not problems, (w,h,enlarged,problems)
        if style:
            style.evaluate("e=>e.remove()")
    page.set_viewport_size(dict(width=390,height=844))


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=sys.argv[2], args=['--no-sandbox'])
    for name in ['index', 'landing', 'app']:
        page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
        page.set_default_timeout(3000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        def respond(route):
            path = route.request.url.split('?')[0].removeprefix('https://local.test/')
            file = {'':name+'.html','gs-library.js':'docs/gs-library.js','gs-mobile.js':'docs/gs-mobile.js','gs-studio.js':'docs/gs-studio.js','gs-music.js':'docs/gs-music.js','gs-music.css':'docs/gs-music.css','themes.css':'themes.css','app':'app.html','studio':'app.html'}.get(path)
            if file:
                return route.fulfill(path=root/file)
            if not path.startswith('api/'):
                return route.abort()
            if path.endswith('/media'):
                return route.fulfill(body='<svg xmlns="http://www.w3.org/2000/svg" width="100" height="140"/>',content_type='image/svg+xml')
            data = {'ok': True, 'items': []}
            if path=='api/miniapp/catalog':
                data['items']=[dict(key='banana3',name='Nano Banana 3',kind='image',price=13),
                               dict(key='veo',name='Veo',kind='video',price=90)]
            if path=='api/auth/me':
                data['user']={'name':'Tester','id':42,'paid':5}
            if path=='api/public/site-trends':
                data['items']=[dict(id=i,kind='image',title='Фото '+str(i),prompt='Пример',model='banana3',media_url=f'/api/public/site-trends/{i}/media') for i in range(1,14)]
            route.fulfill(json=data)
        page.route('**/*',respond)
        page.add_init_script("localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1');sessionStorage.setItem('gs_adblock_hint_closed','1')")
        page.goto('https://local.test/'+('studio#profile' if name=='app' else ''))
        dock=page.locator('.gs-dock')
        def tap(key):
            button = dock.locator(f'[data-slot="{key}"]')
            try:
                button.tap()
            except Exception:
                print("NAV HIT TEST", name, key, page.url, button.evaluate("""b=>{
                  const r=b.getBoundingClientRect(), x=r.x+r.width/2,y=r.y+r.height/2;
                  const info=e=>{const s=getComputedStyle(e),q=e.getBoundingClientRect();return {tag:e.tagName,id:e.id,cls:String(e.className),z:s.zIndex,pos:s.position,transform:s.transform,pointer:s.pointerEvents,rect:[q.x,q.y,q.width,q.height]}};
                  return {body:document.body.className,view:document.body.dataset.activeView,viewport:[innerWidth,innerHeight],button:info(b),dock:info(b.parentElement),stack:document.elementsFromPoint(x,y).slice(0,12).map(info)};
                }"""), flush=True)
                raise
        def active(slot):
            dock.locator(f'[data-slot="{slot}"][aria-current="page"]').wait_for()
        if name=='app':
            for w in (320,390,899,900,390):
                page.set_viewport_size({'width':w,'height':844})
                dock.wait_for(state='hidden')
            for dest in ('trends','library','studio','models'):
                page.locator('#side-toggle').tap()
                page.locator(f'#side a[data-k="{dest}"]').tap()
                page.wait_for_url('**/studio#'+dest)
                page.locator(f'#side a[data-k="{dest}"].active').wait_for(state='attached')
                assert not page.locator('body').evaluate("b=>b.classList.contains('drawer')")
            # Regression coverage for the studio background picker moved into
            # the header in PR #150. Direct hashes mimic normal mode navigation.
            page.evaluate("localStorage.setItem('gs.st.gen','1'); localStorage.setItem('gs.st.bg','trends'); location.hash='images'")
            header = page.locator('#studio-mode-header')
            page.set_viewport_size({'width':1280,'height':844})
            header.wait_for(state='visible')
            assert header.locator('.ubgseg').count() == 1
            for w in (320,390,899,900,1280):
                page.set_viewport_size({'width':w,'height':844})
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
                if w<=640:   # the background switch is hidden on phones (Ideas is forced)
                    assert header.evaluate('h=>getComputedStyle(h).display')=='none'
                    continue
                assert header.evaluate("""h=>{
                    const r=h.getBoundingClientRect(), l=document.querySelector('.top .logo').getBoundingClientRect(),
                          a=document.querySelector('.top .acct').getBoundingClientRect();
                    return r.width>0 && r.left>=l.right-1 && (!a.width || r.right<=a.left+1);
                }""")
            page.set_viewport_size({'width':1280,'height':844})
            header.get_by_role('button',name='Чистый фон').click()
            header.get_by_role('button',name='Чистый фон',pressed=True).wait_for()
            header.get_by_role('button',name='Идеи').click()
            header.get_by_role('button',name='Идеи',pressed=True).wait_for()
            # Let the real feed renderer toggle visibility. A late empty history
            # response used to erase the manually injected child between assertions.
            history = '**/api/miniapp/history?limit=20*'
            def review_history(route):
                route.fulfill(json={'ok': True, 'items': [{'id': 42, 'status': 'needs_review'}]})
            page.route(history, review_history)
            page.evaluate("() => loadFeed()")
            feed = page.locator('#st-feed')
            feed.locator('.cvrev').wait_for(state='attached')
            assert not feed.evaluate('f=>f.hidden')
            header.wait_for(state='hidden')
            page.unroute(history, review_history)
            page.evaluate("() => loadFeed()")
            feed.locator('.cvrev').wait_for(state='detached')
            assert feed.evaluate('f=>f.hidden')
            header.wait_for(state='visible')
            page.evaluate("location.hash='chat'")
            header.wait_for(state='hidden')
            assert header.locator('.ubgseg').count()==0
            page.evaluate("location.hash='video'")
            header.wait_for(state='visible')
            assert header.locator('.ubgseg').count()==1
            page.set_viewport_size({'width':390,'height':844})
            page.evaluate("location.hash='models'")
            header.wait_for(state='hidden')
            page.locator('.gbody input[type=search]').wait_for()
            page.locator('.gbody input[type=search]').fill('Banana')
            assert page.locator('.fcard').count()==1
            assert 'Nano Banana' in page.locator('.fcard').inner_text()
            for w in (320,390,899):
                page.set_viewport_size({'width':w,'height':844})
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            print(name, errors)
            assert not errors
            page.locator('#pchip').tap()
            page.locator('#ppop .pm-card').tap()
            page.wait_for_url('**/studio#profile')
            page.close()
            continue
        if name=='landing':
            for w in (320,390,899,900,390):
                page.set_viewport_size({'width':w,'height':844})
                dock.wait_for(state='hidden')
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            page.locator('#pchip').tap()
            page.locator('#ppop .pm-card').tap()
            page.wait_for_url('**/studio#profile')
            assert not errors
            page.close()
            continue
        active('home')
        for w in (320,390,899,900,390):
            page.set_viewport_size({'width':w,'height':844})
            if w==900:
                dock.wait_for(state='hidden')
            else:
                dock.wait_for()
                assert dock.locator('button').count()==5
                library = dock.get_by_role('button', name='Библиотека', exact=True)
                assert library.locator('svg use').get_attribute('href')=='#i-bookshelf'
                assert library.evaluate("b=>b.querySelector('svg').getBBox().width>0")
                assert dock.locator('[data-slot=studio]').evaluate('b=>Math.abs(b.getBoundingClientRect().left+b.offsetWidth/2-innerWidth/2)<1')
                assert dock.evaluate('d=>[...d.children].every(b=>b.offsetHeight>=44&&b.offsetWidth>=44&&b.scrollWidth<=b.offsetWidth+1)')
        if name=='index':
            check_mini_labels(page, dock)
            tap('trends')
            active('trends')
            gallery=page.locator('#view-trends')
            gallery.locator('.tiles .card').last.wait_for()
            assert gallery.locator('.tiles .card').count()==13
            gallery.locator('select').select_option(index=1)
            gallery.locator('.card').first.tap()
            gallery.locator('dialog .close').tap()
            gallery.get_by_text('Нейросети →').tap()
            assert page.locator('#view-models').is_visible()
            for slot in ('studio','history','profile','home'):
                tap(slot)
                active(slot)
                assert page.locator('#view-'+slot).is_visible()
                if slot=='studio':
                    check_mini_labels(page, dock)
                if slot=='history':
                    assert page.locator('#view-history h1').inner_text()=='Библиотека'
            tap('trends')
            page.set_viewport_size({'width':960,'height':800})
            page.locator('.bottom [data-view=models]').wait_for()
            assert page.locator('#view-home').is_visible()
        if name=='index':
            page.route('**/api/public/site-trends?placement=trend',lambda route:route.fulfill(status=503),times=1)
            page.set_viewport_size({'width':390,'height':844})
            page.reload()
            tap('trends')
            gallery.get_by_text('Повторить загрузку').tap()
            gallery.locator('.tiles .card').last.wait_for()
            assert gallery.locator('.tiles .card').count()==13
        print(name, errors)
        assert not errors
        page.close()
