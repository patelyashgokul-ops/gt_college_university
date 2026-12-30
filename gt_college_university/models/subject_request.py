from odoo import api, fields, models

from . import roles
from .foundation import link, require
from .history import atomic, required_reason

REG = 'gt_college_university.group_registrar'
STATES = [('draft', 'Draft'), ('submitted', 'Submitted'), ('returned', 'Returned'), ('approved', 'Approved')]


class Registration(models.Model):
    _inherit = 'gt.cu.registration'

    student_term_id = link('student.term', required=False, index=True)
    subject_id = link('subject', required=False)
    allocation_line_id = link('allocation.line', required=False)
    _term_subject = models.Constraint('UNIQUE(student_term_id, subject_id)', 'Already registered for this subject.')
    _registration_source = models.Constraint(
        'CHECK ((student_term_id IS NULL AND term_id IS NOT NULL AND line_id IS NOT NULL) OR '
        '(student_term_id IS NOT NULL AND subject_id IS NOT NULL AND allocation_line_id IS NOT NULL '
        'AND term_id IS NULL AND line_id IS NULL))', 'Select one registration source.')


class StudentTerm(models.Model):
    _inherit = 'gt.cu.student.term'

    request_ids = fields.One2many('gt.cu.subject.request', 'student_term_id', groups=REG)
    subject_ids = fields.One2many('gt.cu.registration', 'student_term_id', groups=REG)
    student_name = fields.Char('Student', related='enrollment_id.partner_id.name', groups=REG)
    registered = fields.Float(compute='_credits', groups=REG)
    earned = fields.Float(compute='_credits', groups=REG)
    selected = fields.Float(compute='_credits', groups=REG)
    stage = fields.Selection(STATES, compute='_credits', groups=REG)

    def _latest(self):
        return self.request_ids.sorted('version', reverse=True)[:1]

    def _current(self):
        return self.subject_ids.filtered(lambda r: r.state == 'confirmed')

    @api.depends('subject_ids.state', 'subject_ids.credits', 'subject_ids.award_ids.earned',
                 'subject_ids.award_ids.credits', 'request_ids.state', 'request_ids.selected')
    def _credits(self):
        for term in self:
            latest = term._latest()
            term.stage = latest.state
            term.selected = latest.selected
            term.registered = sum(term._current().mapped('credits'))
            term.earned = sum(term.subject_ids.award_ids.filtered('earned').mapped('credits'))

    def _allocation(self):
        return self.env['gt.cu.allocation']._applicable(self.semester_id, roles.utc_today())

    def _guard_selection(self):
        self.ensure_one()
        enrollment, semester = self.enrollment_id, self.semester_id
        enrollment._lock()
        self._lock()
        semester.batch_id._lock()
        semester._lock()
        enrollment._require_active()
        require(self.company_id == self.env.company and enrollment.batch_id == semester.batch_id
                and enrollment.program_id == semester.program_id, 'Check the assigned batch and semester.')
        require(semester.registration_availability() == 'open', 'Registration is closed for this semester.')
        allocation = self._allocation()
        require(allocation and allocation.line_ids, 'No available offerings for this semester.')
        allocation._lock()
        return allocation

    def _validate_choice(self, allocation, ids):
        policy = self.env['gt.cu.policy']
        day = roles.utc_today()
        policy._applicable(self.semester_id, day)._lock()
        result = policy._check_selection(self.semester_id, day, allocation, ids)
        require(result['valid'], result['message'])
        chosen = allocation.line_ids.filtered(lambda l: l.id in ids)
        removed = self._current().filtered(lambda r: r.subject_id not in chosen.subject_id)
        removed._lock()
        for row in removed:
            require(not row.award_ids and row._can_withdraw(),
                    f'Cannot remove {row.name} with marks, awards or exam history.')
        return result

    def _defaults(self, allocation):
        latest = self._latest()
        subjects = latest.line_ids.subject_id if latest else allocation._mandatory().subject_id
        return allocation.line_ids.filtered(lambda l: l.subject_id in subjects)

    @atomic
    def _choose(self, operation, ids, version):
        # Private entry point. Callers verify a Registrar grant or a matching portal binding.
        allocation = self._guard_selection()
        latest = self._latest()
        require(operation in ('draft', 'validate', 'submit', 'change'), 'Unknown selection action.')
        require(all(type(i) is int for i in ids) and len(ids) == len(set(ids)), 'Select each subject only once.')
        if (latest.state == 'submitted' and operation == 'submit' and version in (latest.version, latest.version - 1)
                and set(ids) == set(latest.line_ids.ids)):
            return latest
        require(version == (latest.version or 0), 'Selection changed. Refresh and review the latest version.')
        if operation == 'change':
            require(latest.state == 'approved', 'Only an approved selection can be changed.')
            ids = self._defaults(allocation).ids
        else:
            require(not latest or latest.state in ('draft', 'returned'), 'Request a change or await HOD review.')
        chosen = allocation.line_ids.filtered(lambda l: l.id in ids)
        require(len(chosen) == len(ids), 'Choose offerings from this semester only.')
        if operation in ('validate', 'submit'):
            result = self._validate_choice(allocation, ids)
            if operation == 'validate':
                return result
        values = dict(allocation_id=allocation.id, line_ids=[fields.Command.set(ids)],
                      selected=round(sum(chosen.mapped('credits')), 2),
                      state='submitted' if operation == 'submit' else 'draft')
        if latest.state == 'draft':
            latest._put(**values)
        else:
            latest = self._new('subject.request', student_term_id=self.id, version=version + 1,
                               name=f'{self.enrollment_id.name} / {self.name} / v{version + 1}', **values)
        if operation == 'submit':
            latest._put(submitted_by=self.env.uid, submitted_at=fields.Datetime.now())
        latest._audit('Subject selection ' + operation, version, latest.version)
        return latest

    def action_recalculate(self):
        self._authorize('registrar')
        self.invalidate_recordset(['registered', 'earned', 'selected', 'stage'])
        self.read(['registered', 'earned', 'selected', 'stage'])
        return dict(type='ir.actions.client', tag='reload')

    def action_select(self):
        self._authorize('registrar')
        term = self.sudo()
        allocation = term._guard_selection()
        latest = term._latest()
        return dict(type='ir.actions.act_window', name='Select Subjects', res_model='gt.cu.subject.pick',
                    views=[(False, 'form')], target='new', context=dict(
                        default_student_term_id=self.id, default_version=latest.version or 0,
                        default_line_ids=[fields.Command.set(term._defaults(allocation).ids)]))

    def action_change(self):
        self._authorize('registrar')
        self.sudo()._choose('change', [], self.sudo()._latest().version)
        return self.action_select()


class SubjectRequest(models.Model):
    _name = 'gt.cu.subject.request'
    _inherit = 'gt.cu.record'
    _description = 'Subject selection'
    _order = 'id desc'

    name = fields.Char(required=True)
    student_term_id = link('student.term', index=True)
    department_id = fields.Many2one(related='allocation_id.department_id', store=True)
    student_name = fields.Char('Student', related='student_term_id.enrollment_id.partner_id.name', store=True)
    allocation_id = link('allocation')
    line_ids = fields.Many2many('gt.cu.allocation.line', check_company=True)
    version = fields.Integer(required=True)
    selected = fields.Float('Selected credits')
    registered = fields.Float('Registered credits', compute='_totals', compute_sudo=True)
    earned = fields.Float('Earned credits', compute='_totals', compute_sudo=True)
    state = fields.Selection(STATES, required=True)
    submitted_by = fields.Many2one('res.users')
    submitted_at = fields.Datetime()
    reviewed_by = fields.Many2one('res.users')
    reviewed_at = fields.Datetime()
    reason = fields.Text('Return reason')
    snapshot = fields.Json()
    comparison = fields.Text(compute='_compare')
    _version = models.Constraint('UNIQUE(student_term_id,version)', 'Selection version already exists.')

    @api.depends('student_term_id.registered', 'student_term_id.earned')
    def _totals(self):
        for req in self:
            req.registered = req.student_term_id.registered
            req.earned = req.student_term_id.earned

    def _compare(self):
        for req in self:
            previous = req.sudo().student_term_id.request_ids.filtered(
                lambda r: r.version < req.version and r.state == 'approved').sorted('version')[-1:]
            old = set(previous.line_ids.mapped('code'))
            new = set(req.line_ids.mapped('code'))
            req.comparison = '\n'.join(label + ': ' + (', '.join(sorted(items)) or '—')
                                       for label, items in [('Retained', old & new), ('Added', new-old),
                                                            ('Removed', old-new)])

    def action_return(self):
        self._authorize('hod')
        return dict(type='ir.actions.act_window', name='Return selection', res_model='gt.cu.subject.return',
                    views=[(False, 'form')], target='new', context=dict(default_request_id=self.id))

    def action_approve(self):
        return self._review()

    @atomic
    def _review(self, reason=None):
        self._authorize('hod')
        req = self.sudo()
        term = req.student_term_id
        if req.state == 'approved' and reason is None:
            return True
        allocation = term._guard_selection()
        req._lock()
        require(req == term._latest() and req.state == 'submitted', 'Review the latest submitted version.')
        review = dict(reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now())
        if reason is not None:
            req._put(state='returned', reason=required_reason(self, reason), **review)
        else:
            require(req.allocation_id == allocation, 'The curriculum changed. Return for a new selection.')
            result = term._validate_choice(allocation, req.line_ids.ids)
            rows = term.subject_ids
            rows._lock()
            for row in term._current().filtered(lambda r: r.subject_id not in req.line_ids.subject_id):
                row._put(state='withdrawn')
            policy = self.env['gt.cu.policy'].sudo().browse(result['policy_id'])
            snapshot = dict(result, version=req.version, minimum=policy.minimum, maximum=policy.maximum,
                            registrations=[])
            for line in req.line_ids:
                row = rows.filtered(lambda r: r.subject_id == line.subject_id)
                values = dict(name=f'{term.enrollment_id.name} / {line.code}', enrollment_id=term.enrollment_id.id,
                              student_term_id=term.id, allocation_line_id=line.id, subject_id=line.subject_id.id,
                              state='confirmed', credits=line.credits, snapshot=dict(result, line=line.id))
                if row:
                    require(row.credits == line.credits or (not row.award_ids and row._can_withdraw()),
                            'Cannot change credits with exam history.')
                    row._put(**values)
                else:
                    row = term._new('registration', **values)
                snapshot['registrations'].append(dict(id=row.id, code=line.code, name=line.name, credits=line.credits))
            require(round(sum(term._current().mapped('credits')), 2) == round(result['total'], 2),
                    'Registration credits do not match the selection.')
            req._put(state='approved', snapshot=snapshot, **review)
        req._audit(reason or 'Approved subject registration', 'submitted', req.state)
        return dict(type='ir.actions.client', tag='reload')


class Pick(models.TransientModel):
    _name = 'gt.cu.subject.pick'
    _inherit = 'gt.cu.wizard'
    _description = 'Select Subjects'

    student_term_id = link('student.term')
    version = fields.Integer()
    available_ids = fields.Many2many('gt.cu.allocation.line', compute='_available')
    line_ids = fields.Many2many('gt.cu.allocation.line', check_company=True)
    selected = fields.Float(compute='_available')

    @api.depends('student_term_id', 'line_ids')
    def _available(self):
        for wizard in self:
            wizard.available_ids = wizard.student_term_id._allocation().line_ids
            wizard.selected = sum(wizard.line_ids.mapped('credits'))

    def _process(self, operation):
        self._check()
        self.student_term_id._authorize('registrar')
        result = self.student_term_id.sudo()._choose(operation, self.line_ids.ids, self.version)
        if operation == 'validate':
            return dict(type='ir.actions.client', tag='display_notification',
                        params=dict(message=result['message'], type='success'))
        return dict(type='ir.actions.client', tag='reload')

    def action_save(self):
        return self._process('draft')

    def action_validate(self):
        return self._process('validate')

    def action_submit(self):
        return self._process('submit')


class ReturnSelection(models.TransientModel):
    _name = 'gt.cu.subject.return'
    _inherit = 'gt.cu.wizard'
    _description = 'Return selection'

    request_id = link('subject.request')
    department_id = fields.Many2one(related='request_id.department_id', store=True)
    reason = fields.Text(required=True)

    def action_confirm(self):
        self._check()
        return self.request_id._review(self.reason)
