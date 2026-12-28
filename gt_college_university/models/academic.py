from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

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
        for key in ('name', 'code'):
            if key in vals:
                value = (vals[key] or '').strip()
                require(value, self.env._("Enter a name and code."))
                vals[key] = value.upper() if key == 'code' else value
        return vals

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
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
                require(row.active and row.status == 'draft', self.env._("Only active drafts can be edited."))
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
            raise ValidationError(self.env._("Please close all open admission sessions (%s) before closing this academic year.", self.open_count))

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
