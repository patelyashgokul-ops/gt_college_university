from decimal import Decimal, InvalidOperation

from odoo import api, fields, models
from odoo.exceptions import AccessError

from . import roles
from .allocation import DAY, LIVE, reason_for
from .credit import units
from .foundation import link, require
from .history import atomic


class AcademicPolicy(models.Model):
    _name = 'gt.cu.policy'
    _description = 'Academic Policy Version'
    _inherit = ['gt.cu.record', 'gt.cu.history.source']
    _order = 'id desc'
    _editable = 'minimum maximum date_from date_to remarks'
    _inputs = _editable + ' semester_id name version previous_id revision_reason'

    name = fields.Char('Policy Reference', required=True, readonly=True, default=lambda self: self.env._("New"))
    semester_id = link('semester', index=True)
    year_id = fields.Many2one(related='semester_id.year_id', store=True, index=True, string='Academic Year')
    department_id = fields.Many2one(related='semester_id.department_id', store=True, index=True)
    program_id = fields.Many2one(related='semester_id.program_id', store=True, index=True)
    batch_id = fields.Many2one(related='semester_id.batch_id', store=True, index=True)
    version = fields.Integer('Policy Version', required=True, readonly=True, default=1)
    previous_id = link('policy', required=False, readonly=True)
    revision_reason = fields.Text(readonly=True)
    date_from = fields.Date('Effective From', required=True, index=True)
    date_to = fields.Date('Effective To', required=True)
    minimum = fields.Float('Minimum Registration Credits', required=True, digits=(14, 2))
    maximum = fields.Float('Maximum Registration Credits', required=True, digits=(14, 2))
    remarks = fields.Text(groups='gt_college_university.group_registrar')
    status = fields.Selection([('pending', 'Pending Subject Allocation'), ('ready', 'Ready for Validation'),
                               ('invalid', 'Invalid'), ('valid', 'Valid'), ('review', 'Review Required'),
                               ('superseded', 'Superseded')], default='pending', required=True, readonly=True, index=True)
    validated_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    validated_on = fields.Datetime(readonly=True)
    message = fields.Text('Validation Explanation', readonly=True)
    example = fields.Text('Example Valid Subject Selection', readonly=True)
    allocation_id = link('allocation', required=False, readonly=True, string='Subject Allocation')
    approved_ids = fields.Many2many('gt.cu.allocation', string='Validated Curricula', readonly=True)
    allocation_version = fields.Integer(related='allocation_id.version')
    line_ids = fields.One2many(related='allocation_id.line_ids', compute_sudo=False)
    group_ids = fields.One2many(related='allocation_id.group_ids', compute_sudo=False)
    offered = fields.Integer(related='allocation_id.offered')
    required_count = fields.Integer(related='allocation_id.required_count')
    groups_count = fields.Integer(related='allocation_id.groups_count')
    required_electives = fields.Integer(related='allocation_id.required_electives')
    compulsory_credits = fields.Float(related='allocation_id.compulsory_credits')
    offered_credits = fields.Float(related='allocation_id.offered_credits')
    achievable_min = fields.Float(related='allocation_id.minimum', string='Minimum Achievable Credits')
    achievable_max = fields.Float(related='allocation_id.maximum', string='Maximum Achievable Credits')
    _version = models.Constraint('UNIQUE(semester_id,version)', 'This policy version already exists.')
    _range = models.Constraint('CHECK(minimum >= 0 AND maximum > 0 AND minimum <= maximum AND date_from <= date_to)',
                               'Check the effective period and registration limits.')

    @api.onchange('semester_id')
    def _semester(self):
        term = self.semester_id
        self.date_from = term.teaching_start or term.start_date
        self.date_to = term.teaching_end or term.end_date

    @api.onchange('date_from', 'semester_id')
    def _preview(self):
        self.allocation_id = self.env['gt.cu.allocation']._applicable(
            self.semester_id, self.date_from) if self.date_from and self.semester_id else False

    def _guard(self):
        self._authorize('registrar')
        self.check_access('write')
        self.semester_id._lock()
        self._lock()

    def _clean(self, vals, creating=False):
        data = dict(vals)
        for key in ('minimum', 'maximum'):
            if not creating and key not in vals:
                continue
            try:
                value = Decimal(str(vals.get(key)))
                valid = value.is_finite() and 0 <= value < 10**12 and value == value.quantize(Decimal('.01'))
            except InvalidOperation:
                valid = False
            require(valid, self.env._("Enter both credit limits as non-negative numbers with up to two decimal places."))
            data[key] = float(value)
        minimum = data.get('minimum', 0 if creating else self.minimum)
        maximum = data.get('maximum', 0 if creating else self.maximum)
        require(maximum > 0, self.env._("Enter a positive maximum. Zero-credit semesters are not approved."))
        require(minimum <= maximum, self.env._("The minimum credit limit cannot exceed the maximum credit limit."))
        return data

    def _validate(self):
        super()._validate()
        for p in self:
            s = p.semester_id
            require(s.company_id == p.company_id == p.env.company and p.company_id.active and s.active
                    and s.status == 'open' and s.year_id.active and s.year_id.status == 'open'
                    and s.batch_id.active and s.batch_id.status == 'active' and s.program_id.active
                    and s.program_id.state == 'active' and s.department_id.active and s.department_id.state == 'active',
                    self.env._("Select an open semester with an active academic year, batch, program and department."))
            require((s.teaching_start or s.start_date) <= p.date_from <= p.date_to <= (s.teaching_end or s.end_date),
                    self.env._("Keep the effective period inside the semester teaching dates."))
            prev = p.previous_id
            if prev and not p.validated_on:
                require(prev.status in ('valid', 'review') and prev.date_from < p.date_from <= prev.date_to
                        and p.date_from >= roles.utc_today() and p.date_to == prev.date_to,
                        self.env._("Start the revision after its predecessor starts, no earlier than today, and retain its end."))
            require(not p.search_count([('semester_id', '=', s.id), ('id', 'not in', p.ids + prev.ids),
                                        ('date_from', '<=', p.date_to), ('date_to', '>=', p.date_from)], limit=1),
                    self.env._("A policy already covers this period. Edit the draft or create a revision."))

    def _event(self, action, before, reason=None, automatic=False, effective=None):
        context = ' / '.join([self.name, self.department_id.code, self.program_id.code,
                              self.semester_id.name, self.allocation_id.name or '-'])
        self.sudo()._record_event(action, before, reason=reason, effective=effective or self.date_from,
                                  reference=context, version=str(self.version),
                                  role='Head of Department' if automatic else 'Registrar', automated=automatic)

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        result = self.browse()
        for vals in vals_list:
            vals = dict(vals)
            term = self.env['gt.cu.semester'].browse(vals.get('semester_id'))
            term.check_access('read')
            for key in ('year_id', 'department_id', 'program_id', 'batch_id'):
                if key in vals:
                    require(term and vals.pop(key) == term[key].id, self.env._("Check the academic context of the semester."))
            if vals.keys() - set(self._editable.split()) - {'semester_id', 'company_id'}:
                raise AccessError(self.env._("Select the semester. Policy scope and versions are assigned automatically."))
            result |= self._draft(vals)
        return result

    def _draft(self, vals, previous=None, reason=None):
        term = self.env['gt.cu.semester'].browse(vals.get('semester_id'))
        require(term.exists(), self.env._("Select a semester."))
        term._authorize('registrar')
        term._lock()
        version = self.search([('semester_id', '=', term.id)], order='version desc', limit=1).version + 1
        data = self._clean(vals, True)
        data.setdefault('date_from', term.teaching_start or term.start_date)
        data.setdefault('date_to', term.teaching_end or term.end_date)
        self._dates(data['date_from'], data['date_to'])
        row = super().create(dict(data, name=f'POL/{term.year_id.code}/{term.batch_id.code}/{term.id}/V{version}',
                                  version=version, previous_id=previous.id if previous else False, revision_reason=reason))
        row._refresh()
        row._event('policy_revision' if previous else 'credit_created', {}, reason)
        return row

    def _dates(self, start, end):
        require(start and end and fields.Date.to_date(start) <= fields.Date.to_date(end),
                self.env._("Enter a valid start and end date."))

    @atomic
    def write(self, vals):
        for p in self.sorted('id'):
            p._guard()
            require(not p.validated_on, self.env._("Create a revision to change validated limits."))
            p._dates(vals.get('date_from', p.date_from), vals.get('date_to', p.date_to))
            before = p._snapshot()
            old_remarks = p.remarks
            super(AcademicPolicy, p).write(p._clean(vals))
            if before != p._snapshot() or old_remarks != p.remarks:
                if vals.keys() & {'minimum', 'maximum', 'date_from', 'date_to'}:
                    p._refresh()
                p._event('credit_saved', before)
        return True

    def _coverage(self):
        rows = self.env['gt.cu.allocation'].search([
            ('semester_id', '=', self.semester_id.id), ('status', 'in', LIVE),
            ('date_from', '<=', self.date_to), ('date_to', '>=', self.date_from)], order='date_from')
        start = self.date_from
        for row in rows:
            if row.date_from > start:
                break
            start = row.date_to + DAY
        return rows, start > self.date_to

    def _refresh(self, validating=False):
        """Assess every curriculum segment. Pin prior approvals even across future cutovers."""
        rows, complete = self._coverage()
        focus = rows[:1].filtered(lambda row: row.date_from <= self.date_from)
        message = self.env._("A confirmed subject allocation is required to validate these credit limits.")
        example = False
        status = 'pending'
        if complete:
            status = 'ready'
            message = self.env._("Validate the limits against the confirmed curriculum.")
            if validating or self.validated_on:
                status = 'valid'
                minimum = max(self.minimum, self.sudo().promotion_credits) if self.activated_on else self.minimum
                for row in rows:
                    result = row._feasibility(minimum, self.maximum)
                    focus = row
                    message = result['message']
                    if not result['feasible']:
                        status = 'invalid'
                        break
                if status == 'valid':
                    names = row.line_ids.filtered(lambda line: line.id in result['example_ids']).mapped('name')
                    example = self.env._("%s credits — %s", result['total'], ', '.join(names))
        values = {}
        if self.validated_on and status != 'valid':
            status = 'review'
            message = self.env._("Review the revised allocation. %s", message)
        if status == 'valid':
            values['approved_ids'] = [fields.Command.link(a.id) for a in rows - self.approved_ids]
            if validating:
                values.update(validated_by=self.env.uid, validated_on=fields.Datetime.now())
        if self.status == 'superseded':
            status = 'superseded'
        self._put(status=status, allocation_id=focus.id, message=message, example=example, **values)

    def action_save_limits(self):
        self._guard()
        return True

    @atomic
    def action_validate(self):
        self._guard()
        if self.status == 'valid':
            return True
        require(self.status != 'superseded', self.env._("Historical versions are frozen."))
        self._validate()
        before = self._snapshot()
        self._refresh(validating=True)
        if self.status == 'valid':
            if self.previous_id and self.previous_id.policy_state != 'active':
                self._supersede_previous()
            self._event('credit_validated', before, self.revision_reason)
        return True

    def _supersede_previous(self):
        prev = self.previous_id
        if prev.status != 'superseded':
            old = prev._snapshot()
            prev._put(date_to=self.date_from - DAY, status='superseded', policy_state='superseded')
            prev._refresh()
            prev._event('policy_superseded', old, self.revision_reason, effective=self.date_from)

    def action_revision(self):
        self._guard()
        require(self.previous_id.policy_state != 'active',
                self.env._("Activate the pending replacement before creating another revision."))
        require(self.status in ('valid', 'review'), self.env._("Select a validated policy."))
        return dict(type='ir.actions.act_window', name=self.env._("Create Revision"), target='new',
                    res_model='gt.cu.policy.revision', views=[(False, 'form')], context=dict(default_policy_id=self.id))

    def action_versions(self):
        self.ensure_one()
        self.check_access('read')
        return dict(type='ir.actions.act_window', name=self.env._("Version History"), res_model=self._name,
                    views=[(False, 'list'), (False, 'form')], domain=[('semester_id', '=', self.semester_id.id)])

    def action_allocation(self):
        self.ensure_one()
        self.check_access('read')
        self.allocation_id.check_access('read')
        return self.allocation_id._open()


class PolicyRevision(models.TransientModel):
    _name = 'gt.cu.policy.revision'
    _description = 'Revise Credit Limits'

    policy_id = link('policy', readonly=True)
    date_from = fields.Date('Effective From', required=True)
    reason = fields.Text(required=True)

    @atomic
    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        p = self.policy_id
        p.action_revision()
        return p._draft(dict(semester_id=p.semester_id.id, date_from=self.date_from, date_to=p.date_to,
                             minimum=p.minimum, maximum=p.maximum), p, reason_for(p, self.reason))._open()

class CreditService(models.Model):
    _inherit = 'gt.cu.policy'

    @api.model
    def _applicable(self, semester, on):
        semester.ensure_one()
        semester.check_access('read')
        return self.search([('semester_id', '=', semester.id), ('validated_on', '!=', False),
                            ('date_from', '<=', on), ('date_to', '>=', on)], order='version asc', limit=1)

    def _check_total(self, total):
        self.ensure_one()
        self.check_access('read')
        value = Decimal(str(total))
        require(value.is_finite() and value >= 0 and value == value.quantize(Decimal('.01')),
                self.env._("Use non-negative credits with up to two decimal places."))
        shortage = max(0, units(self.minimum) - units(total)) / 100
        excess = max(0, units(total) - units(self.maximum)) / 100
        if shortage:
            code = 'BELOW_MINIMUM'
            message = self.env._("You have selected %s credits. The minimum requirement is %s credits. Add %s credits.",
                                 total, self.minimum, shortage)
        elif excess:
            code = 'ABOVE_MAXIMUM'
            message = self.env._("You have selected %s credits. The maximum permitted load is %s credits. Remove %s credits.",
                                 total, self.maximum, excess)
        else:
            code, message = 'WITHIN_LIMIT', self.env._("Within credit limits.")
        return dict(code=code, valid=not (shortage or excess), total=total, shortage=shortage, excess=excess,
                    policy_id=self.id, policy_version=self.version, message=message)

    @api.model
    def _check_selection(self, semester, on, allocation, line_ids):
        def error(code, message):
            return dict(valid=False, code=code, message=message)

        self.check_access('read')
        semester.check_access('read')
        if not semester or semester.company_id != self.env.company:
            return error('INCONSISTENT_CONTEXT', self.env._("Check the semester and institution."))
        policy = self._applicable(semester, on)
        if not policy:
            if self.search_count([('semester_id', '=', semester.id), ('date_from', '<=', on), ('date_to', '>=', on)]):
                return error('INVALID_POLICY', self.env._("Validate the credit configuration first."))
            return error('MISSING_POLICY', self.env._("No credit limits have been configured for this semester. Enter the minimum and maximum registration credits."))
        current = self.env['gt.cu.allocation']._applicable(semester, on)
        if not current or not allocation:
            return error('MISSING_ALLOCATION', self.env._("A confirmed subject allocation is required to validate these credit limits."))
        allocation.check_access('read')
        if allocation.semester_id != semester:
            return error('INCONSISTENT_CONTEXT', self.env._("Select the allocation for this semester."))
        if current != allocation:
            return error('STALE_ALLOCATION', self.env._("Refresh the subject list for the applicable curriculum version."))
        if current not in policy.approved_ids:
            return error('INVALID_POLICY', self.env._("The current curriculum requires credit review."))
        if any(type(i) is not int for i in line_ids):
            return error('INELIGIBLE_SUBJECT', self.env._("Use allocation line identifiers."))
        if len(set(line_ids)) != len(line_ids):
            return error('DUPLICATE_SUBJECT', self.env._("Select each subject only once."))
        chosen = current.line_ids.filtered(lambda line: line.id in line_ids)
        if len(chosen) != len(line_ids):
            return error('INELIGIBLE_SUBJECT', self.env._("Choose only eligible subjects from this curriculum."))
        if not current._mandatory() <= chosen:
            return error('INCOMPLETE_COMPULSORY', self.env._("Include all compulsory subjects."))
        for group in current.group_ids:
            if len(group.line_ids & chosen) != group.required_count:
                return error('INVALID_ELECTIVES', self.env._("Choose exactly %s subjects from %s.", group.required_count, group.name))
        return dict(policy._check_total(current._selected_credits(line_ids)),
                    allocation_id=current.id, allocation_version=current.version)


class CurriculumPolicy(models.Model):
    _inherit = 'gt.cu.allocation'

    def _refresh_policies(self):
        # F11 already holds the semester lock. Only recompute intersecting periods.
        policies = self.env['gt.cu.policy'].sudo().search([
            ('semester_id', '=', self.semester_id.id), ('company_id', '=', self.company_id.id),
            ('date_to', '>=', self.date_from), ('date_from', '<=', self.date_to)])
        for p in policies:
            before = p._snapshot()
            p._refresh()
            if before != p._snapshot():
                p._event('credit_review' if p.status == 'review' else 'credit_refreshed', before,
                         self.revision_reason or self.cancel_reason, automatic=True, effective=self.date_from)

    @atomic
    def action_confirm(self):
        draft = self.status == 'draft'
        result = super().action_confirm()
        if draft:
            self._refresh_policies()
        return result

    @atomic
    def _cancel(self, reason):
        confirmed = self.status == 'confirmed'
        super()._cancel(reason)
        if confirmed:
            self._refresh_policies()

