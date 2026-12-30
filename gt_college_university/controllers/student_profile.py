from odoo import http
from odoo.http import request


class StudentPortal(http.Controller):
    @http.route('/my/studies', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def profile(self, **kwargs):
        profile = request.env['gt.cu.student']._portal_profile(request.env.website.company_id)
        response = request.render('gt_college_university.my_student_profile', {'profile': profile})
        response.headers['Cache-Control'] = 'private, no-store'
        return response
