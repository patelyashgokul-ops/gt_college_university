from odoo import fields, models
from .foundation import Window, link, require
from .history import atomic


class Intake(models.Model):
    _name = 'gt.cu.intake'
    _inherit = 'gt.cu.window'
    _description = 'Admission intake'
    _inputs = Window._inputs + ' program_id cohort version capacity'
    _editable = _inputs + ' active'
    program_id = link('program')
    cohort = fields.Char(required=True)
    version = fields.Char(required=True)
    capacity = fields.Integer(required=True)
    _capacity = models.Constraint('CHECK(capacity>0)', 'Capacity must be positive.')

    def _applications(self, states):
        return self.env['gt.cu.application'].search([
            ('intake_id', '=', self.id), ('state', 'in', states)],
            order='rank, name')

    def _available(self):
        return self.capacity - len(self._applications(['offered', 'admitted']))

    def action_rank(self):
        return self._generate_merit(allow_empty=False)

    def action_generate_merit(self):
        return self._generate_merit()


class Application(models.Model):
    _name = 'gt.cu.application'
    _inherit = 'gt.cu.record'
    _description = 'Admission application'
    _editable = 'prior_exam marks maximum photo identity_proof evidence email phone birth_date reason'
    _inputs = 'name intake_id partner_id score ' + _editable
    name = fields.Char('Reference', required=True)
    intake_id = link('intake')
    partner_id = fields.Many2one('res.partner', required=True, ondelete='restrict', check_company=True)
    submitted_at = fields.Datetime(readonly=True)
    evidence = fields.Binary('Marksheet', attachment=False)
    score = fields.Float('Score (%)', required=True, digits=(6, 2), readonly=True)
    rank = fields.Integer(readonly=True)
    run_id = link('merit.run', required=False, readonly=True)
    reason = fields.Char()
    state = fields.Selection([(v, v.title()) for v in (
        'draft', 'submitted', 'returned', 'verified', 'waitlisted', 'offered', 'admitted', 'rejected', 'withdrawn')],
        default='draft', readonly=True)
    _student = models.Constraint('UNIQUE(intake_id,partner_id)', 'Already applied for this intake.')
    _ref = models.Constraint('UNIQUE(company_id,name)', 'Reference already used.')

    def _validate(self):
        super()._validate()
        for r in self:
            if r.state == 'draft':
                r._check_draft()

    def _before_edit(self, vals):
        for r in self:
            require(r.state == 'draft' or vals.keys() <= {'reason'}, 'Submitted inputs are frozen.')
            if 'reason' in vals:
                r._authorize('registrar')
                require(r.state in ('submitted', 'returned', 'verified', 'waitlisted', 'offered'), 'Select a pending submission.')
            if vals.keys() - {'reason'}:
                r._authorize('admissions')
                r._check_window()

    def _decision(self, role, allowed):
        self._authorize(role)
        self.intake_id._lock()
        self._lock()
        require(self.state in allowed, 'This application is no longer eligible.')

    def _change(self, state, reason):
        self._audit(reason, self.state, state)
        self._put(state=state)

    def action_verify(self):
        self._decision('admissions', ['submitted'])
        require(self.documents_verified, self.env._("Verify each current document in Document Review."))
        return self.action_document_review()

    def action_offer(self):
        return self._offer_from_publication()

    @atomic
    def _offer_from_publication(self, promotion=False):
        self._decision('registrar', ['waitlisted'])
        entry = self._published_entry()
        require(entry and (entry.decision == 'selected' or promotion),
                self.env._("Offer a selection from a published merit list."))
        require(self.approved_at, self.env._("An eligibility approval is required."))
        self._require_identity()
        require(self.run_id and self.run_id._can_offer(), 'Recalculate merit and resolve any ties before offering.')
        require(self.intake_id.active and self.intake_id._available() > 0, 'No seats available.')
        require(self.partner_id.active, 'The applicant contact is archived.')
        require(self.intake_id._applications(['waitlisted']).filtered('partner_id.active')[:1] == self,
                'Offer the next ranked applicant first.')
        self._put(offer_list_id=entry.list_id.id)
        self._change('offered', 'Approved offer')
        return True

    @atomic
    def action_withdraw(self):
        self._decision('registrar', ['submitted', 'returned', 'verified', 'waitlisted', 'offered'])
        released = self.state == 'offered'
        self._change('withdrawn', self.reason)
        # A released offer retains its source version for the existing promotion workflow.
        self._put(rank=0, run_id=self.run_id.id if released else False)
        self._put(public_outcome=self.env._("This application has been withdrawn."))
        self._record_decision('cancelled', self.reason)
        if released and self.intake_id.active:
            following = self.intake_id._applications(['waitlisted']).filtered('partner_id.active')[:1]
            if following and following.run_id and following.run_id._can_offer() and following._published_entry():
                following._offer_from_publication(promotion=True)

    def action_admit(self):
        self._decision('registrar', ['offered', 'admitted'])
        if self.state == 'admitted':
            return self.env['gt.cu.enrollment'].search([('application_id', '=', self.id)])._open()
        intake = self.intake_id
        require(self.approved_at, self.env._("An eligibility approval is required."))
        self._require_identity()
        require(self.offer_list_id and self.offer_list_id.publication_state == 'published'
                and self.offer_list_id.run_id == self.run_id, self.env._("Verify the published offer first."))
        require(intake.active and intake._available() >= 0 and self.run_id and self.partner_id.active,
                'Check capacity and student eligibility.')
        enrollment = self._new('enrollment', name=f'{intake.code}-{self.id:06}', partner_id=self._admission_partner().id,
                               application_id=self.id, program_id=intake.program_id.id, version=intake.version)
        self._change('admitted', 'Admission '+enrollment.name)
        self._put(public_outcome=self.env._("Admission confirmed."))
        return enrollment._open()


class Run(models.Model):
    _name = 'gt.cu.merit.run'
    _inherit = 'gt.cu.record'
    _description = 'Merit run'
    name = fields.Char()
    number = fields.Integer()
    intake_id = link('intake')
    line_ids = fields.One2many('gt.cu.merit.line', 'run_id', readonly=True)
    _number = models.Constraint('UNIQUE(intake_id,number)', 'Duplicate merit run.')


class Rank(models.Model):
    _name = 'gt.cu.merit.line'
    _inherit = 'gt.cu.record'
    _description = 'Merit rank'
    _order = 'rank'
    run_id = link('merit.run')
    application_id = link('application')
    name = fields.Char('Reference')
    score = fields.Float()
    submitted_at = fields.Datetime()
    rank = fields.Integer()


class Enrollment(models.Model):
    _name = 'gt.cu.enrollment'
    _inherit = 'gt.cu.record'
    _description = 'Enrollment'
    name = fields.Char('Admission number')
    partner_id = fields.Many2one('res.partner', check_company=True, ondelete='restrict')
    application_id = link('application', groups='gt_college_university.group_registrar')
    program_id = link('program')
    version = fields.Char()
    active = fields.Boolean(default=True)
    _application = models.Constraint('UNIQUE(application_id)', 'Application already admitted.')
    _number = models.Constraint('UNIQUE(company_id,name)', 'Duplicate admission number.')


class Wizard(models.AbstractModel):
    _name = 'gt.cu.wizard'
    _inherit = 'gt.cu.scope'
    _description = 'College operation'
    _check_company_auto = True
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)

    def _check(self):
        self.ensure_one()
        self.check_access('read')
        self._check_company()
        require(self.company_id in self.env.companies, 'Choose an enabled institution.')


class MeritWizard(models.TransientModel):
    _name = 'gt.cu.merit.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Rank verified applicants'
    intake_id = link('intake')

    def action_rank(self):
        self._check()
        return self.intake_id.action_generate_merit()

