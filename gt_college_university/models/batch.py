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
            vals = self.browse()._prepare(values)
            vals.pop('change_reason', None)
            require(vals.get('active', True), self.env._("Create an unarchived draft first."))
            row = super().create([vals])
            row._authorize('registrar')
            row._event('created', {})
            result |= row
        return result

    @atomic
    def write(self, values):
        self.check_access('write')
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
        if self._name == 'gt.cu.batch':
            require(all(t.status == 'closed' for t in self.with_context(active_test=False).semester_ids),
                    self.env._("Close all semesters before closing the batch."))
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
    department_id = link('department', compute='_department', store=True, precompute=True)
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
    approved_department_id = link('department', required=False, readonly=True)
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

    @api.depends('program_id.department_id', 'approved_department_id')
    def _department(self):
        for row in self:
            row.department_id = row.approved_department_id or row.program_id.department_id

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
            terms = (row.with_context(active_test=True).semester_ids if self.env['gt.cu.semester'].has_access('read')
                     else self.env['gt.cu.semester'])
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
            require(all(vals.get(k, True) for k in ('start_date', 'end_date')),
                    self.env._('Enter both batch dates.'))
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
        if vals.keys() & {'year_id', 'program_id', 'start_date', 'end_date'}:
            require(all(vals.get(k, True) for k in ('year_id', 'program_id', 'start_date', 'end_date')),
                    self.env._("Select a program, intake year and batch dates."))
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
        require(self.department_id.active and self.department_id.state == 'active',
                self.env._("Restore the batch department first."))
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
        values = dict(approved_department_id=data['department_id'], program_name=data['name'], program_code=data['code'], degree_title=data['degree_title'],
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


CALENDAR = {'year_id', 'start_date', 'end_date', 'teaching_start', 'teaching_end', 'opens_at', 'closes_at'}
WINDOW = [('unconfigured', 'Not Configured'), ('upcoming', 'Upcoming'), ('open', 'Open for Registration'),
          ('expired', 'Deadline Passed'), ('closed', 'Closed')]


class Semester(models.Model):
    _name = 'gt.cu.semester'
    _inherit = 'gt.cu.period'
    _description = 'Academic Semester'
    _order = 'batch_id, number'
    _running = 'open'
    _editable = 'year_id start_date end_date teaching_start teaching_end opens_at closes_at instructions notes active'
    _inputs = 'batch_id number name code ' + _editable

    batch_id = link('batch', index=True)
    number = fields.Integer('Semester Number', required=True, aggregator=False)
    department_id = fields.Many2one(related='batch_id.department_id', store=True)
    program_id = fields.Many2one(related='batch_id.program_id', store=True)
    requirement_version = fields.Char(related='batch_id.requirement_version')
    year_id = link('academic.year', required=False, string='Academic Year', index=True)
    status = fields.Selection([('draft', 'Draft'), ('open', 'Open'), ('completed', 'Completed'),
                               ('closed', 'Closed')], default='draft', required=True, readonly=True)
    teaching_start = fields.Date()
    teaching_end = fields.Date()
    duration = fields.Integer('Duration in Days', compute='_duration')
    opens_at = fields.Datetime('Registration Opening')
    closes_at = fields.Datetime('Registration Closing')
    availability = fields.Selection(WINDOW, string='Registration Availability', compute='_availability',
                                    search='_search_availability')
    instructions = fields.Text('Registration Instructions')
    notes = fields.Text('Academic Notes')
    _unique_number = models.Constraint('UNIQUE(batch_id,number)', 'Semester number already exists for this batch.')
    _positive = models.Constraint('CHECK(number > 0)', 'Semester number must be greater than zero.')

    @api.depends('name', 'batch_id.name', 'status')
    def _compute_display_name(self):
        for row in self:
            label = dict(row._fields['status']._description_selection(row.env)).get(row.status)
            row.display_name = f'{row.batch_id.name} · {row.name} · {label}'

    @api.depends('start_date', 'end_date')
    def _duration(self):
        for row in self:
            row.duration = (row.end_date - row.start_date).days + 1 if row.start_date and row.end_date else 0

    @api.onchange('number', 'batch_id')
    def _identity(self):
        if self.batch_id and self.number > 0:
            self.name = self.env._("Semester %s", self.number)
            self.code = f'{self.batch_id.code}-S{self.number:02d}'

    def _prepare(self, values):
        vals = super()._prepare(values)
        if not self:
            require(vals.get('batch_id'), self.env._("Select a batch."))
            batch = self.env['gt.cu.batch'].browse(vals['batch_id'])
            raw = vals.get('number')
            require(len(str(raw)) <= 10 and str(raw).isascii() and str(raw).isdigit() and int(raw) > 0,
                    self.env._("Semester number must be greater than zero and a whole number."))
            n = int(raw)
            require(n <= batch.total_semesters,
                    self.env._("This batch supports a maximum of %s semesters.", batch.total_semesters))
            require(not self.with_context(active_test=False).search_count([('batch_id', '=', batch.id), ('number', '=', n)]),
                    self.env._("Semester %s already exists for this batch.", n))
            vals.update(number=n, name=self.env._("Semester %s", n), code=f'{batch.code}-S{n:02d}')
        return vals

    def _before_edit(self, vals):
        require('active' in vals or self.status in ('draft', 'open'),
                self.env._("Reopen this semester before editing."))

    def _validate(self):
        super()._validate()
        for row in self:
            b = row.batch_id
            require(b.active and (b.status == 'active' or row.status == 'closed'),
                    self.env._("Choose an active batch."))
            start, end = row.start_date, row.end_date
            require(not (start and end) or start <= end, self.env._("Semester start cannot follow its end."))
            require(not (row.teaching_start and row.teaching_end) or row.teaching_start <= row.teaching_end,
                    self.env._("Teaching start cannot follow teaching end."))
            require(not (row.opens_at and row.closes_at) or row.opens_at <= row.closes_at,
                    self.env._("Registration opening cannot follow closing."))
            for day in (row.teaching_start, row.teaching_end):
                if day:
                    require(start and end and start <= day <= end, self.env._("Teaching must fall within the semester."))
            for day in (start, end):
                if day:
                    require(b.start_date <= day <= b.end_date, self.env._("Choose dates within the batch period."))
                    require(not row.year_id or row.year_id.start_date <= day <= row.year_id.end_date,
                            self.env._("Semester dates must fall within the selected academic year."))
            for other in b.with_context(active_test=False).semester_ids - row:
                earlier, later = (other, row) if other.number < row.number else (row, other)
                left = earlier.end_date or earlier.start_date
                right = later.start_date or later.end_date
                require(not left or not right or left < right,
                        self.env._("Dates overlap or conflict with the sequence of %s.", other.name))
            if row.status == 'open':
                row._check_start()

    def _check_start(self):
        self.year_id._lock()
        require(self.batch_id.active and self.batch_id.status == 'active' and self.company_id.active,
                self.env._("Activate or reopen the batch first."))
        require(self.year_id and self.year_id.active and self.year_id.status == 'open' and self.start_date and self.end_date,
                self.env._("Select an open academic year and enter both semester dates."))

    @atomic
    def action_open(self):
        self._transition(['draft'])
        self._validate()
        self._check_start()
        self._change('opened', 'open')

    def _check_completion(self):
        require(self.batch_id.active and self.batch_id.status in ('active', 'completed'),
                self.env._("Reopen the batch before continuing."))

    def action_batch(self):
        self.ensure_one()
        self.check_access('read')
        self.batch_id.check_access('read')
        return self.batch_id._open()

    def action_year(self):
        self.ensure_one()
        self.check_access('read')
        self.year_id.ensure_one()
        self.year_id.check_access('read')
        return self.year_id._open()

    def _decision(self, now):
        year = self.year_id.sudo()
        if not (self.company_id == self.env.company and self.company_id.active and self.active
                and self.batch_id.active and self.batch_id.status == 'active' and self.status == 'open'
                and year.active and year.status == 'open'):
            return 'closed'
        if not self.opens_at or not self.closes_at:
            return 'unconfigured'
        return 'upcoming' if now < self.opens_at else 'expired' if now > self.closes_at else 'open'

    def registration_availability(self):
        self.ensure_one()
        self.check_access('read')
        return self._decision(fields.Datetime.now())

    @api.depends_context('company')
    @api.depends('active', 'status', 'company_id.active', 'batch_id.active', 'batch_id.status',
                 'year_id.status', 'year_id.active', 'opens_at', 'closes_at')
    def _availability(self):
        now = fields.Datetime.now()
        for row in self:
            row.availability = row._decision(now)

    def _search_availability(self, operator, value):
        if operator not in ('in', 'not in'):
            return NotImplemented
        now = fields.Datetime.now()
        ready = Domain([('company_id', '=', self.env.company.id), ('active', '=', True),
                        ('company_id.active', '=', True), ('batch_id.active', '=', True),
                        ('batch_id.status', '=', 'active'), ('status', '=', 'open'),
                        ('year_id.active', '=', True), ('year_id.status', '=', 'open')])
        configured = Domain('opens_at', '!=', False) & Domain('closes_at', '!=', False)
        choices = {'closed': ~ready, 'unconfigured': ready & ~configured,
                   'upcoming': ready & configured & Domain('opens_at', '>', now),
                   'expired': ready & configured & Domain('closes_at', '<', now),
                   'open': ready & Domain('opens_at', '<=', now) & Domain('closes_at', '>=', now)}
        domain = Domain.OR(choices[v] for v in value if v in choices)
        return domain if operator == 'in' else ~domain


class PeriodWizard(models.TransientModel):
    _name = 'gt.cu.period.wizard'
    _description = 'Review Academic Period'

    operation = fields.Selection([('generate', 'Generate'), ('correct', 'Correct'), ('reopen', 'Reopen')],
                                 required=True, readonly=True)
    batch_id = fields.Many2one('gt.cu.batch', readonly=True)
    semester_id = fields.Many2one('gt.cu.semester', readonly=True)
    program_id = fields.Many2one(related='batch_id.program_id', compute_sudo=False)
    status = fields.Selection(related='batch_id.status', compute_sudo=False)
    total = fields.Integer(related='batch_id.total_semesters', compute_sudo=False)
    existing = fields.Integer(compute='_preview')
    missing = fields.Integer(compute='_preview')
    preview = fields.Text(compute='_preview')
    reason = fields.Text()

    @api.depends('batch_id', 'operation')
    def _preview(self):
        for row in self:
            b = row.batch_id
            missing = b._missing() if b else []
            row.missing = len(missing)
            row.existing = b.total_semesters - len(missing)
            if row.operation == 'correct':
                p = b.program_id
                row.preview = self.env._("Adopt %s · %s months · %s semesters · %s credits",
                                         p.display_name, p.duration_months, p.total_semesters, p.required_credits)
            else:
                row.preview = '\n'.join(self.env._("Semester %s", n) + f' · {b.code}-S{n:02d}' for n in missing
                                        ) or self.env._("No missing semesters.")

    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        require(bool(self.batch_id) != bool(self.semester_id), self.env._("Select one record."))
        if self.operation in ('generate', 'correct'):
            require(self.batch_id, self.env._("Choose a batch."))
        if self.operation == 'generate':
            return self.batch_id._generate()
        if self.operation == 'correct':
            self.batch_id._correct(self.reason)
        else:
            (self.batch_id or self.semester_id)._reopen(self.reason)
        return {'type': 'ir.actions.act_window_close'}


class Program(models.Model):
    _inherit = 'gt.cu.program'

    batch_ids = fields.One2many('gt.cu.batch', 'program_id')
    batch_count = fields.Integer(compute='_batch_count')

    @api.depends_context('company', 'uid')
    @api.depends('batch_ids.active')
    def _batch_count(self):
        for row in self:
            row.batch_count = len(row.with_context(active_test=True).batch_ids) if row.env['gt.cu.batch'].has_access('read') else 0

    def action_batches(self):
        action = related_list(self, 'batch', self.env._("Batches"), program_id=self.id)
        action['context'].update(default_company_id=self.company_id.id,
                                 create=self.can_manage and self.active and self.state == 'active')
        return action

    def _archive_dependencies(self):
        require(not self.sudo().with_context(active_test=False).batch_ids.filtered(lambda b: b.status in ('active', 'completed')),
                self.env._("This program has active or completed batches. Close them first."))
        super()._archive_dependencies()


class AcademicYear(models.Model):
    _inherit = 'gt.cu.academic.year'

    batch_ids = fields.One2many('gt.cu.batch', 'year_id')
    semester_ids = fields.One2many('gt.cu.semester', 'year_id')
    batch_count = fields.Integer(compute='_period_counts', groups=REG)
    semester_count = fields.Integer(compute='_period_counts', groups=REG)

    @api.depends_context('company', 'uid')
    @api.depends('batch_ids.active', 'semester_ids.active')
    def _period_counts(self):
        for row in self.with_context(active_test=True):
            row.batch_count = len(row.batch_ids)
            row.semester_count = len(row.semester_ids)

    def action_batches(self):
        return related_list(self, 'batch', self.env._("Admission Batches"), year_id=self.id)

    def action_semesters(self):
        return related_list(self, 'semester', self.env._("Semesters"), year_id=self.id)

    def _before_edit(self, vals):
        if vals.keys() & {'start_date', 'end_date'}:
            year = self.with_context(active_test=False)
            require(not year.batch_ids and not year.semester_ids, self.env._("Review linked batches and semesters first."))
        super()._before_edit(vals)

    def _check_dependencies(self):
        super()._check_dependencies()
        opened = self.semester_ids.filtered(lambda t: t.status == 'open')
        require(not opened, self.env._("Complete open semesters first. %s", ', '.join(opened.mapped('code'))))


class Session(models.Model):
    _inherit = 'gt.cu.admission.session'

    def _before_edit(self, vals):
        if 'program_id' in vals and vals['program_id'] != self.program_id.id:
            require(not self.env['gt.cu.batch'].with_context(active_test=False).search_count(
                [('session_id', '=', self.id)]), self.env._("Review linked batches before changing the program."))
        super()._before_edit(vals)


class Department(models.Model):
    _inherit = 'gt.cu.department'

    batch_ids = fields.One2many('gt.cu.batch', 'department_id')
    batch_count = fields.Integer(compute='_batch_count')

    @api.depends_context('company', 'uid')
    @api.depends('batch_ids.active')
    def _batch_count(self):
        for row in self:
            row.batch_count = len(row.with_context(active_test=True).batch_ids) if row.env['gt.cu.batch'].has_access('read') else 0

    def action_batches(self):
        action = related_list(self, 'batch', self.env._("Batches"), department_id=self.id)
        action['context'] = {'create': False}
        return action

    def _archive_dependencies(self):
        require(not self.env['gt.cu.batch'].sudo().search_count([
            ('department_id', '=', self.id), ('status', 'in', ['active', 'completed'])]),
            self.env._("Close dependent batches first."))
        super()._archive_dependencies()

