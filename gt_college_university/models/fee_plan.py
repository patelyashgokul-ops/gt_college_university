import math
import re
from decimal import Decimal, ROUND_HALF_UP

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, Command

from .foundation import Record, link, require
from .history import atomic


def units(currency, amount):
    """Work in whole multiples of the currency rounding increment."""
    require(math.isfinite(amount), 'Enter a finite amount.')
    return int((Decimal(str(amount)) / Decimal(str(currency.rounding))).to_integral_value(ROUND_HALF_UP))


def money(currency, count):
    return float(Decimal(count) * Decimal(str(currency.rounding)))


def distribute(total, weights):
    """Largest remainders, with a stable item order for ties."""
    size = sum(weights)
    if not size:
        require(not total, 'No components remain to allocate.')
        return [0] * len(weights)
    require(0 <= total <= size, 'Amount exceeds the remaining balance.')
    parts = [divmod(total * w, size) for w in weights]
    result = [p[0] for p in parts]
    for i in sorted(range(len(parts)), key=lambda i: -parts[i][1])[:total - sum(result)]:
        result[i] += 1
    return result


class FeeDraft(models.AbstractModel):
    _name = 'gt.cu.fee.draft'
    _inherit = 'gt.cu.record'
    _description = 'Fee configuration draft'

    currency_id = fields.Many2one('res.currency', required=True, default=lambda s: s.env.company.currency_id)

    def _draft(self):
        self._authorize('finance')
        self._lock()
        require(self.state == 'draft', 'Preserve this version. Create a new draft instead.')

    def _before_edit(self, vals):
        for row in self:
            row._draft()

    def _validate(self):
        super()._validate()
        for row in self:
            row._authorize('finance')
            require(row.currency_id.active, 'Use an active currency.')

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        return super().create(vals_list)

    @atomic
    def write(self, vals):
        return super().write(vals)


class Structure(models.Model):
    _name = 'gt.cu.fee.structure'
    _inherit = 'gt.cu.fee.draft'
    _description = 'Fee structure'
    _order = 'date_from desc, id desc'
    _inputs = _editable = 'name semester_id currency_id date_from date_to item_ids'

    name = fields.Char(required=True)
    semester_id = link('semester', index=True)
    batch_id = fields.Many2one(related='semester_id.batch_id', store=True)
    program_id = fields.Many2one(related='semester_id.program_id', store=True)
    version = fields.Integer(readonly=True)
    date_from = fields.Date(required=True)
    date_to = fields.Date(required=True)
    item_ids = fields.One2many('gt.cu.fee.item', 'structure_id', string='Fee items')
    gross = fields.Monetary(compute='_gross')
    state = fields.Selection([('draft', 'Draft'), ('active', 'Active')], default='draft', required=True, readonly=True)
    activated_by = fields.Many2one('res.users', readonly=True)
    activated_at = fields.Datetime(readonly=True)
    _version_once = models.UniqueIndex('(semester_id, currency_id, version) WHERE version > 0')

    @api.depends('item_ids.amount', 'currency_id')
    def _gross(self):
        for row in self:
            row.gross = row.currency_id.round(sum(row.item_ids.mapped('amount'))) if row.currency_id else 0

    def _validate(self):
        super()._validate()
        for row in self:
            require(row.name.strip() and row.date_from <= row.date_to, 'Check the structure name and effective dates.')
            row.semester_id.check_access('read')

    def _ready(self):
        self._validate()
        require(self.semester_id.active and self.batch_id.active and self.program_id.active
                and self.batch_id.status == 'active' and self.semester_id.status in ('draft', 'open'),
                'Choose an available semester in an active batch.')
        require(self.item_ids and self.gross > 0, 'Add at least one positive fee item.')
        self.item_ids._validate()

    def action_save(self):
        self._draft()
        self._ready()
        return True

    @atomic
    def action_activate(self):
        self._authorize('finance')
        self.semester_id._lock()
        self._draft()
        self._ready()
        domain = [('semester_id', '=', self.semester_id.id), ('currency_id', '=', self.currency_id.id),
                  ('state', '=', 'active')]
        require(not self.search_count(domain + [('date_from', '<=', self.date_to), ('date_to', '>=', self.date_from)]),
                'An active fee structure already covers these dates for this semester and currency.')
        previous = self.search(domain, order='version desc', limit=1)
        self._put(state='active', version=(previous.version or 0) + 1,
                  activated_by=self.env.uid, activated_at=fields.Datetime.now())
        self._audit('Activated fee structure', 'draft', self.version)
        return dict(type='ir.actions.client', tag='reload')

    def action_revision(self):
        self._authorize('finance')
        require(self.state == 'active', 'Activate this structure first.')
        items = [Command.create(dict(code=i.code, product_id=i.product_id.id, account_id=i.account_id.id,
                                     amount=i.amount, tax_ids=[Command.set(i.tax_ids.ids)])) for i in self.item_ids]
        return dict(type='ir.actions.act_window', name='New fee structure', res_model=self._name,
                    views=[(False, 'form')], context=dict(default_name=self.name, default_item_ids=items,
                                                        default_currency_id=self.currency_id.id))


class FeeDetail(models.AbstractModel):
    _name = 'gt.cu.fee.detail'
    _inherit = 'gt.cu.record'
    _description = 'Draft fee detail'

    currency_id = fields.Many2one('res.currency')
    amount = fields.Monetary(required=True)

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        for vals in vals_list:
            parent = self.env[self._fields[self._parent_field].comodel_name].browse(vals.get(self._parent_field))
            require(parent, 'Select a parent draft.')
            parent._draft()
        return super().create(vals_list)

    def _before_edit(self, vals):
        for parent in self.mapped(self._parent_field):
            parent._draft()

    @atomic
    def write(self, vals):
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        self._before_edit({})
        return super(Record, self).unlink()

    def _validate(self):
        super()._validate()
        for row in self:
            require(row.amount > 0 and units(row.currency_id, row.amount) > 0,
                    'Fee items and installments must be positive.')


class Item(models.Model):
    _name = 'gt.cu.fee.item'
    _inherit = 'gt.cu.fee.detail'
    _description = 'Fee item'
    _rec_name = 'code'
    _parent_field = 'structure_id'
    _editable = 'code amount product_id account_id tax_ids'
    _inputs = 'structure_id ' + _editable

    structure_id = link('fee.structure', index=True)
    currency_id = fields.Many2one(related='structure_id.currency_id')
    code = fields.Char('Item code', required=True)
    product_id = fields.Many2one('product.product', check_company=True, ondelete='restrict', required=True)
    account_id = fields.Many2one('account.account', string='Income account', required=True,
                                 ondelete='restrict', check_company=True)
    tax_ids = fields.Many2many('account.tax', check_company=True, string='Sales taxes')
    _code_once = models.Constraint('UNIQUE(structure_id, code)', 'Duplicate fee item code.')

    def _validate(self):
        super()._validate()
        for item in self:
            require(re.fullmatch('[A-Z0-9][A-Z0-9_-]{0,39}', item.code or ''),
                    'Use an uppercase item code such as TUITION, EXAM, LAB or OTHER.')
            require(item.product_id.active and item.product_id.sale_ok, 'Select an active sale product.')
            account = item.account_id
            require(account.active and item.company_id in account.company_ids
                    and account.account_type in ('income', 'income_other')
                    and (not account.currency_id or account.currency_id == item.currency_id),
                    'Choose a matching income account for this institution and currency.')
            require(all(t.active and t.company_id == item.company_id and t.type_tax_use == 'sale'
                        and not t.price_include for t in item.tax_ids), 'Use active, tax-exclusive sales taxes.')


class FeePlan(models.Model):
    _name = 'gt.cu.fee.plan'
    _inherit = 'gt.cu.fee.draft'
    _description = 'Installment plan'
    _rec_name = 'enrollment_id'
    _order = 'id desc'
    _editable = ('structure_id enrollment_id effective_date discount_type discount_value evidence '
                 'first_due count installment_ids')
    _inputs = _editable

    structure_id = link('fee.structure')
    currency_id = fields.Many2one(related='structure_id.currency_id', readonly=True, required=False, default=None)
    enrollment_id = link('enrollment', index=True)
    semester_id = fields.Many2one(related='structure_id.semester_id')
    student_term_id = link('student.term', required=False, readonly=True)
    effective_date = fields.Date(default=fields.Date.today, required=True)
    discount_type = fields.Selection([('fixed', 'Fixed'), ('percent', 'Percentage')], required=True, default='fixed')
    discount_value = fields.Float('Discount input', digits=(16, 6))
    evidence = fields.Char('Approval reference')
    approved_by = fields.Many2one('res.users', readonly=True)
    approved_at = fields.Datetime(readonly=True)
    first_due = fields.Date('First due date')
    count = fields.Integer('Installment count', default=3)
    installment_ids = fields.One2many('gt.cu.fee.installment', 'plan_id')
    allocation_ids = fields.One2many('gt.cu.fee.allocation', 'plan_id')
    state = fields.Selection([('draft', 'Draft'), ('confirmed', 'Confirmed')], default='draft', required=True, readonly=True)
    confirmed_by = fields.Many2one('res.users', readonly=True)
    confirmed_at = fields.Datetime(readonly=True)
    gross = fields.Monetary(compute='_amounts', store=True)
    discount = fields.Monetary(compute='_amounts', store=True)
    tax = fields.Monetary(compute='_amounts', store=True)
    net = fields.Monetary(compute='_amounts', store=True)
    difference = fields.Monetary(compute='_difference')
    _once = models.UniqueIndex("(student_term_id) WHERE state = 'confirmed'")

    def _components(self):
        cur = self.currency_id
        items = self.structure_id.item_ids.sorted('id')
        amounts = [units(cur, i.amount) for i in items]
        gross = sum(amounts)
        value = self.discount_value
        require(math.isfinite(value) and value >= 0, 'Discount cannot be negative.')
        if self.discount_type == 'percent':
            require(value <= 100, 'Percentage discount cannot exceed 100%.')
            discount = int((Decimal(gross) * Decimal(str(value)) / 100).to_integral_value(ROUND_HALF_UP))
        else:
            require(value <= money(cur, gross), 'Discount exceeds the original fee.')
            discount = units(cur, value)
        require(discount <= gross, 'Discount exceeds the original fee.')
        result = []
        for item, amount, reduction in zip(items, amounts, distribute(discount, amounts)):
            base = amount - reduction
            taxes = item.tax_ids.with_context({}, allowed_company_ids=[self.company_id.id])
            detail = taxes.compute_all(money(cur, base), currency=cur, product=item.product_id,
                                       partner=self.enrollment_id.partner_id, handle_price_include=False) if taxes else {}
            tax = units(cur, detail.get('total_included', money(cur, base))) - base
            require(tax >= 0, 'Review the tax setup for this item.')
            result.append((item, amount, reduction, base, tax))
        return result

    @api.depends('net', 'installment_ids.amount')
    def _difference(self):
        for plan in self:
            plan.difference = plan.net - sum(plan.installment_ids.mapped('amount'))

    @api.depends('structure_id', 'discount_value', 'discount_type', 'enrollment_id')
    def _amounts(self):
        for plan in self:
            parts = plan._components() if plan.structure_id and plan.currency_id else []
            totals = [sum(r[i] for r in parts) for i in (1, 2, 4)]
            plan.gross, plan.discount, plan.tax = [money(plan.currency_id, n) if parts else 0 for n in totals]
            plan.net = plan.gross - plan.discount + plan.tax

    def _validate(self):
        super()._validate()
        for plan in self:
            structure = plan.structure_id
            require(structure.state == 'active' and structure.date_from <= plan.effective_date <= structure.date_to,
                    'Use an active fee structure covering the effective date.')
            enrollment = plan.enrollment_id
            enrollment.check_access('read')
            require(enrollment.sudo().batch_id == structure.batch_id and enrollment.program_id == structure.program_id
                    and structure.semester_id in enrollment.sudo().term_ids.semester_id,
                    'Enrollment and fee structure must match the assigned program, batch and semester.')
            require(1 <= plan.count <= 120, 'Choose 1 to 120 installments.')
            plan._components()

    def _before_edit(self, vals):
        super()._before_edit(vals)
        if vals.keys() & {'structure_id', 'enrollment_id', 'discount_type', 'discount_value', 'evidence', 'effective_date'}:
            self._put(approved_by=False, approved_at=False)

    def action_discount(self):
        self._draft()
        self._validate()
        require(self.discount > 0 and (self.evidence or '').strip(), 'Enter a positive discount and approval reference.')
        self._put(approved_by=self.env.uid, approved_at=fields.Datetime.now())
        self._audit(self.evidence, self.gross, self.discount)
        return dict(type='ir.actions.client', tag='reload')

    @atomic
    def action_split(self):
        self._draft()
        self._validate()
        require(self.first_due and self.net > 0, 'Enter the first due date and a positive net amount.')
        total = units(self.currency_id, self.net)
        each = (2 * total + self.count) // (2 * self.count)
        last = total - each * (self.count - 1)
        require(each > 0 and last > 0, 'Use fewer installments for this amount.')
        if self.installment_ids:
            self.installment_ids.unlink()
        for i in range(self.count):
            self.env['gt.cu.fee.installment'].create(dict(
                plan_id=self.id, due_date=self.first_due + relativedelta(months=i),
                amount=money(self.currency_id, last if i == self.count - 1 else each)))
        return dict(type='ir.actions.client', tag='reload')

    @atomic
    def action_confirm(self):
        self._authorize('finance')
        self.enrollment_id._lock()
        self._lock()
        if self.state == 'confirmed':
            return True
        self.enrollment_id._require_active()
        self._validate()
        self.structure_id._ready()
        term = self.enrollment_id.sudo().term_ids.filtered(lambda t: t.semester_id == self.semester_id)
        require(not self.search_count([('student_term_id', '=', term.id), ('state', '=', 'confirmed')]),
                'A confirmed fee plan already exists for this student semester.')
        require(not self.discount or (self.approved_by and self.approved_at and (self.evidence or '').strip()),
                'Apply the discount with its approval reference before confirmation.')
        schedule = self.installment_ids.sorted('due_date')
        require(len(schedule) == self.count and len(set(schedule.mapped('due_date'))) == self.count,
                'Provide one distinct due date for every installment.')
        schedule._validate()
        cur = self.currency_id
        parts = self._components()
        balances = [n for row in parts for n in row[3:]]
        due = [units(cur, line.amount) for line in schedule]
        difference = sum(balances) - sum(due)
        require(not difference, f'Installment difference {money(cur, difference):g}. Match the net fee.')
        require(sum(balances) == units(cur, self.net), 'Tax setup changed. Refresh the plan before confirmation.')
        discounts = [row[2] for row in parts]
        for line, amount in zip(schedule, due):
            shares = distribute(amount, balances)
            for i, (item, original, reduction, base, tax) in enumerate(parts):
                subtotal, levy = shares[2*i:2*i+2]
                remaining = balances[2*i]
                cut = (discounts[i] if remaining == subtotal else
                       (discounts[i] * subtotal + remaining // 2) // remaining)
                discounts[i] -= cut
                self._new('fee.allocation', plan_id=self.id, installment_id=line.id, item_id=item.id,
                          original=money(cur, subtotal + cut), discount=money(cur, cut),
                          tax=money(cur, levy), amount=money(cur, subtotal + levy))
            balances = [a-b for a, b in zip(balances, shares)]
        require(not any(balances + discounts), 'Unallocated fee balance.')
        self._put(state='confirmed', confirmed_at=fields.Datetime.now(), confirmed_by=self.env.uid,
                  student_term_id=term.id)
        self._audit('Confirmed installment plan', self.gross, self.net)
        return dict(type='ir.actions.client', tag='reload')


class Installment(models.Model):
    _name = 'gt.cu.fee.installment'
    _inherit = 'gt.cu.fee.detail'
    _description = 'Fee installment'
    _parent_field = 'plan_id'
    _order = 'due_date, id'
    _rec_name = 'due_date'
    _editable = 'amount due_date'
    _inputs = 'plan_id ' + _editable
    plan_id = link('fee.plan', index=True)
    currency_id = fields.Many2one(related='plan_id.currency_id')
    due_date = fields.Date(required=True)


class Allocation(models.Model):
    _name = 'gt.cu.fee.allocation'
    _inherit = 'gt.cu.record'
    _description = 'Installment component'
    _rec_name = 'item_id'
    _order = 'installment_id, item_id'
    plan_id = link('fee.plan', index=True)
    installment_id = link('fee.installment')
    item_id = link('fee.item')
    currency_id = fields.Many2one(related='plan_id.currency_id')
    original = fields.Monetary()
    discount = fields.Monetary()
    tax = fields.Monetary()
    amount = fields.Monetary('Net including tax')
    _unique = models.Constraint('UNIQUE(installment_id,item_id)', 'Duplicate installment component.')
