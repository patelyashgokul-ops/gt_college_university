from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import new_test_user

from .test_duplicate_review import IdentityCase


class FeeCase(IdentityCase):
    def setUp(self):
        super().setUp()
        c = self.year.company_id
        user = new_test_user(self.env, login='fee32', groups='base.group_user',
                             company_id=c.id, company_ids=[Command.set(c.ids)])
        self.grants.create(dict(user_id=user.id, role='finance', company_id=c.id))
        self.fees = self.env['gt.cu.fee.structure'].with_user(user)
        self.plans = self.fees.env['gt.cu.fee.plan']
        self.batch = self.admission_batch(self.session).with_user(self.reg)
        self.sem = self.batch.semester_ids.sorted('number')[0]
        self.product = self.env['product.product'].with_company(c).create(dict(
            name='Education service', type='service', company_id=c.id))
        self.account = self.env['account.account'].with_company(c).create(dict(
            name='Tuition income', code='490032', account_type='income', company_ids=[Command.set(c.ids)]))
        app = self.candidate()
        self.enrollment = app._new('enrollment', name='Test32', application_id=app.id, batch_id=self.batch.id,
                                   program_id=self.program.id, student_status='active', partner_id=app.partner_id.id)
        self.term = self.enrollment._new('student.term', name='Semester one', semester_id=self.sem.id,
                                         enrollment_id=self.enrollment.id)

    def structure(self, amounts=(25000, 2000, 3000), **values):
        items = [Command.create(dict(code=code, amount=amount, account_id=self.account.id,
                                     product_id=self.product.id))
                 for code, amount in zip(('TUITION', 'EXAM', 'LAB'), amounts)]
        return self.fees.create(dict(dict(name='BCA fees', semester_id=self.sem.id, item_ids=items,
                                          date_from='2026-07-01', date_to='2026-12-31'), **values))

    def plan(self, structure, **values):
        return self.plans.create(dict(dict(structure_id=structure.id, enrollment_id=self.enrollment.id,
                                           effective_date='2026-09-01', first_due='2026-09-30'), **values))


class TestFeePlan(FeeCase):
    def test_t43_confirm(self):
        s = self.structure()
        keys = {i['key'] for i in self.fees.env['gt.cu.department'].college_overview()['items']}
        self.assertTrue({'fee_structure', 'fee_plan'} <= keys)
        s.action_save()
        s.action_activate()
        p = self.plan(s, discount_type='percent', discount_value=10, evidence='Approval 43')
        p.action_discount()
        p.action_split()
        for line, value in zip(p.installment_ids, (10000, 10000, 7000)):
            line.write(dict(amount=value))
        p.action_confirm()
        p.action_confirm()
        self.assertEqual((p.gross, p.discount, p.net, p.difference), (30000, 3000, 27000, 0))
        self.assertEqual(p.student_term_id, self.term)
        self.assertEqual(len(p.allocation_ids), 9)
        for line in p.installment_ids:
            parts = p.allocation_ids.filtered(lambda r: r.installment_id == line)
            self.assertAlmostEqual(sum(parts.mapped('amount')), line.amount)
        for item in s.item_ids:
            parts = p.allocation_ids.filtered(lambda r: r.item_id == item)
            self.assertAlmostEqual(sum(parts.mapped('original')), item.amount)
            self.assertAlmostEqual(sum(parts.mapped('discount')), item.amount / 10)
        with self.assertRaises(ValidationError):
            p.installment_ids[0].write(dict(amount=10))
        with self.assertRaises(ValidationError):
            p.installment_ids.unlink()
        other = self.plan(s)
        other.action_split()
        with self.assertRaisesRegex(ValidationError, 'already exists'):
            other.action_confirm()

    def test_t44_invalid(self):
        before = self.env['account.move'].search_count([])
        s = self.structure()
        with self.assertRaises(ValidationError):
            self.plan(s)
        s.action_activate()
        for value in (-1, 31000):
            with self.assertRaises(ValidationError):
                self.plan(s, discount_value=value)
        p = self.plan(s, discount_value=3000, first_due=False)
        with self.assertRaises(ValidationError):
            p.action_split()
        with self.assertRaises(ValidationError):
            p.action_discount()
        p.write(dict(first_due='2026-09-01', evidence='Approval 44'))
        p.action_split()
        with self.assertRaisesRegex(ValidationError, 'approval reference'):
            p.action_confirm()
        p.action_discount()
        with self.assertRaises(ValidationError):
            p.installment_ids[0].write(dict(amount=-1))
        p.installment_ids[-1].write(dict(amount=8999))
        with self.assertRaisesRegex(ValidationError, 'difference 1'):
            p.action_confirm()
        self.assertEqual(p.difference, 1)
        self.assertFalse(p.allocation_ids)
        p.write(dict(discount_value=2000))
        self.assertFalse(p.approved_by)
        self.assertEqual(before, self.env['account.move'].search_count([]))

    def test_t45_rounding(self):
        s = self.structure((10000,))
        s.action_activate()
        p = self.plan(s)
        p.action_split()
        self.assertEqual(p.installment_ids.mapped('amount'), [3333.33, 3333.33, 3333.34])
        p.action_confirm()
        self.assertEqual(p.allocation_ids.mapped('amount'), [3333.33, 3333.33, 3333.34])

    def test_t105_version_scope(self):
        s = self.structure()
        s.action_activate()
        p = self.plan(s)
        p.action_split()
        p.action_confirm()
        with self.assertRaises(ValidationError):
            self.structure().action_activate()
        with self.assertRaises(ValidationError):
            s.item_ids[0].write(dict(amount=27000))
        with self.assertRaises(AccessError):
            s.with_user(self.reg).read(['gross'])
        with self.assertRaises(AccessError):
            s.with_context(allowed_company_ids=self.ids_ab[::-1]).read(['gross'])
        newer = self.structure(date_from='2027-01-01', date_to='2027-06-30')
        newer.action_activate()
        self.assertEqual(newer.version, 2)
        with self.assertRaises(ValidationError):
            self.plan(newer)
        batch = self.year.env['gt.cu.batch'].create(dict(
            program_id=self.program.id, year_id=self.year.id, name='Next batch', code='NXT'))
        batch.action_activate()
        batch._generate()
        revised = self.structure((27000, 2000, 3000), semester_id=batch.semester_ids[0].id)
        revised.action_activate()
        self.assertEqual((s.gross, p.net, revised.gross), (30000, 30000, 32000))
        with self.assertRaisesRegex(ValidationError, 'match'):
            self.plan(revised)

    def test_tax_and_fixed_discount(self):
        s = self.structure((100, 200))
        group = self.env['account.tax.group'].with_company(s.company_id).create(dict(name='Test sales'))
        tax = self.env['account.tax'].with_company(s.company_id).create(dict(
            name='Fixture 10%', tax_group_id=group.id, amount_type='percent', amount=10, type_tax_use='sale', company_id=s.company_id.id))
        s.item_ids.write(dict(tax_ids=[Command.set(tax.ids)]))
        s.action_activate()
        p = self.plan(s, discount_value=30, evidence='Decision 32')
        p.action_discount()
        p.action_split()
        p.action_confirm()
        self.assertEqual((p.discount, p.tax, p.net), (30, 27, 297))
        self.assertAlmostEqual(sum(p.allocation_ids.mapped('tax')), 27)

    def test_draft_controls(self):
        with self.assertRaises(ValidationError):
            self.structure((-1,))
        with self.assertRaises(ValidationError):
            self.structure(date_to='2026-06-01')
        s = self.structure()
        s.action_activate()
        with self.assertRaises(ValidationError):
            s.item_ids[0].unlink()
        with self.assertRaises(ValidationError):
            self.plan(s, discount_type='percent', discount_value=101)
        with self.assertRaises(AccessError):
            self.plan(s, state='confirmed')
        plan = self.plan(s)
        plan.action_split()
        plan.installment_ids[1].write({'due_date':plan.installment_ids[0].due_date})
        with self.assertRaisesRegex(ValidationError, 'distinct due date'):
            plan.action_confirm()
        self.assertFalse(plan.allocation_ids)
        self.enrollment._put(student_status='hold')
        with self.assertRaisesRegex(ValidationError, 'Active enrollment'):
            plan.action_confirm()

    def test_no_manual_invoice_for_assigned_semester(self):
        c = self.year.company_id
        journal = self.env['account.journal'].with_company(c).create(dict(
            name='Tuition sales', type='sale', code='F32', company_id=c.id, default_account_id=self.account.id))
        term = self.enrollment._new('term', name='Legacy', code='F32', start_date='2026-07-01',
                                    end_date='2026-12-31')
        wizard = self.env['gt.cu.fee.wizard'].with_company(c).create(dict(
            enrollment_id=self.enrollment.id, term_id=term.id, code='TUITION',
            journal_id=journal.id, product_id=self.product.id, amount=30000))
        before = self.env['account.move'].search_count([])
        with self.assertRaisesRegex(ValidationError, 'confirmed installment plan'):
            wizard.action_prepare_invoice()
        self.assertEqual(before, self.env['account.move'].search_count([]))
