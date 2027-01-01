from hashlib import sha256

from odoo import fields, models
from odoo.tools.binary import BinaryBytes

from .foundation import link, require
from .history import atomic

KINDS = [('semester', 'Semester Marksheet'), ('consolidated', 'Consolidated Marksheet'),
         ('transcript', 'Academic Transcript'), ('card', 'Student ID Card'), ('certificate', 'Bonafide Certificate')]
MODES = [('all', 'All Attempts'), ('effective', 'Effective Result')]
PRIVATE = 'base.group_system'


class AcademicDocument(models.Model):
    _name = 'gt.cu.academic.document'
    _inherit = 'gt.cu.record'
    _description = 'Issued academic record'
    _order = 'id desc'

    name = fields.Char(required=True)
    kind = fields.Selection(KINDS, required=True)
    enrollment_id = link('enrollment', index=True)
    student_id = link('student', index=True)
    release_id = link('result.release', required=False)
    period = fields.Char(required=True)
    series = fields.Char(required=True, index=True)
    mode = fields.Selection(MODES)
    version = fields.Integer(required=True)
    prior_id = link('academic.document', required=False)
    issuer_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    issued_at = fields.Datetime(required=True)
    snapshot = fields.Json(required=True, groups=PRIVATE)
    pdf = fields.Binary(attachment=False, required=True, groups=PRIVATE)
    _unique_version = models.Constraint('UNIQUE(enrollment_id,series,version)', 'Duplicate issue version.')
    _unique_number = models.Constraint('UNIQUE(company_id,name)', 'Duplicate issue number.')

    def _owner_access(self):
        self.ensure_one()
        self.check_access('read')
        self._authorize('examiner' if self.kind == 'semester' and
                        'registrar' not in self.env['gt.cu.assignment']._current().mapped('role') else 'registrar')

    def action_download(self):
        self._owner_access()
        return dict(type='ir.actions.act_url', target='download', url=f'/college/record/{self.id}')

    def _released(self, student):
        rows = self.sudo().search([('student_id', '=', student.id), ('company_id', '=', student.company_id.id),
                                   ('enrollment_id.student_id', '=', student.id),
                                   ('enrollment_id.partner_id', '=', student.partner_id.id)])
        return rows - rows.prior_id


class Release(models.Model):
    _inherit = 'gt.cu.result.release'

    def action_marksheet(self):
        self._authorize('examiner')
        return dict(type='ir.actions.act_window', name='Semester Marksheet', target='new',
                    res_model='gt.cu.record.issue.wizard', views=[(False, 'form')],
                    context=dict(default_kind='semester', default_release_id=self.id))


class DocumentWizard(models.TransientModel):
    _name = 'gt.cu.record.issue.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Prepare academic record'

    kind = fields.Selection(KINDS, required=True)
    enrollment_id = link('enrollment', required=False)
    release_id = link('result.release', required=False)
    year_id = link('academic.year', required=False)
    purpose = fields.Char()
    valid_until = fields.Date()
    mode = fields.Selection(MODES, string='History mode')
    final = fields.Boolean('Final record')
    payload = fields.Json(groups=PRIVATE)
    portrait = fields.Binary(attachment=False, groups=PRIVATE)
    preview_pdf = fields.Binary(attachment=False, groups=PRIVATE)

    def _source(self):
        self._check()
        require(self.env.company == self.company_id, 'Select the issuing institution.')
        if self.kind == 'semester':
            require(self.release_id, 'Choose a published semester result.')
            self.release_id._authorize('examiner')
            e = self.release_id.sudo().enrollment_id
        else:
            require(self.enrollment_id, 'Choose an enrollment.')
            self.enrollment_id._authorize('registrar')
            e = self.enrollment_id.sudo()
        e._lock()
        require(e.company_id == self.company_id and e.student_id and e.student_id.company_id == e.company_id
                and e.student_id.partner_id == e.partner_id and e.partner_id.active and e.partner_id.name
                and e.name and e.student_id.name and e.batch_id and e.program_id == e.batch_id.program_id,
                'Verify the student identity, program and enrollment.')
        return e

    def _identity(self, e, data):
        e._require_active()
        year = self.year_id
        today = fields.Date.today()
        require(year and year in e.term_ids.semester_id.year_id and year.company_id == e.company_id
                and year.start_date <= today <= year.end_date,
                'Choose a current academic year assigned to this enrollment.')
        require(self.valid_until and today <= self.valid_until <= year.end_date,
                'Choose a validity date from today through the academic year end.')
        require(self.purpose and self.purpose.strip(), 'Provide the purpose of this document.')
        require(e.student_id.photo, 'Add a verified student photograph.')
        data.update(year=year.id, period=year.name, purpose=self.purpose.strip(), until=str(self.valid_until),
                    photo=sha256(e.student_id.photo.content).hexdigest())
        return f'{self.kind}-{year.id}'

    def _academic(self, e, data):
        if self.kind == 'semester':
            release = self.release_id.sudo()
            require(release == release.student_term_id.published_id and release.enrollment_id == e,
                    'Open the current published semester. Use Download for an earlier issue.')
            terms = release.student_term_id
        else:
            terms = e.term_ids.filtered('published_id').sorted(lambda t: t.semester_id.number)
            require(terms, 'No published results for this enrollment.')
            if self.final:
                self.enrollment_id._require_final_issue()
                data.update(completion=e.completion_id.id, completed=str(e.status_since))
        rows, cumulative, source = self._published_data(e, terms)
        if self.kind == 'consolidated' or (self.kind == 'transcript' and self.final):
            expected = e.batch_id.total_semesters if self.final else len(rows)
            require([r['number'] for r in rows] == list(range(1, expected+1)),
                    'Missing published semester. Review gaps before consolidation or final issue.')
        if self.kind != 'semester':
            require(round(sum(float(r['summary']['earned']) for r in rows), 2) == float(cumulative['earned']),
                    'Check the cumulative total against the published releases.')
            if self.final:
                require(float(cumulative['earned']) == e.completion_id.earned,
                        'Review the approved completion credits before issue.')
        single = self.kind == 'semester'
        data.update(terms=rows, period=terms.name if single else 'Semesters ' + ', '.join(str(r['number']) for r in rows),
                    final=bool(self.final and not single), mode=self.mode if self.kind == 'transcript' else False,
                    cumulative=cumulative if not single else rows[0]['summary'],
                    cumulative_source=source if not single else rows[0]['release'])
        return f'semester-{terms.id}' if single else self.kind

    def _published_data(self, e, terms):
        rows = []
        for term in terms:
            rel = term.published_id
            require(rel.enrollment_id == e and rel.student_id == e.student_id and rel.company_id == e.company_id
                    and rel.student_term_id == term and rel.result_id.state == 'published',
                    'Verify ownership of all published releases.')
            policy = rel.result_id.form_id.session_id.rules_id.policy_id
            require(policy.activated_on and policy.semester_id == term.semester_id,
                    'Review the approved history policy.')
            if self.kind == 'transcript':
                require(self.mode and (self.mode == 'effective' or policy.transcript_mode == 'all'),
                        'Select a history mode permitted by every published semester.')
            ticket = term.subject_ids.attempt_ids.entry_id.form_id.ticket_ids.sorted('id')[:1]
            lines = []
            for line in rel.snapshot['lines']:
                # Earlier releases stored a single sitting directly on the published line.
                history = line.get('history') or [dict(line, number=line['sitting'])]
                for item in history:
                    effective = item['revision'] == line['revision']
                    if not effective and not (self.kind == 'transcript' and self.mode == 'all'):
                        continue
                    lines.append(dict(code=line['code'], title=line['subject'], number=item['number'],
                                      revision=item['revision'], total=item['total'], grade=item['grade'] or '-',
                                      counted=effective, internal=line['internal'] if effective else '-',
                                      external=line['external'] if effective else '-',
                                      credits=line['earned'] if effective else '0',
                                      points=line['points'] if effective else '-'))
            rows.append(dict(term=term.id, number=term.semester_id.number, name=term.name,
                             release=rel.id, reference=rel.name, policy=policy.id, version=policy.version,
                             approved_mode=policy.transcript_mode, ticket=ticket.name or '', lines=lines,
                             total=rel.snapshot['total'], maximum=rel.snapshot['maximum'],
                             summary=rel.snapshot['term']))
        return rows, e.latest_release_id.snapshot['cumulative'], e.latest_release_id.id

    def _prepare(self):
        e = self._source()
        data = dict(kind=self.kind, title=dict(KINDS)[self.kind], institution=e.company_id.name,
                    student=e.partner_id.name, student_number=e.student_id.name, enrollment=e.name,
                    program=e.program_id.name, batch=e.batch_id.name)
        series = (self._identity(e, data) if self.kind in ('card', 'certificate') else self._academic(e, data))
        previous = self.env['gt.cu.academic.document'].sudo().search(
            [('enrollment_id', '=', e.id), ('series', '=', series)], limit=1)
        return e, series, data, previous

    def _render(self, e, data, number, date):
        wizard = self.sudo()
        wizard.write(dict(payload=dict(data, issue=number, date=str(date), issuer=self.env.user.name),
                          portrait=e.student_id.photo if data.get('photo') else False))
        content, kind = wizard.env['ir.actions.report'].with_context(
            {}, allowed_company_ids=e.company_id.ids, force_report_rendering=True
        )._render_qweb_pdf('gt_college_university.academic_document_report', [wizard.id])
        require(kind == 'pdf' and content.startswith(b'%PDF'), 'Verify the academic PDF engine.')
        return BinaryBytes(content, filename=number + '.pdf')

    @atomic
    def action_preview(self):
        e, series, data, previous = self._prepare()
        self.sudo().preview_pdf = self._render(e, data, 'PREVIEW', fields.Date.today())
        return dict(type='ir.actions.act_url', target='new', url=f'/college/record-preview/{self.id}')

    @atomic
    def action_issue(self):
        e, series, data, previous = self._prepare()
        if previous and previous.snapshot == data:
            return previous.with_env(self.env)._open()
        version = (previous.version or 0) + 1
        number = f'{series.upper()}-{e.id:06}-V{version}'
        now = fields.Datetime.now()
        pdf = self._render(e, data, number, now.date())
        doc = e._new('academic.document', name=number, enrollment_id=e.id, student_id=e.student_id.id,
                     series=series, kind=self.kind, mode=data.get('mode'), version=version,
                     release_id=self.release_id.id if self.kind == 'semester' else False,
                     period=data['period'], prior_id=previous.id, issuer_id=self.env.uid,
                     issued_at=now, snapshot=data, pdf=pdf)
        self._audit_issue(e, previous, doc)
        return doc.with_env(self.env)._open()

    def _audit_issue(self, e, previous, doc):
        e.with_env(self.env)._audit('Issued ' + doc.name, previous.id, doc.id)
