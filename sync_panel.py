"""Send only validated ONS JSON to a restricted data endpoint, never deploy code."""
import argparse, json, os, time, urllib.parse, urllib.request, urllib.error, ssl
from pathlib import Path
import certifi
import collector


def make_manifest(state):
    m=collector.validate_state(state);root=state/'current'
    index=collector.read(root/'history/index.json');details=collector.read(root/'details.json')
    files=[{'name':p.relative_to(root).as_posix(),'sha256':collector.sha(p),'bytes':p.stat().st_size} for p in sorted(root.rglob('*')) if p.is_file()]
    if max(f['bytes'] for f in files)>256000 or sum(f['bytes'] for f in files)>5000000:raise ValueError('Pacote ultrapassa limite do endpoint')
    coverage = [[p['id'],p['region'],p['planningCode'],p['ceg'],
                 sum(1<<i for i,d in enumerate(index['retention']['dates']) if d in p['dates'])]
                for p in index['profiles']]
    return {'coverage':coverage,'id':m['currentRevision'],'collectedAtUtc':m['createdAtUtc'],'sourceSha':index['source']['sha256'],'dates':index['retention']['dates'],
            'historyEnd':index['maxObservation'],'observed':details['historical']['instant'],'programmingDate':index['programming']['date'],
            'upstream':[{k:s[k] for k in ('url','sha256')} for s in index['source']['upstream']],'files':files}


class Endpoint:
    def __init__(self,url,key,local_test=False):
        u=urllib.parse.urlsplit(url)
        if u.username or u.password or u.query or u.fragment or u.path!='/internal/thermal-sync':raise ValueError('Endpoint inválido')
        if u.scheme!='https' and not(local_test and u.scheme=='http' and u.hostname in ('127.0.0.1','localhost')):raise ValueError('HTTPS obrigatório')
        if len(key)<32:raise ValueError('Chave de sincronização ausente/inválida')
        self.url=url;self.key=key
    def call(self,action,body=None,**params):
        url=self.url+'?'+urllib.parse.urlencode({'action':action,**params})
        for attempt in range(3):
            req=urllib.request.Request(url,data=body,method='GET' if action=='status' else 'POST',headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json','User-Agent':'ONS-Public-Collector/1.0 (+https://github.com/jrodrigues010/ons-coletor-publico)'})
            try:
                with urllib.request.urlopen(req,timeout=45,context=ssl.create_default_context(cafile=certifi.where())) as response:
                    raw=response.read(64001)
                    if len(raw)>64000:raise ValueError('Resposta excessiva')
                    return json.loads(raw)
            except urllib.error.HTTPError as exc:
                if exc.code<500 or attempt==2:raise RuntimeError(f'Sincronização recusada: HTTP {exc.code}') from None
            except (TimeoutError,urllib.error.URLError):
                if attempt==2:raise RuntimeError('Falha de rede; confirmar status antes de repetir') from None
            time.sleep(2**attempt)


def sync(state,client):
    manifest=make_manifest(state);status=client.call('status');manifest['expectedCurrent']=status['current']
    result=client.call('begin',collector.prep.encode(manifest))
    if result.get('unchanged'):return {'state':'unchanged','revision':manifest['id'],'filesSent':0}
    for file in manifest['files']:
        client.call('file',(state/'current'/file['name']).read_bytes(),version=manifest['id'],name=file['name'])
    try:client.call('commit',b'{}',version=manifest['id'])
    except RuntimeError:
        # A lost commit response must not cause rollback or duplicate rotation.
        if client.call('status')['current']!=manifest['id']:raise
    final=client.call('status')
    if final['current']!=manifest['id']:raise ValueError('Publicação não confirmada')
    return {'state':'synchronized','revision':manifest['id'],'filesSent':len(manifest['files']),'recovery':final['previous']}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('state',type=Path);parser.add_argument('--local-test',action='store_true');args=parser.parse_args()
    client=Endpoint(os.environ['THERMAL_SYNC_URL'],os.environ['THERMAL_SYNC_KEY'],args.local_test)
    print(json.dumps(sync(args.state,client)))
