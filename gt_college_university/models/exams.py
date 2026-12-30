from odoo import api, fields, models
from .foundation import link, require, Master, PREFIX

BANDS = 'F:0-39,D:40-49,C:50-59,B:60-69,A:70-100'


def scale(text=BANDS, threshold=40, carry=True):
    try:
        bands = []
        for entry in text.split(','):
            grade, interval = entry.strip().split(':')
            low, high = map(int, interval.split('-'))
            require(grade.strip() and low == (bands[-1][2]+1 if bands else 0) and high >= low,
                    'Use ordered, nonoverlapping grade intervals starting at zero.')
            bands.append([grade, low, high])
        require(bands[-1][2] == 100 and threshold > 0 and threshold in [b[1] for b in bands],
                'Cover 0 to 100 and start a band at the pass threshold.')
    except (ValueError, AttributeError):
        require(False, 'Use grade ranges like '+BANDS)
    return dict(bands=bands, threshold=threshold, carry=carry, internal=30, written=70)


class Scale(models.Model):
    _name = 'gt.cu.scale'
    _inherit = 'gt.cu.master'
    _description = 'Versioned grading scale'
    _inputs = Master._inputs + ' bands threshold carry'
    _editable = _inputs + ' active'
    bands = fields.Char(required=True, default=BANDS)
    threshold = fields.Integer(default=40, required=True)
    carry = fields.Boolean('Carry internal marks', default=True)

    def _validate(self):
        super()._validate()
        for r in self:
            scale(r.bands, r.threshold, r.carry)


class Term(models.Model):
    _inherit = 'gt.cu.term'
    _inputs = 'name code start_date end_date credit_limit scale_id'
    _editable = _inputs + ' active'
    scale_id = link('scale', required=False, help='Leave empty for the standard 30/70 policy.')


class SelectionWizard(models.TransientModel):
    _inherit = 'gt.cu.selection.wizard'

    def _policy(self):
        s = self.term_id.scale_id
        policy = dict(scale(s.bands, s.threshold, s.carry), version=s.code) if s else dict(scale(), version='Standard')
        return dict(policy=policy)


class Registration(models.Model):
    _inherit = 'gt.cu.registration'
    policy = fields.Json(default=lambda s: dict(scale(), version='Standard'))
    attempt_ids = fields.One2many('gt.cu.attempt', 'registration_id')

    def _can_withdraw(self):
        return super()._can_withdraw() and not self.sudo().attempt_ids


class Exam(models.Model):
    _name = 'gt.cu.exam'
    _inherit = 'gt.cu.record'
    _description = 'Exam sitting'
    _inputs = 'name offering_id date reviewer_id'
    name = fields.Char(required=True)
    offering_id = link('offering')
    date = fields.Date(required=True)
    reviewer_id = fields.Many2one('res.users', required=True, check_company=True, ondelete='restrict')
    _date = models.Constraint('UNIQUE(offering_id,date)', 'A sitting already exists for this date.')

    def _validate(self):
        super()._validate()
        for r in self:
            term = r.offering_id.term_id
            require(r.offering_id.state == 'active' and term.start_date <= r.date <= term.end_date,
                    'Select an activated offering and a date in its term.')
            require(r.reviewer_id != r.offering_id.faculty_id and term in self.env['gt.cu.assignment'].with_user(
                r.reviewer_id).with_context(allowed_company_ids=[r.company_id.id])._current().term_id,
                    'Assign a different Examiner for review.')

    def action_schedule(self):
        self._authorize('examiner')
        roster = self.env['gt.cu.selection'].search([
            ('offering_id', '=', self.offering_id.id), ('state', '=', 'confirmed')])
        require(roster, 'No confirmed students on this roster.')
        regs = roster.registration_id
        regs.enrollment_id._lock()
        self.offering_id._lock()
        regs._lock()
        new = regs.filtered(lambda reg: not reg.attempt_ids)
        new.enrollment_id._require_active()
        occupied = self.env['gt.cu.attempt'].search_count([('exam_id', '=', self.id)])
        require(occupied + len(new) <= self.offering_id.capacity,
                'This sitting has insufficient seats for the roster and scheduled repeats.')
        for reg in new:
            self._schedule(reg, 1)
        return dict(type='ir.actions.act_window', res_model='gt.cu.attempt', name='Scheduled students',
                    views=[(False, 'list'), (False, 'form')], domain=[('exam_id', '=', self.id)])

    def _schedule(self, reg, number, source=None):
        attempt = reg._new('attempt', name=f'{reg.name} / {number}', registration_id=reg.id, exam_id=self.id,
                           number=number, carry_id=source.id if source else False,
                           internal=str(source.internal) if source else False)
        reg._audit('Scheduled sitting', number-1, attempt.id)
        return attempt


class Attempt(models.Model):
    _name = 'gt.cu.attempt'
    _inherit = 'gt.cu.record'
    _description = 'Exam attempt'
    _editable = 'internal written absent reason'
    name = fields.Char()
    registration_id = link('registration', groups=PREFIX+'examiner,'+PREFIX+'registrar')
    exam_id = link('exam')
    number = fields.Integer()
    carry_id = link('result.revision', required=False)
    internal = fields.Char('Internal / 30')
    written = fields.Char('Written / 70')
    absent = fields.Boolean()
    reason = fields.Char('Correction reason')
    current_id = link('result.revision', required=False)
    pending_id = link('result.revision', required=False)
    state = fields.Selection([(s, s.title()) for s in ['draft', 'submitted', 'published']], default='draft')
    _number = models.Constraint('UNIQUE(registration_id,number)', 'Duplicate attempt.')
    _sitting = models.Constraint('UNIQUE(registration_id,exam_id)', 'Duplicate sitting.')

    def _faculty(self):
        self._authorize('faculty')
        require(self.exam_id.offering_id.faculty_id == self.env.user, 'Only the assigned faculty can enter marks.')

    def _before_edit(self, vals):
        for r in self:
            r._faculty()
            require(r.state == 'draft', 'Submitted or published marks are locked.')
            require(not r.carry_id or 'internal' not in vals, 'Carried marks cannot be changed.')

    def _components(self, policy):
        if self.absent:
            require(not self.written and (not self.internal or self.carry_id), 'Clear marks before recording absence.')
            return 0, 0
        values = []
        for key in ['internal', 'written']:
            value = self[key]
            require(value and value.isascii() and value.isdigit() and len(value) <= 3 and int(value) <= policy[key],
                    f'Enter an integer {key} mark between 0 and {policy[key]}.')
            values.append(int(value))
        return values

    def action_submit(self):
        self._faculty()
        reg = self.sudo().registration_id
        reg.enrollment_id._lock()
        reg._lock()
        self._lock()
        require(self.state == 'draft' and self.exam_id.date <= fields.Date.today(), 'Choose a draft sitting due today or earlier.')
        require(not self.current_id or (self.reason and self.reason.strip()), 'Enter a correction reason.')
        self._eligible()
        policy = reg.policy
        internal, written = self._components(policy)
        total = internal + written
        grade = 'Absent' if self.absent else next(g for g, low, high in policy['bands'] if low <= total <= high)
        revision = self._new('result.revision', name=f'{self.name} / {grade}', attempt_id=self.id,
                             internal=internal, written=written, absent=self.absent, total=total, grade=grade,
                             passed=not self.absent and total >= policy['threshold'], author_id=self.env.uid,
                             supersedes_id=self.current_id.id, policy=policy, reason=self.reason)
        self._put(state='submitted', pending_id=revision.id)
        self._audit(self.reason or 'Submitted marks', self.current_id.id, revision.id)
        self._complete()

    def _eligible(self):
        pass

    def _complete(self):
        pass


class Revision(models.Model):
    _name = 'gt.cu.result.revision'
    _inherit = 'gt.cu.record'
    _description = 'Result revision'
    _editable = 'return_reason'
    name = fields.Char()
    attempt_id = link('attempt')
    author_id = fields.Many2one('res.users', required=True, check_company=True, ondelete='restrict')
    internal = fields.Integer()
    written = fields.Integer()
    absent = fields.Boolean()
    total = fields.Integer()
    grade = fields.Char()
    passed = fields.Boolean()
    policy = fields.Json()
    reason = fields.Char()
    return_reason = fields.Char()
    supersedes_id = link('result.revision', required=False)
    approved_by = fields.Many2one('res.users', check_company=True, ondelete='restrict')
    published_at = fields.Datetime()
    state = fields.Selection([(s, s.title()) for s in ['submitted', 'returned', 'published']], default='submitted')

    def _before_edit(self, vals):
        for row in self:
            row._authorize('examiner')
            require(row.state == 'submitted', 'Historical results are immutable.')

    can_publish = fields.Boolean(compute='_compute_can_publish')

    @api.depends_context('uid', 'company')
    @api.depends('author_id', 'attempt_id.exam_id.reviewer_id', 'state')
    def _compute_can_publish(self):
        roles = set(self.env['gt.cu.assignment']._current().mapped('role'))
        for row in self:
            row.can_publish = (row.state == 'submitted' and {'registrar', 'examiner'} <= roles
                               and row.author_id != self.env.user
                               and row.attempt_id.exam_id.reviewer_id == self.env.user)

    def _review(self):
        self._authorize('examiner')
        attempt = self.attempt_id
        reg = attempt.registration_id
        reg.enrollment_id._lock()
        reg._lock()
        attempt._lock()
        self._lock()
        require(self.author_id != self.env.user and attempt.exam_id.reviewer_id == self.env.user,
                'Only the independent assigned examiner may review.')
        require(attempt.pending_id == self and self.state == 'submitted'
                and attempt.current_id == self.supersedes_id, 'This submission is stale.')
        return attempt

    def action_return(self):
        attempt = self._review()
        self._audit(self.return_reason, 'submitted', 'returned')
        self._put(state='returned')
        attempt._put(state='draft', pending_id=False)
        self._complete()

    def action_publish(self):
        self._authorize('examiner')
        if self.state == 'published' and self.attempt_id.current_id == self:
            return
        attempt = self._review()
        self.env['gt.cu.assignment']._approve_correction(self.author_id)
        attempt._eligible()
        self._put(state='published', approved_by=self.env.uid, published_at=fields.Datetime.now())
        attempt._put(current_id=self.id, pending_id=False, state='published')
        self._after_publish()
        self._audit(self.reason or 'Published', self.supersedes_id.id, self.id)
        self._complete()

    def _after_publish(self):
        pass

    def _complete(self):
        pass

