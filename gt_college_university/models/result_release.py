import json

from odoo import fields, models
from odoo.exceptions import UserError

from .foundation import link, require
from .history import atomic


class PublishedResult(models.Model):
    _name = 'gt.cu.result.release'
    _inherit = 'gt.cu.record'
    _description = 'Published semester result'
    _order = 'id desc'

    name = fields.Char(required=True)
    result_id = link('semester.result')
    student_term_id = link('student.term', index=True)
    enrollment_id = link('enrollment', index=True)
    student_id = link('student', index=True)
    prior_id = link('result.release', required=False)
    version = fields.Integer(required=True)
    published_at = fields.Datetime(required=True)
    publisher_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    reviewer_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    snapshot = fields.Json(required=True)
    breakdown = fields.Html(sanitize=True)
    _once = models.Constraint('UNIQUE(result_id)', 'Already published.')
    _number = models.Constraint('UNIQUE(student_term_id, version)', 'Duplicate release number.')

    def _queue_once(self):
        notice = self.env['gt.cu.result.notice'].sudo().search([('release_id', '=', self.id)])
        return notice or self._new('result.notice', release_id=self.id, recipient_id=self.student_id.partner_id.id)

    @atomic
    def action_retry_notice(self):
        self._authorize('registrar')
        self._lock()
        self.sudo()._queue_once()
        return self._open()

    def action_backlogs(self):
        self.ensure_one()
        self.check_access('read')
        ids = self.sudo().student_term_id.subject_ids.ids
        return dict(type='ir.actions.act_window', res_model='gt.cu.result.backlog',
                    name='Backlogs and clearances', views=[(False, 'list')],
                    domain=[('registration_id', 'in', ids)])

    def _portal_rows(self, student, enrollment=None):
        releases = self.sudo().search([('company_id', '=', student.company_id.id),
                                       ('student_id', '=', student.id),
                                       ('enrollment_id.student_id', '=', student.id),
                                       ('enrollment_id.partner_id', '=', student.partner_id.id)])
        return [dict(lines=r.snapshot['lines'], semester=r.snapshot['semester'], enrollment=r.snapshot['enrollment'],
                     term=r.snapshot['term'], total=r.snapshot['total'], maximum=r.snapshot['maximum'],
                     release=r.name, published=str(r.published_at),
                     cumulative=r.enrollment_id.latest_release_id.snapshot['cumulative'])
                for r in releases if r.student_term_id.published_id == r and (enrollment is None or r.enrollment_id == enrollment)]


class ResultNotice(models.Model):
    _name = 'gt.cu.result.notice'
    _inherit = 'gt.cu.record'
    _description = 'Result publication outbox'
    _rec_name = 'release_id'

    release_id = link('result.release')
    recipient_id = fields.Many2one('res.partner', required=True, ondelete='restrict')
    state = fields.Selection([('queued', 'Queued'), ('sent', 'Sent')], required=True, default='queued')
    _once = models.Constraint('UNIQUE(release_id)', 'Notice already queued.')


class ResultBacklog(models.Model):
    _name = 'gt.cu.result.backlog'
    _inherit = 'gt.cu.record'
    _description = 'Backlog and clearance'
    _rec_name = 'code'

    registration_id = link('registration')
    code = fields.Char(required=True)
    release_id = link('result.release')
    opened_id = link('result.release')
    revision_id = link('result.revision')
    state = fields.Selection([('active', 'Active'), ('cleared', 'Cleared')], required=True)
    _once = models.Constraint('UNIQUE(registration_id)', 'Already tracked for this registration.')


class StudentTerm(models.Model):
    _inherit = 'gt.cu.student.term'
    published_id = link('result.release', required=False)


class Enrollment(models.Model):
    _inherit = 'gt.cu.enrollment'
    latest_release_id = link('result.release', required=False)


class Registration(models.Model):
    _inherit = 'gt.cu.registration'
    effective_id = link('result.revision', required=False)

    def _post_obligation(self, release, row):
        selected = row['selected']
        revision = selected['revision'] if selected else False
        passed = bool(selected and selected['outcome'] == 'passed')
        failed = bool(selected and not passed)
        award = self.award_ids
        if passed and not award:
            award = self._new('credit.award', registration_id=self.id, credits=self.credits)
        if award:
            award._put(earned=passed, revision_id=revision if passed else False, credits=self.credits)
        backlog = self.env['gt.cu.result.backlog'].sudo().search([('registration_id', '=', self.id)])
        if failed or (backlog and passed):
            values = dict(release_id=release.id, revision_id=revision, state='active' if failed else 'cleared')
            if backlog:
                backlog._audit('Backlog reviewed', backlog.state, values['state'])
                backlog._put(**values)
            else:
                self._new('result.backlog', registration_id=self.id, code=row['code'], opened_id=release.id, **values)
        self._put(effective_id=revision, backlog=failed)


class SemesterResult(models.Model):
    _inherit = 'gt.cu.semester.result'

    publication_id = link('result.release', required=False)

    def action_view_published(self):
        self.ensure_one()
        self.check_access('read')
        require(self.state == 'published' and self.publication_id, 'Results not published.')
        self.publication_id.check_access('read')
        return self.publication_id._open()

    def _release_snapshot(self, data):
        term = data['terms'][self.student_term_id.id]
        lines = []
        for item in term['rows']:
            pick = item['selected']
            source = pick or item['attempts'][-1]
            rev = self.env['gt.cu.result.revision'].browse(source['revision'])
            lines.append(dict(code=item['code'], subject=item['title'], registration=item['registration'],
                              revision=rev.id, attempt=rev.attempt_id.id, sitting=source['number'],
                              history=[dict(number=a['number'], total=a['total'], grade=a['grade'],
                                            effective=a == pick, revision=a['revision']) for a in item['attempts']],
                              source=rev.semester_result_id.id, outcome=rev.outcome, credits=item['registered'],
                              earned=item['earned'], weighted=item['weighted'], grade=rev.grade or '-',
                              points=rev.points if pick else '-', internal=rev.internal,
                              external=rev.external_display, total=rev.score_display, reason=item['reason']))
        cumulative = data['cumulative']
        return json.loads(json.dumps(dict(lines=lines, enrollment=self.form_id.number,
                     semester=self.student_term_id.name, total=self.total, maximum=self.maximum,
                     internal=self.internal, external=self.external, candidate=self.id, evidence=self.snapshot,
                     term={k: v for k, v in term.items() if k != 'rows'}, cumulative=cumulative),
                     default=str))

    def _verify_marks(self):
        rows = {row['attempt']: row for row in self.snapshot}
        scored = [row for row in rows.values() if row['total'] is not None]
        if self.correction_id or self.form_id.session_id.kind != 'regular':
            require(len(rows) == len(self.line_ids), 'Check the changed papers.')
        else:
            require(len(rows) == len(self.line_ids) and self.absences == len(rows) - len(scored)
                and self.passes == sum(r['outcome'] == 'passed' for r in scored)
                and self.internal == sum(r['internal'] for r in scored)
                and self.external == sum(r['external'] for r in scored)
                and self.total == self.internal + self.external
                and self.maximum == sum(r['scale']['internal_max'] + r['scale']['external_max'] for r in scored),
                'Review changed semester totals.')
        for line in self.line_ids:
            row = rows.get(line.attempt_id.id)
            require(row and line.author_id.id == row['author'] and line.internal == row['internal']
                    and line.written == (row['external'] or 0) and line.absent == row['absent']
                    and line.name == row['code'] and line.subject == row['subject']
                    and line.external_display == ('Absent' if row['absent'] else str(row['external']))
                    and line.score_display == ('-' if row['total'] is None else str(row['total'])),
                    'Review changed marks before publication.')

    @atomic
    def action_publish_results(self):
        self._authorize('registrar')
        result = self.sudo()
        term = result.student_term_id
        enrollment = term.enrollment_id
        enrollment._lock()
        result._lock()
        self._authorize('registrar')
        if result.state == 'published':
            return self.action_view_published()
        require(result.state == 'approved' and result.reviewed_at and result.reviewed_by
                and result.reviewed_by not in (result.author_id | result.submitted_by | result.line_ids.author_id),
                'Require independent Registrar approval before publication.')
        term._lock()
        regs = enrollment.registration_ids.filtered(lambda r: r.student_term_id and r.state == 'confirmed')
        regs._lock()
        regs.attempt_ids._lock()
        result.line_ids._lock()
        require(result.line_ids and all(l.approved_by == result.reviewed_by for l in result.line_ids),
                'Review changed subject approvals.')
        result._verify()
        result._verify_marks()
        data = self._projection()
        summary = result._release_snapshot(data)
        previous = term.published_id
        version = (previous.version or 0) + 1
        now = fields.Datetime.now()
        release = result._new('result.release', result_id=self.id, student_term_id=term.id,
                              enrollment_id=enrollment.id, student_id=enrollment.student_id.id,
                              name=f'RES-{term.id:06}-v{version}', version=version, prior_id=previous.id,
                              published_at=now, publisher_id=self.env.uid, reviewer_id=result.reviewed_by.id,
                              snapshot=summary, breakdown=result._render_breakdown(data))
        for line in result.line_ids:
            if line.attempt_id.entry_id.reexam_id:
                line.attempt_id.entry_id.reexam_id._put(state='completed')
            line._put(state='published', published_at=now)
            line.attempt_id._put(state='published', pending_id=False, current_id=line.id)
        for row in data['terms'][term.id]['rows']:
            if row['registration'] in result.line_ids.attempt_id.registration_id.ids:
                regs.browse(row['registration'])._post_obligation(release, row)
        result.env['gt.cu.exam.session']._conflicts(result.company_id)
        term._put(published_id=release.id)
        enrollment._put(latest_release_id=release.id)
        result._put(state='published', publication_id=release.id)
        self._audit('Published semester result', previous.id, release.id)
        release._queue_once()
        return self.action_view_published()

    def action_publish_batch(self):
        for result in self:
            result._authorize('registrar')
        failed = []
        for result in self.sorted(lambda r: (r.sudo().student_term_id.enrollment_id.id, r.id)):
            try:
                result.action_publish_results()
            except UserError as error:
                failed.append(f'{result.name} - {error}')
        return dict(type='ir.actions.client', tag='display_notification',
                    params=dict(title='Retry these results' if failed else 'Results published',
                                message='\n'.join(failed) or 'All selected results are published.',
                                sticky=True, type='warning' if failed else 'success'))
