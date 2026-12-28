from odoo import api, models
from odoo.exceptions import AccessError


class ResCompany(models.Model):
    _inherit = 'res.company'

    @api.model
    def get_college_institution_view(self):
        """Resolve the active institution afresh, including on company switches."""
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(self.env._("Only system administrators can open Institution."))
        company = self.env.company
        company.check_access('read')
        return {
            'resId': company.id,
            'viewId': self.env.ref('gt_college_university.view_institution_form').id,
        }
