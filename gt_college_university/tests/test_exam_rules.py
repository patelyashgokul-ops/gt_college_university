from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form

from .test_allocation import AllocationCase


class ExamRulesCase(AllocationCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.term = cls.first.env['gt.cu.term'].create(dict(
            name='BCA Semester One', code='BCA1', start_date=cls.first.start_date, end_date=cls.first.end_date))
        cls.term.action_activate()
        cls.exam_grant = cls.grants.create(dict(user_id=cls.officer.id, role='examiner', term_id=cls.term.id))
        cls.settings = dict(internal_max=30, external_max=70, pass_total=40, absence='failure', repeat_limit=2,
                            carry='carry', selection='latest', denominator='include')

    def setUp(self):
        super().setUp()
        self.curriculum().action_confirm()
        self.policy = self.first.env['gt.cu.policy'].create(dict(semester_id=self.first.id, minimum=18, maximum=24))
        self.policy.action_validate()
        self.model = self.policy.env['gt.cu.exam.rules']
        self.data = dict(policy_id=self.policy.id, term_id=self.term.id)
        self.rule = self.model.create(self.data).with_user(self.officer)

    def approve(self, **kw):
        self.rule.write(dict(self.settings, **kw))
        self.rule.action_save_rules()
        self.rule.action_validate()
        return self.rule


class TestExamRules(ExamRulesCase):
    def test_t30_invalid_limits(self):
        for kw in [dict(internal_min=31), dict(external_min=71), dict(pass_total=101),
                   dict(internal_max=-1), dict(external_max=70.5), dict(repeat_limit=-1), dict(pass_total=False)]:
            with self.assertRaises(ValidationError):
                self.rule.write(dict(self.settings, **kw))
        self.assertEqual(self.rule.internal_max, 0)
        self.assertEqual(self.rule.history_count, 0)
        self.assertEqual(self.rule.sudo().history_count, 1)
        with self.assertRaises(ValidationError):
            self.rule.action_validate()
        with self.assertRaises(ValidationError):
            self.model.create(self.data)

    def test_t54_inclusive(self):
        rule = self.approve()
        for total in [0, 39, 40, 59, 60, 70, 85, 90, 100]:
            result = rule._decision(min(30, total), max(0, total-30))
            self.assertEqual(result['total'], total)
            self.assertEqual(result['outcome'], 'passed' if total >= 40 else 'failed')
        for marks in [(None, 40), (20, None), (31, 40), (30, 71), (1, -1), (False, 40), (25, 40.5)]:
            with self.assertRaises(ValidationError):
                rule._decision(*marks)

    def test_t54_components(self):
        rule = self.approve(external_min=28, internal_min=12)
        self.assertEqual(rule._decision(20, 25)['outcome'], 'failed')
        self.assertEqual(rule._decision(11, 70)['outcome'], 'failed')
        self.assertEqual(rule._decision(12, 28)['outcome'], 'passed')

    def test_t55_absence(self):
        rule = self.rule
        rule.write(dict(self.settings, absence='undecided'))
        self.assertEqual(rule._decision(absent=True)['outcome'], 'blocked')
        with self.assertRaises(ValidationError):
            rule.action_validate()
        self.approve()
        self.assertEqual(rule._decision(absent=True), dict(outcome='failed', counts=True, backlog=True, total=None))
        with self.assertRaises(ValidationError):
            rule._decision(20, 0, absent=True)

    def test_t55_defer_and_latest(self):
        rule = self.approve(absence='deferred')
        self.assertEqual(rule._decision(absent=True), dict(outcome='deferred', counts=False, backlog=False, total=None))
        self.assertEqual(rule._effective_attempt([rule._decision(25, 60), rule._decision(20, 20)])['total'], 40)

    def test_best_and_repeat_limit(self):
        self.rule.write(dict(self.settings, selection='best'))
        with self.assertRaises(ValidationError):
            self.rule.action_validate()
        attempts = [dict(total=65, points=6, n=1), dict(total=65, points=6, n=2), dict(total=59, points=5, n=3)]
        self.assertEqual(self.approve(selection='best', tie_break='last')._effective_attempt(attempts)['n'], 2)
        with self.assertRaises(ValidationError):
            self.rule._effective_attempt(attempts + [dict(total=100)])

    def test_t104_frozen_revision(self):
        old = self.approve()
        snapshot = old._snapshot_rules()
        old.action_validate()
        self.assertEqual(old.sudo().history_count, 3)
        with self.assertRaises(ValidationError):
            old.write(dict(pass_total=65))
        action = self.policy.action_revision()
        wizard = self.policy.env[action['res_model']].with_context(**action['context'])
        new = self.policy.browse(wizard.create(dict(date_from='2026-10-01', reason='Updated pass minimum')).action_confirm()['res_id'])
        new.action_validate()
        form = Form(self.model)
        form.policy_id = new
        form.term_id = self.term
        with self.assertRaises(AccessError):
            self.model.create(dict(self.data, policy_id=new.id, pass_total=55))
        second = form.save().with_user(self.officer)
        second.write(dict(self.settings, pass_total=66))
        second.action_validate()
        self.assertEqual(old._snapshot_rules(), snapshot)
        self.assertEqual((old.version, second.version), (1, 2))
        self.assertEqual(old._decision(12, 53)['outcome'], 'passed')
        self.assertEqual(second._decision(12, 53)['outcome'], 'failed')
        self.assertLess(old.date_to, second.date_from)
        self.assertEqual(old._for_policy(self.policy, old.date_to), old)
        self.assertFalse(old._for_policy(self.policy, second.date_from))
        self.assertEqual(second._for_policy(new, second.date_from), second)

    def test_explicit_repeat_decision(self):
        with self.assertRaises(ValidationError):
            self.approve(repeat_limit=0)
        rule = self.approve(repeat_limit=0, no_repeats=True)
        with self.assertRaises(ValidationError):
            rule._effective_attempt([dict(total=0), dict(total=70)])

    def test_wrong_term(self):
        other = self.term.create(dict(name='Other Term', code='OTHER', start_date=self.first.start_date,
                                      end_date=self.first.end_date))
        other.action_activate()
        self.exam_grant._revoke('Changed assignment')
        self.grants.create(dict(user_id=self.officer.id, role='examiner', term_id=other.id))
        self.assertFalse(self.rule.search([]))
        with self.assertRaises(AccessError):
            self.rule.write(self.settings)

    def test_t74_scope(self):
        for actor in (self.portal, self.head, self.k.user_id, self.admin, self.principal):
            self.assertFalse(self.rule.with_user(actor).has_access('read'))
        with self.assertRaises(AccessError):
            self.rule.with_context(allowed_company_ids=[self.b.id, self.a.id]).search([])
        self.assertFalse(self.model.with_context(allowed_company_ids=[self.b.id, self.a.id]).search([]))
        with self.assertRaises(AccessError):
            self.rule.with_user(self.reg).write(self.settings)
        with self.assertRaises(AccessError):
            self.rule.with_user(self.reg).action_validate()
        with self.assertRaises(AccessError):
            self.rule.create(self.data)
        with self.assertRaises(AccessError):
            self.rule.write(dict(status='validated'))
        with self.assertRaises(AccessError):
            self.rule.unlink()
        self.exam_grant._revoke('Assignment ended')
        self.assertFalse(self.rule.has_access('read'))
        with self.assertRaises(AccessError):
            self.rule.action_validate()

    def test_form_and_evidence(self):
        with Form(self.rule) as form:
            form.internal_max = 30
            form.external_max = 70
            form.pass_total = 40
            form.absence = 'failure'
            form.selection = 'latest'
            form.carry = 'carry'
            form.denominator = 'include'
            form.repeat_limit = 1
        self.rule.action_validate()
        self.assertEqual(self.rule.validated_by, self.officer)
        self.assertEqual(self.rule.total_max, 100)
        self.assertEqual(self.rule.sudo().history_count, 3)
