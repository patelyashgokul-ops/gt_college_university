from odoo import fields, models
from odoo.exceptions import AccessError
from odoo.fields import Domain


class Student(models.Model):
    _inherit = 'gt.cu.student'

    def _study_enrollments(self):
        self.ensure_one()
        return self.with_context(active_test=False).enrollment_ids.filtered(
            lambda e: e.company_id == self.company_id and e.student_id == self and e.partner_id == self.partner_id
            and e.program_id and e.batch_id.program_id == e.program_id
            and (e.student_status == 'completed' or (e.active and e.student_status in ('active', 'hold', 'enrolled')))
        ).sorted('id')


class Enrollment(models.Model):
    _inherit = 'gt.cu.enrollment'

    def _study_fees(self):
        self.ensure_one()
        return self.env['gt.cu.fee'].search([
            ('company_id', '=', self.company_id.id), ('enrollment_id', '=', self.id),
            ('invoice_id.state', '=', 'posted'), ('invoice_id.company_id', '=', self.company_id.id),
            ('invoice_id.partner_id', '=', self.partner_id.id)], order='id')


class Move(models.Model):
    _inherit = 'account.move'

    college_fee_ids = fields.One2many('gt.cu.fee', 'invoice_id', groups='base.group_system')

    def _college_financial_record(self):
        return bool(self.sudo().college_fee_ids or self.sudo().reversed_entry_id.college_fee_ids)

    def _college_domain(self):
        tuition = Domain('college_fee_ids', 'any!', Domain.TRUE)
        return tuition | Domain('reversed_entry_id', 'any!', tuition)

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if not self.env.su and self.env.user.share:
            # Native invoice access can include a whole commercial family. Serve tuition only via My Fees.
            return domain & ~self._college_domain()
        return domain


class MoveLine(models.Model):
    _inherit = 'account.move.line'

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if not self.env.su and self.env.user.share:
            return domain & Domain('move_id', 'not any!', self.env['account.move']._college_domain())
        return domain


class Attachment(models.Model):
    _inherit = 'ir.attachment'

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if not self.env.su and self.env.user.share:
            moves = self.env['account.move'].sudo()
            domain &= ~(Domain('res_model', '=', 'account.move') &
                        Domain('res_id', 'in', moves._search(moves._college_domain())))
        return domain


class Binary(models.AbstractModel):
    _inherit = 'ir.binary'

    def _find_record(self, xmlid=None, res_model='ir.attachment', res_id=None, access_token=None, field=None):
        record = super()._find_record(xmlid, res_model, res_id, access_token, field)
        if not self.env.su and self.env.user.share:
            target = record.sudo()
            if record._name == 'ir.attachment' and target.res_model and target.res_id and target.res_model in self.env:
                target = self.env[target.res_model].sudo().browse(target.res_id).exists()
            protected = {'gt.cu.student', 'gt.cu.enrollment', 'gt.cu.hall.ticket', 'gt.cu.fee',
                         'gt.cu.receipt', 'gt.cu.transcript', 'gt.cu.academic.document',
                         'gt.cu.record.issue.wizard', 'gt.cu.result.release', 'gt.cu.semester.result'}
            if target and (target._name in protected or
                           (target._name == 'account.move' and target._college_financial_record())):
                raise AccessError('Use the verified student download.')
        return record
