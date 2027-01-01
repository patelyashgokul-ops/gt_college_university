import logging
from odoo.exceptions import AccessError, ValidationError

from . import test_policy_activation, test_subject_request
from .test_exam_rules import ExamRulesCase
from .test_subject import DEMO

_logger = logging.getLogger(__name__)


class MarksCase(ExamRulesCase):
    prepare = test_policy_activation.TestPolicyActivation.prepare
    choices = test_policy_activation.TestPolicyActivation.choices
    student = test_subject_request.TestSubjectRequest.student

    def setUp(self):
        self.first.write(dict(change_reason='Fixture window', opens_at='2020-01-01 00:00:00',
                              closes_at='2099-01-01 00:00:00'))
        super().setUp()
        test_policy_activation.TestPolicyActivation.activate(self)
        self.intake = self.first._new('intake', name='Registration', code='REG', capacity=120, version='1',
                                      cohort='2026', program_id=self.bca.id, start_date='2026-01-01',
                                      end_date='2026-06-30')
        self.prof = self.k.user_id
        self.periods = self.a1.line_ids.period_ids.with_user(self.prof).with_context(allowed_company_ids=self.a.ids)
        self.math = self.periods.filtered(lambda p: p.code == 'MAT101')

    def register(self, count):
        lines = self.a1.line_ids.filtered(lambda l: l.code != 'MM101')
        for n in range(1, count + 1):
            term = self.student(f'ENR-{n:03}')
            term._choose('submit', lines.ids, 0).with_user(self.head).action_approve()

    def entries(self, sheet, values):
        return [(reg.id, a.id, str(v)) for reg, row in zip(sheet._roster(), values)
                for a, v in zip(sheet.assessment_ids, row if isinstance(row, list) else [row])]


class TestInternalMarks(MarksCase):
    def test_t11_t12(self):
        self.register(1)
        totals = []
        for (code, *_), score in zip(DEMO, (25, 12, 24, 25, 26, 28)):
            period = self.periods.filtered(lambda p: p.code == code)
            sheet = period._add_assessment('test', 'Test', 30)
            self.assertFalse(sheet._save(sheet.version, self.entries(sheet, [score]), 'submit'))
            with self.assertRaises(AccessError):
                sheet.with_user(self.n.user_id)._save(sheet.version, [], 'save')
            sheet.with_user(self.head)._review(sheet.version, 'approve')
            self.assertEqual((sheet.state, sheet.approved_by), ('locked', self.head))
            self.assertTrue(sheet.approved_at)
            with self.assertRaises(AccessError):
                sheet.mark_ids.write({'raw': '30'})
            with self.assertRaises(ValidationError):
                sheet._save(sheet.version, [], 'save')
            totals.append(sheet._grid(sheet._roster())[0]['total'])
        self.assertEqual(totals, [25, 12, 24, 25, 26, 28])
        _logger.info('T11 T12 %s total %s author %s reviewer %s', totals, sum(totals), self.prof.id, self.head.id)

    def test_t49(self):
        s = self.math._add_assessment('assignment', 'Assignment', 30)
        self.assertFalse(s._roster())
        self.register(4)
        errors = s._save(s.version, self.entries(s, [0, '', -1, 31]), 'submit')
        self.assertEqual(len(errors), 3)
        self.assertEqual(s.state, 'draft')
        self.assertEqual(s.mark_ids.mapped('status'), ['entered', 'blank', 'invalid', 'invalid'])
        self.assertFalse(s._save(s.version, self.entries(s, [0, 10, 20, 30]), 'submit'))
        self.assertEqual(sum(int(m.raw) for m in s.mark_ids), 60)
        _logger.info('T49 %s corrected %s', errors, s.mark_ids.mapped('raw'))

    def test_t50_t76(self):
        self.register(1)
        s = self.math._add_assessment('test', 'Test', 10)
        self.assertTrue(s._save(s.version, self.entries(s, [7]), 'submit'))
        with self.assertRaises(ValidationError):
            self.math._add_assessment('project', 'Project', 21, s.version)
        self.math._add_assessment('project', 'Project', 20, s.version)
        s._save(s.version, self.entries(s, [[7, 10]]), 'submit')
        self.assertEqual(s._grid(s._roster())[0]['total'], 17)
        h = s.with_user(self.head)
        with self.assertRaises(ValidationError):
            h._review(h.version, 'return', ' ')
        h._review(h.version, 'return', 'Check project')
        s._save(s.version, self.entries(s, [[7, 12]]), 'submit')
        self.grants.create(dict(user_id=self.prof.id, role='hod', department_id=self.cs.id))
        for actor in (self.prof, self.head):
            act = self.cs.action_change()
            self.cs.env[act['res_model']].with_context(**act['context']).create(
                dict(user_id=actor.id, reason='Fixture rotation')).action_confirm()
            if actor == self.prof:
                with self.assertRaises(AccessError):
                    s._review(s.version, 'approve')
        h._review(h.version, 'approve')
        self.assertEqual(s._grid(s._roster())[0]['total'], 19)
        with self.assertRaises(ValidationError):
            h._review(h.version, 'reopen', '')
        h._review(h.version, 'reopen', 'Verify evidence')
        self.assertFalse(s.approved_by)
        s._save(s.version, self.entries(s, [[7, 12]]), 'submit')
        h._review(h.version, 'approve')
        self.assertEqual(len(s.revision_ids.filtered(lambda r: r.event == 'Approved and locked')), 2)
        _logger.info('T50 T76 %s', [(r.actor_id.id, r.event, r.snapshot['marks']) for r in s.revision_ids])

    def test_t77(self):
        self.register(12)
        s = self.math._add_assessment('practical', 'Practical', 30)
        s._save(s.version, self.entries(s, [12] * 12), 'submit')
        self.change(self.ta.action_end())
        self.grant._revoke('Contract ended')
        with self.assertRaises(AccessError):
            s.search([])
        with self.assertRaises(AccessError):
            self.math._add_assessment('test', 'Extra', 1)
        self.assertEqual(len(s.with_user(self.head).mark_ids), 12)

    def test_t99(self):
        self.register(3)
        s = self.math._add_assessment('test', 'Test', 30)
        data = self.entries(s, [8, 9, 10])
        version = s.version
        for entries in (data + data[:1], data[:-1] + [(-1, -1, '5')]):
            with self.assertRaises(ValidationError):
                s._save(version, entries, 'save')
        s._save(version, data, 'save')
        with self.assertRaises(ValidationError):
            s._save(version, data, 'save')
        s._save(s.version, data, 'save')
        revised = self.entries(s, [8, 7, 10])
        s._save(s.version, revised, 'save')
        s.invalidate_recordset()
        self.assertEqual(s.mark_ids.mapped('raw'), ['8', '7', '10'])
        s._save(s.version, revised, 'submit')
        self.assertEqual(len(s.revision_ids.filtered(lambda r: r.event == 'Submitted')), 1)
        with self.assertRaises(AccessError):
            s.with_context(allowed_company_ids=[self.b.id, self.a.id]).search([])
        self.assertEqual(sum(int(m.raw) for m in s.mark_ids), 25)
        _logger.info('T99 marks %s, total 25, one submission', s.mark_ids.mapped('raw'))

    def test_t42_graded_elective(self):
        self.register(1)
        web = self.periods.filtered(lambda p: p.code == 'WEB101')
        sheet = web._add_assessment('project', 'Website', 30)
        sheet._save(sheet.version, self.entries(sheet, [26]), 'submit')
        sheet.with_user(self.head)._review(sheet.version, 'approve')
        term = sheet._roster().student_term_id
        term._choose('change', [], 1)
        replacement = self.a1.line_ids.filtered(lambda l: l.code != 'WEB101')
        with self.assertRaisesRegex(ValidationError, 'marks'):
            term._choose('submit', replacement.ids, 2)
        self.assertEqual(term.registered, 20)
        self.assertIn(sheet._roster(), term._current())

