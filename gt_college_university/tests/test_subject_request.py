from odoo.exceptions import AccessError, ValidationError

from .test_allocation import AllocationCase


class TestSubjectRequest(AllocationCase):
    def setUp(self):
        super().setUp()
        self.first.write(dict(change_reason='Controlled registration window', opens_at='2020-01-01 00:00:00', closes_at='2099-01-01 00:00:00'))
        self.intake = self.first._new('intake', name='Registration', code='REG', capacity=10, version='1',
                                      cohort='2026', program_id=self.bca.id, start_date='2026-01-01',
                                      end_date='2026-06-30')
        self.term = self.student('001')

    def student(self, number):
        partner = self.env['res.partner'].create(dict(name='Student ' + number))
        app = self.intake._new('application', name=number, intake_id=self.intake.id,
                               partner_id=partner.id, score=90)
        enrollment = app._new('enrollment', name=number, partner_id=partner.id, application_id=app.id,
                              batch_id=self.batch.id, program_id=self.bca.id, student_status='active')
        return app._new('student.term', name='Semester 1', enrollment_id=enrollment.id, semester_id=self.first.id)

    def configure(self):
        self.a1.action_confirm()
        self.first.env['gt.cu.policy'].create(dict(semester_id=self.first.id, minimum=18, maximum=24)).action_validate()

    def choices(self):
        self.curriculum()
        self.configure()
        return [self.a1._mandatory().ids + [line.id] for line in self.a1.group_ids.line_ids]

    def test_t07_t08_t81_t42(self):
        term = self.term
        web, media = self.choices()
        term._choose('draft', web, 0)
        self.assertEqual(term._choose('validate', web, 1)['total'], 20)
        req = term._choose('submit', web, 1).with_user(self.head)
        self.assertEqual(term._choose('submit', web, 1), req)
        self.assertEqual((term.selected, term.registered, term.earned), (20, 0, 0))
        with self.assertRaises(AccessError):
            req.with_user(self.reg).action_approve()
        with self.assertRaises(ValidationError):
            req._review(' ')
        req._review('Check elective')
        self.assertEqual(term._latest().reason, 'Check elective')
        second = term._choose('submit', web, 1).with_user(self.head)
        second.action_approve()
        second.action_approve()
        term.with_user(self.reg).action_recalculate()
        original = term._current()
        self.assertEqual((len(original), term.registered, term.earned), (6, 20, 0))
        term._choose('change', [], 2)
        term._choose('submit', media, 3).with_user(self.head)._review('Please confirm')
        self.assertEqual(term._current(), original)
        final = term._choose('submit', media, 3).with_user(self.head)
        final.action_approve()
        self.assertEqual((len(original & term._current()), len(term._current()), term.registered), (5, 6, 20))
        self.assertEqual(len(second.snapshot['registrations']), 6)
        with self.assertRaises(AccessError):
            original.unlink()

    def test_t41_t37_registrar(self):
        term = self.term.with_user(self.reg)
        with self.assertRaisesRegex(ValidationError, 'No available'):
            term.action_select()
        web, media = self.choices()
        for ids, msg in [(web[:-1], 'exactly'), (web + media[-1:], 'exactly'),
                         (web + web[-1:], 'only once'), (web[1:], 'compulsory'), (web + [-1], 'semester')]:
            with self.assertRaisesRegex(ValidationError, msg):
                self.term._choose('submit', ids, 0)
        action = term.action_select()
        wizard = term.env[action['res_model']].with_context(**action['context']).create({'line_ids': [(6, 0, web)]})
        wizard.action_validate()
        self.term.enrollment_id._put(student_status='hold')
        with self.assertRaisesRegex(ValidationError, 'Active'):
            wizard.action_submit()
        self.term.enrollment_id._put(student_status='active')
        self.first.write(dict(change_reason='Controlled registration window', closes_at='2020-02-01 00:00:00'))
        with self.assertRaisesRegex(ValidationError, 'closed'):
            wizard.action_submit()
        self.first.write(dict(change_reason='Controlled registration window', closes_at='2099-01-01 00:00:00'))
        wizard.action_submit()
        self.assertEqual(term.stage, 'submitted')

    def test_t40_inclusive(self):
        for code in ('CS101', 'MAT101', 'DB101', 'LAB101'):
            self.add(code)
        base = self.a1.line_ids.ids
        choices = {}
        for group in ('A', 'B'):
            g = self.group(code=group)
            for value in (1, 3, 5, 7):
                code = group + str(value)
                subject = self.lines.env['gt.cu.subject'].create(dict(
                    name=code, code=code, credits=value, department_id=self.cs.id, subject_type='theory'))
                subject.action_activate()
                choices[code] = self.add(subject_id=subject.id, requirement='elective', group_id=g.id).id
        self.configure()
        for n, a, b in [(16, 1, 1), (18, 1, 3), (24, 5, 5), (26, 5, 7)]:
            term = self.student(str(n))
            ids = base + [choices[f'A{a}'], choices[f'B{b}']]
            if n in (16, 26):
                with self.assertRaisesRegex(ValidationError, 'Add 2' if n == 16 else 'Remove 2'):
                    term._choose('submit', ids, 0)
                self.assertFalse(term.request_ids)
            else:
                self.assertEqual(term._choose('submit', ids, 0).selected, n)

    def test_t117_protect_history(self):
        web, media = self.choices()
        term = self.term
        term._choose('submit', web, 0).with_user(self.head).action_approve()
        original = term._current()
        elective = original.filtered(lambda r: r.allocation_line_id.group_id)
        math = original.filtered(lambda r: r.allocation_line_id.code == 'MAT101')
        sitting = term._new('term', name='Test sitting', code='T117', start_date='2026-07-01',
                            end_date='2026-12-31')
        for row in elective | math:
            code = row.allocation_line_id.code
            line = term._new('curriculum.line', name=code, code=code, program_id=self.bca.id,
                             version='1', subject_id=row.subject_id.id)
            offer = term._new('offering', name=code, code=code, term_id=sitting.id,
                              faculty_id=self.k.user_id.id, line_id=line.id, capacity=10)
            exam = term._new('exam', name=code, offering_id=offer.id, date='2026-10-01', reviewer_id=self.head.id)
            row._new('attempt', registration_id=row.id, exam_id=exam.id, number=1, internal='24', written='55')
        self.assertFalse(elective._can_withdraw())
        for row in elective | math:
            row._new('credit.award', registration_id=row.id, credits=row.credits, earned=True)
        term._choose('change', [], 1)
        with self.assertRaisesRegex(ValidationError, 'compulsory'):
            term._choose('submit', [i for i in web if i != math.allocation_line_id.id], 2)
        with self.assertRaisesRegex(ValidationError, 'marks'):
            term._choose('submit', media, 2)
        self.assertEqual((term.registered, term.earned, term._current()), (20, 7, original))

        another = self.first.env['gt.cu.batch'].create(dict(program_id=self.bca.id, year_id=self.year.id,
                                                           name='Batch B', code='NEWB'))
        another.action_activate()
        sem = self.first.env['gt.cu.semester'].create(dict(batch_id=another.id, year_id=self.year.id,
            number=1, start_date='2026-07-01', end_date='2026-12-31'))
        sem.action_open()
        other = self.alloc.create(dict(semester_id=sem.id))
        assignment = self.assign(self.n, batch=another, term=sem)
        self.add('ENG101', allocation_id=other.id, assignment_id=assignment.id)
        other.action_confirm()
        self.assertNotIn(math.subject_id, other.line_ids.subject_id)
        self.assertEqual((math.attempt_ids.internal, math.attempt_ids.written, math.credits), ('24', '55', 4))
        self.assertEqual((term.registered, term._current()), (20, original))
        with self.assertRaises(ValidationError):
            term._choose('submit', other.line_ids.ids, 2)

    def test_t80_and_department_scope(self):
        web, _ = self.choices()
        req = self.term._choose('submit', web, 0)
        self.assertFalse(self.term.env['gt.cu.student'].with_user(self.portal)._portal_student(self.a))
        with self.assertRaises(AccessError):
            req.with_user(self.portal).read(['line_ids'])
        self.grants.create(dict(user_id=self.officer.id, role='hod', department_id=self.com.id))
        action = self.com.action_assign()
        self.com.env[action['res_model']].with_context(**action['context']).create(
            dict(user_id=self.officer.id)).action_confirm()
        foreign = req.with_user(self.officer)
        self.assertFalse(foreign.search([('id', '=', req.id)]))
        with self.assertRaises(AccessError):
            foreign.action_approve()
        with self.assertRaises(AccessError):
            foreign.action_return()
        self.assertEqual(req.state, 'submitted')
        self.assertFalse(self.term.subject_ids)
