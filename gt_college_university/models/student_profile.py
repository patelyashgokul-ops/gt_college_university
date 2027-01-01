import re

from odoo import api, fields, models

from .foundation import link, require
from .history import atomic

REG = 'gt_college_university.group_registrar'


class StudentProfile(models.Model):
    _inherit = 'gt.cu.student'
    _editable = ('photo email phone guardian_name guardian_phone guardian_relation emergency_name '
                 'emergency_phone address internal_notes')

    photo = fields.Binary('Profile photo', attachment=False, groups=REG)
    email = fields.Char(groups=REG)
    phone = fields.Char(groups=REG)
    address = fields.Text(groups=REG)
    guardian_name = fields.Char(groups=REG)
    guardian_relation = fields.Char('Relationship', groups=REG)
    guardian_phone = fields.Char(groups=REG)
    emergency_name = fields.Char('Emergency contact', groups=REG)
    emergency_phone = fields.Char(groups=REG)
    internal_notes = fields.Text(groups=REG)
    source_id = fields.Many2one('gt.cu.application', compute='_source', groups=REG)
    birth_date = fields.Date(compute='_source', groups=REG)
    registration_ids = fields.Many2many('gt.cu.registration', compute='_registrations', groups=REG)
    binding_ids = fields.One2many('gt.cu.student.binding', 'student_id', readonly=True, groups=REG)
    portal_login = fields.Char(compute='_account', groups=REG)
    linked = fields.Boolean(compute='_account', groups=REG)

    @api.depends('enrollment_ids.application_id.birth_date', 'import_birth_date')
    def _source(self):
        for student in self:
            student.source_id = student.enrollment_ids.sorted('id')[:1].application_id
            student.birth_date = student.source_id.birth_date or student.import_birth_date

    @api.depends('enrollment_ids.registration_ids')
    def _registrations(self):
        for student in self:
            student.registration_ids = student.enrollment_ids.registration_ids.sorted('id')

    def _before_edit(self, vals):
        for student in self:
            student._authorize('registrar')
        for key in ('phone', 'guardian_phone', 'emergency_phone'):
            number = vals.get(key)
            if number:
                require(re.fullmatch(r'\+?[0-9 ()-]+', number.strip())
                        and 7 <= len(re.sub(r'\D', '', number)) <= 15,
                        self.env._('Enter a valid phone number for %s.', self._fields[key].string))
        if vals.get('email'):
            require(re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', vals['email'].strip()),
                    'Enter a valid email address.')

    @atomic
    def write(self, vals):
        result = super().write(vals)
        for student in self:
            if vals.get('photo'):
                student.env['gt.cu.application']._check_file('photo', student.photo)
            for name, phone in [('guardian_name', 'guardian_phone'), ('emergency_name', 'emergency_phone')]:
                require(bool((student[name] or '').strip()) == bool(student[phone]),
                        self.env._('Enter both the name and phone number for %s.', self._fields[name].string))
            if vals:
                student._audit('Student profile saved', 'Changed fields', ', '.join(sorted(vals)))
        return result

    def action_use_application(self):
        self._authorize('registrar')
        self._lock()
        require(self.source_id, 'No linked admission was found.')
        values = {key: self.source_id[key] for key in ('photo', 'phone', 'email')
                  if not self[key] and self.source_id[key]}
        if values:
            self.write(values)
        return True

    def action_academic_history(self):
        self._authorize('registrar')
        return dict(self._open(), name=self.env._('Academic History'),
                    views=[(self.env.ref('gt_college_university.student_history_form').id, 'form')])

    def action_print_profile(self):
        self._authorize('registrar')
        return self.env.ref('gt_college_university.student_profile_report').report_action(self)

    def _matching_users(self):
        self.ensure_one()
        users = self.env['res.users'].sudo().search([
            ('partner_id', '=', self.partner_id.id), ('share', '=', True), ('active', '=', True),
            ('company_ids', 'in', [self.company_id.id])])
        return users.filtered(lambda u: u._is_portal())

    @api.depends('partner_id', 'binding_ids.revoked_at')
    def _account(self):
        for student in self:
            users = student._matching_users()
            student.portal_login = users.login if len(users) == 1 else False
            student.linked = bool(student.binding_ids.filtered(lambda b: not b.revoked_at))

    @atomic
    def action_verify_portal(self):
        self._authorize('registrar')
        self._lock()
        users = self._matching_users()
        require(len(users) == 1 and self.partner_id.active,
                'Review the linked contact. Exactly one active portal account must match this institution.')
        current = self.binding_ids.filtered(lambda b: not b.revoked_at)
        if current:
            require(current.user_id == users, 'Revoke the earlier link before verifying another account.')
            return True
        require(not self.env['gt.cu.student.binding'].search_count([
            ('user_id', '=', users.id), ('revoked_at', '=', False)], limit=1),
            'Review the existing student verification for this account.')
        self._new('student.binding', student_id=self.id, user_id=users.id,
                  verified_by=self.env.uid, verified_at=fields.Datetime.now())
        self._audit('Portal account verified', 'Unlinked', users.id)
        return True

    @atomic
    def action_revoke_portal(self):
        self._authorize('registrar')
        self._lock()
        current = self.binding_ids.filtered(lambda b: not b.revoked_at)
        if current:
            current._put(revoked_at=fields.Datetime.now(), revoked_by=self.env.uid)
            self._audit('Portal account revoked', current.user_id.id, 'Unlinked')
        return True

    @api.model
    def _portal_student(self, company):
        user = self.env.user
        if not user._is_portal() or not user.active or company not in user.company_ids:
            return {}
        bindings = self.env['gt.cu.student.binding'].sudo().search([
            ('user_id', '=', user.id), ('company_id', '=', company.id), ('revoked_at', '=', False)], limit=2)
        student = bindings.student_id
        if (len(bindings) != 1 or student.company_id != company or not student.partner_id.active
                or student.partner_id != user.partner_id or student._matching_users() != user):
            return {}
        return student.with_company(company)

    def _portal_profile(self, company, enrollment=None):
        student = self._portal_student(company)
        if not student:
            return {}
        return dict(name=student.partner_id.name, number=student.name, institution=company.name,
                    email=student.email, phone=student.phone, photo=student.photo,
                    programs=[dict(number=e.name, program=e.program_id.name, batch=e.batch_id.name,
                                   terms=', '.join(e.term_ids.mapped('name')), status=dict(e._fields['student_status'].selection)[e.student_status])
                              for e in student._study_enrollments() if enrollment is None or e == enrollment])


class StudentBinding(models.Model):
    _name = 'gt.cu.student.binding'
    _inherit = 'gt.cu.record'
    _description = 'Student account verification'
    _rec_name = 'user_id'
    _order = 'id desc'

    student_id = link('student')
    user_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    verified_by = fields.Many2one('res.users', required=True, ondelete='restrict')
    verified_at = fields.Datetime(required=True)
    revoked_by = fields.Many2one('res.users', ondelete='restrict')
    revoked_at = fields.Datetime()
    _student_once = models.UniqueIndex('(student_id) WHERE revoked_at IS NULL')
    _account_once = models.UniqueIndex('(company_id, user_id) WHERE revoked_at IS NULL')


class ProfileRegistration(models.Model):
    _inherit = 'gt.cu.registration'

    published_grades = fields.Char(compute='_published_grades', groups=REG)

    @api.depends('attempt_ids.current_id.grade', 'attempt_ids.current_id.state')
    def _published_grades(self):
        for registration in self:
            registration.published_grades = ', '.join(registration._effective().mapped('grade'))


class ProfileReport(models.AbstractModel):
    _name = 'report.gt_college_university.student_profile_pdf'
    _description = 'Student Profile'

    @api.model
    def _get_report_values(self, docids, data=None):
        require(docids and len(docids) == 1, 'Print one student profile at a time.')
        student = self.env['gt.cu.student'].browse(docids)
        student._authorize('registrar')
        return dict(docs=student, doc_ids=student.ids, doc_model=student._name, printed=fields.Date.today())
