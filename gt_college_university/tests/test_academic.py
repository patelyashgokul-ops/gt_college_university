from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from PIL import Image
from psycopg2.errors import UniqueViolation

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger

from .fixtures import make_profile


def application_data(intake, partner):
    stream = BytesIO()
    Image.new('RGB', (32, 32), 'blue').save(stream, 'PNG')
    image = BinaryBytes(stream.getvalue(), 'example.png')
    return dict(intake_id=intake.id, partner_id=partner.id, marks='410', maximum='500',
                email='raj@example.com', phone='9999900123', birth_date='2006-01-02',
                prior_exam='Class XII', photo=image, identity_proof=image, evidence=image)


class AcademicCase(TransactionCase):
    """P06-01 through P06-39. P06-40 runs the module suite on install and upgrade."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        a, b = (make_profile(cls.env, flag).company_id for flag in (True, False))
        cls.ids_ab = [a.id, b.id]
        for company in (a, b):
            company.partner_id.tz = 'Asia/Kolkata'

        def user(login, group='user'):
            return new_test_user(cls.env, login='p06' + login, groups='base.group_' + group,
                                 company_id=a.id, company_ids=[(6, 0, cls.ids_ab)], tz='Asia/Kolkata')

        cls.admin, cls.reg, cls.officer = user('admin', 'system'), user('reg'), user('officer')
        cls.grants = cls.env['gt.cu.assignment'].with_user(cls.admin).with_context(allowed_company_ids=cls.ids_ab)
        for company in (a, b):
            cls.grants.create(dict(user_id=cls.reg.id, role='registrar', company_id=company.id))
        cls.years = cls.env['gt.cu.academic.year'].with_user(cls.reg).with_context(
            allowed_company_ids=cls.ids_ab, tz='Asia/Kolkata')
        cls.sessions = cls.years.env['gt.cu.admission.session']
        cls.other = cls.years.with_context(allowed_company_ids=cls.ids_ab[::-1])

        def program(years):
            dept = years.env['gt.cu.department'].create(dict(name='Computing', code='IT'))
            dept.action_activate()
            p = years.env['gt.cu.program'].create(dict(name='Computer Applications', code='BCA', department_id=dept.id,
                level='undergraduate', duration=3, total_semesters=6, required_credits=120, admissions_enabled=True))
            p.action_activate()
            return p

        cls.program, cls.program_b = program(cls.years), program(cls.other)
        cls.data = dict(name='2026–27', code='AY-2026-27', start_date='2026-07-01', end_date='2027-06-30')
        cls.old = cls.years.create(dict(name='2025–26', code='AY-2025-26', start_date='2025-07-01', end_date='2026-06-30'))
        cls.old.action_open()
        cls.old._close()
        cls.year = cls.years.create(cls.data)
        cls.year.action_open()
        cls.year.action_current()
        cls.next = cls.years.create(dict(name='2027–28', code='AY-2027-28', start_date='2027-07-01', end_date='2028-06-30'))
        cls.river = cls.other.create(dict(cls.data, start_date='2026-08-01', end_date='2027-07-31'))
        cls.river.action_open()
        cls.river.action_current()
        cls.values = dict(name='Regular Admission 2026', code='REG-2026', year_id=cls.year.id,
                          program_id=cls.program.id, opens_at='2026-05-01 03:30:00', closes_at='2026-06-30 18:29:00')
        cls.session = cls.sessions.create(cls.values)
        cls.session.action_open()
        cls.extra = cls.sessions.create(dict(cls.values, name='Additional Intake 2026', admission_type='additional',
                                             code='ADD-2026', opens_at='2026-07-01 03:30:00', closes_at='2026-07-15 18:29:00'))
        cls.second = cls.other.env[cls.sessions._name].create(dict(cls.values, year_id=cls.river.id,
            program_id=cls.program_b.id, opens_at='2026-06-01 03:30:00', closes_at='2026-07-31 18:29:00'))
        cls.second.action_open()


class TestAcademic(AcademicCase):
    def wizard(self, row, action, **values):
        ctx = getattr(row, 'action_' + action)()['context']
        return row.env['gt.cu.schedule.wizard'].with_context(**ctx).create(values)

    def decision(self, moment, expected):
        with patch.object(fields.Datetime, 'now', return_value=moment):
            result = self.session.application_availability()
            self.assertEqual(result['code'], expected)
            self.assertEqual(result['allowed'], expected == 'accepting')
            self.assertIn(self.session, self.sessions.search([('availability', '=', expected)]))

    def test_p06_01_create(self):
        self.assertEqual(self.year.company_id.id, self.ids_ab[0])
        self.assertEqual(self.year.create_uid, self.reg)
        with self.assertRaises(ValidationError):
            self.next.name = '  '

    def test_p06_02_duration(self):
        self.assertEqual((self.year.duration, self.next.duration), (365, 366))

    def test_p06_03_invalid(self):
        with self.assertRaises(ValidationError):
            self.next.end_date = '2026-01-01'

    @mute_logger('odoo.sql_db')
    def test_p06_04_unique(self):
        for vals in (dict(code='OTHER'), dict(code=' ay-2026-27 ', start_date='2026-07-02')):
            with self.assertRaises(UniqueViolation):
                self.years.create(dict(self.data, **vals))
        self.assertTrue(self.years.create(dict(self.data, code='PAR', start_date='2026-07-02')))

    def test_p06_05_company(self):
        self.assertEqual(self.year.code, self.river.code)
        self.assertNotEqual(self.year.company_id, self.river.company_id)

    def test_p06_06_normalize(self):
        self.next.code = ' ay-28 '
        self.assertEqual(self.next.code, 'AY-28')

    def test_p06_07_open(self):
        self.next.action_open()
        self.assertEqual(self.next.status, 'open')

    def test_p06_08_close(self):
        self.session._close()
        self.wizard(self.year, 'close').action_confirm()
        self.assertEqual(self.year.status, 'closed')
        self.assertFalse(self.years.current_year())
        with self.assertRaises(ValidationError):
            self.years.current_year(required=True)

    def test_p06_09_reopen(self):
        self.wizard(self.old, 'reopen', reason='Approved').action_confirm()
        self.assertEqual(self.old.status, 'open')
        self.assertEqual(self.old.env['gt.cu.history'].search(self.old._history_domain(), limit=1).reason, 'Approved')

    def test_p06_10_reason(self):
        with self.assertRaises(ValidationError):
            self.old._reopen('  ')
        self.assertEqual(self.old.status, 'closed')

    def test_p06_11_preserve(self):
        self.next.name = 'Later'
        self.assertEqual(self.old.name, '2025–26')
        with self.assertRaises(ValidationError):
            self.old.description = 'Edited'
        with self.assertRaises(AccessError):
            self.year.unlink()

    def test_p06_12_transition(self):
        with self.assertRaises(ValidationError):
            self.next._close()
        with self.assertRaises(AccessError):
            self.next.status = 'open'
        with self.assertRaises(ValidationError):
            self.extra._reopen('Wrong state')

    def test_p06_13_current(self):
        self.assertEqual(self.years.current_year(), self.year)
        self.assertEqual(self.sessions.default_get(['year_id'])['year_id'], self.year.id)

    def test_p06_14_replace(self):
        self.next.action_open()
        self.next.action_current()
        self.assertFalse(self.year.is_current)
        self.assertEqual(self.year.status, 'open')
        self.assertEqual(self.session.year_id, self.year)

    @mute_logger('odoo.sql_db')
    def test_p06_15_unique(self):
        self.next.action_open()
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self.next._put(is_current=True)
        self.assertEqual(self.years.search_count([('is_current', '=', True)]), 1)

    def test_p06_16_independent(self):
        self.next.action_open()
        self.next.action_current()
        self.assertEqual(self.other.current_year(), self.river)

    def test_p06_17_invalid(self):
        self.next.action_archive()
        for year in (self.next, self.old):
            with self.assertRaises(ValidationError):
                year.action_current()
        self.next.action_unarchive()
        self.assertTrue(self.next.active)

    def test_p06_18_session(self):
        self.assertEqual(self.year.session_count, 2)
        self.assertFalse(self.extra.application_availability()['allowed'])
        self.extra.closes_at = False
        with self.assertRaises(ValidationError):
            self.extra.action_open()

    @mute_logger('odoo.sql_db')
    def test_p06_19_code(self):
        with self.assertRaises(UniqueViolation):
            self.sessions.create(dict(self.values, code=' reg-2026 '))
        self.assertEqual(self.session.code, self.second.code)

    def test_p06_20_range(self):
        with self.assertRaises(ValidationError):
            self.extra.closes_at = self.extra.opens_at

    def test_p06_21_before(self):
        self.assertLess(self.session.closes_at.date(), self.year.start_date)
        self.assertEqual(self.session.status, 'open')

    def test_p06_22_upcoming(self):
        self.decision(self.session.opens_at - timedelta(seconds=1), 'upcoming')

    def test_p06_23_accepting(self):
        self.decision(self.session.opens_at + timedelta(days=4), 'accepting')

    def test_p06_24_first(self):
        self.decision(self.session.opens_at, 'accepting')

    def test_p06_25_last(self):
        self.decision(self.session.closes_at, 'accepting')

    def test_p06_26_expired(self):
        self.decision(self.session.closes_at, 'accepting')
        self.decision(self.session.closes_at + timedelta(seconds=1), 'expired')

    def test_p06_27_closed(self):
        self.session._close('Finished')
        self.decision(self.session.opens_at, 'closed')
        self.session.action_archive()
        self.assertFalse(self.session.application_availability()['allowed'])
        self.session.action_unarchive()
        with self.assertRaises(ValidationError):
            self.session._reopen('')
        self.session._reopen('Approved')
        self.assertEqual(self.session.status, 'open')

    def test_p06_28_year(self):
        self.session._close()
        self.year._close()
        self.assertEqual(self.extra.application_availability()['code'], 'year_closed')
        with self.assertRaises(ValidationError):
            self.extra.action_open()
        self.year._reopen('Correction')
        self.assertEqual(self.session.status, 'closed')

    def test_p06_29_cross(self):
        for link in (dict(year_id=self.river.id), dict(program_id=self.program_b.id)):
            with self.assertRaises((AccessError, ValidationError)):
                self.sessions.create(dict(self.values, code='BAD', **link))

    def test_p06_30_timezone(self):
        local = fields.Datetime.context_timestamp(self.session, self.session.closes_at)
        self.assertEqual(local.strftime('%Y-%m-%d %H:%M %z'), '2026-06-30 23:59 +0530')

    def test_p06_31_extend(self):
        deadline = self.session.closes_at + timedelta(days=10)
        wizard = self.wizard(self.session, 'extend', deadline=deadline, reason='Additional period')
        wizard.action_confirm()
        self.assertEqual(self.session.closes_at, deadline)
        with self.assertRaises(ValidationError):
            wizard.action_confirm()
        event = self.session.env['gt.cu.history'].search(self.session._history_domain(), limit=1)
        self.assertEqual(event.line_ids.previous, '2026-06-30 18:29:00 UTC')
        self.assertEqual(event.reason, 'Additional period')

    def test_p06_32_earlier(self):
        with self.assertRaises(ValidationError):
            self.session._extend(self.session.opens_at, 'Invalid')

    def test_p06_33_reason(self):
        with self.assertRaises(ValidationError):
            self.session._extend(self.session.closes_at + timedelta(days=1), ' ')

    def test_p06_34_closed(self):
        self.session._close()
        self.session._extend(self.session.closes_at + timedelta(days=1), 'Late window')
        self.assertEqual(self.session.status, 'closed')

    def test_p06_35_block(self):
        w = self.wizard(self.year, 'close')
        self.assertEqual((w.total, w.opened, w.closed), (2, 1, 0))
        with self.assertRaises(ValidationError):
            w.action_confirm()
        self.assertTrue(self.year.is_current)

    def test_p06_36_roles(self):
        intake = self.sessions.env['gt.cu.intake'].create(dict(name='BCA', code='BCA', capacity=20,
            program_id=self.program.id, session_id=self.session.id, cohort='2026', version='1',
            start_date='2026-05-01', end_date='2026-06-30'))
        intake.action_activate()
        self.grants.create(dict(user_id=self.officer.id, role='admissions', intake_id=intake.id))
        assigned = self.session.with_user(self.officer)
        self.assertEqual(assigned.search([]), assigned)
        with patch.object(fields.Datetime, 'now', return_value=self.session.opens_at):
            self.assertTrue(intake.with_user(self.officer)._is_open())
        apps = assigned.env['gt.cu.application']
        partners = self.env['res.partner'].create([{'name': 'Candidate A'}, {'name': 'Candidate B'}])
        values = application_data(intake, partners[0])
        with patch.object(fields.Datetime, 'now', return_value=self.session.closes_at):
            app = apps.create(values)
            app.action_submit()
        with patch.object(fields.Datetime, 'now', return_value=self.session.closes_at + timedelta(seconds=1)):
            with self.assertRaises(ValidationError):
                apps.create(dict(values, partner_id=partners[1].id))
        self.session._close('Completed')
        self.year._close()
        self.assertEqual(app.intake_id.session_id.year_id, self.year)
        self.assertEqual(app.state, 'submitted')
        for user in (self.officer, self.admin):
            with self.assertRaises(AccessError):
                self.session.with_user(user)._extend(self.session.closes_at + timedelta(days=1), 'No')
            with self.assertRaises(AccessError):
                self.next.with_user(user).action_open()

    def test_p06_37_visibility(self):
        self.assertNotIn(self.river, self.years.search([]))
        self.assertEqual(self.sessions.search(self.year.action_open_sessions()['domain']), self.session)
        self.assertEqual(self.river.session_count, 1)
        with self.assertRaises(AccessError):
            self.second.with_env(self.sessions.env).application_availability()

    def test_p06_38_history(self):
        self.assertEqual(self.year.history_count, 3)
        events = self.sessions.env['gt.cu.history'].search(self.session.action_history()['domain'])
        self.assertEqual(events.mapped('action'), ['opened', 'created'])
        self.assertEqual(events.actor_id, self.reg)
        self.assertEqual(events.company_id, self.year.company_id)
        with patch.object(type(self.extra), '_record_event', side_effect=ValidationError('Abort')):
            with self.assertRaises(ValidationError):
                self.extra.action_open()
        self.assertEqual(self.extra.status, 'draft')

    def test_p06_39_repeat(self):
        self.year.action_current()
        with self.assertRaises(ValidationError):
            self.session.action_open()
        self.extra.name = self.extra.name
        self.assertEqual((self.year.history_count, self.session.history_count, self.extra.history_count), (3, 2, 1))
