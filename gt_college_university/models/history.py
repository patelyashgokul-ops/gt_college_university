from functools import wraps
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

CATEGORIES = [
    ('institution', 'Institution Configuration'), ('roles', 'User and Role Management'),
    ('academic', 'Academic Configuration'), ('admission', 'Admission Management'),
    ('student', 'Student Management'), ('subject', 'Subject Registration'),
    ('fee', 'Fee Management'), ('internal', 'Internal Assessment'),
    ('exam', 'Examination Management'), ('result', 'Result Management'),
    ('backlog', 'Backlog Management'), ('credit', 'Credit Management'),
    ('progression', 'Academic Progression'), ('document', 'Document Management'),
    ('notification', 'Notification Management'),
]
ACTIONS = [
    ('policy_settings', 'Policy Settings Saved'), ('policy_reviewed', 'Academic Policy Reviewed'),
    ('policy_activated', 'Academic Policy Activated'),
    ('policy_deferred', 'Replacement Start Deferred'),
    ('scale_changed', 'Grade Bands Changed'), ('scale_validated', 'Grading Scale Validated'),
    ('scale_activated', 'Grading Scale Activated'),
    ('exam_assigned', 'Examination Term Assigned'), ('exam_saved', 'Examination Rules Saved'),
    ('exam_validated', 'Examination Rules Validated'),
    ('credit_created', 'Credit Configuration Created'), ('credit_saved', 'Credit Limits Saved'),
    ('credit_validated', 'Credit Limits Validated'), ('credit_review', 'Credit Review Required'),
    ('credit_refreshed', 'Credit Feasibility Refreshed'), ('policy_revision', 'Policy Revision Created'),
    ('policy_superseded', 'Credit Configuration Superseded'),
    ('allocation_confirmed', 'Curriculum Confirmed'), ('allocation_revision', 'Curriculum Revision Created'),
    ('superseded', 'Curriculum Superseded'), ('group_added', 'Elective Group Added'),
    ('group_changed', 'Selection Requirement Changed'), ('subject_added', 'Subject Added'),
    ('subject_removed', 'Subject Removed'), ('faculty_mapped', 'Primary Faculty Assigned'),
    ('faculty_changed', 'Primary Faculty Changed'),
    ('subject_active', 'Subject Activated'), ('subject_revised', 'Subject Revision Approved'),
    ('faculty_active', 'Faculty Activated'), ('inactive', 'Faculty Marked Inactive'), ('restored', 'Faculty Restored'),
    ('teaching_created', 'Faculty Assigned'), ('teaching_scheduled', 'Faculty Assignment Scheduled'),
    ('teaching_ended', 'Faculty Assignment Ended'), ('replaced', 'Faculty Replaced'),
    ('batch_activated', 'Batch Activated and Requirements Preserved'),
    ('generated', 'Semesters Generated'), ('completed', 'Completed'),
    ('program_activated', 'Program Activated'),
    ('activated', 'Department Activated'), ('recoded', 'Department Code Changed'),
    ('appointed', 'HOD Assigned'), ('scheduled', 'HOD Assignment Scheduled'), ('ended', 'HOD Assignment Ended'),
    ('opened', 'Opened'), ('closed', 'Closed'), ('reopened', 'Reopened'),
    ('current', 'Current Academic Year Changed'), ('extended', 'Deadline Extended'),
    ('created', 'Created'), ('updated', 'Updated'), ('submitted', 'Submitted'),
    ('approved', 'Approved'), ('rejected', 'Rejected'), ('returned', 'Returned for Correction'),
    ('cancelled', 'Cancelled'), ('archived', 'Archived'), ('reactivated', 'Reactivated'),
    ('published', 'Published'), ('locked', 'Locked'), ('corrected', 'Corrected'),
    ('recalculated', 'Recalculated'), ('assigned', 'Role Assigned'), ('revoked', 'Role Revoked'),
    ('changed', 'Assignment Changed'), ('issued', 'Document Issued'), ('reissued', 'Document Reissued'),
    ('confirmed', 'Admission Confirmed'), ('paid', 'Payment Recorded'), ('backlog', 'Backlog Created'),
    ('cleared', 'Backlog Cleared'), ('promoted', 'Semester Promoted'), ('graduated', 'Graduation Completed'),
]
PROFILE = ('name code institution_type short_name established_year affiliated_university affiliation_number '
           'registration_number street street2 city district state_id country_id zip phone alternate_phone '
           'email website administrative_email principal_id registrar_id examination_contact_id '
           'admission_contact_id contact_id header_text footer_text signatory_name signatory_designation '
           'document_contact logo status').split()
GRANT = 'user_id role department_id intake_id term_id date_from date_to status'.split()
MASK = set('administrative_notes phone alternate_phone email administrative_email examination_contact_id admission_contact_id '
           'contact_id document_contact registration_number'.split())
POLICY = {'gt.cu.institution': ('institution', PROFILE), 'gt.cu.assignment': ('roles', GRANT)}
MASK.update(('academic_notes', 'consultation', 'qualifications', 'notes', 'photo'))
POLICY.update({
    'gt.cu.exam.rules': ('academic', (
        'name policy_id term_id version program batch semester date_from date_to internal_max external_max '
        'pass_total internal_min external_min absence repeat_limit no_repeats carry selection tie_break denominator '
        'status validated_by validated_on scale_status scale_contents scale_checked_by scale_checked_on '
        'scale_activated_by scale_activated_on').split()),
    'gt.cu.policy': ('academic', (
        'name year_id department_id program_id batch_id semester_id version date_from date_to minimum maximum '
        'previous_id allocation_id allocation_version status validated_by validated_on policy_state '
        'promotion_credits backlog_mode backlog_limit transcript_mode reviewed_by reviewed_on activated_by activated_on').split()),
    'gt.cu.allocation': ('academic', (
        'name year_id department_id program_id batch_id semester_id version hod_id date_from date_to '
        'previous_id contents status confirmed_by confirmed_on').split()),
    'gt.cu.subject': ('academic', (
        'name code department_id subject_type requirement credit_type credits year_id curriculum syllabus_reference '
        'version state active short_name description objectives academic_notes level administrative_notes syllabus '
        'theory_hours practical_hours tutorial_hours').split()),
    'gt.cu.faculty': ('academic', (
        'name code user_id department_id designation faculty_type joining_date qualification specialization '
        'experience qualifications description email phone office consultation administrative_notes photo active status').split()),
    'gt.cu.teaching': ('academic', (
        'name faculty_id user_id department_id program_id year_id batch_id semester_id date_from date_to '
        'notes ended_by ended_on end_reason previous_id cancelled status').split()),
    'gt.cu.batch': ('academic', (
        'name code program_id department_id year_id session_id start_date end_date coordinator_id description '
        'administrative_notes status active program_name program_code degree_title level approved_months '
        'approved_semesters approved_credits requirement_version activated_by activated_on semester_count').split()),
    'gt.cu.semester': ('academic', (
        'name code batch_id year_id number start_date end_date teaching_start teaching_end opens_at closes_at '
        'instructions notes status active').split()),
    'gt.cu.program': ('academic', (
        'name code short_name level degree_title department_id duration duration_unit total_semesters '
        'required_credits mode medium description admissions_enabled eligibility instructions coordinator_id '
        'administrative_notes state active').split()),
    'gt.cu.department': ('academic', ('name code short_name email phone office established_year '
                                      'description responsibilities administrative_notes state active').split()),
    'gt.cu.academic.year': ('academic', 'name code start_date end_date status is_current active description'.split()),
    'gt.cu.admission.session': ('academic', (
        'name code year_id program_id admission_type opens_at closes_at status active description instructions '
        'opened_by opened_on closed_by closed_on closing_reason').split()),
})


def atomic(method):
    @wraps(method)
    def protected(self, *args, **kwargs):
        with self.env.cr.savepoint():
            return method(self, *args, **kwargs)
    return protected


def required_reason(record, value):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(record.env._("Please enter a reason for this change."))
    return value.strip()


class HistorySource(models.AbstractModel):
    _name = 'gt.cu.history.source'
    _description = 'College activity tracking'

    history_count = fields.Integer(compute='_compute_history_count', compute_sudo=False)

    def _history_domain(self):
        return [('model_name', '=', self._name), ('record_id', 'in', self.ids)]

    @api.depends_context('uid', 'company')
    def _compute_history_count(self):
        events = self.env['gt.cu.history']
        counts = dict(events._read_group(self._history_domain(), ['record_id'], ['__count'])) if (
            self.ids and events.has_access('read')) else {}
        for row in self:
            row.history_count = counts.get(row.id, 0)

    def action_history(self):
        self.ensure_one()
        self.check_access('read')
        domain = self._history_domain()
        if not self.env['gt.cu.history'].search_count(domain, limit=1):
            raise UserError(self.env._("No activity history is available for this record."))
        action = self.env['ir.actions.actions']._for_xml_id('gt_college_university.action_history')
        # A shared menu action ID restores the smart button's restricted breadcrumb.
        action.pop('id', None)
        return dict(action, domain=domain)

    def _snapshot(self, keys=None):
        """Keep comparison identities in memory. Only display strings reach the database."""
        self.ensure_one()
        row = self.with_context({}, lang='en_US', allowed_company_ids=[self.company_id.id])
        result = {}
        for key in POLICY[self._name][1]:
            if keys is not None and key not in keys and key != 'status':
                continue
            field = row._fields[key]
            value = row[key]
            identity = value
            if field.type == 'binary':
                identity = value.content if value else False
                display = 'File present' if value else ''
            elif field.type == 'many2one':
                identity = value.id
                display = value.name if value and value._name in ('res.partner', 'res.users') else value.display_name
            elif field.type == 'selection':
                display = dict(field._description_selection(row.env)).get(value)
            elif field.type == 'boolean':
                display = 'Yes' if value else 'No'
            elif field.type == 'monetary':
                display = f'{value} {row[field.currency_field].name}'
            else:
                display = '' if value is False or value is None else str(value)
                if field.type == 'datetime' and display:
                    display += ' UTC'
            if key in MASK:
                display = 'Provided' if value else ''
            result[key] = (identity, display or '')
        return result

    def _record_event(self, action, before, *, keys=None, reason=None, operation=None, origin=None,
                      automated=False, approval=None, version=None, reference=None, role=None,
                      mandatory=False, effective=None, leadership=None, correction=None):
        self.ensure_one()
        if mandatory or action in ('revoked', 'changed', 'cancelled', 'corrected'):
            reason = required_reason(self, reason)
        category, _ = POLICY[self._name]
        after = self._snapshot(keys)
        changes = []
        for key, (identity, new) in after.items():
            old_id, old = before.get(key, (False, ''))
            if identity == old_id:
                continue
            if key in MASK or self._fields[key].type == 'binary':
                new = ('Replaced' if old else 'Added') if identity else 'Removed'
            elif old == new and self._fields[key].type == 'many2one':
                old, new = f'{old} (#{old_id})', f'{new} (#{identity})'
            changes.append(dict(field_name=key, label=self._fields[key].string, previous=old, updated=new))
        if correction:
            changes.append(dict(field_name='appointment_ids', label='Assignment correction', updated=correction))
        if leadership:
            old, new = leadership
            changes.append(dict(field_name='hod_id', label='Head of Department',
                                previous=old.user_id.name if old else '', updated=new.user_id.name if new else ''))
            changes.append(dict(field_name='appointment_ids', label='Appointment',
                                previous=old.name if old else '', updated=new.name if new else ''))
        if not changes and action == 'updated':
            return
        company = self.company_id
        if origin:
            origin.ensure_one()
            if origin.company_id != company or origin.category != category:
                raise ValidationError(self.env._("History links require the same institution and category."))
        events = self.env['gt.cu.history'].sudo().with_context({}, allowed_company_ids=[company.id])
        if operation:
            existing = events.search(self._history_domain() + [('operation', '=', operation)], limit=1)
            if existing:
                return existing
        else:
            operation = uuid4().hex
        if category == 'roles':
            reference = ' · '.join(filter(None, [reference, after['role'][1], after['date_from'][1],
                                                 after['date_to'][1], after['department_id'][1],
                                                 after['intake_id'][1], after['term_id'][1]]))
        actor = self.env.user
        values = dict(
            name='ACT-' + uuid4().hex.upper(), company_id=company.id, institution_name=company.name,
            category=category, action=action, operation=operation, actor_id=actor.id, actor_name=actor.name,
            actor_role=role or ('System Administrator' if actor.has_group('base.group_system') else False),
            source='automated' if automated else 'user', model_name=self._name, record_id=self.id,
            record_name=self.user_id.name if category == 'roles' else self.display_name,
            reference=reference, reason=reason, approval=approval, version=version,
            origin_id=origin.id if origin else False, effective=effective,
            previous_status=before.get('status', before.get('state', (None, None)))[1],
            updated_status=after.get('status', after.get('state'))[1],
            description=dict(ACTIONS)[action] + ' · ' + dict(CATEGORIES)[category],
        )
        event = super(ProtectedHistory, events).create(values)
        if changes:
            lines = events.env['gt.cu.history.line']
            super(ProtectedHistory, lines).create([dict(line, event_id=event.id) for line in changes])
        self.invalidate_recordset(['history_count'])
        return event


class ProtectedHistory(models.AbstractModel):
    _name = 'gt.cu.history.protected'
    _description = 'Protected college history'

    @api.model
    def _access_domain(self, operation):
        native = super()._access_domain(operation)
        if self.env.su or native.is_false():
            return native
        prefix = 'event_id.' if self._name == 'gt.cu.history.line' else ''
        categories = []
        if self.env.user.has_group('base.group_system'):
            categories.extend(['institution', 'roles'])
        if 'registrar' in self.env['gt.cu.assignment']._current().mapped('role'):
            categories.append('academic')
        visible = Domain(prefix + 'category', 'in', categories)
        heads = self.env['gt.cu.assignment']._current()._headed()
        if heads and 'academic' not in categories:
            allocations = self.env['gt.cu.allocation'].sudo().search([('department_id', 'in', heads.ids)])
            visible |= (Domain(prefix + 'model_name', '=', 'gt.cu.allocation')
                        & Domain(prefix + 'record_id', 'in', allocations.ids))
            subjects = self.env['gt.cu.subject'].sudo().with_context(active_test=False).search([
                ('department_id', 'in', heads.ids)])
            visible |= (Domain(prefix + 'model_name', '=', 'gt.cu.subject')
                        & Domain(prefix + 'record_id', 'in', subjects.ids))
            teaching = self.env['gt.cu.teaching'].sudo().search([('department_id', 'in', heads.ids)])
            visible |= (Domain(prefix + 'model_name', '=', 'gt.cu.teaching')
                        & Domain(prefix + 'record_id', 'in', teaching.ids))
        return native & Domain(prefix + 'company_id', '=', self.env.company.id) & visible

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(self.env._("Only college workflows can record activity."))

    def write(self, vals):
        raise AccessError(self.env._("Activity history is read-only."))

    @api.ondelete(at_uninstall=False)
    def _preserve(self):
        raise AccessError(self.env._("Activity history must be preserved."))


class History(models.Model):
    _name = 'gt.cu.history'
    _inherit = 'gt.cu.history.protected'
    _description = 'Activity History'
    _order = 'create_date desc, id desc'

    name = fields.Char('Event Reference', required=True, index=True)
    category = fields.Selection(CATEGORIES, required=True, index=True)
    action = fields.Selection(ACTIONS, required=True, index=True)
    create_date = fields.Datetime(index=True)
    company_id = fields.Many2one('res.company', required=True, index=True, ondelete='restrict')
    institution_name = fields.Char('Institution at Event', required=True)
    description = fields.Char()
    actor_id = fields.Many2one('res.users', required=True, index=True, ondelete='restrict')
    actor_name = fields.Char('Performed By', required=True)
    actor_role = fields.Char('Application Role')
    source = fields.Selection([('user', 'User'), ('automated', 'Automated')], required=True)
    model_name = fields.Char('Business Model', required=True)
    record_id = fields.Integer(required=True)
    record_name = fields.Char('Related Record', required=True)
    reference = fields.Char('Business Reference', index=True)
    version = fields.Char('Source Version')
    operation = fields.Char('Operation Reference', required=True)
    previous_status = fields.Char()
    updated_status = fields.Char()
    effective = fields.Date('Effective Date')
    reason = fields.Text()
    approval = fields.Char('Approval Reference')
    origin_id = fields.Many2one('gt.cu.history', string='Related Event', ondelete='restrict')
    line_ids = fields.One2many('gt.cu.history.line', 'event_id', string='Changes')
    available = fields.Boolean(compute='_availability', compute_sudo=False)
    _operation = models.Constraint('UNIQUE(model_name, record_id, operation)', 'Operation already recorded.')
    _reference = models.Constraint('UNIQUE(name)', 'Event reference must be unique.')

    def _related(self):
        self.ensure_one()
        self.check_access('read')
        if self.model_name in POLICY:
            row = self.env[self.model_name].browse(self.record_id).exists()
            if row and row.has_access('read') and row.company_id == self.company_id:
                return row

    @api.depends_context('uid', 'company')
    def _availability(self):
        for event in self:
            event.available = bool(event._related())

    def action_related(self):
        row = self._related()
        if not row:
            raise UserError(self.env._("The original record is no longer available."))
        return dict(type='ir.actions.act_window', res_model=row._name, res_id=row.id,
                    views=[(False, 'form')], name=row._description)

    def action_interval(self):
        self.check_access('read')
        if len(set(self.ids)) != 2 or len({(e.company_id.id, e.model_name, e.record_id) for e in self}) != 1:
            raise UserError(self.env._("Select two events for the same record and institution."))
        first, last = sorted(self.ids)
        event = self[0]
        # Include intermediate deltas so changes later reversed remain visible.
        domain = [('event_id.company_id', '=', event.company_id.id),
                  ('event_id.model_name', '=', event.model_name),
                  ('event_id.record_id', '=', event.record_id),
                  ('event_id', '>', first), ('event_id', '<=', last)]
        return dict(type='ir.actions.act_window', name=self.env._("Changes Between Events"),
                    res_model='gt.cu.history.line', domain=domain,
                    views=[(self.env.ref('gt_college_university.history_interval').id, 'list')])

    def action_compare(self):
        self.ensure_one()
        self.check_access('read')
        view = self.env.ref('gt_college_university.history_compare')
        return dict(type='ir.actions.act_window', name=self.env._("Compare Changes"), target='new',
                    views=[(view.id, 'form')], res_model=self._name, res_id=self.id)


class HistoryLine(models.Model):
    _name = 'gt.cu.history.line'
    _inherit = 'gt.cu.history.protected'
    _description = 'Activity Change'
    _rec_name = 'label'

    event_id = fields.Many2one('gt.cu.history', required=True, index=True, ondelete='restrict')
    actor_name = fields.Char(related='event_id.actor_name', compute_sudo=False)
    reason = fields.Text(related='event_id.reason', compute_sudo=False)
    effective = fields.Date(related='event_id.effective', compute_sudo=False)
    field_name = fields.Char()
    label = fields.Char('Field')
    previous = fields.Text('Previous Value')
    updated = fields.Text('Updated Value')


