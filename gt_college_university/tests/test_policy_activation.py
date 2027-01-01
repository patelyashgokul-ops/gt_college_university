from datetime import date
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form

from .test_exam_rules import ExamRulesCase
from .test_grading import bands


class TestPolicyActivation(ExamRulesCase):
    choices = dict(promotion_credits=16, backlog_mode='limited', backlog_limit=1, transcript_mode='all')

    def prepare(self, **kw):
        rule = self.approve(**kw)
        rule.write(dict(band_ids=bands()))
        rule.action_validate_scale()
        rule.action_activate_scale()
        self.policy.write(self.choices)
        return self.policy

    def activate(self, **kw):
        p = self.prepare(**kw)
        p.action_review_policy()
        p.action_activate_policy()
        return p

    def test_t30_incomplete(self):
        p = self.policy
        with self.assertRaises(ValidationError):
            p.action_activate_policy()
        with self.assertRaises(ValidationError):
            p.action_review_policy()
        p.write(self.choices)
        with self.assertRaisesRegex(ValidationError, 'examination rules'):
            p.action_review_policy()
        self.approve()
        with self.assertRaisesRegex(ValidationError, 'grading scale'):
            p.action_review_policy()
        self.rule.write(dict(band_ids=bands()))
        self.rule.action_validate_scale()
        with self.assertRaises(ValidationError):
            p.action_review_policy()
        self.assertFalse(p.activated_on)
        self.assertFalse(p.policy_snapshot)

    def test_t30_form_and_activation(self):
        p = self.prepare()
        with Form(p, view='gt_college_university.policy_settings_form') as form:
            form.transcript_mode = 'effective'
        p.action_review_policy()
        self.assertEqual(p.policy_state, 'reviewed')
        self.assertEqual(p.reviewed_by, self.reg)
        self.assertFalse(p._active_for(self.first, p.date_from))
        p.action_activate_policy()
        self.assertEqual(p.activated_by, self.reg)
        self.assertEqual(p._active_for(self.first, p.date_from), p)
        self.assertEqual(p._active_for(self.first, p.date_to), p)
        self.assertFalse(p._active_for(self.first, '2027-01-01'))
        snapshot = p.policy_snapshot
        self.assertEqual((snapshot['minimum'], snapshot['maximum']), (18, 24))
        self.assertEqual(snapshot['transcript_mode'], 'effective')
        self.assertEqual(snapshot['examination'], self.rule._snapshot_scale())
        self.assertEqual(snapshot['curricula'][0]['id'], self.a1.id)
        count = p.history_count
        p.action_activate_policy()
        self.assertEqual(p.history_count, count)
        with self.assertRaises(ValidationError):
            p.write(dict(backlog_limit=2))
        with self.assertRaises(ValidationError):
            p.write(dict(policy_snapshot={}))
        self.assertEqual(p.policy_snapshot, snapshot)

    def test_edit_requires_new_review(self):
        p = self.prepare()
        p.action_review_policy()
        count = p.history_count
        p.action_review_policy()
        self.assertEqual(p.history_count, count)
        p.write(dict(promotion_credits=16.25))
        self.assertEqual(p.policy_state, 'draft')
        self.assertFalse(p.reviewed_by)
        self.assertFalse(p.policy_snapshot)
        with self.assertRaises(ValidationError):
            p.action_activate_policy()
        p.action_review_policy()
        self.a1._cancel('Changed curriculum requirements')
        self.assertEqual((p.status, p.policy_state), ('review', 'draft'))
        with self.assertRaises(ValidationError):
            p.action_activate_policy()

    def test_promotion_and_modes(self):
        p = self.prepare()
        for vals in [dict(backlog_limit=-1), dict(backlog_limit=1.5), dict(promotion_credits=25),
                     dict(promotion_credits=1.111), dict(promotion_credits=-1)]:
            with self.assertRaises(ValidationError):
                p.write(vals)
        for vals in [dict(transcript_mode=False), dict(backlog_mode='none', backlog_limit=1),
                     dict(backlog_mode='limited', backlog_limit=0), dict(promotion_credits=21)]:
            p.write(dict(self.choices, **vals))
            with self.assertRaises(ValidationError):
                p.action_review_policy()
        p.write(self.choices)
        p.action_review_policy()
        p.action_activate_policy()
        self.assertTrue(p._promotion_check(16, 1)['eligible'])
        self.assertEqual(p._promotion_check(15, 1)['credit_shortage'], 1)
        self.assertEqual(p._promotion_check(16, 2)['excess_backlogs'], 1)
        self.assertEqual(p._promotion_check(15.75, 1)['credit_shortage'], .25)

    def test_t65_best_points(self):
        p = self.activate(selection='best', tie_break='last')
        self.assertEqual(p.policy_snapshot['examination']['tie_break'], 'last')
        decisions = [self.rule._grade(20, 41), self.rule._grade(20, 45)]
        self.assertEqual([d['points'] for d in decisions], [6, 6])
        for _ in range(2):
            self.assertIs(self.rule._effective_attempt(decisions), decisions[1])
        self.assertIs(self.rule._effective_attempt(decisions[::-1]), decisions[0])
        self.assertEqual([d['total'] for d in decisions], [61, 65])
        with self.assertRaises(ValidationError):
            self.rule._effective_attempt([dict(total=65)])

    def test_t65_earliest(self):
        self.activate(selection='best', tie_break='first')
        decisions = [self.rule._grade(20, 41), self.rule._grade(20, 45)]
        self.assertIs(self.rule._effective_attempt(decisions), decisions[0])

    def stage(self, old):
        action = old.action_revision()
        wizard = old.env[action['res_model']].with_context(**action['context'])
        new = old.browse(wizard.create(dict(date_from='2026-10-01', reason='New grading cutoffs')).action_confirm()['res_id'])
        new.action_validate()
        return new

    def test_missed_start(self):
        old = self.activate()
        new = self.stage(old)
        with self.assertRaises(ValidationError):
            new.action_defer_policy()
        with patch('odoo.addons.gt_college_university.models.roles.utc_today', return_value=date(2026, 10, 2)):
            new.action_defer_policy()
        self.assertEqual(new.date_from, date(2026, 10, 2))
        self.assertEqual(old._active_for(self.first, new.date_from), old)

    def test_unactivated_predecessor(self):
        old = self.policy
        self.stage(old)
        self.assertFalse(old._active_for(self.first, old.date_from))

    def test_t104_cutover(self):
        old = self.activate()
        original = old.policy_snapshot
        new = self.stage(old)
        self.assertEqual(old.status, 'valid')
        self.assertEqual(old._applicable(self.first, new.date_from), old)
        self.assertEqual(old._active_for(self.first, new.date_from), old)
        with self.assertRaises(ValidationError):
            new.action_revision()
        rule = self.model.create(dict(self.data, policy_id=new.id)).with_user(self.officer)
        rule.write(self.settings)
        rule.action_validate()
        rule.write(dict(band_ids=bands(66)))
        rule.action_validate_scale()
        rule.action_activate_scale()
        new.write(dict(self.choices, transcript_mode='effective'))
        new.action_review_policy()
        new.action_activate_policy()
        self.assertEqual(old.date_to, date(2026, 9, 30))
        self.assertEqual(old.policy_state, 'superseded')
        self.assertEqual(old._active_for(self.first, old.date_to), old)
        self.assertEqual(old._active_for(self.first, new.date_from), new)
        self.assertEqual(old.policy_snapshot, original)
        self.assertEqual(self.rule._grade(12, 53)['grade'], 'B')
        self.assertEqual(rule._grade(12, 53)['grade'], 'C')
        self.assertEqual(new.policy_snapshot['version'], 2)

    def test_authority(self):
        p = self.prepare()
        for user in (self.officer, self.portal, self.head, self.principal, self.admin):
            with self.assertRaises(AccessError):
                p.with_user(user).action_review_policy()
            with self.assertRaises(AccessError):
                p.with_user(user).write(self.choices)
        p.action_review_policy()
        with self.assertRaises(AccessError):
            p.with_context(allowed_company_ids=[self.b.id, self.a.id]).action_activate_policy()
        self.grants.search([('user_id', '=', self.reg.id), ('company_id', '=', self.a.id)])._revoke('New Registrar')
        with self.assertRaises(AccessError):
            p.action_activate_policy()

    def _check_selection(self, mode, expected):
        from ..models.breakdown import calculate
        policy = self.activate(selection=mode, tie_break='last' if mode == 'best' else False)
        snapshot = policy.policy_snapshot['examination']
        def sitting(n, score):
            row = self.rule._grade(12, score - 12)
            return dict(row, number=n, policy=snapshot)
        item = dict(term=1, subject=1, credits=4, attempts=[sitting(2, 65), sitting(1, 80)])
        result = calculate([item])['terms'][1]
        self.assertEqual(result['rows'][0]['selected']['number'], expected)
        self.assertEqual(result['earned'], 4)
        item['attempts'][1] = sitting(1, 61)
        self.assertEqual(calculate([item])['terms'][1]['rows'][0]['selected']['number'], 2)

    def test_t64_latest(self):
        self._check_selection('latest', 2)

    def test_t64_t65_best(self):
        self._check_selection('best', 1)

