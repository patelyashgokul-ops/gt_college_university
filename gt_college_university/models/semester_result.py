import json
import re

from odoo import fields, models
from odoo.exceptions import AccessError

from .foundation import link, require
from .history import atomic


class Attempt(models.Model):
    _inherit = 'gt.cu.attempt'

    exam_id = link('exam', required=False)
    entry_id = link('exam.entry', required=False, index=True)
    session_id = link('exam.session', required=False)
    sitting_date = fields.Date()
    counts = fields.Boolean(default=True, required=True)
    recorded_by = fields.Many2one('res.users', ondelete='restrict')
    _entry_once = models.Constraint('UNIQUE(entry_id)', 'This entry already has a sitting.')
    _source = models.Constraint('CHECK((exam_id IS NULL) <> (entry_id IS NULL))', 'Choose one sitting source.')

    def action_submit(self):
        require(not self.entry_id, 'Use External Marks for registered papers.')
        return super().action_submit()


class Revision(models.Model):
    _inherit = 'gt.cu.result.revision'

    semester_result_id = link('semester.result', required=False, index=True)
    subject = fields.Char()
    points = fields.Float(digits=(10, 2))
    outcome = fields.Char()
    external_display = fields.Char('External')
    score_display = fields.Char('Total marks')
    state = fields.Selection(selection_add=[('review', 'Under review'), ('approved', 'Approved')])


class Entry(models.Model):
    _inherit = 'gt.cu.exam.entry'
    _editable = 'external'

    external = fields.Char('External marks')
    marked_by = fields.Many2one('res.users', ondelete='restrict')
    mark_state = fields.Selection([('draft', 'Draft'), ('submitted', 'Submitted')], default='draft', required=True)
    candidate = fields.Char(related='form_id.student_name')
    enrollment_number = fields.Char(related='form_id.number')
    maximum = fields.Integer(related='session_id.rules_id.external_max')
    source = fields.Json()

    def _ready(self):
        self.form_id._guard()
        self._lock()
        f = self.form_id
        s = f.session_id
        require(self.state == 'registered' and not f._student_problem() and s.release_id
                and s._slots() == s.release_id.papers and f._valid_entries(),
                'Check the registered paper, student and published schedule.')
        require(self.paper_id.day <= fields.Date.today(), 'Wait until the scheduled exam date.')
        require(self.mark_state == 'draft', 'Submitted marks are locked.')

    def _before_edit(self, vals):
        for entry in self:
            entry._authorize('examiner')
            entry._ready()
            if vals.get('external') not in (False, None, '') or type(vals.get('external')) is int:
                require(entry.attendance == 'present', 'Confirm presence first.')
                entry._parse(str(vals['external']))

    def _parse(self, value):
        require(value, f'{self.code} - enter external marks or mark absent.')
        require(re.fullmatch('[0-9]{1,10}', value) and int(value) <= self.maximum,
                f'{self.code} - enter whole marks from 0 through {self.maximum}.')
        return int(value)

    @atomic
    def _attendance(self, status):
        self._authorize('examiner')
        self._ready()
        before = self.attendance
        require(not self.attempt_id or before == status, 'Attendance already recorded for this sitting.')
        self._put(attendance=status, external=False if status == 'absent' else self.external)
        self._audit('Exam attendance', before, status)
        return self._open()

    @atomic
    def action_reopen_marks(self):
        self._authorize('examiner')
        self.form_id._guard()
        self._lock()
        require(self.mark_state == 'submitted' and not self.sudo().attempt_id.pending_id
                and not self.sudo().attempt_id.current_id, 'Return or reopen the semester result first.')
        self._put(mark_state='draft')
        self._audit('Reopened external marks', 'submitted', 'draft')
        return self._open()

    def action_enter(self):
        self._authorize('examiner')
        return self._open()

    def action_present(self):
        return self._attendance('present')

    def action_absent(self):
        return self._attendance('absent')

    def _evidence(self):
        e = self.sudo()
        reg = e.registration_id
        rule = e.session_id.rules_id
        rule._check_scale()
        rule._check_decisions()
        require(rule._snapshot_scale() == rule.policy_id.policy_snapshot['examination'],
                'The examination policy changed. Check the active version.')
        sheet = e.env['gt.cu.internal.sheet'].search([('line_id', '=', reg.allocation_line_id.id),
                                                    ('company_id', '=', e.company_id.id)])
        sheet._lock()
        require(sheet and sheet.state == 'locked' and sheet.approved_by and sheet.policy_id == rule.policy_id
                and sheet.maximum == rule.internal_max, f'{self.code} - approved locked internals required.')
        marks = sheet.mark_ids.filtered(lambda m: m.registration_id == reg).sorted('id')
        require(marks and marks.assessment_id == sheet.assessment_ids and len(marks) == len(sheet.assessment_ids)
                and all(m.status == 'entered' and 0 <= int(m.raw) <= m.assessment_id.maximum for m in marks),
                f'{self.code} - incomplete internal evidence.')
        internal = sum(int(m.raw) for m in marks)
        extra = {}
        if e.session_id.kind != 'regular':
            r = e.reexam_id
            require(r and r.state == 'registered' and r.entry_id == e and r.registration_id == reg
                    and r.source_id == reg.effective_id and reg.backlog and not reg.effective_id.passed
                    and r.schedule_id == e.session_id.release_id, 'Review the re-exam source and registration.')
            if rule.carry == 'carry':
                source = r.source_marks
                require(r.carry and source == r.source_id.attempt_id.entry_id.source
                        and source['sheet'] == sheet.id and source['version'] == sheet.version
                        and source['internal'] == internal == r.source_id.internal
                        and source['cells'] == [[m.id, m.raw] for m in marks], 'Review changed carry evidence.')
                extra = dict(carry_revision=r.source_id.id)
            else:
                fresh = e.env['gt.cu.repeat.mark'].search([('application_id', '=', r.id)])
                fresh._lock()
                require(fresh and fresh.state == 'locked' and fresh.approved_by and not r.carry,
                        'Require new HOD-approved internal marks before submission.')
                internal = int(fresh.raw)
                extra = dict(new_mark=fresh.id, approved_by=fresh.approved_by.id)
        require(internal <= rule.internal_max and self.attendance, f'{self.code} - check attendance and internals.')
        absent = self.attendance == 'absent'
        external = None if absent else self._parse(self.external)
        decision = rule._grade(internal, external, absent=absent)
        return dict(decision, **extra, internal=internal, external=external, absent=absent, sheet=sheet.id,
                    version=sheet.version, cells=[[m.id, m.raw] for m in marks], registration=reg.id,
                    code=self.code, subject=reg.allocation_line_id.name, credits=reg.credits,
                    entry=self.id, release=e.session_id.release_id.id, date=str(e.paper_id.day))

    @atomic
    def action_submit_marks(self):
        self._authorize('examiner')
        self._ready()
        reg = self.sudo().registration_id
        reg._lock()
        data = self._evidence()
        attempt = self.sudo().attempt_id
        if not attempt:
            prior = reg.attempt_ids
            require(not prior or (self.session_id.kind != 'regular' and reg.backlog
                    and all(a.state == 'published' for a in prior)
                    and not self.session_id.rules_id.no_repeats
                    and len(prior.filtered('counts')) <= self.session_id.rules_id.repeat_limit),
                    'Check previous attempts and the repeat limit.')
            number = max(prior.mapped('number'), default=0) + 1
            attempt = self._new('attempt', registration_id=reg.id, entry_id=self.id,
                                name=f'{self.enrollment_number} / {self.code} / {number}', number=number,
                                session_id=self.session_id.id, sitting_date=self.paper_id.day,
                                recorded_by=self.env.uid, counts=data['counts'], carry_id=data.get('carry_revision'))
        require(attempt.sitting_date == self.paper_id.day and attempt.counts == data['counts'],
                'The sitting has changed. Review the exam date and attendance.')
        attempt._put(internal=str(data['internal']), written=self.external, absent=data['absent'], state='submitted')
        self._put(source=data, marked_by=self.env.uid, mark_state='submitted', attempt_id=attempt.id)
        self._audit('Submitted external marks', self.code, attempt.id)
        return self.form_id._open_external()


class ExamForm(models.Model):
    _inherit = 'gt.cu.exam.form'

    def _open_external(self):
        return dict(self._open(), views=[(self.env.ref('gt_college_university.external_form').id, 'form')])

    def _collect(self):
        f = self.sudo()
        entries = f._active()
        s = f.session_id
        require(entries and not f._student_problem() and s.release_id and s._slots() == s.release_id.papers
                and f._valid_entries(), 'Review current registrations and published schedule.')
        term = entries.registration_id.student_term_id
        term.ensure_one()
        term._lock()
        regs = f.env['gt.cu.registration'].search([('student_term_id', '=', term.id), ('state', '=', 'confirmed'),
                                                   ('company_id', '=', f.company_id.id)])
        regs._lock()
        missing, rows = [], []
        if s.kind != 'regular':
            require(term.published_id and all(e.reexam_id for e in entries), 'Review the original term release.')
            require(set(regs.ids) == {x['registration'] for x in term.published_id.snapshot['lines']},
                    'Review changed semester registrations.')
            regs = entries.registration_id
        for reg in regs:
            entry = entries.filtered(lambda e: e.registration_id == reg)
            if not entry or entry.mark_state != 'submitted':
                missing.append(reg.allocation_line_id.code)
                continue
            a = entry.attempt_id
            require(a and a.registration_id == reg and a.entry_id == entry and a.session_id == s
                    and a.sitting_date == entry.paper_id.day and a.written == entry.external
                    and a.absent == (entry.attendance == 'absent') and a.counts == entry.source['counts']
                    and a.internal == str(entry.source['internal']), f'{entry.code} - sitting changed.')
            data = entry._evidence()
            require(data == entry.source, f'{entry.code} - source changed. Return and submit marks again.')
            rows.append(dict(data, attempt=entry.attempt_id.id, author=entry.marked_by.id))
        return term, sorted(rows, key=lambda r: r['entry']), ', '.join(sorted(missing))

    @atomic
    def action_calculate(self):
        self._guard()
        term, rows, missing = self._collect()
        require(not missing, 'Missing submitted papers - ' + missing)
        previous = term.env['gt.cu.semester.result'].search([('student_term_id', '=', term.id)], limit=1)
        if previous and previous.state not in ('returned', 'published'):
            require(previous.form_id == self and previous.snapshot == rows, 'Review the existing semester result.')
            return previous.with_env(self.env)._open()
        if previous.state == 'published' and previous.form_id == self:
            return previous.with_env(self.env)._open()
        version = (previous.version or 0) + 1
        scale = rows[0]['scale']
        scored = [r for r in rows if r['total'] is not None]
        result = self._new('semester.result', form_id=self.id, student_term_id=term.id,
                           name=f'{self.number} / {self.student_name} / {self.session_id.name} / v{version}',
                           version=version, author_id=self.env.uid, snapshot=rows, baseline_id=term.published_id.id,
                           policy_details=json.dumps(scale, indent=2),
                           absences=len(rows) - len(scored), internal=sum(r['internal'] for r in scored),
                           external=sum(r['external'] for r in scored),
                           maximum=len(scored) * (scale['internal_max'] + scale['external_max']),
                           total=sum(r['total'] for r in scored),
                           passes=sum(r['outcome'] == 'passed' for r in rows))
        for row in rows:
            entry = term.env['gt.cu.exam.entry'].browse(row['entry'])
            rev = self._new('result.revision', semester_result_id=result.id, state='review',
                            name=row['code'], subject=row['subject'], author_id=row['author'],
                            attempt_id=row['attempt'], internal=row['internal'], written=row['external'],
                            absent=row['absent'], total=row['total'], grade=row['grade'], points=row['points'],
                            outcome=row['outcome'], passed=row['outcome'] == 'passed', policy=scale,
                            external_display='Absent' if row['absent'] else str(row['external']),
                            score_display='-' if row['total'] is None else str(row['total']),
                            supersedes_id=entry.result_id.id)
            entry._put(result_id=rev.id)
            entry.attempt_id._put(pending_id=rev.id)
        if self.session_id.kind != 'regular':
            result._put(**result._repeat_totals())
        self._audit('Calculated semester result', previous.id, result.id)
        return result.with_env(self.env)._open()


class SemesterResult(models.Model):
    _name = 'gt.cu.semester.result'
    _inherit = 'gt.cu.record'
    _description = 'Semester result'
    _order = 'version desc, id desc'
    _editable = 'reason'

    name = fields.Char(required=True)
    student_term_id = link('student.term', index=True)
    form_id = link('exam.form')
    version = fields.Integer(required=True)
    author_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    submitted_by = fields.Many2one('res.users', ondelete='restrict')
    reviewed_by = fields.Many2one('res.users', ondelete='restrict')
    reviewed_at = fields.Datetime()
    reason = fields.Text('Return reason')
    snapshot = fields.Json(required=True)
    policy_details = fields.Text()
    line_ids = fields.One2many('gt.cu.result.revision', 'semester_result_id')
    internal = fields.Integer()
    external = fields.Integer()
    total = fields.Integer()
    maximum = fields.Integer()
    passes = fields.Integer()
    absences = fields.Integer()
    state = fields.Selection([('draft', 'Draft'), ('submitted', 'Submitted'), ('returned', 'Returned'),
                              ('approved', 'Approved'), ('published', 'Published')], default='draft', required=True)
    _version = models.Constraint('UNIQUE(student_term_id,version)', 'Duplicate semester version.')
    _candidate = models.UniqueIndex("(student_term_id) WHERE state NOT IN ('returned', 'published')", 'Review the current candidate.')

    def _before_edit(self, vals):
        for result in self:
            result._authorize('registrar')
            require(result.state in ('submitted', 'approved'), 'Select a pending review.')

    baseline_id = link('result.release', required=False)

    def _repeat_totals(self):
        term = self.student_term_id
        require(self.baseline_id == term.published_id, 'Prior release changed. Review the candidate again.')
        rows = self._projection()['terms'][term.id]['rows']
        scored = [x['selected'] for x in rows if x['selected'] and x['selected']['total'] is not None]
        revisions = self.env['gt.cu.result.revision'].browse([x['revision'] for x in scored])
        return dict(internal=sum(revisions.mapped('internal')), external=sum(revisions.mapped('written')),
                    total=sum(revisions.mapped('total')), passes=sum(revisions.mapped('passed')),
                    maximum=sum(x['policy']['internal_max'] + x['policy']['external_max'] for x in scored),
                    absences=len(rows)-len(scored))

    def _verify(self):
        if self.sudo().correction_id:
            return self.sudo().correction_id._verify_replacement(self.sudo())
        if self.sudo().form_id.session_id.kind != 'regular':
            require(all(self[k] == v for k, v in self.sudo()._repeat_totals().items()),
                    'Review changed re-exam totals.')
        f = self.sudo().form_id
        f._guard()
        term, rows, missing = f._collect()
        require(not missing, 'Missing submitted papers - ' + missing)
        require(self.student_term_id == term and self.snapshot == rows and len(self.line_ids) == len(rows),
                'Result source changed. Recalculate before approval.')
        for line in self.sudo().line_ids:
            attempt = line.attempt_id
            require(attempt.pending_id == line and attempt.entry_id.result_id == line
                    and attempt.state == 'submitted' and line.state == ('approved' if self.state == 'approved' else 'review'), 'Review the changed sitting.')

    @atomic
    def action_submit(self):
        self._authorize('examiner')
        self._lock()
        require(self.state == 'draft', 'Select a draft result.')
        self._verify()
        self._put(state='submitted', submitted_by=self.env.uid)
        self._audit('Submitted semester result', 'draft', 'submitted')
        return self._open()

    def _independent(self, returning=False):
        self._authorize('registrar')
        self._lock()
        require(self.state == 'submitted' or (returning and self.state == 'approved'), 'Select a submitted result.')
        if self.env.user in (self.author_id | self.submitted_by | self.line_ids.author_id):
            raise AccessError('A separate Registrar must review the result.')

    @atomic
    def action_approve(self):
        self._independent()
        self._verify()
        self.line_ids._put(state='approved', approved_by=self.env.uid)
        self._put(state='approved', reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now(), reason=False)
        self._audit('Approved unpublished result', 'submitted', 'approved')
        return self._open()

    @atomic
    def action_return(self):
        self._independent(returning=True)
        require(self.reason and self.reason.strip(), 'Enter a return reason.')
        self._release()
        return self._open()

    @atomic
    def action_reopen(self):
        self._authorize('examiner')
        self._lock()
        require(self.state == 'draft', 'Select a draft result.')
        self._put(reason='Reopened by Examination Officer')
        self._release()
        return self.sudo().form_id.with_env(self.env)._open_external()

    def _release(self):
        lines = self.sudo().line_ids
        lines._put(state='returned', return_reason=self.reason)
        lines.attempt_id._put(pending_id=False)
        lines.attempt_id.entry_id._put(mark_state='draft')
        self._audit(self.reason, self.state, 'returned')
        self._put(state='returned', reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now())

