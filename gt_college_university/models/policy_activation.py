from decimal import Decimal, InvalidOperation

from odoo import api, fields, models
from odoo.exceptions import AccessError

from . import roles
from .allocation import DAY
from .credit import units
from .foundation import require
from .history import atomic

REGISTRAR = 'gt_college_university.group_registrar'
SETTINGS = {'promotion_credits', 'backlog_mode', 'backlog_limit', 'transcript_mode'}


class PolicyActivation(models.Model):
    _inherit = 'gt.cu.policy'

    policy_state = fields.Selection([('draft', 'Draft'), ('reviewed', 'Reviewed'), ('active', 'Active'),
                                     ('superseded', 'Superseded')], string='Policy Status',
                                    default='draft', required=True, readonly=True, index=True)
    promotion_credits = fields.Float('Minimum Earned Credits', digits=(14, 2), groups=REGISTRAR)
    backlog_mode = fields.Selection([('none', 'No Outstanding Backlogs'), ('limited', 'Allow Limited Backlogs')],
                                    string='Promotion Backlogs', groups=REGISTRAR)
    backlog_limit = fields.Integer('Maximum Backlogs', groups=REGISTRAR)
    transcript_mode = fields.Selection([('all', 'All Attempts'), ('effective', 'Effective Result')],
                                       string='Transcript Mode', groups=REGISTRAR)
    exam_rules_ids = fields.One2many('gt.cu.exam.rules', 'policy_id', readonly=True, groups=REGISTRAR)
    reviewed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    reviewed_on = fields.Datetime(readonly=True)
    activated_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    activated_on = fields.Datetime(readonly=True)
    policy_snapshot = fields.Json(readonly=True, groups=REGISTRAR, copy=False)
    previous_policy_state = fields.Selection(string='Previous Policy Status', related='previous_id.policy_state', groups=REGISTRAR)

    @api.onchange('backlog_mode')
    def _reset_limit(self):
        if self.backlog_mode == 'none':
            self.backlog_limit = 0

    @atomic
    def write(self, vals):
        if not SETTINGS.intersection(vals):
            return super().write(vals)
        if vals.keys() - SETTINGS:
            raise AccessError(self.env._("Save policy settings separately from credit limits."))
        for p in self.sorted('id'):
            p._guard()
            require(p.status == 'valid' and not p.activated_on,
                    self.env._("Use a credit-validated version that has not yet been activated."))
            if 'promotion_credits' in vals:
                try:
                    value = Decimal(str(vals['promotion_credits']))
                    valid = value.is_finite() and 0 < value <= Decimal(str(p.maximum)) and value == value.quantize(Decimal('.01'))
                except InvalidOperation:
                    valid = False
                require(valid, self.env._("Enter positive promotion credits within the registration maximum, with up to two decimals."))
            if 'backlog_limit' in vals:
                limit = vals['backlog_limit']
                require(type(limit) is int and 0 <= limit < 2**31,
                        self.env._("Enter a non-negative whole number of backlogs."))
            before = p._snapshot()
            p._put(**vals)
            if p._snapshot() != before:
                p._clear_review()
                p._event('policy_settings', before)
        return True

    def _clear_review(self):
        if self.policy_state == 'reviewed':
            self._put(policy_state='draft', reviewed_by=False, reviewed_on=False, policy_snapshot=False)

    def _refresh(self, validating=False):
        super()._refresh(validating=validating)
        if self.policy_state == 'reviewed':
            self._clear_review()

    def _review_inputs(self):
        """Called after locking the semester and version. Recheck every component at activation."""
        self.ensure_one()
        require(self.status == 'valid' and self.validated_on, self.env._("Validate the credit limits first."))
        self._validate()
        require(self.promotion_credits > 0 and self.transcript_mode and self.backlog_mode,
                self.env._("Set the promotion credits, backlog policy and transcript mode before review."))
        require((self.backlog_mode == 'none' and self.backlog_limit == 0)
                or (self.backlog_mode == 'limited' and self.backlog_limit > 0),
                self.env._("Set a positive backlog limit or select no outstanding backlogs and zero."))
        rows, covered = self._coverage()
        require(covered and rows and rows <= self.approved_ids,
                self.env._("Validate confirmed curricula for the full policy period."))
        for allocation in rows:
            result = allocation._feasibility(max(self.minimum, self.promotion_credits), self.maximum)
            require(result['feasible'], self.env._("The permitted subject loads cannot support the promotion threshold."))
        rule = self.exam_rules_ids
        require(len(rule) == 1 and rule.status == 'validated' and rule.validated_on,
                self.env._("Ask the assigned Examination Officer to validate the examination rules."))
        rule._scope_check()
        rule._check_decisions()
        require(rule.scale_status == 'active' and rule.scale_activated_on,
                self.env._("Validate and activate the grading scale first."))
        rule._check_scale()
        return dict(policy_id=self.id, version=self.version, reference=self.name, company_id=self.company_id.id,
                    year_id=self.year_id.id, department_id=self.department_id.id, program_id=self.program_id.id,
                    batch_id=self.batch_id.id, semester_id=self.semester_id.id, term_id=rule.term_id.id,
                    date_from=str(self.date_from), date_to=str(self.date_to), minimum=self.minimum, maximum=self.maximum,
                    curricula=[dict(id=a.id, version=a.version, start=str(a.date_from), end=str(a.date_to)) for a in rows],
                    promotion_credits=self.promotion_credits, backlog_limit=self.backlog_limit,
                    backlog_mode=self.backlog_mode, transcript_mode=self.transcript_mode,
                    examination=rule._snapshot_scale())

    @atomic
    def action_defer_policy(self):
        """Keep the active predecessor in force when a staged start was missed."""
        self._guard()
        today = roles.utc_today()
        require(self.previous_id.policy_state == 'active' and self.validated_on and not self.activated_on
                and self.date_from < today <= self.date_to,
                self.env._("Only a pending replacement with a missed start can move to today."))
        before = self._snapshot()
        self._put(date_from=today)
        self._validate()
        self._refresh()
        self._event('policy_deferred', before, self.env._("Planned activation date passed."))
        return True

    @atomic
    def action_review_policy(self):
        self._guard()
        require(not self.activated_on, self.env._("Use a new version to change an activated policy."))
        payload = self._review_inputs()
        if self.policy_state == 'reviewed' and self.policy_snapshot == payload:
            return True
        before = self._snapshot()
        self._put(policy_state='reviewed', reviewed_by=self.env.uid, reviewed_on=fields.Datetime.now(),
                  policy_snapshot=payload)
        self._event('policy_reviewed', before)
        return True

    @atomic
    def action_activate_policy(self):
        self._guard()
        if self.policy_state == 'active':
            return True
        require(self.policy_state == 'reviewed' and self.reviewed_on,
                self.env._("Review this complete policy version before activation."))
        require(self._review_inputs() == self.policy_snapshot,
                self.env._("The policy inputs changed. Review them again."))
        previous = self.previous_id
        if previous.policy_state == 'active':
            require(previous.date_from < self.date_from <= previous.date_to and self.date_to == previous.date_to
                    and self.date_from >= roles.utc_today(),
                    self.env._("The replacement must start no earlier than today within its predecessor's period."))
            self._supersede_previous()
        conflict = self.search_count([('semester_id', '=', self.semester_id.id), ('id', '!=', self.id),
                                      ('activated_on', '!=', False), ('date_from', '<=', self.date_to),
                                      ('date_to', '>=', self.date_from)], limit=1)
        require(not conflict, self.env._("An activated policy already covers this semester and period."))
        before = self._snapshot()
        self._put(policy_state='active', activated_by=self.env.uid, activated_on=fields.Datetime.now())
        self._event('policy_activated', before, self.revision_reason)
        return True

    @api.model
    def _active_for(self, semester, on):
        """Resolve by date, including predecessor coverage before a scheduled replacement."""
        semester.ensure_one()
        semester.check_access('read')
        policy = self.search([('semester_id', '=', semester.id), ('company_id', '=', self.env.company.id),
                              ('activated_on', '!=', False),
                              ('policy_state', 'in', ('active', 'superseded')), ('date_from', '<=', on),
                              ('date_to', '>=', on)])
        if len(policy) != 1:
            return self.browse()
        allocation = self.env['gt.cu.allocation']._applicable(semester, on)
        if not allocation or allocation not in policy.approved_ids:
            return self.browse()
        return policy

    def _promotion_check(self, earned, backlogs):
        self.ensure_one()
        self.check_access('read')
        require(self.activated_on and type(backlogs) is int and backlogs >= 0 and type(earned) in (int, float)
                and 0 <= earned < 10**12 and units(earned) / 100 == earned,
                self.env._("Use an activated policy, non-negative earned credits and a whole backlog count."))
        shortage = max(0, units(self.promotion_credits) - units(earned)) / 100
        excess = max(0, backlogs - self.backlog_limit)
        return dict(eligible=not (shortage or excess), credit_shortage=shortage, excess_backlogs=excess)
