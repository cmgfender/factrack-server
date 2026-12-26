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


print('Jellyfin', poll(lambda:call('/System/Info/Public'))['Version'])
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
from urllib.parse import quote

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

try:
    install_check()
except HTTPError as exc:
    print('OBS page check',exc.code)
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
for key in (movie,episode['Id']):
    matches = search(key)
    print('OBS matches',key,[r['Name'] for r in matches])
    assert len(matches)==1
    srt = binary('/Providers/Subtitles/Subtitles/'+matches[0]['Id'])
    assert b' --> ' in srt and 'ⓘ' in srt.decode()
print('PASS standalone community movie and episode including subtitle preview')
