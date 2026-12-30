import re
from decimal import Decimal

from odoo import api, fields, models

from .foundation import link, require
from .history import atomic
from .document_review import REASONS
from .duplicate_review import OFFICER

OUTCOMES = [('withdrawn', 'Enrollment Withdrawn'), ('confirmed', 'Admission Confirmed'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('returned', 'Returned for Correction'),
            ('cancelled', 'Cancelled'), ('disqualified', 'Disqualified')]
STATUS = [('draft', 'Draft'), ('pending', 'Pending'), ('returned', 'Returned'), ('eligible', 'Eligible'),
          ('rejected', 'Rejected'), ('cancelled', 'Cancelled')]


class ProcessingIntake(models.Model):
    _inherit = 'gt.cu.intake'

    minimum_percentage = fields.Char('Minimum Admission Score (%)')

    @atomic
    def write(self, vals):
        if 'minimum_percentage' not in vals:
            return super().write(vals)
        self.check_access('write')
        require(len(vals) == 1, self.env._("Save the admission threshold separately."))
        raw = vals['minimum_percentage']
        require(isinstance(raw, str) and re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,2})?', raw.strip())
                and Decimal(raw) <= 100, self.env._("Enter a percentage from 0 to 100 with up to two decimals."))
        value = format(Decimal(raw), '.2f')
        for intake in self.sorted('id'):
            intake._authorize('registrar')
            intake._lock()
            require(intake.active and intake.state == 'active' and intake.session_id,
                    self.env._("Select an activated intake linked to an admission session."))
            if intake.minimum_percentage == value:
                continue
            require(not self.env['gt.cu.application.decision'].sudo().search_count([
                ('application_id.intake_id', '=', intake.id), ('outcome', 'in', ['approved', 'rejected'])], limit=1),
                self.env._("The minimum is frozen after the first approval or rejection."))
            intake._audit('Admission minimum configured', intake.minimum_percentage, value)
            intake._put(minimum_percentage=value)
        return True


class ApplicationProcessing(models.Model):
    _inherit = 'gt.cu.application'

    processing_status = fields.Selection(STATUS, compute='_processing_status', store=True, index=True)
    admission_minimum = fields.Char(related='intake_id.minimum_percentage', string='Minimum (%)')
    approved_at = fields.Datetime(readonly=True, copy=False)
    decision_ids = fields.One2many('gt.cu.application.decision', 'application_id', readonly=True, groups=OFFICER)
    review_message = fields.Text(compute='_review_message', groups=OFFICER)
    public_outcome = fields.Char(readonly=True, copy=False)

    @api.depends('state', 'approved_at')
    def _processing_status(self):
        for app in self:
            if app.state == 'withdrawn':
                app.processing_status = 'cancelled'
            elif app.state in ('draft', 'returned', 'rejected'):
                app.processing_status = app.state
            else:
                app.processing_status = 'eligible' if app.approved_at or app.state == 'admitted' else 'pending'

    def _meets_minimum(self):
        # Compare the original marks, including fractional marks near a rounded boundary.
        return Decimal(self.marks) * 100 >= Decimal(self.maximum) * Decimal(self.admission_minimum)

    def _missing_checks(self):
        issues = []
        if not self.admission_minimum:
            issues.append(self.env._("Ask the Registrar to set the intake minimum."))
        if not self.submitted_at or not self.marks or not self.maximum or not self.session_id:
            issues.append(self.env._("A complete submission with marks and a session is required."))
        if not self.documents_verified:
            issues.append(self.env._("Verify all current documents in Document Review."))
        if self.identity_status not in ('clear', 'linked', 'duplicate'):
            issues.append(self.env._("Resolve identity in Duplicate Review."))
        return issues

    @api.depends('state', 'admission_minimum', 'documents_verified', 'identity_status', 'marks', 'maximum',
                 'submitted_at', 'session_id', 'public_outcome')
    def _review_message(self):
        for app in self:
            if app.state == 'returned':
                app.review_message = self.env._("Awaiting document corrections.")
            elif app.state != 'submitted':
                app.review_message = app.public_outcome or self.env._("No pending submission.")
            elif issues := app._missing_checks():
                app.review_message = '\n'.join(issues)
            elif app.identity_status == 'duplicate':
                app.review_message = self.env._("Confirmed repeat submission. Review for rejection.")
            elif not app._meets_minimum():
                app.review_message = self.env._("Below the intake minimum using unrounded marks. Review for rejection.")
            else:
                app.review_message = self.env._("The application meets the approval requirements.")

    def action_processing(self):
        self._authorize('admissions')
        return dict(self._open(), views=[(self.env.ref('gt_college_university.processing_form').id, 'form')])

    def _record_decision(self, outcome, reason, document=None):
        self.ensure_one()
        suffix = f'returned-{document.id}' if document else outcome
        return self._new('application.decision', name=f'{self.name}/{suffix}', application_id=self.id,
                         outcome=outcome, reason=reason, actor_id=self.env.uid, decided_at=fields.Datetime.now(),
                         document_id=document.id if document else False, score=self.score,
                         minimum=self.admission_minimum, identity=self.identity_status,
                         documents_verified=self.documents_verified)

    @atomic
    def _final_decision(self, approve, reason=None):
        self._decision('admissions', ['submitted', 'verified', 'rejected', 'waitlisted', 'offered', 'admitted'])
        if (approve and self.approved_at and self.state != 'rejected') or (not approve and self.state == 'rejected'):
            return True
        require(self.state == 'submitted', self.env._("Only pending submissions can receive a final decision."))
        issues = self._missing_checks()
        require(not issues, '\n'.join(issues))
        require(self._percentage() == self.score, self.env._("Check the submitted marks and percentage."))
        duplicate = self.identity_status == 'duplicate'
        if not duplicate:
            self._require_identity()
        qualifies = self._meets_minimum()
        if approve:
            require(not duplicate, self.env._("A duplicate submission cannot be approved."))
            require(qualifies, self.env._("The marks are below the intake minimum."))
            outcome = 'approved'
            reason = self.env._("All documents, identity and score requirements met.")
            message = self.env._("Eligible for merit consideration. Admission is not yet confirmed.")
        else:
            require(reason and reason.strip(), self.env._("Record a rejection reason."))
            require(duplicate or not qualifies, self.env._("No verified reason for ineligibility was found."))
            outcome = 'rejected'
            reason = reason.strip()
            message = (self.env._("An application for this session and program is already on record.")
                       if duplicate else self.env._("Your marks are below the required minimum of %s%%.", self.admission_minimum))
        event = self._record_decision(outcome, reason)
        self._audit('Application ' + outcome, self.state, event.name)
        self._put(state='verified' if approve else 'rejected', approved_at=event.decided_at if approve else False,
                  public_outcome=message)
        return True

    def action_approve(self):
        return self._final_decision(True)

    def _processing_wizard(self, operation):
        self._authorize('admissions')
        require(self.state == 'submitted', self.env._("Choose a pending submission."))
        return dict(type='ir.actions.act_window', name=self.env._("Reject") if operation == 'reject'
                    else self.env._("Return for Correction"), res_model='gt.cu.processing.wizard',
                    views=[(False, 'form')], target='new',
                    context=dict(default_operation=operation, default_application_id=self.id))

    def action_reject(self):
        return self._processing_wizard('reject')

    def action_return_for_correction(self):
        return self._processing_wizard('return')


class ApplicationDecision(models.Model):
    _name = 'gt.cu.application.decision'
    _inherit = 'gt.cu.record'
    _description = 'Application Decision Event'
    _order = 'id desc'

    name = fields.Char('Event Reference', readonly=True, required=True)
    application_id = link('application', readonly=True, index=True)
    document_id = link('application.document', readonly=True, required=False)
    outcome = fields.Selection(OUTCOMES, required=True, readonly=True)
    reason = fields.Text(readonly=True, required=True)
    actor_id = fields.Many2one('res.users', readonly=True, required=True, ondelete='restrict')
    decided_at = fields.Datetime(readonly=True, required=True)
    score = fields.Float('Score (%)', readonly=True)
    minimum = fields.Char('Minimum (%)', readonly=True)
    identity = fields.Char('Identity Review', readonly=True)
    documents_verified = fields.Boolean(readonly=True)
    _event = models.Constraint('UNIQUE(company_id,name)', 'This decision was already recorded.')
    _final = models.UniqueIndex("(application_id) WHERE outcome IN ('approved','rejected')")


class ProcessingWizard(models.TransientModel):
    _name = 'gt.cu.processing.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Application decision'

    application_id = link('application', readonly=True)
    operation = fields.Selection([('return', 'Return for Correction'), ('reject', 'Reject')], required=True, readonly=True)
    document_id = link('application.document', required=False)
    correction = fields.Selection(REASONS, string='Applicant Instructions')
    reason = fields.Text('Internal Reason', required=True)

    def action_confirm(self):
        self._check()
        if self.operation == 'reject':
            self.application_id._final_decision(False, self.reason)
        else:
            require(self.document_id and self.document_id.application_id == self.application_id,
                    self.env._("Choose a pending document on this application."))
            self.document_id._return_file(self.correction, self.reason)
        return {'type': 'ir.actions.act_window_close'}
