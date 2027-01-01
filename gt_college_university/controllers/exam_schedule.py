from odoo import http
from odoo.http import request


class MyExaminations(http.Controller):
    @http.route('/my/studies/exams', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def my_exams(self, **kw):
        student = request.env['gt.cu.student']._portal_student(request.env.website.company_id)
        if not student:
            raise request.not_found()
        papers = student.env['gt.cu.exam.release']._for_student(student)
        response = request.render('gt_college_university.my_examinations', dict(papers=papers))
        response.headers['Cache-Control'] = 'private, no-store'
        return response
