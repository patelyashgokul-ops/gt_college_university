from datetime import timedelta
from odoo import fields, Command
from odoo.tests import tagged
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests.common import new_test_user
from odoo.exceptions import AccessError, UserError, ValidationError


@tagged('cu183')
class TestCollege(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(su=True)
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Lake University'})
        for role in ['manager', 'registrar', 'admissions', 'faculty', 'examiner', 'finance']:
            user = new_test_user(cls.env, login='cu_'+role, groups='gt_college_university.group_'+role)
            setattr(cls, role, user)
        cls.multi = new_test_user(cls.env, login='cu_multi', groups='gt_college_university.group_manager',
                                  company_ids=[Command.set([cls.company.id, cls.other.id])])
        cls.today = fields.Date.today()
        cls.dates = dict(start_date=cls.today-timedelta(days=10), end_date=cls.today+timedelta(days=30))
        cls.student = cls.env['res.partner'].create({'name': 'Amélie Patel'})
        cls.dep = cls.master('department', 'CS')
        cls.program = cls.master('program', 'BSC', department_id=cls.dep.id)
        cls.term = cls.master('term', 'T1', **cls.dates)
        cls.subject = cls.master('subject', 'DB', credits=4)
        cls.line = cls.master('curriculum.line', 'DB1', program_id=cls.program.id,
                              version='V1', subject_id=cls.subject.id)
        cls.offer = cls.master('offering', 'DB-T1', line_id=cls.line.id, term_id=cls.term.id,
                               faculty_id=cls.faculty.id, capacity=1)

    @classmethod
    def master(cls, model, code, **vals):
        r = cls.env['gt.cu.'+model].with_user(cls.manager).create(dict(name=code, code=code, **vals))
        r.action_activate()
        return r

    def test_configuration(self):
        with self.assertRaises(AccessError):
            self.dep.with_user(self.registrar).write({'code': 'X'})
        with self.assertRaises(ValidationError):
            self.dep.write({'name': 'Change'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.master('term', 'BAD', start_date=self.dates['end_date'], end_date=self.today)
        foreign = self.env['gt.cu.department'].with_user(self.multi).with_company(self.other).create(
            dict(name='Test', code='CS'))
        with self.assertRaises(AccessError):
            foreign.with_user(self.registrar).with_context(allowed_company_ids=[self.company.id]).read(['name'])
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.master('program', 'BAD', department_id=foreign.id)


    def apply_student(self):
        self.intake = self.master('intake', 'AUT', program_id=self.program.id, version='V1',
                                  cohort='2026', capacity=1, **self.dates)
        app = self.env['gt.cu.application'].with_user(self.admissions).create(dict(
            name='A1', intake_id=self.intake.id, partner_id=self.student.id, score=88, evidence='YQ=='))
        app.action_verify()
        return app

    def enroll(self):
        app = self.apply_student()
        self.intake.with_user(self.admissions).action_rank()
        app = app.with_user(self.registrar)
        app.action_offer()
        result = app.action_admit()
        self.assertEqual(result, app.action_admit())
        return self.env['gt.cu.enrollment'].with_user(self.registrar).browse(result['res_id'])

    def test_waitlist(self):
        app = self.apply_student()
        with self.assertRaises(AccessError):
            app.write({'state': 'admitted'})
        other = self.env['res.partner'].create({'name': 'Sana'})
        second = app.create(dict(name='A2', intake_id=self.intake.id, partner_id=other.id, score=88, evidence='YQ=='))
        second.action_verify()
        self.intake.with_user(self.admissions).action_rank()
        app = app.with_user(self.registrar)
        app.action_offer()
        self.assertEqual(second.rank, 2)
        app.reason = 'Declined'
        app.action_withdraw()
        self.assertEqual(second.state, 'offered')
        with self.assertRaises(AccessError):
            app.with_user(self.faculty).read(['evidence'])

    def register(self, offers=None):
        student = self.enroll()
        w = self.env['gt.cu.selection.wizard'].with_user(self.registrar).create(dict(
            enrollment_id=student.id, term_id=self.term.id, offering_ids=[Command.set((offers or self.offer).ids)]))
        w.action_confirm()
        return student.registration_ids

    def test_roster(self):
        reg = self.register()
        self.assertEqual(reg.credits, 4)
        roster = self.env['gt.cu.selection'].with_user(self.faculty).search([])
        self.assertEqual(roster.partner_id, self.student)
        with self.assertRaises(AccessError):
            roster.action_withdraw()
        sel = roster.with_user(self.registrar)
        sel.reason = 'Timing conflict'
        sel.action_withdraw()
        self.assertEqual(reg.state, 'withdrawn')

    def test_fee(self):
        reg = self.register()
        self.finance.sudo().write({'group_ids': [Command.link(self.env.ref('account.group_account_invoice').id)]})
        journal = self.company_data['default_journal_sale']
        product = self.env['product.product'].sudo().create(dict(name='Tuition', taxes_id=[Command.clear()]))
        wizard = self.env['gt.cu.fee.wizard'].with_user(self.finance).create(dict(
            enrollment_id=reg.enrollment_id.id, term_id=self.term.id, code='tuition', amount=30000,
            product_id=product.id, journal_id=journal.id))
        result = wizard.action_prepare_invoice()
        self.assertEqual(wizard.action_prepare_invoice(), result)
        fee = self.env['gt.cu.fee'].with_user(self.finance).browse(result['res_id'])
        with self.assertRaises(AccessError):
            fee.with_user(self.faculty).read(['residual'])
        move = fee.invoice_id
        self.assertEqual(move.state, 'draft')
        move.action_post()
        self.assertEqual(fee.residual, 30000)
        due = move.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
        def settle(amount):
            payment = self.env['account.move'].sudo().create(dict(
                journal_id=self.company_data['default_journal_misc'].id, date=self.today,
                line_ids=[Command.create(dict(account_id=due.account_id.id, partner_id=self.student.id, credit=amount)),
                          Command.create(dict(account_id=self.company_data['default_account_revenue'].id, debit=amount))]))
            payment.action_post()
            (due.sudo() | payment.line_ids.filtered('credit')).reconcile()
        settle(20000)
        self.assertEqual(fee.residual, 10000)
        due.sudo().remove_move_reconcile()
        self.assertEqual(fee.residual, 30000)
        settle(30000)
        self.assertEqual(fee.residual, 0)
        reversal = move.sudo()._reverse_moves()
        reversal.action_post()
        self.assertIn(reversal, fee.reversal_ids)
        self.assertEqual(fee.unapplied_credit, 30000)

    def exam(self, offer, days=2):
        return self.env['gt.cu.exam'].with_user(self.examiner).create(dict(
            name='Final', offering_id=offer.id, date=self.today-timedelta(days=days), reviewer_id=self.examiner.id))

    def sitting(self, offer):
        exam = self.exam(offer)
        exam.action_schedule()
        return self.env['gt.cu.attempt'].with_user(self.faculty).search([('exam_id', '=', exam.id)])

    def submit(self, attempt, written, internal='18'):
        vals = dict(written=str(written))
        if not attempt.carry_id:
            vals['internal'] = internal
        attempt.write(vals)
        attempt.action_submit()
        return attempt.pending_id.with_user(self.examiner)

    def test_grades(self):
        self.register()
        attempt = self.sitting(self.offer)
        with self.assertRaises(ValidationError):
            attempt.action_submit()
        for total, grade in [(0,'F'), (39,'F'), (40,'D'), (59,'C'), (60,'B'), (69,'B'), (70,'A')]:
            rev = self.submit(attempt, total, '0')
            self.assertEqual(rev.grade, grade)
            rev.return_reason = 'Recheck'
            rev.action_return()
            with self.assertRaises(ValidationError):
                rev.action_publish()
        attempt.write(dict(internal=False, written=False, absent=True))
        attempt.action_submit()
        rev = attempt.pending_id.with_user(self.examiner)
        rev.action_publish()
        self.assertEqual(rev.grade, 'Absent')
        with self.assertRaises(AccessError):
            rev.write({'grade':'A'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.master('scale', 'BAD', bands='F:0-40,A:40-100')


    def outcomes(self):
        subject = self.master('subject','LAB',credits=16)
        line = self.master('curriculum.line','LAB1',program_id=self.program.id,version='V1',subject_id=subject.id)
        lab = self.master('offering','LAB-T1',line_id=line.id,term_id=self.term.id,faculty_id=self.faculty.id,capacity=1)
        regs = self.register(self.offer | lab)
        self.submit(self.sitting(lab), 60).action_publish()
        db = self.sitting(self.offer)
        original = self.submit(db,17)
        original.action_publish()
        student = regs.enrollment_id
        self.assertEqual((student.earned_credits, student.backlogs, original.grade),(16,1,'F'))
        exam = self.exam(self.offer,0)
        w = self.env['gt.cu.repeat.wizard'].with_user(self.examiner).create(dict(
            registration_id=original.attempt_id.registration_id.id, exam_id=exam.id))
        repeat = db.browse(w.action_schedule()['res_id'])
        with self.assertRaises(ValidationError):
            w.action_schedule()
        passed = self.submit(repeat,50)
        self.assertEqual((student.earned_credits, passed.total, passed.grade),(16,68,'B'))
        passed.action_publish()
        passed.action_publish()
        self.assertEqual((student.earned_credits, student.backlogs),(20,0))
        with self.assertRaises(ValidationError):
            w.action_schedule()
        return student, repeat, original, passed

    def test_correction(self):
        student, repeat, original, passed = self.outcomes()
        repeat.action_correct()
        repeat.reason = 'Written score transposed'
        corrected = self.submit(repeat, 15)
        self.assertEqual(student.earned_credits,20)
        corrected.action_publish()
        self.assertEqual((student.earned_credits,student.backlogs),(16,1))
        self.assertEqual((original.total,passed.total,corrected.supersedes_id),(35,68,passed))

    def test_transcript(self):
        student, repeat, original, passed = self.outcomes()
        w = self.env['gt.cu.issue.wizard'].with_user(self.registrar).create(dict(enrollment_id=student.id))
        doc = self.env['gt.cu.transcript'].with_user(self.registrar).browse(w.action_issue()['res_id'])
        self.assertEqual(doc.total, 20)
        self.assertEqual([(l.grade,l.credits) for l in doc.line_ids if l.revision_id in (original,passed)], [('F',0),('B',4)])
        pdf = doc.pdf.content
        self.assertTrue(pdf.startswith(b'%PDF'))
        with self.assertRaises(AccessError):
            doc.with_user(self.finance).action_reprint()
        with self.assertRaises(AccessError):
            self.env['ir.actions.report'].with_user(self.faculty)._render_qweb_html(
                'gt_college_university.transcript_report', doc.ids)
        repeat.action_correct()
        repeat.reason = 'Clerical error'
        self.submit(repeat, 12).action_publish()
        w.write(dict(replaces_id=doc.id,reason='Corrected result'))
        replacement = doc.browse(w.action_issue()['res_id'])
        self.assertEqual(replacement.total,16)
        self.assertEqual(doc.pdf.content,pdf)

    def test_reminder(self):
        self.register()
        a = self.sitting(self.offer)
        a.sudo()._cron_due()
        first = a.sudo().reminder_id
        self.assertTrue(first)
        a.sudo()._cron_due()
        self.assertEqual(first,a.sudo().reminder_id)
        self.submit(a, 50)
        self.assertFalse(first.exists())
