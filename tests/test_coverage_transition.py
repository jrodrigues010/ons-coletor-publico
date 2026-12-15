import unittest
from datetime import date

import collector as c

BASE = {'region': 'SE', 'planningCode': 1, 'ceg': 'UTE.BASE'}
NEW = {'region': 'N', 'planningCode': None, 'ceg': 'UTE.GN.PA.037748-1.02'}
START = '2026-12-12'
CONFIG = {'profiles': [BASE], 'profileAdditions': [{'from': START, 'profile': NEW}]}


def rows():
    for d in [*range(1, 11), 12]:
        for profile in [BASE, NEW] if d == 12 else [BASE]:
            for hour in range(24):
                yield dict(nom_usina=profile['ceg'], ceg=profile['ceg'],
                           id_subsistema=profile['region'],
                           cod_usinaplanejamento=str(profile['planningCode'] or ''),
                           din_instante=f'2026-12-{d:02} {hour:02}:00:00',
                           val_proggeracao='10', val_verifgeracao='12')


class CoverageTransitionTests(unittest.TestCase):
    def test_transition_keeps_seven_valid_dates_and_no_backfill(self):
        selected, days = c.history.select_window(rows(), date(2026, 12, 15),
                                                 lambda day: c.population_for(CONFIG, day))
        self.assertEqual(days, ['2026-12-%02d' % d for d in [5, 6, 7, 8, 9, 10, 12]])
        self.assertEqual(len(selected), 8 * 24)
        self.assertEqual({r['din_instante'][:10] for r in selected if r['ceg'] == NEW['ceg']}, {START})

    def test_missing_incumbent_does_not_shrink_expected_coverage(self):
        source = [r for r in rows() if not (r['din_instante'].startswith(START) and r['ceg'] == BASE['ceg'])]
        _, days = c.history.select_window(source, date(2026, 12, 15),
                                          lambda day: c.population_for(CONFIG, day))
        self.assertNotIn(START, days)

    def test_unreviewed_addition_blocks_collection(self):
        source = list(rows())
        source.append(source[-1] | {'ceg': 'UTE.UNREVIEWED'})
        with self.assertRaisesRegex(ValueError, 'revisão de cobertura'):
            c.history.select_window(source, date(2026, 12, 15), lambda day: c.population_for(CONFIG, day))
