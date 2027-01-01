from odoo import Command
from odoo.exceptions import AccessError, ValidationError

from ..models import roles
from .test_reexam import ReexamCase


class TestCorrection(ReexamCase):
    def draft(self, value='53', reason='Transcription error'):
        source = self.math_reg.attempt_ids.sorted('number')[0].current_id
        return self.s.env['gt.cu.result.correction'].create(dict(
            source_id=source.id, proposed=value, reason=reason, evidence='Signed script 42'))

    def request(self, value='53'):
        c = self.draft(value)
        c.action_request()
        return c.with_user(self.reg)

    def test_t57_t59(self):
        self.original()
        with self.assertRaises(ValidationError):
            self.draft(reason=' ').action_request()
        c = self.request()
        self.officer.sudo().write({'group_ids': [Command.link(self.env.ref('gt_college_university.group_registrar').id)]})
        self.grants.create(dict(user_id=self.officer.id, role='registrar', date_from=roles.utc_today()))
        self.assertIn('registrar', self.grants.with_user(self.officer)._current().mapped('role'))
        with self.assertRaises(AccessError):
            c.with_user(self.officer).action_approve()
        with self.assertRaises(AccessError):
            c.write({'state': 'published'})
        with self.assertRaises(AccessError):
            c.with_user(self.officer).write({'proposed': '54'})
        with self.assertRaises(AccessError):
            c.with_user(self.actor).read(['evidence'])
        c.source_id.attempt_id.entry_id._put(external='19')
        with self.assertRaises(ValidationError):
            c.action_approve()
        self.assertEqual(self.e.latest_release_id, self.first)
        self.assertEqual(self.e.earned_credits, 16)
        self.assertEqual(self.math_reg.effective_id.total, 32)
        self.assertEqual(len(self.math_reg.attempt_ids), 1)
        c.decision = 'Check evidence'
        c.action_return()
        self.assertEqual(c.state, 'returned')

    def test_t58_t60(self):
        self.original()
        c = self.request()
        other = self.request()
        c.action_approve()
        passed = c.release_id
        self.assertEqual(passed.snapshot['term']['gpa'], '7.60')
        self.assertEqual(self.math_reg.effective_id.total, 65)
        self.assertEqual(self.bk.state, 'cleared')
        self.assertEqual(self.e.earned_credits, 20)
        self.assertEqual(c.source_id.grade, 'F')
        self.assertEqual(c.replacement_id.supersedes_id, c.source_id)
        self.assertEqual(c.action_approve()['res_id'], passed.id)
        self.assertEqual(self.e.latest_release_id, passed)
        self.assertEqual(len(self.math_reg.award_ids), 1)
        with self.assertRaises(ValidationError):
            other.action_approve()
        other.decision = 'Duplicate'
        other.action_reject()
        reverse = self.request('20')
        reverse.action_approve()
        self.assertEqual(reverse.release_id.snapshot['term']['gpa'], '6.40')
        self.assertEqual(self.e.earned_credits, 16)
        self.assertEqual(self.math_reg.effective_id.total, 32)
        self.assertEqual(len(self.math_reg.attempt_ids), 1)
        self.assertEqual(passed.snapshot['term']['gpa'], '7.60')
        self.assertTrue(self.e.promotion_review_required and self.e.graduation_review_required
                        and self.e.document_review_required)

    def older(self, policy, mark, number, gpa):
        self.original(selection=policy, tie_break='last')
        r = self.signup(self.session())
        self.mark(r.entry_id, 53)
        self.release(r.entry_id.form_id)
        c = self.request(mark)
        c.action_approve()
        for _ in range(2):
            c.release_id.action_recalculate()
            self.assertEqual(self.math_reg._effective().attempt_id.number, number)
        self.assertEqual(c.release_id.snapshot['term']['gpa'], gpa)
        self.assertEqual(len(self.math_reg.attempt_ids), 2)
        self.assertEqual(self.e.earned_credits, 20)
        self.assertEqual(len(self.math_reg.award_ids), 1)

    def test_t64_latest(self):
        self.older('latest', '68', 2, '7.60')

    def test_t64_best(self):
        self.older('best', '68', 1, '8.00')

    def test_t65(self):
        self.older('best', '49', 2, '7.60')
