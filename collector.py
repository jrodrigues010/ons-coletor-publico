"""Public ONS collector: data only, no panel code or Cloudflare credentials."""
import argparse, csv, hashlib, importlib.util, json, math, os, re, shutil, tarfile, tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.error import HTTPError
import pandas as pd
import thermal_coverage as coverage
ROOT = Path(__file__).resolve().parent
MAX_STATE = 20_000_000
MAX_ARCHIVE = 10_000_000
REGIONS = ('SIN', 'N', 'NE', 'SE', 'S')


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT/'scripts'/f'{name}.py')
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result)
    return result


history = module('refresh-thermal-history')
apuration = module('refresh-thermal-apuration')
prep = history.prep


def read(path):
    return json.loads(path.read_text())


def write(path, data):
    prep.atomic_write(path, prep.encode(data))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(row):
    value = row.get('planningCode')
    return (row['region'], None if value is None or str(value).strip() == '' else float(value), row['ceg'])


def population_for(config, day):
    """Reviewed population in the source, keyed by first observed complete date."""
    active = [identity(p) for p in config['profiles']]
    for change in config.get('profileAdditions', []):
        start = date.fromisoformat(change['from']).isoformat()
        if start <= day:
            active.append(identity(change['profile']))
    if not active or len(active) != len(set(active)):
        raise ValueError('População de referência inválida')
    return set(active)


def check_population(profiles, expected=None):
    if expected is None:
        expected = {identity(p) for p in read(ROOT/'config/coverage.json')['profiles']}
    actual = [identity(p) for p in profiles]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ValueError('População mudou: revisão de cobertura obrigatória')


def allowed_paths(snapshot):
    index = read(snapshot/'history/index.json')
    return {'details.json', 'history/index.json'} | {'history/'+p['file'] for p in index['profiles']}


def validate_snapshot(snapshot):
    if any(p.is_symlink() for p in snapshot.rglob('*')): raise ValueError('Links não permitidos no estado')
    index = read(snapshot/'history/index.json'); details = read(snapshot/'details.json')
    dates = index['retention']['dates']
    if len(dates) != 7 or sorted(set(dates)) != dates or index['retention']['days'] != 7:
        raise ValueError('Retenção deve ter sete dias completos')
    for day in dates: date.fromisoformat(day)
    digest = index['source']['sha256']
    if not re.fullmatch('[a-f0-9]{64}', digest): raise ValueError('Revisão inválida')
    config = read(ROOT/'config/coverage.json')
    daily = {day: population_for(config, day) for day in dates}
    if 'dailyProfiles' in index:
        groups = index['dailyProfiles']
        if set(groups) != set(dates): raise ValueError('Datas da cobertura divergentes')
        profiles = {p['id']:identity(p) for p in index['profiles']}
        daily = {}
        for day, ids in groups.items():
            if len(set(ids)) != len(ids) or not set(ids) <= profiles.keys(): raise ValueError('Perfis inconsistentes')
            keys = {profiles[i] for i in ids}
            if not keys or any(not coverage.trusted(k) for k in keys): raise ValueError('Identidade inválida')
            daily[day] = keys
        if details['historical']['instant'][:10] < dates[-1]: raise ValueError('Apuração anterior à cobertura')
    check_population(index['profiles'], set().union(*daily.values()))
    check_population(details['historical']['rows'], daily[dates[-1]] if 'dailyProfiles' in index else population_for(config, details['historical']['instant'][:10]))
    if set(details) != {'meta','historical','sources','quality'}:
        raise ValueError('Campos fora do contrato público')
    total = 0
    by_id = {}
    for profile in index['profiles']:
        pid = profile['id']
        if not re.fullmatch('[a-f0-9]{24}', pid) or profile['file'] != f'{digest[:16]}/{pid}.json':
            raise ValueError('Caminho de perfil inválido')
        data = read(snapshot/'history'/profile['file'])
        active_dates = [day for day in dates if identity(profile) in daily[day]]
        if (data['id'] != pid or set(data['days']) != set(active_dates)
                or ('dates' in profile and profile['dates'] != active_dates)):
            raise ValueError('Perfil incompleto ou fora da vigência de cobertura')
        for points in data['days'].values():
            if len(points) != 24 or {p['hour'] for p in points} != set(range(24)):
                raise ValueError('Dia incompleto')
            for point in points:
                for key in ('programmed','verified','requested'):
                    value = point[key]
                    if value is None and key == 'requested': continue
                    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
                        raise ValueError('Valor não finito ou ausente')
            total += len(points)
        by_id[identity(profile)] = data
    if total != index['coverage']['rows']: raise ValueError('Contagem divergente')
    program = index['programming']
    if set(program['series']) != set(REGIONS): raise ValueError('Regiões programadas incompletas')
    for values in program['series'].values():
        if len(values) != 48 or any(not isinstance(v,(int,float)) or not math.isfinite(v) for v in values):
            raise ValueError('Programação deve ter 48 patamares finitos')
    for n in range(48):
        if not math.isclose(program['series']['SIN'][n], sum(program['series'][r][n] for r in REGIONS[1:]), abs_tol=1e-6):
            raise ValueError('SIN programado não fecha')
    instant = details['historical']['instant']; day = instant[:10]; hour = int(instant[11:13])
    if details['sources']['availability']['observationRaw'] != instant or details['sources']['cvu']['referenceDate'] != day:
        raise ValueError('Referências CVU/disponibilidade divergentes')
    sources = {s['url']:s['sha256'] for s in index['source']['upstream']}
    source = details['sources']['historical']
    if sources.get(source['url']) != source['sha256']: raise ValueError('Revisões ONS divergentes')
    for row in details['historical']['rows']:
        if row['cvu'] is not None:
            start, end = row['cvuWeek'].split(' · ')[0].split('/')
            if not start <= day <= end: raise ValueError('CVU fora da semana')
        if day in dates:
            point = next(p for p in by_id[identity(row)]['days'][day] if p['hour'] == hour)
            for a,b in [('programmed','progMw'),('verified','verifiedMw'),('requested','requestedMw')]:
                if point[a] is None or row[b] is None:
                    if point[a] is not row[b]: raise ValueError('Lacuna divergente')
                elif not math.isclose(point[a],row[b],abs_tol=1e-8): raise ValueError('Histórico e apuração divergentes')
    for region,totals in details['historical']['totalsByRegion'].items():
        rows = [r for r in details['historical']['rows'] if region == 'ALL' or r['region'] == region]
        for key in ('progMw','verifiedMw','requestedMw'):
            if not math.isclose(sum(r[key] for r in rows),totals[key],abs_tol=1e-5): raise ValueError('Total por região divergente')
    actual = {p.relative_to(snapshot).as_posix() for p in snapshot.rglob('*') if p.is_file()}
    if actual != allowed_paths(snapshot): raise ValueError('Arquivos extras no pacote público')
    return {'dates':dates, 'profiles':len(index['profiles']), 'rows':total, 'apuration':instant,
            'cvuWeek':[details['sources']['cvu']['weekStart'],details['sources']['cvu']['weekEnd']],
            'availability':details['sources']['availability']['observationRaw'],
            'cvuMatched':sum(r['cvu'] is not None for r in details['historical']['rows']),
            'availabilityMatched':sum(r['physicalAvailabilityMw'] is not None for r in details['historical']['rows']),
            'programmingDate':program['date'], 'programmingIntervals':48}


def semantic_revision(snapshot):
    """Collection timestamps alone must not consume the recovery slot."""
    index = read(snapshot/'history/index.json'); details = read(snapshot/'details.json')
    stable = {'history':index['source']['sha256'], 'programming':index['programming'],
              'historical':details['historical'], 'sourceRevisions':{k:v['sha256'] for k,v in details['sources'].items()}}
    return hashlib.sha256(prep.encode(stable)).hexdigest()


def validate_state(state):
    manifest = read(state/'manifest.json')
    if manifest['schemaVersion'] != 1 or manifest['recoveryVersions'] != 1: raise ValueError('Estado inválido')
    actual = {p.relative_to(state).as_posix():sha(p) for p in state.rglob('*') if p.is_file() and p.name != 'manifest.json'}
    if actual != manifest['files']: raise ValueError('Integridade divergente')
    if sum(p.stat().st_size for p in state.rglob('*') if p.is_file()) > MAX_STATE: raise ValueError('Estado excede 20 MB')
    if {p.name for p in state.iterdir()} != {'current','previous','manifest.json'}: raise ValueError('Versões extras')
    for name in ('current','previous'):
        validate_snapshot(state/name)
        if semantic_revision(state/name) != manifest[name+'Revision']: raise ValueError('Revisão semântica divergente')
    return manifest


def load_archive(archive, destination):
    if destination.exists(): raise ValueError('Destino de extração deve ser novo')
    if archive.stat().st_size > MAX_ARCHIVE: raise ValueError('Arquivo excede 10 MB')
    with tarfile.open(archive,'r:gz') as tar:
        members = tar.getmembers()
        if len(members)>5000 or sum(m.size for m in members)>MAX_STATE: raise ValueError('Extração excede limite')
        seen = set()
        for member in members:
            name = member.name
            if not member.isfile() or name in seen or not re.fullmatch(r'(manifest\.json|(current|previous)/(details\.json|history/(index\.json|[a-f0-9]{16}/[a-f0-9]{24}\.json)))',name):
                raise ValueError('Caminho ou tipo inseguro no pacote')
            seen.add(name)
        destination.mkdir(parents=True)
        for member in members:
            path=destination/member.name;path.parent.mkdir(parents=True,exist_ok=True)
            with tar.extractfile(member) as stream: path.write_bytes(stream.read())
    validate_state(destination)


def package(state, target):
    validate_state(state)
    with tarfile.open(target,'w:gz') as tar:
        for path in sorted(state.rglob('*')):
            if path.is_file():tar.add(path,arcname=path.relative_to(state).as_posix(),recursive=False)
    if target.stat().st_size>MAX_ARCHIVE: raise ValueError('Pacote excede 10 MB')


def collect_snapshot(out, today, cache, fetch=history.download, prior=None):
    config = read(ROOT/'config/coverage.json')
    # Cache shared by history/apuration: an ONS revision can never change mid-build.
    memo = {}
    def get(folder, filename):
        url = 'https://ons-aws-prod-opendata.s3.amazonaws.com/dataset/'+folder+'/'+filename
        if url not in memo:
            path=cache/filename;source=fetch(url,path)
            if source['sha256'] != sha(path): raise ValueError('Hash de download divergente')
            memo[url]=(path,source|{'filename':filename})
        return memo[url]
    months=[today.replace(day=1)]
    if today.day<=8 or (prior and read(prior/'history/index.json')['retention']['dates'][0] < months[0].isoformat()): months.insert(0,(months[0]-timedelta(days=1)).replace(day=1))
    records=[];sources=[];frames=[];fields=None
    for month in months:
        try:path,source=get('geracao_termica_despacho_2_ho',f'GERACAO_TERMICA_DESPACHO-2_{month:%Y_%m}.csv')
        except HTTPError as error:
            if error.code == 404 and month == today.replace(day=1) and len(months)>1: continue
            raise
        sources.append(source);frames.append(pd.read_csv(path,sep=';'))
        with path.open(encoding='utf-8-sig',newline='') as stream:
            reader=csv.DictReader(stream,delimiter=';');fields=reader.fieldnames;records.extend(reader)
    previous = {}
    if prior:
        old = read(prior/'history/index.json')
        previous = {d:{identity(p) for p in old['profiles'] if d in p['dates']} for d in old['retention']['dates']}
    daily = coverage.populations(records,today,population_for(config,today.isoformat()),previous)
    if not daily: raise ValueError('Nenhuma data com cobertura confirmada')
    records = [r for r in records if r['din_instante'][:10] in daily]
    expected = daily.__getitem__
    rows,days=history.select_window(records,today,expected)
    selected=cache/'historical-seven-days.csv'
    with selected.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields,delimiter=';');writer.writeheader();writer.writerows(rows)
    plan,plan_source=get('programacao_diaria',f'PROGRAMACAO_DIARIA_{today:%Y_%m_%d}.parquet')
    index=prep.prepare(selected,out/'history',plan)
    if index['programming']['date'] != today.isoformat(): raise ValueError('Programação não corresponde ao dia solicitado')
    index['source'].update(url='https://dados.ons.org.br/dataset/geracao-termica-despacho-2', upstream=sources,
                           hashMeaning='SHA-256 do recorte de sete dias; hashes das origens em upstream')
    index['retention']={'days':7,'dates':days,'recoveryVersions':1,'completeness':'24 horas por perfil vigente na data; programada e verificada obrigatórias'}
    index['update']={'state':'success','scheduler':'public-collector-candidate','lastSuccessUtc':datetime.now(timezone.utc).isoformat(),
                     'lagDays':(today-date.fromisoformat(days[-1])).days}
    index['dailyProfiles'] = {d:sorted(p['id'] for p in index['profiles'] if d in p['dates']) for d in days}
    write(out/'history/index.json',index)
    frame=pd.concat(frames,ignore_index=True)
    if (pd.to_datetime(frame.din_instante).dt.date>today).any():raise ValueError('Apuração futura')
    # Keep newer complete hours only for the last confirmed population.
    # A pending change never advances the hourly snapshot with a partial roster.
    later = frame[frame.din_instante.str[:10] > days[-1]]
    eligible = set()
    for instant, group in later.groupby('din_instante'):
        thermal = group[~(group.nom_usina.str.contains('Angra|Nuclear',case=False,na=False)|group.ceg.str.startswith('UTN.',na=False))]
        keys = {(r.id_subsistema.strip(), None if pd.isna(r.cod_usinaplanejamento) else float(r.cod_usinaplanejamento), r.ceg.strip()) for r in thermal.itertuples()}
        if keys == daily[days[-1]] and len(keys)==len(thermal) and thermal[['val_proggeracao','val_verifgeracao','val_geracaodespachada']].notna().all().all():
            eligible.add(instant)
            daily[instant[:10]] = daily[days[-1]]
    frame=frame[frame.din_instante.str[:10].isin(days) | frame.din_instante.isin(eligible)].copy()
    base={'meta':{'reasonLabels':config['reasonLabels']},'historical':{'instant':'1900-01-01 00:00:00','rows':config['profiles']},
          'quality':{},'sources':{'historical':{},'availability':{},'cvu':{}}}
    if prior:base['historical']['instant']=read(prior/'details.json')['historical']['instant']
    instant,_,_,_=apuration.select_hour(base,frame,expected);stamp=datetime.fromisoformat(instant)
    availability,asource=get('disponibilidade_usina_ho',f'DISPONIBILIDADE_USINA_{stamp:%Y_%m}.csv')
    cvu,csource=get('cvu_usitermica_se',f'CVU_USINA_TERMICA_{stamp:%Y}.csv')
    details=apuration.reconcile(base,frame,pd.read_csv(availability,sep=';'),pd.read_csv(cvu,sep=';'),expected)
    source=next(s for s in sources if s['filename']==f'GERACAO_TERMICA_DESPACHO-2_{stamp:%Y_%m}.csv')
    for key,info in [('historical',source),('availability',asource),('cvu',csource)]:details['sources'][key].update(info)
    details['meta']['apurationRefresh'].update(mode='public-collector-candidate',automaticPublicationEnabled=False)
    write(out/'details.json',details)
    return validate_snapshot(out)


def build(output, state=None, today=None, fetch=history.download):
    if output.exists():raise ValueError('Destino deve ser novo: nenhuma base existente será substituída')
    today=today or datetime.now(ZoneInfo('America/Sao_Paulo')).date()
    if state:validate_state(state)
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent,prefix='.candidate-') as tmp:
        tmp=Path(tmp);candidate=tmp/'state';candidate.mkdir();cache=tmp/'sources';cache.mkdir()
        summary=collect_snapshot(candidate/'current',today,cache,fetch, state/'current' if state else None)
        if state:
            old=read(state/'current/history/index.json');new=read(candidate/'current/history/index.json')
            if new['maxObservation']<old['maxObservation'] or new['programming']['date']<old['programming']['date']:
                raise ValueError('Regressão temporal')
        same=bool(state and semantic_revision(candidate/'current')==semantic_revision(state/'current'))
        recovery=state/('previous' if same else 'current') if state else candidate/'current'
        shutil.copytree(recovery,candidate/'previous')
        manifest={'schemaVersion':1,'recoveryVersions':1,'initialRecoveryBaseline':not bool(state) or (same and read(state/'manifest.json')['initialRecoveryBaseline']),
                  'currentRevision':semantic_revision(candidate/'current'),'previousRevision':semantic_revision(candidate/'previous'),
                  'createdAtUtc':datetime.now(timezone.utc).isoformat(),'files':{p.relative_to(candidate).as_posix():sha(p) for p in candidate.rglob('*') if p.is_file()}}
        write(candidate/'manifest.json',manifest);validate_state(candidate)
        summary.update({'stateBytes':sum(p.stat().st_size for p in candidate.rglob('*') if p.is_file()),'initialRecoveryBaseline':manifest['initialRecoveryBaseline'],
                        'revision':manifest['currentRevision'],'productionChanged':False})
        os.replace(candidate,output)
        return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    run=sub.add_parser('collect');run.add_argument('--output',type=Path,required=True);run.add_argument('--state',type=Path)
    val=sub.add_parser('validate');val.add_argument('state',type=Path)
    pack=sub.add_parser('pack');pack.add_argument('state',type=Path);pack.add_argument('archive',type=Path)
    unpack=sub.add_parser('unpack');unpack.add_argument('archive',type=Path);unpack.add_argument('state',type=Path)
    args=parser.parse_args()
    if args.command=='collect':print(json.dumps(build(args.output,args.state),ensure_ascii=False))
    elif args.command=='validate':print(json.dumps(validate_snapshot(args.state/'current')));validate_state(args.state)
    elif args.command=='pack':package(args.state,args.archive)
    else:load_archive(args.archive,args.state)

if __name__=='__main__':main()
