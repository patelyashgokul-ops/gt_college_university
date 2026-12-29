from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain

from .admissions import Intake as LegacyIntake
from .foundation import link, require
from .history import atomic, required_reason

STATUS = [('draft', 'Draft'), ('open', 'Open'), ('closed', 'Closed')]
AVAILABILITY = [
    ('unconfigured', 'Not Configured'), ('upcoming', 'Upcoming'),
    ('accepting', 'Accepting Applications'), ('expired', 'Deadline Passed'),
    ('closed', 'Closed'), ('year_closed', 'Academic Year Closed'),
]


class Schedule(models.AbstractModel):
    _name = 'gt.cu.schedule'
    _inherit = ['gt.cu.record', 'gt.cu.history.source']
    _description = 'Academic schedule'
    _inputs = 'name code description'
    _rec_names_search = ['name', 'code']

    name = fields.Char(required=True)
    code = fields.Char(required=True)
    description = fields.Text()
    active = fields.Boolean(default=True)
    status = fields.Selection(STATUS, default='draft', required=True, readonly=True, index=True)
    company_id = fields.Many2one('res.company', string='Institution', required=True,
                                 default=lambda self: self.env.company, ondelete='restrict')

    @api.depends('name', 'code')
    def _compute_display_name(self):
        for row in self:
            row.display_name = f'[{row.code}] {row.name}' if row.code else row.name

    def _normalize(self, values):
        vals = dict(values)
        require(vals.get('company_id', self.env.company.id) == self.env.company.id,
                self.env._("Select the active institution."))
        for key in ('year_id', 'program_id'):
            if key in self._fields and vals.get(key):
                self.env[self._fields[key].comodel_name].browse(vals[key]).check_access('read')
        for key in ('name', 'code'):
            if key in vals:
                value = (vals[key] or '').strip()
                require(value, self.env._("Enter a name and code."))
                vals[key] = value.upper() if key == 'code' else value
        return vals

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        rows = super().create([self._normalize(v) for v in vals_list])
        for row in rows:
            row._authorize('registrar')
            row._event('created', {})
        return rows

    def _reference(self):
        return self.code

    def _event(self, action, before, reason=None):
        self._record_event(action, before, reason=reason, reference=self._reference(), role='Registrar')

    def _guard(self):
        self.ensure_one()
        self._authorize('registrar')
        self.check_access('write')
        self._lock()

    @atomic
    def write(self, values):
        self.check_access('write')
        if not values:
            return True
        vals = self._normalize(values)
        for row in self.sorted('id'):
            row._guard()
            event = 'updated'
            if 'active' in vals:
                require(len(vals) == 1 and row.status != 'open',
                        self.env._("Close open records before archiving separately."))
                if row.active == vals['active']:
                    continue
                event = 'reactivated' if vals['active'] else 'archived'
            else:
                repair = (row._name == 'gt.cu.admission.session' and set(vals) == {'program_id'}
                          and vals['program_id'] and not row.program_id)
                require(row.active and (row.status == 'draft' or repair), self.env._("Only active drafts can be edited."))
            before = row._snapshot()
            super(Schedule, row).write(vals)
            row._event(event, before)
        return True

    def _change(self, action, reason=None, **values):
        before = self._snapshot()
        self._put(**values)
        self._event(action, before, reason)

    def _transition(self, expected):
        self._guard()
        require(self.active and self.status == expected,
                self.env._("This action is no longer valid. Refresh the record and check its status."))

    @atomic
    def action_open(self):
        self._transition('draft')
        self._start('opened')

    @atomic
    def _reopen(self, reason):
        self._transition('closed')
        self._start('reopened', required_reason(self, reason))

    def _dialog(self, operation, title):
        self._authorize('registrar')
        key = 'year_id' if self._name == 'gt.cu.academic.year' else 'session_id'
        return dict(type='ir.actions.act_window', name=title, res_model='gt.cu.schedule.wizard',
                    views=[(False, 'form')], target='new',
                    context={'default_operation': operation, 'default_' + key: self.id})

    def action_reopen(self):
        return self._dialog('reopen', self.env._("Reopen %s", self.display_name))

    def action_close(self):
        return self._dialog('close', self.env._("Close %s", self.display_name))


class AcademicYear(models.Model):
    _name = 'gt.cu.academic.year'
    _inherit = 'gt.cu.schedule'
    _description = 'Academic Year'
    _order = 'start_date desc, id desc'
    _inputs = Schedule._inputs + ' start_date end_date'
    _editable = _inputs + ' active'

    start_date = fields.Date(required=True)
    end_date = fields.Date(required=True)
    duration = fields.Integer('Duration in Days', compute='_duration')
    is_current = fields.Boolean('Current Year', readonly=True)
    session_ids = fields.One2many('gt.cu.admission.session', 'year_id', string='Admission Sessions')
    session_count = fields.Integer(compute='_counts')
    open_count = fields.Integer(compute='_counts')
    closed_count = fields.Integer(compute='_counts')
    _code = models.Constraint('UNIQUE(company_id, code)', 'Academic year code must be unique within this institution.')
    _period = models.Constraint('UNIQUE(company_id, start_date, end_date)', 'This academic period already exists.')
    _current = models.UniqueIndex('(company_id) WHERE is_current', 'Only one current year per institution.')
    _valid_current = models.Constraint("CHECK(NOT is_current OR (active AND status='open'))",
                                       'Only an open academic year can be selected as the current year.')

    @api.depends('start_date', 'end_date')
    def _duration(self):
        for year in self:
            year.duration = (year.end_date - year.start_date).days + 1 if year.end_date and year.start_date else 0

    @api.depends_context('company', 'uid')
    @api.depends('session_ids.status', 'session_ids.active')
    def _counts(self):
        for year in self:
            sessions = year.with_context(active_test=False).session_ids
            year.session_count = len(sessions)
            year.open_count = len(sessions.filtered(lambda s: s.active and s.status == 'open'))
            year.closed_count = len(sessions.filtered(lambda s: s.status == 'closed'))

    def _validate(self):
        super()._validate()
        for year in self:
            require(year.start_date <= year.end_date, self.env._("End date cannot be earlier than the start date."))

    def _before_edit(self, vals):
        if {'start_date', 'end_date'} & vals.keys() and self.with_context(active_test=False).session_ids:
            raise ValidationError(self.env._("Review dependent sessions before changing the academic period."))

    @api.model
    def current_year(self, required=False):
        year = self.search([('company_id', '=', self.env.company.id), ('is_current', '=', True)], limit=1)
        if required and not year:
            raise ValidationError(self.env._("No current academic year has been configured for this institution."))
        return year

    @atomic
    def action_current(self):
        self._transition('open')
        if self.is_current:
            return
        previous = self.current_year()
        if previous:
            previous._guard()
            previous._change('current', is_current=False)
            previous.flush_recordset(['is_current'])
        self._change('current', is_current=True)

    def _start(self, action, reason=None):
        self._change(action, reason, status='open')

    def _check_dependencies(self):
        if self.open_count:
            raise ValidationError(self.env._(
                "Please close all open admission sessions (%s) before closing this academic year.",
                self.open_count))

    @atomic
    def _close(self, reason=None):
        self._transition('open')
        self._check_dependencies()
        self._change('closed', reason, status='closed', is_current=False)

    def action_sessions(self):
        self.ensure_one()
        self.check_access('read')
        return dict(type='ir.actions.act_window', name=self.env._("Admission Sessions"),
                    res_model='gt.cu.admission.session', views=[(False, 'list'), (False, 'form'), (False, 'calendar')],
                    domain=[('year_id', '=', self.id)], context={'default_year_id': self.id, 'active_test': False})

    def action_open_sessions(self):
        action = self.action_sessions()
        action['domain'] += [('status', '=', 'open'), ('active', '=', True)]
        return action


class AdmissionSession(models.Model):
    _name = 'gt.cu.admission.session'
    _inherit = 'gt.cu.schedule'
    _description = 'Admission Session'
    _order = 'opens_at desc, id desc'
    _inputs = Schedule._inputs + ' year_id program_id admission_type opens_at closes_at instructions'
    _editable = _inputs.replace(' year_id', '') + ' active'

    year_id = link('academic.year', string='Academic Year', index=True,
                   default=lambda self: self.env['gt.cu.academic.year'].current_year())
    year_status = fields.Selection(related='year_id.status', string='Academic Year Status', compute_sudo=False)
    program_id = link('program', index=True, required=False)
    department_id = fields.Many2one(related='program_id.department_id', string='Department')

    def _check_program(self):
        program = self.program_id
        require(program, self.env._("Please select an academic program before accepting new applications."))
        program.check_access('read')
        program._lock()
        require(program.company_id == self.company_id and program.admissions_ready,
                self.env._("Select an active program available for admissions in this institution."))
    admission_type = fields.Selection([
        ('regular', 'Regular Admission'), ('additional', 'Additional Intake'),
        ('late', 'Late Admission'), ('special', 'Special Admission')], default='regular', required=True)
    opens_at = fields.Datetime('Application Opening')
    closes_at = fields.Datetime('Application Closing')
    instructions = fields.Text('Instructions for Applicants')
    opened_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    opened_on = fields.Datetime(readonly=True)
    closed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    closed_on = fields.Datetime(readonly=True)
    closing_reason = fields.Text(readonly=True)
    availability = fields.Selection(AVAILABILITY, string='Application Availability',
                                    compute='_availability', search='_search_availability')
    remaining = fields.Char('Remaining Application Period', compute='_availability')
    _code = models.Constraint('UNIQUE(company_id, year_id, code)',
                              'Admission session code already exists for this academic year.')

    def _reference(self):
        return f'{self.year_id.code} / {self.code}' + (
            f' / {self.department_id.code} / {self.program_id.code}' if self.program_id else '')

    def _validate(self):
        super()._validate()
        for row in self:
            row.year_id.check_access('read')
            if row.status == 'draft' and row.active:
                row.year_id._lock()
                require(row.year_id.active and row.year_id.status != 'closed',
                        self.env._("Select an active draft or open academic year."))
            if row.program_id and row.active:
                row._check_program()
            require(not row.opens_at or not row.closes_at or row.closes_at > row.opens_at,
                    self.env._("Application closing time must be later than opening time."))

    def _before_edit(self, vals):
        if 'program_id' in vals and vals['program_id'] != self.program_id.id and self.env['gt.cu.intake'].with_context(active_test=False).search_count(
                [('session_id', '=', self.id)], limit=1):
            raise ValidationError(self.env._("This session already has a linked intake."))

    def _guard(self):
        self._authorize('registrar')
        self.check_access('write')
        # Serialize session transitions with year closure, always parent first.
        self.year_id._lock()
        self._lock()

    def _start(self, action, reason=None):
        require(self.year_id.active and self.year_id.status == 'open', self.env._("Open the academic year first."))
        self._check_program()
        require(self.opens_at and self.closes_at
                and self.company_id.active, self.env._("Activate the program and configure both application timestamps."))
        self._change(action, reason, status='open', opened_by=self.env.uid, opened_on=fields.Datetime.now())

    @atomic
    def _close(self, reason=None):
        self._transition('open')
        self._change('closed', reason, status='closed', closed_by=self.env.uid,
                     closed_on=fields.Datetime.now(), closing_reason=reason)

    def action_extend(self):
        return self._dialog('extend', self.env._("Extend Deadline"))

    @atomic
    def _extend(self, deadline, reason):
        self._guard()
        require(self.active and self.status in ('open', 'closed') and self.year_id.active
                and self.year_id.status == 'open', self.env._("Select an open or closed session in an open year."))
        deadline = fields.Datetime.to_datetime(deadline)
        require(deadline and deadline > self.closes_at, self.env._("Enter a later application deadline."))
        self._change('extended', required_reason(self, reason), closes_at=deadline)

    def action_year(self):
        self.ensure_one()
        self.check_access('read')
        self.year_id.check_access('read')
        return self.year_id._open()

    def _decision(self, now):
        """UTC at ORM second precision, both endpoints inclusive."""
        if not self.active or not self.company_id.active or self.status == 'closed':
            return 'closed'
        if not self.year_id.active or self.year_id.status == 'closed':
            return 'year_closed'
        program = self.program_id.sudo()
        if (self.status != 'open' or self.year_id.status != 'open' or not program.admissions_ready
                or program.company_id != self.company_id or self.company_id != self.env.company
                or not self.opens_at or not self.closes_at):
            return 'unconfigured'
        return 'upcoming' if now < self.opens_at else 'expired' if now > self.closes_at else 'accepting'

    def application_availability(self):
        self.ensure_one()
        self.check_access('read')
        code = self._decision(fields.Datetime.now())
        labels = dict(self._fields['availability']._description_selection(self.env))
        return dict(allowed=code == 'accepting', code=code, message=labels[code])

    @api.depends_context('company')
    @api.depends('opens_at', 'closes_at', 'status', 'active', 'company_id.active',
                 'year_id.status', 'year_id.active', 'program_id.admissions_ready')
    def _availability(self):
        now = fields.Datetime.now()
        for row in self:
            row.availability = row._decision(now)
            row.remaining = False
            if row.availability in ('accepting', 'upcoming'):
                delta = row.closes_at - max(now, row.opens_at)
                row.remaining = self.env._("%(days)s days, %(time)s", days=delta.days,
                                           time=str(delta).split(', ')[-1])

    def _search_availability(self, operator, value):
        if operator not in ('in', 'not in'):
            return NotImplemented
        now = fields.Datetime.now()
        closed = Domain('active', '=', False) | Domain('company_id.active', '=', False) | Domain('status', '=', 'closed')
        year = Domain('year_id.active', '=', False) | Domain('year_id.status', '=', 'closed')
        ready = Domain([('status', '=', 'open'), ('year_id.status', '=', 'open'),
                        ('program_id.admissions_ready', '=', True), ('program_id.company_id', '=', self.env.company.id),
                        ('company_id', '=', self.env.company.id),
                        ('opens_at', '!=', False), ('closes_at', '!=', False)])
        eligible = ~closed & ~year & ready
        domains = {
            'closed': closed, 'year_closed': ~closed & year, 'unconfigured': ~closed & ~year & ~ready,
            'upcoming': eligible & Domain('opens_at', '>', now),
            'expired': eligible & Domain('closes_at', '<', now),
            'accepting': eligible & Domain('opens_at', '<=', now) & Domain('closes_at', '>=', now),
        }
        result = Domain.OR(domains[k] for k in value if k in domains)
        return result if operator == 'in' else ~result


class Intake(models.Model):
    _inherit = 'gt.cu.intake'
    _inputs = LegacyIntake._inputs + ' session_id'
    _editable = _inputs + ' active'
    session_id = link('admission.session', string='Admission Session', required=False, index=True)

    def _validate(self):
        super()._validate()
        for row in self.filtered('session_id'):
            session = row.session_id
            session.check_access('read')
            require(session.program_id == row.program_id, self.env._("Choose a session for the same program."))
            if row.state == 'draft':
                session._lock()
                require(session.active and session.status == 'open' and session.year_id.status == 'open',
                        self.env._("Choose an open admission session."))

    def action_activate(self):
        self._authorize('registrar')
        if not self.session_id:
            return super().action_activate()
        # The legacy master assumes every relation uses its 'active' lifecycle.
        self._lock()
        self._validate()
        require(self.active and self.state == 'draft' and self.program_id.active and self.program_id.state == 'active',
                self.env._("Choose an active draft with an activated program."))
        self._put(state='active')
        self._audit('Activated', 'draft', 'active')

    def _is_open(self):
        # Legacy intakes can still have no session. Respect the program switch there too.
        if not self.program_id.sudo().admissions_ready:
            return False
        if not self.session_id:
            return super()._is_open()
        return self.active and self.state == 'active' and self.session_id.application_availability()['allowed']


class Application(models.Model):
    _inherit = 'gt.cu.application'

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        intakes = self.env['gt.cu.intake'].browse([v['intake_id'] for v in vals_list if v.get('intake_id')])
        intakes.check_access('read')
        sessions = intakes.session_id
        sessions.check_access('read')
        sessions.year_id._lock()
        sessions._lock()
        return super().create(vals_list)


class ScheduleWizard(models.TransientModel):
    _name = 'gt.cu.schedule.wizard'
    _description = 'Confirm Schedule Change'

    operation = fields.Selection([('close', 'Close'), ('reopen', 'Reopen'), ('extend', 'Extend Deadline')],
                                 required=True, readonly=True)
    year_id = fields.Many2one('gt.cu.academic.year', readonly=True)
    session_id = fields.Many2one('gt.cu.admission.session', readonly=True)
    academic_year_id = fields.Many2one(related='session_id.year_id', compute_sudo=False)
    company_id = fields.Many2one('res.company', string='Institution', default=lambda self: self.env.company,
                                 required=True, readonly=True)
    total = fields.Integer(related='year_id.session_count', compute_sudo=False)
    opened = fields.Integer(related='year_id.open_count', compute_sudo=False)
    closed = fields.Integer(related='year_id.closed_count', compute_sudo=False)
    current = fields.Boolean(related='year_id.is_current', compute_sudo=False)
    existing = fields.Datetime(related='session_id.closes_at', compute_sudo=False)
    status = fields.Selection(related='session_id.status', compute_sudo=False)
    deadline = fields.Datetime('New Closing Date and Time')
    reason = fields.Text()

    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        require(bool(self.year_id) != bool(self.session_id), self.env._("Choose one record."))
        target = self.year_id or self.session_id
        target._authorize('registrar')
        require(target.company_id == self.company_id == self.env.company, self.env._("Check the active institution."))
        if self.operation == 'extend':
            require(self.session_id, self.env._("Select an admission session."))
            target._extend(self.deadline, self.reason)
        elif self.operation == 'reopen':
            target._reopen(self.reason)
        else:
            target._close(self.reason)
        return {'type': 'ir.actions.act_window_close'}
