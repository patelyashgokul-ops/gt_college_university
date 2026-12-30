from io import BytesIO

import xlsxwriter

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.tools.binary import BinaryBytes

from .foundation import link, require
from .student_status import STATES


class EnrollmentReport(models.TransientModel):
    _name = 'gt.cu.enrollment.report'
    _inherit = 'gt.cu.wizard'
    _description = 'Student Enrollment Report'

    program_id = link('program', required=False)
    batch_id = link('batch', required=False)
    date_from = fields.Date('Admitted from')
    date_to = fields.Date('Admitted through')
    status = fields.Selection([('current', 'Current enrollments'), *STATES, ('all', 'All')],
                              default='current', required=True)
    preview_ids = fields.Many2many('gt.cu.enrollment', compute='_preview', compute_sudo=False,
                                   context={'active_test': False})
    total = fields.Integer(compute='_preview', compute_sudo=False)
    file = fields.Binary(compute='_export', compute_sudo=False, attachment=False)

    @api.onchange('program_id')
    def _reset_batch(self):
        if self.program_id and self.batch_id.program_id != self.program_id:
            self.batch_id = False

    def _rows(self):
        self.ensure_one()
        if (self.company_id != self.env.company or
                'registrar' not in self.env['gt.cu.assignment']._current().mapped('role')):
            raise AccessError(self.env._('Select the current institution as Registrar.'))
        require(not self.date_from or not self.date_to or self.date_from <= self.date_to,
                'The admission date range is reversed.')
        require(not self.batch_id or not self.program_id or self.batch_id.program_id == self.program_id,
                'Select a batch in the chosen program.')
        domain = [('company_id', '=', self.company_id.id), ('student_id', '!=', False)]
        if self.status == 'current':
            domain.append(('active', '=', True))
        elif self.status != 'all':
            domain.append(('student_status', '=', self.status))
        for key, op, value in [('program_id', '=', self.program_id.id), ('batch_id', '=', self.batch_id.id),
                               ('admission_date', '>=', self.date_from), ('admission_date', '<=', self.date_to)]:
            if value:
                domain.append((key, op, value))
        return self.env['gt.cu.enrollment'].with_context(active_test=False).search(
            domain, order='admission_date, name, id')

    @api.depends('program_id', 'batch_id', 'date_from', 'date_to', 'status', 'company_id')
    def _preview(self):
        for wizard in self:
            rows = wizard._rows()
            wizard.preview_ids = rows
            wizard.total = len(rows)

    def action_export(self):
        self._check()
        require(self._rows(), 'No enrollments match these filters.')
        return dict(type='ir.actions.act_url', target='download',
                    url=f'/web/content/{self._name}/{self.id}/file/R09.xlsx?download=true&nocache=true')

    @api.depends('program_id', 'batch_id', 'date_from', 'date_to', 'status', 'company_id')
    def _export(self):
        for wizard in self:
            wizard._check()
            rows = wizard._rows()
            require(rows, 'No enrollments match these filters.')
            wizard.file = BinaryBytes(wizard._workbook(rows), filename='R09.xlsx')

    def _workbook(self, rows):
        output = BytesIO()
        with xlsxwriter.Workbook(output, {'in_memory': True, 'strings_to_formulas': False,
                                         'strings_to_urls': False}) as book:
            sheet = book.add_worksheet('Enrollments')
            title = book.add_format({'bold': True, 'font_size': 15, 'font_color': '#153451'})
            heading = book.add_format({'bold': True, 'font_color': '#FFFFFF', 'bg_color': '#12675E'})
            date = book.add_format({'num_format': 'yyyy-mm-dd'})
            sheet.merge_range('A1:H1', 'R09  Student Enrollment Report', title)
            sheet.set_row(0, 26)
            sheet.merge_range('A2:H2', f'{self.company_id.name}  |  {self.env.user.name}  |  {fields.Date.today()}')
            sheet.merge_range('A3:H3', '  |  '.join([
                self.program_id.name or 'All programs', self.batch_id.name or 'All batches',
                f"{self.date_from or 'Start'} to {self.date_to or 'End'}",
                dict(self._fields['status'].selection)[self.status], f'Enrollments: {len(rows)}']))
            sheet.write_row(4, 0, ['Student ID', 'Student', 'Enrollment', 'Program', 'Batch',
                                   'Admission date', 'Application', 'Status'], heading)
            for col, width in enumerate((17, 29, 18, 39, 27, 19, 24, 16)):
                sheet.set_column(col, col, width)
            for index, row in enumerate(rows, 5):
                for col, value in enumerate((row.student_id.name, row.partner_id.name, row.name,
                                             row.program_id.name, row.batch_id.name)):
                    sheet.write_string(index, col, value or '')
                sheet.write_datetime(index, 5, row.admission_date, date)
                sheet.write_string(index, 6, row.application_id.name)
                sheet.write_string(index, 7, dict(STATES)[row.student_status])
            sheet.autofilter(4, 0, len(rows) + 4, 7)
            sheet.freeze_panes(5, 0)
            sheet.set_landscape()
            sheet.fit_to_pages(1, 0)
            sheet.repeat_rows(0, 4)
            sheet.set_footer('&LR09&RPage &P of &N')
        return output.getvalue()
