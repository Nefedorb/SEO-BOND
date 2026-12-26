"""Desktop OAuth for Search Console. No network or keychain access on import."""
from hashlib import sha256
from importlib.util import find_spec
import json
import logging
import os
from pathlib import Path
import sys
from urllib.parse import quote

from seo_core import project_config
from seo_gsc import validate_property

SCOPE = 'https://www.googleapis.com/auth/webmasters.readonly'
TOKEN = 'https://oauth2.googleapis.com/token'
SITES = 'https://www.googleapis.com/webmasters/v3/sites'
SERVICE = 'SEO-BOND/SearchConsole'


def home():
    return Path(os.getenv('LOCALAPPDATA') or Path.home()/'.local/share')/'SEO-BOND'


def status():
    return dict(runtime=sys.platform=='win32' and all(find_spec(x) is not None for x in
                ('google_auth_oauthlib','keyring','tzdata')),client=(home()/'client.json').is_file())


def identity(project):
    config,website,_=project_config(project)
    return sha256(json.dumps([config.get('project'),website]).encode()).hexdigest()


def credentials(project,login=False):
    if not status()['runtime']:
        raise ValueError('gsc_runtime')
    try:
        doc=json.loads((home()/'client.json').read_text(encoding='utf-8-sig'))['installed']
        client,secret=doc['client_id'],doc['client_secret']
        if not client.endswith('.apps.googleusercontent.com') or not isinstance(secret,str) or not secret:
            raise ValueError()
    except Exception:
        raise ValueError('gsc_client') from None
    key=sha256((client+identity(project)).encode()).hexdigest()
    phase='vault'
    previous=logging.root.manager.disable
    try:
        from keyring.backends.Windows import WinVaultKeyring
        from google_auth_oauthlib.flow import InstalledAppFlow
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        store=WinVaultKeyring()
        # Suppress OAuth callback URLs and debug logs even in verbose environments.
        logging.disable(logging.CRITICAL)
        if login:
            phase='consent'
            flow=InstalledAppFlow.from_client_config({'installed':dict(client_id=client,client_secret=secret,
                auth_uri='https://accounts.google.com/o/oauth2/auth',token_uri=TOKEN)},
                scopes=[SCOPE],autogenerate_code_verifier=True)
            creds=flow.run_local_server(host='127.0.0.1',port=0,timeout_seconds=300,
                authorization_prompt_message=None,success_message='SEO-BOND received the response. Return to the app.',
                prompt='select_account consent',access_type='offline',include_granted_scopes='false')
        else:
            refresh=store.get_password(SERVICE,key)
            phase='login'
            if not refresh:
                raise ValueError()
            creds=Credentials(None,refresh_token=refresh,token_uri=TOKEN,client_id=client,client_secret=secret,scopes=[SCOPE])
            creds.refresh(Request())
        phase='scope'
        if not creds.refresh_token or not creds.token or set(creds.granted_scopes or creds.scopes or [])!={SCOPE}:
            raise ValueError()
        if login or creds.refresh_token!=refresh:
            phase='vault'
            store.set_password(SERVICE,key,creds.refresh_token)
        return creds
    except Exception:
        raise ValueError('gsc_'+phase) from None
    finally:
        logging.disable(previous)


class Google:
    def __init__(self, project, login=False):
        self.creds=credentials(project,login)

    def inspect(self,site,url):
        return self._request('POST','https://searchconsole.googleapis.com/v1/urlInspection/index:inspect',
                             dict(siteUrl=site,inspectionUrl=url,languageCode='ru-RU'))

    def call(self,site=None,body=None):
        url=SITES if site is None else SITES+'/'+quote(site,safe='')+'/searchAnalytics/query'
        return self._request('GET' if site is None else 'POST',url,body)

    def _request(self,method,url,body):
        import requests
        try:
            with requests.Session() as session:
                session.trust_env=False
                resp=session.request(method,url,json=body,
                    headers={'Authorization':'Bearer '+self.creds.token},timeout=(8,45),allow_redirects=False)
        except requests.RequestException:
            raise ValueError('gsc_network') from None
        if resp.status_code==403:
            if any(reason in resp.text for reason in ('quotaExceeded','rateLimitExceeded','userRateLimitExceeded','RESOURCE_EXHAUSTED')):
                raise ValueError('gsc_429')
            if 'accessNotConfigured' in resp.text or 'SERVICE_DISABLED' in resp.text:
                raise ValueError('gsc_disabled')
        if resp.status_code!=200:
            raise ValueError('gsc_http_'+str(resp.status_code))
        try:
            data=resp.json()
            if isinstance(data,dict) and 'error' not in data:
                return data
        except ValueError:
            pass
        raise ValueError('gsc_response')


def sites(project,api):
    _,website,allowed=project_config(project)
    entries=api.call().get('siteEntry',[])
    if not isinstance(entries,list):
        raise ValueError('gsc_response')
    result=[]
    for item in entries:
        if not isinstance(item,dict) or item.get('permissionLevel') not in ('siteOwner','siteFullUser','siteRestrictedUser'):
            continue
        prop=item.get('siteUrl')
        try:
            validate_property(prop,website,allowed)
        except ValueError:
            continue
        result.append(dict(site=prop,permission=item['permissionLevel']))
    return result
