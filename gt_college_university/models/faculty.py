from datetime import timedelta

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
            if user and row.active and row.status != 'inactive':
                require(user.active and not user.share and user.has_group('base.group_user')
                        and row.company_id in user.company_ids, self.env._("Select an active internal user authorized for this institution."))
                require(not self.sudo().with_context(active_test=False).search_count([
                    ('id', '!=', row.id), ('company_id', '=', row.company_id.id), ('user_id', '=', user.id)]),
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
        return sequence.next_by_id()

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        prepared = []
        for vals in vals_list:
            require(not vals.get('code'), self.env._("Faculty codes are assigned automatically and cannot be reused."))
            require(vals.get('company_id', self.env.company.id) == self.env.company.id and vals.get('active', True),
                    self.env._("Create a draft in the current institution."))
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
                    require(row.status != 'active' and not row.assignment_ids,
                            self.env._("User and department cannot change on active profiles or after teaching history."))
                if 'joining_date' in vals and row.assignment_ids:
                    require(fields.Date.to_date(vals['joining_date']) == row.joining_date,
                            self.env._("Preserve the joining date after teaching begins."))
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

    def action_department(self):
        self.department_id.check_access('read')
        return self.department_id._open()

