from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError

from .test_merit import MeritCase


class TestStudentStatus(MeritCase):
    def setUp(self):
        super().setUp()
        self.app = self.approved(1)
        self.waiting = self.approved(2, '380')
        with patch.object(type(self.env['gt.cu.seat.list']), '_publication_pdf', return_value=False):
            self.publish(self.generate())
        self.today = fields.Date.today()
        self.app.with_user(self.reg).action_offer()
        self.e = self.app._confirm_admission(self.admission_batch(self.session), self.today, True).with_user(self.reg)

    def change(self, op, reason='Registrar decision'):
        return self.e._transition_status(op, self.today, reason, self.e.status_version)

    def test_t06_t37_hold_and_resume(self):
        e = self.e
        self.assertEqual(e.student_status, 'enrolled')
        self.assertEqual(e.status_ids.actor_id, self.officer)
        with self.assertRaises(ValidationError):
            e._require_active()
        self.change('activate')
        term = e._new('term', code='T37', name='Semester', start_date=self.today,
                      end_date=self.today + timedelta(days=30), state='active')
        lines = []
        for code in ['OLD37', 'NEW37']:
            subject = e._new('subject', code=code, name=code, credits=3)
            lines.append(e._new('curriculum.line', name=code, code=code, program_id=e.program_id.id,
                                version=e.version, subject_id=subject.id, approved_credits=3, state='active'))
        old, new = lines
        self.intake._put(curriculum_ids=[Command.set([new.id])])
        offer = e._new('offering', name='New', code='NEW37', line_id=new.id, term_id=term.id,
                       faculty_id=self.officer.id, capacity=3, state='active')
        previous = e._new('term', code='PRIOR37', name='Previous semester', start_date=self.today - timedelta(days=90),
                          end_date=self.today - timedelta(days=1), state='active')
        historical = e._new('offering', name='Old', code='OLD37', line_id=old.id, term_id=previous.id,
                            faculty_id=self.officer.id, capacity=3, state='active')
        prior = e._new('registration', enrollment_id=e.id, line_id=old.id, term_id=previous.id, credits=3)
        exam = e._new('exam', name='Past', offering_id=historical.id, date=previous.end_date, reviewer_id=self.reg.id)
        attempt = e._new('attempt', registration_id=prior.id, exam_id=exam.id, number=1, written='52')
        grade = e._new('result.revision', attempt_id=attempt.id, author_id=self.officer.id,
                       grade='B', state='published', published_at=fields.Datetime.now())
        attempt._put(current_id=grade.id, state='published')
        wizard = e.env['gt.cu.selection.wizard'].create(dict(
            enrollment_id=e.id, term_id=term.id, offering_ids=[Command.set(offer.ids)]))
        self.change('hold', 'Review pending')
        with self.assertRaisesRegex(ValidationError, 'On Hold'):
            wizard.action_confirm()
        self.assertEqual(e.registration_ids, prior)
        self.assertEqual(self.intake._available(), 0)
        self.change('resume', 'Review resolved')
        wizard.action_confirm()
        self.assertEqual(len(e.registration_ids), 2)
        self.assertEqual(prior._effective(), grade)
        self.assertEqual(prior.published_grades, 'B')
        self.assertEqual(e.status_ids.sorted('sequence').mapped('new_status'), ['enrolled', 'active', 'hold', 'active'])
        self.assertEqual(e.status_ids[:1].actor_id, self.reg)
        self.assertEqual(e.status_ids[:1].old_status, 'hold')
        self.assertEqual(e.status_ids[:1].effective_date, self.today)

    def test_t37_dates_access_stale_and_completion(self):
        e = self.e
        with self.assertRaises(AccessError):
            e.with_user(self.officer).action_activate()
        with self.assertRaises(AccessError):
            e.with_context(allowed_company_ids=self.ids_ab[::-1]).action_activate()
        for delta in (-1, 1):
            with self.assertRaises(ValidationError):
                e._transition_status('activate', self.today + timedelta(days=delta), 'Reason', 1)
        with self.assertRaises(ValidationError):
            self.change('activate', ' ')
        with self.assertRaises(ValidationError):
            self.change('resume')
        self.change('activate')
        stale = e.status_version
        self.change('hold')
        self.change('resume')
        with self.assertRaises(ValidationError):
            e._transition_status('hold', self.today, 'Stale', stale)
        with self.assertRaises(ValidationError):
            self.change('complete')
        with self.assertRaises(AccessError):
            e.write(dict(student_status='completed'))
        with self.assertRaises(AccessError):
            e.status_ids[:1].write(dict(reason='Replaced'))
        with self.assertRaises(AccessError):
            e.status_ids[:1].unlink()
        self.assertEqual(e.status_version, 4)

    def test_t36_cancel_held(self):
        self.change('activate')
        self.change('hold')
        self.app._cancel_admission(False, 'Student requested cancellation')
        with self.assertRaises(ValidationError):
            self.change('withdraw')
        for _ in range(2):
            self.app.with_user(self.reg)._cancel_admission(True, 'Approved')
        self.assertEqual(self.e.student_status, 'cancelled')
        self.assertEqual(len(self.e.status_ids), 4)
        self.assertEqual(self.waiting.state, 'offered')
        self.assertFalse(self.e.active)

    def test_withdraw_rollback_and_finality(self):
        self.change('activate')
        with patch.object(type(self.intake), '_promote_next', side_effect=RuntimeError('forced')):
            with self.assertRaises(RuntimeError):
                self.change('withdraw')
        self.assertEqual(self.e.student_status, 'active')
        self.assertEqual(self.e.status_version, 2)
        self.change('withdraw')
        self.assertEqual(self.waiting.state, 'offered')
        self.assertEqual(self.e.student_status, 'withdrawn')
        self.assertEqual(self.app.state, 'withdrawn')
        self.assertFalse(self.e.active)
        with self.assertRaises(ValidationError):
            self.change('activate')
