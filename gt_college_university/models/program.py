from decimal import Decimal, InvalidOperation
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .department import REG
from .foundation import require
from .history import atomic, required_reason
from .roles import utc_today

LEVELS = [('certificate', 'Certificate'), ('diploma', 'Diploma'), ('undergraduate', 'Undergraduate'),
          ('postgraduate', 'Postgraduate'), ('integrated', 'Integrated Degree'),
          ('doctoral', 'Doctoral'), ('other', 'Other')]
MODES = [('full', 'Full Time'), ('part', 'Part Time'), ('distance', 'Distance Learning'),
         ('online', 'Online'), ('hybrid', 'Hybrid')]
REQUIREMENTS = {'name', 'code', 'department_id', 'level', 'degree_title', 'duration',
                'duration_unit', 'total_semesters', 'required_credits'}


class Program(models.Model):
    _name = 'gt.cu.program'
    _inherit = ['gt.cu.program', 'gt.cu.history.source']
    _order = 'name, code'
    _rec_names_search = ['name', 'code', 'short_name', 'degree_title']
    _inputs = ('name code department_id short_name degree_title level description duration duration_unit '
               'total_semesters required_credits medium mode admissions_enabled eligibility instructions '
               'coordinator_id administrative_notes')
    _editable = _inputs + ' active'

    company_id = fields.Many2one(string='Institution', ondelete='restrict')
    state = fields.Selection([('draft', 'Draft'), ('active', 'Active')], string='Status', readonly=True)
    short_name = fields.Char()
    degree_title = fields.Char()
    level = fields.Selection(LEVELS, string='Program Level')
    description = fields.Text('Program Overview')
    duration = fields.Integer('Program Duration', aggregator=False)
    duration_unit = fields.Selection([('years', 'Years'), ('months', 'Months')], default='years', required=True)
    duration_months = fields.Integer(compute='_structure')
    total_semesters = fields.Integer(aggregator=False)
    required_credits = fields.Float('Total Required Credits', digits=(12, 2), aggregator=False)
    average_credits = fields.Float('Reference Average Credits Per Semester', digits=(12, 2), compute='_structure',
                                   help='Informational only. Individual semester requirements may differ.')
    medium = fields.Char('Medium of Instruction')
    mode = fields.Selection(MODES, string='Mode of Study')
    admissions_enabled = fields.Boolean('Available for Admissions')
    admissions_ready = fields.Boolean(compute='_readiness', store=True)
    eligibility = fields.Text('General Eligibility')
    instructions = fields.Text('Admission Instructions')
    coordinator_id = fields.Many2one('res.users', 'Program Coordinator', check_company=True, ondelete='restrict')
    hod_id = fields.Many2one(related='department_id.hod_id', string='Department Head')
    administrative_notes = fields.Text(groups=REG)
    change_reason = fields.Char('Reason for Change', compute='_blank_reason', readonly=False, groups=REG)
    session_ids = fields.One2many('gt.cu.admission.session', 'program_id', groups=REG)
    session_count = fields.Integer(compute='_access_info')
    can_manage = fields.Boolean(compute='_access_info')
    can_view_department = fields.Boolean(compute='_access_info')

    def _blank_reason(self):
        self.change_reason = False

    @api.depends('name', 'code')
    def _compute_display_name(self):
        for row in self:
            row.display_name = f'[{row.code}] {row.name}' if row.code else row.name

    @api.depends('duration', 'duration_unit', 'total_semesters', 'required_credits')
    def _structure(self):
        for row in self:
            row.duration_months = row.duration * (12 if row.duration_unit == 'years' else 1)
            row.average_credits = row.required_credits / row.total_semesters if row.total_semesters else 0

    @api.depends('active', 'state', 'level', 'duration', 'total_semesters', 'required_credits',
                 'admissions_enabled', 'department_id.active', 'department_id.state', 'department_id.company_id',
                 'company_id.active')
    def _readiness(self):
        for row in self:
            dept = row.department_id
            row.admissions_ready = bool(row.active and row.state == 'active' and row.admissions_enabled
                and row.level and row.duration > 0 and row.total_semesters > 0 and row.required_credits > 0
                and dept.active and dept.state == 'active' and dept.company_id == row.company_id and row.company_id.active)

    @api.depends_context('uid', 'company')
    @api.depends('department_id', 'session_ids.active')
    def _access_info(self):
        manage = 'registrar' in self.env['gt.cu.assignment']._current().mapped('role')
        sessions = self.env['gt.cu.admission.session'].with_context(active_test=True)
        counts = dict(sessions._read_group([('program_id', 'in', self.ids)], ['program_id'], ['__count'])) if (
            self.ids and sessions.has_access('read')) else {}
        for row in self:
            row.can_manage = manage and row.company_id == self.env.company
            row.can_view_department = bool(row.department_id and row.department_id.has_access('read'))
            row.session_count = counts.get(row, 0)

    def action_department(self):
        self.ensure_one()
        self.check_access('read')
        self.department_id.check_access('read')
        return self.department_id._open()

    def action_sessions(self):
        self.ensure_one()
        self.check_access('read')
        self.env['gt.cu.admission.session'].check_access('read')
        return dict(type='ir.actions.act_window', name=self.env._("Admission Sessions"),
                    res_model='gt.cu.admission.session', views=[(False, 'list'), (False, 'form')],
                    domain=[('program_id', '=', self.id)],
                    context={'default_program_id': self.id, 'create': self.can_manage and self.admissions_ready})

    def _normalize(self, values):
        vals = dict(values)
        require(vals.get('company_id', self.env.company.id) == self.env.company.id,
                self.env._("Select the current institution."))
        for key in ('name', 'code'):
            if key in vals:
                vals[key] = str(vals[key] or '').strip()
                require(vals[key], self.env._("Enter a program name and code."))
        if 'duration_unit' in vals:
            require(vals['duration_unit'] in ('years', 'months'), self.env._("Choose years or months."))
        if 'code' in vals:
            code = vals['code'] = vals['code'].upper()
            require(re.fullmatch(r'[A-Z0-9][A-Z0-9._/-]*', code), self.env._("Enter a valid program code."))
            require(not self.with_context(active_test=False).search_count([
                ('company_id', '=', self.env.company.id), ('code', '=', code), ('id', 'not in', self.ids)]),
                self.env._("Program code must be unique within this institution. Check archived programs too."))
        for key in ('duration', 'total_semesters', 'required_credits'):
            if key not in vals:
                continue
            try:
                number = Decimal(str(vals[key]))
                valid = number.is_finite() and 0 <= number <= 2147483647 and number == number.quantize(
                    Decimal('0.01' if key == 'required_credits' else '1'))
            except InvalidOperation:
                valid = False
            require(valid, self.env._("Use nonnegative whole durations and semesters, and credits with up to two decimals."))
            vals[key] = float(number) if key == 'required_credits' else int(number)
        if 'level' in vals:
            require(not vals['level'] or vals['level'] in dict(LEVELS), self.env._("Select a valid program level."))
        if vals.get('department_id'):
            self.env['gt.cu.department'].browse(vals['department_id']).check_access('read')
        return vals

    def _check_structure(self):
        self.ensure_one()
        require(self.duration > 0, self.env._("Program duration must be greater than zero."))
        require(self.total_semesters > 0, self.env._("Please enter a valid number of semesters."))
        require(self.required_credits > 0, self.env._("Total required credits must be greater than zero."))
        require(self.level, self.env._("Select a program level."))
        require(not self.env['gt.cu.curriculum.line'].sudo().search_count([
            ('program_id', '=', self.id), ('semester', '>', self.total_semesters)], limit=1),
            self.env._("A curriculum semester exceeds the program's total semesters."))

    def _validate(self):
        super()._validate()
        for row in self.filtered('active'):
            if row.state == 'active':
                row._check_structure()
            if row.coordinator_id:
                user = row.coordinator_id.sudo()
                require(user.active and not user.share and row.company_id in user.company_ids,
                        self.env._("Select an internal coordinator from this institution."))

    def _archive_dependencies(self):
        for model, key, status, message in [
            ('admission.session', 'status', 'open', self.env._("Close open admission sessions first.")),
            ('intake', 'state', 'active', self.env._("Archive active intakes first.")),
            ('curriculum.line', 'state', 'active', self.env._("Review and archive active curriculum lines first.")),
        ]:
            require(not self.env['gt.cu.' + model].sudo().search_count([
                ('program_id', '=', self.id), (key, '=', status)], limit=1), message)
        require(not self.env['gt.cu.enrollment'].sudo().search_count([('program_id', '=', self.id)], limit=1),
                self.env._("Review existing enrollments before archiving this program."))

    def _before_edit(self, vals):
        if 'active' in vals:
            require(len(vals) == 1, self.env._("Archive or restore separately."))
            if not vals['active']:
                self._archive_dependencies()
        else:
            require(self.active, self.env._("Restore this program before editing."))

    def _event(self, action, before, reason=None):
        self._record_event(action, before, reason=reason, reference=f'{self.department_id.code} / {self.code}',
                           effective=utc_today(), role='Registrar')

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        prepared = [self._normalize(v) for v in vals_list]
        for vals in prepared:
            require(vals.get('name') and vals.get('code'), self.env._("Enter a program name and code."))
            require(vals.get('department_id'), self.env._("Select an active department."))
            vals.pop('change_reason', None)
        rows = super().create(prepared)
        for row in rows:
            row._authorize('registrar')
            require(row.active, self.env._("Create a draft before archiving."))
            row._event('created', {})
        return rows

    @atomic
    def write(self, values):
        self.check_access('write')
        if 'company_id' in values:
            raise AccessError(self.env._("Programs cannot be transferred between institutions."))
        values = dict(values)
        reason = values.pop('change_reason', False)
        for row in self.sorted('id'):
            row._authorize('registrar')
            row._lock()
            vals = row._normalize(values)
            before = row._snapshot()
            changed = {k for k in vals if k in before and before[k][0] != vals[k]}
            if row.state == 'active' and changed & REQUIREMENTS:
                reason = required_reason(row, reason)
                require(len(reason) >= 8 and any(c.isalpha() for c in reason),
                        self.env._("Explain the approved change in at least eight characters."))
                # A legacy active program can fill only its previously absent structure.
                initial = {key for key in ('level', 'duration', 'total_semesters', 'required_credits')
                           if not before[key][0]}
                if 'duration' in initial:
                    initial.add('duration_unit')
                if (changed & REQUIREMENTS) - initial:
                    require(not row.env['gt.cu.intake'].sudo().with_context(active_test=False).search_count([
                        ('program_id', '=', row.id), ('state', '=', 'active')], limit=1),
                        self.env._("Preserve established intake requirements until versioned snapshots are available."))
                if 'department_id' in changed:
                    require(not row.env['gt.cu.admission.session'].sudo().with_context(active_test=False).search_count(
                        [('program_id', '=', row.id)], limit=1), self.env._("Preserve the department of linked sessions."))
            if 'active' in vals and len(vals) == 1 and not changed:
                continue
            super(Program, row).write(vals)
            event = ('reactivated' if row.active else 'archived') if 'active' in changed else 'updated'
            row._event(event, before, reason)
        return True

    @atomic
    def action_activate(self):
        self._authorize('registrar')
        self.check_access('write')
        self._lock()
        require(self.active and self.state == 'draft', self.env._("Choose an unarchived draft program."))
        self._validate()
        self._check_structure()
        before = self._snapshot()
        self._put(state='active')
        self._event('program_activated', before)

    def _batch_requirements(self, effective_date, policy_version):
        """F08 must persist this payload once, under the batch activation transaction."""
        self._authorize('registrar')
        self._lock()
        require(self.active and self.state == 'active' and effective_date and policy_version,
                self.env._("Select an active program, effective date and approved policy version."))
        self._validate()
        return dict(program_id=self.id, company_id=self.company_id.id, department_id=self.department_id.id,
                    name=self.name, code=self.code, degree_title=self.degree_title, level=self.level,
                    duration_months=self.duration_months, total_semesters=self.total_semesters,
                    required_credits=self.required_credits, effective_date=fields.Date.to_date(effective_date),
                    policy_version=policy_version)
