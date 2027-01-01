from odoo import api, fields, models
from odoo.tools.binary import BinaryBytes

from . import roles
from .foundation import link, require
from .history import atomic


class ExamForm(models.Model):
    _name = 'gt.cu.exam.form'
    _inherit = 'gt.cu.record'
    _description = 'Exam registration'
    _inputs = 'session_id number codes'
    _editable = 'codes'
    _rec_name = 'number'

    session_id = link('exam.session', index=True)
    number = fields.Char('Enrollment number', required=True)
    enrollment_id = link('enrollment', required=False, index=True)
    student_name = fields.Char(related='enrollment_id.partner_id.name', store=True)
    codes = fields.Char('Paper codes', help='Separate codes with commas. Leave blank for all eligible papers.')
    eligibility = fields.Text(compute='_summary')
    registered = fields.Integer(compute='_summary')
    ticket_status = fields.Char(compute='_summary')
    entry_ids = fields.One2many('gt.cu.exam.entry', 'form_id')
    ticket_ids = fields.One2many('gt.cu.hall.ticket', 'form_id')
    _one = models.Constraint('UNIQUE(session_id,enrollment_id)', 'Use the existing registration for this student.')

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        for vals in vals_list:
            self.env['gt.cu.exam.session'].browse(vals.get('session_id'))._guard()
        return super().create(vals_list)

    def _validate(self):
        super()._validate()
        for form in self:
            form._authorize('examiner')
            s = form.session_id
            s._guard()
            if not form.enrollment_id:
                batch = s.rules_id.sudo().policy_id.batch_id
                enrollment = self.env['gt.cu.enrollment'].sudo().search([
                    ('company_id', '=', form.company_id.id), ('batch_id', '=', batch.id),
                    ('name', '=', form.number.strip())], limit=2)
                require(len(enrollment) == 1, 'Enter an enrollment number from the session batch.')
                require(not self.search_count([('session_id', '=', s.id), ('enrollment_id', '=', enrollment.id)]),
                        'Open the existing registration for this student.')
                form._put(enrollment_id=enrollment.id, number=enrollment.name)

    def _active(self):
        return self.entry_ids.filtered(lambda e: e.state == 'registered')

    def _guard(self):
        self._authorize('examiner')
        self.session_id._guard()
        self._lock()
        self.sudo().enrollment_id._lock()

    def _student_problem(self):
        e = self.sudo().enrollment_id
        if not e.active or e.student_status != 'active':
            return 'An active enrollment is required.'
        if not e.student_id or e.student_id.partner_id != e.partner_id or not e.partner_id.active:
            return 'Verify the student profile and enrollment contact.'
        return ''

    def _review(self):
        s = self.session_id
        problem = self._student_problem()
        if s.state != 'open' or not s.registration_start <= roles.utc_today() <= s.registration_end:
            problem = 'Registration is closed for this session.'
        if problem:
            return {}, problem
        slots = s._slots()
        eligible = {r.subject_id.id: r for r in s._registrations(slots, self.sudo().enrollment_id)}
        messages, choices = [], {}
        for slot in slots:
            code = slot['code']
            reg = eligible.get(slot['subject'])
            if not reg:
                status = ('No approved subject registration' if s.kind == 'regular'
                          else 'An approved subject and matching active backlog are required')
            elif s.kind != 'regular' and (s.rules_id.no_repeats or len(reg.attempt_ids.filtered("counts")) >= s.rules_id.repeat_limit + 1):
                status = 'Repeat limit reached'
            else:
                choices[code.upper()] = (slot, reg)
                status = 'Eligible'
            messages.append(f'{code} - {status}')
        s._conflicts(self.company_id, s, slots)
        return choices, '\n'.join(messages)

    @api.depends('session_id', 'session_id.release_id', 'session_id.state', 'entry_ids.state', 'ticket_ids')
    def _summary(self):
        from odoo.exceptions import ValidationError
        for form in self:
            form.eligibility = form.ticket_status = False
            form.registered = 0
            if not form.id or not form.enrollment_id:
                continue
            try:
                form.eligibility = form._review()[1]
            except ValidationError as error:
                form.eligibility = str(error)
            form.registered = len(form._active())
            form.ticket_status = form._ticket_problem() or (
                'Current' if form.ticket_ids[:1]._current() else 'Ready for issue')

    def action_check(self):
        self._authorize('examiner')
        self._review()
        return self._open()

    @atomic
    def action_register(self):
        return self._register_codes(None)

    def _register_codes(self, selected, application=None):
        self._guard()
        choices, message = self._review()
        require(choices, message)
        if self.session_id.kind != 'regular':
            require(application and application.state == 'verified' and application.session_id == self.session_id,
                    'Verify the backlog application in Examinations / Backlogs first.')
        wanted = selected or ([c.strip().upper() for c in self.codes.split(',')] if self.codes else list(choices))
        require(len(set(wanted)) == len(wanted) and set(wanted) <= choices.keys(),
                'Choose eligible paper codes once each.\n' + message)
        active = self._active().paper_id
        for code in wanted:
            slot, reg = choices[code]
            if slot['id'] in active.ids:
                continue
            reg._lock()
            entry = self._new('exam.entry', form_id=self.id, session_id=self.session_id.id,
                              registration_id=reg.id, paper_id=slot['id'], officer_id=self.env.uid,
                              previous_attempts=reg.attempt_ids.ids)
            if application:
                require(application.registration_id == reg, 'Check the original subject.')
                application._put(state='registered', entry_id=entry.id)
                entry._put(reexam_id=application.id)
            self._audit('Registered ' + code, False, entry.id)
        return self._open()

    def _ticket_problem(self):
        s = self.session_id
        if problem := self._student_problem():
            return problem
        if not s.release_id:
            return 'Publish the final schedule before issuing a ticket.'
        entries = self._active()
        if not entries:
            return 'Register at least one eligible paper first.'
        if not self._valid_entries():
            return 'Review changed papers, registration or backlog eligibility.'
        if not self.sudo().enrollment_id.student_id.photo:
            return 'Ask the Registrar to add a student photo.'
        return ''

    def _valid_entries(self):
        s = self.session_id
        slots = s.release_id.papers
        eligible = s._registrations(slots, self.sudo().enrollment_id)
        allowed = {(p['id'], p['subject']) for p in slots}
        return all(e.registration_id in eligible and (e.paper_id.id, e.registration_id.subject_id.id) in allowed
                   for e in self.sudo()._active())

    @atomic
    def action_issue(self):
        self._guard()
        problem = self._ticket_problem()
        require(not problem, problem)
        s = self.session_id
        require(s._slots() == s.release_id.papers, 'Publish the revised schedule before issuing a ticket.')
        s._conflicts(self.company_id)
        old = self.ticket_ids.sorted('version', reverse=True)[:1]
        if old._current():
            return old.action_print()
        entries = self._active()
        enrollment = self.sudo().enrollment_id
        version = (old.version or 0) + 1
        ticket = self._new('hall.ticket', form_id=self.id, session_id=s.id, release_id=s.release_id.id,
                           version=version, replaces_id=old.id, officer_id=self.env.uid,
                           name=f'HT-{s.id:05}-{self.id:06}-{version:02}',
                           student_id=enrollment.student_id.id, student_name=enrollment.partner_id.name,
                           student_number=enrollment.student_id.name, enrollment_number=enrollment.name,
                           photo=enrollment.student_id.photo, entries=sorted(entries.ids),
                           papers=[p for p in s.release_id.papers if p['id'] in entries.paper_id.ids])
        ticket._put(pdf=ticket._render())
        self._audit('Issued hall ticket', old.id, ticket.id)
        return ticket.with_env(self.env).action_print()


class ExamEntry(models.Model):
    _name = 'gt.cu.exam.entry'
    _inherit = 'gt.cu.record'
    _description = 'Registered exam paper'
    _rec_name = 'code'

    form_id = link('exam.form', index=True)
    session_id = link('exam.session', index=True)
    registration_id = link('registration', index=True)
    paper_id = link('exam.paper')
    code = fields.Char(related='paper_id.code')
    officer_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    state = fields.Selection([('registered', 'Registered'), ('cancelled', 'Cancelled')],
                             required=True, default='registered')
    cancelled_by = fields.Many2one('res.users', ondelete='restrict')
    cancelled_at = fields.Datetime()
    previous_attempts = fields.Json()
    reexam_id = link('reexam', required=False)
    attendance = fields.Selection([('present', 'Present'), ('absent', 'Absent')])
    attempt_id = link('attempt', required=False)
    result_id = link('result.revision', required=False)
    _active_paper = models.UniqueIndex("(session_id, registration_id) WHERE state='registered'",
                                       'This paper is already registered.')

    @atomic
    def action_cancel(self):
        self._authorize('examiner')
        self.form_id._guard()
        self._lock()
        reg = self.sudo().registration_id
        reg._lock()
        require(self.state == 'registered', 'This entry is already cancelled.')
        require(not (self.attendance or self.attempt_id or self.result_id
                     or set(reg.attempt_ids.ids) - set(self.previous_attempts or [])),
                'Cannot cancel after attendance, an attempt or a result.')
        self._put(state='cancelled', cancelled_by=self.env.uid, cancelled_at=fields.Datetime.now())
        if self.reexam_id:
            self.reexam_id._put(state='cancelled')
        self._audit('Cancelled exam registration', 'registered', 'cancelled')
        return self.form_id._open()


class HallTicket(models.Model):
    _name = 'gt.cu.hall.ticket'
    _inherit = 'gt.cu.record'
    _description = 'Hall ticket'
    _order = 'version desc, id desc'

    name = fields.Char(required=True)
    form_id = link('exam.form', index=True)
    session_id = link('exam.session', index=True)
    release_id = link('exam.release')
    version = fields.Integer(required=True)
    replaces_id = link('hall.ticket', required=False)
    officer_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    student_id = link('student')
    student_number = fields.Char(required=True)
    student_name = fields.Char(required=True)
    enrollment_number = fields.Char(required=True)
    entries = fields.Json(required=True)
    papers = fields.Json(required=True)
    photo = fields.Binary(attachment=False, groups='base.group_system')
    pdf = fields.Binary(attachment=False, groups='base.group_system')
    current = fields.Boolean(compute='_is_current')
    _issue = models.Constraint('UNIQUE(form_id,version)', 'This issue already exists.')
    _number = models.Constraint('UNIQUE(name)', 'Duplicate ticket number.')

    def _render(self):
        content, kind = self.env['ir.actions.report'].with_context(
            {}, allowed_company_ids=self.company_id.ids, force_report_rendering=True
        )._render_qweb_pdf('gt_college_university.hall_ticket_report', [self.id])
        require(kind == 'pdf' and content.startswith(b'%PDF'), 'Check the hall ticket PDF engine.')
        return BinaryBytes(content, filename=self.name + '.pdf')

    def _current(self):
        if not self:
            return False
        ticket = self.sudo()
        form = ticket.form_id
        return (ticket.release_id == ticket.session_id.release_id
                and ticket.student_id == form.enrollment_id.student_id
                and not form._student_problem() and ticket.entries == sorted(form._active().ids)
                and ticket == form.ticket_ids.sorted('version', reverse=True)[:1] and form._valid_entries())

    def _is_current(self):
        for ticket in self:
            ticket.current = ticket._current()

    def action_print(self):
        self._authorize('examiner')
        require(self._current(), 'This ticket is no longer current. Review the registration and reissue.')
        return dict(type='ir.actions.act_url', target='download', url=f'/college/hall-ticket/{self.id}')


class Registration(models.Model):
    _inherit = 'gt.cu.registration'

    def _can_withdraw(self):
        return super()._can_withdraw() and not self.env['gt.cu.exam.entry'].sudo().search_count([
            ('registration_id', '=', self.id), ('state', '=', 'registered')], limit=1)
