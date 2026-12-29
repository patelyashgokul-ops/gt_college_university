import re
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO

from PIL import Image

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.tools.pdf import PdfReader

from .foundation import require
from .history import atomic


class AdmissionApplication(models.Model):
    _inherit = 'gt.cu.application'

    session_id = fields.Many2one(related='intake_id.session_id', string='Admission Session', compute_sudo=False)
    program_id = fields.Many2one(related='intake_id.program_id', compute_sudo=False)
    intake_open = fields.Boolean(compute='_availability')
    birth_date = fields.Date('Date of Birth')
    phone = fields.Char()
    email = fields.Char()
    prior_exam = fields.Char('Previous Examination')
    # Preserve an explicit zero separately from a missing mark.
    marks = fields.Char('Marks Obtained')
    maximum = fields.Char('Maximum Marks')
    photo = fields.Binary('Applicant Photo', attachment=False)
    identity_proof = fields.Binary('Identity Proof', attachment=False)
    submitted_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    applicant_name = fields.Char(readonly=True)
    program_name = fields.Char(readonly=True)
    session_name = fields.Char(readonly=True)
    upload_revision = fields.Integer(readonly=True)

    @api.depends('intake_id', 'intake_id.active', 'intake_id.session_id.status')
    @api.depends_context('company')
    def _availability(self):
        for row in self:
            row.intake_open = bool(row.intake_id and row.session_id and row.intake_id._is_open())

    @api.onchange('partner_id')
    def _contact(self):
        self.phone = self.partner_id.phone
        self.email = self.partner_id.email

    def _check_window(self):
        self.ensure_one()
        require(self.session_id and self.intake_id.company_id == self.env.company
                and self.session_id.program_id == self.program_id and self.intake_id._is_open(),
                self.env._("This intake is closed. Choose an open admission session for this institution."))

    @api.model
    def _lock_intakes(self, intakes):
        intakes.check_access('read')
        for intake in intakes:
            intake._authorize('admissions')
        sessions = intakes.session_id
        sessions.check_access('read')
        sessions.year_id._lock()
        sessions._lock()
        intakes._lock()
        intakes.program_id._lock()

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        allowed = set(self._editable.split()) - {'reason'} | {'intake_id', 'partner_id', 'company_id'}
        for vals in vals_list:
            if vals.keys() - allowed or vals.get('company_id', self.env.company.id) != self.env.company.id:
                raise AccessError(self.env._("Use the assigned intake. References and scores are generated automatically."))
            require(vals.get('intake_id') and vals.get('partner_id'), self.env._("Select an intake and an applicant."))
        self._lock_intakes(self.env['gt.cu.intake'].browse(sorted({v['intake_id'] for v in vals_list})))
        result = self.browse()
        for vals in vals_list:
            intake, partner = vals['intake_id'], vals['partner_id']
            # One stable key across retries, backed by UNIQUE(intake_id, partner_id).
            existing = self.search([('intake_id', '=', intake), ('partner_id', '=', partner)], limit=1)
            if existing:
                result += existing
                continue
            row = super().create(dict(vals, name=f'APP-{intake:05d}-{partner:06d}', score=0))
            row._update_draft(vals)
            row._audit('Application draft created', '', row.name)
            result += row
        return result

    @atomic
    def write(self, vals):
        if vals.keys() <= {'reason'}:
            return super().write(vals)
        self.check_access('write')
        self._lock_intakes(self.intake_id)
        result = super().write(vals)
        for row in self:
            row._update_draft(vals)
        return result

    def _update_draft(self, vals):
        changes = {'score': self._percentage()}
        if vals.keys() & {'photo', 'identity_proof', 'evidence'}:
            changes['upload_revision'] = self.upload_revision + 1
            self._audit('Application documents updated', self.upload_revision, changes['upload_revision'])
        self._put(**changes)

    def _percentage(self):
        for value in (self.marks, self.maximum):
            require(not value or re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,2})?', value.strip()),
                    self.env._("Enter non-negative marks with at most two decimal places."))
        if not self.maximum:
            return 0
        maximum = Decimal(self.maximum)
        require(maximum > 0, self.env._("Maximum marks must be greater than zero."))
        if not self.marks:
            return 0
        marks = Decimal(self.marks)
        require(marks <= maximum, self.env._("Marks obtained cannot exceed maximum marks."))
        return float((100 * marks / maximum).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))

    @api.onchange('marks', 'maximum')
    def _show_score(self):
        self.score = self._percentage()

    def _check_draft(self):
        self._authorize('admissions')
        self._check_window()
        self.partner_id.check_access('read')
        require(self.partner_id.active and not self.partner_id.is_company and self.partner_id.name,
                self.env._("Choose an active individual applicant."))
        require(not self.birth_date or self.birth_date < fields.Datetime.now().date(),
                self.env._("Date of birth must be in the past."))
        self._percentage()
        self._check_files()

    def _check_files(self):
        for key in ('photo', 'identity_proof', 'evidence'):
            value = self[key]
            if not value:
                continue
            self._check_file(key, value)

    def _check_file(self, key, value):
        label = self._fields[key].string
        require(value.size <= 5 * 1024 * 1024, self.env._("%s must be at most 5 MB.", label))
        try:
            if key != 'photo' and value.content.startswith(b'%PDF-'):
                pdf = PdfReader(BytesIO(value.content), strict=False)
                valid = not pdf.is_encrypted and bool(len(pdf.pages))
            else:
                with Image.open(BytesIO(value.content), formats=['JPEG', 'PNG']) as picture:
                    valid = picture.width * picture.height <= 16000000
                    if valid:
                        picture.load()
        except Exception:
            valid = False
        formats = 'JPEG or PNG' if key == 'photo' else 'JPEG, PNG or PDF'
        require(valid, self.env._("%s must be a readable %s file.", label, formats))

    def action_save_draft(self):
        self._authorize('admissions')
        require(self.state == 'draft', self.env._("This application has already been submitted."))
        self._check_window()
        return True

    @atomic
    def action_submit(self):
        self._authorize('admissions')
        self.check_access('write')
        self._lock_intakes(self.intake_id)
        self._lock()
        if self.submitted_at:
            return True
        require(self.state == 'draft', self.env._("Only a draft can be submitted."))
        self._check_draft()
        require(self.birth_date, self.env._("Enter the applicant's date of birth."))
        require(self.email and re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', self.email.strip()),
                self.env._("Enter a valid email address."))
        require(self.phone and re.fullmatch(r'\+?[0-9 ()-]+', self.phone.strip())
                and 7 <= len(re.sub(r'\D', '', self.phone)) <= 15, self.env._("Enter a valid phone number."))
        require(self.prior_exam and self.prior_exam.strip(), self.env._("Enter the previous examination."))
        require(self.marks and self.maximum, self.env._("Enter marks obtained and maximum marks."))
        require(self.photo, self.env._("Upload the applicant photo."))
        require(self.identity_proof, self.env._("Upload identity proof."))
        require(self.evidence, self.env._("Upload the marksheet."))
        self._put(state='submitted', submitted_at=fields.Datetime.now(), submitted_by=self.env.uid,
                  applicant_name=self.partner_id.name, program_name=self.program_id.display_name,
                  session_name=self.session_id.name, score=self._percentage())
        self._audit('Application submitted', 'draft', self.name)
        self._start_review()
        return True

    def _check_print(self):
        self.ensure_one()
        self._authorize('admissions')
        require(self.submitted_by and self.submitted_at, self.env._("Submit a complete application before printing."))

    def action_print_application(self):
        self._check_print()
        return self.env.ref('gt_college_university.application_report').report_action(self)


class ApplicationReport(models.AbstractModel):
    _name = 'report.gt_college_university.application_pdf'
    _description = 'Application form for the assigned Admission Officer'

    @api.model
    def _get_report_values(self, docids, data=None):
        require(docids and len(docids) == 1, self.env._("Print one application at a time."))
        doc = self.env['gt.cu.application'].browse(docids)
        doc._check_print()
        return dict(docs=doc, doc_ids=doc.ids, doc_model=doc._name)

