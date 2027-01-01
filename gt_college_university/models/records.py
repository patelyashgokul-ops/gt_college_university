import logging
from odoo import api, fields, models
from odoo.tools.binary import BinaryBytes
from .foundation import link, require

_logger = logging.getLogger(__name__)


class Transcript(models.Model):
    _name = 'gt.cu.transcript'
    _inherit = 'gt.cu.record'
    _description = 'Issued transcript'
    _order = 'id desc'
    name = fields.Char(required=True)
    enrollment_id = link('enrollment')
    institution = fields.Char()
    student = fields.Char()
    student_number = fields.Char()
    program = fields.Char()
    issued_at = fields.Datetime(default=fields.Datetime.now)
    total = fields.Integer()
    line_ids = fields.One2many('gt.cu.transcript.line', 'transcript_id')
    replaces_id = link('transcript', required=False)
    reason = fields.Char()
    pdf = fields.Binary(attachment=False)
    _issue = models.Constraint('UNIQUE(company_id,name)', 'Issue number already exists.')
    _replace = models.Constraint('UNIQUE(replaces_id)', 'Reissue from the latest transcript.')

    def action_reprint(self):
        self._authorize('registrar')
        return dict(type='ir.actions.act_url', target='download',
                    url=f'/web/content/gt.cu.transcript/{self.id}/pdf/{self.name}.pdf?download=true')


class TranscriptLine(models.Model):
    _name = 'gt.cu.transcript.line'
    _inherit = 'gt.cu.record'
    _description = 'Issued transcript line'
    _rec_name = 'subject'
    transcript_id = link('transcript')
    revision_id = link('result.revision')
    term = fields.Char()
    subject = fields.Char()
    sitting_term = fields.Char()
    date = fields.Date()
    number = fields.Integer()
    grade = fields.Char()
    credits = fields.Integer()
    _line = models.Constraint('UNIQUE(transcript_id,revision_id)', 'Duplicate transcript entry.')


class Issue(models.TransientModel):
    _name = 'gt.cu.issue.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Issue transcript'
    enrollment_id = link('enrollment')
    replaces_id = link('transcript', required=False)
    reason = fields.Char()

    def action_issue(self):
        self._check()
        student = self.enrollment_id
        student._authorize('registrar')
        student._lock()
        if student.sudo().term_ids:
            student._require_final_issue()
        regs = student.registration_ids.sorted('id')
        regs._lock()
        docs = self.env['gt.cu.transcript'].search([('enrollment_id', '=', student.id)])
        require(docs[:1] == self.replaces_id and (not docs or (self.reason and self.reason.strip())),
                'Select the latest transcript and provide a replacement reason.')
        snapshots = []
        for reg in regs:
            revisions = reg._effective()
            winner = revisions.filtered('passed')[:1]
            require(winner == reg.award_ids.filtered('earned').revision_id, 'Review the credit ledger before issuance.')
            for rev in revisions:
                exam = rev.attempt_id.exam_id
                subject = reg.line_id.subject_id
                snapshots.append(dict(revision_id=rev.id, term=reg.term_id.name,
                                      subject=subject.code+' · '+reg.line_id.approved_name, sitting_term=exam.offering_id.term_id.name,
                                      date=exam.date, number=rev.attempt_id.number, grade=rev.grade,
                                      credits=reg.credits if rev == winner else 0))
        require(snapshots, 'Publish at least one result first.')
        doc = student._new('transcript', name=f'TR-{student.id:06}-{len(docs)+1:03}', enrollment_id=student.id,
                           institution=student.company_id.name, student=student.partner_id.name,
                           student_number=student.student_id.name or student.name,
                           program=student.program_id.name, total=sum(x['credits'] for x in snapshots),
                           replaces_id=self.replaces_id.id, reason=self.reason)
        for line in snapshots:
            doc._new('transcript.line', transcript_id=doc.id, **line)
        pdf, kind = self.env['ir.actions.report'].with_context(
            {}, allowed_company_ids=[student.company_id.id], force_report_rendering=True
        )._render_qweb_pdf('gt_college_university.transcript_report', [doc.id])
        require(kind == 'pdf' and pdf.startswith(b'%PDF'), 'Configure the PDF engine before issuance.')
        doc._put(pdf=BinaryBytes(pdf, filename=doc.name+'.pdf'))
        doc._audit(self.reason or 'First issue', self.replaces_id.id, doc.id)
        return doc._open()


class Report(models.AbstractModel):
    _name = 'report.gt_college_university.transcript_pdf'
    _description = 'Registrar transcript report'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['gt.cu.transcript'].browse(docids)
        docs.check_access('read')
        for doc in docs:
            doc._authorize('registrar')
        return dict(docs=docs, doc_ids=docs.ids, doc_model=docs._name)


class Reminder(models.AbstractModel):
    _name = 'gt.cu.reminder'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'Academic reminders'
    reminder_id = fields.Many2one('mail.activity', ondelete='set null', readonly=True)

    def _notify_due(self, domain, summary):
        for row in self.search(domain+[('reminder_id', '=', False)], limit=50, order='id'):
            try:
                with self.env.cr.savepoint():
                    row._lock()
                    if row.reminder_id:
                        continue
                    user = row.exam_id.offering_id.faculty_id if row._name == 'gt.cu.attempt' else row.attempt_id.exam_id.reviewer_id
                    row.with_user(user).check_access('read')
                    activity = row.with_context(mail_activity_quick_update=True).activity_schedule(
                        'mail.mail_activity_data_todo', user_id=user.id, summary=summary)
                    row._put(reminder_id=activity.id)
            except Exception:
                _logger.exception('College reminder deferred for %s %s', row._name, row.id)


class Attempt(models.Model):
    _name = 'gt.cu.attempt'
    _inherit = ['gt.cu.attempt', 'gt.cu.reminder']

    @api.model
    def _cron_due(self):
        for company in self.env['res.company'].sudo().search([]):
            attempts = self.sudo().with_context(allowed_company_ids=[company.id])
            today = fields.Date.today()
            attempts._notify_due([('company_id', '=', company.id), ('state', '=', 'draft'),
                                  ('exam_id.date', '<', today)], 'Submit overdue marks')
            attempts.env['gt.cu.result.revision']._notify_due([
                ('company_id', '=', company.id), ('state', '=', 'submitted'),
                ('create_date', '<', fields.Datetime.to_datetime(today))], 'Review pending marks')

    def _complete(self):
        self.sudo().reminder_id.unlink()


class Revision(models.Model):
    _name = 'gt.cu.result.revision'
    _inherit = ['gt.cu.result.revision', 'gt.cu.reminder']

    def _complete(self):
        self.sudo().reminder_id.unlink()


class ReportLayout(models.Model):
    _inherit = 'ir.actions.report'

    def _get_layout(self):
        # This report is self-contained, including when the HTTP worker is offline.
        if len(self) == 1 and self.report_name in ('gt_college_university.transcript_pdf',
                                                   'gt_college_university.academic_document_pdf',
                                                   'gt_college_university.application_pdf'):
            return self.env.ref('gt_college_university.transcript_layout')
        return super()._get_layout()
