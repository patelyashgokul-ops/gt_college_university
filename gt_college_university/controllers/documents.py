from odoo import http
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request

from .fees import download


class AcademicRecords(http.Controller):
    def _records(self):
        student = request.env['gt.cu.student']._portal_student(request.env.website.company_id)
        if not student:
            raise request.not_found()
        return student.env['gt.cu.academic.document']._released(student)

    @http.route('/my/studies/transcript', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def documents(self, **kw):
        files = [dict(id=x.id, name=x.name, period=x.period, date=x.issued_at.date(),
                      title=x.snapshot['title']) for x in self._records()]
        response = request.render('gt_college_university.my_transcript', dict(files=files))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @http.route('/college/record/<int:rid>', type='http', auth='user', website=True, methods=['GET'], sitemap=False)
    def issued(self, rid, **kw):
        if request.env.user._is_portal():
            doc = self._records().filtered(lambda x: x.id == rid)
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
