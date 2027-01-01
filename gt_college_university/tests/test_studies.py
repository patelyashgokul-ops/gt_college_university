from odoo.exceptions import AccessError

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
