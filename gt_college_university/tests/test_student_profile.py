from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes

from .test_merit import MeritCase


class StudentProfileCase(MeritCase):
    def setUp(self):
        super().setUp()
        self.app = self.approved(1)
        with patch.object(type(self.env['gt.cu.seat.list']), '_publication_pdf', return_value=False):
            self.publish(self.generate())
        self.app.with_user(self.reg).action_offer()
        self.enrollment = self.app._confirm_admission(self.admission_batch(self.session), fields.Date.today(), True)
        self.student = self.enrollment.student_id.with_user(self.reg)

    def portal(self, partner, login):
        return self.env['res.users'].with_context(no_reset_password=True).create(dict(
            partner_id=partner.id, login=login, company_id=self.ids_ab[0],
            company_ids=[Command.set(self.ids_ab[:1])], group_ids=[Command.set([self.env.ref('base.group_portal').id])]))


class TestStudentProfile(StudentProfileCase):
    def test_t06_t126_profile(self):
        s = self.student
        s.action_use_application()
        self.assertEqual(s.photo.content, self.app.photo.content)
        self.assertEqual(s.birth_date, self.app.birth_date)
        s.write(dict(email='changed@example.org', guardian_name='Guardian', guardian_phone='9999912345',
                     emergency_name='Emergency', emergency_phone='9999912346'))
        s.action_use_application()
        self.assertEqual(s.email, 'changed@example.org')
        self.assertNotEqual(self.app.email, s.email)
        self.assertEqual(s.action_academic_history()['res_id'], s.id)
        self.assertEqual(s.action_print_profile()['report_name'], 'gt_college_university.student_profile_pdf')
        for vals in [dict(guardian_phone=False), dict(email='broken'), dict(emergency_phone='bad'),
                     dict(photo=BinaryBytes(b'bad',filename='bad.png'))]:
            with self.assertRaises(ValidationError):
                s.write(vals)
        self.assertEqual(s.photo.content, self.app.photo.content)
        self.assertEqual(s.guardian_phone, '9999912345')
        with self.assertRaises(AccessError):
            s.write(dict(partner_id=False))
        officer = self.app.student_id
        with self.assertRaises(AccessError):
            officer.read(['internal_notes'])
        with self.assertRaises(AccessError):
            officer.action_print_profile()
        with self.assertRaises(AccessError):
            officer.write(dict(email='denied@example.org'))
        with self.assertRaises(AccessError):
            s.with_context(allowed_company_ids=self.ids_ab[::-1]).action_academic_history()

    def test_t79_t80_verified_access(self):
        s = self.student
        company = s.company_id
        user = self.portal(s.partner_id, 'student28@example.org')
        stranger = self.portal(self.env['res.partner'].create(dict(name=s.partner_id.name)), 'other28@example.org')
        model = self.env['gt.cu.student'].with_user(user)
        s.write(dict(internal_notes='Private', guardian_name='Parent', guardian_phone='8888812345'))
        self.assertFalse(model._portal_profile(company))
        with self.assertRaises(AccessError):
            s.with_user(self.officer).action_verify_portal()
        with self.assertRaises(AccessError):
            s.with_user(user).read(['name'])
        s.action_verify_portal()
        s.action_verify_portal()
        self.assertEqual(len(s.binding_ids), 1)
        values = model._portal_profile(company)
        self.assertEqual(values['number'], s.name)
        self.assertEqual(values['programs'][0]['number'], self.enrollment.name)
        self.assertNotIn('guardian_phone', values)
        self.assertNotIn('internal_notes', values)
        self.assertFalse(model.with_user(stranger)._portal_profile(company))
        self.assertFalse(model._portal_profile(self.second.company_id))
        s.action_revoke_portal()
        self.assertFalse(model._portal_profile(company))
        self.assertEqual(s.binding_ids.revoked_by, self.reg)
        s.action_verify_portal()
        self.assertEqual(len(s.binding_ids), 2)
        self.assertTrue(model._portal_profile(company))
