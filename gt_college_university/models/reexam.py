from odoo import fields, models
from odoo.exceptions import AccessError, ValidationError

from . import roles
from .foundation import link, require
from .history import atomic


class Reexam(models.Model):
    _name = 'gt.cu.reexam'
    _inherit = 'gt.cu.record'
    _description = 'Re-exam application'
    _order = 'id desc'

    name = fields.Char(required=True)
    session_id = link('exam.session')
    backlog_id = link('result.backlog')
    registration_id = link('registration', index=True)
    student_id = link('student')
    source_id = link('result.revision')
    source_marks = fields.Json(required=True)
    schedule_id = link('exam.release')
    applicant_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    verified_by = fields.Many2one('res.users', ondelete='restrict')
    entry_id = link('exam.entry', required=False)
    carry = fields.Boolean()
    internal_reference = fields.Char()
    state = fields.Selection([(s, s.title()) for s in ('applied', 'verified', 'registered', 'cancelled', 'completed')],
                             default='applied', required=True)
    _live = models.UniqueIndex("(registration_id) WHERE state IN ('applied','verified','registered')",
                               'This subject already has an open request.')

    def _eligible(self, backlog, session, student, existing=None):
        reg = backlog.registration_id
        enrollment = reg.enrollment_id
        require(student and enrollment.student_id == student and student.partner_id == enrollment.partner_id
                and backlog.company_id == session.company_id == student.company_id
                and session.kind in ('backlog', 'supplementary'), 'Choose your own backlog and re-exam session.')
        require(session.state == 'open' and session.registration_start <= roles.utc_today() <= session.registration_end,
                'Registration is closed for this session.')
        require(not reg.effective_id.passed and not reg.award_ids.filtered('earned'),
                'This subject has already passed.')
        require(backlog.state == 'active' and reg.backlog and reg.effective_id == backlog.revision_id
                and reg.effective_id.state == 'published' and reg.effective_id.outcome == 'failed',
                'Choose an active failed subject.')
        rule = session.rules_id
        rule._check_decisions()
        require(reg.effective_id.policy == rule._snapshot_scale(), 'Review the original examination policy.')
        used = len(reg.attempt_ids.filtered('counts'))
        limit = rule.repeat_limit + 1
        require(not rule.no_repeats and used < limit, f'Attempt limit reached ({used} of {limit} used).')
        require(all(a.state == 'published' for a in reg.attempt_ids), 'Resolve the pending sitting first.')
        require(session.release_id and session.release_id.papers == session._slots()
                and reg in session._registrations(session.release_id.papers, enrollment),
                'Check the published paper, enrollment and original subject.')
        slots = [p for p in session.release_id.papers if p['subject'] == reg.subject_id.id]
        require(len(slots) == 1 and all(a.sitting_date and str(a.sitting_date) < slots[0]['date']
                                       for a in reg.attempt_ids), 'Choose a later sitting for this subject.')
        require(not self.env['gt.cu.exam.entry'].sudo().search_count([
            ('registration_id', '=', reg.id), ('state', '=', 'registered'), ('attempt_id', '=', False)]),
            'This subject already has an active entry.')
        if existing:
            require(existing.source_id == reg.effective_id and existing.schedule_id == session.release_id,
                    'The source or schedule changed. Cancel and reapply.')
        return slots[0]

    def _options(self, student, enrollment):
        db = student.env
        sessions = db['gt.cu.exam.session'].search([('company_id', '=', student.company_id.id),
            ('kind', '!=', 'regular'), ('state', '=', 'open'), ('release_id', '!=', False)])
        options = {}
        for b in db['gt.cu.result.backlog'].search([('company_id', '=', student.company_id.id),
                ('registration_id.enrollment_id', '=', enrollment.id), ('state', '=', 'active')]):
            pending = self.sudo().search([('backlog_id', '=', b.id), ('state', 'in', ['applied','verified','registered'])])
            if pending:
                options[b.registration_id.id] = [dict(message=f'{pending.session_id.name} - {pending.state.title()}')]
                continue
            choices = []
            for s in sessions:
                if b.registration_id.subject_id.id not in [p['subject'] for p in s.release_id.papers]:
                    continue
                try:
                    slot = self._eligible(b, s, student)
                    choices.append(dict(backlog=b.id, session=s.id, title=s.name, day=slot['date'],
                                        deadline=str(s.registration_end)))
                except ValidationError as error:
                    choices.append(dict(message=str(error)))
            options[b.registration_id.id] = choices or [dict(message='No open re-exam session.')]
        return options

    @atomic
    def _apply(self, student, backlog_id, session_id, enrollment=None):
        b = student.env['gt.cu.result.backlog'].search([('id', '=', backlog_id),
            ('registration_id.enrollment_id.student_id', '=', student.id), ('company_id', '=', student.company_id.id)])
        s = student.env['gt.cu.exam.session'].search([('id', '=', session_id), ('company_id', '=', student.company_id.id)])
        if (not b or not s or student.partner_id != self.env.user.partner_id
                or (enrollment is not None and b.registration_id.enrollment_id != enrollment)):
            raise AccessError('Use your own verified student account.')
        reg = b.registration_id
        s._lock()
        reg.enrollment_id._lock()
        reg._lock()
        b._lock()
        pending = self.sudo().search([('registration_id', '=', reg.id),
                                     ('state', 'in', ['applied', 'verified', 'registered'])])
        if pending:
            require(pending.session_id == s and pending.student_id == student, 'Another re-exam request is active.')
            return pending
        slot = self._eligible(b, s, student)
        source = reg.effective_id
        evidence = source.attempt_id.entry_id.source
        require(evidence and source.internal == evidence['internal'], 'Review the original internal evidence.')
        request = b._new('reexam', name=f'{reg.enrollment_id.name} / {slot["code"]} / {s.name}',
                         session_id=s.id, schedule_id=s.release_id.id, registration_id=reg.id,
                         backlog_id=b.id, student_id=student.id, applicant_id=self.env.uid,
                         source_id=source.id, source_marks=evidence, carry=s.rules_id.carry == 'carry',
                         internal_reference=f'{source.internal}/{s.rules_id.internal_max} - revision {source.id}')
        request._audit('Applied for re-exam', b.id, s.id)
        return request

    def _guard(self):
        self._authorize('examiner')
        r = self.sudo()
        r.session_id._lock()
        r.registration_id.enrollment_id._lock()
        r.registration_id._lock()
        r._lock()
        return r

    @atomic
    def action_verify(self):
        r = self._guard()
        require(r.state in ('applied', 'verified'), 'Select a pending application.')
        r._eligible(r.backlog_id, r.session_id, r.student_id, r)
        r._put(state='verified', verified_by=self.env.uid)
        self._audit('Verified re-exam', r.source_id.id, r.schedule_id.id)
        return self._open()

    @atomic
    def action_register(self):
        r = self._guard()
        if r.state == 'registered':
            return r.entry_id.form_id.with_env(self.env)._open_external()
        require(r.state == 'verified', 'Verify the request before registering.')
        slot = r._eligible(r.backlog_id, r.session_id, r.student_id, r)
        model = self.env['gt.cu.exam.form']
        e = r.registration_id.enrollment_id
        form = model.search([('session_id', '=', r.session_id.id), ('enrollment_id', '=', e.id)])
        if not form:
            form = model.create(dict(session_id=r.session_id.id, number=e.name))
        form._register_codes([slot['code'].upper()], r)
        return form._open_external()

    @atomic
    def action_cancel(self):
        r = self._guard()
        require(r.state in ('applied', 'verified', 'registered'), 'Select an unattempted request.')
        if r.entry_id:
            r.entry_id.with_env(self.env).action_cancel()
        else:
            r._put(state='cancelled')
            self._audit('Cancelled re-exam application', r.id, False)
        return self._open()

    @atomic
    def action_request_marks(self):
        r = self._guard()
        require(not r.carry and r.state == 'registered', 'Select a fresh internal assessment.')
        if not r.env['gt.cu.repeat.mark'].search_count([('application_id', '=', r.id)]):
            r._new('repeat.mark', application_id=r.id, line_id=r.registration_id.allocation_line_id.id,
                   name=r.name, maximum=r.session_id.rules_id.internal_max)
            self._audit('Requested new internals', r.id, True)
        return self._open()


class RepeatMark(models.Model):
    _name = 'gt.cu.repeat.mark'
    _inherit = 'gt.cu.record'
    _description = 'New re-exam internal marks'
    _editable = 'raw'

    name = fields.Char(required=True)
    application_id = link('reexam')
    line_id = link('allocation.line')
    maximum = fields.Integer()
    raw = fields.Char('New internal mark')
    author_id = fields.Many2one('res.users', ondelete='restrict')
    approved_by = fields.Many2one('res.users', ondelete='restrict')
    state = fields.Selection([('draft','Draft'), ('submitted','Submitted'), ('locked','Approved')],
                             default='draft', required=True)
    _one = models.Constraint('UNIQUE(application_id)', 'Already requested.')

    def _before_edit(self, vals):
        for m in self:
            m._authorize('faculty')
            require(m.state == 'draft' and m.sudo().application_id.state == 'registered'
                    and m.line_id._can_teach(), 'Use an active teaching assignment and a draft request.')

    @atomic
    def action_submit(self):
        self._lock()
        self._before_edit({})
        require(self.raw and self.raw.isascii() and self.raw.isdigit() and len(self.raw) <= 10
                and int(self.raw) <= self.maximum, 'Enter a whole mark within the internal maximum.')
        self._put(state='submitted', author_id=self.env.uid)
        self._audit('Submitted fresh internal mark', False, self.raw)
        return self._open()

    @atomic
    def action_approve(self):
        self._authorize('hod')
        self._lock()
        self.env['gt.cu.assignment']._approve_marks(self.author_id, self.sudo().line_id.allocation_id.department_id)
        require(self.state == 'submitted' and self.author_id != self.env.user
                and self.sudo().application_id.state == 'registered', 'Require separate HOD review.')
        self._put(state='locked', approved_by=self.env.uid)
        self._audit('Approved fresh internal mark', self.raw, self.env.uid)
        return self._open()


class ResultRelease(models.Model):
    _inherit = 'gt.cu.result.release'

    def action_recalculate(self):
        self._authorize('registrar')
        release = self.sudo()
        term = release.student_term_id
        require(term.published_id == release, 'Open the current semester release to recalculate.')
        data = release.result_id._weighted(release.enrollment_id, {})
        rows = data['terms'][term.id]
        require(len(rows['rows']) == len(release.snapshot['lines'])
                and all(str(rows[key]) == str(value) for key, value in release.snapshot['term'].items())
                and all(row['registration'] == line['registration']
                        and (row['selected'] or row['attempts'][-1])['revision'] == line['revision']
                        for row, line in zip(rows['rows'], release.snapshot['lines'], strict=True)),
                'Review changed effective subjects before releasing a new version.')
        require(all(str(data['cumulative'][key]) == str(value)
                    for key, value in release.enrollment_id.latest_release_id.snapshot['cumulative'].items()),
                'Review the current cumulative totals.')
        return self._open()

