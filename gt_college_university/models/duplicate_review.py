import re
from hashlib import sha256

from odoo import fields, models
from odoo.exceptions import AccessError

from .foundation import link, require
from .history import atomic

OFFICER = 'gt_college_university.group_admissions'
DECISIONS = [('pending', 'Pending'), ('distinct', 'Distinct'), ('linked', 'Linked'), ('source', 'Linked to this person')]
OPERATIONS = [('check', 'Check Duplicate'), ('linked', 'Link Existing'), ('distinct', 'Mark Distinct')]


def person_digest(company_id, code):
    return sha256(f'{company_id}:{code}'.encode()).hexdigest()


def normalized(value):
    return ' '.join((value or '').casefold().split())


class ApplicationIdentity(models.Model):
    _inherit = 'gt.cu.application'

    identity_status = fields.Selection([
        ('unchecked', 'Not Checked'), ('pending', 'Review Required'), ('clear', 'Clear'),
        ('linked', 'Linked Existing'), ('duplicate', 'Duplicate Submission')],
        string='Identity Review', default='unchecked', required=True, readonly=True, index=True)
    person_key = fields.Char(readonly=True, groups='base.group_system', index=True, copy=False)
    key_checked_by = fields.Many2one('res.users', readonly=True, ondelete='restrict', groups=OFFICER)
    key_checked_at = fields.Datetime(readonly=True, groups=OFFICER)
    identity_source_id = link('application', required=False, readonly=True, groups='base.group_system')
    match_ids = fields.One2many('gt.cu.duplicate.review', 'application_id', readonly=True, groups=OFFICER)

    def _admission_partner(self):
        self.ensure_one()
        return self.sudo().identity_source_id.partner_id or self.partner_id

    def _require_identity(self):
        self.ensure_one()
        require(self.identity_status in ('clear', 'linked') and self.sudo().person_key and self.documents_verified,
                self.env._("Complete document and duplicate review before proceeding."))
        require(self._admission_partner().active, self.env._("The verified contact is archived."))
        source = self.sudo().identity_source_id
        require(not source or (source.identity_status == 'clear' and source.person_key == self.sudo().person_key),
                self.env._("Resolve the linked identity before proceeding."))

    def _identity_lock(self):
        self._authorize('admissions')
        self._decision('admissions', ['submitted', 'returned', 'verified', 'waitlisted', 'offered'])
        # Serialize identity assignments across intakes of the same institution.
        self.env.cr.execute('UPDATE res_company SET write_date=write_date WHERE id=%s', (self.company_id.id,))
        require(self.session_id, self.env._("A session-linked application is required."))

    def _identity_wizard(self, operation, review=None):
        self._authorize('admissions')
        return dict(type='ir.actions.act_window', name=dict(OPERATIONS)[operation], target='new',
                    res_model='gt.cu.duplicate.wizard', views=[(False, 'form')],
                    context=dict(default_operation=operation, default_application_id=self.id,
                                 default_review_id=review.id if review else False))

    def action_check_duplicate(self):
        return self._identity_wizard('check')

    def _matches(self):
        """Contact signals locate candidates. Only a verified person key can establish identity."""
        app = self.sudo()
        rows = app.search([('company_id', '=', app.company_id.id), ('id', '!=', app.id),
                           ('identity_source_id', '=', False),
                           # A cancelled admission retains its verified student identity.
                           '|', ('state', 'not in', ('draft', 'rejected', 'withdrawn')),
                           '&', ('enrollment_id.student_id', '!=', False),
                           ('person_key', '=', app.person_key or 'no-key'),
                           '|', '&', ('intake_id.session_id', '=', app.session_id.id),
                           ('intake_id.program_id', '=', app.program_id.id),
                           ('person_key', '=', app.person_key or 'no-key')])
        result = {}
        for other in rows:
            reasons = []
            if app.person_key and app.person_key == other.person_key:
                reasons.append('Verified key')
            if app.partner_id == other.partner_id:
                reasons.append('Contact')
            for key, label in [('applicant_name', 'Name'), ('email', 'Email'), ('phone', 'Phone')]:
                left, right = normalized(app[key]), normalized(other[key])
                if key == 'phone':
                    left, right = re.sub(r'\D', '', left), re.sub(r'\D', '', right)
                if left and left == right:
                    reasons.append(label)
            if reasons:
                candidate = other.with_env(self.env)
                try:
                    candidate._authorize('admissions')
                except AccessError:
                    raise AccessError(self.env._("A review requires an officer assigned to both intakes.")) from None
                result[other.id] = ', '.join(reasons)
        return result

    @atomic
    def _check_identity(self, key=None):
        self._identity_lock()
        app = self.sudo()
        if app.identity_source_id:
            return True
        if key and key.strip():
            code = key.strip().upper()
            require(re.fullmatch(r'[A-Z0-9][A-Z0-9-]{3,63}', code),
                    self.env._("Use an institutional person key of 4–64 letters, digits or hyphens."))
            proof = self.document_ids.filtered(lambda d: d.current and d.kind == 'identity_proof')
            require(proof and proof.status == 'verified', self.env._("Verify the current identity proof first."))
            digest = person_digest(self.company_id.id, code)
            require(not app.person_key or app.person_key == digest,
                    self.env._("This application already has a different verified person key."))
            if not app.person_key:
                self._put(person_key=digest, key_checked_at=fields.Datetime.now(), key_checked_by=self.env.uid)
                self._audit('Person key verified', self.name, 'Verified')
        signals = self._matches()
        pending = not app.person_key
        for rid, evidence in signals.items():
            prior = app.match_ids.filtered(lambda m: m.candidate_id.id == rid)
            if not prior:
                self._new('duplicate.review', application_id=self.id, candidate_id=rid, signals=evidence)
                self._audit('Possible duplicate', self.name, rid)
                pending = True
            else:
                if prior.signals != evidence:
                    prior._put(signals=evidence)
                pending |= prior.decision == 'pending' or 'Verified key' in evidence or 'Contact' in evidence
        status = 'pending' if pending else 'clear'
        if self.identity_status != status:
            self._audit('Duplicate check', self.identity_status, status)
            self._put(identity_status=status)
        return True


class DuplicateReview(models.Model):
    _name = 'gt.cu.duplicate.review'
    _inherit = 'gt.cu.record'
    _description = 'Possible Duplicate Application'
    _rec_name = 'candidate_id'
    _order = 'id desc'

    application_id = link('application', readonly=True, index=True)
    candidate_id = link('application', readonly=True)
    candidate_name = fields.Char(related='candidate_id.applicant_name')
    candidate_intake = fields.Many2one(related='candidate_id.intake_id')
    signals = fields.Char(readonly=True)
    decision = fields.Selection(DECISIONS, default='pending', required=True, readonly=True)
    justification = fields.Text(readonly=True)
    decided_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    decided_at = fields.Datetime(readonly=True)
    _pair = models.Constraint('UNIQUE(application_id,candidate_id)', 'Candidate already checked.')

    def action_link(self):
        self._authorize('admissions')
        return self.application_id._identity_wizard('linked', self)

    def action_distinct(self):
        self._authorize('admissions')
        return self.application_id._identity_wizard('distinct', self)

    @atomic
    def _resolve(self, decision, reason):
        self._authorize('admissions')
        app = self.application_id
        app._identity_lock()
        self._lock()
        other = self.candidate_id
        other._authorize('admissions')
        require(decision in ('linked', 'distinct') and reason and reason.strip(),
                self.env._("Record the evidence for this decision."))
        if self.decision == decision:
            return True
        require(self.decision == 'pending' and not app.sudo().identity_source_id,
                self.env._("This identity decision is already recorded."))
        matches = app._matches()
        require(other.id in matches, self.env._("Run Check Duplicate again."))
        key = app.sudo().person_key
        require(key, self.env._("Check the verified person key first."))
        same_key = key == other.sudo().person_key
        if decision == 'linked':
            require(same_key, self.env._("Link Existing requires matching verified person keys."))
            distinct = app.match_ids.filtered(lambda m: m.decision == 'distinct').candidate_id
            require(set(matches) - {other.id} <= set(distinct.ids),
                    self.env._("Resolve the other possible matches before linking this person."))
            require(other.identity_status == 'clear' or other.id < app.id,
                    self.env._("Resolve the existing application first."))
            repeated = app.sudo().search_count([
                ('company_id', '=', app.company_id.id), ('id', '!=', app.id),
                ('intake_id.session_id', '=', app.session_id.id), ('intake_id.program_id', '=', app.program_id.id),
                ('person_key', '=', key), ('state', 'not in', ('withdrawn', 'rejected')),
                ('identity_status', 'in', ('clear', 'linked'))], limit=1)
            repeated = repeated or (other.state != 'withdrawn' and app.session_id == other.session_id
                                    and app.program_id == other.program_id)
            app._put(identity_source_id=other.id, identity_status='duplicate' if repeated else 'linked')
            inverse = other.match_ids.filtered(lambda m: m.candidate_id == app and m.decision == 'pending')
            if inverse:
                inverse._put(decision='source', justification=reason.strip(), decided_by=self.env.uid,
                             decided_at=fields.Datetime.now(), signals=matches[other.id])
                other._audit('Identity link received', app.name, other.name)
                if other.identity_status == 'pending':
                    other._check_identity()
        else:
            require(not same_key and app.partner_id != other.partner_id,
                    self.env._("A shared verified key or contact cannot be marked distinct."))
        self._put(decision=decision, justification=reason.strip(), decided_by=self.env.uid,
                  decided_at=fields.Datetime.now(), signals=matches[other.id])
        app._audit('Duplicate review: ' + dict(DECISIONS)[decision], app.name, other.name)
        if decision == 'distinct':
            app._check_identity()
        return True


class DuplicateWizard(models.TransientModel):
    _name = 'gt.cu.duplicate.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Review applicant identity'

    application_id = link('application', readonly=True)
    review_id = link('duplicate.review', required=False, readonly=True)
    operation = fields.Selection(OPERATIONS, required=True, readonly=True)
    verified_key = fields.Char('Verified Person Key')
    reason = fields.Text('Justification')

    @atomic
    def action_confirm(self):
        self._check()
        if self.operation == 'check':
            self.application_id._check_identity(self.verified_key)
            self.sudo().write({'verified_key': False})
        else:
            require(self.review_id and self.review_id.application_id == self.application_id,
                    self.env._("Choose a match for this application."))
            self.review_id._resolve(self.operation, self.reason)
        return {'type': 'ir.actions.act_window_close'}
