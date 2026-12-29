from odoo import api, fields, models

from .foundation import require


class AllocationLinks(models.AbstractModel):
    _name = 'gt.cu.allocation.links'
    _description = 'Curriculum Navigation'

    allocation_count = fields.Integer(compute='_allocation_count')

    def _target(self):
        name = self._name.split('.')[-1]
        if name in ('teaching', 'faculty'):
            return self.env['gt.cu.responsibility'], 'assignment_id' if name == 'teaching' else 'faculty_id'
        if name == 'subject':
            return self.env['gt.cu.allocation.line'], 'subject_id'
        return self.env['gt.cu.allocation'], name + '_id'

    @api.depends_context('uid', 'company')
    def _allocation_count(self):
        model, key = self._target()
        counts = dict(model._read_group([(key, 'in', self.ids)], [key], ['__count'])) if (
            self.ids and model.has_access('read')) else {}
        for row in self:
            row.allocation_count = counts.get(row, 0)

    def action_allocations(self):
        self.ensure_one()
        self.check_access('read')
        model, key = self._target()
        model.check_access('read')
        domain = [(key, '=', self.id)]
        if self._name == 'gt.cu.subject':
            domain = [('line_ids.subject_id', '=', self.id)]
            model = self.env['gt.cu.allocation']
        periods = model._name == 'gt.cu.responsibility'
        return dict(type='ir.actions.act_window', name=self.env._("Teaching Periods") if periods else
                    self.env._("Subject Allocation"), res_model=model._name, domain=domain,
                    views=[(False, 'list')] if periods else [(False, 'list'), (False, 'form')],
                    context={'default_semester_id': self.id} if self._name == 'gt.cu.semester' else {})


class Department(models.Model):
    _name = 'gt.cu.department'
    _inherit = [_name, 'gt.cu.allocation.links']


class Program(models.Model):
    _name = 'gt.cu.program'
    _inherit = [_name, 'gt.cu.allocation.links']


class Batch(models.Model):
    _name = 'gt.cu.batch'
    _inherit = [_name, 'gt.cu.allocation.links']


class Semester(models.Model):
    _name = 'gt.cu.semester'
    _inherit = [_name, 'gt.cu.allocation.links']

    def _before_edit(self, vals):
        super()._before_edit(vals)
        if vals.keys() & {'year_id', 'teaching_start', 'teaching_end', 'start_date', 'end_date'}:
            require(not self.env['gt.cu.allocation'].sudo().search_count([
                ('semester_id', 'in', self.ids), ('confirmed_on', '!=', False)], limit=1),
                self.env._("Preserve the year and teaching dates of a confirmed curriculum."))


class Subject(models.Model):
    _name = 'gt.cu.subject'
    _inherit = [_name, 'gt.cu.allocation.links']


class Faculty(models.Model):
    _name = 'gt.cu.faculty'
    _inherit = [_name, 'gt.cu.allocation.links']


class Teaching(models.Model):
    _name = 'gt.cu.teaching'
    _inherit = [_name, 'gt.cu.allocation.links']

    @api.depends('faculty_id.name', 'name')
    @api.depends_context('allocation_choice')
    def _compute_display_name(self):
        if not self.env.context.get('allocation_choice'):
            return super()._compute_display_name()
        for row in self:
            row.display_name = f'{row.faculty_id.name} · {row.name}'

