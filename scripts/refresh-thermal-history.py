"""ONS data transformations. Imported by the public collector; no production deployment."""
import argparse,csv,json,hashlib,shutil,tempfile,fcntl,importlib.util,math
from pathlib import Path
from datetime import datetime,date,timedelta,timezone
from zoneinfo import ZoneInfo
from urllib.request import urlopen
import ssl,certifi
from urllib.error import HTTPError
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('prepare_history',ROOT/'scripts/prepare-thermal-history.py')
prep=importlib.util.module_from_spec(spec);spec.loader.exec_module(prep)

def select_window(rows,today,expected_for_day=None):
    days={};seen=set();population=set()
    for r in rows:
        if any(termo in r['nom_usina'].lower() for termo in ('angra', 'nuclear')) or r['ceg'].startswith('UTN.'):continue
        stamp=datetime.strptime(r['din_instante'],'%Y-%m-%d %H:%M:%S')
        if stamp.minute or stamp.second:raise ValueError('Horário não integral')
        if stamp.date()>=today:continue
        identity=tuple(r[k].strip() for k in ['id_subsistema','cod_usinaplanejamento','ceg'])
        identity=(identity[0], float(identity[1]) if identity[1] else None, identity[2])
        key=(identity,stamp)
        if key in seen:raise ValueError('Duplicidade na origem')
        seen.add(key);population.add(identity)
        days.setdefault(stamp.date().isoformat(),{}).setdefault(identity,[]).append(r)
    complete=[]
    for day,profiles in sorted(days.items()):
        expected = population if expected_for_day is None else expected_for_day(day)
        if expected_for_day is not None and set(profiles)-expected:
            raise ValueError('Nova população exige revisão de cobertura: '+day)
        if set(profiles)!=expected:continue
        valid=all(len(v)==24 and {r['din_instante'][11:13] for r in v}=={f'{h:02}' for h in range(24)} and all(all(r[k].strip() and math.isfinite(float(r[k].replace(',','.'))) for k in ['val_proggeracao','val_verifgeracao']) for r in v) for v in profiles.values())
        if valid:complete.append(day)
    selected=complete[-7:]
    if len(selected)!=7:raise ValueError('Menos de sete dias completos com população consistente')
    return [r for day in selected for group in days[day].values() for r in group],selected

def download(url,path):
    import time
    for attempt in range(3):
        try:
            with urlopen(url,timeout=45,context=ssl.create_default_context(cafile=certifi.where())) as r:body=r.read(100_000_001)
            if len(body)>100_000_000:raise ValueError('Origem excede limite de 100 MB')
            path.write_bytes(body);return {'url':url,'sha256':hashlib.sha256(body).hexdigest(),'bytes':len(body)}
        except HTTPError as e:
            if e.code==404:raise
            if attempt==2:raise
        except Exception:
            if attempt==2:raise
        time.sleep(2**attempt)
