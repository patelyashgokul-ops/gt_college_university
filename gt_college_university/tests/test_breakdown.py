from copy import deepcopy

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase

from ..models.breakdown import calculate


class TestBreakdown(TransactionCase):
    def setUp(self):
        super().setUp()
        self.policy = dict(denominator='include', selection='latest', repeat_limit=2, tie_break='last',
                           bands=[dict(grade=grade, points=points, lower=low, upper=high)
                                  for grade, points, low, high in [
                                      ('F', 0, 0, 39), ('D', 4, 40, 49), ('C', 5, 50, 59),
                                      ('B', 6, 60, 69), ('B+', 7, 70, 79), ('A', 8, 80, 84),
                                      ('A+', 9, 85, 89), ('O', 10, 90, 100)]])
        self.rows = [dict(term=1, subject=i, credits=c, attempts=[self.sitting(1, score)])
                     for i, (c, score) in enumerate(zip([4, 4, 4, 3, 3, 2], [80, 32, 75, 70, 85, 90]))]
        self.math = self.rows[1]['attempts']

    def sitting(self, n, score):
        band = next(b for b in self.policy['bands'] if b['lower'] <= score <= b['upper'])
        return dict(number=n, total=score, grade=band['grade'], points=band['points'],
                    counts=True, outcome='passed' if score >= 40 else 'failed', policy=self.policy)

    def test_t23_t66(self):
        self.rows.extend(dict(term=2, subject=i, credits=4, attempts=[self.sitting(1, 75)]) for i in range(6, 12))
        before = calculate(self.rows)
        self.assertEqual(before['terms'][1]['gpa'], '6.40')
        self.assertEqual(before['cumulative']['weighted'], 296)
        self.assertEqual(before['cumulative']['earned'], 40)
        self.assertEqual(before['cumulative']['gpa'], '6.73')
        self.math.append(self.sitting(2, 65))
        original = deepcopy(self.rows)
        after = calculate(self.rows)
        self.assertEqual(after, calculate(self.rows))
        self.assertEqual(original, self.rows)
        t = after['terms'][1]
        self.assertEqual((t['gpa'], t['weighted'], t['eligible'], t['earned'], t['failures']),
                         ('7.60', 152, 20, 20, 0))
        self.assertEqual(t['rows'][1]['earned'], 4)
        self.assertEqual(len(t['rows']), 6)
        self.assertEqual(after['terms'][2], before['terms'][2])
        self.assertEqual(after['terms'][2]['gpa'], '7.00')
        c = after['cumulative']
        self.assertEqual((c['weighted'], c['eligible'], c['earned'], c['gpa']), (320, 44, 44, '7.27'))

    def test_t64_t65(self):
        self.math[:] = [self.sitting(2, 65), self.sitting(1, 80)]
        for mode, score, gpa, n in [('latest', 152, '7.60', 2), ('best', 160, '8.00', 1)]:
            self.policy['selection'] = mode
            result = calculate(self.rows)['terms'][1]
            self.assertEqual((result['weighted'], result['gpa'], result['earned']), (score, gpa, 20))
            self.assertEqual(result['rows'][1]['selected']['number'], n)
        self.math[1] = self.sitting(1, 61)
        for tie, n in [('last', 2), ('last', 2), ('first', 1)]:
            self.policy['tie_break'] = tie
            self.assertEqual(calculate(self.rows)['terms'][1]['rows'][1]['selected']['number'], n)

    def test_denominator_and_ambiguity(self):
        self.policy['denominator'] = 'exclude'
        self.assertEqual(calculate(self.rows)['cumulative']['eligible'], 16)
        self.assertEqual(calculate([self.rows[1]])['cumulative']['gpa'], 'Not available')
        self.rows[0]['credits'] = 0
        self.assertEqual(calculate(self.rows[:1])['cumulative']['gpa'], 'Not available')
        self.math.append(dict(self.sitting(2, 65), counts=False, outcome='deferred'))
        self.assertEqual(calculate(self.rows)['terms'][1]['rows'][1]['selected']['number'], 1)
        self.math.append(self.sitting(1, 65))
        with self.assertRaisesRegex(ValidationError, 'ambiguous'):
            calculate(self.rows)
        self.math.pop()
        self.math[0]['policy'] = deepcopy(self.policy)
        self.math[0]['policy']['bands'][-1]['points'] = 11
        with self.assertRaisesRegex(ValidationError, 'incompatible'):
            calculate(self.rows)
