from odoo import fields, models

from .foundation import link, require
from .history import atomic, required_reason

REG = 'gt_college_university.group_registrar'
STATES = [('enrolled', 'Enrolled'), ('active', 'Active'), ('hold', 'On Hold'),
          ('withdrawn', 'Withdrawn'), ('cancelled', 'Cancelled'), ('completed', 'Completed')]
ACTIONS = [('activate', 'Activate'), ('hold', 'Put On Hold'), ('resume', 'Resume'), ('withdraw', 'Withdraw')]
TRANSITIONS = {
    'activate': (('enrolled',), 'active'),
    'hold': (('active',), 'hold'),
    'resume': (('hold',), 'active'),
    'withdraw': (('active', 'hold'), 'withdrawn'),
}


class EnrollmentStatus(models.Model):
    _inherit = 'gt.cu.enrollment'

    student_status = fields.Selection(STATES, default='enrolled', required=True, readonly=True, index=True)
    status_since = fields.Date(readonly=True)
    status_version = fields.Integer(default=0, readonly=True)
    status_ids = fields.One2many('gt.cu.status.event', 'enrollment_id', readonly=True, groups=REG)
    cancellation_pending = fields.Boolean(compute='_pending_request', groups=REG)

    def _pending_request(self):
        for row in self:
            row.cancellation_pending = bool(row.active and row.application_id.requested_at)

    def _require_active(self):
        """Caller locks the enrollment before creating a new academic or financial transaction."""
        for row in self:
            require(row.active and row.student_status == 'active',
                    self.env._('%s is %s. An Active enrollment is required.', row.name,
                               dict(STATES)[row.student_status]))

    def _record_status(self, status, date, reason):
        self.ensure_one()
        reason = required_reason(self, reason)
        require(date and date <= fields.Date.today() and
                (not self.status_since or date >= self.status_since) and
                (not self.admission_date or date >= self.admission_date),
                'Choose a date from the latest status or admission date through today.')
        previous = self.student_status if self.status_version else False
        version = self.status_version + 1
        self._new('status.event', enrollment_id=self.id, sequence=version, old_status=previous,
                  new_status=status, effective_date=date, reason=reason,
                  actor_id=self.env.uid, recorded_at=fields.Datetime.now())
        self._put(student_status=status, status_since=date, status_version=version,
                  active=status not in ('withdrawn', 'cancelled', 'completed'))

    def _status_dialog(self, operation):
        self._authorize('registrar')
        require(self.student_status in TRANSITIONS[operation][0] and self.active,
                'Refresh this enrollment and review its current status.')
        return dict(type='ir.actions.act_window', res_model='gt.cu.status.wizard',
                    name=dict(ACTIONS)[operation], views=[(False, 'form')], target='new',
                    context=dict(default_enrollment_id=self.id, default_company_id=self.company_id.id,
                                 default_operation=operation, default_expected_version=self.status_version))

    def action_activate(self):
        return self._status_dialog('activate')

    def action_hold(self):
        return self._status_dialog('hold')

    def action_resume(self):
        return self._status_dialog('resume')

    def action_withdraw(self):
        return self._status_dialog('withdraw')

    def action_cancel(self):
        self._authorize('registrar')
        require(self.cancellation_pending, 'An Admission Officer must request cancellation first.')
        return self.application_id.action_authorize_cancellation()

    @atomic
    def _transition_status(self, operation, date, reason, expected_version):
        self._authorize('registrar')
        require(operation in TRANSITIONS, 'Use the authorized status workflow.')
        app = self.application_id
        # Use the same lock order as admission cancellation when releasing a seat.
        if operation == 'withdraw':
            app.session_id._lock()
            app._decision('registrar', ['admitted'])
        self._lock()
        require(self.status_version == expected_version, 'Status changed. Refresh the enrollment before continuing.')
        allowed, target = TRANSITIONS[operation]
        require(self.active and self.student_status in allowed and app.state == 'admitted'
                and app.enrollment_id == self and self.student_id, 'Invalid transition for this enrollment.')
        if operation == 'withdraw':
            require(not app.requested_at, 'Review the pending cancellation request first.')
        self._record_status(target, date, reason)
        if operation == 'withdraw':
            app._change('withdrawn', reason)
            app._put(rank=0, public_outcome=self.env._('Enrollment withdrawn.'))
            app._record_decision('withdrawn', reason)
            app.intake_id._promote_next()
        return True


class StatusEvent(models.Model):
    _name = 'gt.cu.status.event'
    _inherit = 'gt.cu.record'
    _description = 'Enrollment status history'
    _order = 'sequence desc'
    _rec_name = 'new_status'

    enrollment_id = link('enrollment', index=True)
    sequence = fields.Integer(required=True)
    old_status = fields.Selection(STATES, string='From')
    new_status = fields.Selection(STATES, string='To', required=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    effective_date = fields.Date(required=True)
    recorded_at = fields.Datetime(required=True)
    reason = fields.Text(required=True)
    _once = models.Constraint('UNIQUE(enrollment_id, sequence)', 'Status change already recorded.')


class StatusWizard(models.TransientModel):
    _name = 'gt.cu.status.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Change student status'

    enrollment_id = link('enrollment')
    operation = fields.Selection(ACTIONS, required=True)
    expected_version = fields.Integer(required=True)
    effective_date = fields.Date(default=fields.Date.today, required=True)
    reason = fields.Text(required=True)

    def action_apply(self):
        self._check()
        self.enrollment_id._transition_status(self.operation, self.effective_date, self.reason, self.expected_version)
        return {'type': 'ir.actions.client', 'tag': 'reload'}
