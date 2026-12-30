from odoo import api, fields, models
from odoo.tools.binary import BinaryBytes

from .foundation import link, require
from .history import atomic, required_reason

PREFIX = 'gt_college_university.'
ROLES = PREFIX + 'group_admissions,' + PREFIX + 'group_registrar'
OPERATIONS = [('confirm', 'Confirm Admission'), ('request', 'Request Cancellation'),
              ('authorize', 'Authorize Cancellation')]


class Student(models.Model):
    _name = 'gt.cu.student'
    _inherit = 'gt.cu.record'
    _description = 'Student'
    _order = 'name'
    _rec_names_search = ['name', 'partner_id']

    name = fields.Char('Student ID', required=True)
    partner_id = fields.Many2one('res.partner', required=True, check_company=True, ondelete='restrict')
    person_key = fields.Char(required=True, groups='base.group_system', copy=False)
    enrollment_ids = fields.One2many('gt.cu.enrollment', 'student_id', readonly=True,
                                      context={'active_test': False})
    _identity = models.Constraint('UNIQUE(company_id, person_key)', 'Verified identity already registered.')
    _number = models.Constraint('UNIQUE(company_id, name)', 'Student ID already registered.')


class StudentTerm(models.Model):
    _name = 'gt.cu.student.term'
    _inherit = 'gt.cu.record'
    _description = 'Student semester'

    name = fields.Char(required=True)
    enrollment_id = link('enrollment')
    semester_id = link('semester')
    _once = models.Constraint('UNIQUE(enrollment_id, semester_id)', 'Semester already assigned.')


class Enrollment(models.Model):
    _inherit = 'gt.cu.enrollment'

    student_id = link('student', required=False, groups=ROLES)
    batch_id = link('batch', required=False, groups=ROLES)
    seat_intake_id = link('intake', required=False, groups=ROLES)
    seat_number = fields.Integer()
    admission_date = fields.Date()
    confirmed_at = fields.Datetime()
    confirmed_by = fields.Many2one('res.users', groups=ROLES)
    acceptance_checked = fields.Boolean()
    term_ids = fields.One2many('gt.cu.student.term', 'enrollment_id', groups=ROLES)
    letter = fields.Binary(attachment=False, readonly=True, groups=PREFIX + 'group_admissions')
    letter_data = fields.Json(groups=ROLES)
    cancelled_at = fields.Datetime()
    cancelled_by = fields.Many2one('res.users', groups=ROLES)
    cancellation_reason = fields.Char(groups=ROLES)
    _seat = models.UniqueIndex('(seat_intake_id, seat_number) WHERE active AND seat_number > 0')
    _placement = models.Constraint(
        'CHECK(student_id IS NULL OR (seat_number > 0 AND seat_intake_id IS NOT NULL AND batch_id IS NOT NULL '
        'AND admission_date IS NOT NULL AND acceptance_checked IS TRUE))', 'Incomplete admission details.')


class Confirmation(models.Model):
    _inherit = 'gt.cu.application'

    offered_on = fields.Date(readonly=True)
    offer_until = fields.Date('Offer valid through')
    enrollment_id = link('enrollment', required=False, readonly=True)
    student_id = fields.Many2one(related='enrollment_id.student_id', compute_sudo=False, groups=ROLES)
    _one_source = models.Constraint('UNIQUE(enrollment_id)', 'Enrollment already linked to another application.')
    cancellation_request = fields.Char(readonly=True)
    requested_by = fields.Many2one('res.users', readonly=True)
    requested_at = fields.Datetime(readonly=True)

    def write(self, vals):
        if set(vals) == {'offer_until'}:
            self._decision('registrar', ['waitlisted'])
            deadline = fields.Date.to_date(vals['offer_until'])
            require(not deadline or fields.Date.today() <= deadline <= self.session_id.year_id.end_date,
                    'Choose a deadline between today and the end of the academic year.')
            return self._put(offer_until=deadline)
        return super().write(vals)

    def _dialog_confirmation(self, operation):
        self._authorize('registrar' if operation == 'authorize' else 'admissions')
        return dict(type='ir.actions.act_window', target='new', name=dict(OPERATIONS)[operation],
                    res_model='gt.cu.confirmation.wizard', views=[(False, 'form')],
                    context=dict(default_application_id=self.id, default_operation=operation,
                                 default_company_id=self.company_id.id))

    def action_admit(self):
        return self._dialog_confirmation('confirm')

    def action_request_cancellation(self):
        return self._dialog_confirmation('request')

    def action_authorize_cancellation(self):
        return self._dialog_confirmation('authorize')

    def action_open_student(self):
        self._authorize('admissions')
        require(self.student_id, 'Confirm admission first.')
        self.student_id.check_access('read')
        return self.student_id._open()

    def _number_for(self, kind):
        return self.env.ref(PREFIX + 'sequence_' + kind).sudo().next_by_id()

    def _verified_student(self):
        # The company lock is shared with duplicate review across programs.
        self._identity_lock()
        self._require_identity()
        key = self.sudo().person_key
        partner = self._admission_partner()
        student = self.env['gt.cu.student'].sudo().search([
            ('company_id', '=', self.company_id.id), ('person_key', '=', key)])
        if student:
            require(student.partner_id == partner, 'Resolve the verified contact mismatch before admission.')
            return student
        return self._new('student', name=self._number_for('student'), partner_id=partner.id, person_key=key)

    @atomic
    def _confirm_admission(self, batch, date, accepted):
        self._authorize('admissions')
        session = self.session_id
        session._lock()
        self._decision('admissions', ['offered', 'admitted'])
        if self.state == 'admitted':
            enrollment = self.enrollment_id
            require(enrollment and enrollment.active and enrollment.application_id == self
                    and enrollment.student_id and enrollment.term_ids,
                    'The existing admission needs Registrar review. No new records were created.')
            return enrollment
        intake = self.intake_id
        today = fields.Date.today()
        year = session.year_id
        require(intake.active and session.active and session.status == 'open' and year.status == 'open',
                'An active intake and open session and year are required.')
        require(self.offered_on and self.offer_until and self.offered_on <= today <= self.offer_until,
                'This offer is unavailable or expired.')
        require(accepted and date and self.offered_on <= date <= today, 'Check acceptance and admission date.')
        require(self.approved_at and self.partner_id.active and self.offer_list_id
                and self.offer_list_id.publication_state == 'published' and self.offer_list_id.run_id == self.run_id
                and self.offer_list_id.sudo().entry_ids.filtered(lambda e: e.line_id.application_id == self),
                'Check eligibility and the published offer.')
        placed = intake._applications(['admitted'])
        require(len(placed) < intake.capacity, 'The last seat is unavailable.')
        occupied = set(placed.enrollment_id.mapped('seat_number'))
        seat = next(i for i in range(1, intake.capacity + 1) if i not in occupied)
        require(batch, 'Choose a batch.')
        batch.check_access('read')
        batch._lock()
        require(batch.active and batch.status == 'active' and batch.session_id == session
                and batch.program_id == intake.program_id and batch.year_id == year, 'Choose a matching active batch.')
        semester = batch.sudo().semester_ids.filtered(lambda t: t.number == 1 and t.active)
        semester._lock()
        require(len(semester) == 1 and semester.status in ('draft', 'open'), 'Prepare semester one first.')
        student = self._verified_student()
        enrollment = self._new(
            'enrollment', name=self._number_for('enrollment'), partner_id=student.partner_id.id,
            student_id=student.id, application_id=self.id, program_id=intake.program_id.id, version=intake.version,
            seat_intake_id=intake.id, seat_number=seat, batch_id=batch.id, admission_date=date,
            confirmed_at=fields.Datetime.now(), confirmed_by=self.env.uid, acceptance_checked=True,
            letter_data=dict(institution=self.company_id.name, student=student.partner_id.name,
                             program=intake.program_id.name, batch=batch.name, semester=semester.name,
                             reference=self.name, publication=self.offer_list_id.name))
        enrollment._record_status('enrolled', date, 'Admission confirmed ' + self.name)
        self._new('student.term', enrollment_id=enrollment.id, semester_id=semester.id, name=semester.name)
        self._put(enrollment_id=enrollment.id, public_outcome=self.env._("Admission confirmed."))
        self._change('admitted', 'Admission ' + enrollment.name)
        self._record_decision('confirmed', enrollment.name)
        return self.enrollment_id

    @atomic
    def _cancel_admission(self, authorize, reason):
        role = 'registrar' if authorize else 'admissions'
        self._authorize(role)
        reason = required_reason(self, reason)
        self.session_id._lock()
        self._decision(role, ['admitted', 'withdrawn'])
        enrollment = self.enrollment_id
        require(enrollment, 'No confirmed enrollment.')
        enrollment._lock()
        if enrollment.cancelled_at:
            return
        require(self.state == 'admitted' and enrollment.active, 'Check the active enrollment.')
        if not authorize:
            if not self.requested_at:
                self._put(requested_at=fields.Datetime.now(), requested_by=self.env.uid, cancellation_request=reason)
                self._audit(reason, 'admitted', 'cancellation requested')
            return
        require(self.requested_at and self.requested_by != self.env.user, 'A separate officer must request cancellation.')
        require(enrollment.student_status in ('enrolled', 'active', 'hold'), 'Review the current enrollment status.')
        enrollment._record_status('cancelled', fields.Date.today(), reason)
        enrollment._put(cancelled_at=fields.Datetime.now(), cancelled_by=self.env.uid,
                        cancellation_reason=reason)
        self._change('withdrawn', reason)
        self._put(rank=0, public_outcome=self.env._("Admission cancelled."))
        self._record_decision('cancelled', reason)
        self.intake_id._promote_next()

    def _check_letter(self):
        self._authorize('admissions')
        require(self.state == 'admitted' and self.enrollment_id.active and self.enrollment_id.letter_data,
                'Print a current confirmed enrollment.')

    @atomic
    def action_print_letter(self):
        self._check_letter()
        enrollment = self.enrollment_id
        enrollment._lock()
        self._check_letter()
        filename = f'R05-{enrollment.id}.pdf'
        if not enrollment.letter:
            content, kind = self.env['ir.actions.report'].with_context(
                {}, allowed_company_ids=[self.company_id.id], force_report_rendering=True
            )._render_qweb_pdf(PREFIX + 'confirmation_report', [self.id])
            require(kind == 'pdf' and content.startswith(b'%PDF'), 'Check the PDF engine.')
            enrollment._put(letter=BinaryBytes(content, filename=filename))
        return dict(type='ir.actions.act_url', target='download',
                    url=f'/web/content/{enrollment._name}/{enrollment.id}/letter/{filename}?download=true')


class ConfirmationWizard(models.TransientModel):
    _name = 'gt.cu.confirmation.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Admission confirmation'

    application_id = link('application')
    session_id = fields.Many2one(related='application_id.session_id')
    operation = fields.Selection(OPERATIONS, required=True)
    batch_id = link('batch', required=False)
    accepted = fields.Boolean('Applicant accepted the offer')
    admission_date = fields.Date(default=fields.Date.today)
    reason = fields.Char()

    def action_apply(self):
        self._check()
        app = self.application_id
        if self.operation == 'confirm':
            app._confirm_admission(self.batch_id, self.admission_date, self.accepted)
        else:
            app._cancel_admission(self.operation == 'authorize', self.reason)
        return {'type': 'ir.actions.client', 'tag': 'reload'}


class Letter(models.AbstractModel):
    _name = 'report.gt_college_university.confirmation_pdf'
    _description = 'Admission confirmation letter'

    @api.model
    def _get_report_values(self, docids, data=None):
        require(docids and len(docids) == 1, 'Print one confirmation at a time.')
        doc = self.env['gt.cu.application'].browse(docids)
        doc._check_letter()
        return dict(docs=doc, doc_ids=doc.ids, doc_model=doc._name)
