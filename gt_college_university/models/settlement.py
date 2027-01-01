from odoo import fields, models

from .foundation import link, require
from .history import atomic


class Receipt(models.Model):
    _name = 'gt.cu.receipt'
    _inherit = 'gt.cu.record'
    _description = 'Fee payment reference'
    _rec_name = 'reference'

    fee_id = link('fee')
    reference = fields.Char(required=True)
    payment_id = fields.Many2one('account.payment', check_company=True, required=True, ondelete='restrict')
    _operation = models.Constraint('UNIQUE(company_id, reference)', 'This transaction reference is already registered.')
    _payment = models.Constraint('UNIQUE(payment_id)', 'Payment already registered.')

    def action_print(self):
        self._authorize('finance')
        require(self.payment_id in self.fee_id._payments(), 'Only matched payments have a current receipt.')
        return self.payment_id.action_print_receipt()


class Fee(models.Model):
    _inherit = 'gt.cu.fee'

    receipt_ids = fields.One2many('gt.cu.receipt', 'fee_id')
    # Native unlink removes the allocation. Keep its effective interval for past statements.
    removed_matches = fields.Json(copy=False)

    def _matches(self):
        self.ensure_one()
        return self.invoice_id.line_ids.filtered(
            lambda l: l.account_type == 'asset_receivable').matched_credit_ids

    def _payments(self):
        return self._matches().credit_move_id.payment_id.filtered(
            lambda p: p.state in ('paid', 'reconciled') and p.move_id.state == 'posted')

    def _entry(self, match):
        line = match.credit_move_id
        kind = 'credit' if line.move_id.move_type == 'out_refund' else (
            'cash' if line.payment_id or line.statement_line_id else 'other')
        start = str(match.max_date)
        for old in self.removed_matches or []:
            if old['line'] == line.id:
                start = max(start, old['end'])
        return dict(start=start, line=line.id, kind=kind, amount=match.debit_amount_currency,
                    source=line.move_id.name)

    def _statement(self, cutoff=None):
        rows, totals = [], {}
        for fee in self:
            move = fee.invoice_id
            if move.state != 'posted' or (cutoff and move.date > cutoff):
                continue
            cur = move.currency_id
            amounts = dict(billed=move.amount_total, cash=0., credit=0., other=0.)
            entries = [fee._entry(m) for m in fee._matches()]
            if cutoff:
                day = str(cutoff)
                entries = [e for e in entries + (fee.removed_matches or [])
                           if e['start'] <= day < e.get('end', '9999-12-31')]
            for entry in entries:
                amounts[entry['kind']] += entry['amount']
            computed = cur.round(amounts['billed'] - amounts['cash'] - amounts['credit'] - amounts['other'])
            amounts['due'] = computed if cutoff else move.amount_residual
            amounts['difference'] = cur.round(amounts['due'] - computed)
            total = totals.setdefault(cur.name, dict.fromkeys(amounts, 0.))
            for key, val in amounts.items():
                total[key] = cur.round(total[key] + val)
            rows.append(dict(amounts, id=fee.id, number=move.name, date=move.date, due_date=move.invoice_date_due,
                             currency=cur.name, entries=entries))
        return dict(rows=rows, totals=totals, cutoff=cutoff)

    def action_register(self):
        self._authorize('finance')
        require(self.invoice_state == 'posted', 'Choose a posted invoice.')
        return dict(type='ir.actions.act_window', name='Register Payment', res_model='gt.cu.match.wizard',
                    views=[(False, 'form')], target='new',
                    context=dict(default_fee_id=self.id, default_amount=self.residual))

    def action_accounting(self):
        self._authorize('finance')
        self.invoice_id.check_access('read')
        return dict(type='ir.actions.act_window', name='Invoice', res_model='account.move',
                    views=[(False, 'form')], res_id=self.invoice_id.id)


class Partial(models.Model):
    _inherit = 'account.partial.reconcile'

    def unlink(self):
        fees = self.env['gt.cu.fee'].sudo().search([('invoice_id', 'in', self.debit_move_id.move_id.ids)])
        for fee in fees:
            matches = fee._matches() & self.sudo()
            if matches:
                fee._lock()
                history = list(fee.removed_matches or [])
                for match in matches:
                    history.append(dict(fee._entry(match), end=str(fields.Date.today()), actor=self.env.uid))
                fee._put(removed_matches=history)
        return super().unlink()


class Match(models.TransientModel):
    _name = 'gt.cu.match.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Register and match fee payment'

    fee_id = link('fee')
    currency_id = fields.Many2one(related='fee_id.currency_id')
    amount = fields.Monetary(required=True)
    date = fields.Date(required=True, default=fields.Date.context_today)
    reference = fields.Char(required=True, help='Unique bank transaction or cash voucher number. Reuse when retrying.')
    journal_id = fields.Many2one('account.journal', check_company=True, required=True,
                                 domain=[('type', 'in', ['bank', 'cash'])])
    method_id = fields.Many2one('account.payment.method.line', required=True)

    @atomic
    def action_match(self):
        self._check()
        self.fee_id._authorize('finance')
        env = self.with_context({}, allowed_company_ids=self.company_id.ids).env
        fee = self.fee_id.with_env(env)
        fee._lock()
        move, cur = fee.invoice_id, fee.currency_id
        move.check_access('read')
        ref = self.reference.strip().upper()
        journal, method = self.journal_id, self.method_id
        require(ref and move.state == 'posted' and move.move_type == 'out_invoice'
                and move.company_id == self.company_id and move.partner_id == fee.enrollment_id.partner_id
                and move.date <= self.date <= fields.Date.context_today(self), 'Check transaction, payer and dates.')
        require(journal.active and journal.company_id == self.company_id and journal.type in ('bank', 'cash')
                and (not journal.currency_id or journal.currency_id == cur)
                and method in journal.inbound_payment_method_line_ids and method.payment_account_id,
                'Choose an inbound method with a payment account in the correct company and currency.')
        require(self.amount > 0 and cur.round(self.amount) == self.amount, 'Enter a positive rounded payment.')
        old = env['gt.cu.receipt'].search([('company_id', '=', self.company_id.id), ('reference', '=', ref)])
        if old:
            p = old.payment_id
            require(old.fee_id == fee and p.amount == self.amount and p.date == self.date
                    and p.payment_method_line_id == method and p.currency_id == cur and p in fee._payments(),
                    'Reference already used. Review the original payment and matching.')
            return fee.action_accounting()
        require(cur.compare_amounts(self.amount, move.amount_residual) <= 0, 'Payment exceeds outstanding fees.')
        before = move.amount_residual
        register = env['account.payment.register'].with_context(
            active_model='account.move', active_ids=move.ids).create(dict(
                journal_id=journal.id, payment_method_line_id=method.id, payment_date=self.date,
                amount=self.amount, currency_id=cur.id, communication=ref, payment_difference_handling='open'))
        payment = register._create_payments()
        require(len(payment) == 1 and payment in fee._payments() and payment.currency_id == cur
                and payment.company_id == self.company_id and payment.amount == self.amount
                and payment.payment_method_line_id == method and payment.date == self.date
                and not cur.compare_amounts(before - move.amount_residual, self.amount),
                'Payment did not match this invoice exactly. Review accounting settings.')
        fee._new('receipt', fee_id=fee.id, reference=ref, payment_id=payment.id)
        fee._audit('Matched payment ' + ref, before, move.amount_residual)
        return fee.action_accounting()

class Statement(models.TransientModel):
    _name = 'gt.cu.statement.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Download fee statement'

    enrollment_id = link('enrollment')
    cutoff = fields.Date(string='As of')

    def _data(self):
        self._check()
        self.enrollment_id._authorize('finance')
        return self.env['gt.cu.fee'].search([
            ('company_id', '=', self.company_id.id), ('enrollment_id', '=', self.enrollment_id.id)
        ], order='id')._statement(self.cutoff)

    def action_download(self):
        self._data()
        return dict(type='ir.actions.act_url', url=f'/college/statement/{self.id}', target='download')

