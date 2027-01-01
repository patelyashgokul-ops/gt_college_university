from odoo import http
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request

from .studies import private_page, studies

from .fees import download


class AcademicRecords(http.Controller):
    def _records(self, student, enrollment):
        return student.env['gt.cu.academic.document']._released(student).filtered(
            lambda x: x.enrollment_id == enrollment)

    @http.route(['/my/studies/transcript', '/my/studies/documents'], type='http', auth='user',
                website=True, methods=['GET'], sitemap=False)
    def documents(self, **kw):
        student, enrollment, nav = studies()
        identity = nav['path'].endswith('/documents')
        files = [dict(id=x.id, name=x.name, period=x.period, date=x.issued_at.date(),
                      title=x.snapshot['title']) for x in self._records(student, enrollment)
                 if (x.kind in ('card', 'certificate')) == identity]
        return private_page('my_transcript', nav, files=files, identity=identity)

    @http.route('/college/record/<int:rid>', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def issued(self, rid, **kw):
        if request.env.user._is_portal():
            student, enrollment, nav = studies()
            doc = self._records(student, enrollment).filtered(lambda x: x.id == rid)
        else:
            doc = request.env['gt.cu.academic.document'].browse(rid).exists()
            if doc:
                try:
                    doc._owner_access()
                except AccessError:
                    raise request.not_found()
        if not doc:
            raise request.not_found()
        return download(doc.sudo().pdf.content, doc.name + '.pdf', 'application/pdf')

    @http.route('/college/record-preview/<int:wid>', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def preview(self, wid, **kw):
        wizard = request.env['gt.cu.record.issue.wizard'].browse(wid).exists()
        if not wizard:
            raise request.not_found()
        try:
            wizard._source()
        except (AccessError, ValidationError):
            raise request.not_found()
        if wizard.create_uid != request.env.user or not wizard.sudo().preview_pdf:
            raise request.not_found()
        return download(wizard.sudo().preview_pdf.content, 'Preview.pdf', 'application/pdf')
