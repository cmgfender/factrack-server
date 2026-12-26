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
        except URLError:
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
