from odoo import api, fields, models

from .foundation import link, require
from .history import atomic

KINDS = [('photo', 'Applicant Photo'), ('identity_proof', 'Identity Proof'), ('evidence', 'Marksheet')]
REASONS = [('unreadable', 'The file is unreadable. Upload a clearer copy.'),
           ('incomplete', 'Part of the document is missing. Upload the complete document.'),
           ('wrong', 'The file is for a different document. Upload the requested document.'),
           ('expired', 'The document has expired. Upload a current copy.')]


class ApplicationReview(models.Model):
    _inherit = 'gt.cu.application'

    document_ids = fields.One2many('gt.cu.application.document', 'application_id', readonly=True,
                                   groups='gt_college_university.group_admissions')
    documents_verified = fields.Boolean(compute='_documents_verified', compute_sudo=True, store=True)

    @api.depends('document_ids.current', 'document_ids.status', 'document_ids.kind')
    def _documents_verified(self):
        for app in self:
            docs = app.document_ids.filtered('current')
            app.documents_verified = (len(docs) == len(KINDS) and set(docs.mapped('kind')) == set(dict(KINDS))
                                      and all(doc.status == 'verified' for doc in docs))

    def _start_review(self):
        for kind, label in KINDS:
            self._new('application.document', application_id=self.id, kind=kind, revision=1,
                      content=self[kind], uploaded_by=self.submitted_by.id, uploaded_at=self.submitted_at)

    def action_document_review(self):
        self._authorize('admissions')
        action = self.env['ir.actions.actions']._for_xml_id('gt_college_university.action_document_review')
        action.update(domain=[('application_id', '=', self.id)], context={})
        return action


class ApplicationDocument(models.Model):
    _name = 'gt.cu.application.document'
    _inherit = 'gt.cu.record'
    _description = 'Admission Document Revision'
    _order = 'application_id desc, kind, revision desc'
    _rec_name = 'kind'

    application_id = link('application', readonly=True, index=True)
    applicant = fields.Char(related='application_id.applicant_name')
    intake_id = fields.Many2one(related='application_id.intake_id')
    application_state = fields.Selection(related='application_id.state')
    kind = fields.Selection(KINDS, string='Document', required=True, readonly=True)
    content = fields.Binary('File', attachment=False, readonly=True)
    revision = fields.Integer(required=True, readonly=True)
    current = fields.Boolean(default=True, readonly=True)
    uploaded_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    uploaded_at = fields.Datetime(readonly=True)
    status = fields.Selection([('pending', 'Pending'), ('returned', 'Correction Requested'), ('verified', 'Verified')],
                              default='pending', required=True, readonly=True)
    correction = fields.Selection(REASONS, string='Applicant Instructions', readonly=True)
    reason = fields.Text('Internal Review Note', readonly=True)
    reviewed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    reviewed_at = fields.Datetime(readonly=True)
    previous_id = link('application.document', required=False, readonly=True)
    _revision_unique = models.Constraint('UNIQUE(application_id, kind, revision)', 'Document revision already exists.')
    _current_unique = models.UniqueIndex('(application_id, kind) WHERE current')

    def _guard(self):
        self.ensure_one()
        self._authorize('admissions')
        app = self.application_id
        app._decision('admissions', ['submitted', 'returned'])
        self._lock()
        require(self.current, self.env._("Use the current revision of this document."))
        return app

    @atomic
    def action_verify(self):
        app = self._guard()
        if self.status == 'verified':
            return True
        require(self.status == 'pending' and self.content, self.env._("Upload the requested replacement first."))
        app._check_file(self.kind, self.content)
        self._put(status='verified', reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now())
        app._audit('Document verified', self.kind, self.revision)
        return True

    def _wizard(self, operation):
        self._authorize('admissions')
        return dict(type='ir.actions.act_window', name=self.env._("Request Correction") if operation == 'return'
                    else self.env._("Upload Replacement"), res_model='gt.cu.document.wizard', target='new',
                    views=[(False, 'form')], context=dict(default_document_id=self.id, default_operation=operation))

    def action_request_correction(self):
        return self._wizard('return')

    def action_upload(self):
        return self._wizard('upload')

    @atomic
    def _return_file(self, correction, reason):
        app = self._guard()
        require(self.status == 'pending', self.env._("Only a pending document can be returned."))
        require(correction in dict(REASONS) and reason and reason.strip(),
                self.env._("Select applicant instructions and record the reason for correction."))
        self._put(status='returned', correction=correction, reason=reason.strip(),
                  reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now())
        app._put(state='returned')
        app._audit('Document correction requested', f'{self.kind} v{self.revision}', correction)
        app._record_decision('returned', reason.strip(), self)
        return True

    @atomic
    def _replace(self, value):
        app = self._guard()
        require(self.status == 'returned' and app.state == 'returned',
                self.env._("Only a document returned for correction may be replaced."))
        require(value and value.content != getattr(self.content, 'content', None),
                self.env._("Choose a different file for the replacement."))
        app._check_file(self.kind, value)
        self._put(current=False)
        # Release the partial unique index before inserting the successor.
        self.flush_recordset(['current'])
        new = app._new('application.document', application_id=app.id, kind=self.kind, content=value,
                       revision=self.revision + 1, uploaded_by=self.env.uid,
                       uploaded_at=fields.Datetime.now(), previous_id=self.id)
        remaining = app.sudo().document_ids.filtered(lambda d: d.current and d.status == 'returned')
        app._put(**{self.kind: value}, upload_revision=app.upload_revision + 1,
                 state='returned' if remaining else 'submitted')
        app._audit('Document resubmitted', f'{self.kind} v{self.revision}', f'{self.kind} v{new.revision}')
        return True


class DocumentWizard(models.TransientModel):
    _name = 'gt.cu.document.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Review admission document'
    document_id = link('application.document', readonly=True)
    operation = fields.Selection([('return', 'Request Correction'), ('upload', 'Upload Replacement')],
                                 required=True, readonly=True)
    correction = fields.Selection(REASONS, string='Applicant Instructions')
    reason = fields.Text('Internal Review Note')
    replacement = fields.Binary(attachment=False)

    def action_confirm(self):
        self._check()
        if self.operation == 'return':
            return self.document_id._return_file(self.correction, self.reason)
        return self.document_id._replace(self.replacement)
