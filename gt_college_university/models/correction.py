from odoo import api, fields, models
from odoo.exceptions import AccessError

from .breakdown import calculate
from .foundation import link, require
from .history import atomic


class SemesterResult(models.Model):
    _inherit = 'gt.cu.semester.result'
    correction_id = link('result.correction', required=False)


class Enrollment(models.Model):
    _inherit = 'gt.cu.enrollment'

    promotion_review_required = fields.Boolean(readonly=True)
    graduation_review_required = fields.Boolean(readonly=True)
    document_review_required = fields.Boolean(readonly=True)


class Revision(models.Model):
    _inherit = 'gt.cu.result.revision'

    current_attempt_ids = fields.One2many('gt.cu.attempt', 'current_id', readonly=True)

    @api.depends_context('correction_picker')
    @api.depends('name', 'attempt_id.name', 'grade', 'total')
    def _compute_display_name(self):
        super()._compute_display_name()
        if self.env.context.get('correction_picker'):
            for row in self:
                row.display_name = f'{row.attempt_id.name} / revision {row.id} / {row.total}/{row.grade}'

    def action_request_correction(self):
        self._authorize('examiner')
        require(self.state == 'published' and self.attempt_id.current_id == self,
                'Select the current published revision of the sitting.')
        return dict(type='ir.actions.act_window', name='Request Correction',
                    res_model='gt.cu.result.correction', views=[(False, 'form')],
                    context=dict(default_source_id=self.id))


class Correction(models.Model):
    _name = 'gt.cu.result.correction'
    _inherit = 'gt.cu.record'
    _description = 'Result correction'
    _order = 'id desc'
    _inputs = 'source_id proposed reason evidence'
    _editable = 'proposed reason evidence decision'

    name = fields.Char(readonly=True)
    source_id = link('result.revision', index=True, string='Published revision')
    proposed = fields.Char('Proposed external mark', required=True)
    reason = fields.Text(required=True)
    evidence = fields.Text('Evidence reference', required=True)
    requester_id = fields.Many2one('res.users', ondelete='restrict', readonly=True)
    reviewer_id = fields.Many2one('res.users', ondelete='restrict', readonly=True)
    requested_at = fields.Datetime(readonly=True)
    reviewed_at = fields.Datetime(readonly=True)
    decision = fields.Text('Review comments')
    state = fields.Selection([(x, x.title()) for x in ('draft', 'requested', 'returned', 'rejected', 'published')],
                             required=True, default='draft', readonly=True)
    baseline_id = link('result.release', required=False, readonly=True)
    release_id = link('result.release', required=False, readonly=True)
    replacement_id = link('result.revision', required=False, readonly=True)
    impact = fields.Text(readonly=True)
    frozen = fields.Json(readonly=True)

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        for vals in vals_list:
            source = self.env['gt.cu.result.revision'].browse(vals.get('source_id'))
            source._authorize('examiner')
            require(source.semester_result_id and source.state == 'published'
                    and source.attempt_id.current_id == source, 'Select a current published semester revision.')
        records = super().create(vals_list)
        for rec in records:
            rec._authorize('examiner')
            a = rec.source_id.attempt_id
            rec._put(requester_id=self.env.uid, name=f'{a.name} / revision {rec.source_id.id}')
        return records

    def _before_edit(self, vals):
        for rec in self:
            if set(vals) == {'decision'}:
                rec._reviewer()
            else:
                rec._owner()
                if 'decision' in vals:
                    raise AccessError('Only the reviewer may add review comments.')

    def _owner(self):
        self._authorize('examiner')
        if self.requester_id != self.env.user or self.state != 'draft':
            raise AccessError('Only the requesting officer may edit a draft.')

    def _reviewer(self):
        self._authorize('registrar')
        self.env['gt.cu.assignment']._approve_correction(self.requester_id)
        require(self.state == 'requested', 'Choose an outstanding request.')

    def _lock_sources(self):
        rec = self.sudo()
        a = rec.source_id.attempt_id
        reg = a.registration_id
        reg.enrollment_id._lock()
        self._lock()
        reg.student_term_id._lock()
        regs = reg.enrollment_id.registration_ids.filtered(lambda x: x.student_term_id and x.state == 'confirmed')
        regs._lock()
        regs.attempt_ids._lock()
        a.entry_id._lock()
        rec.source_id._lock()
        return rec

    def _proposal(self):
        source = self.source_id
        a = source.attempt_id
        entry = a.entry_id
        reg = a.registration_id
        term = reg.student_term_id
        old = source.semester_result_id
        rule = entry.session_id.rules_id
        require(self.reason and self.reason.strip() and self.evidence and self.evidence.strip(),
                'Enter a reason and evidence reference.')
        require(a.current_id == source and a.state == 'published' and not a.pending_id
                and source.state == 'published' and old.state == 'published'
                and source.company_id == self.company_id == reg.company_id
                and term.enrollment_id == reg.enrollment_id and term.published_id
                and entry.registration_id == reg and entry.result_id == source
                and reg.state == 'confirmed' and entry.state == 'registered'
                and entry.attendance == 'present' and not source.absent and a.counts,
                'The published source changed or is not a scored sitting. Request a fresh review.')
        require(self.proposed and self.proposed.isascii() and self.proposed.isdigit()
                and len(self.proposed) <= 10 and int(self.proposed) <= source.policy['external_max'],
                'Enter a whole external mark within the approved maximum.')
        value = int(self.proposed)
        require(value != source.written, 'The proposed mark is unchanged.')
        rows = [x for x in old.snapshot if x['attempt'] == a.id]
        require(len(rows) == 1, 'Review the original evidence.')
        row = rows[0]
        sheet = self.env['gt.cu.internal.sheet'].browse(row['sheet'])
        sheet._lock()
        require(sheet.state == 'locked' and sheet.version == row['version'] and sheet.approved_by
                and row['registration'] == reg.id and row['internal'] == source.internal
                and row['external'] == source.written and row['total'] == source.total
                and row['scale'] == source.policy == rule._snapshot_scale()
                and entry.source['cells'] == row['cells'] and entry.source['internal'] == source.internal
                and entry.external == str(entry.source['external']) and a.written == entry.external
                and a.internal == str(source.internal), 'Review changed or unapproved source evidence.')
        if row.get('new_mark'):
            fresh = self.env['gt.cu.repeat.mark'].browse(row['new_mark'])
            fresh._lock()
            require(fresh.state == 'locked' and fresh.approved_by.id == row['approved_by']
                    and int(fresh.raw) == source.internal, 'Review the replacement internal assessment.')
        rule._check_scale()
        decision = rule._grade(source.internal, value)
        proposed = dict(row, **decision, external=value, author=self.requester_id.id)
        data = old._weighted(reg.enrollment_id, {})
        obligations = [item for t in data['terms'].values() for item in t['rows']]
        target = [x for item in obligations for x in item['attempts'] if x['revision'] == source.id]
        require(len(target) == 1, 'Review the effective sitting history.')
        target[0].update(grade=decision['grade'], points=decision['points'], total=decision['total'],
                         outcome=decision['outcome'])
        after = calculate(obligations)
        prior = data['terms'][term.id]
        updated = after['terms'][term.id]
        selected = next(x['selected'] for x in updated['rows'] if x['registration'] == reg.id)
        impact = (f'{source.name} / sitting {a.number} / external {source.written} to {value}\n'
                  f'{source.total}/{source.grade} to {decision["total"]}/{decision["grade"]} / '
                  f'effective sitting {selected["number"]} ({selected["grade"]})\n'
                  f'Earned {prior["earned"]} to {updated["earned"]} / '
                  f'backlogs {prior["failures"]} to {updated["failures"]}\n'
                  f'SGPA {prior["gpa"]} to {updated["gpa"]} / '
                  f'CGPA {data["cumulative"]["gpa"]} to {after["cumulative"]["gpa"]}')
        return dict(row=proposed, release=term.published_id.id, latest=reg.enrollment_id.latest_release_id.id,
                    source=source.id, reason=self.reason, evidence=self.evidence, impact=impact,
                    entry=entry.source, sheet_approver=sheet.approved_by.id)

    @atomic
    def action_request(self):
        self._owner()
        rec = self._lock_sources()
        self._owner()
        frozen = rec._proposal()
        self._put(state='requested', frozen=frozen, impact=frozen['impact'], baseline_id=frozen['release'],
                  requested_at=fields.Datetime.now())
        self._audit('Requested result correction', self.source_id.id, self.id)
        return self._open()

    @atomic
    def _decline(self, state):
        self._reviewer()
        self._lock()
        self._reviewer()
        require(self.decision and self.decision.strip(), 'Provide review comments.')
        self._put(state=state, reviewer_id=self.env.uid, reviewed_at=fields.Datetime.now())
        self._audit('Correction ' + state, 'requested', state)
        return self._open()

    def action_return(self):
        return self._decline('returned')

    def action_reject(self):
        return self._decline('rejected')

    def _verify_replacement(self, result):
        line = result.line_ids
        require(self.state == 'requested' and result.baseline_id == result.student_term_id.published_id
                and result.baseline_id == self.baseline_id and result.snapshot == [self.frozen['row']]
                and line.supersedes_id == self.source_id and line.attempt_id == self.source_id.attempt_id
                and line.attempt_id.current_id == self.source_id and result.reviewed_by != self.requester_id
                and all(result[k] == v for k, v in result._repeat_totals().items()),
                'The approved correction changed. Review the evidence again.')

    @atomic
    def action_approve(self):
        self._authorize('registrar')
        self.env['gt.cu.assignment']._approve_correction(self.requester_id)
        rec = self._lock_sources()
        if rec.state == 'published':
            return self.release_id._open()
        self._reviewer()
        require(rec._proposal() == rec.frozen, 'Stale request. Return for fresh review.')
        source = rec.source_id
        a = source.attempt_id
        term = a.registration_id.student_term_id
        results = rec.env['gt.cu.semester.result'].search([('student_term_id', '=', term.id)])
        require(all(x.state in ('returned', 'published') for x in results),
                'Resolve pending semester review first.')
        version = max(results.mapped('version')) + 1
        row = rec.frozen['row']
        result = rec._new('semester.result', student_term_id=term.id, form_id=a.entry_id.form_id.id,
                          baseline_id=term.published_id.id, correction_id=rec.id,
                          name=f'{rec.name} / correction v{version}', version=version, state='approved',
                          author_id=rec.requester_id.id, submitted_by=rec.requester_id.id,
                          reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now(), snapshot=[row],
                          policy_details=source.semester_result_id.policy_details)
        revision = rec._new('result.revision', name=source.name, subject=source.subject, state='approved',
                            author_id=rec.requester_id.id, approved_by=self.env.uid, attempt_id=a.id,
                            semester_result_id=result.id, supersedes_id=source.id, policy=source.policy,
                            internal=source.internal, written=row['external'], external_display=str(row['external']),
                            total=row['total'], score_display=str(row['total']), grade=row['grade'],
                            points=row['points'], outcome=row['outcome'], passed=row['outcome'] == 'passed')
        a._put(pending_id=revision.id)
        a.entry_id._put(result_id=revision.id)
        result._put(**result._repeat_totals())
        result.with_env(self.env).action_publish_results()
        for prior in term.enrollment_id.term_ids.filtered(
                lambda t: t.semester_id.number >= term.semester_id.number and t.promotion_ids):
            prior._put(promotion_pending=True)
        term.enrollment_id._put(promotion_review_required=True, graduation_review_required=True,
                                document_review_required=True)
        self._put(state='published', release_id=result.publication_id.id, replacement_id=revision.id,
                  reviewer_id=self.env.uid, reviewed_at=fields.Datetime.now())
        self._audit('Republished result correction', source.id, revision.id)
        return self.release_id._open()
