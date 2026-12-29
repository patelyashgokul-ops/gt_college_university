from datetime import date
from secrets import token_urlsafe

from odoo import http
from odoo.exceptions import ValidationError
from odoo.http import request
from odoo.tools.binary import BinaryBytes

from ..models.foundation import require
from ..models.document_review import KINDS, REASONS

TEXT = ('full_name', 'email', 'phone', 'birth_date', 'prior_exam', 'marks', 'maximum')
FILES = ('photo', 'identity_proof', 'evidence')


class CollegeAdmissions(http.Controller):

    def _render(self, **values):
        response = request.render('gt_college_university.apply_page', values)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @http.route('/apply', type='http', auth='public', website=True, methods=['GET', 'POST'],
                csrf=True, sitemap=False, readonly=False)
    def apply(self, **params):
        site = request.env.website
        apps = request.env['gt.cu.application']
        user = request.env.user
        guest = user._is_public()
        if not guest and not user._is_portal():
            return self._render(mode='staff')
        key = 'cu_apply_%s' % site.id
        if guest and not request.session.get(key):
            request.session[key] = token_urlsafe(32)
        rows = apps._online_intakes(site)
        choices = [(r.id, '%s · %s · %s' % (r.program_id.display_name, r.session_id.name, r.name),
                    r._is_open()) for r in rows]
        owned = apps._owned_applications(site)
        values = {}
        selected = 0
        saved = []
        error = ''
        if request.httprequest.method == 'POST':
            form = request.httprequest.form
            uploads = request.httprequest.files
            try:
                require(not (set(form) - set(TEXT) - {'csrf_token', 'intake', 'operation'})
                        and not (set(uploads) - set(FILES)), request.env._("Unexpected application fields."))
                operation = form.get('operation')
                require(operation in ('draft', 'submit'), request.env._("Choose a submission action."))
                raw = form.get('intake', '')
                require(raw.isascii() and raw.isdigit() and len(raw) <= 10, request.env._("Select an open intake."))
                selected = int(raw)
                values = {k: form.get(k, '').strip() for k in TEXT}
                require(all(len(v) <= 160 for v in values.values()), request.env._("Use at most 160 characters per field."))
                data = dict(values)
                if data['birth_date']:
                    try:
                        data['birth_date'] = date.fromisoformat(data['birth_date'])
                    except ValueError:
                        raise ValidationError(request.env._("Enter a valid date of birth.")) from None
                else:
                    data['birth_date'] = False
                for field in FILES:
                    upload = uploads.get(field)
                    if upload and upload.filename:
                        content = upload.read(5 * 1024 * 1024 + 1)
                        require(content, request.env._("Choose a non-empty file."))
                        data[field] = BinaryBytes(content)
                row_id = apps._apply_online(site, selected, data, submit=operation == 'submit',
                                            guest_key=request.session.get(key) if guest else None)
                if guest:
                    return request.redirect('/apply/received', code=303)
                return request.redirect('/apply/%s' % row_id, code=303)
            except ValidationError as exc:
                error = str(exc)
        elif not guest:
            values = dict(phone=user.partner_id.phone or '', email=user.partner_id.email or '')
        if selected:
            draft = owned.filtered(lambda r: r.intake_id.id == selected and r.state == 'draft')[:1]
            if draft:
                saved = [f for f in FILES if draft[f]]
        return self._form(guest, choices, owned, values, selected, saved, error)

    def _form(self, guest, choices, owned, values, selected, saved, error):
        return self._render(mode='form', guest=guest, choices=choices, selected=selected, data=values,
                            account_name='' if guest else request.env.user.partner_id.name,
                            has_open=any(c[2] for c in choices), saved=saved, error=error,
                            previous=[(r.id, r.name, r.state) for r in owned])

    @http.route('/apply/received', type='http', auth='public', website=True, methods=['GET'], sitemap=False)
    def received(self, **kwargs):
        return self._render(mode='received')

    @http.route('/apply/<int:application_id>', type='http', auth='public', website=True,
                methods=['GET'], sitemap=False)
    def copy(self, application_id, **kwargs):
        apps = request.env['gt.cu.application']
        site = request.env.website
        owned = apps._owned_applications(site)
        row = owned.filtered(lambda a: a.id == application_id)
        if not row:
            return request.not_found()
        if row.state == 'draft':
            available = apps._online_intakes(site).filtered(lambda i: i == row.intake_id)
            choices = [(r.id, '%s · %s · %s' % (r.program_id.display_name, r.session_id.name, r.name),
                        r._is_open()) for r in available]
            values = {k: str(row[k] or '') for k in TEXT if k != 'full_name'}
            return self._form(False, choices, owned, values, row.intake_id.id, [f for f in FILES if row[f]], '')
        if not row.submitted_at:
            return request.not_found()
        return self._receipt(row)

    def _receipt(self, row, error=''):
        corrections = [(d.id, dict(KINDS)[d.kind], dict(REASONS)[d.correction])
                       for d in row.document_ids if d.current and d.status == 'returned'] if row.state == 'returned' else []
        return self._render(mode='receipt', reference=row.name, applicant=row.applicant_name,
                            outcome=row.public_outcome, processing=row.processing_status,
                            corrections=corrections, application_id=row.id, error=error,
                            program=row.program_name, session_name=row.session_name, marks=row.marks,
                            maximum=row.maximum, score='%.2f' % row.score, submitted=row.submitted_at)

    @http.route('/apply/<int:application_id>/replace/<int:document_id>', type='http', auth='public',
                website=True, methods=['POST'], csrf=True, sitemap=False, readonly=False)
    def replace(self, application_id, document_id, **kwargs):
        owned = request.env['gt.cu.application']._owned_applications(request.env.website)
        row = owned.filtered(lambda a: a.id == application_id and a.state == 'returned')
        if not row:
            return request.not_found()
        document = row.document_ids.filtered(
            lambda d: d.id == document_id and d.current and d.status == 'returned')
        if not document:
            return request.not_found()
        try:
            upload = request.httprequest.files.get('replacement')
            require(upload and upload.filename, request.env._("Select a replacement file."))
            value = upload.read(5 * 1024 * 1024 + 1)
            require(value, request.env._("Choose a non-empty file."))
            document._replace(BinaryBytes(value))
        except ValidationError as exc:
            return self._receipt(row, str(exc))
        return request.redirect('/apply/%s' % application_id, code=303)
