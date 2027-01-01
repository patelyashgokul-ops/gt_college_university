from odoo import http
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request

from .fees import download


class MyExaminations(http.Controller):
    @http.route('/my/studies/exams', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def my_exams(self, **kw):
        student = request.env['gt.cu.student']._portal_student(request.env.website.company_id)
        if not student:
            raise request.not_found()
        papers = student.env['gt.cu.exam.release']._for_student(student)
        issues = student.env['gt.cu.hall.ticket'].search([
            ('company_id', '=', student.company_id.id), ('student_id', '=', student.id)])
        tickets = [dict(id=t.id, name=t.name, session=t.session_id.name, papers=t.papers)
                   for t in issues if t._current()]
        response = request.render('gt_college_university.my_examinations', dict(
            papers=papers, tickets=tickets, previous=bool(issues)))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @http.route('/college/hall-ticket/<int:tid>', type='http', auth='user', website=True,
                methods=['GET'], sitemap=False)
    def ticket(self, tid, **kw):
        model = request.env['gt.cu.hall.ticket']
        if request.env.user._is_portal():
            student = request.env['gt.cu.student']._portal_student(request.env.website.company_id)
            if not student:
                raise request.not_found()
            ticket = model.sudo().search([('id', '=', tid), ('company_id', '=', student.company_id.id),
                                          ('student_id', '=', student.id)])
        else:
            ticket = model.browse(tid).exists()
            if ticket:
                try:
                    ticket._authorize('examiner')
                except AccessError:
                    raise request.not_found()
        if not ticket or not ticket._current():
            raise request.not_found()
        return download(ticket.sudo().pdf.content, ticket.name + '.pdf', 'application/pdf')

    @http.route('/my/studies/results', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def my_results(self, **kw):
        student = request.env['gt.cu.student']._portal_student(request.env.website.company_id)
        if not student:
            raise request.not_found()
        rows = student.env['gt.cu.result.release']._portal_rows(student)
        options = student.env['gt.cu.reexam']._options(student)
        response = request.render('gt_college_university.my_results', dict(results=rows, options=options,
                                error=request.session.pop('reexam_error', None)))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @http.route('/my/studies/reexam/<int:backlog>/<int:session>', type='http', auth='user',
                website=True, methods=['POST'], csrf=True, sitemap=False)
    def apply_reexam(self, backlog, session, **kw):
        student = request.env['gt.cu.student']._portal_student(request.env.website.company_id)
        if not student:
            raise request.not_found()
        try:
            request.env['gt.cu.reexam']._apply(student, backlog, session)
        except AccessError:
            raise request.not_found()
        except ValidationError as error:
            request.session['reexam_error'] = str(error)
        return request.redirect('/my/studies/results#backlogs')
