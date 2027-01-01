import logging
from datetime import date
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError

from .test_exam_entry import EntryCase
from .test_subject import DEMO


_logger = logging.getLogger(__name__)


class ReexamCase(EntryCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(fields.Date, 'today', return_value=date(2026, 11, 19)))
        self.student = self.e.student_id
        self.actor = self.e.env['res.users'].with_context(no_reset_password=True).create(dict(
            login='repeat41@example.org', partner_id=self.student.partner_id.id,
            company_id=self.a.id, company_ids=[Command.set(self.a.ids)],
            group_ids=[Command.set([self.env.ref('base.group_portal').id])]))
        self.apps = self.e.env['gt.cu.reexam'].with_user(self.actor)
        for day, ((code, *_), score) in enumerate(zip(DEMO, (25, 12, 24, 25, 26, 28))):
            self.paper(self.s, code, day)
            p = self.periods.filtered(lambda x: x.code == code)
            sheet = p._add_assessment('test', 'Internal', 30)
            sheet._save(sheet.version, self.entries(sheet, [score]), 'submit')
            sheet.with_user(self.head)._review(sheet.version, 'approve')
        self.publish()
        self.f = self.form37()
        self.f.action_register()

    def original(self, external=20, **kw):
        if kw:
            self.rule._put(**kw)
            self.policy._put(policy_snapshot=dict(self.policy.policy_snapshot, examination=self.rule._snapshot_scale()))
        for e, score in zip(self.f.entry_ids.sorted('id'), (55, external, 51, 45, 59, 62)):
            self.mark(e, score)
        self.first = self.release(self.f)
        self.bk = self.e.env['gt.cu.result.backlog'].search([('registration_id', 'in', self.e.registration_ids.ids)])
        self.math_reg = self.bk.registration_id

    def mark(self, e, score):
        e.action_present()
        e.external = str(score)
        e.action_submit_marks()

    def release(self, form):
        r = form.env['gt.cu.semester.result'].browse(form.action_calculate()['res_id'])
        r.action_submit()
        review = r.with_user(self.reg)
        review.action_approve()
        review.action_publish_results()
        return review.publication_id

    def session(self, day=8):
        s = self.session36(kind='backlog', name=f'Repeat {day}', exam_start=date(2026, 11, day+2))
        self.paper(s, 'MAT101', day)
        s.action_validate()
        s.action_publish()
        return s

    def apply(self, s):
        return self.apps._apply(self.student, self.bk.id, s.id).with_env(s.env)

    def signup(self, s):
        r = self.apply(s)
        r.action_verify()
        r.action_register()
        return r


class TestReexam(ReexamCase):
    def test_t19_t20_t21_t22_t23_t100(self):
        self.original()
        s = self.session()
        with self.assertRaises(AccessError):
            self.apps.with_user(self.portal)._apply(self.student, self.bk.id, s.id)
        r = self.apply(s)
        self.assertEqual(self.apply(s), r)
        self.assertEqual(self.e.earned_credits, 16)
        with self.assertRaises(ValidationError):
            r.action_register()
        r.action_verify()
        r.action_register()
        r.action_register()
        self.assertEqual(len(self.math_reg.attempt_ids), 1)
        self.assertEqual(len(r.entry_id.form_id._active()), 1)
        self.mark(r.entry_id, 53)
        self.assertEqual(r.entry_id.attempt_id.carry_id.internal, 12)
        self.assertEqual(self.math_reg.effective_id.grade, 'F')
        new = self.release(r.entry_id.form_id)
        self.assertEqual(new.prior_id, self.first)
        self.assertEqual(new.snapshot['total'], 465)
        self.assertEqual(new.snapshot['term']['gpa'], '7.60')
        self.assertEqual(float(new.snapshot['term']['weighted']), 152)
        self.assertEqual(self.e.earned_credits, 20)
        self.assertEqual(self.bk.state, 'cleared')
        self.assertEqual(len(self.math_reg.award_ids), 1)
        for _ in range(2):
            self.assertEqual(new.action_recalculate()['res_id'], new.id)
            self.assertEqual(new.result_id._weighted(self.e, {})['cumulative']['gpa'], '7.60')
        self.assertEqual(len(self.e.registration_ids), 6)
        self.assertEqual(self.math_reg.attempt_ids.sorted('number').mapped('current_id.total'), [32, 65])
        with self.assertRaisesRegex(ValidationError, 'already passed'):
            self.apply(s)

    def test_t61_t102(self):
        self.original(repeat_limit=1)
        s = self.session()
        with patch('odoo.addons.gt_college_university.models.roles.utc_today', return_value=date(2026,11,1)):
            with self.assertRaisesRegex(ValidationError, 'closed'):
                self.apply(s)
        r = self.signup(s)
        r.action_cancel()
        self.assertEqual(r.entry_id.state, 'cancelled')
        self.assertEqual(len(self.math_reg.attempt_ids), 1)
        r = self.signup(s)
        self.mark(r.entry_id, 23)
        with self.assertRaises(ValidationError):
            r.action_cancel()
        self.release(r.entry_id.form_id)
        with self.assertRaisesRegex(ValidationError, '2 of 2'):
            self.apply(self.session(10))
        self.assertEqual(len(self.math_reg.attempt_ids), 2)

    def test_t62(self):
        self.original(13)
        for day, score, expected in [(8, 23, 16), (10, 53, 20)]:
            app = self.signup(self.session(day))
            self.mark(app.entry_id, score)
            self.release(app.entry_id.form_id)
            self.assertEqual(self.e.earned_credits, expected)
            self.assertEqual(self.e.backlogs, int(expected == 16))
        self.assertEqual(self.math_reg.attempt_ids.sorted('number').mapped('current_id.total'), [25, 35, 65])
        _logger.info('T62 totals %s credits %s backlog %s', self.math_reg.attempt_ids.sorted('number').mapped('current_id.total'),
                     self.math_reg.award_ids.credits, self.bk.state)
        self.assertEqual(self.math_reg.award_ids.credits, 4)
        self.assertEqual(self.bk.state, 'cleared')

    def test_t63(self):
        self.original(carry='fresh')
        r = self.signup(self.session())
        e = r.entry_id
        e.action_present()
        e.external = '47'
        with self.assertRaisesRegex(ValidationError, 'HOD-approved'):
            e.action_submit_marks()
        r.action_request_marks()
        m = self.e.env['gt.cu.repeat.mark'].search([('application_id','=',r.id)]).with_user(self.prof)
        m.raw = '18'
        m.action_submit()
        with self.assertRaises(ValidationError):
            e.action_submit_marks()
        m.with_user(self.head).action_approve()
        e.action_submit_marks()
        self.release(e.form_id)
        self.assertEqual(self.math_reg.effective_id.total, 65)
        self.assertEqual(self.math_reg.effective_id.internal, 18)
        self.assertFalse(e.attempt_id.carry_id)
        self.assertEqual(r.source_id.internal, 12)
        _logger.info('T63 old internal %s new HOD mark %s (record %s) + %s = %s/%s',
                     r.source_id.internal, m.raw, m.id, e.external, self.math_reg.effective_id.total,
                     self.math_reg.effective_id.grade)
