from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form
from odoo.tests.common import new_test_user
from odoo.tools.binary import BinaryBytes

from .test_academic import AcademicCase, application_data


class TestApplication(AcademicCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.intake = cls.sessions.env['gt.cu.intake'].create(dict(
            name='BCA Admission', code='BCA', capacity=20, program_id=cls.program.id,
            session_id=cls.session.id, cohort='2026', version='1', start_date='2026-05-01', end_date='2026-06-30'))
        cls.intake.action_activate()
        cls.grant = cls.grants.create(dict(user_id=cls.officer.id, role='admissions', intake_id=cls.intake.id))
        cls.apps = cls.intake.with_user(cls.officer).env['gt.cu.application']
        cls.raj, cls.other_partner = cls.env['res.partner'].create([dict(name='Raj Patel'), dict(name='Other Candidate')])
        cls.payload = application_data(cls.intake, cls.raj)

    def setUp(self):
        super().setUp()
        clock = patch.object(fields.Datetime, 'now', return_value=self.session.opens_at)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def test_save_minimal_draft(self):
        with Form(self.apps, view='gt_college_university.view_application_form') as form:
            form.intake_id = self.intake.with_user(self.officer)
            form.partner_id = self.raj.with_user(self.officer)
        draft = form.record
        self.assertTrue(draft.name.startswith('APP-'))
        self.assertEqual(draft.state, 'draft')
        self.assertFalse(draft.submitted_at)

    def test_other_intake_officer(self):
        other = self.sessions.env['gt.cu.intake'].create(dict(
            name='Additional seats', code='AD2', capacity=5, program_id=self.program.id,
            session_id=self.session.id, cohort='2026', version='1', start_date='2026-05-01', end_date='2026-06-30'))
        other.action_activate()
        user = new_test_user(self.env, login='p17_other', groups='base.group_user',
                             company_id=self.ids_ab[0], company_ids=[(6, 0, self.ids_ab)])
        self.grants.create(dict(user_id=user.id, role='admissions', intake_id=other.id))
        app = self.apps.create(self.payload)
        app.action_submit()
        with self.assertRaises(AccessError):
            app.with_user(user).read(['identity_proof'])
        with self.assertRaises(AccessError):
            self.apps.with_user(user).env['report.gt_college_university.application_pdf']._get_report_values(app.ids)

    def test_t01_submit(self):
        app = self.apps.create(self.payload)
        self.assertEqual((app.state, app.score), ('draft', 82))
        self.assertFalse(app.submitted_at)
        app.action_save_draft()
        app.action_submit()
        self.assertEqual((app.state, app.submitted_by, app.applicant_name), ('submitted', self.officer, 'Raj Patel'))
        self.assertEqual(app.submitted_at, self.session.opens_at)
        self.assertEqual(app.session_id, self.session)
        self.assertEqual(app.program_id, self.program)
        with self.assertRaises(ValidationError):
            app.write({'marks': '500'})
        with self.assertRaises(AccessError):
            app.write({'score': 99})
        with self.assertRaises(AccessError):
            app.unlink()

    def test_t31_replay(self):
        app = self.apps.create(self.payload)
        app.action_submit()
        reference = app.name
        self.now.return_value = self.session.closes_at + timedelta(seconds=1)
        again = self.apps.create(self.payload)
        again.action_submit()
        self.assertEqual(app, again)
        self.assertEqual(again.name, reference)
        self.assertEqual(self.apps.search_count([]), 1)
        self.assertEqual(again.submitted_at, self.session.opens_at)
        self.assertEqual(self.env['gt.cu.audit.event'].sudo().search_count([
            ('source', '=', 'gt.cu.application,%s' % app.id), ('reason', '=', 'Application submitted')]), 1)

    def test_t32_distinct_errors(self):
        with self.assertRaisesRegex(ValidationError, 'cannot exceed'):
            self.apps.create(dict(self.payload, marks='510'))
        self.assertFalse(self.apps.search([]))
        app = self.apps.create(dict(self.payload, identity_proof=False))
        with self.assertRaisesRegex(ValidationError, 'identity proof'):
            app.action_submit()
        self.assertEqual(app.state, 'draft')
        with self.assertRaises(ValidationError):
            app.action_verify()
        app.write(dict(identity_proof=self.payload['identity_proof']))
        self.assertEqual(app.upload_revision, 2)
        app.action_submit()
        self.assertEqual(app.state, 'submitted')

    def test_t26_closed(self):
        self.now.return_value = self.session.opens_at - timedelta(seconds=1)
        with self.assertRaisesRegex(ValidationError, 'closed'):
            self.apps.create(self.payload)
        self.now.return_value = self.session.closes_at
        app = self.apps.create(self.payload)
        self.now.return_value += timedelta(seconds=1)
        with self.assertRaisesRegex(ValidationError, 'closed'):
            app.action_submit()
        self.assertFalse(app.submitted_at)
        self.assertEqual(app.state, 'draft')

    def test_private_files(self):
        for field in ('identity_proof', 'photo', 'evidence'):
            with self.assertRaisesRegex(ValidationError, 'readable'):
                self.apps.create(dict(self.payload, **{field: BinaryBytes(b'not an image', 'photo.png')}))
        with self.assertRaisesRegex(ValidationError, '5 MB'):
            self.apps.create(dict(self.payload, photo=BinaryBytes(b'x' * (5 * 1024 * 1024 + 1))))
        app = self.apps.create(self.payload)
        with self.assertRaises(ValidationError):
            app.write(dict(photo=BinaryBytes(b'bad')))
        self.assertEqual(app.photo.content, self.payload['photo'].content)
        self.assertFalse(self.env['ir.attachment'].sudo().search([
            ('res_model', '=', app._name), ('res_id', '=', app.id)]))

    def test_score_and_required(self):
        app = self.apps.create(dict(intake_id=self.intake.id, partner_id=self.raj.id))
        for values in [dict(maximum='0'), dict(marks='-1'), dict(marks='NaN'), dict(marks='1.111'),
                       dict(birth_date='2030-01-01')]:
            with self.assertRaises(ValidationError):
                app.write(values)
        for key in ('birth_date', 'phone', 'email', 'prior_exam', 'marks', 'maximum', 'photo', 'evidence'):
            app.write({k: v if k != key else False for k, v in self.payload.items() if not k.endswith('_id')})
            with self.assertRaises(ValidationError):
                app.action_submit()
        app.write(dict(evidence=self.payload['evidence'], marks='1', maximum='3'))
        self.assertEqual(app.score, 33.33)
        app.write(dict(marks='0'))
        app.action_submit()
        self.assertEqual(app.score, 0)

    def test_t121_receipt(self):
        app = self.apps.create(self.payload)
        with self.assertRaises(ValidationError):
            app.action_print_application()
        app.action_submit()
        self.raj.name = 'Changed name'
        self.assertEqual(app.applicant_name, 'Raj Patel')
        self.assertEqual(app.action_print_application()['report_name'], 'gt_college_university.application_pdf')
        html, _ = app.env['ir.actions.report']._render_qweb_html('gt_college_university.application_pdf', app.ids)
        self.assertIn(b'Raj Patel', html)
        self.assertIn(app.name.encode(), html)
        self.assertNotIn(b'Changed name', html)
        report = self.apps.env['report.gt_college_university.application_pdf']
        with self.assertRaises(ValidationError):
            report._get_report_values([app.id, app.id])
        with self.assertRaises(AccessError):
            report.with_user(self.reg)._get_report_values(app.ids)

    def test_scope_and_forgery(self):
        for vals in [dict(company_id=self.ids_ab[1]), dict(score=99), dict(state='submitted'), dict(name='Injected')]:
            with self.assertRaises(AccessError):
                self.apps.create(dict(self.payload, **vals))
        app = self.apps.with_context(default_state='verified').create(self.payload)
        self.assertEqual(app.state, 'draft')
        with self.assertRaises(AccessError):
            app.with_context(allowed_company_ids=self.ids_ab[::-1]).action_submit()
        app.action_submit()
        portal = new_test_user(self.env, login='p17_portal', groups='base.group_portal')
        for user in (portal, self.admin):
            with self.assertRaises(AccessError):
                app.with_user(user).read(['identity_proof'])
        self.grant._revoke('Officer reassigned')
        with self.assertRaises(AccessError):
            app.action_print_application()
