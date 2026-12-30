from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook

from odoo import fields
from odoo.exceptions import AccessError, ValidationError

from .test_merit import MeritCase


class TestConfirmation(MeritCase):
    def setUp(self):
        super().setUp()
        self.app = self.approved(1)
        self.waiting = self.approved(2, '380')
        with patch.object(type(self.env['gt.cu.seat.list']), '_publication_pdf', return_value=False):
            self.publish(self.generate())
        self.registrar = self.app.with_user(self.reg)
        self.registrar.action_offer()
        self.batch = self.admission_batch(self.session)
        self.today = fields.Date.today()

    def counts(self):
        return [self.env['gt.cu.' + model].with_context(active_test=False).search_count([])
                for model in ('student', 'enrollment', 'student.term', 'application.decision', 'audit.event')]

    def test_t05_t98_confirm_once(self):
        baseline = self.counts()
        enrollment = self.app._confirm_admission(self.batch, self.today, True)
        self.assertEqual(self.app._confirm_admission(self.batch, self.today, True), enrollment)
        self.assertEqual(self.app.action_open_student()['res_id'], enrollment.student_id.id)
        self.assertEqual(enrollment.application_id, self.app)
        self.assertEqual(enrollment.term_ids.sudo().semester_id.number, 1)
        self.assertEqual(enrollment.seat_number, 1)
        self.assertEqual(self.counts(), [n + 1 for n in baseline])
        with self.assertRaises(AccessError):
            self.registrar.action_print_letter()

    def test_t05_t97_guards_and_rollback(self):
        before = self.counts()
        with self.assertRaises(AccessError):
            self.registrar._confirm_admission(self.batch, self.today, True)
        for date, accepted in [(self.today, False), (self.today + timedelta(days=1), True)]:
            with self.assertRaises(ValidationError):
                self.app._confirm_admission(self.batch, date, accepted)
        with patch.object(type(self.app), '_record_decision', side_effect=RuntimeError('injected')):
            with self.assertRaises(RuntimeError):
                self.app._confirm_admission(self.batch, self.today, True)
        self.assertFalse(self.app.enrollment_id)
        self.assertEqual(self.app.state, 'offered')
        self.assertEqual(self.counts(), before)
        self.app._put(identity_status='pending')
        with self.assertRaises(ValidationError):
            self.app._confirm_admission(self.batch, self.today, True)
        self.app._put(identity_status='clear', offer_until=self.today - timedelta(days=1))
        with self.assertRaises(ValidationError):
            self.app._confirm_admission(self.batch, self.today, True)
        self.assertEqual(self.pool._available(), 1)
        self.assertEqual(self.counts(), before)

    def test_t36_release_once(self):
        enrollment = self.app._confirm_admission(self.batch, self.today, True)
        with self.assertRaises(ValidationError):
            self.registrar._cancel_admission(True, 'No request')
        self.app._cancel_admission(False, 'Changed plans')
        with self.assertRaises(AccessError):
            self.app._cancel_admission(True, 'Not authorized')
        with self.assertRaises(ValidationError):
            self.registrar._cancel_admission(True, ' ')
        self.registrar._cancel_admission(True, 'Reviewed')
        self.registrar._cancel_admission(True, 'Reviewed')
        self.assertFalse(enrollment.active)
        self.assertEqual(self.waiting.state, 'offered')
        self.assertEqual(self.pool._available(), 0)
        replacement = self.waiting._confirm_admission(self.batch, self.today, True)
        self.assertEqual(replacement.seat_number, enrollment.seat_number)

    def test_t05_t73_directory_and_protected_links(self):
        e = self.app._confirm_admission(self.batch, self.today, True)
        student = self.app.student_id
        self.assertEqual(student.enrollment_ids, e)
        self.assertEqual(e.application_id.student_id, student)
        with self.assertRaises(AccessError):
            student.read(['person_key'])
        with self.assertRaises(AccessError):
            student.write(dict(name='0000'))
        with self.assertRaises(AccessError):
            student.create(dict(name='0000'))
        with self.assertRaises(AccessError):
            self.app.write(dict(enrollment_id=False))
        other = self.second._new('student', name=student.name, partner_id=student.partner_id.id,
                                 person_key=student.sudo().person_key)
        local = student.with_user(self.reg)
        self.assertEqual(local.search([('name', '=', student.name)]), student)
        self.assertEqual(local.with_context(allowed_company_ids=self.ids_ab[::-1]).search(
            [('name', '=', student.name)]), other)
        self.grant._revoke('Reassigned')
        with self.assertRaises(AccessError):
            student.read(['name'])

    def test_t38_t97_return_after_cancellation(self):
        old = self.app._confirm_admission(self.batch, self.today, True)
        self.app._cancel_admission(False, 'Withdrew')
        self.registrar._cancel_admission(True, 'Approved')
        self.waiting.with_user(self.reg).write(dict(reason='Declined'))
        self.waiting.with_user(self.reg).action_withdraw()
        again = self.candidate(name='Returning applicant')
        again._check_identity('MERIT-1')
        self.assertEqual(again.identity_status, 'pending')
        self.assertEqual(again.match_ids.candidate_id, self.app)
        again.match_ids._resolve('linked', 'Verified same identity after withdrawal')
        self.assertEqual(again.identity_status, 'linked')
        again.action_approve()
        with patch.object(type(self.env['gt.cu.seat.list']), '_publication_pdf', return_value=False):
            self.publish(self.generate())
        again.with_user(self.reg).action_offer()
        new = again._confirm_admission(self.batch, self.today, True)
        self.assertEqual(new.student_id, old.student_id)
        self.assertNotEqual(new.name, old.name)
        self.assertFalse(old.active)
        self.assertEqual(set(new.student_id.enrollment_ids.ids), {new.id, old.id})

    def test_t96_t129_enrollment_report(self):
        e = self.app._confirm_admission(self.batch, self.today, True)
        e.student_id._put(name='0000007')
        e.partner_id.sudo().name = '=1+2'
        report = self.sessions.env['gt.cu.enrollment.report'].create(dict(
            program_id=e.program_id.id, batch_id=e.batch_id.id, date_from=self.today, date_to=self.today))
        self.assertEqual(report.preview_ids, e)
        self.assertEqual(report.total, 1)
        self.assertIn('R09.xlsx', report.action_export()['url'])
        sheet = load_workbook(BytesIO(report.file.content)).active
        self.assertEqual(sheet['A6'].value, '0000007')
        self.assertEqual(sheet['B6'].data_type, 's')
        self.assertEqual(sheet['B6'].value, '=1+2')
        self.assertEqual(sheet['C6'].value, e.name)
        self.assertEqual(sheet['E6'].value, e.batch_id.name)
        with self.assertRaises(AccessError):
            report.with_user(self.officer).action_export()
        with self.assertRaises(AccessError):
            report.with_user(self.officer).read(['file'])
        report.write(dict(date_from=False, date_to=self.today - timedelta(days=1)))
        self.assertFalse(report.total)
        with self.assertRaises(ValidationError):
            report.action_export()
        self.app._cancel_admission(False, 'Declined')
        self.registrar._cancel_admission(True, 'Verified')
        report.write(dict(date_to=False))
        self.assertFalse(report.total)
        report.write(dict(status='cancelled'))
        self.assertEqual(report.preview_ids, e)
