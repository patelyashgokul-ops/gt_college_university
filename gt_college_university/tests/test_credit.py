from datetime import date

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form

from ..models.credit import combine, reachable
from .test_allocation import AllocationCase


class TestCredit(AllocationCase):
    day = date(2026, 9, 15)
    cutover = date(2026, 10, 1)

    def setUp(self):
        super().setUp()
        self.policies = self.first.env['gt.cu.policy']

    def limits(self, low=18, high=24, **kw):
        return self.policies.create(dict(semester_id=self.first.id, minimum=low, maximum=high, **kw))

    def check(self, ids, on=None, allocation=None):
        return self.policies._check_selection(self.first, on or self.day, allocation or self.a1, ids)

    def option(self, code, value, group=None):
        subject = self.lines.env['gt.cu.subject'].create(dict(
            name=code, code=code, credits=value, department_id=self.cs.id, subject_type='theory',
            credit_type='bearing' if value else 'non_credit'))
        subject.action_activate()
        return self.add(subject_id=subject.id, requirement='elective' if group else 'compulsory',
                        group_id=group.id if group else False)

    def test_p13_01_02_07_10_30_37_42(self):
        counts = [self.env[m].search_count([]) for m in ('gt.cu.registration', 'gt.cu.credit.award')]
        self.curriculum().action_confirm()
        p = self.limits()
        p.action_save_limits()
        self.assertEqual((p.status, p.minimum, p.maximum, p.achievable_min, p.achievable_max), ('ready', 18, 24, 20, 20))
        p.action_validate()
        self.assertEqual((p.status, p.validated_by, p.allocation_id), ('valid', self.reg, self.a1))
        self.assertIn('Web Designing', p.example)
        n = p.history_count
        p.action_validate()
        self.assertEqual(p.history_count, n)
        self.assertEqual(self.policies.search_count([]), 1)
        self.assertEqual(counts, [self.env[m].search_count([]) for m in ('gt.cu.registration', 'gt.cu.credit.award')])
        with self.assertRaises(ValidationError):
            p.write(dict(status='valid'))

    def test_p13_03_04_05_06_09_T30(self):
        for low, high in [(24, 18), (-1, 10), (1, -1), (0, 0), (False, 5), (3, None), (1.001, 2)]:
            with self.assertRaises(ValidationError):
                self.limits(low, high)
        for vals in ({'minimum': 1}, {'maximum': 10}):
            with self.assertRaises(ValidationError):
                self.policies.create(dict(semester_id=self.first.id, **vals))
        with self.assertRaises(ValidationError):
            self.limits(program_id=self.bcom.id)
        with self.assertRaises(ValidationError):
            self.limits(date_from='2025-09-15')
        self.assertFalse(self.policies.search([]))

    def test_p13_08_11_12_25_36(self):
        self.assertEqual(self.check([])['code'], 'MISSING_POLICY')
        p = self.limits(21)
        p.action_validate()
        self.assertEqual(p.status, 'pending')
        self.assertFalse(p.validated_on)
        self.assertEqual(self.check([])['code'], 'INVALID_POLICY')
        self.curriculum().action_confirm()
        self.assertEqual(p.status, 'ready')
        p.action_validate()
        self.assertEqual(p.status, 'invalid')
        self.assertIn('maximum of 20', p.message)
        p.write(dict(minimum=15, maximum=19))
        event = self.env['gt.cu.history'].search(p._history_domain() + [('action', '=', 'credit_saved')])
        changes = {l.field_name: (float(l.previous), float(l.updated)) for l in event.line_ids
                   if l.field_name in ('minimum', 'maximum')}
        self.assertEqual(changes, {'minimum': (21, 15), 'maximum': (24, 19)})
        p.action_validate()
        self.assertIn('exceeds', p.message)
        p.write(dict(minimum=20, maximum=20))
        p.action_validate()
        self.assertEqual(p.status, 'valid')

    def test_p13_13_gap(self):
        for code in ('CS101', 'MAT101', 'DB101', 'ENG101', 'LAB101'):
            self.add(code)
        group = self.group()
        self.option('LOW', 2, group)
        self.option('HIGH', 4, group)
        self.a1.action_confirm()
        p = self.limits(20, 20)
        p.action_validate()
        self.assertEqual(p.status, 'invalid')
        result = self.a1._feasibility(20, 20)
        self.assertEqual((result['below'], result['above']), (19, 21))

    def test_p13_14_multiple(self):
        for code in ('CS101', 'MAT101', 'DB101', 'ENG101'):
            self.add(code)
        for name, options in [('A', [2, 3, 4]), ('B', [2, 3])]:
            g = self.group(code=name)
            for value in options:
                self.option(name + str(value), value, g)
        self.a1.action_confirm()
        p = self.limits(20, 21)
        p.action_validate()
        self.assertEqual((p.achievable_min, p.achievable_max, p.status), (19, 22, 'valid'))
        self.assertTrue(self.check(self.a1._feasibility(20, 21)['example_ids'])['valid'])

    def test_p13_15_16_fractional(self):
        for code in ('CS101', 'MAT101', 'DB101', 'ENG101'):
            self.add(code)
        self.option('HALF', .5)
        self.option('AUDIT', 0)
        group = self.group(required_count=2)
        for i, value in enumerate([.1, 2.4, 3]):
            self.option('OPT' + str(i), value, group)
        self.a1.action_confirm()
        p = self.limits(18, 18)
        p.action_validate()
        self.assertEqual(p.status, 'valid')
        example = self.a1._feasibility(18, 18)['example_ids']
        self.assertEqual(self.check(example)['total'], 18)
        self.assertEqual(len(set(example)), 8)
        self.assertEqual(self.a1._feasibility(15.7, 15.7)['feasible'], False)

    def test_p13_17_18_19_20_21_T40(self):
        for code in ('CS101', 'MAT101', 'DB101', 'LAB101'):
            self.add(code)
        base = self.a1.line_ids.ids
        groups = [self.group(code=code) for code in ('A', 'B')]
        options = [[self.option(g.code + str(v), v, g).id for v in (1, 3, 5, 7)] for g in groups]
        self.a1.action_confirm()
        p = self.limits()
        p.action_validate()
        for total, i, j in [(16, 0, 0), (18, 0, 1), (20, 1, 1), (24, 2, 2), (26, 2, 3)]:
            result = self.check(base + [options[0][i], options[1][j]])
            self.assertEqual((result['total'], result['shortage'], result['excess']),
                             (total, max(18-total, 0), max(total-24, 0)))
            self.assertEqual(result['code'], {16: 'BELOW_MINIMUM', 26: 'ABOVE_MAXIMUM'}.get(total, 'WITHIN_LIMIT'))
            self.assertEqual(result['valid'], 18 <= total <= 24)

    def test_p13_22_23_24(self):
        self.curriculum().action_confirm()
        self.limits().action_validate()
        base, opts = self.a1._mandatory().ids, self.a1.group_ids.line_ids.ids
        self.assertEqual(self.check(base + opts)['code'], 'INVALID_ELECTIVES')
        self.assertEqual(self.check(base[1:] + opts[:1])['code'], 'INCOMPLETE_COMPULSORY')
        self.assertEqual(self.check(base + opts[:1] * 2)['code'], 'DUPLICATE_SUBJECT')
        self.assertEqual(self.check(base + [-1])['code'], 'INELIGIBLE_SUBJECT')

    def test_p13_26_27_39(self):
        self.curriculum().action_confirm()
        p = self.limits()
        p.action_validate()
        with self.assertRaises(ValidationError):
            self.limits()
        with self.assertRaises(ValidationError):
            p.write(dict(minimum=19))
        act = p.action_revision()
        wizard = p.env[act['res_model']].with_context(**act['context'])
        with self.assertRaises(ValidationError):
            wizard.create(dict(date_from=self.cutover, reason=' ')).action_confirm()
        d = self.policies.browse(wizard.create(dict(date_from=self.cutover, reason='New semester loads')).action_confirm()['res_id'])
        d.write(dict(minimum=20, maximum=20))
        self.assertEqual(p.status, 'valid')
        d.action_validate()
        self.assertEqual((p.status, p.minimum, p.maximum, d.version, d.previous_id), ('superseded', 18, 24, 2, p))
        self.assertEqual(p._applicable(self.first, self.day), p)
        self.assertEqual(p._applicable(self.first, self.cutover), d)

    def test_p13_28_29_38(self):
        line = self.add()
        self.a1.action_confirm()
        p = self.limits(4, 4)
        p.action_validate()
        line._change(self.assign(self.n), self.day, 'Faculty rotation')
        self.assertEqual(p.status, 'valid')
        line.subject_id.write(dict(credits=5, change_reason='Revised credit value'))
        self.assertEqual(self.check(line.ids)['total'], 4)
        new = self.alloc.browse(self.a1._revise(self.cutover, 'New credit allocation')['res_id'])
        new.action_confirm()
        self.assertEqual(p.status, 'review')
        self.assertEqual(self.check(line.ids)['total'], 4)
        self.assertEqual(self.check(line.ids, self.cutover)['code'], 'STALE_ALLOCATION')
        self.assertEqual(self.check(new.line_ids.ids, self.cutover, new)['code'], 'INVALID_POLICY')
        self.assertEqual(line.credits, 4)

    def test_p13_31_32_33_34_35(self):
        p = self.limits()
        for user in (self.head, self.principal, self.k.user_id, self.portal, self.admin):
            row = p.with_user(user)
            self.assertEqual(row.has_access('read'), user in (self.head, self.principal))
            with self.assertRaises(AccessError):
                row.write(dict(minimum=15))
            with self.assertRaises(AccessError):
                row.action_validate()
        foreign = p.with_context(allowed_company_ids=[self.b.id, self.a.id])
        self.assertFalse(foreign.search([]))
        self.assertFalse(foreign.has_access('read'))
        self.grants.search([('user_id', '=', self.reg.id), ('company_id', '=', self.a.id)])._revoke('Reassigned duties')
        with self.assertRaises(AccessError):
            p.action_validate()

    def test_p13_43_scale(self):
        choices = reachable(((i, (i % 9 + 1) * 25) for i in range(120)), 12)
        self.assertEqual((min(choices), max(choices)), (300, 2700))
        result = combine({0: ()}, [choices] * 4)
        self.assertEqual(len(result), 385)
        self.assertEqual(len(set(choices[1200])), 12)

    def test_credit_form_and_cancellation(self):
        self.curriculum().action_confirm()
        form = Form(self.policies)
        form.semester_id = self.first
        form.minimum, form.maximum = 18, 24
        p = form.save()
        self.assertEqual((p.year_id, p.department_id, p.batch_id), (self.year, self.cs, self.batch))
        p.action_validate()
        self.a1._cancel('Academic calendar cancelled')
        self.assertEqual(p.status, 'review')
        self.assertEqual(self.check([])['code'], 'MISSING_ALLOCATION')
        self.assertEqual(p.approved_ids, self.a1)

    def test_compatible_revision(self):
        line = self.add()
        self.a1.action_confirm()
        p = self.limits(4, 5)
        p.action_validate()
        line.subject_id.write(dict(credits=5, change_reason='Extended weekly schedule'))
        new = self.alloc.browse(self.a1._revise(self.cutover, 'Revised schedule')['res_id'])
        new.action_confirm()
        self.assertEqual(p.status, 'valid')
        self.assertEqual(self.check(line.ids)['total'], 4)
        self.assertEqual(self.check(new.line_ids.ids, self.cutover, new)['total'], 5)
