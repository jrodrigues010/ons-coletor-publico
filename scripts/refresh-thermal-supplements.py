"""Refresh CVU/availability only, aligned to the existing dispatch snapshot. Local test only."""
import argparse,copy,fcntl,hashlib,importlib.util,json,math,os,tempfile
from datetime import datetime,timezone
from pathlib import Path
import pandas as pd
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('history_refresh',ROOT/'scripts/refresh-thermal-history.py');download_module=importlib.util.module_from_spec(spec);spec.loader.exec_module(download_module)

def number(x):
 if pd.isna(x) or str(x).strip()=='':return None
 n=float(str(x).replace(',','.'))
 if not math.isfinite(n):raise ValueError('Valor não finito')
 return n

def reconcile(base,availability,cvu):
 out=copy.deepcopy(base);instant=out['historical']['instant'];day=instant[:10]
 required_a={'din_instante','ceg','val_dispoperacional','val_dispsincronizada','val_potenciainstalada','id_ons','nom_usina'}
 required_c={'dat_iniciosemana','dat_fimsemana','cod_usinaplanejamento','id_subsistema','val_cvu'}
 if not required_a.issubset(availability) or not required_c.issubset(cvu):raise ValueError('Colunas obrigatórias ausentes')
 availability=availability.drop_duplicates();cvu=cvu.drop_duplicates().copy()
 for column in ['dat_iniciosemana','dat_fimsemana']:pd.to_datetime(cvu[column],format='%Y-%m-%d',errors='raise')
 if (cvu.dat_iniciosemana>cvu.dat_fimsemana).any():raise ValueError('Semana inválida')
 exact=availability[availability.din_instante.eq(instant)]
 week=cvu[cvu.dat_iniciosemana.le(day)&cvu.dat_fimsemana.ge(day)].copy();week['id_subsistema']=week.id_subsistema.str.strip()
 if week.duplicated(['cod_usinaplanejamento','id_subsistema']).any():raise ValueError('CVU ambíguo para código/região/semana')
 cvmap={(number(r.cod_usinaplanejamento),r.id_subsistema):r for _,r in week.iterrows()}
 for ceg,physical in out['historical']['physicalAvailabilityByCeg'].items():
  rows=exact[exact.ceg.eq(ceg)];row=rows.iloc[0] if len(rows)==1 else None
  physical.update(status='unique_exact_ceg' if len(rows)==1 else 'missing_exact_ceg' if len(rows)==0 else 'ambiguous_exact_ceg',sourceRows=len(rows),distinctSourceRows=len(rows),operationalMw=number(row.val_dispoperacional) if row is not None else None,synchronizedMw=number(row.val_dispsincronizada) if row is not None else None,installedMw=number(row.val_potenciainstalada) if row is not None else None,onsId=str(row.id_ons) if row is not None else None,sourcePlant=str(row.nom_usina) if row is not None else None)
 for row in out['historical']['rows']:
  av=out['historical']['physicalAvailabilityByCeg'][row['ceg']];c=cvmap.get((row['planningCode'],row['region'])) if row['planningCode'] is not None else None
  row.update(physicalAvailabilityMw=av['operationalMw'],physicalAvailabilityStatus=av['status'],cvu=number(c.val_cvu) if c is not None else None,cvuStatus='missing_planning_code' if row['planningCode'] is None else 'no_weekly_cvu' if c is None else 'missing_value' if number(c.val_cvu) is None else 'zero' if number(c.val_cvu)==0 else 'positive',cvuWeek=str(c.dat_iniciosemana)+'/'+str(c.dat_fimsemana)+' · revisão '+str(c.get('num_revisao',c.get('num_revisaopmo','não informada'))) if c is not None else None)
 from collections import Counter
 rows=out['historical']['rows'];physical=out['historical']['physicalAvailabilityByCeg'];q=out['quality'];q.update(historicalCvuStatusCounts=dict(Counter(r['cvuStatus'] for r in rows)),availabilityCegStatusCounts=dict(Counter(r['status'] for r in physical.values())),availabilityProfileStatusCounts=dict(Counter(r['physicalAvailabilityStatus'] for r in rows)),cvuRowsInSelectedWeek=len(week))
 total=sum(r['verifiedMw'] for r in rows);q['historicalCvuMatchedVerifiedGenerationPercent']=round(100*sum(r['verifiedMw'] for r in rows if r['cvu'] is not None)/total,4) if total else None
 out['sources']['availability'].update(observationRaw=instant,latestAvailableRaw=str(availability.din_instante.max()),matchingRows=len(exact))
 out['sources']['cvu'].update(weekStart=str(week.dat_iniciosemana.min()) if len(week) else None,weekEnd=str(week.dat_fimsemana.max()) if len(week) else None,referenceDate=day)
 return out
