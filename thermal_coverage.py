"""Coverage from complete ONS days. An absence is not a plant retirement."""
from collections import defaultdict
from datetime import date, timedelta
from math import isfinite
import re


def trusted(key):
    region, code, ceg = key
    return (region in ('N','NE','SE','S') and (code is None or
            (isfinite(code) and code >= 0 and float(code).is_integer()))
            and re.fullmatch(r'UTE\.[A-Z0-9]+\.[A-Z]{2}\.\d{6}-\d\.\d{2}', ceg))


def populations(records, today, baseline, prior):
    days = defaultdict(lambda: defaultdict(set))
    invalid = set()
    for row in records:
        if row['ceg'].startswith('UTN.') or re.search('angra|nuclear', row['nom_usina'], re.I):
            continue
        day, clock = row['din_instante'].split()
        if day >= today.isoformat():
            continue
        code = row['cod_usinaplanejamento'].strip()
        key = row['id_subsistema'].strip(), float(code) if code else None, row['ceg'].strip()
        if not trusted(key):
            raise ValueError('Identidade térmica inválida')
        if clock in days[day][key]:
            raise ValueError('Hora duplicada')
        days[day][key].add(clock)
        for field in ('val_proggeracao','val_verifgeracao','val_geracaodespachada'):
            try:
                if not isfinite(float(row[field].replace(',','.'))): invalid.add(day)
            except (ValueError, AttributeError):
                invalid.add(day)
    hours = {f'{h:02}:00:00' for h in range(24)}
    full = {d:set(v) for d,v in days.items() if d not in invalid and all(h == hours for h in v.values())}
    active = set(prior[max(prior)]) if prior else set(baseline)
    result = {}
    for day in sorted(days):
        actual = full.get(day)
        if prior and day <= max(prior):
            if day in prior:
                active = prior[day]
                if actual == active: result[day] = active
            continue
        if not actual: continue
        if len(actual ^ active) > max(2, len(active)//10) or {x[0] for x in active} - {x[0] for x in actual}:
            continue
        if active - actual:
            tomorrow = (date.fromisoformat(day)+timedelta(days=1)).isoformat()
            if full.get(tomorrow) != actual: continue
        active = actual
        result[day] = active
    return result
