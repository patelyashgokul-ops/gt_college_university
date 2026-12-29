from odoo.exceptions import AccessError, ValidationError

from .test_merit import MeritCase


class TestTieRule(MeritCase):
    def setUp(self):
        super().setUp()
        self.a = self.approved(1)
        self.b = self.approved(2, '82', '100')
        self.start = self.generate().with_user(self.reg)
        self.wizards = self.start.env['gt.cu.tie.wizard']

    def dialog(self, action, **vals):
        return self.wizards.with_context(**action['context']).create(dict(reason='School register 101', **vals))

    def approve(self, run, subjects='Mathematics'):
        wizard = self.dialog(run.action_set_tie_rule(), subjects=subjects)
        return self.start.browse(wizard.action_confirm()['res_id'])

    def resolve(self, run, scores):
        wizard = self.dialog(run.action_resolve_ties())
        for row in wizard.entry_ids:
            row.percentages = scores[row.line_id.application_id.id]
        return self.start.browse(wizard.action_confirm()['res_id'])

    def test_t34_last_seat(self):
        self.assertFalse(self.start._can_offer())
        with self.assertRaises(ValidationError):
            self.start.action_resolve_ties()
        rule = self.approve(self.start)
        self.assertEqual(rule.rule_by, self.reg)
        self.assertFalse(rule._can_offer())
        result = self.resolve(rule, {self.a.id: '75', self.b.id: '80'})
        self.assertEqual(result.evidence_by, self.reg)
        self.assertTrue(result._can_offer())
        self.assertEqual(result.line_ids.mapped('tie_values'), ['80.00', '75.00'])
        self.assertEqual(result.line_ids.mapped('projection'), ['inside', 'outside'])
        self.assertEqual((self.b.rank, self.a.rank), (1, 2))
        self.assertEqual(self.start.line_ids.mapped('rank'), [1, 1])
        again = self.generate()
        self.assertEqual(again.line_ids.application_id.ids, [self.b.id, self.a.id])
        self.assertEqual(again.evidence_at, result.evidence_at)
        self.assertFalse(result._can_offer())
        with self.assertRaises(ValidationError):
            self.a.with_user(self.reg).action_offer()
        self.publish(again)
        self.b.with_user(self.reg).action_offer()

    def test_ordered_values_and_change(self):
        rule = self.approve(self.start, 'Mathematics, Physics')
        equal = self.resolve(rule, {self.a.id: '80, 70', self.b.id: '80,70'})
        self.assertEqual(equal.boundary, 2)
        self.assertFalse(equal._can_offer())
        result = self.resolve(equal, {self.a.id: '80, 70', self.b.id: '80,71'})
        self.assertEqual(self.b.rank, 1)
        changed = self.approve(result, 'Physics, Mathematics')
        self.assertFalse(changed.evidence_by)
        self.assertEqual(changed.boundary, 2)
        self.assertEqual(result.line_ids[0].tie_values, '80.00, 71.00')
        self.assertFalse(result._can_offer())

    def test_validation(self):
        for subjects in ('Math,', 'Math, math', '  '):
            with self.assertRaises(ValidationError):
                self.approve(self.start, subjects)
        rule = self.approve(self.start)
        for invalid in ('-1', '100.01', '80.001', 'NaN', '', '80,20'):
            with self.assertRaises(ValidationError):
                self.resolve(rule, {self.a.id: '75', self.b.id: invalid})
        with self.assertRaises(ValidationError):
            self.dialog(rule.action_resolve_ties(), entry_ids=[]).action_confirm()
        self.assertFalse(rule._can_offer())

    def test_stale_and_permissions(self):
        with self.assertRaises(AccessError):
            self.start.with_user(self.officer).action_set_tie_rule()
        dialog = self.dialog(self.start.action_set_tie_rule(), subjects='Math')
        self.generate()
        with self.assertRaises(ValidationError):
            dialog.action_confirm()
        with self.assertRaises(AccessError):
            self.start.write({'tie_rule': 'Math'})

    def test_t116_new_equal_candidate(self):
        result = self.resolve(self.approve(self.start), {self.a.id: '75', self.b.id: '80'})
        self.approved(3)
        self.assertFalse(result._can_offer())
        again = self.generate()
        self.assertEqual((again.boundary, again.tie_count), (3, 3))
        self.assertFalse(again._can_offer())
        self.assertEqual(result.line_ids.mapped('rank'), [1, 2])
