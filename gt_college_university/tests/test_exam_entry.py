import logging
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form
from odoo.tools.binary import BinaryBytes

from .test_academic import application_data
from .test_exam_schedule import ScheduleCase
from .test_subject import DEMO

_logger = logging.getLogger(__name__)


class EntryCase(ScheduleCase):
    def setUp(self):
        super().setUp()
        self.register(1)
        e = self.intake.sudo().env['gt.cu.enrollment'].search([
            ('batch_id', '=', self.batch.id), ('name', '=', 'ENR-001')])
        student = e._new('student', name='ST-037', person_key='T37', partner_id=e.partner_id.id,
                         photo=application_data(self.intake, e.partner_id)['photo'])
        e._put(student_id=student.id, seat_number=1, seat_intake_id=self.intake.id,
               admission_date='2026-07-01', acceptance_checked=True)
        self.e = e
        self.s = self.session36()
        self.forms = self.s.env['gt.cu.exam.form']
        self.render = self.enterContext(patch.object(type(self.env['gt.cu.hall.ticket']), '_render',
            return_value=BinaryBytes(b'%PDF-test', filename='fixture.pdf')))

    def form37(self, session=None):
        with Form(self.forms) as f:
            f.session_id = session or self.s
            f.number = self.e.name
        return f.record

    def publish(self):
        self.s.action_validate()
        self.s.action_publish()


class TestExamEntry(EntryCase):
    def test_t13_t14_t83(self):
        for i, (code, *_) in enumerate(DEMO[:6]):
            self.paper(self.s, code, i)
        self.publish()
        f = self.form37()
        f.action_check()
        f.action_register()
        f.action_register()
        self.assertEqual(len(f._active()), 6)
        self.assertEqual(f.action_issue(), f.action_issue())
        t = f.ticket_ids
        self.assertEqual(len(t.papers), 6)
        self.assertEqual(self.render.call_count, 1)
        self.assertFalse(f.sudo().entry_ids.registration_id.attempt_ids)
        for actor in (self.portal, self.head, self.prof):
            with self.assertRaises(AccessError):
                t.with_user(actor).action_print()
        with self.assertRaises(AccessError):
            f.with_context(allowed_company_ids=[self.b.id, self.a.id]).action_register()
        self.s.paper_ids[1].write(dict(start='11:00', end='13:00', venue='Room 4'))
        self.assertTrue(t._current())
        with self.assertRaisesRegex(ValidationError, 'revised'):
            f.action_issue()
        self.s.reason = 'Changed venue'
        self.publish()
        self.assertFalse(t._current())
        with self.assertRaises(ValidationError):
            t.action_print()
        f.action_issue()
        newer = f.ticket_ids - t
        self.assertEqual((newer.version, newer.replaces_id, newer.papers[1]['venue']), (2, t, 'Room 4'))
        self.assertEqual(t.papers[1]['venue'], 'Room 2')
        _logger.info('T13 T14 T83 six papers %s replaced by %s', t.name, newer.name)

    def test_t52(self):
        self.paper(self.s, 'CS101')
        self.paper(self.s, 'MM101', 1)
        f = self.form37()
        self.assertIn('No approved', f.eligibility)
        f.action_register()
        self.assertEqual(f.entry_ids.code, 'CS101')
        with self.assertRaisesRegex(ValidationError, 'Publish'):
            f.action_issue()
        self.publish()
        f.action_issue()
        self.assertEqual(f.ticket_ids.action_print(), f.action_issue())
        self.assertEqual(len(f.ticket_ids.papers), 1)
        self.assertEqual(self.render.call_count, 1)
        self.assertTrue(f.ticket_ids._current())
        f.entry_ids.action_cancel()
        self.assertFalse(f.ticket_ids._current())
        with self.assertRaisesRegex(ValidationError, 'eligible paper'):
            f.action_issue()
        f.action_register()
        self.assertEqual(len(f.entry_ids), 2)
        self.assertEqual(len(f._active()), 1)

    def test_t102(self):
        for day, code in enumerate(['CS101', 'MAT101', 'DB101']):
            self.paper(self.s, code, day)
        f = self.form37()
        f.action_register()
        first, second, third = f.entry_ids
        first.action_cancel()
        self.assertEqual(first.state, 'cancelled')
        self.assertFalse(first.sudo().registration_id.attempt_ids)
        second._put(attendance='present')
        with self.assertRaises(ValidationError):
            second.action_cancel()
        reg = third.sudo().registration_id
        line = reg._new('curriculum.line', name='Database', code='DB101', program_id=self.bca.id,
                        version='1', subject_id=reg.subject_id.id)
        offer = reg._new('offering', name='Database', code='DB101', term_id=self.term.id,
                         faculty_id=self.k.user_id.id, line_id=line.id, capacity=10)
        exam = reg._new('exam', name='Database', offering_id=offer.id, date=self.start, reviewer_id=self.head.id)
        attempt = reg._new('attempt', registration_id=reg.id, exam_id=exam.id, number=1, written='51')
        with self.assertRaises(ValidationError):
            third.action_cancel()
        result = reg._new('result.revision', attempt_id=attempt.id, author_id=self.officer.id,
                          grade='B+', state='published', published_at=fields.Datetime.now())
        attempt._put(state='published', current_id=result.id)
        third._put(result_id=result.id, attempt_id=attempt.id)
        with self.assertRaises(ValidationError):
            third.action_cancel()
        with self.assertRaises(AccessError):
            third.write({'state': 'cancelled'})
        self.assertEqual(len(f._active()), 2)

    def test_window_student_backlog(self):
        late = self.session36(kind='supplementary', registration_start='2026-10-01')
        self.paper(late, 'MAT101')
        with self.assertRaisesRegex(ValidationError, 'closed'):
            self.form37(late).action_register()
        s = self.session36(kind='backlog')
        self.paper(s, 'MAT101')
        self.paper(s, 'ENG101', 1)
        f = self.form37(s)
        with self.assertRaisesRegex(ValidationError, 'backlog'):
            f.action_register()
        reg = self.e.registration_ids.filtered(lambda r: r.subject_id == self.subjects['MAT101'])
        reg._put(backlog=True)
        self.e._put(student_status='hold')
        with self.assertRaisesRegex(ValidationError, 'active enrollment'):
            f.action_register()
        self.e._put(student_status='active')
        with self.assertRaisesRegex(ValidationError, 'backlog application'):
            f.action_register()
        self.assertFalse(f.entry_ids)
        self.assertFalse(reg.attempt_ids)

    def test_conflicts(self):
        self.paper(self.s, 'MAT101')
        self.paper(self.s, 'ENG101', start='10:00', end='12:00')
        f = self.form37()
        with self.assertRaisesRegex(ValidationError, 'conflict'):
            f.action_register()
        self.assertFalse(f.entry_ids)
