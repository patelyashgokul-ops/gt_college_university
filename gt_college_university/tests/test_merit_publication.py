from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError

from .test_merit import MeritCase


class TestMeritPublication(MeritCase):
    def allocation(self):
        return self.env['gt.cu.seat.list'].with_user(self.reg).browse(
            self.generate().action_allocate_seats()['res_id'])

    def test_t04_publish_once(self):
        app = self.approved(1).with_user(self.reg)
        other = self.approved(2, '390').with_user(self.reg)
        seats = self.allocation()
        for action in (seats.action_approve, seats.action_publish, seats.action_print_merit,
                       seats.action_print_waiting, app.action_offer):
            with self.assertRaises(ValidationError):
                action()
        seats.action_review()
        self.assertEqual(seats.reviewed_by, self.reg)
        seats.action_approve()
        self.assertEqual(seats.approved_by, self.reg)
        self.assertEqual(seats.action_publish()['res_id'], seats.id)
        self.assertEqual(seats.published_by, self.reg)
        stamp = seats.published_at
        self.assertTrue(seats.merit_pdf.content.startswith(b'%PDF'))
        self.assertTrue(seats.waiting_pdf.content.startswith(b'%PDF'))
        with patch.object(type(seats), '_publication_pdf', side_effect=AssertionError('re-render')):
            self.assertEqual(seats.action_publish()['res_id'], seats.id)
        self.assertEqual(seats.published_at, stamp)
        self.assertIn('R03-', seats.action_print_merit()['url'])
        self.assertIn('R04-', seats.action_print_waiting()['url'])
        with self.assertRaises(ValidationError):
            other.action_offer()
        app.action_offer()
        self.assertEqual(app.offer_list_id, seats)
        self.assertTrue(seats.action_print_merit())
        with self.assertRaises(ValidationError):
            other.action_disqualify()

    def test_t116_disqualify_and_reapprove(self):
        high = self.approved(1).with_user(self.reg)
        second = self.approved(2, '400')
        original = self.allocation()
        original.action_review()
        original.action_approve()
        with self.assertRaises(ValidationError):
            high.action_disqualify()
        high.write({'reason': 'Eligibility evidence invalidated'})
        high.action_disqualify()
        self.assertEqual(high.processing_status, 'rejected')
        self.assertEqual(high.with_user(self.officer).decision_ids.mapped('outcome'), ['disqualified', 'approved'])
        with self.assertRaises(ValidationError):
            original.action_publish()
        self.assertEqual(original.publication_state, 'approved')
        self.assertEqual(original.selected_ids.line_id.application_id, high)
        updated = self.publish(self.generate())
        self.assertEqual(updated.selected_ids.line_id.application_id, second)
        self.assertEqual(second.rank, 1)
        self.assertFalse(original.current)

    def test_new_approval_and_capacity(self):
        self.approved(1)
        first = self.allocation()
        first.action_review()
        first.action_approve()
        self.approved(2, '380')
        with self.assertRaises(ValidationError):
            first.action_publish()
        second = self.allocation()
        second.action_review()
        second.action_approve()
        self.pool._put(capacity=2)
        with self.assertRaises(ValidationError):
            second.action_publish()

    def test_roles_and_report_gate(self):
        self.approved(1)
        seats = self.allocation()
        officer = seats.with_user(self.officer)
        for method in (officer.action_review, officer.action_approve, officer.action_publish,
                       officer.action_print_merit, officer.action_print_waiting):
            with self.assertRaises(AccessError):
                method()
        with self.assertRaises(AccessError):
            seats.write({'publication_state': 'published'})
        for report in ('merit_pdf', 'waiting_pdf'):
            model = self.env['report.gt_college_university.' + report]
            with self.assertRaises(ValidationError):
                model.with_user(self.reg)._get_report_values(seats.ids)
            with self.assertRaises(AccessError):
                model.with_user(self.officer)._get_report_values(seats.ids)

    def test_pdf_rollback(self):
        self.approved(1)
        seats = self.allocation()
        seats.action_review()
        seats.action_approve()
        with patch.object(type(seats), '_publication_pdf', side_effect=[False, ValidationError('Printer unavailable')]):
            with self.assertRaises(ValidationError):
                seats.action_publish()
        self.assertEqual(seats.publication_state, 'approved')
        self.assertFalse(seats.published_at or seats.merit_pdf or seats.waiting_pdf)

    def test_t34_unresolved(self):
        self.approved(1)
        self.approved(2)
        run = self.generate()
        with self.assertRaises(ValidationError):
            run.action_allocate_seats()
        self.assertFalse(run.seat_list_ids)
