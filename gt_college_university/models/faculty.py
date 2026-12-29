from datetime import timedelta
from uuid import uuid4

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain
from odoo.tools import SQL

from . import roles
from .department import REG
from .foundation import link, require
from .history import atomic, required_reason


HOD = roles.PREFIX + 'hod'
STAFF = REG + ',' + HOD
PROFILE = ('name user_id department_id designation faculty_type joining_date qualification specialization '
           'experience qualifications description email phone office consultation administrative_notes photo')
TEACHING = 'gt.cu.teaching'
FACULTY = 'gt.cu.faculty'
PERIODS = {'gt.cu.department': 'department_id', 'gt.cu.program': 'program_id',
           'gt.cu.batch': 'batch_id', 'gt.cu.semester': 'semester_id', 'gt.cu.academic.year': 'year_id'}


def window(model, title, domain):
    return dict(type='ir.actions.act_window', name=title, res_model=model, domain=domain,
                views=[(False, mode) for mode in ('list', 'form', 'kanban' if model == FACULTY else 'calendar')])


def headed(env):
    return env['gt.cu.assignment']._current()._headed()


def dialog(source, title, **defaults):
    source.ensure_one()
    source.check_access('read')
    if defaults['department_id'] not in headed(source.env).ids:
        raise AccessError(source.env._("Only the current head of this department can manage teaching assignments."))
    return dict(type='ir.actions.act_window', name=title, res_model='gt.cu.teaching.wizard',
                views=[(False, 'form')], target='new',
                context={'default_' + k: v for k, v in defaults.items()})


def review(source, key):
    if source.env[TEACHING].sudo().search_count([
            (key, 'in', source.ids), ('cancelled', '=', False), ('date_to', '>=', roles.utc_today())], limit=1):
        raise ValidationError(source.env._(
            "Review active and scheduled faculty assignments first. End or cancel them before continuing."))


class Faculty(models.Model):
    _name = FACULTY
    _description = 'Faculty'
    _inherit = ['gt.cu.record', 'gt.cu.history.source']
    _order = 'code'
    _rec_names_search = ['name', 'code']
    _inputs = PROFILE + ' code'
    _editable = PROFILE + ' active'

    name = fields.Char('Faculty Name', required=True)
    code = fields.Char('Faculty Code', required=True, readonly=True, copy=False)
    company_id = fields.Many2one(string='Institution', ondelete='restrict')
    user_id = fields.Many2one('res.users', string='Linked Odoo User', ondelete='restrict', check_company=True)
    partner_id = fields.Many2one(related='user_id.partner_id', string='Related Contact')
    photo = fields.Image(max_width=1024, max_height=1024)
    portrait = fields.Image(compute='_portrait')
    department_id = link('department', string='Primary Department', index=True)
    designation = fields.Selection([
        ('professor', 'Professor'), ('associate', 'Associate Professor'), ('assistant', 'Assistant Professor'),
        ('lecturer', 'Lecturer'), ('visiting', 'Visiting Lecturer'), ('ta', 'Teaching Assistant'), ('other', 'Other')])
    faculty_type = fields.Selection([('full', 'Full Time'), ('part', 'Part Time'), ('visiting', 'Visiting'),
                                     ('guest', 'Guest Faculty'), ('contract', 'Contract')])
    joining_date = fields.Date()
    status = fields.Selection([('draft', 'Draft'), ('active', 'Active'), ('inactive', 'Inactive')],
                              default='draft', required=True, readonly=True)
    active = fields.Boolean(default=True)
    qualification = fields.Char('Highest Qualification')
    specialization = fields.Char('Area of Specialization')
    experience = fields.Float('Teaching Experience (Years)')
    qualifications = fields.Text('Academic Qualifications')
    description = fields.Text('Professional Description')
    email = fields.Char('Official Email')
    phone = fields.Char('Official Phone')
    office = fields.Char('Office Location')
    consultation = fields.Text('Consultation Information')
    administrative_notes = fields.Text('Internal Notes', groups=REG)
    assignment_ids = fields.One2many(TEACHING, 'faculty_id')
    current_ids = fields.Many2many(TEACHING, compute='_counts')
    current_count = fields.Integer(compute='_counts', search='_search_count_current')
    scheduled_count = fields.Integer(compute='_counts')
    historical_count = fields.Integer(compute='_counts')
    can_assign = fields.Boolean(compute='_counts')
    can_manage = fields.Boolean(compute='_counts')
    _number = models.Constraint('UNIQUE(company_id, code)', 'This faculty code already exists in the selected institution.')
    _identity = models.Constraint('UNIQUE(company_id, user_id)', 'This user already has a faculty profile in this institution.')

    @api.depends('name', 'code')
    def _compute_display_name(self):
        for row in self:
            row.display_name = f'[{row.code}] {row.name}' if row.code else row.name

    @api.depends('photo', 'user_id.image_128')
    def _portrait(self):
        for row in self:
            row.portrait = row.photo or row.user_id.image_128

    @api.onchange('user_id')
    def _contact(self):
        if self.user_id:
            self.name = self.user_id.name
            self.email = self.user_id.email
            self.phone = self.user_id.phone

    @api.depends_context('uid', 'company')
    @api.depends('assignment_ids.status', 'department_id', 'user_id', 'status')
    def _counts(self):
        grants = self.env['gt.cu.assignment']._current()
        heads = grants._headed()
        eligible = self._eligible_users()
        for row in self:
            groups = row.assignment_ids.grouped('status')
            row.current_ids = groups.get('active', self.env[TEACHING])
            row.current_count = len(row.current_ids)
            row.scheduled_count = len(groups.get('scheduled', ()))
            row.historical_count = sum(len(groups.get(k, ())) for k in ('ended', 'cancelled'))
            row.can_assign = (row.department_id in heads and row.user_id in eligible
                              and row.user_id != self.env.user and row.status == 'active' and row.active)
            row.can_manage = 'registrar' in grants.mapped('role')

    def _search_count_current(self, operator, value):
        if value == 0 and operator in ('>', '<='):
            ids = self.env[TEACHING].search([('status', '=', 'active')]).faculty_id.ids
            return Domain('id', 'in' if operator == '>' else 'not in', ids)
        return NotImplemented

    @api.model
    def _eligible_users(self):
        company = self.env.company
        grants = self.env['gt.cu.assignment'].sudo().search([
            ('company_id', '=', company.id), ('role', '=', 'faculty'), ('status', '=', 'active'),
            ('user_id.active', '=', True), ('user_id.share', '=', False), ('user_id.company_ids', 'in', company.ids)])
        return grants.user_id.filtered(lambda u: u.has_group(roles.PREFIX + 'faculty') and u.has_group('base.group_user'))

    def _ready(self):
        require(self.active and self.department_id.active and self.department_id.state == 'active',
                self.env._("Select an unarchived profile and active department."))
        require(self.user_id and self.user_id in self._eligible_users(),
                self.env._("Link an eligible internal user with an active Professor role."))

    def _validate(self):
        super()._validate()
        for row in self:
            require(row.company_id == self.env.company == row.department_id.company_id,
                    self.env._("Choose a department in this institution."))
            require(row.name and row.name.strip(), self.env._("Enter a faculty name."))
            require(row.experience >= 0, self.env._("Teaching experience cannot be negative."))
            require(not row.email or tools.email_normalize(row.email), self.env._("Enter a valid official email."))
            user = row.user_id.sudo()
            if user:
                require(row.status == 'inactive' or user.active and not user.share and user.has_group('base.group_user')
                        and row.company_id in user.company_ids, self.env._("Select an active internal user authorized for this institution."))
                require(not self.sudo().with_context(active_test=False).search_count([
                    ('id', '!=', row.id), ('company_id', '=', row.company_id.id), ('user_id', '=', user.id)]),
                    self.env._("This user already has a faculty profile in this institution."))

    @api.model
    def _check_identity(self, uid, exclude=None):
        if not uid:
            return
        user = self.env['res.users'].browse(uid)
        user.check_access('read')
        require(user.active and not user.share and user.has_group('base.group_user')
                and self.env.company in user.sudo().company_ids,
                self.env._("Select an active internal user authorized for this institution."))
        require(not self.sudo().with_context(active_test=False).search_count([
            ('id', '!=', exclude or 0), ('company_id', '=', self.env.company.id), ('user_id', '=', uid)], limit=1),
            self.env._("This user already has a faculty profile in this institution."))

    @api.model
    def _next_code(self):
        company = self.env.company
        seq = self.env['ir.sequence'].sudo().with_context({}, allowed_company_ids=[company.id])
        domain = [('company_id', '=', company.id), ('code', '=', FACULTY)]
        sequence = seq.search(domain, limit=1)
        if not sequence:
            self.env.cr.execute('UPDATE res_company SET write_date=write_date WHERE id=%s', [company.id])
            sequence = seq.create(dict(name='Faculty', code=FACULTY, prefix='FAC-', padding=4, company_id=company.id))
        code = sequence.next_by_id()
        require(not self.sudo().with_context(active_test=False).search_count([
            ('company_id', '=', company.id), ('code', '=', code)], limit=1),
            self.env._("This faculty code already exists in the selected institution. Check the sequence."))
        return code

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        prepared = []
        seen = set()
        for vals in vals_list:
            require(not vals.get('code'), self.env._("Faculty codes are assigned automatically and cannot be reused."))
            require(vals.get('company_id', self.env.company.id) == self.env.company.id and vals.get('active', True),
                    self.env._("Create a draft in the current institution."))
            uid = vals.get('user_id')
            self._check_identity(uid)
            require(not uid or uid not in seen, self.env._("Duplicate user in this faculty import."))
            seen.add(uid)
            prepared.append(dict(vals, code=self._next_code()))
        rows = super().create(prepared)
        for row in rows:
            row._authorize('registrar')
            row._event('created', {})
        return rows

    def _event(self, action, before):
        self._record_event(action, before, reference=self.code + ' / ' + self.department_id.code,
                           role='Registrar', effective=roles.utc_today())

    @atomic
    def write(self, vals):
        for row in self.sorted('id'):
            row._authorize('registrar')
            row._lock()
            before = row._snapshot()
            event = 'updated'
            if 'active' in vals:
                require(len(vals) == 1 and row.status != 'active', self.env._("Mark active faculty inactive before archiving."))
                if row.active == vals['active']:
                    continue
                event = 'restored' if vals['active'] else 'archived'
            else:
                require(row.active, self.env._("Restore the profile before editing."))
                if any(k in vals and vals[k] != row[k].id for k in ('user_id', 'department_id')):
                    require(row.status == 'draft' and not row.assignment_ids,
                            self.env._("User and department cannot change on active profiles or after teaching history."))
                if 'joining_date' in vals and row.assignment_ids:
                    require(fields.Date.to_date(vals['joining_date']) == row.joining_date,
                            self.env._("Preserve the joining date after teaching begins."))
            if vals.get('user_id'):
                row._check_identity(vals['user_id'], row.id)
            super(Faculty, row).write(vals)
            row._event(event, before)
        return True

    @atomic
    def _transition(self, activate):
        self._authorize('registrar')
        self._lock()
        require(self.active and (self.status == 'active') != activate, self.env._("Refresh the faculty profile."))
        if activate:
            self._ready()
            event = 'faculty_active' if self.status == 'draft' else 'reactivated'
        else:
            review(self, 'faculty_id')
            event = 'inactive'
        before = self._snapshot()
        self._put(status='active' if activate else 'inactive')
        self._event(event, before)

    def action_activate(self):
        self._transition(True)

    def action_inactive(self):
        self._transition(False)

    def action_assign_faculty(self):
        self.check_access('read')
        self._ready()
        return dialog(self, self.env._("Assign Faculty"), department_id=self.department_id.id, faculty_id=self.id)

    def action_assignments(self):
        self.ensure_one()
        self.check_access('read')
        return window(TEACHING, self.env._("Assignment History"), [('faculty_id', '=', self.id)])

    def action_current_assignments(self):
        action = self.action_assignments()
        action['domain'].append(('status', '=', 'active'))
        return action

    @api.depends_context('uid', 'company')
    def _compute_department_access(self):
        for row in self:
            row.can_department = row.department_id.has_access('read')

    can_department = fields.Boolean(compute='_compute_department_access')

    def action_department(self):
        self.department_id.check_access('read')
        return self.department_id._open()


class Teaching(models.Model):
    _name = TEACHING
    _inherit = ['gt.cu.record', 'gt.cu.history.source']
    _description = 'Faculty Assignment'
    _order = 'date_from desc, id desc'

    name = fields.Char('Assignment Reference', required=True)
    company_id = fields.Many2one(string='Institution', ondelete='restrict')
    faculty_id = link('faculty', index=True)
    user_id = fields.Many2one('res.users', required=True, ondelete='restrict', check_company=True, index=True)
    department_id = link('department', index=True)
    program_id = link('program', index=True)
    year_id = link('academic.year', string='Academic Year', index=True)
    batch_id = link('batch', index=True)
    semester_id = link('semester', required=False, index=True)
    date_from = fields.Date('Effective Start Date', required=True)
    date_to = fields.Date('Effective End Date', required=True)
    assigned_by = fields.Many2one(related='create_uid', string='Assigned By')
    assigned_on = fields.Datetime(related='create_date', string='Assigned On')
    notes = fields.Text('Assignment Notes', groups=STAFF)
    ended_by = fields.Many2one('res.users', ondelete='restrict')
    ended_on = fields.Datetime()
    end_reason = fields.Text(groups=STAFF)
    previous_id = link('teaching', required=False, groups=STAFF)
    cancelled = fields.Boolean()
    status = fields.Selection([('scheduled', 'Scheduled'), ('active', 'Active'), ('ended', 'Ended'),
                               ('cancelled', 'Cancelled'), ('suspended', 'Suspended')],
                              compute='_status', compute_sudo=False, compute_sql='_status_sql')
    can_change = fields.Boolean(compute='_access_buttons')
    can_batch = fields.Boolean(compute='_access_buttons')
    _dates = models.Constraint('CHECK(date_from <= date_to)', 'Check the assignment period.')
    _reference = models.Constraint('UNIQUE(name)', 'Assignment reference already used.')

    def write(self, vals):
        raise AccessError(self.env._("Use the teaching assignment workflow."))

    @api.model
    def _live_ids(self):
        today = roles.utc_today()
        return self.sudo().search([
            ('company_id', '=', self.env.company.id), ('company_id.active', '=', True),
            ('faculty_id.active', '=', True), ('faculty_id.status', '=', 'active'),
            ('user_id', 'in', self.env[FACULTY]._eligible_users().ids),
            ('department_id.active', '=', True), ('department_id.state', '=', 'active'),
            ('program_id.active', '=', True), ('program_id.state', '=', 'active'),
            ('batch_id.active', '=', True), ('batch_id.status', '=', 'active'),
            ('year_id.active', '=', True), ('year_id.status', '=', 'open'),
            ('date_from', '<=', today), ('date_to', '>=', today), ('cancelled', '=', False),
            '|', ('faculty_id.joining_date', '=', False), ('faculty_id.joining_date', '<=', today),
            '|', ('semester_id', '=', False), '&', ('semester_id.active', '=', True),
            ('semester_id.status', '=', 'open')]).ids

    def _status_sql(self, table):
        today = roles.utc_today()
        return SQL("CASE WHEN %s THEN 'cancelled' WHEN %s < %s THEN 'ended' "
                   "WHEN %s > %s THEN 'scheduled' WHEN %s IN %s THEN 'active' ELSE 'suspended' END",
                   table.cancelled, table.date_to, today, table.date_from, today, table.id,
                   tuple(self._live_ids() or [0]))

    @api.depends_context('company')
    @api.depends('cancelled', 'date_from', 'date_to', 'faculty_id.status', 'user_id.active',
                 'user_id.company_ids', 'user_id.group_ids', 'semester_id.status', 'year_id.status', 'batch_id.status')
    def _status(self):
        today = roles.utc_today()
        live = set(self._live_ids())
        for row in self:
            row.status = ('cancelled' if row.cancelled else 'ended' if row.date_to < today else
                          'scheduled' if row.date_from > today else 'active' if row.id in live else 'suspended')

    @api.model
    def _eligible_for(self, faculty, department, program, year, batch, semester):
        """F11 input only. Never authorize subjects, rosters or marks from this result."""
        if not all((faculty, department, program, year, batch, semester)):
            return self.browse()
        term = semester.sudo()
        today = roles.utc_today()
        if (term.batch_id != batch or term.year_id != year or not term.active or term.status != 'open'
                or not (term.teaching_start or term.start_date) <= today <= (term.teaching_end or term.end_date)):
            return self.browse()
        return self.search([('faculty_id', '=', faculty.id), ('department_id', '=', department.id),
                            ('program_id', '=', program.id), ('year_id', '=', year.id), ('batch_id', '=', batch.id),
                            ('semester_id', 'in', [False, term.id]), ('status', '=', 'active')], limit=1)

    @api.depends_context('uid', 'company')
    @api.depends('status', 'ended_on')
    def _access_buttons(self):
        heads = headed(self.env)
        for row in self:
            row.can_change = (row.department_id in heads and row.user_id != self.env.user and not row.ended_on
                              and row.status in ('scheduled', 'active', 'suspended'))
            row.can_batch = row.batch_id.has_access('read')

    def _event(self, action, before, reason=False, effective=None, origin=None):
        ref = ' / '.join(filter(None, [self.faculty_id.code, self.department_id.code, self.program_id.code,
                                      self.year_id.code, self.batch_id.code, self.semester_id.code,
                                      str(self.date_from), str(self.date_to)]))
        self._invalidate_counts()
        return self._record_event(action, before, reference=ref, role='Head of Department',
                                  reason=reason, effective=effective or self.date_from, origin=origin)

    def _invalidate_counts(self):
        self.faculty_id.invalidate_recordset(['current_ids', 'current_count', 'historical_count', 'scheduled_count'])
        for key in ('department_id', 'program_id', 'batch_id', 'semester_id'):
            self[key].invalidate_recordset(['faculty_count', 'teaching_count'])

    def _dialog(self, operation, title):
        self.check_access('read')
        require(self.can_change, self.env._("Select a current or scheduled assignment you manage."))
        return dialog(self, title, operation=operation, assignment_id=self.id,
                      department_id=self.department_id.id, program_id=self.program_id.id,
                      batch_id=self.batch_id.id, semester_id=self.semester_id.id,
                      year_id=self.year_id.id, faculty_id=self.faculty_id.id,
                      date_from=self.date_from, date_to=self.date_to)

    def action_end(self):
        return self._dialog('end', self.env._("End Assignment"))

    def action_replace(self):
        return self._dialog('replace', self.env._("Replace Faculty"))

    def action_cancel(self):
        return self._dialog('cancel', self.env._("Cancel Scheduled Assignment"))

    def action_faculty(self):
        self.faculty_id.check_access('read')
        return self.faculty_id._open()

    def action_batch(self):
        self.batch_id.check_access('read')
        return self.batch_id._open()


class TeachingWizard(models.TransientModel):
    _name = 'gt.cu.teaching.wizard'
    _description = 'Assign Faculty'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', string='Institution', required=True, default=lambda s: s.env.company)
    operation = fields.Selection([('assign', 'Assign'), ('end', 'End'), ('replace', 'Replace'),
                                  ('cancel', 'Cancel')], default='assign', required=True)
    assignment_id = link('teaching', required=False)
    faculty_id = link('faculty')
    department_id = link('department')
    program_id = link('program')
    batch_id = link('batch')
    semester_id = link('semester', required=False)
    year_id = link('academic.year', string='Academic Year')
    date_from = fields.Date('Effective Start Date', required=True)
    date_to = fields.Date('Effective End Date', required=True)
    notes = fields.Text('Assignment Notes')
    replacement_id = link('faculty', string='Replacement Faculty', required=False)
    effective = fields.Date('Effective Date', default=lambda s: roles.utc_today())
    reason = fields.Text()
    eligible_ids = fields.Many2many(FACULTY, compute='_options')
    department_ids = fields.Many2many('gt.cu.department', string='Headed Departments', compute='_options')

    def _check_company(self, fnames=None):
        # Check visibility before the native mismatch error can display a foreign name.
        for key in ('assignment_id', 'department_id', 'faculty_id', 'program_id', 'batch_id',
                    'year_id', 'semester_id', 'replacement_id'):
            if not fnames or key in fnames:
                self.mapped(key).check_access('read')
        return super()._check_company(fnames)

    @api.depends('department_id', 'company_id')
    def _options(self):
        profiles = self.env[FACULTY]
        for row in self:
            row.department_ids = headed(self.env)
            row.eligible_ids = profiles.search([
                ('department_id', '=', row.department_id.id), ('status', '=', 'active'),
                ('user_id', 'in', (profiles._eligible_users() - self.env.user).ids)])

    @api.onchange('department_id')
    def _department(self):
        if self.program_id.department_id != self.department_id:
            self.program_id = False
        if self.faculty_id.department_id != self.department_id:
            self.faculty_id = False

    @api.onchange('program_id')
    def _program(self):
        if self.batch_id.program_id != self.program_id:
            self.batch_id = False

    @api.onchange('batch_id')
    def _batch(self):
        if self.semester_id.batch_id != self.batch_id:
            self.semester_id = False
        if self.batch_id and not self.year_id:
            self.year_id = self.batch_id.year_id

    @api.onchange('semester_id', 'year_id', 'batch_id')
    def _dates(self):
        if self.operation != 'assign':
            return
        term = self.semester_id
        if term:
            self.year_id = term.year_id
        if self.batch_id and self.year_id:
            self.date_from = max(self.batch_id.start_date, self.year_id.start_date,
                                 term.teaching_start or term.start_date or self.year_id.start_date)
            self.date_to = min(self.batch_id.end_date, self.year_id.end_date,
                               term.teaching_end or term.end_date or self.year_id.end_date)

    def _appoint(self, faculty, start, end, previous=None, origin=None):
        batch, year, term = self.batch_id, self.year_id, self.semester_id
        for obj in (faculty, self.department_id, self.program_id, batch, term, year):
            if obj:
                obj.check_access('read')
                obj._lock()
                require(obj.company_id == self.env.company and obj.active, self.env._("Choose active records in this institution."))
        faculty._ready()
        require(faculty.status == 'active' and faculty.user_id != self.env.user,
                self.env._("Choose another active faculty member. Self-assignment is prohibited."))
        require(faculty.department_id == self.department_id == batch.department_id == self.program_id.department_id
                and batch.program_id == self.program_id and self.program_id.state == 'active',
                self.env._("Check the faculty department, program and batch."))
        require(self.company_id.active and year.status == 'open' and batch.status == 'active',
                self.env._("Choose an open year and active batch."))
        require(start <= end and end >= roles.utc_today() and (not faculty.joining_date or faculty.joining_date <= start)
                and max(year.start_date, batch.start_date) <= start <= end <= min(year.end_date, batch.end_date),
                self.env._("Check the joining date and select a valid, unexpired period within the batch and year."))
        if term:
            require(term.batch_id == batch and term.year_id == year and term.status == 'open'
                    and (term.teaching_start or term.start_date) <= start <= end <= (term.teaching_end or term.end_date),
                    self.env._("Select an open semester in this batch and year and stay within its teaching dates."))
        conflict = [('faculty_id', '=', faculty.id), ('batch_id', '=', batch.id), ('cancelled', '=', False),
                    ('date_from', '<=', end), ('date_to', '>=', start)]
        if term:
            conflict.append(('semester_id', 'in', [False, term.id]))
        require(not self.env[TEACHING].sudo().search_count(conflict, limit=1),
                self.env._("This faculty member is already assigned to the selected batch and period."))
        row = faculty._new('teaching', name='TA-' + uuid4().hex[:12].upper(), faculty_id=faculty.id,
                           user_id=faculty.user_id.id, department_id=self.department_id.id, program_id=self.program_id.id,
                           batch_id=batch.id, year_id=year.id, semester_id=term.id, date_from=start, date_to=end,
                           notes=self.notes, previous_id=previous.id if previous else False)
        row._event('teaching_scheduled' if start > roles.utc_today() else 'teaching_created', {}, origin=origin)
        return row.with_env(self.env)

    @atomic
    def action_confirm(self):
        self.ensure_one()
        self.check_access('write')
        if self.company_id != self.env.company or self.department_id not in headed(self.env):
            raise AccessError(self.env._("You must head this department in the current institution."))
        if self.operation == 'assign':
            return self._appoint(self.faculty_id, self.date_from, self.date_to)._open()
        row = self.assignment_id
        require(row, self.env._("Choose an assignment."))
        row.check_access('read')
        row._lock()
        require(all(row[k] == self[k] for k in ('faculty_id', 'department_id', 'program_id', 'batch_id',
                                                'semester_id', 'year_id', 'date_from', 'date_to'))
                and row.user_id != self.env.user and not row.ended_on,
                self.env._("The assignment has changed or cannot be managed by you."))
        reason = required_reason(self, self.reason)
        today = roles.utc_today()
        cancel = self.operation == 'cancel'
        replace = self.operation == 'replace'
        if cancel:
            require(row.date_from > today, self.env._("Only scheduled assignments can be cancelled."))
            end = row.date_to
        else:
            require(self.effective and row.date_from <= today <= row.date_to,
                    self.env._("Select a current assignment and an effective date."))
            end = self.effective - timedelta(days=1) if replace else self.effective
            require(row.date_from <= end <= row.date_to and (not replace or today <= self.effective <= row.date_to),
                    self.env._("The revised dates must stay inside the assignment period."))
        before = row.sudo()._snapshot()
        row._put(cancelled=cancel, date_to=end, ended_by=self.env.uid, ended_on=fields.Datetime.now(), end_reason=reason)
        event = row.sudo()._event('cancelled' if cancel else 'replaced' if replace else 'teaching_ended',
                                  before, reason, today if cancel else self.effective)
        if replace:
            require(self.replacement_id and self.replacement_id != row.faculty_id,
                    self.env._("Choose a different replacement faculty member."))
            return self._appoint(self.replacement_id, self.effective, self.date_to, row, event)._open()
        return row._open()


class TeachingLinks(models.AbstractModel):
    _name = 'gt.cu.teaching.links'
    _description = 'Teaching responsibilities'

    faculty_count = fields.Integer(compute='_faculty_counts')
    teaching_count = fields.Integer(compute='_faculty_counts')
    may_assign = fields.Boolean(compute='_faculty_counts')
    may_review = fields.Boolean(compute='_faculty_counts')
    may_summarize = fields.Boolean(compute='_faculty_counts')

    def _teaching_defaults(self):
        values = {PERIODS[self._name]: self.id}
        for key in ('department_id', 'program_id', 'batch_id', 'year_id'):
            if key in self._fields:
                values[key] = self[key].id
        return values

    @api.depends_context('company', 'uid')
    def _faculty_counts(self):
        grants = self.env['gt.cu.assignment']._current()
        heads = grants._headed()
        roles_now = set(grants.mapped('role'))
        summary = bool(roles_now & {'principal', 'management'})
        key = PERIODS[self._name]
        rows = self.env[TEACHING]
        if summary:
            rows = rows.sudo()
        grouped = {}
        if self.ids and rows.has_access('read'):
            grouped = {obj.id: (count, total) for obj, count, total in rows._read_group(
                [(key, 'in', self.ids), ('company_id', '=', self.env.company.id), ('status', '=', 'active')],
                [key], ['faculty_id:count_distinct', '__count'])}
        for row in self:
            row.faculty_count, row.teaching_count = grouped.get(row.id, (0, 0))
            dept = row if key == 'department_id' else row.department_id
            row.may_review = dept in heads or 'registrar' in roles_now
            row.may_summarize = summary and not row.may_review
            state = row.status if key in ('batch_id', 'semester_id') else row.state
            row.may_assign = dept in heads and row.active and state in ('active', 'open')

    def action_assign_faculty(self):
        self.ensure_one()
        return dialog(self, self.env._("Assign Faculty"), **self._teaching_defaults())

    def _current_domain(self):
        self.ensure_one()
        self.check_access('read')
        return [(PERIODS[self._name], '=', self.id), ('status', '=', 'active')]

    def action_faculty(self):
        ids = self.env[TEACHING].search(self._current_domain()).faculty_id.ids
        return dict(window(FACULTY, self.env._("Assigned Faculty"), [('id', 'in', ids)]), context={'create': False})

    def action_teaching(self):
        return window(TEACHING, self.env._("Faculty Assignments"), self._current_domain())


class Department(models.Model):
    _name = 'gt.cu.department'
    _inherit = [_name, 'gt.cu.teaching.links']

    def _archive_dependencies(self):
        review(self, 'department_id')
        super()._archive_dependencies()


class Program(models.Model):
    _name = 'gt.cu.program'
    _inherit = [_name, 'gt.cu.teaching.links']

    def _archive_dependencies(self):
        review(self, 'program_id')
        super()._archive_dependencies()


class Batch(models.Model):
    _name = 'gt.cu.batch'
    _inherit = [_name, 'gt.cu.teaching.links']

    def _check_completion(self):
        review(self, 'batch_id')
        super()._check_completion()


class Semester(models.Model):
    _name = 'gt.cu.semester'
    _inherit = [_name, 'gt.cu.teaching.links']

    def _check_completion(self):
        review(self, 'semester_id')
        super()._check_completion()

    def _before_edit(self, vals):
        if vals.keys() & {'start_date', 'end_date', 'year_id', 'teaching_start', 'teaching_end'}:
            require(not self.env[TEACHING].sudo().search_count([('semester_id', '=', self.id)], limit=1),
                    self.env._("Preserve the academic calendar referenced by teaching history."))
        super()._before_edit(vals)


class Year(models.Model):
    _inherit = 'gt.cu.academic.year'

    def _check_dependencies(self):
        review(self, 'year_id')
        super()._check_dependencies()

