import logging
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError

from .test_fee_plan import FeeCase

_logger = logging.getLogger(__name__)


class InvoiceCase(FeeCase):
    def setUp(self):
        super().setUp()
        company = self.year.company_id.sudo()
        receivable = self.env['account.account'].with_company(company).create(dict(
            name='Fixture receivable', code='110033', account_type='asset_receivable',
            company_ids=[Command.set(company.ids)], reconcile=True))
        self.enrollment.partner_id.with_company(company).property_account_receivable_id = receivable
        self.env['account.journal'].with_company(company).create(dict(
            name='College sales', code='FEES', company_id=company.id, type='sale', default_account_id=self.account.id))
        self.actor = self.fees.env.user
        self.actor.sudo().write({'group_ids': [Command.link(self.env.ref('account.group_account_invoice').id)]})
        self.journal = self.fees.env['account.journal'].search([('type', '=', 'sale'),
                                                               ('company_id', '=', company.id)], limit=1)
        self.day = fields.Date.today()
        self.inr = self.env.ref('base.INR')
        self.inr.active = True
        if self.inr != company.currency_id:
            self.env['res.currency.rate'].create(dict(currency_id=self.inr.id, company_id=company.id,
                                                       name=self.day, rate=80))

    def confirmed(self, amounts=(25000, 2000, 3000), count=1, discount=0):
        structure = self.structure(amounts, currency_id=self.inr.id)
        structure.action_activate()
        plan = self.plan(structure, first_due=self.day + timedelta(days=10), count=count,
                         discount_type='percent', discount_value=discount, evidence='Test approval')
        if discount:
            plan.action_discount()
        plan.action_split()
        if discount:
            for line, amount in zip(plan.installment_ids, (10000, 10000, 7000)):
                line.write(dict(amount=amount))
        plan.action_confirm()
        return plan.installment_ids

    def generate(self, row):
        action = row.action_prepare()
        wizard = row.env[action['res_model']].with_context(**action['context']).create(
            dict(invoice_date=self.day, journal_id=self.journal.id))
        result = wizard.action_generate()
        self.assertEqual(result['res_id'], row.invoice_id.id)
        self.assertEqual(row.invoice_state, 'draft')
        return row.invoice_id


    def next_batch_invoice(self):
        batch = self.year.env['gt.cu.batch'].create(dict(
            program_id=self.program.id, year_id=self.year.id, name='Next batch', code='NEXT'))
        batch.action_activate()
        batch._generate()
        sem = batch.semester_ids[0]
        app = self.candidate(name='Second student')
        company = self.year.company_id
        app.sudo().partner_id.with_company(company).property_account_receivable_id = (
            self.enrollment.partner_id.with_company(company).property_account_receivable_id)
        self.enrollment = app._new('enrollment', name='Test33', application_id=app.id, batch_id=batch.id,
                                   program_id=self.program.id, student_status='active', partner_id=app.partner_id.id)
        self.enrollment._new('student.term', name='Semester one', semester_id=sem.id,
                             enrollment_id=self.enrollment.id)
        self.sem = sem
        other = self.confirmed((27000, 2000, 3000))
        new = self.generate(other)
        other.action_post()
        return new


class TestFeeInvoice(InvoiceCase):
    def test_t09_t46_post_retry(self):
        row = self.confirmed()
        move = self.generate(row)
        self.assertEqual(move.currency_id, self.inr)
        self.assertEqual(sorted(move.invoice_line_ids.mapped('price_subtotal')), [2000, 3000, 25000])
        self.assertEqual(move.invoice_date_due, row.due_date)
        self.assertEqual(move.partner_id, self.enrollment.partner_id)
        self.assertEqual(row._generate(self.journal, self.day), move)
        self.assertFalse(row.residual)
        row.action_post()
        self.assertEqual(row._generate(self.journal, self.day), move)
        self.assertEqual((len(row.bill_ids), move.amount_total, row.residual), (1, 30000, 30000))
        self.assertEqual(row.action_print()['type'], 'ir.actions.report')
        with self.assertRaises(ValidationError):
            move.button_draft()
        _logger.info('T09 T46 %s INR posted %s due %s', move.name, move.amount_total, row.residual)

    def test_t43_discount(self):
        rows = self.confirmed(count=3, discount=10)
        for part in rows:
            self.generate(part)
            part.action_post()
        self.assertEqual(rows.mapped('residual'), [10000, 10000, 7000])
        self.assertEqual(sum(rows.invoice_id.mapped('amount_total')), 27000)

    def test_t45_rounding(self):
        parts = self.confirmed((10000,), count=3)
        for part in parts:
            self.generate(part)
        parts[0].action_post()
        self.assertEqual(parts.mapped('residual'), [3333.33, 0, 0])
        self.assertEqual(parts.mapped('invoice_state'), ['posted', 'draft', 'draft'])
        self.assertEqual(parts.invoice_id.mapped('amount_total'), [3333.33, 3333.33, 3333.34])
        _logger.info('T45 numbers %s totals %s due %s', parts.invoice_id.mapped('name'),
                     parts.invoice_id.mapped('amount_total'), parts.mapped('residual'))

    def test_setup_rollback_and_access(self):
        part = self.confirmed()
        before = self.env['account.move'].search_count([])
        with self.assertRaisesRegex(ValidationError, 'sales journal'):
            part._generate(self.journal.browse(), self.day)
        with self.assertRaises(AccessError):
            part.with_user(self.reg).action_prepare()
        with self.assertRaises(AccessError):
            part.with_context(allowed_company_ids=self.ids_ab[::-1]).action_prepare()
        self.enrollment._put(partner_id=False)
        with self.assertRaisesRegex(ValidationError, 'payer'):
            part._generate(self.journal, self.day)
        self.enrollment._put(partner_id=self.enrollment.application_id.partner_id.id)
        self.account.active = False
        with self.assertRaisesRegex(ValidationError, 'income account'):
            part._generate(self.journal, self.day)
        self.account.active = True
        self.enrollment._put(student_status='hold')
        with self.assertRaisesRegex(ValidationError, 'Active enrollment'):
            part._generate(self.journal, self.day)
        self.assertEqual(self.env['account.move'].search_count([]), before)
        self.assertFalse(part.bill_ids)

    def test_native_guard_and_cancel(self):
        part = self.confirmed()
        original = self.generate(part)
        original.invoice_line_ids[0].price_unit = 1
        with self.assertRaisesRegex(ValidationError, 'allocation'):
            original.action_post()
        self.assertEqual(original.state, 'draft')
        original.button_cancel()
        self.assertFalse(part.residual)
        replacement = self.generate(part)
        self.assertNotEqual(original, replacement)
        self.assertEqual(len(part.bill_ids), 2)
        with self.assertRaises(ValidationError):
            original.button_draft()
        replacement.action_post()
        self.assertEqual(part.residual, 30000)

    def test_t105_isolation(self):
        row = self.confirmed()
        old = self.generate(row)
        row.action_post()
        new = self.next_batch_invoice()
        self.assertEqual((new.amount_total, old.amount_total, row.invoice_id), (32000, 30000, old))
        _logger.info('T105 old %s INR %s new %s INR %s', old.name, old.amount_total, new.name, new.amount_total)

    def test_tax_recheck_and_late_rollback(self):
        company = self.year.company_id.sudo()
        group = self.env['account.tax.group'].with_company(company).create(dict(name='Fixture output tax'))
        tax = self.env['account.tax'].with_company(company).create(dict(
            name='Fixture 10%', tax_group_id=group.id, amount_type='percent', amount=10,
            type_tax_use='sale', company_id=company.id))
        s = self.structure((100,), currency_id=self.inr.id)
        s.item_ids.write(dict(tax_ids=[Command.set(tax.ids)]))
        s.action_activate()
        plan = self.plan(s, first_due=self.day + timedelta(days=20), count=1)
        plan.action_split()
        plan.action_confirm()
        row = plan.installment_ids
        before = self.env['account.move'].search_count([])
        tax.amount = 12
        with self.assertRaisesRegex(ValidationError, 'allocation'):
            row._generate(self.journal, self.day)
        self.assertEqual(self.env['account.move'].search_count([]), before)
        self.assertFalse(row.bill_ids)
        tax.amount = 10
        move = self.generate(row)
        self.assertEqual((move.amount_tax, move.amount_total), (10, 110))
        move.action_post()
        self.assertEqual(row.residual, 110)
