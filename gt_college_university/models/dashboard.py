from odoo import api, models
from .roles import SCOPES


class Department(models.Model):
    _inherit = 'gt.cu.department'

    @api.model
    def college_overview(self):
        user = self.env.user
        items = []

        def add(key, model, title, help_text, domain=None):
            count = self.env['gt.cu.'+model].search_count(domain or [])
            items.append(dict(key=key, count=count, title=title, help=help_text))

        grants = self.env['gt.cu.assignment']._current()

        def role(name):
            return any(r.role == name and (name not in SCOPES or r[SCOPES[name]].active) for r in grants)

        if role('admissions'):
            add('verify', 'application', 'Awaiting verification', 'Check application evidence and scores.',
                [('state', '=', 'submitted')])
            add('merit_run', 'merit.run', 'Merit runs', 'Review saved ranking inputs and tie order.')
        if role('registrar'):
            add('wait', 'application', 'Waitlist', 'Approve the next eligible offer.', [('state', '=', 'waitlisted')])
            add('enrollment', 'enrollment', 'Enrollments', 'Check semester history and earned credits.')
            add('transcript', 'transcript', 'Issued transcripts', 'Find and reprint an original issue.')
        if role('faculty'):
            help_text = ('Complete marks for your assigned sittings.' if self.env['gt.cu.offering'].search_count([], limit=1)
                         else self.env._("No subjects assigned."))
            add('marks', 'attempt', 'Unsubmitted marks', help_text,
                [('state', '=', 'draft'), ('exam_id.offering_id.faculty_id', '=', user.id)])
        if role('examiner'):
            add('reviews', 'result.revision', 'Awaiting review', 'Publish or return submissions assigned to you.',
                [('state', '=', 'submitted'), ('attempt_id.exam_id.reviewer_id', '=', user.id)])
        if role('registrar') or role('examiner'):
            add('backlogs', 'registration', 'Open backlogs', 'Review unresolved failures and absences.',
                [('backlog', '=', True)])
        if role('finance'):
            add('fee_structure', 'fee.structure', 'Fee structures', 'Review fee items and effective dates.')
            add('fee_plan', 'fee.plan', 'Installments', 'Review discounts and payment schedules.')
        if role('finance') and self.env['account.move'].has_access('read'):
            add('fee_invoice', 'fee.installment', 'Invoices', 'Review confirmed installments and linked invoices.',
                [('plan_id.state', '=', 'confirmed')])
            add('unpaid', 'fee', 'Outstanding invoices', 'Review posted charges with an open balance.',
                [('invoice_id.state', '=', 'posted'), ('invoice_id.amount_residual', '>', 0)])
            add('fee', 'fee', 'Term charges', 'Open linked invoices and credit notes.')
        if role('registrar'):
            add('department', 'department', 'Departments', 'Start here, then configure programs and subjects.')
            add('offering', 'offering', 'Offerings', 'Check faculty assignments and capacity.')
            add('intake', 'intake', 'Intakes', 'Open admissions for an activated curriculum.')
        return dict(companies=self.env.company.name, items=items)

