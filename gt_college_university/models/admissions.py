from odoo import fields, models
from .foundation import Window, link, require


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
            order='score desc, submitted_at, name')

    def _available(self):
        return self.capacity - len(self._applications(['offered', 'admitted']))

    def action_rank(self):
        self._authorize('admissions')
        self._lock()
        require(self.state == 'active' and self.active, 'Activate this intake first.')
        apps = self._applications(['verified', 'waitlisted'])
        require(apps, 'Verify applications before ranking.')
        number = self.env['gt.cu.merit.run'].search_count([('intake_id', '=', self.id)]) + 1
        run = self._new('merit.run', name=f'{self.code}/{number}', intake_id=self.id, number=number)
        for rank, app in enumerate(apps, 1):
            self._new('merit.line', run_id=run.id, application_id=app.id, rank=rank,
                      score=app.score, submitted_at=app.submitted_at, name=app.name)
            app._put(state='waitlisted', rank=rank, run_id=run.id)
        self._audit('Merit ranking', number-1, run.name)
        return run._open()


class Application(models.Model):
    _name = 'gt.cu.application'
    _inherit = 'gt.cu.record'
    _description = 'Admission application'
    _inputs = 'name intake_id partner_id evidence score'
    _editable = 'score evidence reason'
    name = fields.Char('Reference', required=True)
    intake_id = link('intake')
    partner_id = fields.Many2one('res.partner', required=True, ondelete='restrict', check_company=True)
    submitted_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    evidence = fields.Binary(required=True, attachment=False)
    score = fields.Float(required=True, digits=(6, 2))
    rank = fields.Integer(readonly=True)
    run_id = link('merit.run', required=False, readonly=True)
    reason = fields.Char()
    state = fields.Selection([(v, v.title()) for v in (
        'submitted', 'verified', 'waitlisted', 'offered', 'admitted', 'rejected', 'withdrawn')],
        default='submitted', readonly=True)
    _student = models.Constraint('UNIQUE(intake_id,partner_id)', 'Already applied for this intake.')
    _ref = models.Constraint('UNIQUE(company_id,name)', 'Reference already used.')

    def _validate(self):
        super()._validate()
        for r in self:
            require(r.name.strip() and r.evidence and 0 <= r.score <= 100, 'Supply evidence and a score from 0 to 100.')
            if r.state == 'submitted' and not r.reason:
                require(r.intake_id._is_open(), 'This intake is closed.')

    def _before_edit(self, vals):
        for r in self:
            require(r.state == 'submitted' or vals.keys() <= {'reason'}, 'Verified inputs are frozen.')
            if 'reason' in vals:
                r._authorize('registrar')
                require(r.state not in ('admitted', 'withdrawn', 'rejected'), 'Decision is final.')
            if vals.keys() - {'reason'}:
                r._authorize('admissions')
                require(r.intake_id._is_open(), 'This intake is closed.')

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
        require(self.evidence, 'Upload evidence first.')
        self._change('verified', 'Verified evidence')

    def action_offer(self):
        self._decision('registrar', ['waitlisted'])
        require(self.intake_id.active and self.intake_id._available() > 0, 'No seats available.')
        require(self.partner_id.active, 'The applicant contact is archived.')
        require(self.intake_id._applications(['waitlisted']).filtered('partner_id.active')[:1] == self,
                'Offer the next ranked applicant first.')
        self._change('offered', 'Approved offer')

    def action_withdraw(self):
        self._decision('registrar', ['submitted', 'verified', 'waitlisted', 'offered'])
        released = self.state == 'offered'
        self._change('withdrawn', self.reason)
        if released and self.intake_id.active:
            following = self.intake_id._applications(['waitlisted']).filtered('partner_id.active')[:1]
            if following:
                following.action_offer()

    def action_reject(self):
        self._decision('registrar', ['submitted', 'verified', 'waitlisted'])
        self._change('rejected', self.reason)

    def action_admit(self):
        self._decision('registrar', ['offered', 'admitted'])
        if self.state == 'admitted':
            return self.env['gt.cu.enrollment'].search([('application_id', '=', self.id)])._open()
        intake = self.intake_id
        require(intake.active and intake._available() >= 0 and self.run_id and self.partner_id.active,
                'Check capacity and student eligibility.')
        enrollment = self._new('enrollment', name=f'{intake.code}-{self.id:06}', partner_id=self.partner_id.id,
                               application_id=self.id, program_id=intake.program_id.id, version=intake.version)
        self._change('admitted', 'Admission '+enrollment.name)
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
        return self.intake_id.action_rank()

