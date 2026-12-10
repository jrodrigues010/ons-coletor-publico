"""Prepare immutable profile shards, publishing their index only after validation."""
import argparse
import csv
import hashlib
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SOURCE_URL = 'https://ons-aws-prod-opendata.s3.amazonaws.com/dataset/geracao_termica_despacho_2_ho/GERACAO_TERMICA_DESPACHO-2_2026_10.csv'
REQUIRED = {'din_instante', 'id_subsistema', 'nom_usina', 'cod_usinaplanejamento', 'ceg',
            'val_proggeracao', 'val_verifgeracao', 'val_geracaodespachada', 'din_publicacao'}


def number(raw):
    if raw is None or raw.strip() == '':
        return None
    value = float(raw.replace(',', '.'))
    if not math.isfinite(value):
        raise ValueError('Valor numérico não finito')
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_programming(source):
    """Read the broad daily file once; no parsing occurs in request handlers."""
    import pandas as pd
    import unicodedata
    frame = pd.read_parquet(source)
    required = {'din_programacaodia', 'num_patamar', 'cod_exibicaousina', 'nom_usina',
                'tip_geracao', 'id_subsistema', 'val_geracaoprogramada'}
    if not required.issubset(frame.columns):
        raise ValueError('Colunas da programação ausentes')
    dates = {str(value)[:10] for value in frame.din_programacaodia}
    if len(dates) != 1:
        raise ValueError('Programação deve conter um único dia')
    date = dates.pop()
    datetime.strptime(date, '%Y-%m-%d')
    seen, thermal_codes, excluded = set(), set(), {'nuclear': set(), 'interchange': set(), 'demandResponse': set()}
    series = {region: [0.0] * 48 for region in ('SIN', 'N', 'NE', 'SE', 'S')}
    counts = {region: [0] * 48 for region in series}
    for row in frame.to_dict('records'):
        code, name, region = (str(row[k]).strip().upper() for k in ('cod_exibicaousina', 'nom_usina', 'id_subsistema'))
        patamar = float(row['num_patamar'])
        if not patamar.is_integer() or not 1 <= patamar <= 48 or not code or region not in ('N', 'NE', 'SE', 'S'):
            raise ValueError('Registro programado inválido')
        key = (code, int(patamar))
        if key in seen:
            raise ValueError('Registro duplicado na programação')
        seen.add(key)
        kind = unicodedata.normalize('NFKD', str(row['tip_geracao'])).encode('ascii', 'ignore').decode().upper()
        if kind != 'TERMICA':
            continue
        reason = 'nuclear' if code in ('RJUSAN', 'RJUSA2') or name.startswith('ANGRA ') else 'interchange' if code.startswith('CI') or name.startswith('CI ') else 'demandResponse' if code.startswith('RD1') or name.startswith('RD1') else None
        if reason:
            excluded[reason].add(code)
            continue
        value = number(str(row['val_geracaoprogramada']))
        if value is None:
            raise ValueError('Geração programada ausente')
        thermal_codes.add(code)
        for target in (region, 'SIN'):
            series[target][int(patamar)-1] += value
            counts[target][int(patamar)-1] += 1
    if not thermal_codes or any(count != len(thermal_codes) for count in counts['SIN']):
        raise ValueError('Cobertura diária incompleta por código')
    return {'date': date, 'series': series, 'counts': counts,
            'source': {'filename': source.name, 'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                       'url': f'https://ons-aws-prod-opendata.s3.amazonaws.com/dataset/programacao_diaria/PROGRAMACAO_DIARIA_{date.replace("-", "_")}.parquet',
                       'timezone': 'não informado no arquivo; eixo visual assume P1 00:00 BRT, convenção ainda não homologada'},
            'coverage': {'certified': False, 'thermalCodes': len(thermal_codes),
                         'excludedCodes': {key: len(value) for key, value in excluded.items()},
                         'reason': 'Equivalência de cobertura e alinhamento horário dos patamares com a curva ONS não homologados. Curvas apenas para contexto; eixo assume P1 às 00:00 BRT. Desvios indisponíveis.'}}


def prepare(source, output, plan=None):
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    profiles, seen, publications, instants = {}, set(), set(), []
    excluded = 0
    with source.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, delimiter=';')
        if not REQUIRED.issubset(reader.fieldnames or []):
            raise ValueError('Colunas históricas obrigatórias ausentes')
        for line, row in enumerate(reader, 2):
            region, code, ceg, name = (row[k].strip() for k in ('id_subsistema', 'cod_usinaplanejamento', 'ceg', 'nom_usina'))
            stamp = datetime.strptime(row['din_instante'], '%Y-%m-%d %H:%M:%S')
            if stamp.minute or stamp.second or region not in ('N', 'NE', 'SE', 'S') or not ceg or not name:
                raise ValueError(f'Perfil ou hora inválida na linha {line}')
            values = dict(zip(('programmed', 'verified', 'requested'),
                              (number(row[k]) for k in ('val_proggeracao', 'val_verifgeracao', 'val_geracaodespachada'))))
            if 'Angra' in name or 'Nuclear' in name or ceg.startswith('UTN.'):
                excluded += 1
                continue
            identity = json.dumps([region, code or None, ceg], ensure_ascii=False, separators=(',', ':'))
            key = (identity, row['din_instante'])
            if key in seen:
                raise ValueError(f'Perfil/hora duplicado na linha {line}')
            seen.add(key)
            pid = hashlib.sha256(identity.encode()).hexdigest()[:24]
            profile = profiles.setdefault(pid, {'id': pid, 'identity': identity, 'name': name, 'region': region,
                                               'planningCode': code or None, 'ceg': ceg, 'days': {}})
            if profile['identity'] != identity or profile['name'] != name:
                raise ValueError('Colisão de identidade ou nome divergente no perfil')
            day = stamp.strftime('%Y-%m-%d')
            profile['days'].setdefault(day, []).append({'hour': stamp.hour, **values})
            publications.add(row['din_publicacao'])
            instants.append(row['din_instante'])
    if not profiles:
        raise ValueError('Nenhum perfil térmico na fonte')
    version = digest[:16]
    catalogue, shards, complete, missing = [], {}, 0, 0
    for pid, profile in sorted(profiles.items(), key=lambda pair: (pair[1]['name'], pair[1]['identity'])):
        for points in profile['days'].values():
            points.sort(key=lambda point: point['hour'])
            complete += len(points) == 24
            missing += 24 - len(points)
        dates = sorted(profile['days'])
        filename = f'{version}/{pid}.json'
        shards[filename] = encode(profile)
        catalogue.append({k: v for k, v in profile.items() if k != 'days'} |
                         {'dates': dates, 'firstDate': dates[0], 'lastDate': dates[-1], 'file': filename})
    index = {'schemaVersion': 1, 'preparedAtUtc': datetime.now(timezone.utc).isoformat(), 'source': {'filename': source.name, 'sha256': digest,
             'url': SOURCE_URL, 'bytes': source.stat().st_size,
             'publicationRaw': sorted(publications), 'timezone': 'não informado no arquivo; horas literais preservadas'},
             'minObservation': min(instants), 'maxObservation': max(instants), 'profiles': catalogue,
             'coverage': {'profiles': len(profiles), 'distinctCegs': len({p['ceg'] for p in profiles.values()}),
                          'rows': len(seen), 'excludedNuclearRows': excluded,
                          'profileDays': sum(len(p['days']) for p in profiles.values()),
                          'completeProfileDays': complete, 'missingHours': missing,
                          'nulls': {k: sum(point[k] is None for p in profiles.values() for points in p['days'].values() for point in points)
                                    for k in ('programmed', 'verified', 'requested')}},
             'grain': 'hour', 'unit': 'MWmed', 'requestedUnit': 'unidade em homologação'}
    if plan is not None:
        index['programming'] = prepare_programming(plan)
    # Immutable version directories retain the old snapshot during concurrent reads.
    for filename, content in shards.items():
        target = output / filename
        if target.exists() and target.read_bytes() != content:
            raise ValueError('Versão imutável divergente')
        if not target.exists():
            atomic_write(target, content)
    atomic_write(output / 'index.json', encode(index))
    return index


