from odoo import fields, models
from odoo.exceptions import AccessError

from . import roles
from .foundation import link, require
from .history import atomic, required_reason


KINDS = [('test', 'Test'), ('assignment', 'Assignment'), ('practical', 'Practical'), ('project', 'Project')]


class Responsibility(models.Model):
    _inherit = 'gt.cu.responsibility'

    @atomic
    def _add_assessment(self, kind, title, maximum, version=0):
        self._authorize('faculty')
        line = self.sudo().line_id
        line._lock()
        if self.id not in self._personal_ids() or not line.with_env(self.env)._can_teach():
            raise AccessError('Select a current teaching assignment.')
        require(kind in dict(KINDS) and title.strip() and type(maximum) is int and maximum > 0,
                'Choose a type, a name and a positive whole maximum.')
        sheet = self.env['gt.cu.internal.sheet'].sudo().search([('line_id', '=', line.id)])
        policy = line.env['gt.cu.policy']._active_for(line.allocation_id.semester_id, roles.utc_today())
        require(policy, 'Activate the semester policy before adding assessments.')
        limit = policy.policy_snapshot['examination']['internal_max']
        if not sheet:
            sheet = self._new('internal.sheet', line_id=line.id, name=f'{line.code} - {line.name}',
                              policy_id=policy.id, maximum=limit, author_id=self.env.uid)
        sheet = sheet.with_env(self.env)
        sheet._guard(version, 'faculty')
        require(sheet.policy_id == policy and sheet._maximum() + maximum <= limit,
                'Component maxima exceed the active internal maximum.')
        require(title.strip().casefold() not in [a.name.casefold() for a in sheet.assessment_ids],
                'This assessment name is already in use.')
        sheet._new('assessment', name=title.strip(), sheet_id=sheet.id, kind=kind, maximum=maximum,
                   author_id=self.env.uid)
        sheet._record('Added ' + title.strip())
        return sheet


class InternalSheet(models.Model):
    _name = 'gt.cu.internal.sheet'
    _inherit = 'gt.cu.record'
    _description = 'Internal marks for an allocated subject'

    name = fields.Char(required=True)
    line_id = link('allocation.line', index=True)
    policy_id = link('policy')
    maximum = fields.Integer(required=True)
    author_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    state = fields.Selection([('draft', 'Draft'), ('submitted', 'Submitted'), ('returned', 'Returned'),
                              ('locked', 'Approved and locked')], default='draft', required=True)
    version = fields.Integer(default=0)
    approved_by = fields.Many2one('res.users', ondelete='restrict')
    approved_at = fields.Datetime()
    reason = fields.Text()
    assessment_ids = fields.One2many('gt.cu.assessment', 'sheet_id')
    mark_ids = fields.One2many('gt.cu.internal.mark', 'sheet_id')
    revision_ids = fields.One2many('gt.cu.internal.revision', 'sheet_id')
    _one = models.Constraint('UNIQUE(line_id)', 'An internal sheet already exists for this offering.')

    def _maximum(self):
        return sum(self.assessment_ids.mapped('maximum'))

    def _guard(self, version, role):
        self._authorize(role)
        self._lock()
        require(version == self.version, 'Another save changed the sheet. Reload before editing.')
        line = self.sudo().line_id
        if role == 'faculty':
            if not line.with_env(self.env)._can_teach():
                raise AccessError('Only the currently assigned professor may enter marks.')
            require(self.state in ('draft', 'returned'), 'Submitted and approved marks are read-only.')
        else:
            self.env['gt.cu.assignment']._approve_marks(self.author_id, line.allocation_id.department_id)
            authors = self.revision_ids.filtered(lambda r: r.contribution).actor_id
            if self.env.user in authors or self.author_id == self.env.user:
                raise AccessError('A different department head must review these marks.')
        policy = line.env['gt.cu.policy']._active_for(line.allocation_id.semester_id, roles.utc_today())
        require(policy and policy == self.policy_id and line.allocation_id in policy.approved_ids,
                'The active policy or offering has changed. Review the assessment.')

    def _roster(self):
        self.check_access('read')
        line = self.sudo().line_id
        return line.env['gt.cu.registration'].search([
            ('company_id', '=', self.company_id.id), ('allocation_line_id', '=', line.id),
            ('student_term_id.semester_id', '=', line.allocation_id.semester_id.id),
            ('enrollment_id.batch_id', '=', line.allocation_id.batch_id.id),
            ('subject_id', '=', line.subject_id.id), ('state', '=', 'confirmed'),
            ('enrollment_id.student_status', '=', 'active')], order='id')

    def _record(self, event, contribution=True):
        self._put(version=self.version + 1)
        self._new('internal.revision', sheet_id=self.id, version=self.version, event=event,
                  actor_id=self.env.uid, contribution=contribution,
                  snapshot=dict(state=self.state, components=[
                      [a.id, a.name, a.maximum] for a in self.assessment_ids],
                      marks=[[m.registration_id.id, m.assessment_id.id, m.raw or '', m.status]
                             for m in self.mark_ids]))
        self._audit(event, self.version - 1, self.version)

    def _grid(self, roster):
        marks = {(m.registration_id.id, m.assessment_id.id): m for m in self.mark_ids}
        rows = []
        for reg in roster:
            cells = [marks.get((reg.id, a.id)) for a in self.assessment_ids]
            complete = all(m and m.status == 'entered' for m in cells)
            rows.append(dict(reg=reg.id, student=reg.enrollment_id.partner_id.name,
                             number=reg.enrollment_id.name, cells=cells,
                             total=sum(int(m.raw) for m in cells) if complete else None))
        return rows

    @atomic
    def _save(self, version, entries, operation):
        self._guard(version, 'faculty')
        require(operation in ('validate', 'save', 'submit'), 'Unknown marks operation.')
        roster = self._roster()
        roster._lock()
        require(roster, 'No approved registrations for this offering.')
        maxima = {a.id: a.maximum for a in self.assessment_ids}
        valid = {(r.id, a) for r in roster for a in maxima}
        seen = set()
        updates = []
        for reg, aid, value in entries:
            key = (reg, aid)
            require(key in valid and key not in seen,
                    f'Unknown or duplicate registration {reg} or assessment {aid}.')
            seen.add(key)
            raw = value.strip()
            require(len(raw) <= 32, 'Enter a short numeric mark.')
            status = 'blank' if not raw else 'invalid'
            if raw.isascii() and raw.isdecimal() and int(raw) <= maxima[aid]:
                status, raw = 'entered', str(int(raw))
            updates.append((key, raw, status))
        require(seen == valid, 'The roster or assessments changed. Reload the sheet.')
        existing = {(m.registration_id.id, m.assessment_id.id): m for m in self.mark_ids}
        require(set(existing) <= valid, 'The roster changed after entry. Review existing registrations.')
        changed = False
        for key, raw, status in updates:
            mark = existing.get(key)
            if mark and (mark.raw or '') == raw:
                continue
            values = dict(raw=raw or False, status=status, entered_by=self.env.uid)
            if mark:
                mark._put(**values)
            else:
                self._new('internal.mark', sheet_id=self.id, registration_id=key[0], assessment_id=key[1], **values)
            changed = True
        errors = self._errors(roster)
        if operation == 'submit' and not errors:
            self._put(state='submitted')
            self._record('Submitted')
        elif changed:
            self._record('Draft saved')
        return errors

    def _errors(self, roster):
        errors = []
        if self._maximum() != self.maximum:
            errors.append(f'Assessment maxima must total {self.maximum}.')
        for index, row in enumerate(self._grid(roster), 1):
            for a, mark in zip(self.assessment_ids, row['cells']):
                if not mark or mark.status != 'entered':
                    errors.append(f"Row {index} - {a.name}: " + (
                        'Blank mark' if not mark or mark.status == 'blank' else f'Enter 0 to {a.maximum}'))
        return errors

    @atomic
    def _review(self, version, operation, reason=''):
        self._guard(version, 'hod')
        require(operation in ('return', 'approve', 'reopen'), 'Unknown decision.')
        require(self.state == ('locked' if operation == 'reopen' else 'submitted'), 'Check the review stage.')
        if operation == 'approve':
            roster = self._roster()
            roster._lock()
            require(roster and set(roster.ids) == set(self.mark_ids.registration_id.ids)
                    and not self._errors(roster), 'Roster or scores changed. Return for review.')
            self._put(state='locked', approved_by=self.env.uid, approved_at=fields.Datetime.now())
            self._record('Approved and locked', False)
        else:
            reason = required_reason(self, reason)
            if operation == 'reopen':
                require(not self.mark_ids.sudo().registration_id.attempt_ids.current_id.filtered(
                    lambda r: r.state == 'published'), 'Use the controlled correction process for published results.')
            self._put(state='returned', reason=reason, approved_by=False, approved_at=False)
            self._record(('Reopened: ' if operation == 'reopen' else 'Returned: ') + reason, False)


class Assessment(models.Model):
    _name = 'gt.cu.assessment'
    _inherit = 'gt.cu.record'
    _description = 'Internal assessment'
    sheet_id = link('internal.sheet', index=True)
    name = fields.Char(required=True)
    kind = fields.Selection(KINDS, required=True)
    maximum = fields.Integer(required=True)
    author_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    _unique = models.Constraint('UNIQUE(sheet_id, name)', 'Duplicate assessment.')


class Mark(models.Model):
    _name = 'gt.cu.internal.mark'
    _inherit = 'gt.cu.record'
    _description = 'Internal score'
    sheet_id = link('internal.sheet', index=True)
    assessment_id = link('assessment', index=True)
    registration_id = link('registration', index=True)
    raw = fields.Char()
    status = fields.Selection([('blank', 'Blank'), ('invalid', 'Invalid'), ('entered', 'Entered')], required=True)
    entered_by = fields.Many2one('res.users', required=True, ondelete='restrict')
    _cell = models.Constraint('UNIQUE(assessment_id, registration_id)', 'Duplicate assessment registration.')


class Revision(models.Model):
    _name = 'gt.cu.internal.revision'
    _inherit = 'gt.cu.record'
    _description = 'Internal marks history'
    _order = 'version desc'
    sheet_id = link('internal.sheet', index=True)
    version = fields.Integer(required=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    event = fields.Text(required=True)
    contribution = fields.Boolean()
    snapshot = fields.Json(required=True)
    _version = models.Constraint('UNIQUE(sheet_id, version)', 'Duplicate revision.')


class Registration(models.Model):
    _inherit = 'gt.cu.registration'

    def _can_withdraw(self):
        return super()._can_withdraw() and not self.env['gt.cu.internal.mark'].sudo().search_count([
            ('registration_id', '=', self.id)], limit=1)
