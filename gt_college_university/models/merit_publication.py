from odoo import api, fields, models
from odoo.tools.binary import BinaryBytes

from .foundation import link, require
from .history import atomic, required_reason

REGISTRAR = 'gt_college_university.group_registrar'


class MeritPublication(models.Model):
    _inherit = 'gt.cu.seat.list'

    publication_state = fields.Selection([
        ('draft', 'Provisional'), ('reviewed', 'Reviewed'),
        ('approved', 'Approved'), ('published', 'Published')],
        default='draft', required=True, readonly=True, index=True)
    reviewed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    reviewed_at = fields.Datetime(readonly=True)
    approved_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    approved_at = fields.Datetime(readonly=True)
    published_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    published_at = fields.Datetime(readonly=True)
    institution_label = fields.Char(readonly=True)
    intake_label = fields.Char(readonly=True)
    approver_label = fields.Char(readonly=True)
    merit_pdf = fields.Binary(attachment=False, readonly=True, groups=REGISTRAR)
    waiting_pdf = fields.Binary(attachment=False, readonly=True, groups=REGISTRAR)

    def _check_publication(self):
        intake = self.intake_id
        run = self.run_id
        require(not run.tie_count and not self.entry_ids.line_id.filtered('tied'),
                self.env._("Resolve outstanding ties before publication."))
        require(intake.capacity == self.capacity == run.capacity and self.capacity > 0
                and self.free_seats == intake._available() >= 0,
                self.env._("Capacity or placements changed. Refresh the allocation before review."))
        require(self.current and run.intake_id == intake and run._current_pool(),
                self.env._("This allocation is stale. Recalculate merit and review the new allocation."))
        entries = self.entry_ids.sorted('rank')
        pool = intake._merit_pool()
        require(entries and len(entries) == len(pool) and set(entries.line_id.application_id.ids) == set(pool.ids),
                self.env._("Publication requires a complete, nonempty eligible list."))
        selected = min(self.free_seats, len(entries))
        require(self.selected_count == selected and self.waiting_count == len(entries) - selected,
                self.env._("Selection totals have changed. Refresh the waiting list."))
        for i, entry in enumerate(entries, 1):
            line = entry.line_id
            app = line.application_id
            app._require_identity()
            require(line.run_id == run and app.partner_id.active and app.approved_at == line.approved_at
                    and app.rank == line.rank == entry.rank and app.state == 'waitlisted'
                    and entry.position == max(0, i - selected)
                    and entry.decision == ('selected' if i <= selected else 'waiting'),
                    self.env._("Check eligibility and rank for %s before publication.", entry.name))

    def _publication_lock(self):
        self._authorize('registrar')
        self.intake_id._lock()
        self._lock()

    @atomic
    def action_review(self):
        self._publication_lock()
        require(self.publication_state == 'draft', self.env._("Review a provisional allocation."))
        self._check_publication()
        self._put(publication_state='reviewed', reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now())
        self._audit('Merit and waiting lists reviewed', 'draft', self.name)
        return True

    @atomic
    def action_approve(self):
        self._publication_lock()
        require(self.publication_state == 'reviewed', self.env._("Review both lists before approval."))
        self._check_publication()
        self._put(publication_state='approved', approved_by=self.env.uid, approved_at=fields.Datetime.now(),
                  institution_label=self.company_id.name, intake_label=self.intake_id.display_name,
                  approver_label=self.env.user.name)
        self._audit('Merit and waiting lists approved', 'reviewed', self.name)
        return True

    def _publication_pdf(self, report, code):
        content, kind = self.env['ir.actions.report'].with_context(
            {}, allowed_company_ids=[self.company_id.id], force_report_rendering=True
        )._render_qweb_pdf('gt_college_university.' + report, [self.id])
        require(kind == 'pdf' and content.startswith(b'%PDF'), self.env._("Check the PDF engine."))
        return BinaryBytes(content, filename=self._pdf_name(code))

    def _pdf_name(self, code):
        return f'{code}-{self.intake_id.id}-v{self.number}.pdf'

    @atomic
    def action_publish(self):
        self._publication_lock()
        if self.publication_state == 'published':
            return self._open()
        require(self.publication_state == 'approved', self.env._("Approve both lists before publication."))
        self._check_publication()
        self._put(publication_state='published', published_by=self.env.uid, published_at=fields.Datetime.now())
        self._put(merit_pdf=self._publication_pdf('merit_report', 'R03'),
                  waiting_pdf=self._publication_pdf('waiting_report', 'R04'))
        self._audit('Merit and waiting lists published', 'approved', self.name)
        return self._open()

    def _check_print(self):
        self._authorize('registrar')
        require(self.publication_state == 'published', self.env._("Only published lists can be printed."))

    def _download_list(self, field, code):
        self._check_print()
        return dict(type='ir.actions.act_url', target='download',
                    url=f'/web/content/{self._name}/{self.id}/{field}/{self._pdf_name(code)}?download=true')

    def action_print_merit(self):
        return self._download_list('merit_pdf', 'R03')

    def action_print_waiting(self):
        return self._download_list('waiting_pdf', 'R04')


class PublishedApplication(models.Model):
    _inherit = 'gt.cu.application'

    offer_list_id = link('seat.list', required=False, readonly=True)

    def _published_entry(self):
        self.ensure_one()
        return self.env['gt.cu.seat.entry'].search([
            ('line_id.application_id', '=', self.id), ('list_id.run_id', '=', self.run_id.id),
            ('list_id.publication_state', '=', 'published')], order='id desc', limit=1)

    @atomic
    def action_disqualify(self):
        self._decision('registrar', ['waitlisted'])
        require(self.approved_at and self.run_id and not self.env['gt.cu.seat.entry'].search_count([
            ('line_id.application_id', '=', self.id), ('list_id.publication_state', '=', 'published')], limit=1),
            self.env._("Only unpublished ranked applications can be disqualified here."))
        reason = required_reason(self, self.reason)
        self._record_decision('disqualified', reason)
        self._change('rejected', reason)
        self._put(rank=0, run_id=False, public_outcome=self.env._("Eligibility was withdrawn after review."))
        return True


class MeritReport(models.AbstractModel):
    _name = 'report.gt_college_university.merit_pdf'
    _description = 'Published merit list'

    @api.model
    def _get_report_values(self, docids, data=None):
        require(docids and len(docids) == 1, self.env._("Print one published version at a time."))
        doc = self.env['gt.cu.seat.list'].browse(docids)
        doc._check_print()
        waiting = self._name == 'report.gt_college_university.waiting_pdf'
        rows = doc.waiting_ids if waiting else doc.selected_ids
        return dict(docs=doc, doc_ids=doc.ids, doc_model=doc._name, waiting=waiting,
                    pages=[rows[i:i + 20] for i in range(0, len(rows), 20)] or [rows], total=len(rows))


class WaitingReport(models.AbstractModel):
    _name = 'report.gt_college_university.waiting_pdf'
    _inherit = 'report.gt_college_university.merit_pdf'
    _description = 'Published waiting list'
