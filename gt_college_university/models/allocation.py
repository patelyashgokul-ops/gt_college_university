from datetime import timedelta
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.fields import Domain

from . import roles
from .faculty import headed
from .foundation import Record, link, require
from .history import atomic, required_reason
from .subject import REQUIREMENTS

LIVE = ('confirmed', 'superseded')
DAY = timedelta(days=1)


def credits(values):
    return float(sum(Decimal(str(v)) for v in values))


def bounds(lines, count):
    values = sorted(lines.mapped('credits'))
    return credits(values[:count]), credits(values[-count:])


def reason_for(row, text):
    reason = required_reason(row, text)
    require(len(reason.split()) >= 2 and len(reason) >= 8, row.env._("Explain the reason in a short phrase."))
    return reason


class Allocation(models.Model):
    _name = 'gt.cu.allocation'
    _inherit = ['gt.cu.record', 'gt.cu.history.source']
    _description = 'Semester Subject Allocation'
    _order = 'id desc'
    _editable = 'date_from date_to remarks line_ids group_ids'
    _inputs = _editable + ' name semester_id hod_id version previous_id revision_reason'

    name = fields.Char('Allocation Reference', required=True, readonly=True)
    semester_id = link('semester', index=True)
    batch_id = fields.Many2one(related='semester_id.batch_id', store=True, index=True)
    department_id = fields.Many2one(related='semester_id.department_id', store=True, index=True)
    program_id = fields.Many2one(related='semester_id.program_id', store=True, index=True)
    year_id = fields.Many2one(related='semester_id.year_id', store=True, index=True, string='Academic Year')
    hod_id = fields.Many2one('res.users', string='Responsible HOD', readonly=True, ondelete='restrict')
    date_from = fields.Date('Effective From', required=True)
    date_to = fields.Date('Effective To', required=True)
    version = fields.Integer('Curriculum Version', readonly=True)
    previous_id = link('allocation', required=False, readonly=True, index=True)
    revision_ids = fields.One2many('gt.cu.allocation', 'previous_id', readonly=True)
    revision_reason = fields.Text(readonly=True)
    cancel_reason = fields.Text(readonly=True)
    remarks = fields.Text()
    confirmed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    confirmed_on = fields.Datetime(readonly=True)
    active = fields.Boolean(default=True, readonly=True)
    status = fields.Selection([('draft', 'Draft'), ('confirmed', 'Confirmed'), ('superseded', 'Superseded'),
                               ('cancelled', 'Cancelled')], default='draft', required=True, readonly=True, index=True)
    group_ids = fields.One2many('gt.cu.elective', 'allocation_id', string='Elective Groups')
    line_ids = fields.One2many('gt.cu.allocation.line', 'allocation_id', string='Subjects')
    period_ids = fields.One2many('gt.cu.responsibility', 'allocation_id', readonly=True)
    offered = fields.Integer('Offered Subjects', compute='_stats', store=True)
    compulsory = fields.Integer('Compulsory Subjects', compute='_stats', store=True)
    electives = fields.Integer('Elective Subjects', compute='_stats', store=True)
    groups_count = fields.Integer('Group Count', compute='_stats', store=True)
    required_electives = fields.Integer('Required Electives', compute='_stats', store=True)
    required_count = fields.Integer('Required Subjects', compute='_stats', store=True)
    assigned = fields.Integer('Assigned Faculty', compute='_assigned')
    missing = fields.Integer('Unassigned Subjects', compute='_stats_stored', store=True)
    offered_credits = fields.Float(compute='_stats', digits=(14, 2), store=True)
    compulsory_credits = fields.Float(compute='_stats', digits=(14, 2), store=True)
    minimum = fields.Float('Minimum Selectable Credits', compute='_stats', digits=(14, 2), store=True)
    maximum = fields.Float('Maximum Selectable Credits', compute='_stats', digits=(14, 2), store=True)
    my_department = fields.Boolean(compute='_mine', search='_search_mine')
    contents = fields.Text(compute='_contents')
    _reference = models.Constraint('UNIQUE(company_id,name)', 'Allocation reference already exists.')
    _version = models.Constraint('UNIQUE(semester_id,version)', 'This curriculum version already exists.')
    _dates = models.Constraint('CHECK(date_from <= date_to)', 'Check the effective dates.')

    @api.depends_context('uid', 'company')
    def _mine(self):
        heads = headed(self.env)
        for a in self:
            a.my_department = a.department_id in heads

    def _search_mine(self, operator, value):
        return Domain('department_id', 'in', headed(self.env).ids) if operator == 'in' else NotImplemented

    @api.depends('line_ids.assignment_id')
    def _stats_stored(self):
        for a in self:
            a.missing = len(a.line_ids.filtered(lambda l: not l.assignment_id))

    @api.depends('line_ids.credits', 'line_ids.requirement', 'line_ids.group_id', 'group_ids.required_count')
    def _stats(self):
        for a in self:
            lines = a.line_ids
            mandatory = a._mandatory()
            a.offered = len(lines)
            a.compulsory = len(mandatory)
            a.electives = len(lines - mandatory)
            a.groups_count = len(a.group_ids)
            a.required_electives = sum(a.group_ids.mapped('required_count'))
            a.required_count = a.compulsory + a.required_electives
            a.offered_credits = credits(lines.mapped('credits'))
            a.compulsory_credits = credits(mandatory.mapped('credits'))
            ranges = [bounds(lines.filtered(lambda l: l.group_id == g), g.required_count) for g in a.group_ids]
            if any(len(lines.filtered(lambda l: l.group_id == g)) < g.required_count for g in a.group_ids):
                a.minimum = a.maximum = 0
                continue
            a.minimum = credits([a.compulsory_credits] + [v[0] for v in ranges])
            a.maximum = credits([a.compulsory_credits] + [v[1] for v in ranges])

    @api.depends('line_ids.faculty_id')
    def _assigned(self):
        for a in self:
            a.assigned = len(a.line_ids.faculty_id)

    def _mandatory(self):
        return self.line_ids.filtered(lambda l: l.requirement == 'compulsory')

    def _selected_credits(self, line_ids):
        self.ensure_one()
        self.check_access('read')
        chosen = self.line_ids.filtered(lambda l: l.id in line_ids)
        require(len(chosen) == len(line_ids) and self._mandatory() <= chosen,
                self.env._("Include all compulsory subjects and only distinct options from this curriculum."))
        for group in self.group_ids:
            group._check_selection(chosen)
        return credits(chosen.mapped('credits'))

    @api.model
    def _applicable(self, semester, on):
        return self.search([('semester_id', '=', semester.id), ('status', 'in', LIVE),
                            ('date_from', '<=', on), ('date_to', '>=', on)], limit=1)

    def _versions(self):
        self.ensure_one()
        self.check_access('read')
        return self.search([('semester_id', '=', self.semester_id.id)], order='version desc')

    @api.onchange('semester_id')
    def _semester(self):
        term = self.semester_id
        self.date_from = term.teaching_start or term.start_date
        self.date_to = term.teaching_end or term.end_date

    def _guard(self, state=None):
        self.ensure_one()
        self.check_access('write')
        self.semester_id._lock()
        self._lock()
        if self.company_id != self.env.company or self.department_id not in headed(self.env):
            raise AccessError(self.env._("Only the current department head can manage this allocation."))
        if state:
            require(self.status == state, self.env._("Check the allocation status. Use a revision for confirmed curricula."))

    def _validate(self):
        super()._validate()
        for a in self:
            s = a.semester_id
            require(s.company_id == a.company_id == a.env.company and a.company_id.active and
                    s.active and s.status == 'open' and s.batch_id.active and s.batch_id.status == 'active'
                    and s.year_id.active and s.year_id.status == 'open' and s.program_id.active
                    and s.program_id.state == 'active' and s.department_id.active and s.department_id.state == 'active',
                    self.env._("Select an open semester and year with an active batch, program and department."))
            require((s.teaching_start or s.start_date) <= a.date_from <= a.date_to <= (s.teaching_end or s.end_date),
                    self.env._("Keep the effective period within the semester teaching dates."))
            for line in a.line_ids:
                line._dates_valid()

    def _reference_for(self, term):
        company = self.env.company
        seq = self.env['ir.sequence'].sudo().with_context({}, allowed_company_ids=company.ids)
        series = seq.search([('code', '=', self._name), ('company_id', '=', company.id)], limit=1)
        if not series:
            self.env.cr.execute('UPDATE res_company SET write_date=write_date WHERE id=%s', [company.id])
            series = seq.create(dict(name='Semester Allocation', company_id=company.id, code=self._name, padding=4))
        return f'ALLOC/{term.year_id.name}/{term.program_id.code}/{term.batch_id.code}/SEM{term.number:02}/{series.next_by_id()}'

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        records = self.browse()
        for vals in vals_list:
            if vals.keys() - set(self._editable.split()) - {'semester_id', 'company_id'}:
                raise AccessError(self.env._("Academic context and version are assigned automatically."))
            records |= self._prepare_draft(vals)
        return records

    def _prepare_draft(self, vals, previous=None, reason=None):
        term = self.env['gt.cu.semester'].browse(vals.get('semester_id'))
        require(term.exists(), self.env._("Select a semester."))
        term.check_access('read')
        term._lock()
        if term.department_id not in headed(self.env) or term.company_id != self.env.company:
            raise AccessError(self.env._("You do not head this semester's department."))
        latest = self.search([('semester_id', '=', term.id)], order='version desc', limit=1)
        data = dict(vals, name=self._reference_for(term), hod_id=self.env.uid, version=latest.version + 1,
                    previous_id=previous.id if previous else False, revision_reason=reason)
        data.setdefault('date_from', term.teaching_start or term.start_date)
        data.setdefault('date_to', term.teaching_end or term.end_date)
        require(data['date_from'] and data['date_to'] and
                fields.Date.to_date(data['date_from']) <= fields.Date.to_date(data['date_to']),
                self.env._("Check the allocation start and end dates."))
        row = super().create(data)
        row._event('allocation_revision' if previous else 'created', {}, reason)
        return row

    @atomic
    def write(self, vals):
        for a in self.sorted('id'):
            a._guard('draft')
            start, end = vals.get('date_from', a.date_from), vals.get('date_to', a.date_to)
            require(start and end and fields.Date.to_date(start) <= fields.Date.to_date(end),
                    self.env._("Check the allocation start and end dates."))
        return super().write(vals)

    @api.depends('group_ids.code', 'group_ids.required_count', 'group_ids.name', 'line_ids.assignment_id',
                 'line_ids.group_id', 'line_ids.requirement', 'line_ids.revision_id', 'line_ids.date_from', 'line_ids.date_to')
    def _contents(self):
        for a in self:
            groups = [f'{g.code} {g.name} × {g.required_count}' for g in a.group_ids]
            lines = [f'{l.code} {l.name} v{l.version} {l.credits} {l.requirement} {l.group_id.code or ""} '
                     f'{l.assignment_id.faculty_id.name or "-"} {l.assignment_id.name or ""} {l.date_from}–{l.date_to}'
                     for l in a.line_ids]
            a.contents = '\n'.join(groups + lines)

    def _event(self, action, before, reason=None, effective=None):
        self.sudo()._record_event(action, before, reason=reason, effective=effective or self.date_from,
                                  version=str(self.version), reference=self.name, role='Head of Department')

    def _eligible(self, start, end):
        if (not self or not self.semester_id or not start or not end or start > end
                or not self.env['gt.cu.teaching'].has_access('read')):
            return self.env['gt.cu.teaching']
        term = self.semester_id
        users = self.env['gt.cu.faculty']._eligible_users()
        grants = self.env['gt.cu.assignment'].sudo().search([
            ('company_id', '=', self.env.company.id), ('user_id', 'in', users.ids),
            ('role', '=', 'faculty'), ('status', '=', 'active'),
            '|', ('date_to', '=', False), ('date_to', '>=', end)])
        return self.env['gt.cu.teaching'].search([
            ('company_id', '=', self.env.company.id), ('department_id', '=', term.department_id.id),
            ('program_id', '=', term.program_id.id), ('batch_id', '=', term.batch_id.id),
            ('year_id', '=', term.year_id.id), ('semester_id', 'in', [False, term.id]),
            ('cancelled', '=', False), ('date_from', '<=', start), ('date_to', '>=', end),
            ('faculty_id.active', '=', True), ('faculty_id.status', '=', 'active'),
            ('faculty_id.department_id', '=', term.department_id.id),
            ('user_id', 'in', grants.user_id.ids),
            '|', ('faculty_id.joining_date', '=', False), ('faculty_id.joining_date', '<=', start)
        ]).filtered(lambda t: t.user_id == t.faculty_id.user_id and t.user_id != self.env.user)

    def _ready(self):
        self._validate()
        require(self.date_to >= roles.utc_today(), self.env._("The allocation period has ended."))
        require(self.line_ids, self.env._("Add at least one subject."))
        for group in self.group_ids:
            group._capacity()
        self.line_ids._validate()
        for line in self.line_ids:
            require(line.assignment_id, self.env._("Assign a faculty member to %s before confirmation.", line.name))
            require(line.version == line.subject_id.version, self.env._("Refresh the approved version of %s.", line.code))
        prev = self.previous_id
        if prev:
            require(prev.status == 'confirmed' and prev.date_from < self.date_from <= prev.date_to
                    and self.date_to == prev.date_to and self.date_from >= roles.utc_today(),
                    self.env._("Start the revision after the original start, no earlier than today, through the same end date."))
        conflict = self.search_count([('semester_id', '=', self.semester_id.id), ('status', 'in', LIVE),
                                      ('id', 'not in', prev.ids), ('date_from', '<=', self.date_to),
                                      ('date_to', '>=', self.date_from)], limit=1)
        require(not conflict, self.env._("This semester already has a confirmed allocation for this period."))

    def action_validate(self):
        self._guard('draft')
        self._ready()
        return dict(type='ir.actions.client', tag='display_notification',
                    params=dict(message=self.env._("Allocation is ready to confirm."), type='success'))

    @atomic
    def action_confirm(self):
        self._guard()
        if self.status == 'confirmed':
            return True
        require(self.status == 'draft', self.env._("Only drafts can be confirmed."))
        self.line_ids.subject_id._lock()
        self.line_ids.assignment_id._lock()
        self.line_ids.assignment_id.faculty_id._lock()
        self._ready()
        before = self.sudo()._snapshot()
        prev = self.previous_id
        if prev:
            old = prev.sudo()._snapshot()
            prev._check_dependencies(self.date_from)
            prev._put(status='superseded', date_to=self.date_from - DAY)
            prev._event('superseded', old, self.revision_reason, self.date_from)
        self._put(status='confirmed', confirmed_by=self.env.uid, confirmed_on=fields.Datetime.now(), hod_id=self.env.uid)
        for line in self.line_ids:
            line._period(line.assignment_id, line.date_from)
        self._event('allocation_confirmed', before)
        return True

    def _check_dependencies(self, start):
        # Future registration and assessment modules must extend this guard.
        require(not self.revision_ids.filtered(lambda a: a.status == 'confirmed' and a.date_to >= start),
                self.env._("Review the dependent curriculum revision first."))

    @atomic
    def _revise(self, start, reason):
        self._guard('confirmed')
        reason = reason_for(self, reason)
        require(max(roles.utc_today(), self.date_from + DAY) <= start <= self.date_to,
                self.env._("Choose a remaining date after the original start."))
        draft = self._prepare_draft(dict(semester_id=self.semester_id.id, date_from=start, date_to=self.date_to,
                                         remarks=self.remarks), self, reason)
        groups = {g.id: self.env['gt.cu.elective'].create(dict(allocation_id=draft.id, name=g.name, code=g.code,
                   required_count=g.required_count, description=g.description, sequence=g.sequence)) for g in self.group_ids}
        for l in self.line_ids:
            if l.date_to < start:
                continue
            draft.env['gt.cu.allocation.line'].create(dict(
                allocation_id=draft.id, subject_id=l.subject_id.id, requirement=l.requirement,
                group_id=groups[l.group_id.id].id if l.group_id else False, sequence=l.sequence, remarks=l.remarks,
                date_from=max(start, l.date_from), date_to=l.date_to,
                assignment_id=l.assignment_id.id if l.assignment_id in draft._eligible(max(start, l.date_from), l.date_to) else False))
        return draft._open()

    @atomic
    def _cancel(self, reason):
        self._guard()
        reason = reason_for(self, reason)
        require(self.status in ('draft', 'confirmed'), self.env._("Only drafts and confirmed allocations can be cancelled."))
        self._check_dependencies(self.date_from)
        require(self.status == 'draft' or not self.previous_id,
                self.env._("A confirmed replacement has shortened its predecessor. Create another revision instead."))
        before = self.sudo()._snapshot()
        self._put(status='cancelled', cancel_reason=reason)
        self._event('cancelled', before, reason)

    def _wizard(self, operation):
        self._guard('confirmed' if operation != 'cancel' else None)
        titles = {'faculty': self.env._("Change Faculty"), 'revision': self.env._("Create Revision"),
                  'cancel': self.env._("Cancel Allocation")}
        return dict(name=titles[operation], type='ir.actions.act_window', res_model='gt.cu.allocation.change', target='new',
                    views=[(False, 'form')], context=dict(default_allocation_id=self.id, default_operation=operation))

    def action_revision(self):
        return self._wizard('revision')

    def action_cancel(self):
        return self._wizard('cancel')

    def action_change(self):
        return self._wizard('faculty')



class Component(models.AbstractModel):
    _name = 'gt.cu.allocation.component'
    _inherit = 'gt.cu.record'
    _description = 'Curriculum Component'
    _order = 'sequence, id'

    allocation_id = fields.Many2one('gt.cu.allocation', required=True, check_company=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    status = fields.Selection(related='allocation_id.status')
    semester_id = fields.Many2one(related='allocation_id.semester_id')
    department_id = fields.Many2one(related='allocation_id.department_id')
    batch_id = fields.Many2one(related='allocation_id.batch_id')
    program_id = fields.Many2one(related='allocation_id.program_id')
    year_id = fields.Many2one(related='allocation_id.year_id')

    def _prepare(self, parent, vals):
        return vals

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        rows = self.browse()
        for vals in vals_list:
            a = self.env['gt.cu.allocation'].browse(vals.get('allocation_id'))
            require(a.exists(), self.env._("Save the semester allocation first."))
            a._guard('draft')
            before = a.sudo()._snapshot()
            row = super().create(self._prepare(a, dict(vals)))
            a._event('group_added' if self._name == 'gt.cu.elective' else 'subject_added', before)
            if self._name == 'gt.cu.allocation.line' and row.assignment_id:
                a._event('faculty_mapped', before)
            rows |= row
        return rows

    @atomic
    def write(self, vals):
        self.check_access('write')
        for row in self:
            a = row.allocation_id
            a._guard('draft')
            before = a.sudo()._snapshot()
            super(Component, row).write(row._prepare(a, dict(vals)))
            action = ('faculty_mapped' if 'assignment_id' in vals else
                      'group_changed' if 'required_count' in vals else 'updated')
            if before != a.sudo()._snapshot():
                a._event(action, before)
        return True

    @atomic
    def unlink(self):
        self.check_access('unlink')
        for row in self:
            a = row.allocation_id
            a._guard('draft')
            before = a.sudo()._snapshot()
            group = self._name == 'gt.cu.elective'
            if group:
                require(not row.line_ids, self.env._("Remove or move the group's options first."))
            super(Record, row).unlink()
            a._event('updated' if group else 'subject_removed', before)
        return True


class Elective(models.Model):
    _name = 'gt.cu.elective'
    _inherit = 'gt.cu.allocation.component'
    _description = 'Elective Group'
    _editable = 'sequence name code required_count description'
    _inputs = _editable + ' allocation_id'

    name = fields.Char(required=True)
    code = fields.Char(required=True)
    rule = fields.Selection([('exact', 'Exactly')], default='exact', readonly=True, required=True)
    required_count = fields.Integer('Select Exactly', required=True, default=1)
    description = fields.Text()
    line_ids = fields.One2many('gt.cu.allocation.line', 'group_id')
    available = fields.Integer(compute='_range')
    minimum = fields.Float(compute='_range', digits=(14, 2))
    maximum = fields.Float(compute='_range', digits=(14, 2))
    _code = models.Constraint('UNIQUE(allocation_id,code)', 'Group codes must be unique per allocation.')
    _positive = models.Constraint('CHECK(required_count > 0)', 'Select a positive number of subjects.')

    def _prepare(self, parent, vals):
        if 'required_count' in vals:
            n = vals['required_count']
            if isinstance(n, str) and n.isascii() and n.isdigit() and len(n) <= 9:
                vals['required_count'] = n = int(n)
            require(type(n) is int and 0 < n < 2**31, self.env._("Enter a positive integer for the selection count."))
        if 'code' in vals:
            vals['code'] = (vals['code'] or '').strip().upper()
            require(vals['code'] and not (parent.group_ids - self).filtered(lambda g: g.code == vals['code']),
                    self.env._("Enter a unique group code."))
        if 'name' in vals:
            require((vals['name'] or '').strip(), self.env._("Enter a group name."))
        return vals

    @api.depends('line_ids.credits', 'required_count')
    def _range(self):
        for g in self:
            g.available = len(g.line_ids)
            g.minimum, g.maximum = bounds(g.line_ids, g.required_count) if g.available >= g.required_count else (0, 0)

    def _capacity(self):
        require(self.available >= self.required_count,
                self.env._("%s requires %s selections. Available subjects: %s.", self.name, self.required_count, self.available))

    def _check_selection(self, chosen):
        self._capacity()
        require(len(self.line_ids & chosen) == self.required_count,
                self.env._("Select exactly %s subjects from %s.", self.required_count, self.name))


class AllocationLine(models.Model):
    _name = 'gt.cu.allocation.line'
    _inherit = 'gt.cu.allocation.component'
    _description = 'Allocated Subject'
    _editable = 'sequence subject_id requirement group_id assignment_id date_from date_to remarks revision_id'
    _inputs = _editable + ' allocation_id'

    subject_id = link('subject', index=True)
    revision_id = link('subject.revision', string='Approved Version', readonly=True)
    code = fields.Char(related='revision_id.code', store=True, index=True)
    name = fields.Char(related='revision_id.name', store=True)
    version = fields.Integer(related='revision_id.version')
    subject_type = fields.Selection(related='revision_id.subject_type')
    credits = fields.Float(related='revision_id.credits', store=True)
    requirement = fields.Selection(REQUIREMENTS, required=True, default='compulsory')
    group_id = link('elective', required=False, index=True, string='Elective Group')
    assignment_id = link('teaching', required=False, index=True, string='Faculty Assignment')
    eligible_ids = fields.Many2many('gt.cu.teaching', compute='_options')
    faculty_id = fields.Many2one('gt.cu.faculty', compute='_faculty', compute_sudo=True, string='Primary Faculty')
    date_from = fields.Date('Teaching Start', required=True)
    date_to = fields.Date('Teaching End', required=True)
    remarks = fields.Text()
    period_ids = fields.One2many('gt.cu.responsibility', 'line_id')
    _unique = models.Constraint('UNIQUE(allocation_id,subject_id)', 'This subject is already allocated.')
    _dates = models.Constraint('CHECK(date_from <= date_to)', 'Check the teaching dates.')

    @api.depends('assignment_id', 'period_ids.date_to', 'period_ids.assignment_id')
    def _faculty(self):
        today = roles.utc_today()
        for line in self:
            period = line.period_ids.filtered(lambda p: p.date_from <= today <= p.date_to)
            line.faculty_id = (period.assignment_id or line.assignment_id).faculty_id

    @api.depends('date_from', 'date_to', 'allocation_id.semester_id')
    def _options(self):
        for line in self:
            line.eligible_ids = line.allocation_id._eligible(line.date_from, line.date_to)

    @api.onchange('subject_id')
    def _subject(self):
        if self.subject_id:
            self.revision_id = self.subject_id.revision_ids[:1]
            self.requirement = self.subject_id.requirement
            self.date_from = self.date_from or self.allocation_id.date_from
            self.date_to = self.date_to or self.allocation_id.date_to

    def _prepare(self, parent, vals):
        if 'revision_id' in vals:
            raise AccessError(self.env._("The approved subject version is assigned automatically."))
        if 'subject_id' in vals or not self:
            subject = self.env['gt.cu.subject'].browse(vals.get('subject_id'))
            require(subject.exists(), self.env._("Choose an approved subject."))
            subject.check_access('read')
            require(subject.active and subject.state == 'active' and subject.revision_ids,
                    self.env._("Choose an active subject with an approved version."))
            require(subject not in (parent.line_ids - self).subject_id,
                    self.env._("%s has already been allocated to this semester.", subject.code))
            vals['revision_id'] = subject.revision_ids[:1].id
            vals.setdefault('requirement', subject.requirement)
        if not self:
            vals.setdefault('date_from', parent.date_from)
            vals.setdefault('date_to', parent.date_to)
        start = vals.get('date_from') if 'date_from' in vals else self.date_from
        end = vals.get('date_to') if 'date_to' in vals else self.date_to
        require(start and end and fields.Date.to_date(start) <= fields.Date.to_date(end),
                self.env._("Check the teaching start and end dates."))
        return vals

    def _dates_valid(self):
        a = self.allocation_id
        require(a.date_from <= self.date_from <= self.date_to <= a.date_to,
                self.env._("Keep teaching dates within the allocation period."))

    def _validate(self):
        super()._validate()
        eligible = {}
        for l in self:
            a, s = l.allocation_id, l.subject_id
            l._dates_valid()
            require(s.active and s.state == 'active' and s.department_id == a.department_id
                    and s.company_id == a.company_id and (not s.year_id or s.year_id == a.year_id)
                    and l.revision_id.subject_id == s, self.env._("Choose an approved subject for this department and year."))
            require(bool(l.group_id) == (l.requirement == 'elective') and
                    (not l.group_id or l.group_id.allocation_id == a),
                    self.env._("Only electives must belong to a group from this allocation."))
            if l.assignment_id:
                key = a.id, l.date_from, l.date_to
                if key not in eligible:
                    eligible[key] = a._eligible(l.date_from, l.date_to)
                require(l.assignment_id in eligible[key],
                        self.env._("The assignment must authorize this batch and cover the teaching period for %s.", l.code))

    def _period(self, assignment, start, reason=None):
        self._new('responsibility', allocation_id=self.allocation_id.id, line_id=self.id,
                  assignment_id=assignment.id, date_from=start, date_to=self.date_to, reason=reason,
                  changed_by=self.env.uid)

    @atomic
    def _change(self, assignment, start, reason):
        a = self.allocation_id
        a._guard('confirmed')
        reason = reason_for(self, reason)
        last = max(self.period_ids, key=lambda period: period.date_from)
        require(last.date_from < start <= self.date_to and start >= roles.utc_today(),
                self.env._("Choose a remaining date after the last assignment began, no earlier than today."))
        assignment.check_access('read')
        assignment._lock()
        require(assignment in a._eligible(start, self.date_to) and assignment.faculty_id != last.assignment_id.faculty_id,
                self.env._("Select a different eligible professor for the full remaining period."))
        a._check_dependencies(start)
        before = a.sudo()._snapshot()
        last._put(date_to=start - DAY)
        self._period(assignment, start, reason)
        self._put(assignment_id=assignment.id)
        a._event('faculty_changed', before, reason, start)

    def _can_teach(self):
        self.ensure_one()
        periods = self.env['gt.cu.responsibility']
        if 'faculty' not in self.env['gt.cu.assignment']._current().mapped('role'):
            return False
        period = periods.search([('line_id', '=', self.id), ('id', 'in', periods._personal_ids())], limit=1)
        if not period:
            return False
        a = period.sudo().allocation_id
        return period.assignment_id == self.env['gt.cu.teaching']._eligible_for(
            period.assignment_id.faculty_id, a.department_id, a.program_id, a.year_id, a.batch_id, a.semester_id)


class Responsibility(models.Model):
    _name = 'gt.cu.responsibility'
    _inherit = 'gt.cu.record'
    _description = 'Subject Teaching Period'
    _order = 'date_from desc, id desc'
    _rec_name = 'name'

    allocation_id = link('allocation', index=True)
    line_id = link('allocation.line', index=True)
    assignment_id = link('teaching', index=True)
    faculty_id = fields.Many2one(related='assignment_id.faculty_id', store=True, index=True)
    code = fields.Char(related='line_id.code')
    name = fields.Char(related='line_id.name')
    credits = fields.Float(related='line_id.credits')
    program = fields.Char(string='Program', related='allocation_id.program_id.name')
    batch = fields.Char(string='Batch', related='allocation_id.batch_id.name')
    semester = fields.Char(string='Semester', related='allocation_id.semester_id.name')
    year = fields.Char(string='Year', related='allocation_id.year_id.name')
    date_from = fields.Date(required=True)
    date_to = fields.Date(required=True)
    status = fields.Selection(related='assignment_id.status')
    reason = fields.Text(groups='gt_college_university.group_hod,gt_college_university.group_registrar')
    changed_by = fields.Many2one('res.users', ondelete='restrict')
    _unique = models.Constraint('UNIQUE(line_id,date_from)', 'This teaching period already exists.')
    _dates = models.Constraint('CHECK(date_from <= date_to)', 'Check the responsibility dates.')

    @api.model
    def _personal_ids(self):
        return self.sudo().search([('company_id', '=', self.env.company.id), *self._personal()]).ids

    @api.model
    def _personal(self):
        today = roles.utc_today()
        return [('assignment_id.user_id', '=', self.env.uid), ('assignment_id.status', '=', 'active'),
                ('date_from', '<=', today), ('date_to', '>=', today),
                ('allocation_id.status', 'in', LIVE), ('allocation_id.date_from', '<=', today),
                ('allocation_id.date_to', '>=', today), ('allocation_id.semester_id.status', '=', 'open'),
                ('allocation_id.semester_id.active', '=', True)]


class AllocationChange(models.TransientModel):
    _name = 'gt.cu.allocation.change'
    _description = 'Change Curriculum'

    allocation_id = link('allocation')
    operation = fields.Selection([('faculty', 'Change Faculty'), ('revision', 'Create Revision'),
                                  ('cancel', 'Cancel Allocation')], required=True)
    line_id = link('allocation.line', required=False, string='Subject')
    existing_id = fields.Many2one(related='line_id.assignment_id.faculty_id', compute_sudo=False,
                                  string='Existing Faculty')
    actor_id = fields.Many2one('res.users', string='Changed By', compute='_actor')
    change_date = fields.Datetime('Change Date', compute='_actor')

    @api.depends_context('uid')
    def _actor(self):
        for row in self:
            row.actor_id = self.env.user
            row.change_date = fields.Datetime.now()

    assignment_id = link('teaching', required=False, string='New Faculty Assignment')
    eligible_ids = fields.Many2many('gt.cu.teaching', compute='_options')
    effective = fields.Date(default=roles.utc_today)
    reason = fields.Text(required=True)

    @api.depends('line_id', 'effective', 'allocation_id')
    def _options(self):
        for w in self:
            w.eligible_ids = w.allocation_id._eligible(w.effective, w.line_id.date_to).filtered(
                lambda t: t.faculty_id != w.existing_id)

    def action_apply(self):
        self.ensure_one()
        self.check_access('write')
        a = self.allocation_id
        if self.operation == 'cancel':
            a._cancel(self.reason)
        else:
            require(self.effective, self.env._("Choose an effective date."))
            if self.operation == 'revision':
                return a._revise(self.effective, self.reason)
            require(self.line_id and self.line_id.allocation_id == a and self.assignment_id,
                    self.env._("Select an allocated subject and replacement assignment."))
            self.line_id._change(self.assignment_id, self.effective, self.reason)
        return a._open()

