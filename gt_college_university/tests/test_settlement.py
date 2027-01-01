from datetime import date
import logging

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import new_test_user

from .test_fee_invoice import InvoiceCase

_logger = logging.getLogger(__name__)


class TestSettlement(InvoiceCase):
    def setUp(self):
        super().setUp()
        self.day = date(2026, 7, 1)
        company = self.year.company_id.sudo()
        self.bank = self.env['account.journal'].with_company(company).create(dict(
            name='College cash', code='FCAS', type='cash', company_id=company.id))
        self.method = self.bank.inbound_payment_method_line_ids[:1]
        self.method.payment_account_id = self.bank.default_account_id
        if self.inr != company.currency_id:
            self.env['res.currency.rate'].create(dict(currency_id=self.inr.id, company_id=company.id,
                                                       name=self.day, rate=80))

    def wizard(self, fee, amount=20000, ref='CASH-01'):
        return fee.env['gt.cu.match.wizard'].create(dict(
            fee_id=fee.id, journal_id=self.bank.id, method_id=self.method.id,
            amount=amount, reference=ref, date=date(2026, 7, 5)))

    def posted(self):
        part = self.confirmed()
        self.generate(part)
        part.action_post()
        return part.bill_id

    def test_t10_t46_t47_t48(self):
        fee = self.posted()
        wizard = self.wizard(fee)
        wizard.action_match()
        wizard.action_match()
        self.assertEqual(len(fee.receipt_ids), 1)
        self.assertEqual(len(fee._payments()), 1)
        self.assertEqual(fee.residual, 10000)
        self.assertEqual(fee.receipt_ids.action_print()['type'], 'ir.actions.report')
        for day, expected in [(4, 30000), (5, 10000)]:
            data = fee.env['gt.cu.statement.wizard'].create(dict(
                enrollment_id=fee.enrollment_id.id, cutoff=date(2026, 7, day)))._data()
            self.assertEqual(data['totals']['INR']['due'], expected)
            _logger.info('T47 July %s %s', day, data)
        move = fee.invoice_id
        credit = move.sudo()._reverse_moves([dict(date=date(2026, 7, 6), invoice_date=date(2026, 7, 6))])
        credit.invoice_line_ids[1:].unlink()
        credit.invoice_line_ids.price_unit = 2000
        credit.action_post()
        (move.sudo() + credit).line_ids.filtered(lambda l: l.account_type == 'asset_receivable').reconcile()
        data = fee._statement()['totals']['INR']
        self.assertEqual((data['cash'], data['credit'], data['due'], data['difference']), (20000, 2000, 8000, 0))
        self.assertEqual(fee._statement(date(2026, 7, 5))['totals']['INR']['due'], 10000)
        _logger.info('T48 %s', data)

    def test_t43_paid(self):
        rows = self.confirmed(count=3, discount=10)
        for row in rows:
            self.generate(row)
            row.action_post()
        self.wizard(rows[0].bill_id, 10000).action_match()
        self.assertEqual(rows.bill_id._statement()['totals']['INR']['due'], 17000)

    def test_t75_retry_and_unmatch(self):
        fee = self.posted()
        examiner = new_test_user(self.env, login='exam34', groups='base.group_user',
                                 company_id=fee.company_id.id, company_ids=[Command.set(fee.company_id.ids)])
        self.grants.create(dict(user_id=examiner.id, role='examiner', company_id=fee.company_id.id))
        with self.assertRaises(AccessError):
            fee.with_user(examiner).action_register()
        self.assertFalse(fee.env['gt.cu.exam'].has_access('write'))
        for amount in (0, -1, 30001):
            with self.assertRaises(ValidationError):
                self.wizard(fee, amount).action_match()
        self.assertFalse(fee.receipt_ids)
        for ref in ('A', 'B'):
            self.wizard(fee, 5000, ref).action_match()
        self.assertEqual(len(fee.receipt_ids), 2)
        with self.assertRaises(ValidationError):
            self.wizard(fee, 2000, 'A').action_match()
        match = fee._matches().sudo()[:1]
        lines = match.debit_move_id + match.credit_move_id
        match.unlink()
        self.assertEqual(fee.residual, 25000)
        self.assertEqual(fee._statement(date(2026, 7, 5))['totals']['INR']['due'], 20000)
        lines.reconcile()
        self.assertEqual(fee.residual, 20000)
        self.assertEqual(fee._statement(date(2026, 7, 5))['totals']['INR']['due'], 20000)

    def test_t105_preserve_receipt(self):
        fee = self.posted()
        self.wizard(fee).action_match()
        new = self.next_batch_invoice()
        self.assertEqual((new.amount_total, fee.billed, fee.receipt_ids.payment_id.amount, fee.residual),
                         (32000, 30000, 20000, 10000))

    def test_t47_currency(self):
        fee = self.posted()
        self.wizard(fee).action_match()
        usd = self.env.ref('base.USD')
        usd.active = True
        term = self.years.env['gt.cu.term'].create(dict(
            name='Legacy term', code='USD', start_date=self.day, end_date=date(2026, 12, 31)))
        bill = fee.invoice_id.sudo().copy(dict(currency_id=usd.id, invoice_date=self.day,
                                               date=self.day, invoice_date_due=self.day))
        bill.invoice_line_ids[1:].unlink()
        bill.invoice_line_ids.price_unit = 100
        bill.action_post()
        other = fee._new('fee', enrollment_id=fee.enrollment_id.id, term_id=term.id,
                         code='USD', invoice_id=bill.id)
        totals = (fee | other)._statement(date(2026, 7, 5))['totals']
        self.assertEqual((totals['INR']['due'], totals['USD']['due']), (10000, 100))
        _logger.info('T47 currencies %s', totals)

