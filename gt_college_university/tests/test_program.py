from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user


class ProgramCase(TransactionCase):
    """P08-31 and P08-44 also run against the disposable Prompt 07 database.
    P08-45 is the complete module suite.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sunrise = 'Sunrise College of Commerce & Technology'
        if cls.env.ref('gt_college_university.demo_sunrise', False):
            sunrise += ' (test)'
        cls.a, cls.b = cls.env['res.company'].create([
            dict(name=sunrise), dict(name='Riverbank College')])
        ids = [cls.a.id, cls.b.id]

        def user(login, group='user'):
            return new_test_user(cls.env, login='p08_' + login, groups='base.group_' + group,
                                 company_id=ids[0], company_ids=[(6, 0, ids)])

        cls.admin, cls.reg, cls.head = user('admin', 'system'), user('registrar'), user('hod')
        cls.officer, cls.portal, cls.principal = user('officer'), user('student', 'portal'), user('principal')
        cls.grants = cls.env['gt.cu.assignment'].with_user(cls.admin).with_context(allowed_company_ids=ids)
        for company in ids:
            cls.grants.create(dict(user_id=cls.reg.id, role='registrar', company_id=company))
        cls.grants.create(dict(user_id=cls.principal.id, role='principal'))
        cls.programs = cls.grants.with_user(cls.reg).env['gt.cu.program']
        cls.other = cls.programs.with_context(allowed_company_ids=ids[::-1])
        cls.cs, cls.com, cls.mgt = cls.programs.env['gt.cu.department'].create([
            dict(name=name, code=code) for name, code in [
                ('Computer Science', 'CS'), ('Commerce', 'COM'), ('Management', 'MGT')]])
        cls.river = cls.other.env['gt.cu.department'].create(dict(name='Computer Science', code='CS'))
        for dept in (cls.cs, cls.com, cls.mgt, cls.river):
            dept.action_activate()
        cls.grants.create(dict(user_id=cls.head.id, role='hod', department_id=cls.cs.id))
        action = cls.cs.action_assign()
        cls.cs.env[action['res_model']].with_context(**action['context']).create(
            dict(user_id=cls.head.id)).action_confirm()
        cls.data = dict(name='Bachelor of Computer Applications', code='BCA', department_id=cls.cs.id,
                        level='undergraduate', duration=3, duration_unit='years', total_semesters=6,
                        required_credits=120, medium='English', mode='full', admissions_enabled=True)
        cls.bca = cls.programs.create(cls.data)
        cls.foreign = cls.other.create(dict(cls.data, department_id=cls.river.id, duration=4,
                                            total_semesters=8, required_credits=160))
        cls.foreign.action_activate()
        cls.mca, cls.bcom, cls.mcom, cls.bba, cls.mba, cls.cca = cls.programs.create([
            dict(cls.data, code=code, name=name, department_id=dept.id, duration=duration,
                 duration_unit='months' if semesters == 1 else 'years', total_semesters=semesters,
                 required_credits=credits, level=level)
            for code, name, dept, duration, semesters, credits, level in [
                ('MCA', 'Master of Computer Applications', cls.cs, 2, 4, 80, 'postgraduate'),
                ('BCOM', 'Bachelor of Commerce', cls.com, 3, 6, 120, 'undergraduate'),
                ('MCOM', 'Master of Commerce', cls.com, 2, 4, 80, 'postgraduate'),
                ('BBA', 'Bachelor of Business Administration', cls.mgt, 3, 6, 120, 'undergraduate'),
                ('MBA', 'Master of Business Administration', cls.mgt, 2, 4, 80, 'postgraduate'),
                ('CCA', 'Certificate in Computer Applications', cls.cs, 6, 1, 20, 'certificate')]])
        cls.year = cls.programs.env['gt.cu.academic.year'].create(dict(
            name='2026-27', code='AY26', start_date='2026-07-01', end_date='2027-06-30'))
        cls.year.action_open()
        cls.sessions = cls.programs.env['gt.cu.admission.session']
        cls.window = dict(name='BCA Regular Admission 2026', code='BCA-REG-2026', year_id=cls.year.id,
                          opens_at='2026-05-01 00:00:00', closes_at='2026-06-30 23:59:59')


class TestProgram(ProgramCase):
    def session(self):
        self.bca.action_activate()
        return self.sessions.create(dict(self.window, program_id=self.bca.id))

    def test_p08_01(self):
        self.assertEqual(self.bca.display_name, '[BCA] Bachelor of Computer Applications')

    def test_p08_02(self):
        self.assertEqual(self.mca.level, 'postgraduate')

    def test_p08_03(self):
        self.cca.action_activate()
        self.assertEqual((self.cca.duration_months, self.cca.total_semesters), (6, 1))

    def test_p08_04(self):
        self.assertEqual(self.bca.company_id, self.a)

    def test_p08_05(self):
        with self.assertRaises(ValidationError):
            self.programs.create(dict(self.data, name=' ', code='X'))

    def test_p08_06(self):
        with self.assertRaises(ValidationError):
            self.bca.code = '# #'

    def test_p08_07(self):
        for archived in (False, True):
            if archived:
                self.bca.action_archive()
            with self.assertRaisesRegex(ValidationError, 'unique'):
                self.programs.create(dict(self.data, code=' bca '))

    def test_p08_08(self):
        self.bca.code = ' b.ca '
        self.assertEqual(self.bca.code, 'B.CA')

    def test_p08_09(self):
        self.assertEqual(self.bca.code, self.foreign.code)
        self.assertNotEqual(self.bca.id, self.foreign.id)

    def test_p08_10(self):
        self.assertFalse(self.bca.admissions_ready)
        with self.assertRaises(ValidationError):
            self.sessions.create(dict(self.window, program_id=self.bca.id))

    def test_p08_11(self):
        self.bca.duration = 0
        with self.assertRaisesRegex(ValidationError, 'duration'):
            self.bca.action_activate()

    def test_p08_12(self):
        with self.assertRaises(ValidationError):
            self.bca.duration = -1

    def test_p08_13_t27(self):
        self.assertEqual(self.cs.hod_id, self.head)
        self.bca.total_semesters = 0
        with self.assertRaisesRegex(ValidationError, 'valid number of semesters'):
            self.bca.action_activate()
        self.assertEqual(self.bca.state, 'draft')
        self.bca.total_semesters = 6
        self.bca.action_activate()
        p = self.bca
        self.assertEqual((p.state, p.company_id, p.department_id, p.duration_months, p.total_semesters,
                          p.required_credits, p.average_credits), ('active', self.a, self.cs, 36, 6, 120, 20))
        self.assertTrue(p.history_count)
        self.assertIn(p, self.programs.search(self.cs.action_programs()['domain']))

    def test_p08_14(self):
        with self.assertRaises(ValidationError):
            self.bca.total_semesters = -1

    def test_p08_15(self):
        for value in (1.5, '2.4', True):
            with self.assertRaises(ValidationError):
                self.bca.write({'total_semesters': value})

    def test_p08_16(self):
        for value in (-1, 'NaN', 1.111):
            with self.assertRaises(ValidationError):
                self.bca.write({'required_credits': value})
        self.bca.required_credits = 0
        with self.assertRaises(ValidationError):
            self.bca.action_activate()

    def test_p08_17(self):
        self.assertEqual(self.bca.average_credits, 20)
        self.bca.action_activate()
        original = self.bca._batch_requirements('2026-07-01', 'approved-reference')
        self.bca.write(dict(duration=4, total_semesters=8, required_credits=160,
                            change_reason='Approved for the next intake'))
        self.assertEqual((original['duration_months'], original['total_semesters'],
                          original['required_credits']), (36, 6, 120))

    def test_p08_18(self):
        self.assertEqual(self.mca.average_credits, 20)

    def test_p08_19(self):
        self.assertEqual(self.bca.duration_months, 36)
        self.bca.write(dict(duration=36, duration_unit='months'))
        self.assertEqual(self.bca.duration_months, 36)

    def test_p08_20(self):
        self.bca.required_credits = 120.5
        self.bca.action_activate()
        self.assertAlmostEqual(self.bca.average_credits, 20.08, places=2)

    def test_p08_21(self):
        self.assertEqual(self.bca.action_department()['res_id'], self.cs.id)

    def test_p08_22(self):
        self.cs._put(active=False)
        with self.assertRaises(ValidationError):
            self.bca.action_activate()

    def test_p08_23(self):
        with self.assertRaises(AccessError):
            self.bca.department_id = self.river

    def test_p08_24(self):
        action = self.cs.action_programs()
        self.assertEqual(action['context']['default_department_id'], self.cs.id)
        self.assertEqual(self.cs.program_count, 3)
        self.assertEqual(set(self.programs.search(action['domain']).ids), {self.bca.id, self.mca.id, self.cca.id})

    def test_p08_25(self):
        self.assertEqual(self.bca.hod_id, self.head)
        self.assertEqual(self.cs.with_user(self.head).program_count, 3)

    def test_p08_26(self):
        self.bcom.action_activate()
        with self.assertRaisesRegex(ValidationError, 'programs'):
            self.com.action_archive()

    def test_p08_27(self):
        row = self.session()
        self.assertEqual(row.department_id, self.cs)
        self.bcom.action_activate()
        row.program_id = self.bcom
        self.assertEqual(row.department_id, self.com)
        row.action_open()
        with self.assertRaises(ValidationError):
            row.program_id = self.bca

    def test_p08_28(self):
        row = self.sessions.create(self.window)
        self.assertFalse(row.application_availability()['allowed'])
        with self.assertRaisesRegex(ValidationError, 'select an academic program'):
            row.action_open()

    def test_p08_29(self):
        row = self.session()
        self.bca.action_archive()
        with self.assertRaises(ValidationError):
            row.action_open()
        self.assertFalse(row.application_availability()['allowed'])

    def test_p08_30(self):
        with self.assertRaises(AccessError):
            self.sessions.create(dict(self.window, program_id=self.foreign.id))

    def test_p08_31(self):
        row = self.sessions.create(self.window)
        row._put(status='open')
        self.bca.action_activate()
        row.program_id = self.bca
        self.assertEqual((row.code, row.status, row.program_id), ('BCA-REG-2026', 'open', self.bca))

    def test_p08_32(self):
        row = self.session()
        row.action_open()
        with patch.object(fields.Datetime, 'now', return_value=row.closes_at):
            self.assertTrue(row.application_availability()['allowed'])
            self.bca.admissions_enabled = False
            self.assertFalse(row.application_availability()['allowed'])
        self.assertEqual(row._decision(fields.Datetime.to_datetime('2026-07-01')), 'unconfigured')
        self.bca.admissions_enabled = True
        self.assertEqual(row._decision(fields.Datetime.to_datetime('2026-07-01')), 'expired')

    def test_p08_33(self):
        self.bca.action_activate()
        self.assertTrue(self.bca.can_manage)
        self.assertTrue(self.bca.admissions_ready)

    def test_p08_34(self):
        programs = self.programs.with_user(self.head)
        self.assertEqual(programs.search([]).department_id, self.cs)
        self.assertEqual(programs.search([('department_id.hod_id', '=', self.head.id)]), programs.search([]))
        with self.assertRaises(AccessError):
            self.bca.with_user(self.head).read(['administrative_notes'])

    def test_p08_35(self):
        row = self.session()
        row.action_open()
        intake = self.programs.env['gt.cu.intake'].create(dict(name='BCA', code='BCA', capacity=20,
            program_id=self.bca.id, session_id=row.id, cohort='2026', version='1',
            start_date='2026-05-01', end_date='2026-06-30'))
        self.grants.create(dict(user_id=self.officer.id, role='admissions', intake_id=intake.id))
        programs = self.programs.with_user(self.officer)
        self.assertEqual(programs.search([]), self.bca)
        self.bca.admissions_enabled = False
        self.assertFalse(programs.search([]))

    def test_p08_36(self):
        self.assertEqual(self.programs.with_user(self.principal).search_count([]), 7)
        for user in (self.principal, self.head):
            self.assertNotIn('administrative_notes', self.programs.with_user(user).fields_get())
            self.bca.with_user(user).read(['name', 'level', 'can_manage', 'session_count', 'hod_id'])
        for actor in (self.head, self.principal, self.admin):
            with self.assertRaises(AccessError):
                self.bca.with_user(actor).required_credits = 999

    def test_p08_37(self):
        for actor in (self.portal, self.env.ref('base.public_user')):
            self.assertFalse(self.env['gt.cu.program'].with_user(actor).with_context(allowed_company_ids=[actor.company_id.id]).has_access('create'))

    def test_p08_38(self):
        self.assertEqual((self.bca.required_credits, self.foreign.required_credits), (120, 160))

    def test_p08_39(self):
        self.assertEqual(self.other.search([]), self.foreign)
        self.assertEqual(self.other.default_get(['company_id'])['company_id'], self.b.id)

    def test_p08_40(self):
        self.bca.required_credits = 131
        self.assertEqual(self.foreign.required_credits, 160)

    def test_p08_41(self):
        self.bca.action_activate()
        with self.assertRaises(ValidationError):
            self.bca.required_credits = 160
        reason = 'Revised academic structure approved for future student intakes.'
        self.bca.write(dict(duration=4, total_semesters=8, required_credits=160, change_reason=reason))
        events = self.programs.env['gt.cu.history'].search(self.bca.action_history()['domain'])
        self.assertEqual(events[0].reason, reason)
        lines = {line.field_name: (line.previous, line.updated) for line in events[0].line_ids}
        self.assertEqual(lines['required_credits'], ('120.0', '160.0'))
        self.assertEqual(lines['duration'], ('3', '4'))
        self.assertEqual(lines['total_semesters'], ('6', '8'))
        self.bca.required_credits = 160
        self.assertEqual(self.bca.history_count, len(events))
        with patch.object(type(self.bca), '_record_event', side_effect=ValidationError('history unavailable')):
            with self.assertRaises(ValidationError):
                self.bca.write(dict(required_credits=161, change_reason=reason))
        self.assertEqual(self.bca.required_credits, 160)

    def test_p08_42(self):
        row = self.session()
        row.action_open()
        with self.assertRaisesRegex(ValidationError, 'Close open'):
            self.bca.action_archive()
        row._close()
        self.bca.action_archive()
        self.assertEqual(row.program_id, self.bca)
        self.bca.action_unarchive()
        self.assertEqual((row.status, self.bca.required_credits), ('closed', 120))

    def test_p08_43(self):
        self.bca.action_activate()
        count = self.bca.history_count
        with self.assertRaises(ValidationError):
            self.bca.action_activate()
        self.assertEqual(self.bca.history_count, count)
