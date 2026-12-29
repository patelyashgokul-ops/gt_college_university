from odoo.exceptions import AccessError, ValidationError

from .test_duplicate_review import IdentityCase


class MeritCase(IdentityCase):
    def setUp(self):
        super().setUp()
        self.intake.write({'minimum_percentage': '35'})
        self.pool = self.intake.with_user(self.officer)
        self.runs = self.pool.env['gt.cu.merit.run']

    def approved(self, n, marks='410', maximum='500'):
        app = self.candidate(name=f'Applicant {n}', email=f'merit{n}@example.com',
                             phone=f'999991{n:04}', marks=marks, maximum=maximum)
        app._check_identity(f'MERIT-{n}')
        app.action_approve()
        return app

    def publish(self, run):
        seats = self.env['gt.cu.seat.list'].with_user(self.reg).browse(run.action_allocate_seats()['res_id'])
        seats.action_review()
        seats.action_approve()
        seats.action_publish()
        return seats

    def generate(self):
        return self.runs.browse(self.pool.action_generate_merit()['res_id'])


class TestMerit(MeritCase):
    def test_t03_unrounded(self):
        lower = self.approved(1, '8199.99', '10000')
        higher = self.approved(2)
        self.assertEqual(lower.score, higher.score)
        run = self.generate()
        self.assertEqual(run.line_ids.application_id.ids, [higher.id, lower.id])
        self.assertEqual((higher.rank, lower.rank, run.inside, run.outside), (1, 2, 1, 1))
        self.assertFalse(run.tie_count)
        with self.assertRaises(ValidationError):
            lower.with_user(self.reg).action_offer()
        self.publish(run)
        higher.with_user(self.reg).action_offer()
        revised = self.generate()
        self.assertEqual((revised.ranked_count, revised.free_seats, revised.inside), (1, 0, 0))
        self.assertEqual(revised.line_ids.application_id, lower)

    def test_t34_unresolved(self):
        first = self.approved(1)
        self.approved(2, '82', '100')
        run = self.generate()
        self.assertEqual((run.tie_count, run.boundary, run.inside, run.outside), (2, 2, 0, 0))
        self.assertEqual(run.line_ids.mapped('rank'), [1, 1])
        with self.assertRaises(ValidationError):
            first.with_user(self.reg).action_offer()
        self.assertEqual(self.pool._available(), 1)
        self.assertEqual(self.generate().line_ids.application_id, run.line_ids.application_id)

    def test_t116_changed_pool(self):
        high = self.approved(1)
        next_app = self.approved(2, '390')
        run = self.generate()
        reg = high.with_user(self.reg)
        reg.write({'reason': 'Withdrawn before selection'})
        reg.action_withdraw()
        self.assertFalse(high.rank)
        self.assertFalse(run._can_offer())
        with self.assertRaises(ValidationError):
            next_app.with_user(self.reg).action_offer()
        new = self.runs.browse(run.action_recalculate()['res_id'])
        self.assertEqual((new.number, next_app.rank, new.ranked_count), (2, 1, 1))
        self.assertEqual(run.line_ids.mapped('rank'), [1, 2])
        self.assertEqual(run.line_ids.mapped('marks'), ['410', '390'])
        self.assertTrue(new._can_offer())

    def test_new_approval_and_capacity(self):
        self.approved(1)
        run = self.generate()
        self.assertIn('Current', run.review)
        self.approved(2, '420')
        self.assertIn('Recalculate', run.review)
        run = self.generate()
        self.intake._put(capacity=2)
        self.assertFalse(run._can_offer())
        self.assertEqual(self.generate().inside, 2)
        self.assertEqual(run.capacity, 1)

    def test_release_keeps_rank_order(self):
        first = self.approved(1).with_user(self.reg)
        second = self.approved(2, '400')
        run = self.generate()
        self.publish(run)
        first.action_offer()
        first.write({'reason': 'Release reserved seat'})
        first.action_withdraw()
        self.assertEqual((first.rank, second.state, self.pool._available()), (0, 'offered', 0))
        self.assertEqual(run.line_ids.mapped('rank'), [1, 2])

    def test_empty_and_rights(self):
        run = self.generate()
        self.assertEqual((run.ranked_count, run.inside, run.outside, run.boundary), (0, 0, 0, 0))
        with self.assertRaises(AccessError):
            run.with_user(self.reg).action_recalculate()
        with self.assertRaises(AccessError):
            run.write({'number': 99})
        with self.assertRaises(AccessError):
            run.unlink()
        self.grant._revoke('Officer changed')
        with self.assertRaises(AccessError):
            self.pool.action_generate_merit()
