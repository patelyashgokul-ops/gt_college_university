from odoo import Command
from odoo.exceptions import AccessError

from .test_fee_invoice import InvoiceCase
from .test_student_profile import StudentProfileCase


class TestStudies(StudentProfileCase):
    def test_t79_t80_scope(self):
        s = self.student
        company = s.company_id
        user = self.portal(s.partner_id, 'studies45@example.org')
        model = self.env['gt.cu.student'].with_user(user)
        self.assertFalse(model._portal_student(company))
        s.action_verify_portal()
        verified = model._portal_student(company)
        self.assertEqual(verified._study_enrollments(), self.enrollment)
        self.assertFalse(model._portal_student(self.second.company_id))
        self.assertEqual(len(model._portal_profile(company, self.enrollment)['programs']), 1)
        self.enrollment._put(student_status='hold')
        self.assertEqual(verified._study_enrollments(), self.enrollment)
        self.enrollment._put(student_status='completed', active=False)
        self.assertEqual(verified._study_enrollments(), self.enrollment)
        self.enrollment._put(student_status='withdrawn')
        self.assertFalse(verified._study_enrollments())
        s.action_revoke_portal()
        self.assertFalse(model._portal_student(company))
        with self.assertRaises(AccessError):
            self.enrollment.with_user(user).read(['name'])


class TestTuitionPortal(InvoiceCase):
    def test_t79_t82_native_access(self):
        part = self.confirmed()
        self.generate(part)
        part.action_post()
        fee = part.bill_id.sudo()
        move = fee.invoice_id
        user = self.env['res.users'].with_context(no_reset_password=True).create(dict(
            partner_id=move.partner_id.id, login='tuition45@example.org', company_id=move.company_id.id,
            company_ids=[Command.set(move.company_id.ids)],
            group_ids=[Command.set([self.env.ref('base.group_portal').id])]))
        portal = move.with_user(user)
        self.assertFalse(portal.has_access('read'))
        self.assertFalse(portal.has_access('write'))
        self.assertIn(fee, fee.enrollment_id._study_fees())
        attachment = self.env['ir.attachment'].create(dict(
            name='Tuition test', raw=b'Internal', res_model='account.move', res_id=move.id))
        self.assertFalse(attachment.with_user(user).has_access('read'))
        with self.assertRaises(AccessError):
            self.env['ir.binary'].with_user(user)._find_record(res_id=attachment.id)
