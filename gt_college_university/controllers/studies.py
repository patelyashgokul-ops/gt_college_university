from odoo import http
from odoo.http import request
from odoo.addons.account.controllers.portal import PortalAccount


def studies(optional=False):
    """Session stores only a preference. Rebuild the allowed set for every request."""
    company = request.env.website.company_id
    model = request.env['gt.cu.student']
    student = model._portal_student(company)
    key = f'college_program_{company.id}_{request.env.uid}'
    permitted = student._study_enrollments() if student else request.env['gt.cu.enrollment'].browse()
    selected = permitted.filtered(lambda e: e.id == request.session.get(key)) or permitted[:1]
    if not selected and not optional:
        raise request.not_found()
    nav = dict(programs=[dict(id=e.id, label=f'{e.program_id.code} / {e.name}' if len(permitted) > 1 else f'{e.name} / {e.program_id.name}') for e in permitted],
               selected=selected.id, path=request.httprequest.path)
    return student, selected, nav


def private_page(template, nav, **values):
    response = request.render('gt_college_university.' + template, dict(values, studies=nav))
    response.headers['Cache-Control'] = 'private, no-store'
    return response


class StudySelection(http.Controller):
    @http.route('/my/studies/program', type='http', auth='user', website=True, methods=['POST'],
                csrf=True, sitemap=False)
    def select_program(self, enrollment='', section='', **kw):
        student, current, nav = studies()
        choice = next((p for p in nav['programs'] if str(p['id']) == enrollment), None)
        if not choice:
            raise request.not_found()
        request.session[f'college_program_{student.company_id.id}_{request.env.uid}'] = choice['id']
        paths = ('subjects', 'fees', 'exams', 'results', 'transcript', 'documents')
        return request.redirect('/my/studies' + ('/' + section if section in paths else ''), code=303)


class CollegeInvoices(PortalAccount):
    @http.route()
    def portal_my_invoice_detail(self, invoice_id, access_token=None, report_type=None, download=False, **kw):
        if request.env.user.share:
            move = request.env['account.move'].sudo().browse(invoice_id).exists()
            if move and move._college_financial_record():
                student, enrollment, nav = studies()
                fee = enrollment._study_fees().filtered(lambda f: f.invoice_id == move)
                if not fee:
                    raise request.not_found()
                path = '/my/studies/fees'
                if report_type == 'pdf' or download:
                    path += f'/invoice/{fee.id}'
                return request.redirect(path)
        return super().portal_my_invoice_detail(invoice_id, access_token=access_token, report_type=report_type,
                                                download=download, **kw)
