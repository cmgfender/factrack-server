"""Disposable Jellyfin instance only. Uses a random test account and an empty media folder."""
import json
import secrets
import time
import urllib.request
from urllib.error import HTTPError, URLError

base = 'http://127.0.0.1:18096'
plugin = '4db70a02-4662-46e1-9602-ed8b31d5e9fd'
auth = 'MediaBrowser Client="Test", Device="Test", DeviceId="factrack-smoke", Version="1.0.0"'


def call(path, body=None):
    req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                 {'Authorization': auth, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            data = response.read()
            return json.loads(data) if data else None
    except HTTPError as exc:
        print(path.split('?')[0], exc.code)
        raise


def poll(fn, seconds=45):
    for _ in range(seconds):
        try:
            result = fn()
            if result:
                return result
        except (URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(1)
    raise AssertionError('Timed out waiting for Jellyfin')


print('Jellyfin', poll(lambda:(call('/System/Info/Public') or {}).get('Version'),90))
password = secrets.token_urlsafe(24)
call('/Startup/User')
call('/Startup/User', {'Name':'tester', 'Password':password})
call('/Startup/Complete', {})
session = call('/Users/AuthenticateByName', {'Username':'tester','Pw':password})
auth += ', Token="' + session['AccessToken'] + '"'
plugins = call('/Plugins')
print('Found',[(p['Name'],p['Status'],p['Version']) for p in plugins if 'Factrack' in p['Name']])
assert any(p['Name']=='Factrack' and p['Status']=='Active' for p in plugins)
settings = '/Plugins/' + plugin + '/Configuration'
assert call(settings)['Source']=='Off'
call(settings,{'Source':'Community','Level':'medium','Server':''})
assert call(settings)['Source']=='Community'
print('PASS install, default off, save')

import subprocess
from pathlib import Path

def binary(path):
    with urllib.request.urlopen(urllib.request.Request(base + path, headers={'Authorization':auth}),timeout=20) as r:
        return r.read()

def config(source, address=''):
    call(settings, {'Source':source,'Level':'medium','Server':address})
    assert call(settings)['Source']==source

def sample(directory, name, seconds, metadata):
    folder = Path('/tmp/jf/media') / directory
    folder.mkdir(parents=True,exist_ok=True)
    (folder / (name+'.nfo')).write_text(metadata)
    (folder / (name+'.en.srt')).write_text('1\n00:00:10,000 --> 00:00:12,000\nWelcome to Gull Rock.\n\n2\n00:01:10,000 --> 00:01:12,000\nNobody stays out here past October.\n\n')
    subprocess.run(['docker','exec','jf','/usr/lib/jellyfin-ffmpeg/ffmpeg','-loglevel','error','-f','lavfi','-i',
                    'color=black:s=160x90:r=1/5','-t',str(seconds),'-c:v','libx264','-preset','ultrafast',
                    '/media/'+directory+'/'+name+'.mkv'],check=True)
    return folder / (name+'.en.srt')

def search(item, language='eng'):
    rows = call('/Items/'+item+'/RemoteSearch/Subtitles/'+language)
    return [r for r in rows if r['ProviderName']=='Factrack']

def info(item):
    return call('/Items/'+item+'?userId='+session['User']['Id'])

def install_check():
    html = binary('/web/Configurationpage?name=Factrack')
    js = binary('/web/Configurationpage?name=Factrack.js')
    assert b'ftSource' in html and b'updatePluginConfiguration' in js
    print('PASS embedded settings page and controller')

install_check()
en = sample('films','Harbour (1994)',8265,'<movie><title>Harbour</title><year>1994</year><id>tt0111161</id><uniqueid type="imdb" default="true">tt0111161</uniqueid></movie>')
original = en.read_bytes()
sample('tv/Beacon/Season 01','Beacon S01E08',1405,'<episodedetails><title>Night</title><season>1</season><episode>8</episode></episodedetails>')
Path('/tmp/jf/media/tv/Beacon/tvshow.nfo').write_text('<tvshow><title>Beacon</title><uniqueid type="imdb" default="true">tt0052520</uniqueid><imdb_id>tt0052520</imdb_id></tvshow>')
for name,kind,path in [('Films','movies','films'),('TV','tvshows','tv')]:
    call('/Library/VirtualFolders?name='+name+'&collectionType='+kind+'&paths=/media/'+path,
         {'LibraryOptions':{'EnableRealtimeMonitor':False,'SaveSubtitlesWithMedia':True,
                            'TypeOptions':[{'Type':t,'MetadataFetchers':[],'ImageFetchers':[]} for t in ('Movie','Series','Season','Episode')]}})
call('/Library/Refresh',{})
def find(kind):
    rows = call('/Items?Recursive=true&IncludeItemTypes='+kind+'&Fields=ProviderIds,Path')['Items']
    return rows[0] if rows else None

film = poll(lambda:find('Movie'))
episode = poll(lambda:find('Episode'))
print('OBS media',film['Id'],film.get('ProviderIds'),find('Series').get('ProviderIds'),episode.get('IndexNumber'),episode.get('ParentIndexNumber'))
movie = film['Id']
assert not search(movie,'fra')
config('Off')
assert not search(movie)
config('Community')
unavailable=[]
for key in (movie,episode['Id']):
    matches = search(key)
    print('OBS matches',key,[r['Name'] for r in matches])
    if not matches:
        unavailable.append(key)
        continue
    assert len(matches)==1
    srt = binary('/Providers/Subtitles/Subtitles/'+matches[0]['Id'])
    assert b' --> ' in srt and 'ⓘ' in srt.decode()
if not unavailable: print('PASS standalone community movie and episode including subtitle preview')

# Run the actual Factrack Server API on the Docker bridge. No real accounts or files.
import sys
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'tests'))
from test_media_sources import Store, Service, appmod, _bundle

with TemporaryDirectory() as temp:
    store = Store(Path(temp))
    store.update_settings(media_roots=['/tmp/jf/media'], setup_complete=True, community_enabled=False,
                          notes_source='server', auto_new_media=False, nightly_scan=False)
    service = Service(store)
    # Exercise the production Jellyfin client against this fresh instance.
    from factrack.jellyfin import MediaServer
    client = MediaServer('jellyfin', base)
    account = client.sign_in('tester', password)
    store.update_settings(jellyfin_url=base,jellyfin_token=account['token'],jellyfin_user_id=account['user_id'])
    jf = MediaServer('jellyfin', base, account['token'],account['user_id'])
    libs = jf.libraries()
    assert {lib['title'] for lib in libs} >= {'Films','TV'}
    store.update_settings(jellyfin_libraries=[lib['key'] for lib in libs],
                          path_mappings={'/media':'/tmp/jf/media'})
    service.scan()
    assert 'jellyfin-'+movie in service.items
    store.save_track('movies/tt0111161',_bundle('tt0111161','Harbour'))
    gateway = subprocess.check_output(['docker','inspect','-f','{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}','jf'],text=True).strip()
    api = uvicorn.Server(uvicorn.Config(appmod.create_app(store,service,background=False),
                                        host=gateway, port=18642,log_level='warning'))
    Thread(target=api.run,daemon=True).start()
    poll(lambda:api.started,10)
    endpoint='http://'+gateway+':18642'
    config('Server',endpoint)
    rows=search(movie)
    print('OBS server matches',[r['Name'] for r in rows])
    assert len(rows)==1
    ident=rows[0]['Id']
    payload=binary('/Providers/Subtitles/Subtitles/'+ident)
    assert b'The lighthouse is real.' in payload
    assert not search(episode['Id']), 'No community fallback permitted'
    print('PASS server lookup against a real Jellyfin library and no fallback on missing track')
    call('/Items/'+movie+'/RemoteSearch/Subtitles/'+ident,{})
    def tracks():
        return [s for s in (info(movie).get('MediaStreams') or []) if s['Type']=='Subtitle']
    def trivia():
        return next((s for s in tracks() if s.get('Language')=='zxx' or 'factrack' in str(s.get('Title')).lower()),None)
    time.sleep(3)
    print('OBS subtitle list',[(s.get('DisplayTitle'),s.get('Language'),s.get('Title')) for s in tracks()])
    stream=poll(trivia,15)
    assert en.read_bytes()==original
    assert any(s.get('Language')=='eng' for s in tracks())
    source=(info(movie).get('MediaSources') or [{'Id':movie}])[0]['Id']
    assert b'The lighthouse is real.' in binary(f"/Videos/{movie}/{source}/Subtitles/{stream['Index']}/Stream.srt")
    print('PASS Jellyfin lists and streams trivia separately, original English subtitle unchanged')
    assert not search(movie), 'Repeated searches should not duplicate Factrack subtitles'
    print('PASS prevents a second copy')
    api.should_exit=True
    poll(lambda: not api.started or not getattr(api, 'servers', []) or not any(s.is_serving() for s in api.servers), 10)
    assert not search(episode['Id']), 'Offline server must not switch to Community'
    print('PASS offline server does not change source')
    subprocess.run(['docker','restart','jf'],check=True)
    poll(lambda:(call('/System/Info/Public') or {}).get('Version'),90)
    assert poll(lambda:call(settings).get('Source'))=='Server'
    assert call(settings)['Server']==endpoint
    assert poll(trivia,15)
    assert en.read_bytes()==original
    print('PASS restart preserved source, address, trivia and dialogue')

assert not unavailable, 'Community search did not return both titles'
