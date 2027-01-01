from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError

from .test_reexam import ReexamCase


class TestProgression(ReexamCase):
    def setUp(self):
        super().setUp()
        self.student_record = self.e.with_user(self.reg)
        self.term = self.student_record.term_ids
        self.reviews = self.student_record.env['gt.cu.academic.review']

    def check(self, promotion=False):
        action = self.term.action_check_promotion() if promotion else self.student_record.action_check_eligibility()
        return self.reviews.browse(action['res_id'])

    def test_t67_t68(self):
        self.assertIn('No published results', self.check(True).grounds)
        self.original()
        if not self.batch.semester_ids.filtered(lambda s: s.number == 2):
            self.e._new('semester', batch_id=self.batch.id, name='Semester 2', code='S2', number=2)
        with self.assertRaises(AccessError):
            self.term.with_user(self.officer).action_check_promotion()
        row = self.term.sudo()._published_basis()
        for credits, count, reason in [(15, 1, 'Missing credits 1'), (16, 2, 'Excess backlogs 1')]:
            with patch.object(type(self.e), '_published_rows',
                              return_value=[dict(row, passed={'example': credits}, backlogs=count)]):
                hold = self.check(True)
                self.assertEqual(hold.grounds, reason)
                with self.assertRaises(ValidationError):
                    hold.action_promote()
                self.assertEqual(len(self.e.term_ids), 1)
        self.assertIn('Missing published semesters', self.check().grounds)
        review = self.check(True)
        self.assertEqual((review.earned, review.backlogs), (16, 1))
        self.assertEqual(review.action_promote(), review.action_promote())
        self.assertEqual(len(self.e.term_ids), 2)
        self.assertEqual(self.bk.registration_id.student_term_id, self.term)
        self.assertEqual(self.bk.state, 'active')
        with self.assertRaises(AccessError):
            review.write(dict(state='completed'))

    def six_terms(self):
        original = type(self.e)._published_rows

        def rows(e, terms):
            current = original(e, terms)
            return current + [dict(number=n, release=100+n, reference=f'Fixture {n}', policy=n, version=1,
                                   passed={f'core-{n}': 20}, core={f'core-{n}': 'Core'}, pending=False,
                                   backlogs=0) for n in range(2, 7)]

        self.enterContext(patch.object(type(self.e), '_published_rows', rows))

    def correct(self, mark):
        c = self.s.env['gt.cu.result.correction'].create(dict(
            source_id=self.math_reg.effective_id.id, proposed=str(mark), reason='Recheck', evidence='Signed paper'))
        c.action_request()
        c.with_user(self.reg).action_approve()

    def test_t69_t70(self):
        self.original()
        self.six_terms()
        raj = self.check()
        self.assertEqual(raj.earned, 116)
        self.assertIn('Missing credits 4', raj.grounds)
        self.assertIn('MAT101', raj.grounds)
        with self.assertRaises(ValidationError):
            raj.action_complete()
        with self.assertRaises(ValidationError):
            self.student_record._require_final_issue()
        rows = self.e._published_rows(self.term.sudo())
        rows[0]['passed']['elective'] = 4
        rows[0]['backlogs'] = 0
        with patch.object(type(self.e), '_published_rows', return_value=rows):
            meera = self.check()
            self.assertEqual(meera.earned, 120)
            self.assertIn('missing core MAT101', meera.grounds)
            with self.assertRaises(ValidationError):
                meera.action_complete()
            with self.assertRaises(ValidationError):
                self.student_record._require_final_issue()
        self.correct(53)
        neel = self.check()
        self.assertEqual((neel.state, neel.earned, self.e.student_status), ('eligible', 120, 'active'))
        with self.assertRaises(AccessError):
            neel.with_user(self.officer).action_complete()
        neel.action_complete()
        self.assertEqual(self.e.student_status, 'completed')
        self.assertTrue(self.e.status_since and neel.decided_at)
        self.student_record._require_final_issue()
        self.correct(20)
        with self.assertRaises(ValidationError):
            self.student_record._require_final_issue()
        self.assertEqual(neel.state, 'completed')
        self.assertTrue(self.e.graduation_review_required)

    def test_t119(self):
        self.original()
        self.six_terms()
        self.correct(53)
        prior = self.check()
        self.assertEqual(prior.state, 'eligible')
        self.correct(20)
        with self.assertRaises(ValidationError):
            prior.action_complete()
        current = self.check()
        self.assertEqual((prior.state, prior.earned), ('eligible', 120))
        self.assertEqual((current.state, current.earned), ('hold', 116))
        self.assertIn('missing core MAT101', current.grounds)
        with self.assertRaises(ValidationError):
            self.student_record._require_final_issue()
