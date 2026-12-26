from datetime import timedelta
from odoo import fields, Command
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.exceptions import AccessError, UserError, ValidationError


@tagged('cu183')
class TestCollege(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Lake University'})
        for role in ['manager', 'registrar', 'admissions', 'faculty', 'examiner', 'finance']:
            user = new_test_user(cls.env, login='cu_'+role, groups='gt_college_university.group_'+role)
            setattr(cls, role, user)
        cls.multi = new_test_user(cls.env, login='cu_multi', groups='gt_college_university.group_manager',
                                  company_ids=[Command.set([cls.company.id, cls.other.id])])
        cls.today = fields.Date.today()
        cls.dates = dict(start_date=cls.today-timedelta(days=10), end_date=cls.today+timedelta(days=30))
        cls.student = cls.env['res.partner'].create({'name': 'Amélie Patel'})
        cls.dep = cls.master('department', 'CS')
        cls.program = cls.master('program', 'BSC', department_id=cls.dep.id)
        cls.term = cls.master('term', 'T1', **cls.dates)
        cls.subject = cls.master('subject', 'DB', credits=4)
        cls.line = cls.master('curriculum.line', 'DB1', program_id=cls.program.id,
                              version='V1', subject_id=cls.subject.id)
        cls.offer = cls.master('offering', 'DB-T1', line_id=cls.line.id, term_id=cls.term.id,
                               faculty_id=cls.faculty.id, capacity=1)

    @classmethod
    def master(cls, model, code, **vals):
        r = cls.env['gt.cu.'+model].with_user(cls.manager).create(dict(name=code, code=code, **vals))
        r.action_activate()
        return r

    def test_configuration(self):
        with self.assertRaises(AccessError):
            self.dep.with_user(self.registrar).write({'code': 'X'})
        with self.assertRaises(ValidationError):
            self.dep.write({'name': 'Change'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.master('term', 'BAD', start_date=self.dates['end_date'], end_date=self.today)
        foreign = self.env['gt.cu.department'].with_user(self.multi).with_company(self.other).create(
            dict(name='Test', code='CS'))
        with self.assertRaises(AccessError):
            foreign.with_user(self.registrar).with_context(allowed_company_ids=[self.company.id]).read(['name'])
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.master('program', 'BAD', department_id=foreign.id)


    def apply_student(self):
        self.intake = self.master('intake', 'AUT', program_id=self.program.id, version='V1',
                                  cohort='2026', capacity=1, **self.dates)
        app = self.env['gt.cu.application'].with_user(self.admissions).create(dict(
            name='A1', intake_id=self.intake.id, partner_id=self.student.id, score=88, evidence='YQ=='))
        app.action_verify()
        return app

    def enroll(self):
        app = self.apply_student()
        self.intake.with_user(self.admissions).action_rank()
        app = app.with_user(self.registrar)
        app.action_offer()
        result = app.action_admit()
        self.assertEqual(result, app.action_admit())
        return self.env['gt.cu.enrollment'].with_user(self.registrar).browse(result['res_id'])

    def test_waitlist(self):
        app = self.apply_student()
        with self.assertRaises(AccessError):
            app.write({'state': 'admitted'})
        other = self.env['res.partner'].create({'name': 'Sana'})
        second = app.create(dict(name='A2', intake_id=self.intake.id, partner_id=other.id, score=88, evidence='YQ=='))
        second.action_verify()
        self.intake.with_user(self.admissions).action_rank()
        app = app.with_user(self.registrar)
        app.action_offer()
        self.assertEqual(second.rank, 2)
        app.reason = 'Declined'
        app.action_withdraw()
        self.assertEqual(second.state, 'offered')
        with self.assertRaises(AccessError):
            app.with_user(self.faculty).read(['evidence'])

    def register(self, offers=None):
        student = self.enroll()
        w = self.env['gt.cu.selection.wizard'].with_user(self.registrar).create(dict(
            enrollment_id=student.id, term_id=self.term.id, offering_ids=[Command.set((offers or self.offer).ids)]))
        w.action_confirm()
        return student.registration_ids

    def test_roster(self):
        reg = self.register()
        self.assertEqual(reg.credits, 4)
        roster = self.env['gt.cu.selection'].with_user(self.faculty).search([])
        self.assertEqual(roster.partner_id, self.student)
        with self.assertRaises(AccessError):
            roster.action_withdraw()
        sel = roster.with_user(self.registrar)
        sel.reason = 'Timing conflict'
        sel.action_withdraw()
        self.assertEqual(reg.state, 'withdrawn')
