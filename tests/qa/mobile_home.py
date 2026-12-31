"""Offline smoke test: python tests/qa/mobile_home.py . /path/to/chromium (Playwright)."""
from playwright.sync_api import sync_playwright
from pathlib import Path
import sys
root=Path(sys.argv[1])
with sync_playwright() as pw:
 b=pw.chromium.launch(executable_path=sys.argv[2],args=['--no-sandbox'])
 for file in ['index.html','landing.html']:
  t=b.new_page(viewport=dict(width=390,height=844),has_touch=True,is_mobile=True)
  errors=[]
  t.on('pageerror',lambda e: errors.append(str(e)[:140]))
  def route(r):
   u=r.request.url
   if u.startswith('https://local.test/?ideas=') or u=='https://local.test/':return r.fulfill(path=root/file,content_type='text/html')
   if '/gs-library.js' in u:return r.fulfill(path=root/'docs/gs-library.js',content_type='application/javascript')
   if '/gs-mobile.js' in u:return r.fulfill(path=root/'docs/gs-mobile.js',content_type='application/javascript')
   if '/gs-studio.js' in u:return r.fulfill(path=root/'docs/gs-studio.js',content_type='application/javascript')
   if '/themes.css' in u:return r.fulfill(path=root/'themes.css',content_type='text/css')
   if '/studio' in u:return r.fulfill(body='<!doctype html><title>studio</title>',content_type='text/html')
   if '/media' in u:return r.fulfill(body='<svg xmlns="http://www.w3.org/2000/svg" width="160" height="200"><rect width="100%" height="100%" fill="#872343"/></svg>',content_type='image/svg+xml')
   items=[dict(id=i,kind='image',mode='image',title=['Зимний Old Money','Под дождём','В объективе папарацци','Ты в мире GTA VI','Снежная история','Карточка MOTION'][i-1],prompt='Пример '*180,model='banana3',label='Nano Banana 3',media_url='/api/public/site-trends/'+str(i)+'/media') for i in range(1,7)]
   if '/api/miniapp/catalog' in u:return r.fulfill(json={'ok':True,'c':[['flux',5,0],['banana_pro',22,0],['primary',1,0],['edit_speed',7,0]]})
   if '/api/' in u:return r.fulfill(json={'ok':True,'items':items} if 'site-trends?placement=trend' in u else {'ok':False})
   r.abort()
  t.route('**/*',route)
  t.set_default_timeout(2200)
  t.add_init_script("sessionStorage.setItem('gs_adblock_hint_closed','1');localStorage.setItem('gs_cookie_ok','1');localStorage.setItem('gs_theme','burgundy')")
  t.goto('https://local.test/')
  h=t.locator('gs-mobile')
  print(file,errors,h.count())
  for width in [320,390,430,899,900,1280,390]:
   t.set_viewport_size(dict(width=width,height=844))
   assert h.is_visible()==(width<900)
   assert t.locator('.gs-replaced').is_visible()==(width>=900)
   if width<900:assert h.locator('.root').evaluate('n=>n.scrollWidth<=n.clientWidth+1')
  h.locator('.flow').click()
  assert not h.locator('.belt').evaluate('e=>e.getAnimations().length')
  h.locator('.ribbon').hover()
  t.mouse.wheel(0,120)
  t.wait_for_function("document.querySelector('gs-mobile').shadowRoot.querySelector('.ribbon').scrollLeft>40")
  h.locator('select').select_option(index=0)
  h.locator('.card').first.click()
  if file=='index.html':
   assert h.locator('dialog textarea').input_value()=='Пример '*180
   assert h.locator('dialog .go').is_hidden()
   h.locator('.close').click()
  else:
   assert t.evaluate('document.body.innerText.includes("Зимний Old Money")')
   t.keyboard.press('Escape')
   t.reload()
  for k,field in [('image','prompt'),('video','prompt'),('text','text-prompt'),('edit','edit-prompt')]:
   h.locator('[data-k='+k+']').click()
   h.locator('textarea').fill('Проверка')
   h.locator('.go').click()
   if file=='index.html':
    assert t.locator('#'+field).input_value()=='Проверка'
    assert t.locator('#view-studio').is_visible()
    t.locator('.bottom [data-view=home]').click()
   else:
    t.wait_for_url('**/studio?from=hero*')  # guests go straight to the studio (no sign-in wall)
    assert t.evaluate("JSON.parse(sessionStorage.getItem('gs.hero'))")=={'mode':k,'prompt':'Проверка'}
    t.go_back()
  if file=='index.html':
   t.evaluate("setTool('image');document.getElementById('prompt').value='Проверка';setTool('video');document.getElementById('prompt').value='Видео отдельно'")
   h.locator('[data-k=image]').click()
   h.locator('.box textarea').fill('Проверка')
   with t.expect_file_chooser() as picker:
    h.locator('.upload').click()
   picker.value.set_files(dict(name='test.png',mimeType='image/png',buffer=t.screenshot()))
   assert t.locator('#studio-gen').is_visible()
   assert t.locator('#studio-edit').is_hidden()
   assert t.locator('#ref-prev img').count()==1
   assert t.locator('#gen-select').input_value()=='banana_pro'
   assert t.locator('#prompt').input_value()=='Проверка'
   assert t.evaluate("ideas.video.prompt") == "Видео отдельно"
   assert t.locator('#edit-previews img').count()==0
   t.locator('.bottom [data-view=home]').click()
   h.locator('[data-k=edit]').click()
   with t.expect_file_chooser() as picker:
    h.locator('.upload').click()
   picker.value.set_files(dict(name='edit.png',mimeType='image/png',buffer=t.screenshot()))
   assert t.locator('#studio-edit').is_visible()
   assert t.locator('#edit-previews img').count()==1
   assert t.locator('#edit-prompt').input_value()=='Проверка'
   assert t.locator('[data-preset=custom]').get_attribute('aria-pressed')=='true'
   panels=set()
   for theme in ['emerald','sapphire','burgundy']:
    t.evaluate("""k=>{showView('profile');document.querySelector('.swatches [data-theme='+k+']').click()}""",theme)
    panels.add(t.locator('.profilecard').evaluate('n=>getComputedStyle(n).backgroundColor'))
    assert t.evaluate("""()=>['.mini-theme','#view-models .tabs','#view-studio .box'].every(s=>{
      const el=document.querySelector(s)
      return el && getComputedStyle(el).backgroundColor===getComputedStyle(document.querySelector('.profilecard')).backgroundColor
    })""")
   assert len(panels)==3
   for width in [320,393,768,900,1280]:
    t.set_viewport_size(dict(width=width,height=844))
    t.goto('https://local.test/?ideas='+str(width)+'#ideas')
    t.locator('#view-trends .tiles .card').first.wait_for(state='visible')
    assert t.locator('#view-trends .tiles .card').count()==6
  assert not errors,errors
  t.close()
