import csv
from io import StringIO

from odoo import http
from odoo.http import request
from odoo.http.stream import content_disposition


def download(payload, filename, mime):
    return request.make_response(payload, headers=[
        ('Content-Type', mime), ('Content-Disposition', content_disposition(filename)),
        ('Cache-Control', 'private, no-store')])


def statement(data, owner):
    output = StringIO()
    writer = csv.writer(output)

    def safe(value):
        return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value

    writer.writerow(['Student / enrollment', safe(owner), 'As of', data['cutoff'] or 'Current'])
    keys = ['billed', 'cash', 'credit', 'other', 'due', 'difference']
    writer.writerow(['Invoice', 'Posted', 'Due date', 'Currency', *keys, 'Matched entries'])
    for row in data['rows']:
        detail = ' | '.join(f"{e['start']} {e['kind']} {e['source']} {e['amount']}" for e in row['entries'])
        writer.writerow([safe(row['number']), row['date'], row['due_date'], row['currency'],
                         *(row[k] for k in keys), detail])
    for code, total in data['totals'].items():
        writer.writerow(['Total', '', '', code, *(total[k] for k in keys)])
    if not data['rows']:
        writer.writerow(['No posted invoices'])
    return download(output.getvalue().encode('utf-8-sig'), 'statement.csv', 'text/csv; charset=utf-8')


class Fees(http.Controller):
    @http.route('/college/statement/<int:wid>', type='http', auth='user', methods=['GET'])
    def staff(self, wid, **kw):
        wizard = request.env['gt.cu.statement.wizard'].browse(wid)
        return statement(wizard._data(), wizard.enrollment_id.name)

    @http.route(['/my/studies/fees', '/my/studies/fees/<string:kind>/<int:rid>'],
                type='http', auth='user', methods=['GET'], website=True, sitemap=False)
    def fees(self, kind=None, rid=None, **kw):
        company = request.env.website.company_id
        student = request.env['gt.cu.student']._portal_student(company)
        if not student:
            raise request.not_found()
        fees = student.env['gt.cu.fee'].search([
            ('company_id', '=', company.id), ('enrollment_id', 'in', student.enrollment_ids.ids),
            ('invoice_id.state', '=', 'posted'), ('invoice_id.company_id', '=', company.id),
            ('invoice_id.partner_id', '=', student.partner_id.id)], order='id')
        if kind == 'statement':
            return statement(fees._statement(), student.name)
        receipts = {}
        for fee in fees:
            for payment in fee._payments():
                if (payment.company_id == company and payment.partner_id == student.partner_id
                        and payment.reconciled_invoice_ids and not payment.reconciled_invoice_ids - fees.invoice_id):
                    receipts[payment.id] = payment
        if kind:
            if kind == 'invoice' and rid in fees.ids:
                doc = fees.browse(rid).invoice_id
                report = 'account.account_invoices_without_payment'
            elif kind == 'receipt' and rid in receipts:
                doc = receipts[rid]
                report = 'account.action_report_payment_receipt'
            else:
                raise request.not_found()
            pdf, _ = student.env['ir.actions.report']._render_qweb_pdf(report, res_ids=doc.ids)
            return download(pdf, f'{kind}-{rid}.pdf', 'application/pdf')
        data = fees._statement()
        precision = {c.name: c.decimal_places for c in fees.currency_id}
        precision.update({p.currency_id.name: p.currency_id.decimal_places for p in receipts.values()})
        data['money'] = lambda code, value: f'{value:,.{precision[code]}f}'
        data['receipts'] = [dict(id=p.id, number=p.name, date=p.date, currency=p.currency_id.name,
                                 amount=p.amount) for p in receipts.values()]
        response = request.render('gt_college_university.my_fees', data)
        response.headers['Cache-Control'] = 'private, no-store'
        return response
