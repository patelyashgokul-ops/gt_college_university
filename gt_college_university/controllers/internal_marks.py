from odoo import http
from odoo.exceptions import AccessError, UserError
from odoo.http import request

from ..models.internal_marks import KINDS


class Marks(http.Controller):
    @http.route(['/college/marks', '/college/marks/<int:sid>'], auth='user', type='http',
                methods=['GET', 'POST'], sitemap=False)
    def marks(self, sid=None, **params):
        user = request.env.user
        if not user._is_internal():
            raise request.not_found()
        first = request.httprequest.cookies.get('cids', '').split('-')[0]
        if first.isdecimal() and int(first) in user.company_ids.ids:
            request.update_context(allowed_company_ids=[int(first)])
        env = request.env
        grants = env['gt.cu.assignment']._current()
        roles = grants.mapped('role')
        if not {'faculty', 'hod'}.intersection(roles):
            raise request.not_found()
        model = env['gt.cu.internal.sheet']
        sheets = model.search([], order='name')
        sheet = sheets.filtered(lambda s: s.id == sid)
        if sid and not sheet:
            raise request.not_found()
        periods = env['gt.cu.responsibility']
        if 'faculty' in roles:
            periods = periods.search([('id', 'in', periods._personal_ids())])
        errors, message = [], ''
        if request.httprequest.method == 'POST':
            data = request.httprequest.form
            action = data.get('operation')
            try:
                version = int(data.get('version', ''))
                if action == 'add':
                    period = periods.filtered(lambda p: p.id == int(data.get('period', '0')))
                    if not period or (sheet and sheet.line_id != period.line_id):
                        raise request.not_found()
                    new = period._add_assessment(data.get('kind'), data.get('title', ''),
                                                 int(data.get('maximum', '')), version)
                    return request.redirect(f'/college/marks/{new.id}', code=303)
                if not sheet:
                    raise request.not_found()
                if action in ('return', 'approve', 'reopen'):
                    sheet._review(version, action, data.get('reason', ''))
                    return request.redirect(f'/college/marks/{sheet.id}', code=303)
                entries = []
                for key, raw in data.items(multi=True):
                    if key.startswith('mark_'):
                        _, reg, aid = key.split('_')
                        entries.append((int(reg), int(aid), raw))
                errors = sheet._save(version, entries, action)
                return request.redirect(f'/college/marks/{sheet.id}?saved={sheet.version}', code=303)
            except AccessError:
                raise request.not_found()
            except ValueError:
                errors = ['Check the assessment, maximum and registration numbers.']
            except UserError as exc:
                errors = [str(exc)]
        rows, review, edit = [], False, False
        if sheet:
            periods = periods.filtered(lambda p: p.line_id == sheet.line_id)
            edit = bool(periods) and sheet.state in ('draft', 'returned')
            review = (sheet.sudo().line_id.allocation_id.department_id in grants._headed()
                      and user not in sheet.revision_ids.filtered('contribution').actor_id)
            roster = sheet._roster()
            if sheet.state in ('submitted', 'locked'):
                roster = sheet.mark_ids.sudo().registration_id.sorted('id')
            rows = sheet._grid(roster)
            if request.httprequest.method == 'GET' and params.get('saved') == str(sheet.version):
                if sheet.state == 'submitted':
                    message = 'Submitted for independent review.'
                elif edit:
                    message = 'Draft saved.'
                    errors = sheet._errors(roster)
        else:
            periods = periods.filtered(lambda p: p.line_id not in sheets.line_id)
        response = request.render('gt_college_university.internal_page', dict(
            sheet=sheet, sheets=sheets, periods=periods, kinds=KINDS, rows=rows, review=review,
            edit=edit, message=message, errors=errors, csrf=request.csrf_token()))
        response.headers['Cache-Control'] = 'private, no-store'
        return response
