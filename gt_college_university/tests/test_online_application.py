from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import HttpCase, new_test_user
from odoo.tools.binary import BinaryBytes

from .test_academic import AcademicCase, application_data


class TestOnlineApplication(AcademicCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.intake = cls.sessions.env['gt.cu.intake'].create(dict(
            name='BCA Online', code='WEB', capacity=20, program_id=cls.program.id,
            session_id=cls.session.id, cohort='2026', version='1', start_date='2026-05-01', end_date='2026-06-30'))
        cls.intake.action_activate()
        cls.site = cls.env['website'].search([], limit=1)
        cls.site.company_id = cls.year.company_id

        def portal(login):
            return new_test_user(cls.env, login=login, groups='base.group_portal',
                                 company_id=cls.ids_ab[0], company_ids=[(6, 0, cls.ids_ab[:1])])

        cls.raj, cls.another = portal('p18_raj'), portal('p18_another')
        cls.raj.partner_id.name = 'Raj Patel'
        cls.apps = cls.env['gt.cu.application'].with_user(cls.raj)
        cls.guest = cls.apps.with_user(cls.site.user_id)
        cls.payload = application_data(cls.intake, cls.raj.partner_id)
        del cls.payload['intake_id'], cls.payload['partner_id']

    def setUp(self):
        super().setUp()
        timer = patch.object(fields.Datetime, 'now', return_value=self.session.opens_at)
        self.now = timer.start()
        self.addCleanup(timer.stop)
        self.intake.action_enable_online()

    def apply(self, data=None, submit=True):
        return self.apps._apply_online(self.site, self.intake.id, self.payload if data is None else data, submit=submit)

    def test_t01_draft_and_submit(self):
        draft = self.apply(dict(phone='9999999999', photo=self.payload['photo']), submit=False)
        app = self.apps._owned_applications(self.site)
        self.assertEqual((app.id, app.state, app.partner_id), (draft, 'draft', self.raj.partner_id))
        vals = dict(self.payload, full_name='Ignore this')
        del vals['photo']
        self.assertEqual(self.apply(vals), draft)
        self.assertEqual((app.state, app.applicant_name, app.score), ('submitted', 'Raj Patel', 82))
        self.assertEqual(app.submitted_by, self.raj)
        self.assertEqual(app.application_channel, 'portal')
        self.assertTrue(app.photo)

    def test_t31_retries(self):
        rid = self.apply()
        app = self.apps._owned_applications(self.site)
        ref = app.name
        self.assertEqual(self.apply(dict(self.payload, marks='500')), rid)
        self.assertEqual(self.apply(submit=False), rid)
        self.assertEqual((app.name, app.score), (ref, 82))
        self.assertEqual(len(self.apps._owned_applications(self.site)), 1)
        self.assertEqual(self.env['gt.cu.audit.event'].search_count([
            ('source', '=', 'gt.cu.application,%s' % rid), ('reason', '=', 'Application submitted')]), 1)

    def test_guest_neutral(self):
        vals = dict(self.payload, full_name='Raj Patel')
        for _ in range(2):
            self.assertFalse(self.guest._apply_online(self.site, self.intake.id, vals, submit=True, guest_key='unique'))
        app = self.env['gt.cu.application'].search([('intake_id', '=', self.intake.id)])
        self.assertEqual(len(app), 1)
        self.assertFalse(app.applicant_user_id)
        self.assertNotEqual(app.partner_id, self.raj.partner_id)
        self.assertFalse(self.guest._owned_applications(self.site))
        self.assertFalse(self.apps._owned_applications(self.site))
        with self.assertRaises(ValidationError):
            self.guest._apply_online(self.site, self.intake.id, vals, submit=False, guest_key='two')
        other = dict(vals, full_name='Another Applicant')
        self.guest._apply_online(self.site, self.intake.id, other, submit=True, guest_key='unique')
        self.assertEqual(self.env['gt.cu.application'].search_count([('intake_id', '=', self.intake.id)]), 2)

    def test_scope(self):
        rid = self.apply()
        self.assertFalse(self.apps.with_user(self.another)._owned_applications(self.site))
        for actor in (self.raj, self.another, self.site.user_id):
            with self.assertRaises(AccessError):
                self.apps.with_user(actor).browse(rid).read(['photo'])
        with self.assertRaises(AccessError):
            self.apply(dict(self.payload, partner_id=self.another.partner_id.id))
        self.site.company_id = self.river.company_id
        self.assertFalse(self.apps._owned_applications(self.site))
        with self.assertRaises(ValidationError):
            self.apply()

    def test_t26_window(self):
        self.now.return_value = self.session.opens_at - timedelta(seconds=1)
        with self.assertRaisesRegex(ValidationError, 'closed'):
            self.apply()
        self.now.return_value = self.session.closes_at
        self.apply(submit=False)
        self.now.return_value += timedelta(seconds=1)
        with self.assertRaisesRegex(ValidationError, 'closed'):
            self.apply()
        self.assertEqual(self.apps._owned_applications(self.site).state, 'draft')

    def test_opt_in(self):
        self.intake.action_disable_online()
        self.assertFalse(self.apps._online_intakes(self.site))
        with self.assertRaises(ValidationError):
            self.apply()
        with self.assertRaises(AccessError):
            self.intake.with_user(self.raj).action_enable_online()

    def test_invalid_rollback(self):
        for changes in [dict(marks='510'), dict(maximum='0'), dict(identity_proof=False),
                        dict(evidence=BinaryBytes(b'not a PDF')), dict(photo=False)]:
            with self.assertRaises(ValidationError):
                self.apply(dict(self.payload, **changes))
        self.assertFalse(self.apps._owned_applications(self.site))
        count = self.env['res.partner'].search_count([])
        with self.assertRaises(ValidationError):
            self.guest._apply_online(self.site, self.intake.id, dict(full_name='Unknown'), submit=True, guest_key='bad')
        self.assertEqual(self.env['res.partner'].search_count([]), count)

    def test_staff_draft_is_private(self):
        self.grants.create(dict(user_id=self.officer.id, role='admissions', intake_id=self.intake.id))
        app = self.intake.with_user(self.officer).env['gt.cu.application'].create(
            dict(self.payload, intake_id=self.intake.id, partner_id=self.raj.partner_id.id))
        with self.assertRaises(ValidationError):
            self.apply()
        self.assertFalse(self.apps._owned_applications(self.site))
        self.assertEqual(app.state, 'draft')


class TestApplyPage(HttpCase):
    def test_closed_page(self):
        page = self.url_open('/apply')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Applications are closed', page.text)
        self.assertNotIn('APP-000', page.text)
        self.assertIn('no-store', page.headers['Cache-Control'])
