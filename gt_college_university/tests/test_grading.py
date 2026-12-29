from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form

from .test_exam_rules import ExamRulesCase


def bands(b=60):
    return [fields.Command.create(dict(name=code, lower=low, upper=high, points=points))
            for code, low, high, points in [
                ('F', 0, 39, 0), ('D', 40, 49, 4), ('C', 50, b-1, 5), ('B', b, 69, 6),
                ('B+', 70, 79, 7), ('A', 80, 84, 8), ('A+', 85, 89, 9), ('O', 90, 100, 10)]]


class TestGrading(ExamRulesCase):
    def scale(self, **kwargs):
        rule = self.approve(**kwargs)
        rule.write(dict(band_ids=bands()))
        return rule

    def activate(self, **kwargs):
        rule = self.scale(**kwargs)
        rule.action_validate_scale()
        rule.action_activate_scale()
        return rule

    def test_t30_overlap_and_validation(self):
        with self.assertRaises(ValidationError):
            self.rule.action_validate_scale()
        rule = self.approve()
        with self.assertRaises(ValidationError):
            rule.action_validate_scale()
        rule.write(dict(band_ids=bands()))
        with self.assertRaises(ValidationError):
            rule.action_activate_scale()
        rule.band_ids[2].write(dict(upper=60))
        with self.assertRaisesRegex(ValidationError, 'overlap at mark 60'):
            rule.action_validate_scale()
        self.assertEqual(rule.scale_status, 'draft')
        self.assertEqual(rule.status, 'validated')

    def test_t118_gap_and_preview(self):
        rule = self.scale()
        plus = rule.band_ids[4]
        plus.unlink()
        with self.assertRaisesRegex(ValidationError, 'covers mark 70'):
            rule.action_validate_scale()
        with Form(rule, view='gt_college_university.grading_form') as form:
            with form.band_ids.new() as band:
                band.name = 'B+'
                band.lower = 70
                band.upper = 79
                band.points = 7
        rule.action_validate_scale()
        rule.action_activate_scale()
        result = rule._grade(25, 45)
        self.assertEqual((result['total'], result['grade'], result['points']), (70, 'B+', 7))
        self.assertEqual(len(rule.band_ids.filtered(lambda line: line.lower <= 70 <= line.upper)), 1)
        action = rule.action_preview_grade()
        wizard = rule.env[action['res_model']].with_context(**action['context']).create(dict(internal='25', external='45'))
        self.assertIn('B+', wizard.result)

    def test_t54_all_whole_marks(self):
        rule = self.activate()
        for total in range(101):
            result = rule._grade(min(30, total), max(0, total-30))
            expected = next((name, points) for high, name, points in [
                (39, 'F', 0), (49, 'D', 4), (59, 'C', 5), (69, 'B', 6), (79, 'B+', 7),
                (84, 'A', 8), (89, 'A+', 9), (100, 'O', 10)] if total <= high)
            self.assertEqual((result['grade'], result['points']), expected, total)
        for marks in [(None, 25), (31, 0), (10, 71), (20, 50.5)]:
            with self.assertRaises(ValidationError):
                rule._grade(*marks)
        self.assertEqual(rule._grade(absent=True)['grade'], 'F')
        self.assertIsNone(rule._grade(absent=True)['total'])

    def test_t54_external_minimum(self):
        rule = self.activate(external_min=28, absence='deferred')
        decision = rule._grade(20, 25)
        self.assertEqual((decision['total'], decision['grade'], decision['points']), (45, 'F', 0))
        self.assertEqual(rule._grade(12, 28)['grade'], 'D')
        self.assertIsNone(rule._grade(absent=True)['grade'])

    def test_t104_new_cohort(self):
        first = self.activate()
        snapshot = first._grade(12, 53)
        batch = self.batch.create(dict(name='BCA Batch B', code='BCAB', program_id=self.bca.id, year_id=self.year.id))
        batch.action_activate()
        semester = self.first.create(dict(batch_id=batch.id, year_id=self.year.id, number=1,
                                          start_date=self.first.start_date, end_date=self.first.end_date))
        semester.action_open()
        self.a1 = self.alloc.create(dict(semester_id=semester.id))
        self.ta = self.assign(self.n, batch=batch, term=semester)
        self.curriculum().action_confirm()
        policy = self.policy.create(dict(semester_id=semester.id, minimum=18, maximum=24))
        policy.action_validate()
        current = self.model.create(dict(self.data, policy_id=policy.id)).with_user(self.officer)
        current.write(self.settings)
        current.action_validate()
        current.write(dict(band_ids=bands(66)))
        current.action_validate_scale()
        current.action_activate_scale()
        self.assertEqual((snapshot['grade'], snapshot['points']), ('B', 6))
        self.assertEqual(current._grade(12, 53)['grade'], 'C')
        self.assertEqual(current._grade(13, 53)['grade'], 'B')
        self.assertEqual(first._grade(12, 53), snapshot)
        self.assertNotEqual(first._snapshot_scale()['policy_id'], current._snapshot_scale()['policy_id'])
        self.assertEqual(first._scale_for_policy(self.policy, first.date_to), first)
        self.assertFalse(first._scale_for_policy(self.policy, '2027-01-01'))
        with self.assertRaises((AccessError, ValidationError)):
            current.write(dict(band_ids=[fields.Command.delete(first.band_ids[0].id)]))

    def test_scale_edit_cancels_validation(self):
        rule = self.scale()
        rule.action_validate_scale()
        rule.band_ids[1].write(dict(points=4.25))
        self.assertEqual(rule.scale_status, 'draft')
        self.assertFalse(rule.scale_checked_by)
        with self.assertRaises(ValidationError):
            rule.action_activate_scale()
        rule.action_validate_scale()
        rule.action_activate_scale()
        self.assertEqual(rule._grade(20, 20)['points'], 4.25)
        count = rule.sudo().history_count
        rule.action_activate_scale()
        self.assertEqual(rule.sudo().history_count, count)
        self.assertEqual(rule.scale_activated_by, self.officer)
        for operation in [lambda: rule.band_ids[1].write(dict(points=4)), lambda: rule.band_ids[0].unlink(),
                          lambda: rule.write(dict(band_ids=bands())), lambda: rule.write(dict(scale_status='draft'))]:
            with self.assertRaises((AccessError, ValidationError)):
                operation()
        self.assertEqual(rule.sudo().history_count, count)

    def test_invalid_inputs_and_coverage(self):
        rule = self.scale()
        line = rule.band_ids[1]
        for vals in [dict(lower=-1), dict(lower=42.5), dict(upper=39), dict(points=-1), dict(points=1.001),
                     dict(points=False), dict(name=' ')]:
            with self.assertRaises(ValidationError):
                line.write(vals)
        for index, vals in [(0, dict(lower=1)), (-1, dict(upper=99)), (-1, dict(upper=101)),
                            (1, dict(points=5)), (0, dict(points=1)), (2, dict(name='d'))]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                rule.band_ids[index].write(vals)
                rule.action_validate_scale()
        self.assertEqual(rule.scale_status, 'draft')

    def test_scale_permissions(self):
        rule = self.scale()
        band = rule.band_ids[1]
        self.assertTrue(band.with_user(self.reg).has_access('read'))
        self.assertFalse(band.with_context(allowed_company_ids=[self.b.id, self.a.id]).has_access('read'))
        for user in (self.portal, self.admin, self.head, self.k.user_id):
            self.assertFalse(band.with_user(user).has_access('read'))
        with self.assertRaises(AccessError):
            band.with_user(self.reg).write(dict(points=4.2))
        with self.assertRaises(AccessError):
            rule.with_user(self.reg).action_validate_scale()
        rule.action_validate_scale()
        self.exam_grant._revoke('Assignment ended')
        with self.assertRaises(AccessError):
            rule.action_activate_scale()
        with self.assertRaises(AccessError):
            band.unlink()
