from datetime import datetime, timezone
from zoneinfo import ZoneInfo, available_timezones
import re

from odoo import api, fields, models

from .foundation import link, require
from .history import atomic, required_reason


KINDS = [('regular', 'Regular'), ('supplementary', 'Supplementary'), ('backlog', 'Backlog')]


def instant(day, clock, zone):
    require(re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', clock or ''),
            'Use local time in HH:MM format, for example 09:00.')
    local = datetime.strptime(f'{day} {clock}', '%Y-%m-%d %H:%M').replace(tzinfo=ZoneInfo(zone))
    require(local.utcoffset() == local.replace(fold=1).utcoffset(),
            'This time is skipped or ambiguous at a daylight saving change.')
    return fields.Datetime.to_string(local.astimezone(timezone.utc).replace(tzinfo=None))


class ExamSession(models.Model):
    _name = 'gt.cu.exam.session'
    _inherit = 'gt.cu.record'
    _description = 'Examination session'
    _order = 'exam_start desc, id desc'
    _inputs = 'name rules_id kind registration_start registration_end exam_start exam_end tz'
    _editable = 'name registration_start registration_end exam_start exam_end tz reason'

    name = fields.Char(required=True)
    rules_id = link('exam.rules', string='Examination policy', index=True)
    kind = fields.Selection(KINDS, required=True, default='regular')
    registration_start = fields.Date(required=True)
    registration_end = fields.Date(required=True)
    exam_start = fields.Date(required=True)
    exam_end = fields.Date(required=True)
    tz = fields.Selection(lambda self: [(z, z) for z in sorted(available_timezones())],
                          string='Time zone', required=True, default=lambda self: self.env.user.tz or 'UTC')
    state = fields.Selection([('draft', 'Draft'), ('open', 'Open'), ('closed', 'Closed')],
                             default='draft', required=True)
    paper_ids = fields.One2many('gt.cu.exam.paper', 'session_id')
    available = fields.Text(compute='_available', string='Applicable subjects')
    checked = fields.Boolean(string='Validated')
    reason = fields.Text(string='Reason for rescheduling')
    release_id = link('exam.release', required=False, string='Current publication')
    release_ids = fields.One2many('gt.cu.exam.release', 'session_id')
    _unique = models.Constraint('UNIQUE(rules_id,kind,exam_start,exam_end)', 'Duplicate examination session.')
    _title = models.UniqueIndex('(rules_id, kind, lower(btrim(name)))', 'Duplicate session name.')

    def _available(self):
        for s in self:
            s.rules_id.check_access('read')
            s.available = ', '.join(sorted(set(s.rules_id.sudo().policy_id.approved_ids.line_ids.mapped('code'))))

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        # New forms can send the initial status and an empty rescheduling note.
        vals_list = [dict(vals) for vals in vals_list]
        for vals in vals_list:
            if vals.get('state') == 'draft':
                vals.pop('state')
            if not vals.get('reason'):
                vals.pop('reason', None)
            rules = self.env['gt.cu.exam.rules'].browse(vals.get('rules_id'))
            rules._authorize('examiner')
            rules._lock()
            require(not self.search_count([('rules_id', '=', rules.id), ('kind', '=', vals.get('kind', 'regular')),
                                           ('exam_start', '=', vals.get('exam_start')),
                                           ('exam_end', '=', vals.get('exam_end'))]),
                    'Duplicate examination session.')
        return super().create(vals_list)

    def _validate(self):
        super()._validate()
        for s in self:
            s._authorize('examiner')
            r = s.rules_id
            r.check_access('read')
            require(s.name.strip() and r.status == 'validated' and r.sudo().policy_id.activated_on
                    and r.term_id.state == 'active', 'Select an activated examination policy and a session name.')
            require(r.date_from <= s.registration_start <= s.registration_end <= s.exam_start
                    <= s.exam_end <= r.date_to, 'Check registration, examination and policy dates.')

    def _before_edit(self, vals):
        for s in self:
            s._authorize('examiner')
            require(s.state == 'draft' or (s.state == 'open' and set(vals) <= {'reason'}),
                    'Session settings are frozen after opening.')

    def action_open(self):
        self._authorize('examiner')
        self._lock()
        self._validate()
        require(self.state == 'draft', 'Choose a draft session.')
        self._put(state='open')
        self._audit('Opened exam session', 'draft', 'open')

    def action_close(self):
        self._guard()
        require(not self.release_id or self.release_id.papers == self._slots(),
                'Publish the revised schedule or restore the published slots before closing.')
        self._put(state='closed')
        self._audit('Closed exam session', 'open', 'closed')

    def _guard(self):
        self._authorize('examiner')
        self._lock()
        require(self.state == 'open', 'Use an open examination session.')

    def action_schedule(self):
        self._authorize('examiner')
        return dict(type='ir.actions.act_window', name=self.name, res_model='gt.cu.exam.paper',
                    views=[(False, 'list'), (False, 'form')], domain=[('session_id', '=', self.id)],
                    context=dict(default_session_id=self.id))

    def _slots(self):
        self._validate()
        slots = [p._slot() for p in self.paper_ids if p.included]
        require(slots, 'Include at least one exam paper.')
        return sorted(slots, key=lambda p: (p['start'], p['code']))

    def _registrations(self, slots, enrollments=None):
        # Read only the subjects of this institution and the approved allocations.
        policy = self.sudo().rules_id.policy_id
        domain = [('company_id', '=', self.company_id.id), ('state', '=', 'confirmed'),
                  ('enrollment_id.active', '=', True), ('enrollment_id.student_status', '=', 'active'),
                  ('enrollment_id.batch_id', '=', policy.batch_id.id),
                  ('student_term_id.semester_id', '=', policy.semester_id.id),
                  ('allocation_line_id.allocation_id', 'in', policy.approved_ids.ids),
                  ('subject_id', 'in', [p['subject'] for p in slots])]
        if enrollments is not None:
            domain.append(('enrollment_id', 'in', enrollments.ids))
        if self.kind != 'regular':
            domain.append(('backlog', '=', True))
        return self.env['gt.cu.registration'].sudo().search(domain)

    @api.model
    def _conflicts(self, company, replacement=None, slots=None):
        # Published versions remain in force during edits. Compare half-open UTC intervals.
        sessions = self.sudo().search([('company_id', '=', company.id), ('release_id', '!=', False)])
        if replacement:
            sessions |= replacement.sudo()
        calendars = {}
        for session in sessions:
            papers = slots if session == replacement else session.release_id.papers
            by_subject = {p['subject']: p for p in papers}
            for reg in session._registrations(papers):
                paper = by_subject[reg.subject_id.id]
                owner = reg.enrollment_id.partner_id.id
                calendars.setdefault(owner, []).append((paper['start'], paper['end'], paper['code']))
        for events in calendars.values():
            events.sort()
            for first, second in zip(events, events[1:]):
                require(first[1] <= second[0],
                        f'Exam conflict between {first[2]} and {second[2]} for a shared student.')

    @atomic
    def action_validate(self):
        self._guard()
        self._conflicts(self.company_id, self, self._slots())
        self._put(checked=True)
        return True

    @atomic
    def action_publish(self):
        self._guard()
        require(self.checked, 'Validate the schedule before publication.')
        # Serialize overlapping publications, including sessions handled by other officers.
        self.env.cr.execute('UPDATE res_company SET write_date=write_date WHERE id=%s', (self.company_id.id,))
        self.sudo().rules_id.policy_id.semester_id._lock()
        slots = self._slots()
        self._conflicts(self.company_id, self, slots)
        old = self.release_id
        if old and old.papers == slots:
            return True
        reason = required_reason(self, self.reason) if old else 'Initial publication'
        before = {p['subject']: p for p in (old.papers or [])}
        after = {p['subject']: p for p in slots}
        changed = [key for key in before.keys() | after.keys() if before.get(key) != after.get(key)]
        affected = self._registrations(list((before | after).values())).filtered(
            lambda r: r.subject_id.id in changed).enrollment_id.ids
        version = (old.version or 0) + 1
        # One immutable release doubles as the notification event. Never send external mail here.
        release = self._new('exam.release', session_id=self.id, name=f'{self.name} / v{version}',
                            version=version, papers=slots, reason=reason, actor_id=self.env.uid,
                            changed_subjects=sorted(changed), recipients=sorted(affected),
                            replaces_id=old.id, reissue=bool(old and affected))
        self._put(release_id=release.id, reason=False)
        self._audit(reason, old.id, release.id)
        return True

    def action_print(self):
        self._authorize('examiner')
        require(self.release_id, 'Publish a schedule first.')
        return self.env.ref('gt_college_university.schedule_report').report_action(self.release_id)


class Paper(models.Model):
    _name = 'gt.cu.exam.paper'
    _inherit = 'gt.cu.record'
    _description = 'Examination paper'
    _order = 'day, start, id'
    _rec_name = 'code'
    _inputs = 'session_id code day start end venue included'
    _editable = 'day start end venue included'

    session_id = link('exam.session', index=True)
    available = fields.Text(related='session_id.available', compute_sudo=False)
    code = fields.Char(string='Subject code', required=True)
    day = fields.Date(required=True)
    start = fields.Char(required=True)
    end = fields.Char(required=True)
    venue = fields.Char(required=True)
    included = fields.Boolean(default=True)
    tz = fields.Selection(related='session_id.tz')
    _one = models.UniqueIndex('(session_id, upper(btrim(code)))', 'Schedule a subject only once per session.')

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        return super().create(vals_list)

    @atomic
    def write(self, vals):
        return super().write(vals)

    def _slot(self):
        s = self.session_id
        require(s.exam_start <= self.day <= s.exam_end and self.venue.strip(),
                'Choose an examination date within the session and enter a venue.')
        policy = s.rules_id.sudo().policy_id
        allocation = policy.env['gt.cu.allocation']._applicable(policy.semester_id, self.day)
        require(allocation and allocation in policy.approved_ids
                and policy.env['gt.cu.policy']._active_for(policy.semester_id, self.day) == policy,
                'Check the active curriculum and examination policy for this date.')
        line = allocation.line_ids.filtered(lambda l: l.code.upper() == self.code.strip().upper())
        require(len(line) == 1, 'Choose an applicable subject code for this session.')
        start, end = instant(self.day, self.start, s.tz), instant(self.day, self.end, s.tz)
        require(start < end, 'End must be after start.')
        return dict(id=self.id, subject=line.subject_id.id, code=line.code, title=line.name,
                    date=str(self.day), local_start=self.start, local_end=self.end, zone=s.tz,
                    start=start, end=end, venue=self.venue.strip())

    def _validate(self):
        super()._validate()
        for session in self.session_id:
            session._guard()
            session._put(checked=False)
        for paper in self:
            paper._authorize('examiner')
            paper._slot()


class Release(models.Model):
    _name = 'gt.cu.exam.release'
    _inherit = 'gt.cu.record'
    _description = 'Published schedule and notification event'
    _order = 'version desc'

    name = fields.Char(required=True)
    session_id = link('exam.session', index=True)
    version = fields.Integer(required=True)
    papers = fields.Json(required=True)
    reason = fields.Text(required=True)
    actor_id = fields.Many2one('res.users', ondelete='restrict', required=True)
    changed_subjects = fields.Json()
    recipients = fields.Json()
    replaces_id = link('exam.release', required=False)
    reissue = fields.Boolean(string='Check tickets for reissue')
    _version = models.Constraint('UNIQUE(session_id,version)', 'Already published.')

    @api.model
    def _for_student(self, student, enrollment=None):
        sessions = student.env['gt.cu.exam.session'].sudo().search([
            ('company_id', '=', student.company_id.id), ('release_id', '!=', False)])
        result = []
        for session in sessions:
            release = session.release_id
            eligible = session._registrations(release.papers, enrollment if enrollment is not None else student.enrollment_ids)
            for paper in release.papers:
                if paper['subject'] in eligible.subject_id.ids:
                    result.append(dict(paper, version=release.version, session=session.name,
                                       kind=dict(KINDS)[session.kind]))
        return sorted(result, key=lambda p: p['start'])


class SubjectRequest(models.Model):
    _inherit = 'gt.cu.subject.request'

    @atomic
    def _review(self, reason=None):
        result = super()._review(reason)
        if reason is None:
            self.env['gt.cu.exam.session']._conflicts(self.company_id)
        return result


class Enrollment(models.Model):
    _inherit = 'gt.cu.enrollment'

    @atomic
    def _transition_status(self, operation, date, reason, expected_version):
        result = super()._transition_status(operation, date, reason, expected_version)
        if self.student_status == 'active':
            self.env['gt.cu.exam.session']._conflicts(self.company_id)
        return result

class Registration(models.Model):
    _inherit = 'gt.cu.registration'

    @atomic
    def _rebuild(self):
        previous = self.backlog
        result = super()._rebuild()
        if self.allocation_line_id and self.backlog and not previous:
            self.env['gt.cu.exam.session']._conflicts(self.company_id)
        return result

