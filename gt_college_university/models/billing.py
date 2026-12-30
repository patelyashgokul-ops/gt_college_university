from odoo import api, fields, models, Command
from .foundation import link, require


class Fee(models.Model):
    _name = 'gt.cu.fee'
    _inherit = 'gt.cu.record'
    _description = 'Term charge'
    _rec_name = 'code'
    enrollment_id = link('enrollment')
    term_id = link('term', required=False)
    code = fields.Char(required=True)
    invoice_id = fields.Many2one('account.move', required=True, ondelete='restrict', check_company=True)
    currency_id = fields.Many2one(related='invoice_id.currency_id')
    invoice_state = fields.Selection(related='invoice_id.state')
    payment_state = fields.Selection(related='invoice_id.payment_state')
    billed = fields.Monetary(related='invoice_id.amount_total')
    residual = fields.Monetary(compute='_balances')
    unapplied_credit = fields.Monetary(compute='_balances')
    reversal_ids = fields.One2many(related='invoice_id.reversal_move_ids')
    _charge = models.Constraint('UNIQUE(enrollment_id,term_id,code)', 'Charge already invoiced.')
    _move = models.Constraint('UNIQUE(invoice_id)', 'Invoice already linked.')

    @api.depends('invoice_id.amount_residual', 'invoice_id.state', 'reversal_ids.amount_residual', 'reversal_ids.state')
    def _balances(self):
        for r in self:
            r.residual = r.invoice_id.amount_residual if r.invoice_state == 'posted' else 0
            r.unapplied_credit = sum(m.amount_residual for m in r.reversal_ids if m.state == 'posted')


class FeeWizard(models.TransientModel):
    _name = 'gt.cu.fee.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Prepare a student invoice'
    enrollment_id = link('enrollment')
    term_id = link('term')
    code = fields.Char(required=True)
    product_id = fields.Many2one('product.product', required=True, check_company=True)
    journal_id = fields.Many2one('account.journal', required=True, check_company=True, domain=[('type', '=', 'sale')])
    currency_id = fields.Many2one(related='company_id.currency_id')
    amount = fields.Monetary(required=True)

    def action_prepare_invoice(self):
        self._check()
        student = self.enrollment_id
        student._authorize('finance')
        student._lock()
        company = self.company_id
        env = self.with_context({}, allowed_company_ids=[company.id]).env
        code = self.code.strip().upper()
        old = env['gt.cu.fee'].search([('enrollment_id', '=', student.id),
                                       ('term_id', '=', self.term_id.id), ('code', '=', code)])
        if old:
            env['account.move'].check_access('read')
            return old._open()
        student._require_active()
        require(not student.sudo().term_ids,
                'Assigned semesters require a confirmed installment plan. Manual charges are unavailable.')
        env['account.move'].check_access('create')
        currency = company.currency_id
        journal, product, customer = self.journal_id, self.product_id.with_env(env), student.partner_id.with_env(env)
        amount = currency.round(self.amount)
        require(code and amount > 0 and student.active and customer.active and product.active and product.sale_ok,
                'Select a customer, sale product, charge code and positive amount.')
        require(journal.active and journal.company_id == company and journal.type == 'sale'
                and (not journal.currency_id or journal.currency_id == currency), 'Choose a company-currency sales journal.')
        position = env['account.fiscal.position']._get_fiscal_position(customer)
        taxes = product.taxes_id._filter_taxes_by_company(company)
        mapped = position.map_tax(taxes) if position else taxes
        require(all(t.active and t.type_tax_use == 'sale' for t in mapped), 'Review product tax mapping.')
        invoice = env['account.move'].create({
            'move_type': 'out_invoice', 'company_id': company.id, 'partner_id': customer.id,
            'journal_id': journal.id, 'currency_id': currency.id, 'fiscal_position_id': position.id,
            'invoice_origin': f'{student.name} / {self.term_id.code} / {code}',
            'invoice_line_ids': [Command.create(dict(product_id=product.id, quantity=1, price_unit=amount,
                                                     tax_ids=[Command.set(mapped.ids)]))],
        })
        require(invoice.state == 'draft' and invoice.currency_id == currency, 'Check invoice currency and defaults.')
        fee = student._new('fee', enrollment_id=student.id, term_id=self.term_id.id, code=code, invoice_id=invoice.id)
        fee._audit('Prepared draft invoice', False, invoice.id)
        return fee._open()


class Registration(models.Model):
    _inherit = 'gt.cu.registration'

    def _can_withdraw(self):
        return super()._can_withdraw() and not self.env['gt.cu.fee'].sudo().search_count([
            ('enrollment_id', '=', self.enrollment_id.id), ('term_id', '=', self.term_id.id)])

