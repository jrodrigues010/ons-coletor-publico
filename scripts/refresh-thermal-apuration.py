"""Advance the dispatch snapshot from ONS; never deploy or schedule production.

Keep daily programming independent. A changed population requires review instead
of silently changing coverage. Unknown CVU/availability remain null.
"""
import argparse, copy, fcntl, hashlib, importlib.util, json, tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('supplements',ROOT/'scripts/refresh-thermal-supplements.py')
supp=importlib.util.module_from_spec(spec);spec.loader.exec_module(supp)
number=supp.number

def identity(row):
 return (str(row['region']).strip(),number(row['planningCode']),str(row['ceg']).strip())

def select_hour(base,frame,expected_for_day=None):
 required={'din_instante','din_publicacao','nom_usina','cod_usinaplanejamento','ceg','id_subsistema','nom_combustivel','val_proggeracao','val_verifgeracao','val_geracaodespachada','val_progdisponibilidade','val_despom','val_despfom','tip_restricaoeletrica','dsc_tpmotivorestricao'}
 reasons=set(base['meta']['reasonLabels'])
 required|={'val_prog'+r for r in reasons}|{'val_verif'+r for r in reasons-{'ordemdemeritoref','inflexibilidadedessem'}}
 if not required.issubset(frame):raise ValueError('Colunas de apuração ausentes: '+', '.join(sorted(required-set(frame))))
 frame=frame.copy()
 stamps=pd.to_datetime(frame.din_instante,format='%Y-%m-%d %H:%M:%S',errors='raise')
 if stamps.isna().any() or (stamps.dt.minute.ne(0)|stamps.dt.second.ne(0)).any():raise ValueError('Apuração não horária')
 thermal=frame[~(frame.nom_usina.str.contains('Angra|Nuclear',case=False,na=False)|frame.ceg.str.startswith('UTN.',na=False))].copy()
 baseline={identity(r) for r in base['historical']['rows']}
 if expected_for_day is None and (len(baseline)!=len(base['historical']['rows']) or not baseline):raise ValueError('População de referência inválida')
 def source_id(r):return identity({'region':r.id_subsistema,'planningCode':r.cod_usinaplanejamento,'ceg':r.ceg})
 thermal['_identity']=[source_id(r) for _,r in thermal.iterrows()]
 skipped=[]
 for instant,rows in sorted(thermal.groupby('din_instante'),reverse=True):
  if instant<base['historical']['instant']:break
  if rows['_identity'].duplicated().any():raise ValueError('Perfil duplicado na hora '+instant)
  expected=baseline if expected_for_day is None else expected_for_day(instant[:10])
  population=set(rows['_identity'])
  if population-expected:raise ValueError('Nova população exige revisão de cobertura: '+instant)
  if population!=expected:
   skipped.append({'instant':instant,'reason':'missing_profiles','missingProfiles':len(expected-population)});continue
  for column in ['val_proggeracao','val_verifgeracao','val_geracaodespachada']:
   if any(number(v) is None for v in rows[column]):raise ValueError('Valores obrigatórios ausentes: '+column)
  return instant,rows,skipped,len(frame[frame.din_instante.eq(instant)])-len(rows)
 raise ValueError('Sem hora completa não regressiva para a população validada')

def reconcile(base,frame,availability,cvu,expected_for_day=None):
 instant,selected,skipped,nuclear=select_hour(base,frame,expected_for_day)
 out=copy.deepcopy(base);rows=[];counts=Counter(selected.ceg)
 for _,r in selected.iterrows():
  def motifs(prefix):return {key:number(r[prefix+key]) for key in base['meta']['reasonLabels'] if prefix+key in selected and number(r[prefix+key])!=0}
  rows.append({'plant':str(r.nom_usina),'planningCode':number(r.cod_usinaplanejamento),'ceg':str(r.ceg),'region':str(r.id_subsistema).strip(),'fuel':str(r.nom_combustivel),'profileCountInCeg':counts[r.ceg],
   'progMw':number(r.val_proggeracao),'requestedMw':number(r.val_geracaodespachada),'verifiedMw':number(r.val_verifgeracao),'declaredAvailabilityMw':number(r.val_progdisponibilidade),
   'programmedReasons':motifs('val_prog'),'verifiedReasons':motifs('val_verif'),'requestedOmMw':number(r.val_despom),'requestedFomMw':number(r.val_despfom),'restrictionType':number(r.tip_restricaoeletrica),'restrictionDescription':None if pd.isna(r.dsc_tpmotivorestricao) else str(r.dsc_tpmotivorestricao)})
 rows.sort(key=lambda r:(r['region'],-r['verifiedMw'],r['plant']))
 totals={}
 for region in ['ALL','N','NE','SE','S']:
  chosen=[r for r in rows if region=='ALL' or r['region']==region]
  totals[region]={'profiles':len(chosen),**{k:round(sum(r[k] for r in chosen),6) for k in ['progMw','requestedMw','verifiedMw']}}
 publication=sorted(str(v) for v in selected.din_publicacao.dropna().unique())
 out['historical']={'instant':instant,'publishedAtRaw':publication,'rows':rows,'totalsByRegion':totals,'physicalAvailabilityByCeg':{ceg:{'dispatchProfiles':count,'additiveAcrossProfiles':False} for ceg,count in sorted(counts.items())}}
 out['sources']['historical'].update(observationRaw=instant,publicationRaw=publication)
 out['quality'].update(historicalProfiles=len(rows),historicalDistinctCegs=len(counts),excludedHistoricalNuclearProfiles=nuclear,cegsWithMultipleDispatchProfiles=sum(v>1 for v in counts.values()),cvuExactDuplicateRowsRemoved=len(cvu)-len(cvu.drop_duplicates()))
 out=supp.reconcile(out,availability,cvu)
 out['meta']['apurationRefresh']={'state':'success','referenceInstant':instant,'previousInstant':base['historical']['instant'],'mode':'local-test','automaticPublicationEnabled':False,'skippedHours':skipped,'coverage':'População validada por data; hora completa por perfil. CVU da semana e disponibilidade da mesma hora. Não é tempo real.'}
 out['meta'].pop('supplementRefresh',None)
 return out
