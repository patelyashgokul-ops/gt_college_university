from odoo import http
from odoo.http import request
from odoo.exceptions import UserError


class StudentPortal(http.Controller):
    @http.route('/my/studies', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def profile(self, **kwargs):
        profile = request.env['gt.cu.student']._portal_profile(request.env.website.company_id)
        response = request.render('gt_college_university.my_student_profile', {'profile': profile})
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @http.route('/my/studies/subjects', type='http', auth='user', website=True,
                methods=['GET', 'POST'], sitemap=False)
    def subjects(self, **params):
        student = request.env['gt.cu.student']._portal_student(request.env.website.company_id)
        terms = student.enrollment_ids.term_ids if student else []
        message = error = ''
        picked = None
        target = None
        if request.httprequest.method == 'POST':
            if student:
                student._lock()
                if request.env['gt.cu.student']._portal_student(request.env.website.company_id) != student:
                    return request.not_found()
            form = request.httprequest.form
            target = next((t for t in terms if str(t.id) == form.get('term')), None)
            if not target:
                return request.not_found()
            try:
                picked = [int(i) for i in form.getlist('subject')]
                operation = form.get('operation')
                result = target._choose(operation, picked, int(form.get('version', '')))
                if operation == 'validate':
                    message = result['message']
                else:
                    return request.redirect('/my/studies/subjects', code=303)
            except ValueError:
                error = 'Refresh the page and choose valid subjects.'
            except UserError as exc:
                error = str(exc)
        cards = []
        for term in terms:
            allocation = term._allocation()
            latest = term._latest()
            ids = picked if term == target and picked is not None else term._defaults(allocation).ids
            lines = allocation.line_ids
            total = (latest.selected if latest.state in ('submitted', 'approved')
                     else sum(l.credits for l in lines if l.id in ids))
            cards.append(dict(term=term, latest=latest, lines=lines, ids=ids,
                              total=total,
                              opened=term.enrollment_id.student_status == 'active'
                              and term.semester_id.registration_availability() == 'open'))
        response = request.render('gt_college_university.my_subjects',
                                  dict(cards=cards, message=message, error=error))
        response.headers['Cache-Control'] = 'private, no-store'
        return response
