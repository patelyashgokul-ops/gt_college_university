from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError

from .test_merit import MeritCase


class TestSeatList(MeritCase):
    def allocate(self, run):
        return self.pool.env['gt.cu.seat.list'].browse(run.action_allocate_seats()['res_id'])

    def test_t03_order_and_repeat(self):
        low = self.approved(1, '380')
        top = self.approved(2, '420')
        mid = self.approved(3, '400')
        run = self.generate()
        seats = self.allocate(run)
        self.assertEqual(seats.selected_ids.line_id.application_id, top)
        self.assertEqual(seats.waiting_ids.line_id.application_id.ids, [mid.id, low.id])
        self.assertEqual(seats.waiting_ids.mapped('position'), [1, 2])
        self.assertEqual(seats.waiting_ids.mapped('rank'), [2, 3])
        self.assertEqual(self.pool._available(), 1)
        self.assertEqual(self.allocate(run), seats)
        self.assertEqual(seats.action_refresh_waiting()['res_id'], seats.id)
        self.assertEqual(len(run.seat_list_ids), 1)

    def test_t36_offer_release(self):
        first = self.approved(1, '420').with_user(self.reg)
        second = self.approved(2)
        last = self.approved(3, '360')
        run = self.generate()
        original = self.allocate(run)
        self.publish(run)
        first.action_offer()
        self.assertFalse(original.current)
        full = self.allocate(run)
        self.assertEqual((full.selected_count, full.waiting_count), (0, 2))
        first.write({'reason': 'Declined offer'})
        first.action_withdraw()
        self.assertEqual(second.state, 'offered')
        self.assertEqual(self.pool._available(), 0)
        revised = self.pool.env['gt.cu.seat.list'].browse(full.action_refresh_waiting()['res_id'])
        self.assertEqual(revised.waiting_ids.line_id.application_id, last)
        self.assertEqual((revised.waiting_ids.rank, revised.waiting_ids.position), (3, 1))
        self.assertEqual(original.waiting_count, 2)
        self.assertEqual(revised.selected_count, 0)

    def test_t116_stale(self):
        first = self.approved(1, '420').with_user(self.reg)
        self.approved(2)
        run = self.generate()
        seats = self.allocate(run)
        first.write({'reason': 'Withdrew before publication'})
        first.action_withdraw()
        self.assertFalse(seats.current)
        with self.assertRaises(ValidationError):
            seats.action_refresh_waiting()
        replacement = self.allocate(self.generate())
        self.assertEqual((replacement.selected_count, replacement.waiting_count), (1, 0))
        self.assertEqual(seats.waiting_ids.position, 1)
        self.approved(3, '390')
        self.assertFalse(replacement.current)
        with self.assertRaises(ValidationError):
            self.allocate(replacement.run_id)

    def test_empty_and_rights(self):
        run = self.generate()
        with self.assertRaises(AccessError):
            run.with_user(self.reg).action_allocate_seats()
        with self.assertRaises(ValidationError):
            run.action_refresh_waiting()
        seats = self.allocate(run)
        self.assertEqual((seats.selected_count, seats.waiting_count), (0, 0))
        with self.assertRaises(AccessError):
            seats.write({'current': False})
        with self.assertRaises(AccessError):
            seats.with_user(self.reg).action_refresh_waiting()
        self.grant._revoke('Reassigned')
        with self.assertRaises(AccessError):
            seats.action_refresh_waiting()

    def test_ties_capacity_and_history(self):
        self.approved(1)
        self.approved(2)
        with self.assertRaises(ValidationError):
            self.allocate(self.generate())
        empty = self.pool.env['gt.cu.seat.list'].search([('intake_id', '=', self.pool.id)])
        self.assertFalse(empty)

    def test_t35_rollback_and_capacity(self):
        self.approved(1)
        run = self.generate()
        with patch.object(type(run), '_audit', side_effect=ValidationError('Simulated failure')):
            with self.assertRaises(ValidationError):
                self.allocate(run)
        self.assertFalse(run.seat_list_ids)
        seats = self.allocate(run)
        with self.assertRaises(AccessError):
            seats.selected_ids.write({'position': 1})
        self.pool._put(capacity=2)
        self.assertFalse(seats.current)
        with self.assertRaises(ValidationError):
            self.allocate(run)
        self.assertEqual(self.allocate(self.generate()).free_seats, 2)
