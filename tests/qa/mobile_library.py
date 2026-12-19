"""Offline Playwright tests. Pass repository root and path to Chromium."""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(sys.argv[1])
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=sys.argv[2], args=['--no-sandbox'])
    page = browser.new_page(viewport={'width':390,'height':844}, is_mobile=True, has_touch=True)
    page.set_default_timeout(3000)
    errors, unexpected, queries = [], [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    def respond(route):
        path = route.request.url.split('?')[0].removeprefix('https://local.test/')
        if path in ('gs-library.js','gs-mobile.js','gs-studio.js'):
            return route.fulfill(path=root/'docs'/path)
        if path in ('index.html','themes.css'):
            return route.fulfill(path=root/path)
        data = {'ok':True,'items':[]}
        if path=='api/miniapp/profile':
            data['profile']=dict(name='Александр', id=42, paid_credits=450, bonus_credits=80,
                                 pk=[['p1',150,100],['p2',350,200]],
                                 c=[['banana3',13,0],['gpt_image',22,0],['primary',3,0],['veo',90,2]])
        elif path=='api/miniapp/queue':
            assert route.request.method=='POST'
            assert route.request.post_data_json=={'initData':'fixture'}
            data['items']=[dict(id='q1',model_name='Nano Banana 3',status='running',refunded=False),
                           dict(id='q2',model_name='Veo',status='failed',refunded=True)]
        elif path.startswith('api/miniapp/history'):
            req = route.request.post_data_json
            assert req['initData']=='fixture'
            if path.endswith('/file'):
                return route.fulfill(content_type='audio/mpeg',body=b'ID3')
            queries.append(req)
            data['items']=[dict(id='abc',model='banana3',model_name='Nano Banana 3',prompt='Ночной Владивосток с высоты птичьего полёта, огни на воде и лёгкий туман.',
                                status='succeeded',created_at='2026-12-16T17:00:00Z',files=[]),
                           dict(id='xyz',model='song',model_name='Музыка',prompt='Новогодний джаз с саксофоном',
                                status='succeeded',created_at='2026-12-15T12:15:00Z',files=[dict(index=0,mime='audio/mpeg')])]
            if not req['cursor']:
                data['next']='page2'
        elif route.request.method=='POST':
            unexpected.append(path)
        elif not path.startswith('api/'):
            return route.abort()
        route.fulfill(json=data)
    page.route('**/*',respond)
    page.add_init_script("""window.Telegram={WebApp:{initData:'fixture',platform:'ios',ready(){},expand(){},sendData(){throw Error('unexpected payment')}}}""")
    page.goto('https://local.test/index.html')
    def tap(selector):
        page.locator(selector).first.tap()
    def check(view):
        page.locator('#view-'+view).wait_for()
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),view
    for width in (390,320,430,899):
        page.set_viewport_size({'width':width,'height':844})
        page.locator('.gs-queue-badge').wait_for()
        assert page.locator('.gs-queue-badge').inner_text()=='1'
        tap('.gs-queue-button')
        queue=page.locator('#gs-shared-queue')
        queue.wait_for()
        assert queue.get_by_text('Генерируем…').is_visible()
        assert queue.get_by_text('Ошибка · монеты возвращены').is_visible()
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        queue.get_by_role('button',name='Закрыть').tap()
        queue.wait_for(state='hidden')
        tap('[data-slot=profile]')
        check('profile')
        assert '450' in page.inner_text('#paid-balance')
        tap('#view-profile .gs-row button')
        tap('#view-profile [data-view=topup]')
        tap('[data-package=p2]')
        check('topup')
        assert '350' in page.inner_text('#package-selection')
        tap('#view-topup [data-view=profile]')
        tap('#view-profile .gs-row button:last-child')
        check('models')
        tap('[data-filter=ready]')
        assert page.locator('#model-list .model').count()==3
        tap('[data-slot=history]')
        check('history')
        page.locator('.gs-work').first.wait_for()
        assert not page.locator('#view-history .gs-caption[hidden]').is_visible()
        page.get_by_text('Открыть аудио').first.tap()
        page.locator('audio').wait_for()
        page.get_by_text('Показать ещё').tap()
        page.locator('.gs-work').nth(3).wait_for()
        assert queries[-1]['cursor']=='page2'
        page.locator('#view-history select').select_option('photo')
        page.locator('.gs-work').first.wait_for()
        assert not page.locator('#view-history .gs-caption[hidden]').is_visible()
        assert queries[-1]['kind']=='photo'
        page.get_by_text('Черновики',exact=True).first.tap()
        assert not page.locator('.gs-work').count()
        page.get_by_text('Работы',exact=True).first.tap()
        page.locator('.gs-work').get_by_text('В студию',exact=True).first.tap()
        assert page.input_value('#prompt').startswith('Ночной Владивосток')
        check('studio')
    # Theme must survive a desktop/mobile round trip without resetting.
    tap('[data-slot=profile]')
    page.locator('.mini-theme summary').click()
    page.locator('.mini-theme button').nth(2).click()
    theme = page.locator('html').get_attribute('data-theme')
    assert theme == 'emerald', theme
    for width in (899, 900, 1024, 390):
        page.set_viewport_size({'width':width,'height':844})
        assert page.locator('html').get_attribute('data-theme') == theme
        assert page.evaluate("localStorage.getItem('gs_theme')") == theme
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'), width
    page.set_viewport_size({'width':950,'height':844})
    page.locator('[data-filter=ready]').wait_for(state='detached')
    assert not page.locator('[data-filter=ready]').count()
    print(errors,unexpected)
    assert not errors and not unexpected
