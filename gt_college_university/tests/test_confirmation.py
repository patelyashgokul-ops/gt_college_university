from datetime import timedelta
from unittest.mock import patch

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
