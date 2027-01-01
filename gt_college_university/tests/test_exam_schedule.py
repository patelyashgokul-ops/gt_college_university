import logging
from datetime import date, timedelta

from odoo.tests import Form
from odoo.exceptions import AccessError, ValidationError

from .test_internal_marks import MarksCase
from .test_subject import DEMO
from ..models.exam_schedule import instant

_logger = logging.getLogger(__name__)


class ScheduleCase(MarksCase):
    def setUp(self):
        super().setUp()
        self.sessions36 = self.rule.env['gt.cu.exam.session']
        self.papers = self.rule.env['gt.cu.exam.paper']
        self.start = date(2026, 11, 2)
        self.values = dict(name='November regular', rules_id=self.rule.id, kind='regular',
                           registration_start='2026-09-01', registration_end='2026-10-30',
                           exam_start=self.start, exam_end='2026-11-20', tz='Asia/Kolkata')

    def session36(self, **kw):
        s = self.sessions36.create(dict(self.values, **kw))
        s.action_open()
        return s

    def paper(self, session, code, day=0, start='09:00', end='11:00'):
        return self.papers.create(dict(session_id=session.id, code=code, day=self.start + timedelta(days=day),
                                       start=start, end=end, venue='Room 2'))


class TestExamSchedule(ScheduleCase):
    def test_t13_t83(self):
        self.register(1)
        s = self.session36()
        for day, (code, *_) in enumerate(DEMO[:6]):
            self.paper(s, code, day)
        self.assertFalse(s.release_id)
        s.action_validate()
        s.action_publish()
        first = s.release_id
        self.assertEqual(len(first.papers), 6)
        self.assertEqual(len(first.recipients), 1)
        self.assertEqual(first.papers[0]['start'], '2026-11-02 03:30:00')
        self.assertEqual(s.action_print()['type'], 'ir.actions.report')
        s.paper_ids[0].write(dict(venue='Room 4', start='11:00', end='13:00'))
        self.assertFalse(s.checked)
        self.assertEqual(s.release_id.papers[0]['venue'], 'Room 2')
        with self.assertRaises(ValidationError):
            s.action_publish()
        s.action_validate()
        with self.assertRaises(ValidationError):
            s.action_publish()
        with self.assertRaisesRegex(ValidationError, 'revised schedule'):
            s.action_close()
        s.reason = 'Room change'
        s.action_publish()
        s.action_publish()
        self.assertEqual((len(s.release_ids), s.release_id.version, s.release_id.replaces_id), (2, 2, first))
        self.assertTrue(s.release_id.reissue)
        self.assertEqual(s.release_id.papers[0]['venue'], 'Room 4')
        self.assertEqual(first.papers[0]['local_start'], '09:00')
        with self.assertRaises(AccessError):
            first.write({'reason': 'altered'})
        s.action_close()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            s.paper_ids[0].write(dict(venue='Room 5'))
        _logger.info('T13 T83 %s', s.release_id.papers)

    def test_t51(self):
        self.register(1)
        s = self.session36()
        self.paper(s, 'CS101')
        with self.assertRaisesRegex(ValidationError, 'after start'), self.env.cr.savepoint():
            self.paper(s, 'MAT101', start='14:00', end='13:00')
        p = self.paper(s, 'MAT101', start='10:00', end='12:00')
        with self.assertRaisesRegex(ValidationError, 'conflict'):
            s.action_validate()
        p.write(dict(start='11:00', end='13:00'))
        s.action_validate()
        p.write(dict(start='14:00', end='16:00'))
        s.action_validate()
        s.action_publish()
        self.assertEqual([p['local_start'] for p in s.release_id.papers], ['09:00', '14:00'])
        _logger.info('T51 rejected overlap and reversed end. Published %s', s.release_id.papers)
        other = self.session36(name='Later', exam_end='2026-11-21', tz='UTC')
        self.paper(other, 'ENG101', start='04:00', end='05:00')
        with self.assertRaisesRegex(ValidationError, 'conflict'):
            other.action_validate()

    def test_registration_recheck(self):
        s = self.session36()
        self.paper(s, 'CS101')
        self.paper(s, 'MAT101')
        s.action_validate()
        self.register(1)
        with self.assertRaisesRegex(ValidationError, 'conflict'):
            s.action_publish()
        self.assertFalse(s.release_id)

    def test_reject_conflicting_approval(self):
        s = self.session36()
        self.paper(s, 'CS101')
        self.paper(s, 'MAT101')
        s.action_validate()
        s.action_publish()
        with self.assertRaisesRegex(ValidationError, 'conflict'):
            self.register(1)
        self.assertFalse(s._registrations(s.release_id.papers))

    def test_windows_roles_and_kinds(self):
        for values in (dict(registration_end='2026-12-01'), dict(exam_end='2026-11-01'),
                       dict(registration_start='2026-05-01')):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.session36(**values)
        s = self.session36()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.paper(s, 'UNKNOWN')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.paper(s, 'CS101', day=25)
        for role in (self.head, self.reg, self.prof, self.portal):
            with self.assertRaises(AccessError):
                s.with_user(role).action_publish()
        with self.assertRaises(AccessError):
            s.with_context(allowed_company_ids=[self.b.id, self.a.id]).action_validate()
        with self.assertRaisesRegex(ValidationError, 'Duplicate'):
            self.session36()
        for kind in ('supplementary', 'backlog'):
            self.assertEqual(self.session36(kind=kind).kind, kind)
        for day in [date(2026, 3, 8), date(2026, 11, 1)]:
            with self.assertRaises(ValidationError):
                instant(day, '02:30' if day.month == 3 else '01:30', 'America/New_York')

    def test_officer_forms(self):
        with Form(self.sessions36) as form:
            form.name = 'End of term'
            form.rules_id = self.rule
            form.kind = 'regular'
            form.registration_start = date(2026, 9, 1)
            form.registration_end = date(2026, 10, 15)
            form.exam_start = self.start
            form.exam_end = self.start + timedelta(days=8)
            form.tz = 'Asia/Kolkata'
        s = form.record
        s.action_open()
        action = s.action_schedule()
        with Form(self.papers.with_context(**action['context'])) as paper:
            paper.code = 'MAT101'
            paper.day = self.start
            paper.start = '09:00'
            paper.end = '11:00'
            paper.venue = 'Room 2'
        s.action_validate()
        s.action_publish()
        self.assertEqual(s.release_id.papers[0]['code'], 'MAT101')
        self.assertIn('MAT101', s.available)

