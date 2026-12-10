"""Bounded public data release; never deploys a website or uses Cloudflare secrets."""
import argparse, hashlib, json, os, re, subprocess, tempfile
from pathlib import Path
import collector
TAG='ons-data-state'


class GitHub:
    def __init__(self, repository):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository):raise ValueError('Repositório inválido')
        self.repository=repository
    def api(self,path,method='GET',data=None,allow_missing=False):
        command=['gh','api','repos/'+self.repository+'/'+path,'--method',method]
        if data is not None:command+=['--input','-']
        result=subprocess.run(command,input=json.dumps(data) if data is not None else None,capture_output=True,text=True)
        if result.returncode:
            try:missing=str(json.loads(result.stdout).get('status'))=='404'
            except (ValueError,AttributeError):missing=False
            if allow_missing and missing:return None
            raise RuntimeError('Operação GitHub falhou; estado anterior preservado quando possível')
        return json.loads(result.stdout) if result.stdout.strip() else None
    def release(self):return self.api('releases/tags/'+TAG,allow_missing=True)
    def create(self):
        return self.api('releases','POST',{'tag_name':TAG,'target_commitish':os.environ['GITHUB_SHA'],
            'name':'ONS data — current and recovery','body':'','draft':False,'prerelease':True})
    def upload(self,path):
        result=subprocess.run(['gh','release','upload',TAG,str(path),'--repo',self.repository],capture_output=True)
        if result.returncode:raise RuntimeError('Upload falhou; não promover candidato')
    def download(self,asset,path):
        # API asset ID, not an untrusted arbitrary download URL.
        with path.open('wb') as stream:
            result=subprocess.run(['gh','api','repos/'+self.repository+'/releases/assets/'+str(asset['id']),
                '-H','Accept: application/octet-stream'],stdout=stream,stderr=subprocess.PIPE)
        if result.returncode or path.stat().st_size>collector.MAX_ARCHIVE:raise RuntimeError('Download inválido')
    def point(self,release,pointer):self.api('releases/'+str(release['id']),'PATCH',{'body':json.dumps(pointer,separators=(',',':'))})
    def delete(self,asset):self.api('releases/assets/'+str(asset['id']),'DELETE')


def pointer(release):
    value=json.loads(release['body'])
    if set(value)!={'schemaVersion','asset','sha256','revision'} or value['schemaVersion']!=1 or not re.fullmatch('state-[a-f0-9]{64}\.tar\.gz',value['asset']) or not re.fullmatch('[a-f0-9]{64}',value['sha256']):
        raise ValueError('Ponteiro inválido; não reinicializar automaticamente')
    return value


def restore(client,destination,bootstrap=False):
    release=client.release()
    if release is None:
        if bootstrap:return False
        raise ValueError('Base anterior ausente; bootstrap exige habilitação explícita')
    p=pointer(release)
    assets=[a for a in release['assets'] if a['name']==p['asset']]
    if len(assets)!=1:raise ValueError('Base anterior ausente ou ambígua')
    with tempfile.TemporaryDirectory() as tmp:
        archive=Path(tmp)/'state.tar.gz';client.download(assets[0],archive)
        if collector.sha(archive)!=p['sha256']:raise ValueError('Integridade remota divergente')
        collector.load_archive(archive,destination)
        if collector.read(destination/'manifest.json')['currentRevision']!=p['revision']:raise ValueError('Revisão remota divergente')
    return True


def publish(client,archive):
    # No replacement of the pointer until a full remote download validates.
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp);collector.load_archive(archive,tmp/'local')
        revision=collector.read(tmp/'local/manifest.json')['currentRevision'];digest=collector.sha(archive)
        release=client.release() or client.create()
        if release['body']:
            prior=pointer(release)
            if prior['revision']==revision:
                restore(client,tmp/'existing')
                for asset in release['assets']:
                    if asset['name'] != prior['asset']: client.delete(asset)
                return 'unchanged'
            if prior['revision'] != collector.read(tmp/'local/manifest.json')['previousRevision']:
                raise ValueError('Estado remoto mudou; refazer coleta antes de promover')
        name=f'state-{digest}.tar.gz';named=tmp/name;named.write_bytes(archive.read_bytes())
        # Remove only orphan assets, never the currently referenced state, before retry.
        keep=pointer(release)['asset'] if release['body'] else None
        for asset in release['assets']:
            if asset['name']!=keep:client.delete(asset)
        client.upload(named)
        release=client.release();assets=[a for a in release['assets'] if a['name']==name]
        if len(assets)!=1:raise ValueError('Upload não confirmado')
        remote=tmp/'remote.tar.gz';client.download(assets[0],remote)
        if collector.sha(remote)!=digest:raise ValueError('Upload corrompido; ponteiro preservado')
        collector.load_archive(remote,tmp/'verified')
        p={'schemaVersion':1,'asset':name,'sha256':digest,'revision':revision}
        client.point(release,p)
        confirmed=client.release()
        if pointer(confirmed)!=p:raise ValueError('Promoção não confirmada; preservar arquivos')
        for asset in confirmed['assets']:
            if asset['name']!=name:client.delete(asset)
        return 'published-public-data-only'


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('command',choices=['restore','publish']);parser.add_argument('path',type=Path)
    args=parser.parse_args();client=GitHub(os.environ['GITHUB_REPOSITORY'])
    if args.command=='restore':restore(client,args.path,os.environ.get('ALLOW_BOOTSTRAP')=='true')
    else:
        if os.environ.get('ALLOW_PUBLIC_DATA_RELEASE')!='true':raise ValueError('Publicação desativada')
        print(publish(client,args.path))
