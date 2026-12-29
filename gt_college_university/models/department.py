from datetime import timedelta

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL

from . import roles
from .foundation import require
from .history import atomic, required_reason

REG = roles.PREFIX + 'registrar'
HOD = 'gt.cu.hod'
CURRENT = ['hod_id', 'hod_start', 'hod_end', 'hod_status', 'hod_count']
DAY = timedelta(days=1)


class Department(models.Model):
    _name = 'gt.cu.department'
    _inherit = ['gt.cu.department', 'gt.cu.history.source']
    _order = 'name, code'
    _rec_names_search = ['name', 'code']
    _inputs = ('name code short_name email phone office established_year description '
               'responsibilities administrative_notes')
    _editable = _inputs + ' active'

    company_id = fields.Many2one(string='Institution', ondelete='restrict')
    state = fields.Selection([('draft', 'Draft'), ('active', 'Active')], string='Status', readonly=True)
    short_name = fields.Char()
    email = fields.Char('Department Email')
    phone = fields.Char('Department Phone')
    office = fields.Char('Office Location')
    established_year = fields.Char()
    description = fields.Text('Department Description')
    responsibilities = fields.Text('Department Responsibilities')
    administrative_notes = fields.Text(groups=REG)
    hod_id = fields.Many2one('res.users', 'Head of Department', compute='_leadership', compute_sql='_head_sql')
    hod_start = fields.Date('Effective Start Date', compute='_leadership')
    hod_end = fields.Date('Effective End Date', compute='_leadership')
    hod_status = fields.Selection([('assigned', 'Assigned'), ('vacant', 'HOD Not Assigned')],
                                  compute='_leadership', string='HOD Status')
    hod_count = fields.Integer(compute='_counts')
    appointment_ids = fields.One2many(HOD, 'department_id', groups=REG + ',' + roles.PREFIX + 'hod')
    can_manage = fields.Boolean(compute='_counts')

    @api.depends('name', 'code')
    def _compute_display_name(self):
        for row in self:
            row.display_name = f'[{row.code}] {row.name}' if row.code else row.name

    @api.depends_context('uid', 'company')
    def _counts(self):
        appointments = self.env[HOD]
        counts = dict(appointments._read_group([('department_id', 'in', self.ids)],
                                               ['department_id'], ['__count'])) if (
            self.ids and appointments.has_access('read')) else {}
        manage = 'registrar' in self.env['gt.cu.assignment']._current().mapped('role')
        for row in self:
            row.hod_count = counts.get(row, 0)
            row.can_manage = manage and row.company_id == self.env.company

    def _head_sql(self, table):
        # Use the same live policy for grouping and domains as for the form.
        heads = self.env[HOD]._effective()
        if not heads:
            return SQL('NULL::integer')
        return SQL('CASE %s %s END', table.id, SQL(' ').join(
            SQL('WHEN %s THEN %s', h.department_id.id, h.user_id.id) for h in heads))

    @api.depends('active', 'state', 'appointment_ids.date_to', 'appointment_ids.cancelled',
                 'appointment_ids.grant_id.revoked_on', 'appointment_ids.user_id.active',
                 'appointment_ids.user_id.company_ids', 'appointment_ids.user_id.group_ids')
    def _leadership(self):
        heads = {h.department_id.id: h for h in self.env[HOD]._effective() if h.department_id.id in self.ids}
        for row in self:
            head = heads.get(row.id)
            row.hod_id = head and head.user_id.id
            row.hod_start = head and head.date_from
            row.hod_end = head and head.date_to
            row.hod_status = 'assigned' if head else 'vacant'

    def _normalize(self, values):
        vals = dict(values)
        if not self.env.su:
            require(vals.get('company_id', self.env.company.id) == self.env.company.id,
                    self.env._("Select the current institution."))
        for key in ('name', 'code', 'email', 'established_year'):
            if key in vals:
                vals[key] = str(vals[key] or '').strip()
        if 'code' in vals:
            vals['code'] = vals['code'].upper()
        for key in ('name', 'code'):
            require(key not in vals or vals[key], self.env._("Enter a department name and code."))
        return vals

    def _validate(self):
        super()._validate()
        for row in self:
            year = row.established_year
            require(not year or (year.isascii() and year.isdigit() and len(year) == 4
                                 and 0 < int(year) <= roles.utc_today().year),
                    self.env._("Enter a valid four-digit established year no later than this year."))
            require(not row.email or tools.email_normalize(row.email),
                    self.env._("Enter a valid department email address."))

    def _check_code(self, vals):
        if vals.get('code') and self.sudo().with_context(active_test=False).search_count([
                ('company_id', '=', vals.get('company_id', self.env.company.id)),
                ('code', '=', vals['code']), ('id', 'not in', self.ids)], limit=1):
            raise ValidationError(self.env._("Department code %s already exists in this institution. "
                                             "Check archived departments too.", vals['code']))

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        if not self.env.su and 'registrar' not in self.env['gt.cu.assignment']._current().mapped('role'):
            raise AccessError(self.env._("A current Registrar role is required."))
        values = [self._normalize(v) for v in vals_list]
        for vals in values:
            require(vals.get('active', True), self.env._("Create a draft before archiving."))
            self._check_code(vals)
        rows = super().create(values)
        for row in rows:
            row._record_event('created', {}, reference=row.code, role='Registrar')
        return rows

    def _archive_dependencies(self):
        if self.env[HOD].sudo().search_count([('department_id', '=', self.id), ('cancelled', '=', False),
                                             '|', ('date_to', '=', False), ('date_to', '>=', roles.utc_today())]):
            raise ValidationError(self.env._("End or cancel current and scheduled HOD assignments first."))
        if self.env['gt.cu.program'].sudo().search_count([('department_id', '=', self.id), ('active', '=', True)]):
            raise ValidationError(self.env._("Archive the linked programs first."))

    def _before_edit(self, vals):
        for row in self:
            if 'active' in vals:
                require(len(vals) == 1 and row.active != vals['active'],
                        self.env._("Archive or restore separately from other edits."))
                if row.active:
                    row._archive_dependencies()
            else:
                require(row.active, self.env._("Restore the archived department first."))

    @atomic
    def write(self, values):
        self.check_access('write')
        vals = self._normalize(values)
        for row in self.sorted('id'):
            row._authorize('registrar')
            row._lock()
            row._check_code(vals)
            before = row._snapshot()
            super(Department, row).write(vals)
            action = ('reactivated' if row.active else 'archived') if 'active' in vals else (
                'recoded' if before['code'][0] != row.code else 'updated')
            row._record_event(action, before, role='Registrar', reference=row.code)
        return True

    @atomic
    def action_activate(self):
        self._authorize('registrar')
        self._lock()
        require(self.active and self.state == 'draft', self.env._("Select an unarchived draft department."))
        self._validate()
        before = self._snapshot()
        self._put(state='active')
        self._record_event('activated', before, role='Registrar', reference=self.code)

    def _operational(self):
        self.ensure_one()
        require(self.active and self.state == 'active', self.env._("Select an active, unarchived department."))

    def action_hod_history(self):
        self.ensure_one()
        self.check_access('read')
        self.env[HOD].check_access('read')
        return dict(type='ir.actions.act_window', name=self.env._("HOD History"), res_model=HOD,
                    views=[(False, 'list'), (False, 'form')], domain=[('department_id', '=', self.id)])

    def _wizard(self, mode, appointment=None):
        self._authorize('registrar')
        self._operational()
        if mode in ('change', 'end') and not appointment:
            appointment = self.env[HOD].search([('department_id', '=', self.id), ('status', '=', 'active')])
            require(appointment, self.env._("Select a current appointment."))
        titles = dict(assign=self.env._("Assign Head of Department"), change=self.env._("Change HOD"),
                      end=self.env._("End HOD Assignment"), cancel=self.env._("Cancel Scheduled Appointment"))
        return dict(type='ir.actions.act_window', target='new', name=titles[mode], res_model='gt.cu.hod.wizard',
                    views=[(False, 'form')], context=dict(default_department_id=self.id, default_mode=mode,
                                                        default_appointment_id=appointment.id if appointment else False))

    def action_assign(self):
        return self._wizard('assign')

    def action_change(self):
        return self._wizard('change')

    def action_end(self):
        return self._wizard('end')

