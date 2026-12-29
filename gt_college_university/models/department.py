from datetime import timedelta
from uuid import uuid4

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
    hod_id = fields.Many2one('res.users', 'Head of Department', compute='_leadership', compute_sudo=False, compute_sql='_head_sql')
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

    program_ids = fields.One2many('gt.cu.program', 'department_id')
    program_count = fields.Integer(compute='_program_count')

    @api.depends_context('uid', 'company')
    @api.depends('program_ids.active')
    def _program_count(self):
        programs = self.env['gt.cu.program'].with_context(active_test=True)
        counts = dict(programs._read_group([('department_id', 'in', self.ids)],
                                           ['department_id'], ['__count'])) if (
            self.ids and programs.has_access('read')) else {}
        for row in self:
            row.program_count = counts.get(row, 0)

    def action_programs(self):
        self.ensure_one()
        self.check_access('read')
        self.env['gt.cu.program'].check_access('read')
        return dict(type='ir.actions.act_window', name=self.env._("Programs"), res_model='gt.cu.program',
                    views=[(False, 'list'), (False, 'kanban'), (False, 'form')],
                    domain=[('department_id', '=', self.id)],
                    context={'default_department_id': self.id, 'default_company_id': self.company_id.id,
                             'create': self.can_manage and self.active and self.state == 'active'})

    def _head_sql(self, table):
        # Use the same live policy for grouping and domains as for the form.
        heads = self.env[HOD]._effective()
        if not heads:
            return SQL('NULL::integer')
        return SQL('CASE %s %s END', table.id, SQL(' ').join(
            SQL('WHEN %s THEN %s', h.department_id.id, h.user_id.id) for h in heads))

    @api.depends_context('company')
    @api.depends('active', 'state', 'appointment_ids.date_to', 'appointment_ids.cancelled',
                 'appointment_ids.grant_id.revoked_on', 'appointment_ids.user_id.active',
                 'appointment_ids.user_id.company_ids', 'appointment_ids.user_id.group_ids')
    def _leadership(self):
        heads = {h.department_id.id: h for h in self.env[HOD]._effective(self.ids)}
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
        if 'established_year' in values and values['established_year'] == 0 and values['established_year'] is not False:
            raise ValidationError(self.env._("Enter a valid four-digit established year."))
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

    subject_ids = fields.One2many('gt.cu.subject', 'department_id')
    subject_count = fields.Integer(compute='_subjects')
    approved_subject_count = fields.Integer('Active Subjects', compute='_approved_subjects',
                                            groups=roles.PREFIX + 'management')

    @api.depends_context('uid', 'company')
    @api.depends('subject_ids.active', 'subject_ids.state')
    def _approved_subjects(self):
        counts = {}
        if self.ids and 'management' in self.env['gt.cu.assignment']._current().mapped('role'):
            self.check_access('read')
            counts = dict(self.env['gt.cu.subject'].sudo()._read_group([
                ('department_id', 'in', self.ids), ('company_id', '=', self.env.company.id),
                ('active', '=', True), ('state', '=', 'active')], ['department_id'], ['__count']))
        for row in self:
            row.approved_subject_count = counts.get(row, 0)

    can_add_subject = fields.Boolean(compute='_subjects')

    @api.depends('subject_ids.active', 'active', 'state')
    @api.depends_context('uid', 'company')
    def _subjects(self):
        subjects = self.env['gt.cu.subject'].with_context(active_test=True)
        counts = dict(subjects._read_group([('department_id', 'in', self.ids)],
                                           ['department_id'], ['__count'])) if (
            self.ids and subjects.has_access('read')) else {}
        grants = self.env['gt.cu.assignment']._current()
        heads = grants._headed()
        for row in self:
            row.subject_count = counts.get(row, 0)
            row.can_add_subject = row.active and row.state == 'active' and (
                row in heads or 'registrar' in grants.mapped('role'))

    def action_subjects(self):
        self.ensure_one()
        self.check_access('read')
        self.env['gt.cu.subject'].check_access('read')
        return dict(type='ir.actions.act_window', name=self.env._("Subjects"), res_model='gt.cu.subject',
                    views=[(False, 'list'), (False, 'kanban'), (False, 'form')],
                    domain=[('department_id', '=', self.id)],
                    context={'default_department_id': self.id, 'default_company_id': self.company_id.id,
                             'create': self.can_add_subject})

    def _archive_dependencies(self):
        count = self.env['gt.cu.subject'].sudo().search_count([
            ('department_id', '=', self.id), ('active', '=', True), ('state', '=', 'active')])
        if count:
            raise ValidationError(self.env._("Review the %s active subjects before archiving this department.", count))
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
            if 'company_id' in vals:
                raise AccessError(self.env._("Departments cannot be transferred between institutions."))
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
        if mode != 'correct':
            self._operational()
        if mode in ('change', 'end') and not appointment:
            appointment = self.env[HOD].search([('department_id', '=', self.id), ('status', '=', 'active')])
            require(appointment, self.env._("Select a current appointment."))
        titles = dict(correct=self.env._("Record Assignment Correction"),
                      assign=self.env._("Assign Head of Department"), change=self.env._("Change HOD"),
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

class Appointment(models.Model):
    _name = 'gt.cu.hod'
    _inherit = 'gt.cu.record'
    _description = 'HOD Assignment'
    _order = 'date_from desc, id desc'

    name = fields.Char('Assignment Reference', required=True)
    company_id = fields.Many2one(string='Institution', ondelete='restrict')
    department_id = fields.Many2one('gt.cu.department', required=True, check_company=True, ondelete='restrict', index=True)
    grant_id = fields.Many2one('gt.cu.assignment', required=True, check_company=True, ondelete='restrict', groups=REG)
    user_id = fields.Many2one('res.users', required=True, ondelete='restrict', string='Head of Department')
    date_from = fields.Date('Effective Start Date', required=True)
    date_to = fields.Date('Effective End Date')
    notes = fields.Text('Assignment Notes', groups=REG)
    previous_id = fields.Many2one('gt.cu.hod', check_company=True, ondelete='restrict', groups=REG)
    ended_by = fields.Many2one('res.users', ondelete='restrict', groups=REG)
    ended_on = fields.Datetime(groups=REG)
    end_reason = fields.Text(groups=REG)
    cancelled = fields.Boolean()
    status = fields.Selection([('scheduled', 'Scheduled'), ('active', 'Active'), ('ended', 'Ended'),
                               ('cancelled', 'Cancelled'), ('suspended', 'Suspended')],
                              compute='_status', compute_sudo=False, compute_sql='_status_sql')
    _dates = models.Constraint('CHECK(date_to >= date_from)', 'Invalid appointment period.')
    _reference = models.Constraint('UNIQUE(name)', 'Assignment reference already used.')

    def write(self, vals):
        raise AccessError(self.env._("Use the HOD workflow to preserve assignment history."))

    @api.model
    def _grants(self, department=None):
        domain = [('role', '=', 'hod'), ('company_id', '=', self.env.company.id), ('status', '=', 'active'),
                  ('user_id.active', '=', True), ('user_id.share', '=', False),
                  ('user_id.company_ids', 'in', [self.env.company.id])]
        if department:
            domain += [('department_id', 'in', [False, department.id])]
        return self.env['gt.cu.assignment'].sudo().search(domain).filtered(
            lambda g: g.user_id.has_group(roles.PREFIX + 'hod') and g.user_id.has_group('base.group_user'))

    @api.model
    def _effective(self, department_ids=None):
        domain = [] if department_ids is None else [('department_id', 'in', department_ids)]
        return self.sudo().search(domain + [('company_id', '=', self.env.company.id), ('status', '=', 'active'),
                                   ('department_id.active', '=', True), ('department_id.state', '=', 'active')])

    def _status_sql(self, table):
        today = roles.utc_today()
        return SQL("CASE WHEN %s THEN 'cancelled' WHEN %s < %s THEN 'ended' "
                   "WHEN %s > %s THEN 'scheduled' WHEN %s IN %s THEN 'active' ELSE 'suspended' END",
                   table.cancelled, table.date_to, today, table.date_from, today,
                   table.grant_id, tuple(self._grants().ids or [0]))

    @api.depends_context('company')
    @api.depends('date_from', 'date_to', 'cancelled', 'grant_id.revoked_on',
                 'user_id.active', 'user_id.company_ids', 'user_id.group_ids')
    def _status(self):
        today = roles.utc_today()
        eligible = set(self._grants().ids)
        for row in self:
            row.status = ('cancelled' if row.cancelled else 'ended' if row.date_to and row.date_to < today
                          else 'scheduled' if row.date_from > today else 'active' if row.sudo().grant_id.id in eligible
                          else 'suspended')

    def action_correct(self):
        self.ensure_one()
        self.check_access('read')
        return self.department_id._wizard('correct', self)

    def action_cancel(self):
        self.ensure_one()
        self.check_access('read')
        return self.department_id._wizard('cancel', self)

    def action_end(self):
        self.ensure_one()
        self.check_access('read')
        return self.department_id._wizard('end', self)


class AppointmentWizard(models.TransientModel):
    _name = 'gt.cu.hod.wizard'
    _description = 'Assign Head of Department'

    mode = fields.Selection([('assign', 'Assign'), ('change', 'Change'), ('end', 'End'), ('cancel', 'Cancel'), ('correct', 'Correct')],
                            required=True, default='assign')
    department_id = fields.Many2one('gt.cu.department', required=True, readonly=True)
    company_id = fields.Many2one(related='department_id.company_id', compute_sudo=False)
    current_id = fields.Many2one(related='department_id.hod_id', string='Current HOD', compute_sudo=False)
    appointment_id = fields.Many2one(HOD, readonly=True)
    old_start = fields.Date('Existing Assignment Start', related='appointment_id.date_from', compute_sudo=False)
    eligible_ids = fields.Many2many('res.users', compute='_eligible')
    user_id = fields.Many2one('res.users', 'New Head of Department')
    date_from = fields.Date('Effective Start Date', default=lambda self: roles.utc_today())
    date_to = fields.Date('Effective End Date')
    reason = fields.Text()
    notes = fields.Text('Assignment Notes')

    @api.depends('department_id', 'mode')
    def _eligible(self):
        for row in self:
            row.eligible_ids = False
            if row.department_id:
                row.department_id._authorize('registrar')
                candidates = self.env[HOD]._grants(row.department_id).user_id - self.env.user
                if row.mode == 'change':
                    candidates -= row.current_id
                row.eligible_ids = candidates.ids

    @atomic
    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        dept, old = self.department_id, self.appointment_id
        dept._authorize('registrar')
        dept._lock()
        if self.mode == 'correct':
            require(old and old.department_id == dept, self.env._("Select the original appointment."))
            # Append an attributed erratum without changing the underlying decision.
            correction = required_reason(self, self.notes)
            reason = required_reason(self, self.reason)
            dept._record_event('corrected', dept._snapshot(), role='Registrar', reference=old.name,
                               reason=reason, effective=roles.utc_today(), correction=correction,
                               operation='hod-correction-%s' % self.id)
            return {'type': 'ir.actions.act_window_close'}
        dept._operational()
        today = roles.utc_today()
        appointments = self.env[HOD]
        reason = required_reason(self, self.reason) if self.mode != 'assign' else None
        if self.mode == 'assign':
            require(not old, self.env._("Choose Change HOD to replace a current appointment."))
        else:
            expected = {'cancel': ['scheduled'], 'end': ['active', 'suspended'], 'change': ['active']}[self.mode]
            require(old and old.department_id == dept and old.status in expected,
                    self.env._("The appointment has changed. Refresh and try again."))
        before = dept._snapshot()
        start, end = self.date_from, self.date_to
        new = appointments
        if self.mode in ('assign', 'change'):
            require(self.user_id != self.env.user, self.env._("Another Registrar must appoint you."))
            require(start and (not end or end >= start), self.env._("Select a valid appointment period."))
            require(not end or end >= today, self.env._("The appointment has already expired."))
            if old:
                require(start >= today and self.user_id != old.user_id and (not old.date_to or start - DAY <= old.date_to),
                        self.env._("Choose a different HOD and a replacement date within the current term or immediately after it."))
            grants = appointments._grants(dept).filtered(lambda g: g.user_id == self.user_id and g.date_from <= start
                                                       and (not g.date_to or g.date_to >= start))
            require(grants, self.env._("Select an active internal user with an eligible Head of Department role "
                                       "for this institution and date. Ask an administrator to configure the role."))
            grant = grants.sorted(lambda g: not bool(g.department_id))[:1]
            end = end or grant.date_to
            require(not grant.date_to or end <= grant.date_to, self.env._("The appointment exceeds the role period."))
            domain = [('department_id', '=', dept.id), ('cancelled', '=', False), ('id', 'not in', old.ids),
                      '|', ('date_to', '=', False), ('date_to', '>=', start)]
            if end:
                domain.append(('date_from', '<=', end))
            require(not appointments.search_count(domain, limit=1),
                    self.env._("An HOD assignment already exists for this period."))
            action = 'changed' if old else 'scheduled' if start > today else 'appointed'
            effective = start
        else:
            action = 'cancelled' if self.mode == 'cancel' else 'ended'
            effective = today if self.mode == 'cancel' else end
            if self.mode == 'end':
                require(end and end >= old.date_from and (not old.date_to or end < old.date_to),
                        self.env._("Choose a valid earlier end date. The last day is inclusive."))
        if old:
            last = start - DAY if self.mode == 'change' else end
            # A same-day handover voids the first appointment without an inverted range.
            cancel = self.mode == 'cancel' or last < old.date_from
            old._put(date_to=old.date_to if cancel else last, cancelled=cancel, ended_by=self.env.uid,
                     ended_on=fields.Datetime.now(), end_reason=reason)
        if self.mode in ('assign', 'change'):
            new = dept._new('hod', name='HOD-' + uuid4().hex[:16].upper(), department_id=dept.id,
                            grant_id=grant.id, user_id=self.user_id.id, date_from=start, date_to=end,
                            notes=self.notes, previous_id=old.id)
        dept.invalidate_recordset(CURRENT + ['appointment_ids'])
        dept._record_event(action, before, role='Registrar', reference=(new or old).name, reason=reason,
                           effective=effective, leadership=(old, new))
        return {'type': 'ir.actions.act_window_close'}

