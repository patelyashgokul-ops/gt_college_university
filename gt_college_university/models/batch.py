from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.exceptions import ValidationError

from .department import REG
from .foundation import link, require
from .history import atomic, required_reason
from .roles import utc_today


def related_list(source, model, title, **defaults):
    source.ensure_one()
    source.check_access('read')
    target = source.env['gt.cu.' + model]
    target.check_access('read')
    views = ['list', 'form', 'calendar' if model == 'semester' else 'kanban']
    return dict(type='ir.actions.act_window', name=title, res_model=target._name,
                views=[(False, view) for view in views],
                domain=[(key, '=', value) for key, value in defaults.items()],
                context={'default_' + k: v for k, v in defaults.items() if k.endswith('_id')})


class Period(models.AbstractModel):
    _name = 'gt.cu.period'
    _description = 'Batch and semester administration'
    _inherit = ['gt.cu.record', 'gt.cu.history.source']
    _rec_names_search = ['name', 'code']

    name = fields.Char(required=True)
    code = fields.Char(required=True)
    company_id = fields.Many2one('res.company', string='Institution', required=True,
                                 default=lambda s: s.env.company, ondelete='restrict')
    active = fields.Boolean(default=True)
    start_date = fields.Date()
    end_date = fields.Date()
    can_manage = fields.Boolean(compute='_manager')
    change_reason = fields.Char('Reason for Change', compute='_blank', readonly=False, groups=REG)

    @api.depends_context('uid', 'company')
    def _manager(self):
        self.can_manage = 'registrar' in self.env['gt.cu.assignment']._current().mapped('role')

    def _blank(self):
        self.change_reason = False

    def _guard(self):
        self._authorize('registrar')
        self.check_access('write')
        if self._name == 'gt.cu.semester':
            self.batch_id._lock()
        self._lock()

    def _prepare(self, values):
        vals = dict(values)
        require(vals.get('company_id', self.env.company.id) == self.env.company.id,
                self.env._("Select the current institution."))
        for key in ('program_id', 'year_id', 'session_id', 'batch_id'):
            if vals.get(key):
                obj = self.env[self._fields[key].comodel_name].browse(vals[key])
                obj.check_access('read')
                require(obj.company_id == self.env.company, self.env._("Select records from this institution."))
                obj._lock()
        return vals

    def _event(self, action, before, reason=False):
        batch = self if self._name == 'gt.cu.batch' else self.batch_id
        reference = ' / '.join(filter(None, [self.year_id.code, batch.program_code or batch.program_id.code,
                                              batch.code, self.code if self != batch else False]))
        self._record_event(action, before, reason=reason, role='Registrar', reference=reference,
                           version=batch.requirement_version, effective=utc_today())

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        result = self.browse()
        for values in vals_list:
            vals = self._prepare(values)
            vals.pop('change_reason', None)
            require(vals.get('active', True), self.env._("Create an unarchived draft first."))
            row = super().create([vals])
            row._authorize('registrar')
            row._event('created', {})
            result |= row
        return result

    @atomic
    def write(self, values):
        for row in self.sorted('id'):
            row._guard()
            vals = row._prepare(values)
            reason = vals.pop('change_reason', False)
            if not vals:
                continue
            event = 'updated'
            if 'active' in vals:
                require(len(vals) == 1 and row.status in ('draft', 'closed'),
                        self.env._("Only draft or closed records can be archived or restored separately."))
                if vals['active'] == row.active:
                    continue
                event = 'reactivated' if vals['active'] else 'archived'
            else:
                require(row.active, self.env._("Restore this record before editing."))
                if row.status == 'open' and vals.keys() & CALENDAR:
                    reason = required_reason(row, reason)
                    event = 'corrected'
            before = row._snapshot()
            super(Period, row).write(vals)
            row.invalidate_recordset(['change_reason'])
            row._event(event, before, reason)
        return True

    def _transition(self, expected):
        self._guard()
        require(self.active and self.status in expected,
                self.env._("Refresh this record and check its status before continuing."))

    def _change(self, action, status, reason=False, **values):
        before = self._snapshot()
        self._put(status=status, **values)
        self._event(action, before, reason)

    @atomic
    def action_complete(self):
        self._transition([self._running])
        self._check_completion()
        self._change('completed', 'completed')

    @atomic
    def action_close(self):
        self._transition(['completed'])
        self._check_completion()
        self._change('closed', 'closed')

    def _dialog(self, operation, title):
        self._authorize('registrar')
        key = 'batch_id' if self._name == 'gt.cu.batch' else 'semester_id'
        return dict(type='ir.actions.act_window', name=title, res_model='gt.cu.period.wizard',
                    target='new', views=[(False, 'form')],
                    context={'default_operation': operation, 'default_' + key: self.id})

    def action_reopen(self):
        return self._dialog('reopen', self.env._("Confirm Reopening"))

    @atomic
    def _reopen(self, reason):
        self._transition(['completed', 'closed'])
        self._check_start()
        self._change('reopened', self._running, required_reason(self, reason))


class Batch(models.Model):
    _name = 'gt.cu.batch'
    _inherit = 'gt.cu.period'
    _description = 'Academic Batch'
    _running = 'active'
    _order = 'start_date desc, code'
    _inputs = 'name code program_id year_id session_id start_date end_date coordinator_id description administrative_notes'
    _editable = _inputs + ' active'

    status = fields.Selection([('draft', 'Draft'), ('active', 'Active'), ('completed', 'Completed'),
                               ('closed', 'Closed')], default='draft', required=True, readonly=True)
    program_id = link('program', index=True)
    department_id = link('department', compute='_department', store=True)
    year_id = link('academic.year', string='Admission Academic Year', index=True)
    session_id = link('admission.session', string='Admission Session', required=False)
    start_date = fields.Date(required=True)
    end_date = fields.Date('Expected Completion Date', required=True)
    coordinator_id = fields.Many2one('res.users', string='Batch Coordinator', check_company=True, ondelete='restrict')
    description = fields.Text()
    administrative_notes = fields.Text(groups=REG)
    program_name = fields.Char(readonly=True)
    program_code = fields.Char(readonly=True)
    degree_title = fields.Char(readonly=True)
    level = fields.Char(readonly=True)
    approved_months = fields.Integer(readonly=True)
    approved_semesters = fields.Integer(readonly=True)
    approved_credits = fields.Float(readonly=True, digits=(12, 2))
    duration_months = fields.Integer(compute='_structure')
    total_semesters = fields.Integer(compute='_structure')
    required_credits = fields.Float(compute='_structure', digits=(12, 2))
    requirement_version = fields.Char(readonly=True)
    activated_on = fields.Date(readonly=True)
    activated_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    revisions = fields.Json(readonly=True, groups=REG)
    semester_ids = fields.One2many('gt.cu.semester', 'batch_id')
    semester_count = fields.Integer(compute='_counts')
    planned_count = fields.Integer(compute='_counts')
    open_count = fields.Integer(compute='_counts')
    closed_count = fields.Integer(compute='_counts')
    configuration = fields.Selection([('missing', 'Incomplete'), ('planned', 'Dates Pending'),
                                      ('ready', 'Configured')], compute='_counts')
    _unique_code = models.Constraint('UNIQUE(company_id,code)', 'Batch code already exists in this institution.')

    @api.depends('program_id.department_id', 'status')
    def _department(self):
        for row in self:
            if row.status == 'draft' or not row.department_id:
                row.department_id = row.program_id.department_id

    @api.depends('status', 'program_id.duration_months', 'program_id.total_semesters', 'program_id.required_credits',
                 'approved_months', 'approved_semesters', 'approved_credits')
    def _structure(self):
        for row in self:
            p = row.program_id
            draft = row.status == 'draft'
            row.duration_months = p.duration_months if draft else row.approved_months
            row.total_semesters = p.total_semesters if draft else row.approved_semesters
            row.required_credits = p.required_credits if draft else row.approved_credits

    @api.depends_context('uid', 'company')
    @api.depends('semester_ids.status', 'semester_ids.active', 'semester_ids.year_id',
                 'semester_ids.start_date', 'semester_ids.end_date', 'total_semesters')
    def _counts(self):
        for row in self:
            terms = row.with_context(active_test=True).semester_ids
            row.semester_count = len(terms)
            row.planned_count = len(terms.filtered(lambda t: t.status == 'draft'))
            row.open_count = len(terms.filtered(lambda t: t.status == 'open'))
            row.closed_count = len(terms.filtered(lambda t: t.status == 'closed'))
            row.configuration = ('missing' if len(terms) != row.total_semesters else
                                 'planned' if any(not (t.year_id and t.start_date and t.end_date) for t in terms)
                                 else 'ready')

    def _suggest(self, program, start, end=None):
        try:
            end = end or start + relativedelta(months=program.duration_months) - timedelta(days=1)
        except (OverflowError, ValueError):
            raise ValidationError(self.env._("Choose a duration within the supported date range."))
        span = str(start.year)
        if end.year != start.year:
            span += '–' + (end.strftime('%y') if start.year // 100 == end.year // 100 else str(end.year))
        short = program.duration_months < 12
        return dict(start_date=start, end_date=end,
                    name=program.code + ' ' + (start.strftime('%B %Y') if short else span),
                    code=program.code + '-' + (start.strftime('%Y-%m') if short else span.replace('–', '-')))

    @api.onchange('year_id')
    def _year_start(self):
        if self.year_id:
            self.start_date = self.year_id.start_date

    @api.onchange('program_id', 'start_date')
    def _suggest_identity(self):
        if self.program_id and self.start_date and self.status == 'draft':
            self.update(self._suggest(self.program_id, self.start_date))

    def _prepare(self, values):
        vals = super()._prepare(values)
        if not self:
            require(vals.get('program_id') and vals.get('year_id'),
                    self.env._("Select a program and admission academic year."))
            program = self.env['gt.cu.program'].browse(vals['program_id'])
            start = fields.Date.to_date(vals.get('start_date')) or self.env['gt.cu.academic.year'].browse(vals['year_id']).start_date
            vals = self._suggest(program, start, fields.Date.to_date(vals.get('end_date'))) | vals
        for key in ('name', 'code'):
            if key in vals:
                vals[key] = (vals[key] or '').strip()
                require(vals[key], self.env._("Enter a batch name and code."))
        if 'code' in vals:
            vals['code'] = vals['code'].upper()
            require(not self.with_context(active_test=False).search_count([
                ('company_id', '=', self.env.company.id), ('code', '=', vals['code']), ('id', 'not in', self.ids)]),
                self.env._("Batch code already exists in this institution."))
        return vals

    def _before_edit(self, vals):
        require(self.status == 'draft' or vals.keys() <= {'active', 'description', 'administrative_notes', 'coordinator_id'}
                and (self.status == 'active' or 'active' in vals),
                self.env._("An activated batch must preserve its approved academic requirements."))

    def _validate(self):
        super()._validate()
        for row in self:
            require(row.start_date <= row.end_date, self.env._("Batch completion date cannot be earlier than the start date."))
            require(row.year_id.start_date <= row.start_date <= row.year_id.end_date,
                    self.env._("The batch must start in its admission year."))
            if row.session_id:
                require(row.session_id.program_id == row.program_id and row.session_id.year_id == row.year_id,
                        self.env._("Admission session must match the program and intake year."))
            if row.active and row.status == 'draft':
                row._check_start()
                require(row.year_id.active and (not row.session_id or row.session_id.active),
                        self.env._("Select an unarchived admission year and session."))
            if row.coordinator_id:
                user = row.coordinator_id.sudo()
                require(user.active and not user.share and row.company_id in user.company_ids,
                        self.env._("Choose an internal coordinator at this institution."))

    def _check_start(self):
        p = self.program_id
        p._lock()
        require(p.active and p.state == 'active' and p.department_id.active and p.department_id.state == 'active'
                and self.company_id.active, self.env._("Please select an active academic program and department."))
        p._check_structure()

    @atomic
    def action_activate(self):
        self._transition(['draft'])
        self.year_id._lock()
        self.session_id._lock()
        self._validate()
        self._approve()

    def action_correct(self):
        return self._dialog('correct', self.env._("Review Revised Program Requirements"))

    @atomic
    def _correct(self, reason):
        self._transition(['active'])
        require(all(t.status == 'draft' for t in self.with_context(active_test=False).semester_ids),
                self.env._("Requirements cannot be replaced after teaching has opened."))
        self._check_start()
        self._approve(required_reason(self, reason))

    def _approve(self, reason=False):
        versions = list(self.revisions or [])
        version = f'B{self.id}-V{len(versions) + 1}'
        today = utc_today()
        # Until F15 the version identifies this approval only, not an institutional policy.
        data = self.program_id._batch_requirements(today, version)
        require(data['department_id'] == self.department_id.id, self.env._("Review the approved department."))
        require(all(t.number <= data['total_semesters'] for t in self.with_context(active_test=False).semester_ids),
                self.env._("The revision would invalidate existing semesters."))
        snapshot = dict(data, effective_date=str(today), registrar_id=self.env.uid, reason=reason)
        if versions:
            keys = data.keys() - {'policy_version', 'effective_date'}
            require(any(snapshot[k] != versions[-1][k] for k in keys), self.env._("The requirements are unchanged."))
        values = dict(program_name=data['name'], program_code=data['code'], degree_title=data['degree_title'],
                      level=data['level'], approved_months=data['duration_months'],
                      approved_semesters=data['total_semesters'], approved_credits=data['required_credits'],
                      requirement_version=version, revisions=versions + [snapshot])
        if not versions:
            values.update(activated_on=today, activated_by=self.env.uid)
        self._change('corrected' if versions else 'batch_activated', 'active', reason, **values)

    def _check_completion(self):
        terms = self.with_context(active_test=False).semester_ids
        require(len(terms) == self.total_semesters and all(t.status in ('completed', 'closed') for t in terms),
                self.env._("Complete every approved semester before finishing the batch."))

    def action_generate(self):
        return self._dialog('generate', self.env._("Generate Semesters"))

    def _missing(self):
        existing = set(self.with_context(active_test=False).semester_ids.mapped('number'))
        return [i for i in range(1, self.total_semesters + 1) if i not in existing]

    @atomic
    def _generate(self):
        self._transition(['active'])
        missing = self._missing()
        if missing:
            before = self._snapshot()
            self.env['gt.cu.semester'].create([dict(batch_id=self.id, number=n) for n in missing])
            self._event('generated', before)
        return self.action_semesters()

    def action_semesters(self):
        return related_list(self, 'semester', self.env._("Semesters"), batch_id=self.id)

    def action_open_semesters(self):
        return related_list(self, 'semester', self.env._("Open Semesters"), batch_id=self.id, status='open')

    def action_program(self):
        self.ensure_one()
        self.check_access('read')
        self.program_id.check_access('read')
        return self.program_id._open()
