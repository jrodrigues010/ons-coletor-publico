import copy, io, json, shutil, tarfile, tempfile, unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
import collector as c
import release_state as r


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        (self.root/'config').mkdir()
        self.profile={'region':'SE','planningCode':1,'ceg':'UTE.TESTE.001'}
        c.write(self.root/'config/coverage.json',{'profiles':[self.profile]})
        self.patch=patch.object(c,'ROOT',self.root);self.patch.start()
    def tearDown(self):self.patch.stop();self.tmp.cleanup()
    def snapshot(self,path,version='a',value=12):
        dates=[f'2026-01-{i:02}' for i in range(1,8)];digest=version*64;pid='b'*24
        profile=self.profile|{'id':pid,'file':digest[:16]+'/'+pid+'.json'}
        data=profile|{'days':{d:[{'hour':h,'programmed':10,'verified':value,'requested':11} for h in range(24)] for d in dates}}
        index={'profiles':[profile],'retention':{'dates':dates,'days':7},'coverage':{'rows':168},'source':{'sha256':digest,'upstream':[{'url':'https://example.org/public.csv','sha256':digest}]},'maxObservation':dates[-1]+' 23:00:00',
            'programming':{'date':'2026-01-08','series':{r:[10 if r in ('SE','SIN') else 0]*48 for r in c.REGIONS}}}
        row=self.profile|{'cvu':0,'cvuWeek':'2026-01-01/2026-01-09 · revisão 1','physicalAvailabilityMw':20,'progMw':10,'verifiedMw':value,'requestedMw':11}
        details={'meta':{},'quality':{},'sources':{'historical':{'url':'https://example.org/public.csv','sha256':digest},'availability':{'sha256':digest,'observationRaw':index['maxObservation']},'cvu':{'sha256':digest,'referenceDate':dates[-1],'weekStart':'2026-01-01','weekEnd':'2026-01-09'}},
                 'historical':{'instant':index['maxObservation'],'rows':[row],'totalsByRegion':{'ALL':{'progMw':10,'verifiedMw':value,'requestedMw':11},'SE':{'progMw':10,'verifiedMw':value,'requestedMw':11}}}}
        c.write(path/'history/index.json',index);c.write(path/'history'/profile['file'],data);c.write(path/'details.json',details)
        return c.validate_snapshot(path)
    def build(self,name,state=None,version='a',value=12):
        with patch.object(c,'collect_snapshot',side_effect=lambda out,*a,**k:self.snapshot(out,version,value)):
            c.build(self.root/name,state,date(2026,1,8))
        return self.root/name
    def test_initial_recovery_explicit(self):
        state=self.build('one');m=c.validate_state(state)
        self.assertTrue(m['initialRecoveryBaseline']);self.assertEqual(m['currentRevision'],m['previousRevision'])
    def test_new_revision_rotates_one_recovery(self):
        one=self.build('one');two=self.build('two',one,'c',15);three=self.build('three',two,'d',18)
        self.assertEqual(c.semantic_revision(three/'previous'),c.semantic_revision(two/'current'))
        self.assertEqual({p.name for p in three.iterdir()},{'current','previous','manifest.json'})
    def test_identical_preserves_recovery(self):
        one=self.build('one');two=self.build('two',one,'c',15);three=self.build('three',two,'c',15)
        self.assertEqual(c.semantic_revision(one/'current'),c.semantic_revision(three/'previous'))
    def test_failed_collection_preserves_prior(self):
        one=self.build('one');before=(one/'manifest.json').read_bytes()
        with patch.object(c,'collect_snapshot',side_effect=ValueError('ONS unavailable')):
            with self.assertRaises(ValueError):c.build(self.root/'bad',one)
        self.assertFalse((self.root/'bad').exists());self.assertEqual(before,(one/'manifest.json').read_bytes())
    def test_cannot_overwrite(self):
        one=self.build('one')
        with self.assertRaises(ValueError):c.build(one)
    def test_archive_roundtrip_recovery(self):
        one=self.build('one');two=self.build('two',one,'c',15);archive=self.root/'state.tar.gz'
        c.package(two,archive);c.load_archive(archive,self.root/'restored')
        self.assertEqual(c.semantic_revision(one/'current'),c.semantic_revision(self.root/'restored/previous'))
    def test_reject_archive_traversal(self):
        archive=self.root/'bad.tar.gz'
        with tarfile.open(archive,'w:gz') as t:
            info=tarfile.TarInfo('../escape');info.size=1;t.addfile(info,io.BytesIO(b'x'))
        with self.assertRaises(ValueError):c.load_archive(archive,self.root/'bad')
        self.assertFalse((self.root/'escape').exists())
    def test_reject_archive_symlink(self):
        archive=self.root/'bad.tar.gz'
        with tarfile.open(archive,'w:gz') as t:
            info=tarfile.TarInfo('manifest.json');info.type=tarfile.SYMTYPE;info.linkname='/etc/passwd';t.addfile(info)
        with self.assertRaises(ValueError):c.load_archive(archive,self.root/'bad')
    def test_reject_tampered_hash(self):
        one=self.build('one');(one/'current/details.json').write_text('{}')
        with self.assertRaises(ValueError):c.validate_state(one)
    def test_reject_extra_file(self):
        self.snapshot(self.root/'snap');(self.root/'snap/password.txt').write_text('fictional')
        with self.assertRaises(ValueError):c.validate_snapshot(self.root/'snap')
    def test_reject_wrong_cvu_week(self):
        path=self.root/'snap';self.snapshot(path);d=c.read(path/'details.json');d['historical']['rows'][0]['cvuWeek']='2025-01-01/2025-01-07 · revisão 1';c.write(path/'details.json',d)
        with self.assertRaises(ValueError):c.validate_snapshot(path)
    def test_reject_wrong_availability_hour(self):
        path=self.root/'snap';self.snapshot(path);d=c.read(path/'details.json');d['sources']['availability']['observationRaw']='2026-01-07 22:00:00';c.write(path/'details.json',d)
        with self.assertRaises(ValueError):c.validate_snapshot(path)
    def test_reject_ons_revision_mismatch(self):
        path=self.root/'snap';self.snapshot(path);d=c.read(path/'details.json');d['sources']['historical']['sha256']='e'*64;c.write(path/'details.json',d)
        with self.assertRaises(ValueError):c.validate_snapshot(path)
    def test_reject_new_population(self):
        with self.assertRaises(ValueError):c.check_population([self.profile|{'planningCode':999}])
    def test_reject_missing_hour(self):
        path=self.root/'snap';self.snapshot(path);f=next((path/'history').glob('*/*.json'));d=c.read(f);d['days']['2026-01-01'].pop();c.write(f,d)
        with self.assertRaises(ValueError):c.validate_snapshot(path)
    def test_reject_sin_sum(self):
        path=self.root/'snap';self.snapshot(path);d=c.read(path/'history/index.json');d['programming']['series']['SIN'][0]=99;c.write(path/'history/index.json',d)
        with self.assertRaises(ValueError):c.validate_snapshot(path)
    def test_missing_supplements_remain_null(self):
        path=self.root/'snap';self.snapshot(path);d=c.read(path/'details.json');d['historical']['rows'][0].update(cvu=None,cvuWeek=None,physicalAvailabilityMw=None);c.write(path/'details.json',d)
        summary=c.validate_snapshot(path);self.assertEqual(summary['cvuMatched'],0);self.assertEqual(summary['availabilityMatched'],0)
    def test_regression_blocked(self):
        one=self.build('one')
        def older(out,*a,**k):
            summary=self.snapshot(out,'c',15)
            index=c.read(out/'history/index.json');index['maxObservation']='2025-12-31 23:00:00';c.write(out/'history/index.json',index)
            return summary
        with patch.object(c,'collect_snapshot',side_effect=older):
            with self.assertRaises(ValueError):c.build(self.root/'regression',one)
        self.assertFalse((self.root/'regression').exists())
    def test_state_symlink_blocked(self):
        path=self.root/'snap';self.snapshot(path);f=path/'details.json';outside=self.root/'outside.json';f.rename(outside);f.symlink_to(outside)
        with self.assertRaises(ValueError):c.validate_snapshot(path)
    def test_same_release_cleans_orphan(self):
        one=self.build('one');archive=self.root/'state.tar.gz';c.package(one,archive);client=FakeGitHub();r.publish(client,archive)
        orphan=self.root/'orphan';orphan.write_bytes(b'x');client.upload(orphan)
        r.publish(client,archive);self.assertEqual(len(client.release()['assets']),1)
    def test_select_seven_complete_days_excludes_today(self):
        rows=[]
        for n in range(1,11):
            for hour in range(24):rows.append({'nom_usina':'Ficticia','ceg':'UTE.TESTE','id_subsistema':'SE','cod_usinaplanejamento':'1','din_instante':f'2026-01-{n:02} {hour:02}:00:00','val_proggeracao':'10','val_verifgeracao':'12'})
        rows=[r for r in rows if r['din_instante']!='2026-01-09 23:00:00']
        selected,days=c.history.select_window(rows,date(2026,1,10))
        self.assertEqual(days,[f'2026-01-{n:02}' for n in range(2,9)]);self.assertEqual(len(selected),168)
    def test_duplicate_source_blocked(self):
        row={'nom_usina':'Ficticia','ceg':'UTE.TESTE','id_subsistema':'SE','cod_usinaplanejamento':'1','din_instante':'2026-01-01 00:00:00','val_proggeracao':'10','val_verifgeracao':'12'}
        with self.assertRaises(ValueError):c.history.select_window([row,row],date(2026,1,10))
    def test_release_publish_download_verify_then_promote(self):
        state=self.build('one');archive=self.root/'s.tar.gz';c.package(state,archive);client=FakeGitHub()
        self.assertEqual(r.publish(client,archive),'published-public-data-only')
        r.restore(client,self.root/'remote');self.assertEqual(len(client.release()['assets']),1)
        self.assertEqual(r.publish(client,archive),'unchanged')
    def test_release_failed_upload_keeps_old_pointer(self):
        one=self.build('one');two=self.build('two',one,'c',15);client=FakeGitHub();a=self.root/'a.tar.gz';b=self.root/'b.tar.gz';c.package(one,a);c.package(two,b);r.publish(client,a)
        prior=client.release()['body'];client.corrupt=True
        with self.assertRaises(ValueError):r.publish(client,b)
        self.assertEqual(client.release()['body'],prior)
    def test_stale_candidate_cannot_replace_newer_release(self):
        one=self.build('one');two=self.build('two',one,'c',15);stale=self.build('stale',one,'d',18)
        client=FakeGitHub()
        for name,state in [('a',one),('b',two)]:
            archive=self.root/(name+'.tar.gz');c.package(state,archive);r.publish(client,archive)
        prior=client.release()['body'];archive=self.root/'stale.tar.gz';c.package(stale,archive)
        with self.assertRaises(ValueError):r.publish(client,archive)
        self.assertEqual(client.release()['body'],prior)
    def test_release_missing_state_not_silently_bootstrapped(self):
        with self.assertRaises(ValueError):r.restore(FakeGitHub(),self.root/'restored')
        self.assertFalse(r.restore(FakeGitHub(),self.root/'restored',True))
    def test_release_rotation_keeps_only_one_bundle(self):
        one=self.build('one');two=self.build('two',one,'c',15);client=FakeGitHub();a=self.root/'a.tar.gz';b=self.root/'b.tar.gz';c.package(one,a);c.package(two,b);r.publish(client,a);r.publish(client,b)
        self.assertEqual(len(client.release()['assets']),1);r.restore(client,self.root/'remote')
        self.assertEqual(c.semantic_revision(one/'current'),c.semantic_revision(self.root/'remote/previous'))


class FakeGitHub:
    def __init__(self):self.data=None;self.raw={};self.corrupt=False;self.nextid=1
    def release(self):return copy.deepcopy(self.data)
    def create(self):self.data={'id':1,'body':'','assets':[]};return self.release()
    def upload(self,path):
        item={'id':self.nextid,'name':path.name};self.nextid+=1;self.raw[item['id']]=path.read_bytes();self.data['assets'].append(item)
    def download(self,asset,path):path.write_bytes(b'bad' if self.corrupt else self.raw[asset['id']])
    def point(self,release,pointer):self.data['body']=json.dumps(pointer)
    def delete(self,asset):self.data['assets']=[a for a in self.data['assets'] if a['id']!=asset['id']];del self.raw[asset['id']]

if __name__=='__main__':unittest.main()
