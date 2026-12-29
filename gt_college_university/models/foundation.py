from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL

PREFIX = 'gt_college_university.group_'


def link(model, **kw):
    return fields.Many2one('gt.cu.' + model, required=kw.pop('required', True),
                           check_company=True, ondelete='restrict', **kw)


def require(condition, message):
    if not condition:
        raise ValidationError(message)


class Record(models.AbstractModel):
    _name = 'gt.cu.record'
    _inherit = 'gt.cu.scope'
    _description = 'College record'
    _check_company_auto = True
    _inputs = ''
    _editable = ''
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)

    def _authorize(self, role):
        self.ensure_one()
        self.check_access('read')
        grants = self.env['gt.cu.assignment']._current()
        if not self.env.su and (role not in grants.mapped('role') or self.company_id != self.env.company
                                or not self.sudo().filtered_domain(self._role_domain(role, grants))):
            raise AccessError('This operation requires the College %s role.' % role)

    def _lock(self):
        # Update the parent tuple so a stale repeatable-read transaction must retry.
        self.flush_recordset()
        for rid in sorted(set(self.ids)):
            self.env.cr.execute(SQL('UPDATE %s SET write_date=write_date WHERE id=%s',
                                    SQL.identifier(self._table), rid))
            require(self.env.cr.rowcount, 'Record no longer available.')
        self.invalidate_recordset()

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        allowed = set(self._inputs.split()) | {'company_id'}
        if 'active' in self._editable.split():
            allowed.add('active')
        for vals in vals_list:
            if not self._inputs or vals.keys() - allowed:
                raise AccessError('Use the designated workflow to create this record.')
        clean = self.with_context({}, allowed_company_ids=self.env.companies.ids, lang=self.env.lang)
        records = super(Record, clean).create(vals_list)
        records._validate()
        return records.with_env(self.env)

    def _validate(self):
        for row in self:
            require(row.company_id in self.env.companies, 'Select an enabled institution.')

    def write(self, vals):
        self.check_access('write')
        if vals.keys() - set(self._editable.split()):
            raise AccessError('Protected information. Use a workflow action.')
        self._lock()
        self._before_edit(vals)
        result = super().write(vals)
        self._validate()
        return result

    def _before_edit(self, vals):
        pass

    def unlink(self):
        raise AccessError('Preserve college history. Archive or withdraw instead.')

    def copy(self, default=None):
        raise AccessError('Create a new record from the appropriate menu.')

    def _new(self, model, **vals):
        self.ensure_one()
        target = self.env['gt.cu.' + model].sudo().with_context({}, allowed_company_ids=[self.company_id.id], tracking_disable=True)
        return super(Record, target).create(dict(vals, company_id=self.company_id.id))

    def _put(self, **vals):
        return super(Record, self.sudo()).write(vals)

    def _audit(self, reason, before, after):
        require(reason and reason.strip(), 'Enter a reason.')
        self._new('audit.event', source='%s,%s' % (self._name, self.id),
                  actor_id=self.env.uid, reason=reason, before=str(before), after=str(after))

    def _open(self):
        return dict(type='ir.actions.act_window', res_model=self._name, res_id=self.id,
                    views=[(False, 'form')], target='current', name=self._description)


class Event(models.Model):
    _name = 'gt.cu.audit.event'
    _inherit = 'gt.cu.record'
    _description = 'College audit event'
    _rec_name = 'source'
    _order = 'id desc'
    source = fields.Char(required=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    reason = fields.Text(required=True)
    before = fields.Text()
    after = fields.Text()


class Master(models.AbstractModel):
    _name = 'gt.cu.master'
    _inherit = 'gt.cu.record'
    _description = 'College configuration'
    _inputs = 'name code'
    _editable = 'name code active'
    name = fields.Char(required=True)
    code = fields.Char(required=True)
    active = fields.Boolean(default=True)
    state = fields.Selection([('draft', 'Draft'), ('active', 'Activated')], default='draft', required=True)
    _unique_code = models.Constraint('UNIQUE(company_id,code)', 'Code must be unique within this institution.')

    def _validate(self):
        super()._validate()
        for r in self:
            require(r.code.strip().upper() == r.code and r.code.strip() and r.name.strip(),
                    'Enter a name and an uppercase code without surrounding spaces.')

    def _before_edit(self, vals):
        for r in self:
            require(r.state == 'draft' or vals.keys() <= {'active'}, 'Activated configuration is frozen.')

    def action_activate(self):
        self._authorize('registrar')
        self._lock()
        self._validate()
        require(self.active and self.state == 'draft', 'Choose an active draft.')
        for f in self._fields.values():
            if f.type == 'many2one' and (f.comodel_name or '').startswith('gt.cu.') and self[f.name]:
                require(self[f.name].state == 'active' and self[f.name].active,
                        'Activate the linked %s first.' % f.string)
        self._put(state='active')
        self._audit('Activated', 'draft', 'active')


class Department(models.Model):
    _name = 'gt.cu.department'
    _inherit = 'gt.cu.master'
    _description = 'Department'


class Program(models.Model):
    _name = 'gt.cu.program'
    _inherit = 'gt.cu.master'
    _description = 'Program'
    _inputs = Master._inputs + ' department_id'
    _editable = _inputs + ' active'
    department_id = link('department')

    def _validate(self):
        super()._validate()
        # Serialize new links and restorations against department archiving.
        for dept in self.filtered('active').department_id.sorted('id'):
            dept.check_access('read')
            dept._lock()
            dept._operational()


class Window(models.AbstractModel):
    _name = 'gt.cu.window'
    _inherit = 'gt.cu.master'
    _description = 'Dated academic window'
    _inputs = Master._inputs + ' start_date end_date'
    _editable = _inputs + ' active'
    start_date = fields.Date(required=True)
    end_date = fields.Date(required=True)

    def _validate(self):
        super()._validate()
        for r in self:
            require(r.start_date <= r.end_date, 'End date must be on or after start date.')

    def _is_open(self):
        return self.active and self.state == 'active' and self.start_date <= fields.Date.today() <= self.end_date


class Term(models.Model):
    _name = 'gt.cu.term'
    _inherit = 'gt.cu.window'
    _description = 'Academic term'
    _inputs = Window._inputs + ' credit_limit'
    _editable = _inputs + ' active'
    credit_limit = fields.Integer(default=24, required=True)
    _limit = models.Constraint('CHECK(credit_limit>0)', 'Use a positive credit limit.')


class Subject(models.Model):
    _name = 'gt.cu.subject'
    _inherit = 'gt.cu.master'
    _description = 'Subject'
    _inputs = Master._inputs + ' credits'
    _editable = _inputs + ' active'
    credits = fields.Integer(required=True)
    _credits = models.Constraint('CHECK(credits>0)', 'Credits must be positive.')


class Curriculum(models.Model):
    _name = 'gt.cu.curriculum.line'
    _inherit = 'gt.cu.master'
    _description = 'Curriculum line'
    _inputs = Master._inputs + ' program_id version semester subject_id prerequisite_id elective_group allowed_count'
    _editable = _inputs + ' active'
    program_id = link('program')
    version = fields.Char(required=True)
    semester = fields.Integer(required=True, default=1)
    subject_id = link('subject')
    prerequisite_id = link('subject', required=False)
    elective_group = fields.Char()
    allowed_count = fields.Integer()
    _subject = models.Constraint('UNIQUE(program_id,version,subject_id)', 'Subject already in this curriculum.')
    _semester = models.Constraint('CHECK(semester>0)', 'Semester must be positive.')

    def _validate(self):
        super()._validate()
        for r in self:
            require(r.version.strip() and r.subject_id != r.prerequisite_id, 'Check version and prerequisite.')
            require(r.allowed_count > 0 if r.elective_group else r.allowed_count == 0,
                    'Set a positive count only for elective groups.')


class Offering(models.Model):
    _name = 'gt.cu.offering'
    _inherit = 'gt.cu.master'
    _description = 'Subject offering'
    _inputs = Master._inputs + ' line_id term_id faculty_id capacity'
    _editable = _inputs + ' active'
    line_id = link('curriculum.line')
    term_id = link('term')
    faculty_id = fields.Many2one('res.users', required=True, check_company=True, ondelete='restrict')
    capacity = fields.Integer(required=True)
    _capacity = models.Constraint('CHECK(capacity>0)', 'Capacity must be positive.')

    def _validate(self):
        super()._validate()
        for r in self:
            require(r.faculty_id.active and 'faculty' in self.env['gt.cu.assignment'].with_user(
                r.faculty_id).with_context(allowed_company_ids=[r.company_id.id])._current().mapped('role'),
                    'Assign an active College Faculty user.')

