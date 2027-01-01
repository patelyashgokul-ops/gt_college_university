from odoo import api, fields, models
from odoo.exceptions import AccessError

from .foundation import link, require
from .history import atomic


class ExamRules(models.Model):
    _name = 'gt.cu.exam.rules'
    _description = 'Examination Rules'
    _inherit = ['gt.cu.record', 'gt.cu.history.source']
    _order = 'id desc'
    _inputs = 'policy_id term_id'
    _numbers = 'internal_max external_max pass_total internal_min external_min repeat_limit'
    _editable = _numbers + ' absence no_repeats carry selection tie_break denominator'
    _unique = models.Constraint('UNIQUE(policy_id)', 'This policy version already has examination rules.')

    policy_id = link('policy', index=True, string='Academic Policy')
    term_id = link('term', index=True, string='Examination Term')
    name = fields.Char(related='policy_id.name', string='Policy Reference', store=True)
    version = fields.Integer(related='policy_id.version', string='Policy Version', store=True)
    program = fields.Char(related='policy_id.program_id.name', string='Program', store=True)
    batch = fields.Char(related='policy_id.batch_id.name', string='Batch', store=True)
    semester = fields.Char(related='policy_id.semester_id.name', string='Semester', store=True)
    date_from = fields.Date(related='policy_id.date_from', store=True)
    date_to = fields.Date(related='policy_id.date_to', store=True)
    policy_status = fields.Selection(related='policy_id.status', string='Credit Status')
    status = fields.Selection([('draft', 'Draft'), ('validated', 'Validated')], required=True,
                              default='draft', readonly=True, index=True)
    validated_on = fields.Datetime(readonly=True)
    validated_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    internal_max = fields.Integer('Internal Maximum')
    external_max = fields.Integer('External Maximum')
    total_max = fields.Integer('Maximum Total', compute='_total_max')
    pass_total = fields.Integer('Minimum Total to Pass')
    internal_min = fields.Integer('Internal Minimum')
    external_min = fields.Integer('External Minimum')
    absence = fields.Selection([('undecided', 'Undecided — Block Publication'),
                                ('failure', 'Count as Failure'), ('deferred', 'Defer Attempt')], string='Absence')
    repeat_limit = fields.Integer('Maximum Repeats')
    no_repeats = fields.Boolean('No Repeats Permitted')
    carry = fields.Selection([('carry', 'Carry Approved Internals'), ('fresh', 'Require New Internals')],
                             string='Internal Marks on Repeat')
    selection = fields.Selection([('latest', 'Latest'), ('best', 'Best Grade Points')], string='Effective Attempt')
    tie_break = fields.Selection([('first', 'Earliest Attempt'), ('last', 'Latest Attempt')], string='Equal Grade Points')
    denominator = fields.Selection([('include', 'Include Failed Credits'), ('exclude', 'Exclude Failed Credits')],
                                   string='GPA Denominator')

    @api.depends('internal_max', 'external_max')
    def _total_max(self):
        for row in self:
            row.total_max = row.internal_max + row.external_max

    def _scope_check(self):
        policy = self.policy_id.sudo()
        term = self.term_id
        require(policy.company_id == term.company_id == self.company_id == self.env.company
                and policy.status == 'valid' and policy.semester_id.status == 'open'
                and term.active and term.state == 'active' and term.start_date <= policy.date_from
                and policy.date_to <= term.end_date,
                self.env._("Choose a valid credit policy for an open semester and an active examination term covering its dates."))

    def _event(self, action, before, role='Examination Officer'):
        self.sudo()._record_event(action, before, reference=self.name, version=str(self.version),
                                  role=role, effective=self.date_from)

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        rules = self.browse()
        for data in vals_list:
            # New forms can send empty officer inputs alongside the two scope fields.
            # Discard only empty defaults. Record.create rejects any supplied decision.
            data = {key: value for key, value in data.items() if key not in self._editable.split() or value}
            policy = self.env['gt.cu.policy'].browse(data.get('policy_id'))
            term = self.env['gt.cu.term'].browse(data.get('term_id'))
            require(policy.exists() and term.exists(), self.env._("Select a policy and examination term."))
            policy._authorize('registrar')
            term.check_access('read')
            policy._lock()
            require(not self.search_count([('policy_id', '=', policy.id)]),
                    self.env._("This policy version already has examination rules."))
            row = super().create(data)
            row._scope_check()
            row._event('exam_assigned', {}, 'Registrar')
            rules |= row
        return rules

    def _guard(self):
        self._authorize('examiner')
        self.check_access('write')
        self.policy_id.sudo()._lock()
        self._lock()
        self._scope_check()

    def _check_marks(self):
        require(self.internal_min <= self.internal_max,
                self.env._("Internal minimum %s exceeds the internal maximum of %s.", self.internal_min, self.internal_max))
        require(self.external_min <= self.external_max,
                self.env._("External minimum %s exceeds the external maximum of %s.", self.external_min, self.external_max))
        require(self.pass_total <= self.total_max, self.env._("The pass total cannot exceed the maximum total."))

    @atomic
    def write(self, vals):
        if vals.keys() - set(self._editable.split()):
            raise AccessError(self.env._("Use the designated policy workflow."))
        for key in vals.keys() & set(self._numbers.split()):
            value = vals[key]
            require(type(value) is int and 0 <= value <= 10**9,
                    self.env._("Marks and repeat limits must be non-negative whole numbers."))
        for row in self.sorted('id'):
            row._guard()
            require(row.status == 'draft', self.env._("Validated rules are frozen. Use a new policy version."))
            before = row.sudo()._snapshot()
            super(ExamRules, row).write(vals)
            row._check_marks()
            if row.sudo()._snapshot() != before:
                row._event('exam_saved', before)
        return True

    def action_save_rules(self):
        self._guard()
        require(self.status == 'draft', self.env._("Validated rules are frozen."))
        return True

    @atomic
    def action_validate(self):
        self._guard()
        if self.status == 'validated':
            return True
        self._check_decisions()
        before = self.sudo()._snapshot()
        self._put(status='validated', validated_by=self.env.uid, validated_on=fields.Datetime.now())
        self._event('exam_validated', before)
        return True

    def _check_decisions(self):
        self._check_marks()
        require(self.internal_max and self.external_max and self.pass_total,
                self.env._("Enter positive internal and external maxima and a positive pass total."))
        require(self.absence and self.absence != 'undecided',
                self.env._("Decide how absence is handled before validating. Publication remains blocked."))
        require(self.carry and self.selection and self.denominator,
                self.env._("Choose the internal carry, effective attempt and failed-credit rules."))
        require(self.selection != 'best' or self.tie_break,
                self.env._("Choose which attempt wins a tie for the best grade points."))
        require(self.no_repeats == (self.repeat_limit == 0),
                self.env._("Set a positive repeat limit or explicitly disallow repeats with a zero limit."))

    def _decision(self, internal=None, external=None, *, absent=False):
        """Preview only. Never post marks, attempts, grades or backlogs."""
        self.ensure_one()
        self.check_access('read')
        if absent and self.absence in (False, 'undecided'):
            return dict(outcome='blocked', counts=False, backlog=False, total=None)
        require(self.status == 'validated', self.env._("Validate the examination rules first."))
        if absent:
            require(external is None, self.env._("An absent sitting cannot have an external mark."))
            failed = self.absence == 'failure'
            return dict(outcome='failed' if failed else 'deferred', counts=failed, backlog=failed, total=None)
        for mark, maximum in ((internal, self.internal_max), (external, self.external_max)):
            require(type(mark) is int and 0 <= mark <= maximum,
                    self.env._("Enter both marks as whole numbers between zero and their respective maxima."))
        total = internal + external
        passed = total >= self.pass_total and internal >= self.internal_min and external >= self.external_min
        return dict(outcome='passed' if passed else 'failed', counts=True, backlog=not passed, total=total)

    def _snapshot_rules(self):
        self.ensure_one()
        self.check_access('read')
        require(self.status == 'validated', self.env._("Validate the examination rules first."))
        return dict({key: self[key] for key in self._editable.split()}, policy_id=self.policy_id.id,
                    version=self.version, rules_id=self.id, reference=self.name)

    @api.model
    def _for_policy(self, policy, on):
        """Resolve only validated rules for the given frozen policy and effective date."""
        policy.ensure_one()
        # Only expose the scoped rule. Officers cannot search the credit policy table.
        row = self.search([('policy_id', '=', policy.id), ('status', '=', 'validated'),
                           ('date_from', '<=', on), ('date_to', '>=', on)], limit=1)
        return row.filtered(lambda r: r.policy_status in ('valid', 'superseded'))

    def _effective_attempt(self, attempts):
        return select_sitting(self._snapshot_rules(), attempts)


def select_sitting(policy, attempts):
    """Select from ordered counted sittings under a frozen policy."""
    require(attempts and len(attempts) <= policy['repeat_limit'] + 1,
            'Check the number of counted attempts against the repeat limit.')
    if policy['selection'] == 'latest':
        return attempts[-1]
    require(policy['selection'] == 'best' and policy['tie_break'] in ('first', 'last')
            and all(type(item.get('points')) in (int, float) and item['points'] >= 0 for item in attempts),
            'Best requires grade points for every counted sitting and an explicit tie decision.')
    ordered = reversed(attempts) if policy['tie_break'] == 'last' else attempts
    return max(ordered, key=lambda item: item['points'])
