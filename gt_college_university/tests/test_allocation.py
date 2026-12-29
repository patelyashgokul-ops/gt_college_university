from datetime import date
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError

from .test_faculty import FacultyCase
from .test_subject import DEMO


class AllocationCase(FacultyCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.alloc = cls.teaching.env['gt.cu.allocation']
        cls.lines = cls.teaching.env['gt.cu.allocation.line']
        cls.groups = cls.teaching.env['gt.cu.elective']
        cls.subjects = {}
        for code, name, kind, value in DEMO:
            s = cls.teaching.env['gt.cu.subject'].create(dict(
                code=code, name=name, subject_type=kind, credits=value, department_id=cls.cs.id))
            s.action_activate()
            cls.subjects[code] = s

    def setUp(self):
        super().setUp()
        self.a1 = self.alloc.create(dict(semester_id=self.first.id))
        self.ta = self.assign(term=self.first)

    def add(self, code='MAT101', **kw):
        return self.lines.create(dict(dict(subject_id=self.subjects[code].id, allocation_id=self.a1.id,
                                           assignment_id=self.ta.id), **kw))

    def group(self, **kw):
        return self.groups.create(dict(dict(name='Skills', code='ELEC01', allocation_id=self.a1.id), **kw))

    def curriculum(self):
        g = self.group()
        for code in self.subjects:
            if code in ('WEB101', 'MM101'):
                self.add(code, requirement='elective', group_id=g.id)
            else:
                self.add(code)
        return self.a1


class TestAllocation(AllocationCase):
    def test_p12_01_02(self):
        a = self.a1
        self.assertEqual((a.status, a.company_id, a.department_id, a.program_id, a.year_id, a.batch_id),
                         ('draft', self.a, self.cs, self.bca, self.year, self.batch))
        self.assertTrue(a.name.startswith('ALLOC/'))

    def test_p12_03_05(self):
        self.add()
        with self.assertRaises(ValidationError):
            self.add()
        with self.assertRaises(AccessError):
            self.alloc.create(dict(semester_id=self.first.id, program_id=self.bcom.id, department_id=self.com.id))

    def test_p12_04_06(self):
        foreign = self.river.env['gt.cu.subject'].create(dict(
            code='MAT101', name='Math', department_id=self.river.id, credits=4, subject_type='theory'))
        foreign.action_activate()
        with self.assertRaises(AccessError):
            self.add(subject_id=foreign.id)
        self.subjects['MAT101'].write(dict(active=False))
        with self.assertRaises(ValidationError):
            self.add()

    def test_p12_07_08_09(self):
        for n in (0, -1, 1.5):
            with self.assertRaises(ValidationError):
                self.group(required_count=n)
        g = self.group(required_count=2)
        self.add(requirement='elective', group_id=g.id)
        self.assertEqual(g.available, 1)
        with self.assertRaises(ValidationError):
            self.a1.action_validate()
        with self.assertRaises(ValidationError):
            self.group(code='elec01')

    def test_p12_10_11_12(self):
        g, h = self.group(), self.group(code='B')
        with self.assertRaises(ValidationError):
            self.add(requirement='elective')
        with self.assertRaises(ValidationError):
            self.add(group_id=g.id)
        line = self.add(requirement='elective', group_id=g.id)
        with self.assertRaises(ValidationError):
            self.add(requirement='elective', group_id=h.id)
        line.unlink()
        self.assertFalse(g.available)

    def test_p12_13_14_15_16_17(self):
        self.assertEqual(self.add().faculty_id, self.k)
        wrong = self.assign(self.n, batch=self.second)
        expired = self.assign(self.n, date_to='2026-09-30')
        with patch('odoo.addons.gt_college_university.models.roles.utc_today', return_value=date(2026, 10, 1)):
            for t in (wrong, expired):
                with self.assertRaises(ValidationError):
                    self.add('CS101', assignment_id=t.id)
        future = self.assign(self.arjun, date_from='2026-11-01')
        line = self.add('DB101', assignment_id=future.id, date_from='2026-11-01')
        self.assertIn(future, line.eligible_ids)
        with self.assertRaises(ValidationError):
            line.write(dict(date_from='2026-10-31'))

    def test_p12_18_19_20_23_39(self):
        a = self.curriculum()
        self.assertEqual((a.offered, a.compulsory, a.electives, a.required_electives, a.required_count), (7, 5, 2, 1, 6))
        self.assertEqual((a.offered_credits, a.compulsory_credits, a.minimum, a.maximum, a.missing), (23, 17, 20, 20, 0))
        awards = self.env['gt.cu.credit.award']
        count = awards.search_count([])
        a.action_validate()
        a.action_confirm()
        self.assertEqual(a.confirmed_by, self.head)
        self.assertEqual(len(a.period_ids), 7)
        self.assertEqual(awards.search_count([]), count)

    def test_p12_21(self):
        a = self.curriculum()
        g = a.group_ids
        g.write(dict(required_count=2))
        for code, value in [('X2', 2), ('X4', 4)]:
            s = self.subjects['MAT101'].create(dict(name=code, code=code, credits=value, department_id=self.cs.id,
                                                     subject_type='practical'))
            s.action_activate()
            self.add(subject_id=s.id, group_id=g.id, requirement='elective')
        g.line_ids.filtered(lambda l: l.code == 'MM101').unlink()
        self.assertEqual((g.minimum, g.maximum, a.minimum, a.maximum), (5, 7, 22, 24))

    def test_p12_22_36(self):
        l = self.add(assignment_id=False)
        with self.assertRaises(ValidationError):
            self.a1.action_confirm()
        l.write(dict(assignment_id=self.ta.id))
        count = self.a1.history_count
        with patch.object(type(l), '_period', side_effect=ValidationError('rollback')):
            with self.assertRaises(ValidationError):
                self.a1.action_confirm()
        self.assertEqual((self.a1.status, self.a1.history_count, len(self.a1.period_ids)), ('draft', count, 0))

    def test_p12_24_25_35_37(self):
        l = self.add()
        self.a1.action_confirm()
        count = self.a1.history_count
        self.a1.action_confirm()
        self.assertEqual(self.a1.history_count, count)
        for row in (l, self.a1):
            with self.assertRaises(ValidationError):
                row.write(dict(remarks='changed'))
            with self.assertRaises((AccessError, ValidationError)):
                row.unlink()
        other = self.alloc.create(dict(semester_id=self.first.id))
        self.add(allocation_id=other.id)
        with self.assertRaises(ValidationError):
            other.action_confirm()

    def test_p12_26_27(self):
        l = self.add()
        a = self.a1
        a.action_confirm()
        l.subject_id.write(dict(credits=5, change_reason='New curriculum'))
        self.assertEqual(l.credits, 4)
        start = date(2026, 10, 1)
        draft = self.alloc.browse(a._revise(start, 'Revised content')['res_id'])
        self.assertEqual(draft.line_ids.credits, 5)
        draft.action_confirm()
        self.assertEqual(self.alloc._applicable(self.first, date(2026, 9, 30)), a)
        self.assertEqual(self.alloc._applicable(self.first, start), draft)
        self.assertEqual(l.credits, 4)

    def test_p12_28_29_30(self):
        l = self.add()
        self.a1.action_confirm()
        ta = self.assign(self.n)
        old, new = self.k.user_id, self.n.user_id
        self.assertTrue(l.with_user(old)._can_teach())
        self.assertFalse(l.with_context(allowed_company_ids=self.a.ids).with_user(new)._can_teach())
        l._change(ta, date(2026, 9, 15), 'Faculty rotation')
        self.assertEqual(l.period_ids.filtered(lambda r: r.assignment_id == self.ta).date_to, date(2026, 9, 14))
        self.assertFalse(l.with_user(old)._can_teach())
        self.assertTrue(l.with_context(allowed_company_ids=self.a.ids).with_user(new)._can_teach())

        l._change(self.ta, date(2026, 10, 1), 'Return from leave')
        self.assertEqual(len(l.period_ids), 3)
        self.assertEqual(l.period_ids.filtered(lambda r: r.assignment_id == ta).date_to, date(2026, 9, 30))
        self.assertFalse(l.with_user(old)._can_teach())

    def test_p12_31_32_33(self):
        for user in (self.k.user_id, self.reg, self.admin, self.principal):
            with self.assertRaises(AccessError):
                self.a1.with_user(user).action_confirm()
        self.assertFalse(self.alloc.with_context(allowed_company_ids=self.b.ids).search([]))
        self.other_batch._generate()
        with self.assertRaises(AccessError):
            self.alloc.create(dict(semester_id=self.other_batch.semester_ids[0].id))

    def test_p12_34(self):
        l = self.add()
        self.a1.action_confirm()
        self.grant._revoke('Contract ended')
        self.assertFalse(l.with_user(self.k.user_id)._can_teach())
        with self.assertRaises(AccessError):
            self.env['gt.cu.responsibility'].with_user(self.k.user_id).search([])

    def test_p12_38(self):
        a = self.curriculum()
        for ids in (a._mandatory().ids, a.line_ids.ids):
            with self.assertRaises(ValidationError):
                a._selected_credits(ids)
        self.assertEqual(a._selected_credits((a._mandatory() | a.group_ids.line_ids[:1]).ids), 20)


    def test_p12_40(self):
        line = self.add()
        self.a1.action_confirm()
        for record in (self.cs, self.bca, self.batch, self.first, line.subject_id, self.k, self.ta):
            action = record.action_allocations()
            count = record.env[action['res_model']].search_count(action['domain'])
            self.assertEqual((record.allocation_count, count), (1, 1))
        self.assertEqual(self.ta.with_user(self.k.user_id).allocation_count, 1)
        self.assertEqual(self.k.with_context(allowed_company_ids=self.a.ids).with_user(self.n.user_id).allocation_count, 0)
        with self.assertRaises(AccessError):
            self.k.with_context(allowed_company_ids=self.a.ids).with_user(self.n.user_id).action_allocations()

    def test_cancel_and_access(self):
        line = self.add()
        self.a1.action_confirm()
        self.assertTrue(self.a1.with_user(self.principal).has_access('read'))
        self.assertFalse(self.a1.with_user(self.k.user_id).has_access('read'))
        with self.assertRaises(ValidationError):
            self.a1._cancel(' ')
        self.a1._cancel('Semester postponed')
        self.assertFalse(line.with_user(self.k.user_id)._can_teach())
        self.assertFalse(self.a1.with_user(self.principal).has_access('read'))

    def test_change_wizard_and_approval(self):
        line = self.add()
        other = self.assign(self.n)
        with self.assertRaises(AccessError):
            line.write(dict(credits=10))
        self.a1.action_confirm()
        self.assertEqual(self.a1.with_user(self.principal).assigned, 1)
        action = self.a1.action_change()
        wizard = self.teaching.env[action['res_model']].with_context(**action['context']).create(dict(
            line_id=line.id, assignment_id=other.id, effective='2026-09-16', reason='Staff rotation'))
        self.assertIn(other, wizard.eligible_ids)
        self.assertEqual(wizard.actor_id, self.head)
        wizard.action_apply()
        self.assertEqual(line.assignment_id, other)
        self.assertEqual(line.faculty_id, self.k)
        self.assertEqual(len(line.period_ids), 2)

    def test_multiple_groups(self):
        a = self.curriculum()
        g = self.group(code='ELEC02')
        option = a.group_ids.line_ids[:1]
        option.write(dict(group_id=g.id))
        self.assertEqual((a.groups_count, a.required_electives, a.minimum, a.maximum), (2, 2, 23, 23))
        with self.assertRaises(ValidationError):
            a._selected_credits((a.line_ids - option).ids)
        self.assertEqual(a._selected_credits(a.line_ids.ids), 23)
        a.action_confirm()
