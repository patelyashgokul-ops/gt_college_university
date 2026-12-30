from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import new_test_user

from .test_academic import AcademicCase, application_data


class IdentityCase(AcademicCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.intake = cls.sessions.env['gt.cu.intake'].create(dict(
            name='BCA review', code='ID1', capacity=1, program_id=cls.program.id,
            session_id=cls.session.id, cohort='2026', version='1', start_date='2026-05-01', end_date='2026-06-30'))
        cls.intake.action_activate()
        cls.grant = cls.grants.create(dict(user_id=cls.officer.id, role='admissions', intake_id=cls.intake.id))
        cls.apps = cls.intake.with_user(cls.officer).env['gt.cu.application']

    def candidate(self, name='Raj Patel', verify=True, intake=None, **kw):
        intake = intake or self.intake
        person = self.env['res.partner'].create(dict(name=name))
        with patch.object(fields.Datetime, 'now', return_value=intake.session_id.opens_at):
            app = self.apps.create(dict(application_data(intake, person), **kw))
            app.action_submit()
        if verify:
            for doc in app.document_ids:
                doc.action_verify()
        return app

    def admission_batch(self, session):
        batch = session.env['gt.cu.batch'].create(dict(
            session_id=session.id, year_id=session.year_id.id, program_id=session.program_id.id))
        batch.action_activate()
        batch._generate()
        return batch.with_user(self.officer)

    def confirm(self, action, **vals):
        wizard = self.apps.env[action['res_model']].with_context(**action['context']).create(vals)
        wizard.action_confirm()
        return wizard

class TestDuplicateReview(IdentityCase):
    def test_t33_shared_family(self):
        a = self.candidate()
        b = self.candidate(verify=False, phone='99999 00123')
        b.document_ids.filtered(lambda d: d.kind == 'identity_proof')._return_file('unreadable', 'Blurred')
        wizard = self.confirm(a.action_check_duplicate(), verified_key='P-101')
        self.assertFalse(wizard.verified_key)
        self.assertEqual(a.identity_status, 'pending')
        self.assertEqual(a.match_ids.candidate_id, b)
        self.assertIn('Name', a.match_ids.signals)
        self.assertIn('Phone', a.match_ids.signals)
        with self.assertRaises(ValidationError):
            self.confirm(a.match_ids.action_link(), reason='Same family phone')
        with self.assertRaises(ValidationError):
            self.confirm(a.match_ids.action_distinct(), reason='  ')
        self.confirm(a.match_ids.action_distinct(), reason='Separate records confirmed against school register')
        self.assertEqual(a.identity_status, 'clear')
        self.assertEqual(a.match_ids.decided_by, self.officer)
        self.assertEqual(b.state, 'returned')
        a._require_identity()
        with self.assertRaises(ValidationError):
            b._require_identity()
        self.assertNotEqual(a.partner_id, b.partner_id)

    def test_t31_same_person(self):
        a = self.candidate()
        a._check_identity('College-0001')
        b = self.candidate('Different spelling', phone='7777777777', email='alt@example.com')
        original = b.partner_id
        b._check_identity(' college-0001 ')
        b._check_identity()
        self.assertEqual(len(b.match_ids), 1)
        self.assertEqual(b.match_ids.signals, 'Verified key')
        with self.assertRaises(ValidationError):
            b.match_ids._resolve('distinct', 'Different spelling')
        self.confirm(b.match_ids.action_link(), reason='Same verified institutional register entry')
        b.match_ids._resolve('linked', 'Repeat')
        self.assertEqual(b.identity_status, 'duplicate')
        self.assertEqual(b._admission_partner(), a.partner_id)
        self.assertEqual(b.partner_id, original)
        self.assertEqual(b.match_ids.justification, 'Same verified institutional register entry')
        with self.assertRaises(ValidationError):
            b._require_identity()
        self.assertEqual(self.intake._available(), 1)

    def test_t97_two_candidates(self):
        a, b, c = self.candidate(), self.candidate(), self.candidate()
        a._check_identity('SRC-1')
        c._check_identity('SRC-1')
        self.assertEqual(len(c.match_ids), 2)
        exact = c.match_ids.filtered(lambda m: m.candidate_id == a)
        with self.assertRaises(ValidationError):
            exact._resolve('linked', 'Same register entry')
        with self.assertRaises(ValidationError):
            c._require_identity()
        self.assertEqual(self.intake._available(), 1)
        (c.match_ids - exact)._resolve('distinct', 'Separate school entry')
        exact._resolve('linked', 'Verified register entry')
        self.assertEqual(c.identity_status, 'duplicate')
        self.assertEqual(a.identity_status, 'pending')
        self.assertEqual(a.match_ids.filtered(lambda m: m.candidate_id == c).decision, 'source')
        a.match_ids.filtered(lambda m: m.candidate_id == b)._resolve('distinct', 'Different birth register')
        self.assertEqual(a.identity_status, 'clear')
        self.assertFalse(self.env['gt.cu.enrollment'].search_count([('application_id', 'in', [a.id,b.id,c.id])]))
        self.intake.write(dict(minimum_percentage='35'))
        a.action_approve()
        self.intake.with_user(self.officer).action_rank()
        seats = self.env['gt.cu.seat.list'].with_user(self.reg).browse(a.run_id.action_allocate_seats()['res_id'])
        seats.action_review()
        seats.action_approve()
        with patch.object(type(seats), '_publication_pdf', return_value=False):
            seats.action_publish()
        a.with_user(self.reg).action_offer()
        enrollment = a._confirm_admission(self.admission_batch(self.session), fields.Date.today(), True)
        self.assertEqual((a | b | c).enrollment_id, enrollment)
        self.assertEqual(enrollment.student_id.partner_id, a.partner_id)
        self.assertEqual(len(a.env['gt.cu.student'].search([])), 1)
        self.assertEqual(self.intake._available(), 0)

    def test_key_proof_and_freeze(self):
        a = self.candidate(verify=False)
        a._check_identity()
        self.assertEqual(a.identity_status, 'pending')
        with self.assertRaises(ValidationError):
            a._check_identity('USER-1')
        a.document_ids.filtered(lambda d: d.kind == 'identity_proof').action_verify()
        a._check_identity('USER-1')
        with self.assertRaises(ValidationError):
            a._check_identity('USER-2')
        with self.assertRaises(ValidationError):
            a._require_identity()
        with self.assertRaises(AccessError):
            a.write(dict(identity_status='clear'))

    def test_admission_gate(self):
        app = self.candidate()
        app._put(state='waitlisted')
        with self.assertRaises(ValidationError):
            app.with_user(self.reg).action_offer()
        self.assertEqual(self.intake._available(), 1)
        with self.assertRaises(ValidationError):
            self.intake.with_user(self.officer).action_rank()
        self.assertFalse(self.env['gt.cu.merit.run'].search_count([('intake_id', '=', self.intake.id)]))

    def test_scope(self):
        a, b = self.candidate(), self.candidate()
        a._check_identity('ID-112')
        m = a.match_ids
        portal = new_test_user(self.env, login='p20_portal', groups='base.group_portal')
        for actor in (portal, self.reg, self.admin):
            with self.assertRaises(AccessError):
                m.with_user(actor).read(['justification'])
            with self.assertRaises(AccessError):
                a.with_user(actor).action_check_duplicate()
        with self.assertRaises(AccessError):
            m.with_context(allowed_company_ids=self.ids_ab[::-1]).action_link()
        with self.assertRaises(AccessError):
            m.write(dict(decision='linked'))
        with self.assertRaises(AccessError):
            m.unlink()
        self.grant._revoke('Officer changed')
        with self.assertRaises(AccessError):
            m.action_distinct()

    def test_same_session_second_intake(self):
        second = self.sessions.env['gt.cu.intake'].create(dict(
            name='BCA second intake', code='ID2', capacity=2, program_id=self.program.id,
            session_id=self.session.id, cohort='2026', version='1', start_date='2026-05-01', end_date='2026-06-30'))
        second.action_activate()
        grant = self.grants.create(dict(user_id=self.officer.id, role='admissions', intake_id=second.id))
        a = self.candidate()
        a._check_identity('REG-1')
        b = self.candidate(intake=second)
        b._check_identity('REG-1')
        self.assertEqual(b.match_ids.candidate_id, a)
        grant._revoke('Change assignment')
        self.assertFalse(a.env['gt.cu.duplicate.review'].search([]))
        with self.assertRaises(AccessError):
            a._check_identity()

    def test_existing_person_across_programs(self):
        first = self.candidate()
        first._check_identity('STUDENT-004')
        program = self.sessions.env['gt.cu.program'].create(dict(
            name='Computer Science', code='BCS', department_id=self.program.department_id.id,
            level='undergraduate', duration=3, total_semesters=6, required_credits=120, admissions_enabled=True))
        program.action_activate()
        session = self.sessions.create(dict(self.values, program_id=program.id, code='CS-REG', name='CS Intake'))
        session.action_open()
        second = self.sessions.env['gt.cu.intake'].create(dict(
            name='BCS seats', code='CS1', capacity=1, program_id=program.id,
            session_id=session.id, cohort='2026', version='1', start_date='2026-05-01', end_date='2026-06-30'))
        second.action_activate()
        self.grants.create(dict(user_id=self.officer.id, role='admissions', intake_id=second.id))
        app = self.candidate(intake=second)
        app._check_identity('STUDENT-004')
        self.assertEqual(app.match_ids.candidate_id, first)
        app.match_ids._resolve('linked', 'Verified returning student in another program')
        self.assertEqual(app.identity_status, 'linked')
        app._require_identity()
        second.write(dict(minimum_percentage='35'))
        app.action_approve()
        second.with_user(self.officer).action_rank()
        registrar = app.with_user(self.reg)
        seats = self.env['gt.cu.seat.list'].with_user(self.reg).browse(app.run_id.action_allocate_seats()['res_id'])
        seats.action_review()
        seats.action_approve()
        with patch.object(type(seats), '_publication_pdf', return_value=False):
            seats.action_publish()
        registrar.action_offer()
        before = self.env['res.partner'].search_count([])
        batch = self.admission_batch(session)
        enrollment = app._confirm_admission(batch, fields.Date.today(), True)
        self.assertEqual(app._confirm_admission(batch, fields.Date.today(), True), enrollment)
        self.intake.write(dict(minimum_percentage='35'))
        first.action_approve()
        self.intake.with_user(self.officer).action_rank()
        seats = seats.browse(first.run_id.action_allocate_seats()['res_id'])
        seats.action_review()
        seats.action_approve()
        with patch.object(type(seats), '_publication_pdf', return_value=False):
            seats.action_publish()
        first.with_user(self.reg).action_offer()
        original = first._confirm_admission(self.admission_batch(self.session), fields.Date.today(), True)
        self.assertEqual(original.student_id, enrollment.student_id)
        self.assertNotEqual(original.name, enrollment.name)
        self.assertNotEqual(original.term_ids, enrollment.term_ids)
        self.assertEqual(len(original.student_id.enrollment_ids), 2)
        self.assertEqual(enrollment.partner_id, first.partner_id)
        self.assertEqual(enrollment.program_id, program)
        self.assertEqual(second._available(), 0)
        self.assertEqual(self.env['res.partner'].search_count([]), before)

        report = self.sessions.env['gt.cu.enrollment.report'].create(dict(program_id=original.program_id.id))
        self.assertEqual(report.preview_ids, original)
        report.write(dict(program_id=enrollment.program_id.id))
        self.assertEqual(report.preview_ids, enrollment)
        self._check_t38_records(original.sudo(), enrollment.sudo())

    def _check_t38_records(self, first, second):
        # Seed downstream records for both programs using the same term and fee code.
        company = first.company_id
        accounts = self.env['account.move'].with_company(company)
        self.env['account.chart.template'].try_loading('generic_coa', company=company, install_demo=False)
        term = first._new('term', code='T38', name='Common term', start_date='2026-07-01', end_date='2026-12-31')
        subject = first._new('subject', code='T38', name='Introductory course', credits=3)
        for e, mark in [(first, '41'), (second, '52')]:
            code = e.program_id.code
            line = e._new('curriculum.line', name=code, code=code, program_id=e.program_id.id,
                          version=e.version, subject_id=subject.id)
            offering = e._new('offering', name=code, code=code, line_id=line.id, term_id=term.id,
                              faculty_id=self.officer.id, capacity=1)
            exam = e._new('exam', name=code, date=term.end_date, offering_id=offering.id, reviewer_id=self.reg.id)
            registration = e._new('registration', enrollment_id=e.id, line_id=line.id, term_id=term.id)
            attempt = e._new('attempt', registration_id=registration.id, exam_id=exam.id, number=1, written=mark)
            if e == first:
                revision = e._new('result.revision', attempt_id=attempt.id, author_id=self.officer.id,
                                  grade='B', state='published', published_at=fields.Datetime.now())
                attempt._put(current_id=revision.id, state='published')
            invoice = accounts.with_context(default_move_type='out_invoice').create(dict(
                move_type='out_invoice', partner_id=e.partner_id.id, invoice_origin=e.name,
                invoice_line_ids=[Command.create(dict(name=code, quantity=1, price_unit=100))]))
            e._new('fee', code='TUITION', term_id=term.id, enrollment_id=e.id, invoice_id=invoice.id)
        # The same person can be active in one program while another is on hold.
        for e in (first, second):
            e.with_user(self.reg)._transition_status('activate', fields.Date.today(), 'Verified', e.status_version)
        first.with_user(self.reg)._transition_status('hold', fields.Date.today(), 'First program only', first.status_version)
        second.with_user(self.reg)._require_active()
        self.assertEqual(first.student_status, 'hold')
        self.assertEqual(second.student_status, 'active')
        report = self.sessions.env['gt.cu.enrollment.report'].create(dict(status='hold'))
        self.assertEqual(report.preview_ids, first)
        self.assertEqual(load_workbook(BytesIO(report.file.content)).active['H6'].value, 'On Hold')
        report.write(dict(status='active'))
        self.assertEqual(report.preview_ids, second)
        profile = first.student_id.with_user(self.reg)
        profile.write(dict(phone='9999900022'))
        self.assertEqual(set(profile.registration_ids.ids), set((first | second).registration_ids.ids))
        self.assertEqual(first.registration_ids.published_grades, 'B')
        self.assertFalse(second.registration_ids.published_grades)
        self.assertEqual(first.registration_ids.attempt_ids.written, '41')
        self.assertEqual(second.registration_ids.attempt_ids.written, '52')
        fees = self.env['gt.cu.fee'].search([('enrollment_id', 'in', (first | second).ids)])
        self.assertEqual(len(fees.invoice_id), 2)
        for fee in fees:
            self.assertEqual(fee.invoice_id.invoice_origin, fee.enrollment_id.name)

    def test_other_institution_is_excluded(self):
        first = self.candidate()
        first._check_identity('ONLY-123')
        other = self.other.env['gt.cu.intake'].create(dict(
            name='Other campus', code='CAMPUS', capacity=5, program_id=self.program_b.id,
            session_id=self.second.id, cohort='2026', version='1', start_date='2026-06-01', end_date='2026-07-31'))
        other.action_activate()
        self.grants.with_context(allowed_company_ids=self.ids_ab[::-1]).create(
            dict(user_id=self.officer.id, role='admissions', intake_id=other.id, company_id=self.ids_ab[1]))
        person = self.env['res.partner'].create(dict(name='Raj Patel'))
        with patch.object(fields.Datetime, 'now', return_value=self.second.opens_at):
            app = self.apps.with_context(allowed_company_ids=self.ids_ab[::-1]).create(application_data(other, person))
            app.action_submit()
        for doc in app.document_ids:
            doc.action_verify()
        app._check_identity('ONLY-123')
        self.assertFalse(app.match_ids)
        self.assertEqual(app.identity_status, 'clear')
        self.assertNotEqual(first.sudo().person_key, app.sudo().person_key)

        # T73 / T129. The same spelling and verified input across companies must stay separate.
        for candidate, intake, session in [(first, self.intake, self.session), (app, other, self.second)]:
            intake.write(dict(minimum_percentage='35'))
            candidate.action_approve()
            intake.with_user(self.officer).action_rank()
            seats = intake.env['gt.cu.seat.list'].browse(candidate.run_id.action_allocate_seats()['res_id'])
            seats.action_review()
            seats.action_approve()
            with patch.object(type(seats), '_publication_pdf', return_value=False):
                seats.action_publish()
            candidate.with_user(self.reg).action_offer()
            candidate._confirm_admission(self.admission_batch(session), fields.Date.today(), True)
        self.assertNotEqual(first.student_id.id, app.student_id.id)
        local = new_test_user(self.env, login='p27local', groups='base.group_user',
                              company_id=self.ids_ab[0], company_ids=[(6, 0, self.ids_ab[:1])])
        self.grants.create(dict(user_id=local.id, role='registrar', company_id=self.ids_ab[0]))
        directory = self.env['gt.cu.student'].with_user(local).with_context(allowed_company_ids=self.ids_ab[:1])
        self.assertEqual(directory.search([('partner_id.name', '=', 'Raj Patel')]), first.student_id)
        report = directory.env['gt.cu.enrollment.report'].create({})
        self.assertEqual(report.total, 1)
        self.assertEqual(report.preview_ids, first.enrollment_id)
        sheet = load_workbook(BytesIO(report.file.content)).active
        self.assertEqual(sheet.max_row, 6)
        self.assertEqual(sheet['C6'].value, first.enrollment_id.name)
        with self.assertRaises(AccessError):
            directory.with_context(allowed_company_ids=self.ids_ab[::-1]).search([])
