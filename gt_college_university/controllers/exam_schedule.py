from odoo import http
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request

from .studies import private_page, studies

from .fees import download


class MyExaminations(http.Controller):
    @http.route('/my/studies/exams', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def my_exams(self, **kw):
        student, enrollment, nav = studies()
        papers = student.env['gt.cu.exam.release']._for_student(student, enrollment)
        issues = student.env['gt.cu.hall.ticket'].search([
            ('company_id', '=', student.company_id.id), ('student_id', '=', student.id), ('form_id.enrollment_id', '=', enrollment.id)])
        tickets = [dict(id=t.id, name=t.name, session=t.session_id.name, papers=t.papers)
                   for t in issues if t._current()]
        return private_page('my_examinations', nav,
            papers=papers, tickets=tickets, previous=bool(issues))

    @http.route('/college/hall-ticket/<int:tid>', type='http', auth='user', website=True,
                methods=['GET'], sitemap=False)
    def ticket(self, tid, **kw):
        model = request.env['gt.cu.hall.ticket']
        if request.env.user._is_portal():
            student, enrollment, nav = studies()
            ticket = model.sudo().search([('id', '=', tid), ('company_id', '=', student.company_id.id),
                                          ('student_id', '=', student.id), ('form_id.enrollment_id', '=', enrollment.id)])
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
        student, enrollment, nav = studies()
        rows = student.env['gt.cu.result.release']._portal_rows(student, enrollment)
        options = student.env['gt.cu.reexam']._options(student, enrollment)
        return private_page('my_results', nav, results=rows, options=options,
                            error=request.session.pop(f'reexam_error_{enrollment.id}', None))

    @http.route('/my/studies/reexam/<int:backlog>/<int:session>', type='http', auth='user',
                website=True, methods=['POST'], csrf=True, sitemap=False)
    def apply_reexam(self, backlog, session, **kw):
        student, enrollment, nav = studies()
        try:
            request.env['gt.cu.reexam']._apply(student, backlog, session, enrollment)
        except AccessError:
            raise request.not_found()
        except ValidationError as error:
            request.session[f'reexam_error_{enrollment.id}'] = str(error)
        return request.redirect('/my/studies/results#backlogs')
