"""Read-only browser observations using the server's synthetic media fixtures."""
from pathlib import Path
import tempfile
import threading
from urllib.parse import urlsplit

import httpx
import uvicorn
from playwright.sync_api import expect, sync_playwright

from run_e2e import BASE, PORT, World, Store, Service, create_app, wait_until
from factrack.plex import PlexItem

out = Path('/tmp/factrack-ui')
out.mkdir(exist_ok=True)


def capture(page, name):
    page.screenshot(path=out / (name + '.jpg'), quality=84, animations='disabled')


def observe(page, label):
    print('OBS', label, page.evaluate("""() => {
      const get = s=>document.querySelector(s)?.getBoundingClientRect()
      const rows = [...document.querySelectorAll('.top nav a')].map(b=>b.getBoundingClientRect().top)
      return {w:innerWidth,overflow:document.documentElement.scrollWidth-innerWidth,
        height: document.documentElement.scrollHeight, header: get('.top').height, navRows:new Set(rows).size,
        firstTitle:get('#groups .t a')?.top, firstAction:get('#groups [data-run]')?.top,
        firstActionHeight:get('#groups [data-run]')?.height, focus:document.activeElement.tagName}
    }"""))


def walk(browser, store, service, engine):
    p = browser.new_page(viewport={'width': 390, 'height': 844}, color_scheme='light')
    p.set_default_timeout(4500)
    p.on('pageerror', lambda e: print('ERROR', str(e)))
    p.route('**/*', lambda r: r.continue_() if r.request.url.startswith(BASE + '/') else r.abort())
    print('OBS browser', engine, browser.version)
    if engine == 'chromium':
        p.goto(BASE + '/setup')
        expect(p.locator('.step.on')).to_be_visible()
        observe(p, 'setup')
        capture(p, 'setup')
    store.update_settings(setup_complete=True, plex_name='Home', plex_url='http://plex.invalid', plex_token='fixture')
    items = []
    titles = [('Harbour Lights', 'Movies', 'ready'), ('Between the Stars', 'Movies', 'new'),
              ('Distant Lights', 'Movies', 'no-subs'), ('Into the Woods', 'Movies', 'missing'),
              ('Pilot', 'TV', 'new'), ('Night Shift', 'TV 4K', 'new')]
    for i, (title, lib, status) in enumerate(titles):
        show = 'The Crossing' if lib != 'Movies' else None
        key = str(i+101)
        it = PlexItem(key, title, 2025, 'episode' if show else 'movie', ['/unused/'+key+'.mkv'],
                      imdb='tt90000'+key if not show else None, show_title=show, show_imdb='tt9000009' if show else None,
                      season=1 if show else None, episode=i-3 if show else None, extra={'library': lib})
        service.items[key] = it
        items.append(dict(rating_key=key, label=it.label, title=title, track_key=it.track_key, year=it.year,
                          kind=it.kind, state={'status':status, 'notes':16 if status=='ready' else 0},
                          extra=it.extra, app='Plex', source='plex', season=it.season,episode=it.episode,show_title=show))
    hit = {'source':0,'notes':42}
    catalog = {'sources':[{'name':'Cinema Club','state':'current'}, {'name':'Film Society','state':'current'}],
               'matches':{it['track_key']:[hit] for it in items[:3]}}
    catalog['matches'][items[1]['track_key']].append({'source':1,'notes':27})
    p.route('**/api/ui/community-matches', lambda r:r.fulfill(json=catalog))
    p.route('**/api/ui/items?*', lambda r:r.fulfill(json={'items':items, 'queue':0, 'media_errors':[]}))
    p.goto(BASE + '/')
    expect(p.locator('#counts strong').first).to_have_text('6')
    expect(p.locator('#groups .community-line').first).to_be_visible()
    for width in (320,360,390,768,1280):
        p.set_viewport_size({'width':width, 'height':844})
        observe(p,'library')
        if engine=='chromium' and width in (360,390,1280):
            if width==1280:
                p.emulate_media(color_scheme='dark')
            capture(p,'library-'+str(width))
    p.locator('#q').fill('Night Shift')
    expect(p.locator('#groups .t a')).to_have_count(1)
    print('OBS search banner',p.locator('#watchnext').is_visible(),p.locator('#groups .t a').inner_text())
    if engine=='chromium':
        capture(p,'search')
    p.locator('#clear-filters').click()
    p.locator('.showtoggle').first.click()
    print('OBS episodes in first group', p.locator('.show').first.inner_text().splitlines())
    if engine=='chromium':
        p.evaluate('window.scrollTo(0,document.body.scrollHeight)')
        capture(p,'duplicate')
    p.locator('[data-tab="TV"]').focus()
    p.keyboard.press('Enter')
    expect(p.locator('.showtoggle')).to_have_count(1)
    print('OBS active tab',p.locator('.libtab.on').inner_text(), 'aria-selected',p.locator('.libtab.on').get_attribute('aria-selected'), 'focus',p.evaluate('document.activeElement.tagName'))
    with p.expect_response('**/api/ui/run-missing?preview*') as resp:
        p.locator('[data-show-run]').click()
    print('OBS bulk', urlsplit(resp.value.url).query,resp.value.json().get('titles'))
    expect(p.locator('#costwarn')).to_be_visible()
    if engine=='chromium':
        capture(p,'scope')
    p.locator('#costwarn [value=cancel]').click()
    p.locator('#clear-filters').click()
    p.locator('[data-f="community"]').click()
    print('OBS focus before refresh',p.evaluate('document.activeElement.tagName'))
    p.evaluate('load(true)')
    print('OBS focus after refresh',p.evaluate('document.activeElement.tagName'))
    p.locator('#clear-filters').click()
    p.set_viewport_size({'width':390,'height':844})
    p.emulate_media(color_scheme='light')
    p.locator('#filter-toggle').click()
    p.locator('#community').select_option('1')
    p.locator('#filter-toggle').click()
    p.route('**/api/ui/items/*/run*',lambda r:r.fulfill(json={'status':'queued'}))
    with p.expect_request('**/api/ui/items/*/run*') as req:
        p.locator('[data-community]').first.click()
    print('OBS selected second source',urlsplit(req.value.url).query)
    p.goto(BASE+'/watch')
    observe(p,'watch')
    if engine=='chromium':
        capture(p,'watch')
    p.route('**/api/ui/now-playing',lambda r:r.fulfill(json={'sessions':[]}))
    p.goto(BASE+'/now')
    expect(p.locator('.np-empty')).to_be_visible()
    observe(p,'now')
    if engine=='chromium':
        capture(p,'idle')
    p.goto(BASE+'/settings#advanced')
    expect(p.locator('#settings-status')).to_contain_text('Changes save')
    p.wait_for_timeout(300)
    print('OBS community deep link',p.locator('#advanced').get_attribute('open'),p.locator('#setting-community-repo').is_visible())
    if engine=='chromium':
        capture(p,'community')
    for width in (320,360,390,768,1280):
        p.set_viewport_size({'width':width,'height':844})
        p.evaluate('scrollTo(0,0)')
        observe(p,'settings')
        if width==390 and engine=='chromium':
            capture(p,'settings')
        p.locator('#jump [href="#facts"]').click()
        print('OBS facts jump clearance',width,p.evaluate("""() => document.querySelector('#facts h2').getBoundingClientRect().top-document.querySelector('.top').getBoundingClientRect().bottom"""))
    p.set_viewport_size({'width':390,'height':844})
    p.route('**/api/ui/items?*',lambda r:r.fulfill(status=503,json={'detail':'Still scanning'}))
    p.goto(BASE+'/')
    expect(p.locator('#mediaerr')).to_be_visible()
    print('OBS failure',p.locator('#summary').inner_text(),p.locator('#mediaerr').inner_text(),p.locator('#groups').inner_text()[:75])
    if engine=='chromium':
        capture(p,'error')
    p.close()


with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
    store = Store(Path(tmp))
    world = World()
    service = Service(store, plex_transport=httpx.MockTransport(world.plex),
                      http_transport=httpx.MockTransport(world.web), llm_factory=lambda: None)
    server = uvicorn.Server(uvicorn.Config(create_app(store, service, background=False),
                                            host='127.0.0.1',port=PORT,log_level='warning'))
    threading.Thread(target=server.run,daemon=True).start()
    wait_until(lambda:server.started,'server did not start')
    for engine in ('chromium','webkit'):
        browser = getattr(pw,engine).launch()
        walk(browser,store,service,engine)
        browser.close()
    server.should_exit = True
