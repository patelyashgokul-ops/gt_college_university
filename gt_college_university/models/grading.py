from decimal import Decimal, InvalidOperation

from odoo import api, fields, models
from odoo.exceptions import AccessError

from .foundation import Record, link, require
from .history import atomic


class Grading(models.Model):
    _inherit = 'gt.cu.exam.rules'

    band_ids = fields.One2many('gt.cu.grade.band', 'rules_id', string='Grade Bands')
    scale_status = fields.Selection([('draft', 'Draft'), ('validated', 'Validated'), ('active', 'Active')],
                                    string='Scale Status', required=True, default='draft', readonly=True, index=True)
    scale_checked_by = fields.Many2one('res.users', string='Scale Validated By', readonly=True, ondelete='restrict')
    scale_checked_on = fields.Datetime('Scale Validated On', readonly=True)
    scale_activated_by = fields.Many2one('res.users', string='Scale Activated By', readonly=True, ondelete='restrict')
    scale_activated_on = fields.Datetime('Scale Activated On', readonly=True)
    scale_contents = fields.Text('Grade Intervals and Points', compute='_scale_contents')

    @api.depends('band_ids.name', 'band_ids.lower', 'band_ids.upper', 'band_ids.points')
    def _scale_contents(self):
        for rule in self:
            rule.scale_contents = '\n'.join(
                f'{b.lower}–{b.upper}  {b.name}  ({b.points:.2f})'
                for b in rule.band_ids.sorted(lambda b: b.lower))

    def _scale_guard(self, edit=False):
        self._guard()
        require(self.status == 'validated', self.env._("Validate the examination rules first."))
        if edit:
            require(self.scale_status != 'active',
                    self.env._("Active grade bands are frozen. Use a new academic policy version."))

    @atomic
    def write(self, vals):
        if 'band_ids' not in vals:
            return super().write(vals)
        self.ensure_one()
        self._scale_guard(edit=True)
        if set(vals) != {'band_ids'}:
            raise AccessError(self.env._("Save grade bands separately from examination rules."))
        # Never allow the client to move bands across policies through link or set.
        for cmd in vals['band_ids']:
            require(cmd[0] in (fields.Command.CREATE, fields.Command.UPDATE, fields.Command.DELETE)
                    and (cmd[0] == fields.Command.CREATE or cmd[1] in self.band_ids.ids),
                    self.env._("Edit only the grade bands belonging to this policy."))
        return super(Record, self).write(vals)

    def _check_scale(self):
        self.ensure_one()
        bands = self.band_ids.sorted('lower')
        require(bands, self.env._("Add grade bands before validation."))
        expected = 0
        names = set()
        for band in bands:
            require(band.lower >= expected, self.env._("Grade bands overlap at mark %s.", band.lower))
            require(band.lower == expected, self.env._("No grade covers mark %s.", expected))
            require(band.upper <= self.total_max, self.env._("A grade exceeds the maximum total of %s.", self.total_max))
            require(band.name not in names, self.env._("Use a unique grade code for each band."))
            names.add(band.name)
            expected = band.upper + 1
        require(expected == self.total_max + 1, self.env._("No grade covers mark %s.", expected))
        require(bands[0].upper == self.pass_total - 1 and bands[0].points == 0,
                self.env._("Use one zero-point failure band from zero through %s.", self.pass_total - 1))
        for previous, current in zip(bands, bands[1:]):
            require(previous.points < current.points,
                    self.env._("Grade points must increase at each passing band. Check %s.", current.name))
        return bands

    @atomic
    def action_validate_scale(self):
        self._scale_guard()
        if self.scale_status != 'draft':
            return True
        self._check_scale()
        before = self.sudo()._snapshot()
        self._put(scale_status='validated', scale_checked_by=self.env.uid, scale_checked_on=fields.Datetime.now())
        self._event('scale_validated', before)
        return True

    @atomic
    def action_activate_scale(self):
        self._scale_guard()
        if self.scale_status == 'active':
            return True
        require(self.scale_status == 'validated', self.env._("Validate the grading scale before activation."))
        self._check_scale()
        before = self.sudo()._snapshot()
        self._put(scale_status='active', scale_activated_by=self.env.uid, scale_activated_on=fields.Datetime.now())
        self._event('scale_activated', before)
        return True

    def _snapshot_scale(self):
        self.ensure_one()
        self.check_access('read')
        require(self.scale_status == 'active', self.env._("Activate the grading scale first."))
        return dict(self._snapshot_rules(), bands=[
            dict(id=b.id, grade=b.name, lower=b.lower, upper=b.upper, points=b.points)
            for b in self.band_ids.sorted('lower')])

    @api.model
    def _scale_for_policy(self, policy, on):
        return self._for_policy(policy, on).filtered(lambda row: row.scale_status == 'active')

    def _grade(self, internal=None, external=None, *, absent=False):
        snapshot = self._snapshot_scale()
        decision = self._decision(internal, external, absent=absent)
        result = dict(decision, scale=snapshot, grade=None, points=None, band_id=None)
        if decision['outcome'] in ('blocked', 'deferred'):
            return result
        # Component failures and counted absences take the failure band, retaining the actual total.
        score = decision['total'] if decision['outcome'] == 'passed' else 0
        matches = [b for b in snapshot['bands'] if b['lower'] <= score <= b['upper']]
        require(len(matches) == 1, self.env._("Exactly one grade must match. Review the scale."))
        band = matches[0]
        return dict(result, grade=band['grade'], points=band['points'], band_id=band['id'])

    def action_preview_grade(self):
        self._snapshot_scale()
        return dict(type='ir.actions.act_window', name=self.env._("Preview Grade"), target='new',
                    res_model='gt.cu.grade.preview', views=[(False, 'form')], context=dict(default_rules_id=self.id))


class GradeBand(models.Model):
    _name = 'gt.cu.grade.band'
    _inherit = 'gt.cu.record'
    _description = 'Policy Grade Band'
    _order = 'lower, id'
    _editable = 'name lower upper points'
    _inputs = 'rules_id ' + _editable

    rules_id = link('exam.rules', index=True)
    name = fields.Char('Grade', required=True)
    lower = fields.Integer('From Mark', required=True)
    upper = fields.Integer('Through Mark', required=True)
    points = fields.Float('Grade Points', required=True, digits=(10, 2))

    def _clean_band(self, data):
        vals = dict(data)
        for key in ('lower', 'upper'):
            if key in vals:
                require(type(vals[key]) is int and 0 <= vals[key] <= 2_000_000_000,
                        self.env._("Enter non-negative whole marks for grade boundaries."))
        if 'points' in vals:
            try:
                value = Decimal(str(vals['points']))
                valid = value.is_finite() and 0 <= value < 10**8 and value == value.quantize(Decimal('.01'))
            except InvalidOperation:
                valid = False
            require(valid, self.env._("Enter non-negative grade points with up to two decimal places."))
            vals['points'] = float(value)
        if 'name' in vals:
            code = vals['name']
            require(isinstance(code, str) and code.strip() and len(code.strip().split()) == 1,
                    self.env._("Enter a grade code without spaces."))
            vals['name'] = code.strip().upper()
        return vals

    def _validate(self):
        super()._validate()
        for row in self:
            require(row.lower <= row.upper, self.env._("The lower mark cannot exceed the upper mark."))
            require(row.company_id == row.rules_id.company_id, self.env._("Check the institution."))

    def _changed(self, rules, before):
        if rules.scale_status == 'validated':
            rules._put(scale_status='draft', scale_checked_by=False, scale_checked_on=False)
        rules._event('scale_changed', before)

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        rows = self.browse()
        for vals in vals_list:
            rule = self.env['gt.cu.exam.rules'].browse(vals.get('rules_id'))
            require(rule.exists(), self.env._("Choose examination rules first."))
            rule._scale_guard(edit=True)
            before = rule.sudo()._snapshot()
            rows |= super().create(self._clean_band(vals))
            self._changed(rule, before)
        return rows

    @atomic
    def write(self, vals):
        self.check_access('write')
        for band in self.sorted('id'):
            rule = band.rules_id
            rule._scale_guard(edit=True)
            before = rule.sudo()._snapshot()
            super(GradeBand, band).write(self._clean_band(vals))
            if before != rule.sudo()._snapshot():
                self._changed(rule, before)
        return True

    @atomic
    def unlink(self):
        self.check_access('unlink')
        for band in self.sorted('id'):
            rule = band.rules_id
            rule._scale_guard(edit=True)
            before = rule.sudo()._snapshot()
            super(Record, band).unlink()
            self._changed(rule, before)
        return True


class GradePreview(models.TransientModel):
    _name = 'gt.cu.grade.preview'
    _description = 'Preview Grade'

    rules_id = link('exam.rules', readonly=True)
    internal = fields.Char('Internal Marks', required=True)
    external = fields.Char('External Marks', required=True)
    result = fields.Char(compute='_preview')

    @api.depends('rules_id', 'internal', 'external')
    def _preview(self):
        for row in self:
            row.result = False
            if not row.rules_id or not row.internal or not row.external:
                continue
            require(all(v.isascii() and v.isdigit() and len(v) <= 10 for v in (row.internal, row.external)),
                    self.env._("Enter whole marks for both components."))
            grade = row.rules_id._grade(int(row.internal), int(row.external))
            row.result = self.env._("%s marks · %s · %s points", grade['total'], grade['grade'], grade['points'])
