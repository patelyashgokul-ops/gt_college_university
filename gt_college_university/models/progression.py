from decimal import Decimal

from odoo import fields, models

from .foundation import link, require
from .history import atomic
from .student_status import REG


def degree(rows, semesters, target):
    """Count passed subjects by identity. A core must pass in its assigned semester."""
    numbers = [row['number'] for row in rows]
    required = set(range(1, semesters + 1))
    require(semesters > 0 and target > 0 and len(numbers) == len(set(numbers))
            and set(numbers) <= required, 'Review the approved program and semester assignments.')
    missing = sorted(required - set(numbers))
    grounds = []
    if missing:
        grounds.append('Missing published semesters ' + ', '.join(map(str, missing)))
    passed = {}
    for row in rows:
        for subject, credits in row['passed'].items():
            passed.setdefault(subject, Decimal(str(credits)))
        for subject, title in row['core'].items():
            if subject not in row['passed']:
                grounds.append(f'Semester {row["number"]} missing core {title}')
        if row['pending']:
            grounds.append(f'Semester {row["number"]} has unresolved results')
    earned = sum(passed.values(), Decimal(0))
    deficit = Decimal(str(target)) - earned
    if deficit > 0:
        grounds.append(f'Missing {float(deficit):g} credits')
    backlogs = sum(x['backlogs'] for x in rows)
    if backlogs:
        grounds.append(f'Open backlogs {backlogs}')
    return float(earned), backlogs, grounds


class Term(models.Model):
    _inherit = 'gt.cu.student.term'

    promotion_ids = fields.One2many('gt.cu.academic.review', 'term_id', groups=REG)
    promoted_to_id = link('student.term', required=False, readonly=True, groups=REG)
    promotion_pending = fields.Boolean(readonly=True, groups=REG)

    def _published_basis(self):
        release = self.published_id
        regs = self._current()
        lines = release.snapshot['lines']
        allocation = regs.allocation_line_id.allocation_id
        require(release.student_term_id == self and release.enrollment_id == self.enrollment_id
                and release.student_id == self.enrollment_id.student_id
                and self.semester_id.batch_id == self.enrollment_id.batch_id
                and release.company_id == self.company_id == self.enrollment_id.company_id
                and len(allocation) == 1 and allocation.semester_id == self.semester_id
                and len(lines) == len(regs) and {x['registration'] for x in lines} == set(regs.ids),
                'Review the published semester, curriculum and registrations.')
        policy = release.result_id.form_id.session_id.rules_id.policy_id
        require(policy.activated_on and policy.semester_id == self.semester_id,
                'Review the approved semester policy.')
        passed = {}
        pending = False
        for line in lines:
            reg = regs.browse(line['registration'])
            rev = reg.effective_id
            earned = float(line['earned'])
            require(reg.subject_id == reg.allocation_line_id.subject_id and
                    (not rev or (rev.id == line['revision'] and rev.state == 'published'
                                 and rev.attempt_id.current_id == rev and rev.attempt_id.registration_id == reg))
                    and reg.backlog == (line['outcome'] == 'failed')
                    and (not earned or (rev.passed and line['outcome'] == 'passed' and earned == reg.credits
                                        and reg.award_ids.filtered('earned').revision_id == rev)),
                    'Review effective marks and credit awards before proceeding.')
            if earned:
                passed[str(reg.subject_id.id)] = earned
            pending |= not rev
        return dict(number=self.semester_id.number, release=release.id, reference=release.name,
                    policy=policy.id, version=policy.version, allocation=allocation.id,
                    core={str(x.subject_id.id): f'{x.code} {x.name}' for x in allocation._mandatory()},
                    passed=passed, pending=pending, backlogs=sum(regs.mapped('backlog')))

    @atomic
    def action_check_promotion(self):
        self._authorize('registrar')
        return self.enrollment_id._review_academic(self)._open()


class Enrollment(models.Model):
    _inherit = 'gt.cu.enrollment'

    academic_review_ids = fields.One2many('gt.cu.academic.review', 'enrollment_id', groups=REG)
    completion_id = link('academic.review', required=False, readonly=True, groups=REG)

    def _published_rows(self, terms):
        return [t._published_basis() for t in terms if t.published_id]

    def _basis(self, term=None):
        self.ensure_one()
        batch = self.batch_id
        terms = self.term_ids.sorted(lambda t: t.semester_id.number)
        require(batch and self.student_id and self.program_id == batch.program_id and
                (not term or term in terms), 'Select an enrolled student and their semester.')
        if term:
            terms = terms.filtered(lambda t: t.semester_id.number <= term.semester_id.number)
        rows = self._published_rows(terms)
        status = self.student_status
        grounds = []
        limit = 0
        destination = False
        if term:
            number = term.semester_id.number
            following = batch.semester_ids.filtered(lambda s: s.number == number + 1 and s.active)
            if not following or number >= batch.total_semesters:
                grounds.append('No next semester configured')
            else:
                destination = following.id
            if status == 'completed':
                grounds.append('Enrollment already completed')
            if not term.published_id:
                grounds.append('No published results for this semester')
            if set(range(1, number)) - {r['number'] for r in rows}:
                grounds.append('Missing earlier published results')
            earned = target = 0
            count = sum(r['backlogs'] for r in rows)
            if term.published_id:
                row = rows[-1]
                policy = self.env['gt.cu.policy'].browse(row['policy'])
                target, limit = policy.promotion_credits, policy.backlog_limit
                earned = round(sum(row['passed'].values()), 2)
                check = policy._promotion_check(earned, count)
                if check['credit_shortage']:
                    grounds.append(f'Missing credits {check["credit_shortage"]:g}')
                if check['excess_backlogs']:
                    grounds.append(f'Excess backlogs {check["excess_backlogs"]}')
            if any(r['pending'] for r in rows):
                grounds.append('Unresolved results')
        else:
            target = batch.required_credits
            earned, count, grounds = degree(rows, batch.total_semesters, target)
        if status not in ('active', 'completed') or self.application_id.requested_at:
            grounds.append('Review enrollment status or pending cancellation')
        return dict(rows=rows, earned=earned, target=target, backlogs=count, limit=limit,
                    destination=destination, status=status, status_version=self.status_version,
                    requirement=batch.requirement_version, semesters=batch.total_semesters, grounds=grounds)

    def _review_academic(self, term=None):
        self._authorize('registrar')
        self._lock()
        e = self.sudo()
        t = term.sudo() if term else None
        data = e._basis(t)
        kind = 'promotion' if term else 'graduation'
        history = e.academic_review_ids.filtered(lambda x: x.kind == kind and x.term_id.id == (term.id if term else False))
        ok = not data['grounds']
        review = self._new('academic.review', name=f'{self.name} / {kind} / {len(history)+1}',
                           enrollment_id=self.id, term_id=term.id if term else False, kind=kind,
                           reviewer_id=self.env.uid, reviewed_at=fields.Datetime.now(), basis=data,
                           state='eligible' if ok else 'hold', earned=data['earned'], target=data['target'],
                           backlogs=data['backlogs'], permitted=data['limit'],
                           grounds='\n'.join(data['grounds']) or 'All academic requirements met',
                           sources='\n'.join(f'Semester {r["number"]} / {r["reference"]} / policy {r["policy"]} v{r["version"]}'
                                             for r in data['rows']) or 'No published results')
        if term:
            t._put(promotion_pending=not ok and bool(t.promoted_to_id))
            e._put(promotion_review_required=any(e.term_ids.mapped('promotion_pending')))
        else:
            e._put(graduation_review_required=not ok)
        self._audit('Checked ' + kind, self.name, review.id)
        return review.with_env(self.env)

    @atomic
    def action_check_eligibility(self):
        return self._review_academic()._open()

    def _require_final_issue(self):
        self._authorize('registrar')
        self._lock()
        e = self.sudo()
        data = e._basis()
        require(e.student_status == 'completed' and e.completion_id and not data['grounds']
                and not e.graduation_review_required and not e.document_review_required
                and e.completion_id.state == 'completed' and e.completion_id.enrollment_id == e
                and all(data[key] == e.completion_id.basis[key]
                        for key in ('rows', 'target', 'requirement', 'semesters')),
                'Review graduation, completion and document changes before final issue.')


class Review(models.Model):
    _name = 'gt.cu.academic.review'
    _inherit = 'gt.cu.record'
    _description = 'Academic decision'
    _order = 'id desc'

    name = fields.Char(required=True)
    kind = fields.Selection([('promotion', 'Promotion'), ('graduation', 'Graduation')], required=True)
    enrollment_id = link('enrollment', index=True)
    student = fields.Char('Student', related='enrollment_id.partner_id.name')
    term_id = link('student.term', required=False)
    next_id = link('student.term', required=False)
    state = fields.Selection([('hold', 'Review Hold'), ('eligible', 'Eligible'), ('promoted', 'Promoted'),
                              ('completed', 'Completed')], required=True)
    earned = fields.Float()
    target = fields.Float()
    backlogs = fields.Integer()
    permitted = fields.Integer()
    grounds = fields.Text()
    sources = fields.Text()
    basis = fields.Json(required=True)
    reviewer_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    reviewed_at = fields.Datetime(required=True)
    decided_by = fields.Many2one('res.users', ondelete='restrict')
    decided_at = fields.Datetime()

    def _decision(self, kind):
        self._authorize('registrar')
        e = self.enrollment_id
        e._authorize('registrar')
        e._lock()
        self._lock()
        require(self.kind == kind, 'Select the appropriate review.')
        if self.state in ('promoted', 'completed'):
            return (self.next_id or self)._open()
        require(self.state == 'eligible', 'Resolve the hold and run a fresh check.')
        term = self.term_id
        latest = e.academic_review_ids.filtered(lambda x: x.kind == kind and x.term_id == term)[:1]
        require(latest == self, 'Open the latest review.')
        data = e.sudo()._basis(term.sudo() if term else None)
        require(data == self.basis and not data['grounds'], 'Results or status changed. Run a fresh check.')
        if term:
            e._require_active()
            semester = e.batch_id.semester_ids.filtered(lambda x: x.id == data['destination'])
            target = e.term_ids.filtered(lambda t: t.semester_id == semester)
            if not target:
                target = e._new('student.term', enrollment_id=e.id, semester_id=semester.id, name=semester.name)
            term._put(promoted_to_id=target.id, promotion_pending=False)
            self._put(next_id=target.id, state='promoted')
        else:
            if e.student_status != 'completed':
                e._require_active()
                e._record_status('completed', fields.Date.today(), self.name)
            e._put(completion_id=self.id, graduation_review_required=False, document_review_required=False)
            self._put(state='completed')
        self._put(decided_by=self.env.uid, decided_at=fields.Datetime.now())
        self._audit('Confirmed ' + kind, self.id, self.state)
        return (self.next_id or self)._open()

    @atomic
    def action_promote(self):
        return self._decision('promotion')

    @atomic
    def action_complete(self):
        return self._decision('graduation')

    @atomic
    def action_review(self):
        self._authorize('registrar')
        return self.enrollment_id._review_academic(self.term_id)._open()
