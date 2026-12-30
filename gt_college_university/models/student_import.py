import re
from collections import defaultdict
from datetime import date
from io import BytesIO
from zipfile import ZipFile

import xlsxwriter
from openpyxl import load_workbook

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.binary import BinaryBytes

from .duplicate_review import normalized, person_digest
from .foundation import link, require
from .history import atomic
from .student_profile import REG

HEADERS = ('Source ID', 'Person key', 'Full name', 'Birth date', 'Email', 'Phone',
           'Program code', 'Batch code', 'Semester')
LIMIT = 500


def read_sheet(content):
    require(len(content) <= 2_000_000, 'Upload an XLSX file under 2 MB.')
    try:
        with ZipFile(BytesIO(content)) as archive:
            require(sum(i.file_size for i in archive.infolist()) <= 8_000_000
                    and not any(n.endswith('.bin') for n in archive.namelist()),
                    'Use a small workbook without macros.')
        book = load_workbook(BytesIO(content), read_only=True, keep_links=False)
        try:
            require(len(book.sheetnames) == 1, 'Use only the template sheet.')
            sheet = book.active
            require(sheet.max_column == len(HEADERS) and sheet.max_row <= LIMIT + 1,
                    'Use the nine template columns and at most 500 data rows.')
            rows = sheet.iter_rows()
            require(tuple(c.value for c in next(rows)) == HEADERS, 'Keep the original template headings.')
            data = []
            for number, cells in enumerate(rows, 2):
                if all(c.value is None for c in cells):
                    continue
                values = [c.value.strip() if c.data_type == 's' and isinstance(c.value, str) else ''
                          for c in cells]
                error = next(('Enter %s as text, without formulas.' % h for h, c in zip(HEADERS, cells)
                              if c.value is not None and c.data_type != 's'), '')
                data.append((number, values, error))
            require(data, 'Add student rows below the headings.')
            return data
        finally:
            book.close()
    except ValidationError:
        raise
    except Exception:
        raise ValidationError('Upload a readable XLSX file using the student template.') from None


def signals(key, email, phone, name, birth):
    return {k: v for k, v in dict(key=key, email=normalized(email), phone=re.sub(r'\D', '', phone or ''),
                                  birth=(normalized(name), birth) if name and birth else None).items() if v}.items()


class Student(models.Model):
    _inherit = 'gt.cu.student'

    import_source = fields.Char('Source ID', groups=REG, readonly=True, copy=False)
    import_birth_date = fields.Date(groups=REG, readonly=True)
    import_batch_id = link('batch', required=False, groups=REG, readonly=True)
    import_semester_id = link('semester', required=False, groups=REG, readonly=True)
    _source_unique = models.Constraint('UNIQUE(company_id, import_source)', 'Source ID already imported.')


class StudentImportWizard(models.TransientModel):
    _name = 'gt.cu.student.import.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Import student profiles'

    batch_id = link('batch', required=False)
    upload = fields.Binary('Completed XLSX', attachment=False)
    template = fields.Binary(compute='_template', attachment=False)

    def _template(self):
        output = BytesIO()
        with xlsxwriter.Workbook(output, {'in_memory': True}) as book:
            sheet = book.add_worksheet('Students')
            sheet.freeze_panes(1, 2)
            sheet.set_column(0, 8, 19, book.add_format({'num_format': '@'}))
            sheet.set_column(2, 4, 32, book.add_format({'num_format': '@'}))
            sheet.write_row(0, 0, HEADERS, book.add_format({'bold': True, 'font_color': 'white',
                                                          'bg_color': '#175654'}))
            sheet.write_comment('B1', 'Verified institutional person key, 4 to 64 letters, digits or hyphens.')
            sheet.write_comment('D1', 'YYYY-MM-DD as text')
        self.template = BinaryBytes(output.getvalue(), filename='Students.xlsx')

    def action_template(self):
        self._check()
        return dict(type='ir.actions.act_url', target='download',
                    url=f'/web/content/{self._name}/{self.id}/template/Students.xlsx?download=true&nocache=true')

    @atomic
    def action_validate(self):
        self._check()
        require(self.company_id == self.env.company and self.batch_id and self.upload,
                'Select a batch in the current institution and upload the completed template.')
        self.batch_id._authorize('registrar')
        data = read_sheet(self.upload.content)
        run = self.batch_id._new('student.import', batch_id=self.batch_id.id, owner_id=self.env.uid)
        run._preview(data)
        self.write({'upload': False})
        return run.with_env(self.env)._open()


class StudentImport(models.Model):
    _name = 'gt.cu.student.import'
    _inherit = 'gt.cu.record'
    _description = 'Student import'
    _rec_name = 'batch_id'
    _order = 'id desc'

    batch_id = link('batch')
    owner_id = fields.Many2one('res.users', string='Registrar', required=True)
    row_ids = fields.One2many('gt.cu.student.import.row', 'run_id')
    state = fields.Selection([('preview', 'Preview'), ('done', 'Completed')], default='preview', required=True)
    ready = fields.Integer(compute='_counts')
    created = fields.Integer(compute='_counts')
    rejected = fields.Integer(compute='_counts')
    prior = fields.Integer('Previously imported', compute='_counts')
    total = fields.Integer(compute='_counts')

    @api.depends('row_ids.state')
    def _counts(self):
        for run in self:
            states = run.row_ids.mapped('state')
            run.total = len(states)
            for state in ('ready', 'created', 'rejected', 'prior'):
                run[state] = states.count(state)

    def _index(self):
        domain = [('company_id', '=', self.company_id.id)]
        prior, known = {}, set()
        for student in self.env['gt.cu.student'].sudo().search(domain):
            if student.import_source:
                prior[student.import_source] = student
            known.update(signals(student.person_key, student.email, student.phone,
                                 student.partner_id.name, student.birth_date))
        for app in self.env['gt.cu.application'].sudo().search(domain):
            known.update(signals(app.person_key, app.email, app.phone, app.applicant_name, app.birth_date))
        return prior, known

    def _preview(self, data):
        groups = defaultdict(set)
        seen = set()
        for number, values, error in data:
            source, key, name, birth, email, phone, program, batch, term = values
            source, key = source.upper(), key.upper()
            error = error or next(('Missing %s.' % h for h, v in zip(HEADERS, values) if not v), '')
            try:
                dob = date.fromisoformat(birth)
                if dob.isoformat() != birth or dob >= fields.Date.today():
                    raise ValueError
            except ValueError:
                dob = False
                error = error or 'Use a past birth date in YYYY-MM-DD format.'
            if not re.fullmatch(r'[A-Z0-9][A-Z0-9._-]{0,63}', source):
                error = error or 'Invalid source ID.'
            if not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{3,63}', key):
                error = error or 'Enter a verified institutional person key.'
            if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
                error = error or 'Invalid email.'
            if not re.fullmatch(r'\+?[0-9 ()-]+', phone) or not 7 <= len(re.sub(r'\D', '', phone)) <= 15:
                error = error or 'Invalid phone.'
            if any(len(v) > 255 for v in values):
                error = 'Maximum 255 characters per cell.'
            digest = person_digest(self.company_id.id, key) if key else False
            signature = (source, digest, name, birth, email, phone, program, batch, term)
            if signature in seen:
                error = 'Duplicate row in file.'
            seen.add(signature)
            row = self._new('student.import.row', run_id=self.id, number=number, source=source,
                            person_key=digest, full_name=name, birth_date=dob, email=email, phone=phone,
                            program=program, batch=batch, term=term, reason=error,
                            state='rejected' if error else 'ready')
            for signal in row._signals():
                groups[signal].add(signature)
            if source:
                groups['source', source].add(signature)
        self._review(groups)

    def _review(self, groups=None, commit=False):
        prior, known = self._index()
        batch = self.batch_id
        terms = {str(t.number): t for t in batch.semester_ids if t.active and t.status in ('draft', 'open')}
        for row in self.row_ids.filtered(lambda r: r.state == 'ready'):
            existing = prior.get(row.source)
            if groups and len(groups['source', row.source]) > 1:
                row._reject('Conflicting source ID in file.')
            elif groups and any(len(groups[s]) > 1 for s in row._signals()):
                row._reject('Ambiguous identity in file. Review the matching details.')
            elif existing and existing.person_key == row.person_key:
                row._put(state='prior', student_id=existing.id, reason='Source already imported. Original unchanged.')
            elif existing or known.intersection(row._signals()):
                row._reject('Possible existing identity or source conflict. Check before retrying.')
            elif not (batch.active and batch.status == 'active' and batch.code == row.batch):
                row._reject('Unknown batch or outside the selected active batch.')
            elif not batch.program_id.active or row.program != batch.program_id.code:
                row._reject('Program does not match the selected batch.')
            elif row.term not in terms:
                row._reject('Unknown or closed semester for this batch.')
            elif commit:
                row._create_profile(terms[row.term])

    @atomic
    def action_import(self):
        self._authorize('registrar')
        require(self.owner_id == self.env.user, 'Only the validating Registrar can confirm this import.')
        self._lock()
        require(self.state == 'preview' and self.ready, 'No ready rows remain.')
        self.batch_id._authorize('registrar')
        self.batch_id._lock()
        self.batch_id.program_id._lock()
        self.batch_id.semester_ids._lock()
        # Serialize against the identity review workflow and other imports.
        self.env.cr.execute('UPDATE res_company SET write_date=write_date WHERE id=%s', (self.company_id.id,))
        self.sudo().with_context({}, allowed_company_ids=[self.company_id.id])._review(commit=True)
        self._put(state='done')
        self._audit('Student profile import', self.total, self.created)
        return dict(type='ir.actions.client', tag='reload')


class StudentImportRow(models.Model):
    _name = 'gt.cu.student.import.row'
    _inherit = 'gt.cu.record'
    _description = 'Student import row'
    _rec_name = 'source'
    _order = 'number'

    run_id = link('student.import', index=True)
    number = fields.Integer('Row', aggregator=False)
    source = fields.Char('Source ID')
    person_key = fields.Char(groups='base.group_system')
    full_name = fields.Char()
    birth_date = fields.Date()
    email = fields.Char()
    phone = fields.Char()
    program = fields.Char()
    batch = fields.Char()
    term = fields.Char('Semester')
    state = fields.Selection([('ready', 'Ready'), ('created', 'Created'), ('prior', 'Previously imported'),
                              ('rejected', 'Rejected')], required=True)
    reason = fields.Char()
    student_id = link('student', required=False)

    def _signals(self):
        return signals(self.person_key, self.email, self.phone, self.full_name, self.birth_date)

    def _reject(self, reason):
        self._put(state='rejected', reason=reason)

    def _create_profile(self, term):
        partner = self.env['res.partner'].with_context({}, allowed_company_ids=[self.company_id.id],
                                                       tracking_disable=True).create(dict(
            name=self.full_name, email=self.email, phone=self.phone, company_id=self.company_id.id))
        number = self.env.ref('gt_college_university.sequence_student').sudo().next_by_id()
        student = self._new('student', name=number, partner_id=partner.id, person_key=self.person_key,
                            import_source=self.source, import_birth_date=self.birth_date,
                            import_batch_id=term.batch_id.id, import_semester_id=term.id,
                            email=self.email, phone=self.phone)
        self._put(state='created', student_id=student.id)
