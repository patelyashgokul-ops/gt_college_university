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

    def test_unique_and_import(self):
        from psycopg2 import IntegrityError
        from odoo.tools import mute_logger
        with self.assertRaises(IntegrityError), mute_logger('odoo.sql_db'), self.env.cr.savepoint():
            self.master('department', 'CS')
        app = self.apply_student()
        result = app.load(['.id', 'state'], [[str(app.id), 'admitted']])
        self.assertFalse(result['ids'])
        self.assertEqual(app.state, 'verified')
        self.faculty.sudo().write({'group_ids': [Command.link(self.env.ref('base.group_allow_export').id)]})
        with self.assertRaises(AccessError):
            app.with_user(self.faculty).export_data(['score'])
        with self.assertRaises(AccessError):
            app.with_user(self.env.ref('base.public_user')).search_count([])
        with self.assertRaises(AccessError):
            app.with_user(self.faculty).read(['display_name'])
        with self.assertRaises(AccessError):
            app.with_user(self.faculty)._read_group([], ['state'], ['__count'])
        with self.assertRaises(AccessError):
            app.unlink()

    def test_assignment(self):
        self.register()
        att = self.sitting(self.offer)
        stranger = new_test_user(self.env, login='unassigned', groups='gt_college_university.group_faculty')
        for rec in (self.offer, att, att.exam_id):
            self.assertFalse(rec.with_user(stranger).search([('id', '=', rec.id)]))
            with self.assertRaises(AccessError):
                rec.with_user(stranger).read(['display_name'])
        self.faculty.sudo().write({'group_ids': [Command.link(self.env.ref('gt_college_university.group_examiner').id)]})
        rev = self.submit(att, 45)
        with self.assertRaises(ValidationError):
            rev.with_user(self.faculty).action_publish()
        with self.assertRaises(AccessError):
            rev.write({'total': 88})
        with self.assertRaises(AccessError):
            rev.copy()
        with self.assertRaises(ValidationError):
            att.write({'written': '60'})
        rev.action_publish()

    def test_selection_policy(self):
        extra = []
        for code in ['WEB', 'NET']:
            sub = self.master('subject',code,credits=20)
            line = self.master('curriculum.line',code,subject_id=sub.id,program_id=self.program.id,
                               version='V1',elective_group='Tech',allowed_count=1)
            extra.append(self.master('offering',code,line_id=line.id,term_id=self.term.id,
                                     faculty_id=self.faculty.id,capacity=2))
        student = self.enroll()
        w = self.env['gt.cu.selection.wizard'].with_user(self.registrar).create(dict(
            enrollment_id=student.id,term_id=self.term.id,offering_ids=[Command.set(self.offer.ids)]))
        for selection in [self.offer,extra[0],self.offer|extra[0]|extra[1]]:
            w.offering_ids = [Command.set(selection.ids)]
            with self.assertRaises(ValidationError):
                w.action_confirm()
            self.assertFalse(student.registration_ids)
        w.offering_ids = [Command.set([self.offer.id,extra[0].id])]
        w.action_confirm()
        self.assertEqual(sum(student.registration_ids.mapped('credits')),24)
        with self.assertRaises(ValidationError):
            w.action_confirm()

    def test_over_credit_limit(self):
        subject = self.master('subject','ART',credits=21)
        line = self.master('curriculum.line','ART1',program_id=self.program.id,version='V1',subject_id=subject.id)
        art = self.master('offering','ART-T1',line_id=line.id,term_id=self.term.id,faculty_id=self.faculty.id,capacity=1)
        with self.assertRaises(ValidationError):
            self.register(self.offer | art)
        self.assertFalse(self.env['gt.cu.selection'].search([('partner_id', '=', self.student.id)]))

    def test_prerequisite(self):
        sub = self.master('subject','ADV',credits=4)
        line = self.master('curriculum.line','ADV',program_id=self.program.id,version='V1',subject_id=sub.id,
                           semester=2,prerequisite_id=self.subject.id)
        term = self.master('term','T2',**self.dates)
        offer = self.master('offering','ADV',line_id=line.id,term_id=term.id,faculty_id=self.faculty.id,capacity=1)
        student = self.register().enrollment_id
        w = self.env['gt.cu.selection.wizard'].with_user(self.registrar).create(dict(
            enrollment_id=student.id,term_id=term.id,semester=2,offering_ids=[Command.set(offer.ids)]))
        att = self.sitting(self.offer)
        rev = self.submit(att, 55)
        with self.assertRaises(ValidationError):
            w.action_confirm()
        rev.action_publish()
        w.action_confirm()
        att.action_correct()
        att.reason = 'Check dependence'
        corrected = self.submit(att, 0)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            corrected.action_publish()
        self.assertEqual(att.current_id,rev)
        self.assertEqual(student.earned_credits,4)

    def test_rollback(self):
        from unittest.mock import patch
        app = self.apply_student()
        self.intake.with_user(self.admissions).action_rank()
        app = app.with_user(self.registrar)
        app.action_offer()
        with patch.object(type(app), '_change', side_effect=ValidationError('Simulated interruption')):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                app.action_admit()
        self.assertEqual(app.state,'offered')
        self.assertFalse(self.env['gt.cu.enrollment'].search([('application_id','=',app.id)]))


    def test_fresh_repeat(self):
        policy = self.master('scale', 'FRESH', carry=False)
        self.term = self.master('term', 'SPR', scale_id=policy.id, **self.dates)
        self.offer = self.master('offering', 'SPR', line_id=self.line.id, term_id=self.term.id,
                                 faculty_id=self.faculty.id, capacity=1)
        reg = self.register()
        att = self.sitting(self.offer)
        self.submit(att, 10).action_publish()
        self.assertTrue(reg.backlog)
        exam = self.exam(self.offer, 1)
        wizard = self.env['gt.cu.repeat.wizard'].with_user(self.examiner).create(dict(
            registration_id=reg.id, exam_id=exam.id))
        repeat = att.browse(wizard.action_schedule()['res_id'])
        self.assertFalse(repeat.carry_id)
        repeat.written = '10'
        with self.assertRaises(ValidationError):
            repeat.action_submit()
        self.submit(repeat, 10).action_publish()
        self.assertTrue(reg.backlog)
        self.assertEqual(reg.enrollment_id.earned_credits, 0)

    def test_carry_dependency(self):
        student, repeat, original, passed = self.outcomes()
        att = original.attempt_id.with_user(self.faculty)
        att.action_correct()
        att.reason = 'Internal mark review'
        pending = self.submit(att,17,'19')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            pending.action_publish()
        self.assertEqual(student.earned_credits,20)
        self.assertEqual(att.current_id,original)
        self.assertEqual(repeat.carry_id,original)

    def test_late_and_invalid(self):
        intake = self.master('intake', 'PAST', program_id=self.program.id, cohort='2020', version='V1',
                             start_date=self.today-timedelta(days=20),end_date=self.today-timedelta(days=1),capacity=1)
        model = self.env['gt.cu.application'].with_user(self.admissions)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            model.create(dict(name='LATE',intake_id=intake.id,partner_id=self.student.id,score=88,evidence='YQ=='))
        with self.assertRaises(AccessError):
            model.create(dict(name='X',state='admitted'))
        with self.assertRaises(AccessError):
            self.dep.with_user(self.finance).action_activate()

    def test_finance_rights(self):
        reg = self.register()
        product = self.env['product.product'].create(dict(name='Exam fee'))
        wizard = self.env['gt.cu.fee.wizard'].with_user(self.finance).create(dict(
            enrollment_id=reg.enrollment_id.id, term_id=self.term.id, code='exam', amount=50,
            product_id=product.id, journal_id=self.company_data['default_journal_sale'].id))
        with self.assertRaises(AccessError):
            wizard.action_prepare_invoice()
        self.assertFalse(self.env['gt.cu.fee'].search([('enrollment_id','=',reg.enrollment_id.id)]))

    def test_archived_waitlist_contact(self):
        first = self.apply_student()
        partners = self.env['res.partner'].create([{'name': 'Withdrawn contact'}, {'name': 'Next eligible'}])
        waiting = first.create([dict(name='R'+str(i), partner_id=p.id, intake_id=self.intake.id,
                                     score=80-i, evidence='YQ==') for i, p in enumerate(partners)])
        for app in waiting:
            app.action_verify()
        self.intake.with_user(self.admissions).action_rank()
        first = first.with_user(self.registrar)
        first.action_offer()
        partners[0].active = False
        first.reason = 'Student declined'
        first.action_withdraw()
        self.assertEqual(waiting[0].state, 'waitlisted')
        self.assertEqual(waiting[1].state, 'offered')
        waiting[1].with_user(self.registrar).action_admit()
        self.intake.with_user(self.admissions).action_rank()
        self.assertEqual(waiting[1].state, 'admitted')
        self.assertEqual(self.intake.with_user(self.registrar)._available(), 0)

    def test_mixed_exam_capacity(self):
        student = self.register()
        self.submit(self.sitting(self.offer), 15).action_publish()
        newer = self.master('term', 'NEXT', **self.dates)
        offering = self.master('offering', 'ALT', term_id=newer.id, line_id=self.line.id,
                               faculty_id=self.faculty.id, capacity=1)
        other = self.master('intake', 'SPRING', program_id=self.program.id, cohort='Spring',
                            version='V1', capacity=1, **self.dates)
        partner = self.env['res.partner'].create({'name': 'Second intake'})
        app = self.env['gt.cu.application'].with_user(self.admissions).create(dict(
            name='B1', partner_id=partner.id, intake_id=other.id, score=79, evidence='YQ=='))
        app.action_verify()
        other.with_user(self.admissions).action_rank()
        app = app.with_user(self.registrar)
        app.action_offer()
        enrollment = app.action_admit()['res_id']
        self.env['gt.cu.selection.wizard'].with_user(self.registrar).create(dict(
            enrollment_id=enrollment, term_id=newer.id, offering_ids=[Command.set(offering.ids)])).action_confirm()
        exam = self.exam(offering, 0)
        self.env['gt.cu.repeat.wizard'].with_user(self.examiner).create(dict(
            registration_id=student.id, exam_id=exam.id)).action_schedule()
        with self.assertRaisesRegex(ValidationError, 'insufficient seats'):
            exam.action_schedule()
        self.assertEqual(self.env['gt.cu.attempt'].search_count([('exam_id', '=', exam.id)]), 1)

    def test_combined_billing_and_academics(self):
        from unittest.mock import patch
        reg = self.register()
        self.finance.sudo().write({'group_ids': [Command.link(self.env.ref('account.group_account_invoice').id)]})
        product = self.env['product.product'].create({'name': 'Semester tuition', 'taxes_id': [Command.clear()]})
        wizard = self.env['gt.cu.fee.wizard'].with_user(self.finance).create(dict(
            enrollment_id=reg.enrollment_id.id, term_id=self.term.id, code='T1', amount=30000,
            product_id=product.id, journal_id=self.company_data['default_journal_sale'].id))
        before = self.env['account.move'].search_count([])
        with patch.object(type(reg.enrollment_id), '_new', side_effect=ValidationError('Rollback')):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                wizard.action_prepare_invoice()
        self.assertEqual(self.env['account.move'].search_count([]), before)
        invoice = self.env['gt.cu.fee'].with_user(self.finance).browse(
            wizard.action_prepare_invoice()['res_id']).invoice_id
        invoice.action_post()
        self.assertEqual(invoice.amount_residual, 30000)
        selection = self.env['gt.cu.selection'].with_user(self.registrar).search([('registration_id', '=', reg.id)])
        selection.reason = 'Change request'
        with self.assertRaises(ValidationError):
            selection.action_withdraw()
        self.submit(self.sitting(self.offer), 50).action_publish()
        self.assertEqual(reg.enrollment_id.earned_credits, 4)
        w = self.env['gt.cu.issue.wizard'].with_user(self.registrar).create(
            {'enrollment_id': reg.enrollment_id.id})
        doc = self.env['gt.cu.transcript'].browse(w.action_issue()['res_id'])
        self.assertEqual(doc.total, 4)
        self.assertFalse(self.env['ir.attachment'].search_count([
            ('res_model', '=', doc._name), ('res_id', '=', doc.id), ('res_field', '=', 'pdf')]))
        html = self.env['ir.actions.report'].with_user(self.registrar)._render_qweb_html(
            'gt_college_university.transcript_report', doc.ids)[0]
        self.assertNotIn(b'Semester tuition', html)
        self.assertNotIn(b'30000', html)
        self.assertEqual(invoice.amount_residual, 30000)

    def test_portal_and_company_scope(self):
        portal = new_test_user(self.env, login='cu_external', groups='base.group_portal')
        for model in ('application', 'fee', 'attempt', 'transcript', 'offering', 'audit.event'):
            with self.assertRaises(AccessError):
                self.env['gt.cu.'+model].with_user(portal).search_count([])
        app = self.apply_student()
        self.multi.sudo().write({'group_ids': [Command.link(self.env.ref('gt_college_university.group_admissions').id)]})
        foreign = app.with_user(self.multi).with_context(allowed_company_ids=[self.other.id])
        self.assertFalse(foreign.search([('id', '=', app.id)]))
        self.assertFalse(foreign._read_group([('id', '=', app.id)], ['state'], ['__count']))
        with self.assertRaises(AccessError):
            foreign.read(['display_name', 'evidence'])
        self.assertEqual(foreign.with_context(allowed_company_ids=[self.company.id]).read(['name'])[0]['name'], 'A1')

    def test_listing(self):
        from urllib.parse import parse_qs, urlparse
        from lxml import html
        module = self.env['ir.module.module'].search([('name', '=', 'gt_college_university')])
        doc = html.fromstring(module.description_html)
        mail = urlparse(doc.xpath('//a[normalize-space(.)="Schedule Demo"]/@href')[0])
        self.assertEqual(mail.path, 'patelyash.gokul@gmail.com')
        for key in ('subject', 'body'):
            message = parse_qs(mail.query)[key][0]
            self.assertIn('Schedule Demo', message)
            self.assertIn('College & University Management System', message)
        images = doc.xpath('//img/@src')
        self.assertEqual(len(images), 5)
        self.assertTrue(all(src.startswith('/gt_college_university/static/description/') for src in images))

    def test_failed_publication_is_atomic(self):
        from unittest.mock import patch
        reg = self.register()
        rev = self.submit(self.sitting(self.offer), 50)
        original = type(reg)._rebuild

        def interrupted(record):
            original(record)
            raise ValidationError('Interrupted after updating the award')

        with patch.object(type(reg), '_rebuild', interrupted):
            with self.assertRaisesRegex(ValidationError, 'Interrupted'), self.env.cr.savepoint():
                rev.action_publish()
        self.assertFalse(reg.award_ids)
        self.assertFalse(rev.published_at)
        self.assertFalse(rev.attempt_id.current_id)
        self.assertEqual(rev.attempt_id.pending_id, rev)
        self.assertEqual(rev.state, 'submitted')
        rev.action_publish()
        self.assertEqual(reg.enrollment_id.earned_credits, 4)

    def test_ledger_and_report_privacy(self):
        student, repeat, first, passed = self.outcomes()
        revisions = first | passed
        with self.assertRaises(AccessError):
            revisions.write({'total': 99, 'author_id': self.examiner.id})
        with self.assertRaises(AccessError):
            revisions.unlink()
        with self.assertRaises(ValidationError):
            revisions.write({'return_reason': 'Retrospective edit'})
        self.assertEqual(revisions.mapped('total'), [35, 68])
        wizard = self.env['gt.cu.issue.wizard'].with_user(self.registrar).create(
            {'enrollment_id': student.id})
        doc = self.env['gt.cu.transcript'].with_user(self.registrar).browse(wizard.action_issue()['res_id'])
        self.assertFalse(self.env['ir.attachment'].search_count([
            ('res_model', '=', doc._name), ('res_id', '=', doc.id)]))
        with self.assertRaises(ValidationError):
            wizard.action_issue()
        with self.assertRaises(AccessError):
            doc.write({'total': 24})
        self.multi.sudo().write({'group_ids': [Command.link(self.env.ref('gt_college_university.group_registrar').id),
                                              Command.link(self.env.ref('base.group_allow_export').id)]})
        for record in (doc, doc.line_ids, student, student.registration_ids, student.registration_ids.award_ids, revisions):
            outside = record.with_user(self.multi).with_context(allowed_company_ids=[self.other.id])
            domain = [('id', 'in', record.ids)]
            self.assertFalse(outside.search_count(domain))
            self.assertFalse(outside._read_group(domain, ['company_id'], ['__count']))
            with self.assertRaises(AccessError):
                outside.read(['display_name'])
            with self.assertRaises(AccessError):
                outside.export_data(['display_name'])
        with self.assertRaises(AccessError):
            doc.with_user(self.multi).with_context(allowed_company_ids=[self.other.id]).action_reprint()

    def test_imported_selection_and_revision_rejected(self):
        reg = self.register()
        selection = self.env['gt.cu.selection'].with_user(self.registrar).search([('registration_id', '=', reg.id)])
        rev = self.submit(self.sitting(self.offer), 50)
        for record, field, value in [(selection, 'state', 'withdrawn'), (rev, 'state', 'published'),
                                      (rev, 'grade', 'A'), (rev.attempt_id.with_user(self.faculty), 'internal', '30')]:
            result = record.load(['.id', field], [[str(record.id), value]])
            self.assertFalse(result['ids'])
        self.assertEqual(selection.state, 'confirmed')
        self.assertEqual(rev.state, 'submitted')
        self.assertEqual(rev.grade, 'B')
        self.assertEqual(rev.attempt_id.internal, '18')
        self.assertEqual(reg.enrollment_id.earned_credits, 0)

    def test_absent_repeat_requires_fresh_marks(self):
        reg = self.register()
        att = self.sitting(self.offer)
        att.absent = True
        att.action_submit()
        att.pending_id.with_user(self.examiner).action_publish()
        self.assertTrue(reg.backlog)
        subsequent = self.exam(self.offer, 0)
        wizard = self.env['gt.cu.repeat.wizard'].with_user(self.examiner).create(
            {'registration_id': reg.id, 'exam_id': subsequent.id})
        repeat = att.browse(wizard.action_schedule()['res_id'])
        self.assertFalse(repeat.carry_id)
        repeat.written = '45'
        with self.assertRaises(ValidationError):
            repeat.action_submit()
        self.submit(repeat, 45, '20').action_publish()
        self.assertFalse(reg.backlog)
        self.assertEqual(reg.enrollment_id.earned_credits, 4)
