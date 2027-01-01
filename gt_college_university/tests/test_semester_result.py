from datetime import date
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError

from .test_exam_entry import EntryCase
from .test_subject import DEMO


class TestSemesterResult(EntryCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(fields.Date, 'today', return_value=date(2026, 11, 15)))
        self.sheets = []
        for i, ((code, *_), score) in enumerate(zip(DEMO, (25, 12, 24, 25, 26, 28))):
            self.paper(self.s, code, i)
            p = self.periods.filtered(lambda r: r.code == code)
            sheet = p._add_assessment('test', 'Internal', 30)
            self.assertFalse(sheet._save(sheet.version, self.entries(sheet, [score]), 'submit'))
            sheet.with_user(self.head)._review(sheet.version, 'approve')
            self.sheets.append(sheet)
        self.publish()
        self.f = self.form37()
        self.f.action_register()
        self.rows = self.f.entry_ids.sorted('id')

    def marks(self, rows):
        for entry, score in zip(rows, (55, 20, 51, 45, 59, 62)):
            entry.action_present()
            entry.external = str(score)
            entry.action_submit_marks()

    def calculate(self):
        return self.f.env['gt.cu.semester.result'].browse(self.f.action_calculate()['res_id'])

    def test_t15_t16_t118(self):
        self.marks(self.rows)
        result = self.calculate()
        self.assertEqual(result, self.calculate())
        self.assertEqual((result.internal, result.external, result.total, result.maximum, result.passes),
                         (140, 292, 432, 600, 5))
        lines = result.line_ids.sorted('id')
        self.assertEqual(lines.mapped('grade'), ['A', 'F', 'B+', 'B+', 'A+', 'O'])
        self.assertEqual(lines[1].total, 32)
        self.assertEqual(lines[3].points, 7)
        result.action_submit()
        for user in (self.officer, self.head, self.portal):
            with self.assertRaises(AccessError):
                result.with_user(user).action_approve()
        result.with_user(self.reg).action_approve()
        self.assertEqual(result.state, 'approved')
        history = result.action_attempt_history()
        self.assertEqual(len(result.env['gt.cu.attempt'].search(history['domain'])), 6)
        preview = result._projection()
        self.assertEqual(preview['cumulative']['gpa'], '6.40')
        self.assertEqual(preview['cumulative']['earned'], 16)
        self.assertEqual(preview, result.with_user(self.reg)._projection())
        self.assertIn('6.40', result.breakdown_html)
        with self.assertRaises(AccessError):
            result.with_user(self.portal).action_breakdown()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            result.sudo().line_ids[0]._put(points=99)
            result._projection()
        self.assertFalse(result.with_user(self.portal).has_access('read'))
        self.assertFalse(lines.with_user(self.portal).has_access('read'))
        self.assertFalse(self.rows.sudo().registration_id.award_ids)
        self.assertFalse(any(self.rows.sudo().registration_id.mapped('backlog')))
        self.assertFalse(self.rows.attempt_id.current_id)
        with self.assertRaises(ValidationError):
            self.rows[0].action_cancel()

    def test_t53_t102(self):
        e = self.rows[0]
        e.action_present()
        for bad in ('-1', '71', '5.1'):
            with self.assertRaises(ValidationError):
                e.external = bad
        with self.assertRaisesRegex(ValidationError, 'enter external'):
            e.action_submit_marks()
        with self.assertRaises(ValidationError):
            e.action_cancel()
        e.external = '0'
        e.action_submit_marks()
        self.assertEqual(e.source['external'], 0)
        self.assertFalse(e.attempt_id.absent)
        with self.assertRaises(ValidationError):
            e.action_submit_marks()
        self.assertEqual(len(e.sudo().registration_id.attempt_ids), 1)

    def test_t55(self):
        e = self.rows[0]
        e.action_absent()
        e.action_submit_marks()
        self.assertTrue(e.attempt_id.counts and e.source['backlog'])
        self.assertIsNone(e.source['total'])
        self.assertEqual(e.source['grade'], 'F')
        self.assertFalse(e.sudo().registration_id.backlog)

    def test_t56(self):
        self.marks(self.rows[:-1])
        with self.assertRaisesRegex(ValidationError, 'LAB101'):
            self.calculate()
        self.marks(self.rows[-1:])
        r = self.calculate()
        r.action_submit()
        review = r.with_user(self.reg)
        with self.assertRaises(ValidationError):
            review.action_return()
        self.sheets[0].with_user(self.head)._review(self.sheets[0].version, 'reopen', 'Review score')
        with self.assertRaisesRegex(ValidationError, 'locked'):
            review.action_approve()
        review.reason = 'Recheck internals'
        review.action_return()
        self.assertEqual(r.state, 'returned')
        self.assertEqual(self.rows.mapped('mark_state'), ['draft'] * 6)
        self.assertEqual(len(self.rows.attempt_id), 6)

    def test_t56_revised(self):
        self.marks(self.rows)
        first = self.calculate()
        first.action_submit()
        review = first.with_user(self.reg)
        self.rows[-1]._put(mark_state='draft')
        with self.assertRaisesRegex(ValidationError, 'LAB101'):
            review.action_approve()
        review.reason = 'Verify practical'
        review.action_return()
        self.marks(self.rows)
        new = self.calculate()
        self.assertEqual(new.version, 2)
        self.assertEqual(set(new.line_ids.supersedes_id.ids), set(first.line_ids.ids))
        self.assertEqual(len(self.rows.sudo().registration_id.attempt_ids), 6)
        self.assertEqual(first.state, 'returned')
        new.action_submit()
        new.with_user(self.reg).action_approve()
        self.assertEqual(new.state, 'approved')

    def test_t55_deferred(self):
        self.rule._put(absence='deferred')
        self.policy._put(policy_snapshot=dict(self.policy.policy_snapshot, examination=self.rule._snapshot_scale()))
        e = self.rows[0]
        e.action_absent()
        e.action_submit_marks()
        self.assertFalse(e.attempt_id.counts)
        self.assertFalse(e.source['backlog'])
        self.assertIsNone(e.source['total'])
        self.assertIsNone(e.source['grade'])
        self.assertEqual(e.source['outcome'], 'deferred')

    def test_t23_projection(self):
        self.marks(self.rows)
        result = self.calculate()
        result.action_submit()
        result.with_user(self.reg).action_approve()
        expected = result._projection()
        # Rollback-only historical fixture. No publication action or ledger writes.
        line = result.sudo().line_ids.filtered(lambda l: l.name == 'MAT101')
        attempt = line.attempt_id
        # A separate inactive snapshot holds the simulated historical revisions.
        prior = line._new('semester.result', student_term_id=result.sudo().student_term_id.id,
                          form_id=self.f.id, name='Historical fixture', version=0, state='returned',
                          author_id=line.author_id.id, snapshot=result.snapshot)
        old = line._new('result.revision', semester_result_id=prior.id, author_id=line.author_id.id,
                        name=line.name, attempt_id=attempt.id, state='published', outcome='failed',
                        grade='F', points=0, total=32, policy=line.policy, published_at=fields.Datetime.now())
        attempt._put(current_id=old.id)
        enrollment = result.sudo().student_term_id.enrollment_id
        official = result._weighted(enrollment, {})
        self.assertEqual(official['cumulative']['weighted'], 0)
        self.assertEqual(official['cumulative']['eligible'], 4)
        self.assertEqual(result._projection(), expected)
        self.assertEqual(attempt.current_id, old)
        other = line._new('result.revision', semester_result_id=prior.id, author_id=line.author_id.id,
                          name=line.name, attempt_id=attempt.id, state='published', outcome='failed',
                          grade='F', points=0, total=32, policy=line.policy, published_at=fields.Datetime.now())
        with self.assertRaisesRegex(ValidationError, 'conflicting'):
            result._projection()
        other._put(supersedes_id=old.id)
        attempt._put(current_id=other.id)
        self.assertEqual(result._projection(), expected)
        self.assertEqual(result._weighted(enrollment, {})['cumulative']['eligible'], 4)

    def approved40(self):
        result = self.calculate()
        result.action_submit()
        review = result.with_user(self.reg)
        review.action_approve()
        return review

    def test_t16_t17_t101(self):
        self.marks(self.rows)
        r = self.approved40()
        release = self.env['gt.cu.result.release'].sudo()
        self.assertFalse(release._portal_rows(self.e.student_id))
        for actor in (self.officer, self.portal, self.head):
            with self.assertRaises(AccessError):
                r.with_user(actor).action_publish_results()
        with self.assertRaises(AccessError):
            r.with_context(allowed_company_ids=[self.b.id, self.a.id]).action_publish_results()
        with patch.object(type(release), '_queue_once', side_effect=ValidationError('Fault injection')):
            with self.assertRaisesRegex(ValidationError, 'Fault injection'):
                r.action_publish_results()
        self.assertFalse(self.e.registration_ids.award_ids)
        self.assertFalse(self.rows.attempt_id.current_id)
        self.assertFalse(release._portal_rows(self.e.student_id))
        self.assertFalse(self.env['gt.cu.result.backlog'].sudo().search([('registration_id', 'in', self.e.registration_ids.ids)]))
        self.assertEqual(r.state, 'approved')
        action = r.action_publish_results()
        self.assertEqual(action, r.action_publish_results())
        published = r.publication_id
        self.assertEqual(published.version, 1)
        published.action_retry_notice()
        self.assertEqual(self.env['gt.cu.result.notice'].sudo().search_count([('release_id', '=', published.id)]), 1)
        info, = release._portal_rows(self.e.student_id)
        self.assertEqual((info['total'], info['term']['gpa']), (432, '6.40'))
        self.assertEqual(float(info['term']['weighted']), 128)
        self.assertEqual(self.e.earned_credits, 16)
        self.assertEqual(self.e.backlogs, 1)
        self.assertEqual(len(self.rows.attempt_id.current_id), 6)
        with self.assertRaises(AccessError):
            published.write(dict(version=2))
        with self.assertRaises(ValidationError):
            self.rows[0].action_cancel()
        self.assertIn('All selected', r.action_publish_batch()['params']['message'])

    def test_t59(self):
        self.marks(self.rows)
        r = self.approved40()
        with self.assertRaisesRegex(ValidationError, 'changed semester totals'), self.env.cr.savepoint():
            r._put(total=r.total + 1)
            r.action_publish_results()
        self.sheets[1].with_user(self.head)._review(self.sheets[1].version, 'reopen', 'Recheck')
        with self.assertRaisesRegex(ValidationError, 'locked'):
            r.action_publish_results()
        self.assertIn(r.name, r.action_publish_batch()['params']['message'])
        self.assertFalse(r.publication_id)
        self.assertFalse(self.e.registration_ids.award_ids)
        r.reason = 'Source changed'
        r.action_return()
        self.assertEqual(r.state, 'returned')

    def test_t55_publication(self):
        self.marks(self.rows[:1])
        self.rows[1].action_absent()
        self.rows[1].action_submit_marks()
        self.marks(self.rows[2:])
        r = self.approved40()
        r.action_publish_results()
        self.assertTrue(self.rows[1].sudo().registration_id.backlog)
        self.assertTrue(self.rows[1].attempt_id.counts)
        self.assertEqual(self.e.backlogs, 1)
        self.assertEqual(r.publication_id.snapshot['lines'][1]['external'], 'Absent')

    def test_t55_deferred_publication(self):
        self.rule._put(absence='deferred')
        self.policy._put(policy_snapshot=dict(self.policy.policy_snapshot, examination=self.rule._snapshot_scale()))
        self.marks(self.rows[:1])
        self.rows[1].action_absent()
        self.rows[1].action_submit_marks()
        self.marks(self.rows[2:])
        r = self.approved40()
        r.action_publish_results()
        self.assertFalse(self.rows[1].attempt_id.counts)
        self.assertFalse(self.rows[1].sudo().registration_id.backlog)
        self.assertFalse(self.e.backlogs)

