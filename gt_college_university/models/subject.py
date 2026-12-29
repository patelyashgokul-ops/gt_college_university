from decimal import Decimal, InvalidOperation

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

from .faculty import headed, STAFF
from .foundation import link, require
from .history import atomic, required_reason

TYPES = [('theory', 'Theory'), ('practical', 'Practical'), ('combined', 'Theory and Practical'),
         ('laboratory', 'Laboratory'), ('project', 'Project'), ('seminar', 'Seminar'),
         ('internship', 'Internship'), ('dissertation', 'Dissertation'), ('other', 'Other')]
REQUIREMENTS = [('compulsory', 'Compulsory'), ('elective', 'Elective')]
CREDIT = [('bearing', 'Credit-Bearing'), ('non_credit', 'Non-Credit')]
APPROVED = 'name code department_id subject_type requirement credit_type credits year_id curriculum syllabus_reference'
HOURS = ('theory_hours', 'practical_hours', 'tutorial_hours')


class Subject(models.Model):
    _name = 'gt.cu.subject'
    _inherit = ['gt.cu.master', 'gt.cu.history.source']
    _description = 'Subject'
    _order = 'code'
    _rec_names_search = ['code', 'name', 'short_name']
    _inputs = (APPROVED + ' short_name description objectives academic_notes level administrative_notes '
               'syllabus syllabus_filename theory_hours practical_hours tutorial_hours')
    _editable = _inputs + ' active'

    company_id = fields.Many2one(string='Institution', ondelete='restrict')
    name = fields.Char('Subject Name')
    code = fields.Char('Subject Code')
    short_name = fields.Char()
    state = fields.Selection([('draft', 'Draft'), ('active', 'Active')], string='Status', readonly=True)
    # Pre-F10 records have no owner. Never guess their department during upgrade.
    department_id = link('department', required=False, index=True)
    subject_type = fields.Selection(TYPES)
    requirement = fields.Selection(REQUIREMENTS, 'Default Requirement', default='compulsory', required=True)
    credit_type = fields.Selection(CREDIT, 'Credit Classification', required=True, default='bearing')
    credits = fields.Float('Default Credits', required=True, digits=(12, 2))
    _credits = models.Constraint('CHECK(credits >= 0)', 'Subject credits cannot be negative.')
    theory_hours = fields.Float(digits=(8, 2))
    practical_hours = fields.Float(digits=(8, 2))
    tutorial_hours = fields.Float(digits=(8, 2))
    total_hours = fields.Float('Total Weekly Teaching Hours', compute='_total', digits=(9, 2))
    description = fields.Text('Subject Description')
    objectives = fields.Text('Learning Objectives')
    level = fields.Char('Academic Level')
    curriculum = fields.Text('Applicable Curriculum')
    syllabus_reference = fields.Char()
    syllabus = fields.Binary('Approved Syllabus', attachment=True, groups=STAFF)
    syllabus_filename = fields.Char(groups=STAFF)
    academic_notes = fields.Text(groups=STAFF)
    administrative_notes = fields.Text('Internal Notes', groups=STAFF)
    year_id = link('academic.year', required=False, string='Effective Academic Year')
    version = fields.Integer('Subject Version', readonly=True)
    change_reason = fields.Char(store=False)
    display_status = fields.Selection([('draft', 'Draft'), ('active', 'Active'), ('archived', 'Archived')],
                                      string='Availability', compute='_availability')

    @api.depends('state', 'active')
    def _availability(self):
        for row in self:
            row.display_status = row.state if row.active else 'archived'

    revision_ids = fields.One2many('gt.cu.subject.revision', 'subject_id', readonly=True, groups=STAFF)
    selectable_ids = fields.Many2many('gt.cu.department', compute='_options')
    my_department = fields.Boolean(compute='_options', search='_mine')
    current_institution = fields.Boolean(compute='_options', search='_current_company')
    can_manage = fields.Boolean(compute='_options')

    @api.depends('name', 'code')
    def _compute_display_name(self):
        for row in self:
            row.display_name = f'[{row.code}] {row.name}' if row.code else row.name

    @api.depends(*HOURS)
    def _total(self):
        for row in self:
            row.total_hours = sum(row[k] for k in HOURS)

    @api.depends_context('uid', 'company')
    @api.depends('department_id', 'company_id')
    def _options(self):
        heads = headed(self.env)
        admin = self.env.su or 'registrar' in self.env['gt.cu.assignment']._current().mapped('role')
        choices = self.env['gt.cu.department'].search([('state', '=', 'active')]) if admin else heads
        for row in self:
            row.selectable_ids = choices
            row.my_department = row.department_id in heads
            row.current_institution = row.company_id == self.env.company
            row.can_manage = row.current_institution and (admin or row.my_department)

    def _mine(self, operator, value):
        return Domain('department_id', 'in', headed(self.env).ids) if operator == 'in' else NotImplemented

    def _current_company(self, operator, value):
        return Domain('company_id', '=', self.env.company.id) if operator == 'in' else NotImplemented

    def _clean(self, data, creating=False):
        vals = dict(data)
        for key, message in [('name', self.env._("Please enter a subject name.")),
                             ('code', self.env._("Please enter a unique subject code."))]:
            if creating or key in vals:
                value = (vals.get(key) or '').strip()
                require(value, message)
                vals[key] = value.upper() if key == 'code' else value
        for key in vals.keys() & {'credits', *HOURS}:
            try:
                number = Decimal(str(vals[key] or 0))
                valid = number.is_finite() and number < (10**10 if key == 'credits' else 10**6)
                if valid and number < 0:
                    raise ValidationError(self.env._("Subject credits cannot be negative.") if key == 'credits'
                                          else self.env._("Teaching hours cannot be negative."))
                valid = valid and number == number.quantize(Decimal('0.01'))
            except InvalidOperation:
                valid = False
            require(valid, self.env._("Enter a valid credit or hour value with up to two decimal places."))
            vals[key] = float(number)
        if 'code' in vals:
            exists = self.sudo().with_context(active_test=False).search_count([
                ('company_id', '=', self.env.company.id), ('code', '=', vals['code']),
                ('id', 'not in', self.ids)], limit=1)
            require(not exists, self.env._("Subject code %s already exists in this institution. "
                                          "Review existing and archived subjects before creating another.", vals['code']))
        return vals

    def _owner(self, dept_id):
        require(isinstance(dept_id, int) and dept_id > 0, self.env._("Please select an active department."))
        dept = self.env['gt.cu.department'].browse(dept_id)
        require(dept_id and dept.exists(), self.env._("Please select an active department."))
        if dept.sudo().company_id != self.env.company:
            raise ValidationError(self.env._("The selected department belongs to another institution."))
        grants = self.env['gt.cu.assignment']._current()
        if not self.env.su and 'registrar' not in grants.mapped('role') and dept not in grants._headed():
            raise AccessError(self.env._("You are not authorized to manage subjects for this department."))
        dept.check_access('read')
        dept._lock()
        dept._operational()

    def _validate(self):
        super()._validate()
        for row in self:
            require(row.company_id == self.env.company, self.env._("Select the current institution."))
            if row.year_id:
                require(row.year_id.sudo().company_id == row.company_id,
                        self.env._("The academic year belongs to another institution."))
            if row.credit_type == 'non_credit':
                require(not row.credits, self.env._("Non-credit subjects must have zero credits."))
            if row.state == 'active' and row.active:
                row._ready()

    def _ready(self):
        require(self.subject_type and self.requirement, self.env._("Select a subject type and default requirement."))
        require(self.credit_type == 'non_credit' or self.credits > 0,
                self.env._("A credit-bearing subject must have a positive credit value."))

    def _event(self, action, before, reason=None):
        self._record_event(action, before, reason=reason, version=str(self.version),
                           reference=self.department_id.display_name, effective=fields.Date.today(),
                           role='Head of Department' if self.department_id in headed(self.env) else 'Registrar')

    def _freeze(self, reason=None):
        data = {key: self[key] for key in APPROVED.split()}
        data.update(department_id=self.department_id.id, year_id=self.year_id.id)
        self._new('subject.revision', **data, subject_id=self.id, version=self.version,
                  reason=reason, actor_id=self.env.uid, effective=fields.Date.today())
        self.invalidate_recordset(['revision_ids'])

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        clean = []
        seen = set()
        for values in vals_list:
            self._owner(values.get('department_id'))
            if values.get('year_id'):
                self.env['gt.cu.academic.year'].browse(values['year_id']).check_access('read')
            prepared = self._clean(values, True)
            prepared.pop('change_reason', None)
            require(prepared.get('active', True), self.env._("Create a draft before archiving."))
            require(prepared['code'] not in seen,
                    self.env._("Subject code %s appears twice in this import.", prepared['code']))
            seen.add(prepared['code'])
            clean.append(prepared)
        rows = super().create(clean)
        for row in rows:
            row.sudo()._event('created', {})
        return rows

    def _before_edit(self, vals):
        # The master mixin freezes every field. Here approved changes create a version instead.
        self.ensure_one()
        if 'active' in vals:
            require(len(vals) == 1, self.env._("Archive or restore separately."))
            if not vals['active']:
                require(not self.env['gt.cu.allocation.line'].sudo().search_count([
                    ('subject_id', '=', self.id), ('allocation_id.status', 'in', ['confirmed', 'superseded']),
                    ('allocation_id.date_to', '>=', fields.Date.today())], limit=1),
                    self.env._("Review current and scheduled semester allocations before archiving."))
                lines = self.env['gt.cu.curriculum.line'].sudo().search_count([
                    ('state', '=', 'active'), '|', ('subject_id', '=', self.id), ('prerequisite_id', '=', self.id)])
                require(not lines, self.env._("Review and archive active curriculum references first."))
        else:
            adopting = not self.department_id and vals.keys() <= {'department_id', 'subject_type'}
            require(self.active or adopting, self.env._("Restore this subject before editing it."))
        if self.state == 'active':
            require(vals.get('code', self.code) == self.code, self.env._("An approved subject code is permanent."))
            require(not self.department_id or vals.get('department_id', self.department_id.id) == self.department_id.id,
                    self.env._("An approved subject must retain its department."))

    @atomic
    def write(self, values):
        self.check_access('write')
        vals = dict(values)
        reason = vals.pop('change_reason', None)
        if len(self) > 1 and 'code' in vals:
            raise ValidationError(self.env._("Edit one subject code at a time."))
        for row in self.sorted('id'):
            row._lock()
            clean = row._clean(vals)
            row._owner(clean.get('department_id', row.department_id.id))
            if clean.get('year_id'):
                self.env['gt.cu.academic.year'].browse(clean['year_id']).check_access('read')
            before = row.sudo()._snapshot()
            if row.state == 'active' and not row.version:
                row._put(version=1)
                row._freeze()
            super(Subject, row).write(clean)
            after = row.sudo()._snapshot()
            action = 'updated'
            if before['active'] != after['active']:
                action = 'reactivated' if row.active else 'archived'
            elif row.state == 'active' and any(before[k] != after[k] for k in APPROVED.split() + ['syllabus']):
                reason = required_reason(row, reason)
                row._put(version=row.version + 1)
                row._freeze(reason)
                action = 'subject_revised'
            row.sudo()._event(action, before, reason)
        return True

    @atomic
    def action_activate(self):
        self.ensure_one()
        self.check_access('write')
        self._lock()
        require(self.active and self.state == 'draft', self.env._("Select an unarchived draft subject."))
        self._owner(self.department_id.id)
        self._validate()
        self._ready()
        before = self.sudo()._snapshot()
        self._put(state='active', version=1)
        self._freeze()
        self.sudo()._event('subject_active', before)

    def action_revisions(self):
        self.ensure_one()
        self.check_access('read')
        self.env['gt.cu.subject.revision'].check_access('read')
        return dict(type='ir.actions.act_window', name=self.env._("Revision History"),
                    res_model='gt.cu.subject.revision', views=[(False, 'list'), (False, 'form')],
                    domain=[('subject_id', '=', self.id)])

    def action_department(self):
        self.ensure_one()
        self.check_access('read')
        self.department_id.check_access('read')
        return self.department_id._open()


class SubjectRevision(models.Model):
    _name = 'gt.cu.subject.revision'
    _inherit = 'gt.cu.record'
    _description = 'Approved Subject Revision'
    _order = 'version desc'

    subject_id = link('subject', index=True)
    department_id = link('department', required=False)
    year_id = link('academic.year', required=False)
    version = fields.Integer()
    name = fields.Char()
    code = fields.Char()
    subject_type = fields.Selection(TYPES)
    credit_type = fields.Selection(CREDIT)
    requirement = fields.Selection(REQUIREMENTS)
    credits = fields.Float(digits=(12, 2))
    curriculum = fields.Text()
    syllabus_reference = fields.Char()
    effective = fields.Date()
    actor_id = fields.Many2one('res.users', ondelete='restrict')
    reason = fields.Text()
    _unique = models.Constraint('UNIQUE(subject_id, version)', 'This subject version is already approved.')
