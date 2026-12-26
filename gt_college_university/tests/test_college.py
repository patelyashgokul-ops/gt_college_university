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

