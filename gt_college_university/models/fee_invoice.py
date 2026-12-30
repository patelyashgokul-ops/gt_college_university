from odoo import Command, api, fields, models

from .foundation import link, require
from .history import atomic


class Fee(models.Model):
    _inherit = 'gt.cu.fee'

    installment_id = link('fee.installment', required=False, index=True)
    current_bill = fields.Boolean(default=False)
    issued_on = fields.Date()
    journal_id = fields.Many2one('account.journal', check_company=True, ondelete='restrict')
    generated_by = fields.Many2one('res.users', ondelete='restrict')
    _obligation = models.UniqueIndex('(installment_id) WHERE current_bill')
    _source_check = models.Constraint(
        'CHECK ((term_id IS NULL) <> (installment_id IS NULL))', 'Choose one charge source.')

    def _reconcile_invoice(self):
        self._authorize('finance')
        bill, part = self.invoice_id, self.installment_id
        bill.check_access('read')
        require(self.current_bill and bill.state != 'cancel', 'This invoice has been cancelled or replaced.')
        part._ready()
        payer, position, lines = part._invoice_values(self.journal_id, self.issued_on)
        cur = part.currency_id
        require(bill.move_type == 'out_invoice' and bill.company_id == part.company_id
                and bill.partner_id == payer and bill.journal_id == self.journal_id
                and bill.currency_id == cur and bill.fiscal_position_id == position
                and bill.invoice_date == self.issued_on and bill.invoice_date_due == part.due_date
                and not bill.invoice_payment_term_id, 'Invoice header differs from the confirmed installment.')
        actual = bill.invoice_line_ids.filtered(lambda l: l.display_type == 'product')
        require(len(actual) == len(lines), 'Invoice item count differs from the confirmed allocation.')
        for row, values in lines:
            line = actual.filtered(lambda l: l.name == values['name'])
            require(len(line) == 1 and line.product_id.id == values['product_id']
                    and line.account_id.id == values['account_id'] and line.quantity == 1
                    and not line.discount and set(line.tax_ids.ids) == set(values['taxes'])
                    and not cur.compare_amounts(line.price_subtotal, row.original - row.discount)
                    and not cur.compare_amounts(line.price_total, row.amount),
                    f'Check {row.item_id.code} product, account, taxes and amount against the approved allocation.')
        require(not cur.compare_amounts(bill.amount_total, part.amount)
                and not cur.compare_amounts(bill.amount_tax, sum(part.allocation_ids.mapped('tax'))),
                'Invoice tax or total differs from the confirmed installment.')


class Installment(models.Model):
    _inherit = 'gt.cu.fee.installment'

    enrollment_id = fields.Many2one(related='plan_id.enrollment_id', store=True)
    structure_id = fields.Many2one(related='plan_id.structure_id')
    payer_id = fields.Many2one(related='enrollment_id.partner_id')
    allocation_ids = fields.One2many('gt.cu.fee.allocation', 'installment_id', readonly=True)
    bill_ids = fields.One2many('gt.cu.fee', 'installment_id', readonly=True)
    bill_id = fields.Many2one('gt.cu.fee', string='Current charge', compute='_bill', store=True)
    invoice_id = fields.Many2one(related='bill_id.invoice_id', compute_sudo=False)
    invoice_state = fields.Selection(related='bill_id.invoice_state', compute_sudo=False)
    residual = fields.Monetary(related='bill_id.residual', compute_sudo=False)

    @api.depends('bill_ids.current_bill')
    def _bill(self):
        for row in self:
            row.bill_id = row.bill_ids.filtered('current_bill')[:1]

    def _ready(self):
        plan = self.plan_id
        require(plan.state == 'confirmed' and plan.student_term_id
                and plan.student_term_id.enrollment_id == self.enrollment_id
                and plan.student_term_id.semester_id == plan.semester_id
                and self.enrollment_id.sudo().batch_id == self.structure_id.batch_id
                and self.enrollment_id.program_id == self.structure_id.program_id,
                'Choose a confirmed plan matching this enrollment and semester.')
        self.enrollment_id._require_active()
        require(self.allocation_ids and self.allocation_ids.plan_id == plan
                and self.allocation_ids.item_id == self.structure_id.item_ids
                and not self.currency_id.compare_amounts(sum(self.allocation_ids.mapped('amount')), self.amount),
                'The confirmed fee allocations do not balance.')

    def _invoice_values(self, journal, date):
        company, cur, payer = self.company_id, self.currency_id, self.payer_id
        require(payer and payer.active and (not payer.company_id or payer.company_id == company),
                'Set an active payer contact on the enrollment.')
        require(journal and journal.active and journal.type == 'sale' and journal.company_id == company
                and (not journal.currency_id or journal.currency_id == cur),
                'Select an active sales journal for the institution and invoice currency.')
        require(date and date <= self.due_date, 'Enter an invoice date on or before the installment due date.')
        require(cur.active, 'Activate the plan currency in Accounting.')
        position = self.env['account.fiscal.position']._get_fiscal_position(payer)
        receivable = payer.commercial_partner_id.property_account_receivable_id
        require(receivable and receivable.active and receivable.account_type == 'asset_receivable',
                'Configure a receivable account for this payer in the invoice company.')
        lines = []
        for row in self.allocation_ids:
            item = row.item_id
            account = position.map_account(item.account_id) if position else item.account_id
            taxes = position.map_tax(item.tax_ids) if position else item.tax_ids
            require(account and account.active and company in account.company_ids
                    and account.account_type in ('income', 'income_other')
                    and (not account.currency_id or account.currency_id == cur),
                    f'Configure an active income account for {item.code} in this company and currency.')
            require(item.product_id.active and item.product_id.sale_ok, f'Activate the sale product for {item.code}.')
            require(all(t.active and t.company_id == company and t.type_tax_use == 'sale' and not t.price_include
                        for t in taxes), f'Review the sales tax mapping for {item.code}.')
            lines.append((row, dict(name=f'{item.code} · {item.product_id.with_context(lang=None).name}', product_id=item.product_id.id,
                                    account_id=account.id, quantity=1, price_unit=cur.round(row.original - row.discount),
                                    taxes=taxes.ids)))
        return payer, position, lines

    def action_prepare(self):
        self._authorize('finance')
        self.env['account.move'].check_access('read')
        if self.invoice_id and self.invoice_state != 'cancel':
            return self.action_review()
        self._ready()
        journal = self.env['account.journal'].search([
            ('company_id', '=', self.company_id.id), ('type', '=', 'sale'),
            ('currency_id', 'in', [False, self.currency_id.id])], limit=1)
        return dict(type='ir.actions.act_window', name='Review invoice setup', target='new',
                    res_model='gt.cu.fee.invoice.wizard', views=[(False, 'form')],
                    context=dict(default_installment_id=self.id, default_journal_id=journal.id))

    @atomic
    def _generate(self, journal, date):
        self._authorize('finance')
        self.env['account.move'].check_access('read')
        # Force concurrent generators to retry with a fresh database snapshot.
        part = self.with_context({}, allowed_company_ids=self.company_id.ids)
        part.enrollment_id._lock()
        part._lock()
        previous = part.bill_id
        if previous and previous.invoice_state != 'cancel':
            return previous.invoice_id
        part._ready()
        moves = part.env['account.move']
        moves.check_access('create')
        journal = journal.with_env(part.env)
        journal.check_access('read')
        payer, position, lines = part._invoice_values(journal, date)
        origin = f'{part.enrollment_id.name} / {part.structure_id.name} / {part.due_date}'
        commands = []
        for _, values in lines:
            values['tax_ids'] = [Command.set(values.pop('taxes'))]
            commands.append(Command.create(values))
        bill = moves.with_context(default_move_type='out_invoice').create(dict(
            move_type='out_invoice', company_id=part.company_id.id, journal_id=journal.id,
            partner_id=payer.id, currency_id=part.currency_id.id, invoice_date=date,
            invoice_payment_term_id=False, invoice_date_due=part.due_date, invoice_origin=origin,
            fiscal_position_id=position.id, invoice_line_ids=commands))
        require(bill.state == 'draft', 'Review the invoice draft before posting.')
        if previous:
            previous._put(current_bill=False)
            # Retire the cancelled reference before the partial unique index sees the replacement.
            previous.flush_recordset(['current_bill'])
        fee = part._new('fee', code=f'INST-{part.id}-{bill.id}', invoice_id=bill.id,
                        enrollment_id=part.enrollment_id.id, installment_id=part.id, current_bill=True,
                        generated_by=part.env.uid, issued_on=date, journal_id=journal.id).with_env(part.env)
        fee._reconcile_invoice()
        fee._audit('Generated installment invoice', previous.invoice_id.id, bill.id)
        return bill

    def action_review(self):
        self._authorize('finance')
        require(self.invoice_id, 'Generate an invoice first.')
        self.invoice_id.check_access('read')
        return dict(type='ir.actions.act_window', res_model='account.move', res_id=self.invoice_id.id,
                    views=[(False, 'form')], target='current', name='Customer invoice')

    def action_post(self):
        self._authorize('finance')
        require(self.invoice_state == 'draft', 'Review a draft invoice before posting.')
        return self.invoice_id.action_post() or dict(type='ir.actions.client', tag='reload')

    def action_print(self):
        self._authorize('finance')
        require(self.invoice_state == 'posted', 'Post the invoice before printing.')
        self.invoice_id.check_access('read')
        return self.invoice_id.action_print_pdf()


class InvoiceWizard(models.TransientModel):
    _name = 'gt.cu.fee.invoice.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Review installment invoice'

    installment_id = link('fee.installment')
    payer_id = fields.Many2one(related='installment_id.payer_id')
    currency_id = fields.Many2one(related='installment_id.currency_id')
    amount = fields.Monetary(related='installment_id.amount')
    due_date = fields.Date(related='installment_id.due_date')
    journal_id = fields.Many2one('account.journal', check_company=True, domain=[('type', '=', 'sale')])
    invoice_date = fields.Date(default=fields.Date.context_today, required=True)

    def action_generate(self):
        self._check()
        self.installment_id._generate(self.journal_id, self.invoice_date)
        return self.installment_id.action_review()


class AccountMove(models.Model):
    _inherit = 'account.move'

    def write(self, vals):
        # Odoo's native Post, Cancel and Reset to Draft actions all write state.
        if self and 'state' in vals:
            fees = self.env['gt.cu.fee'].sudo().search([
                ('invoice_id', 'in', self.ids), ('installment_id', '!=', False)])
            if fees:
                return self._write_fee_state(vals, fees.with_env(self.env))
        return super().write(vals)

    @atomic
    def _write_fee_state(self, vals, fees):
        for fee in fees:
            fee._authorize('finance')
            fee.enrollment_id._lock()
            fee.installment_id._lock()
            require(fee.current_bill and fee.invoice_state == 'draft' and vals['state'] in ('posted', 'cancel'),
                    'Keep cancelled references. Use an accounting credit note to reverse a posted fee invoice.')
            if vals['state'] == 'posted':
                fee._reconcile_invoice()
        result = super().write(vals)
        for fee in fees:
            if vals['state'] == 'posted':
                fee._reconcile_invoice()
            fee._audit('Invoice ' + vals['state'], 'draft', fee.invoice_id.id)
        return result
