from datetime import date, timedelta
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user

from ..models import roles

TODAY = date(2026, 6, 30)
NEXT = TODAY + timedelta(days=1)
START = date(2025, 7, 1)


class TestDepartment(TransactionCase):
    """P07-01 to P07-39. P07-40 is the complete install and upgrade run."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        clock = patch.object(roles, 'utc_today', return_value=TODAY)
        cls.clock = clock.start()
        cls.addClassCleanup(clock.stop)
        cls.a, cls.b = cls.env['res.company'].create([
            dict(name='Sunrise College of Commerce & Technology'), dict(name='Riverbank College')])
        companies = [cls.a.id, cls.b.id]

        def user(name, group='user', ids=companies):
            return new_test_user(cls.env, login='p07_' + name, name=name, groups='base.group_' + group,
                                 company_id=ids[0], company_ids=[(6, 0, ids)])

        cls.admin, cls.reg = user('Administrator', 'system'), user('Registrar')
        cls.portal = user('Student', 'portal', companies[:1])
        cls.anita, cls.rakesh, cls.neha, cls.kiran = [
            user('Dr. ' + n) for n in ('Anita Shah', 'Rakesh Patel', 'Neha Joshi', 'Kiran Patel')]
        cls.rahul = user('Dr. Rahul Mehta', ids=companies[1:])
        cls.prof, cls.inactive, cls.past = user('Professor'), user('Inactive'), user('Expired')
        cls.manager, cls.principal = user('Management'), user('Principal')
        cls.grants = cls.env['gt.cu.assignment'].with_user(cls.admin).with_context(allowed_company_ids=companies)

        def grant(actor, role='hod', company=cls.a, end=False):
            return cls.grants.create(dict(user_id=actor.id, company_id=company.id, role=role,
                                          date_from=START, date_to=end))

        for company in (cls.a, cls.b):
            grant(cls.reg, 'registrar', company)
        cls.anita_role = grant(cls.anita)
        for actor in (cls.rakesh, cls.neha, cls.kiran, cls.inactive):
            grant(actor)
        grant(cls.rahul, company=cls.b)
        grant(cls.past, end=START)
        grant(cls.prof, 'faculty')
        grant(cls.manager, 'management')
        grant(cls.principal, 'principal')
        grant(cls.anita, 'faculty')
        grant(cls.anita, 'faculty', cls.b)
        cls.inactive.active = False
        cls.depts = cls.grants.with_user(cls.reg).env['gt.cu.department']
        cls.other = cls.depts.with_context(allowed_company_ids=companies[::-1])
        cls.cs, cls.com, cls.mgt, cls.math, cls.art = cls.depts.create([
            dict(name=name, code=code, short_name=code, established_year=str(year), office=office,
                 email=email + '@sunrise.example')
            for name, code, year, office, email in [
                ('Computer Science', 'CS', 2010, 'Block A, Room 101', 'cs'),
                ('Commerce', 'COM', 2011, 'Block B, Room 201', 'commerce'),
                ('Management', 'MGT', 2013, 'Block C, Room 301', 'management'),
                ('Mathematics', 'MATH', 2012, False, 'mathematics'), ('Arts', 'ART', 2015, False, 'arts')]])
        cls.river = cls.other.create(dict(name='Computer Science', code='CS', established_year='2015',
                                          email='cs@riverbank.example'))
        for dept, head in ((cls.cs, cls.anita), (cls.com, cls.rakesh), (cls.mgt, cls.neha),
                           (cls.math, None), (cls.river, cls.rahul)):
            dept.action_activate()
            if head:
                cls.wizard(dept, head, date_from=START).action_confirm()

    @staticmethod
    def wizard(dept, head=None, mode='assign', **kw):
        action = getattr(dept, 'action_' + mode)()
        return dept.env[action['res_model']].with_context(**action['context']).create(
            dict(user_id=head.id if head else False, **kw))

    def replace(self, **kw):
        return self.wizard(self.cs, self.kiran, 'change', reason='Rotation', **kw).action_confirm()

    def advance(self):
        self.clock.return_value = NEXT
        self.addCleanup(setattr, self.clock, 'return_value', TODAY)
        self.env.invalidate_all()

    def test_p07_01_create(self):
        self.assertEqual(self.cs.display_name, '[CS] Computer Science')
        self.assertEqual(self.depts.create(dict(name='गणित', code='G')).name, 'गणित')

    def test_p07_02_default(self):
        self.assertEqual(self.river.company_id, self.b)

    def test_p07_03_name(self):
        with self.assertRaises(ValidationError):
            self.depts.create(dict(name='  ', code='X'))

    def test_p07_04_code(self):
        with self.assertRaises(ValidationError):
            self.depts.create(dict(name='Science', code='  '))

    def test_p07_05_unique(self):
        with self.assertRaises(ValidationError):
            self.depts.create(dict(name='Studies', code=' cs '))

    def test_p07_06_company(self):
        self.assertEqual(self.cs.code, self.river.code)
        self.assertNotEqual(self.cs.company_id, self.river.company_id)

    def test_p07_07_case(self):
        self.math.code = 'mat'
        self.assertEqual(self.math.code, 'MAT')

    def test_p07_08_strip(self):
        self.art.code = ' AR '
        self.assertEqual(self.art.code, 'AR')

    def test_p07_09_year(self):
        for vals in (dict(established_year='2027'), dict(established_year='xx'), dict(email='bad')):
            with self.assertRaises(ValidationError):
                self.cs.write(vals)

    def test_p07_10_activate(self):
        with self.assertRaises(ValidationError):
            self.art.action_assign()
        with self.assertRaises(ValidationError):
            self.art.env['gt.cu.program'].create(dict(name='Draft link', code='DL', department_id=self.art.id))
        self.art.action_activate()
        self.assertEqual(self.art.state, 'active')
        with self.assertRaises(ValidationError):
            self.art.action_activate()

    def test_p07_11_appoint(self):
        self.wizard(self.math, self.anita).action_confirm()
        self.assertEqual(self.depts.with_user(self.anita).search([]), self.cs | self.math)

    def test_p07_12_display(self):
        self.assertEqual(self.cs.hod_id, self.anita)
        self.assertEqual(self.depts.search([('hod_id', '=', self.anita.id)]), self.cs)
        self.assertEqual(len(self.depts._read_group([], ['hod_id'], ['__count'])), 4)

    def test_p07_13_inactive(self):
        with self.assertRaises(ValidationError):
            self.wizard(self.math, self.inactive).action_confirm()
        self.anita.active = False
        self.assertFalse(self.cs.hod_id)

    def test_p07_14_membership(self):
        with self.assertRaises(ValidationError):
            self.wizard(self.math, self.rahul).action_confirm()

    def test_p07_15_eligibility(self):
        for user in (self.prof, self.past):
            with self.assertRaises(ValidationError):
                self.wizard(self.math, user).action_confirm()

    def test_p07_16_dates(self):
        with self.assertRaises(ValidationError):
            self.wizard(self.math, self.kiran, date_from=NEXT, date_to=TODAY).action_confirm()

    def test_p07_17_overlap(self):
        with self.assertRaises(ValidationError):
            self.wizard(self.cs, self.kiran).action_confirm()
        self.wizard(self.math, self.kiran, date_from=NEXT).action_confirm()
        with self.assertRaises(ValidationError):
            self.wizard(self.math, self.anita, date_to=NEXT).action_confirm()

    def test_p07_18_future(self):
        self.wizard(self.math, self.kiran, date_from=NEXT).action_confirm()
        self.assertFalse(self.math.with_user(self.kiran).has_access('read'))
        with self.assertRaises(ValidationError):
            self.math.action_archive()
        action = self.math.appointment_ids.action_cancel()
        self.math.env[action['res_model']].with_context(**action['context']).create(
            dict(reason='Withdrawn')).action_confirm()
        self.assertEqual(self.math.appointment_ids.status, 'cancelled')

    def test_p07_19_expiry(self):
        self.wizard(self.math, self.kiran, date_to=TODAY).action_confirm()
        self.advance()
        self.assertFalse(self.math.with_user(self.kiran).has_access('read'))

    def test_p07_20_repeat(self):
        wizard = self.wizard(self.math, self.kiran)
        wizard.action_confirm()
        with self.assertRaises(ValidationError):
            wizard.action_confirm()
        self.assertEqual(self.math.hod_count, 1)

    def test_p07_21_change(self):
        self.replace()
        self.assertEqual(self.cs.hod_id, self.kiran)
        self.assertFalse(self.cs.with_user(self.anita).has_access('read'))

    def test_p07_22_history(self):
        old = self.cs.appointment_ids
        self.replace()
        action = old.action_correct()
        old.env[action['res_model']].with_context(**action['context']).create(
            dict(reason='Minutes amended', notes='The original meeting was held in June.')).action_confirm()
        event = old.env['gt.cu.history'].search(self.cs._history_domain(), limit=1)
        self.assertEqual((event.action, event.reference), ('corrected', old.name))
        self.assertEqual(old.user_id, self.anita)
        self.assertEqual(old.date_to, TODAY - timedelta(days=1))
        self.assertEqual((self.cs.appointment_ids - old).previous_id, old)
        with self.assertRaises(AccessError):
            old.write(dict(user_id=self.kiran.id))

    def test_p07_23_other_roles(self):
        self.replace()
        self.assertIn('faculty', self.grants.with_user(self.anita)._current().mapped('role'))

    def test_p07_24_reason(self):
        with self.assertRaises(ValidationError):
            self.wizard(self.cs, self.kiran, 'change', reason='  ').action_confirm()
        self.assertEqual(self.cs.hod_id, self.anita)

    def test_p07_25_discard(self):
        self.wizard(self.cs, self.kiran, 'change')
        self.assertEqual(self.cs.hod_count, 1)
        self.assertFalse(self.cs.appointment_ids.date_to)

    def test_p07_26_rotation(self):
        self.replace(date_from=NEXT)
        self.assertEqual(self.cs.hod_id, self.anita)
        self.assertEqual(self.cs.hod_end, TODAY)
        self.advance()
        self.assertEqual(self.cs.hod_id, self.kiran)
        self.assertTrue(self.cs.with_user(self.kiran).has_access('read'))

    def test_p07_27_end(self):
        with self.assertRaises(ValidationError):
            self.wizard(self.cs, mode='end', date_to=START).action_confirm()
        self.wizard(self.cs, mode='end', date_to=START, reason='Resigned').action_confirm()
        self.assertEqual(self.cs.hod_status, 'vacant')
        self.assertEqual(self.cs.appointment_ids.ended_by, self.reg)

    def test_p07_28_registrar(self):
        self.math.write(dict(administrative_notes='Restricted'))
        program = self.math.env['gt.cu.program'].create(dict(name='Linked', code='LK', department_id=self.math.id))
        with self.assertRaises(ValidationError):
            self.math.action_archive()
        program.action_archive()
        self.math.action_archive()
        with self.assertRaises(ValidationError):
            program.action_unarchive()
        for user in (self.manager, self.principal, self.admin):
            row = self.math.with_user(user)
            row.check_access('read')
            with self.assertRaises(AccessError):
                row.action_assign()
            with self.assertRaises(AccessError):
                row.read(['administrative_notes'])

    def test_p07_29_assigned(self):
        self.assertEqual(self.depts.with_user(self.anita).search([]), self.cs)
        self.anita_role._revoke('Leaving')
        self.assertFalse(self.depts.with_user(self.anita).search([]))
        self.assertFalse(self.cs.hod_id)
        self.assertEqual(self.cs.appointment_ids.status, 'suspended')

    def test_p07_30_other(self):
        with self.assertRaises(AccessError):
            self.cs.with_user(self.neha).write(dict(name='Other'))

    def test_p07_31_professor(self):
        with self.assertRaises(AccessError):
            self.math.with_user(self.prof).action_assign()

    def test_p07_32_public(self):
        for actor in (self.portal, self.env.ref('base.public_user')):
            self.assertFalse(self.depts.with_user(actor).with_context(allowed_company_ids=[actor.company_id.id]).has_access('create'))

    def test_p07_33_isolation(self):
        self.assertNotIn(self.river, self.depts.search([]))
        with self.assertRaises((AccessError, ValidationError)):
            self.cs.write(dict(company_id=self.b.id))

    def test_p07_34_switch(self):
        self.assertEqual(self.other.search([]), self.river)
        self.assertEqual(self.river.hod_id, self.rahul)
        # A shared prefetch set can span companies during maintenance and upgrades.
        records = self.env['gt.cu.department'].browse([self.cs.id, self.river.id])
        records.invalidate_recordset(['hod_id'])
        self.assertEqual([r.with_company(r.company_id).hod_id for r in records], [self.anita, self.rahul])

    def test_p07_35_distinct(self):
        self.assertFalse(self.other.with_user(self.anita).search([]))
        self.assertEqual(self.depts.with_user(self.anita).search([]), self.cs)

    def test_p07_36_archive(self):
        with self.assertRaises(ValidationError):
            self.cs.action_archive()
        self.test_p07_27_end()
        year = self.cs.env['gt.cu.academic.year'].create(dict(
            name='2025', code='AY25', start_date='2025-01-01', end_date='2025-12-31'))
        year.action_open()
        year._close('Completed')
        self.cs.action_archive()
        self.assertEqual(self.cs.appointment_ids.user_id, self.anita)
        with self.assertRaises(ValidationError):
            self.depts.create(dict(name='Other', code='CS'))
        with self.assertRaises(AccessError):
            self.cs.unlink()

    def test_p07_37_restore(self):
        self.test_p07_36_archive()
        self.cs.action_unarchive()
        self.assertFalse(self.cs.hod_id)
        self.assertEqual(self.cs.hod_count, 1)

    def test_p07_38_activity(self):
        self.replace()
        events = self.cs.env['gt.cu.history'].search(self.cs.action_history()['domain'])
        self.assertEqual(events.mapped('action'), ['changed', 'appointed', 'activated', 'created'])
        self.assertEqual(events[0].reason, 'Rotation')
        with patch.object(type(self.cs), '_record_event', side_effect=ValidationError('audit')):
            with self.assertRaises(ValidationError):
                self.wizard(self.cs, self.neha, 'change', reason='Test').action_confirm()
        self.assertEqual(self.cs.hod_id, self.kiran)

    def test_p07_39_counts(self):
        self.replace()
        self.assertEqual(self.cs.hod_count, 2)
        self.assertEqual(self.cs.with_user(self.kiran).hod_count, 1)
        self.assertEqual(self.cs.with_user(self.kiran).history_count, 0)
        self.assertEqual(self.cs.history_count, 4)

