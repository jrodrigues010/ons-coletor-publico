import unittest
from datetime import date
from thermal_coverage import populations
A=('N',1,'UTE.GN.PA.000001-1.01')
B=('N',2,'UTE.GN.PA.000002-1.01')
C=('N',None,'UTE.GN.PA.000003-1.01')
def run(days, skip=None):
    data=[]
    for n,keys in enumerate(days,1):
        for k in keys:
            for h in range(24):
                if (n,k,h)==skip: continue
                data.append(dict(nom_usina='Teste',ceg=k[2],id_subsistema=k[0],cod_usinaplanejamento=str(k[1] or ''),din_instante=f'2026-12-{n:02} {h:02}:00:00',val_proggeracao='1',val_verifgeracao='2',val_geracaodespachada='2'))
    return list(populations(data,date(2026,12,15),{A,B},{}).values())
class Changes(unittest.TestCase):
    def test_entry_exit_return(self):
        days=[{A,B},{A,B,C},{A,C},{A,C},{A,B,C}]
        self.assertEqual(run(days),days)
    def test_missing_derates_neither_plant_nor_day(self):
        self.assertEqual(run([{A,B},{A},{A,B}]),[{A,B}]*2)
    def test_missing_hour(self):
        self.assertEqual(run([{A,B},{A,B},{A,B}],(2,B,3)),[{A,B}]*2)
    def test_partial_new(self):
        self.assertEqual(run([{A,B,C},{A,B,C}],(1,C,3)),[{A,B,C}])
    def test_gap_cannot_confirm_exit(self):
        self.assertEqual(run([{A},set(),{A}]),[])
