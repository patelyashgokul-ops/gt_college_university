from odoo.tools.binary import BinaryBytes
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import new_test_user

from .test_program import ProgramCase


DEMO = [
    ('CS101', 'Programming in C', 'combined', 4),
    ('MAT101', 'Mathematics', 'theory', 4),
    ('DB101', 'Database Management', 'theory', 4),
    ('ENG101', 'English', 'theory', 3),
    ('WEB101', 'Web Designing', 'combined', 3),
    ('LAB101', 'Computer Practical', 'laboratory', 2),
    ('MM101', 'Introduction to Multimedia', 'combined', 3),
]


class TestSubject(ProgramCase):
    """P11-44 runs on a populated database. P11-45 runs all prior test classes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.subjects = cls.programs.with_user(cls.head).env['gt.cu.subject']
        cls.abroad = cls.subjects.with_context(allowed_company_ids=[cls.b.id, cls.a.id])
        cls.grants.create(dict(user_id=cls.head.id, company_id=cls.b.id, department_id=cls.river.id, role='hod'))
        cls.other_head = new_test_user(cls.env, login='p11_com', groups='base.group_user',
                                       company_id=cls.a.id, company_ids=[(6, 0, cls.a.ids)])
        cls.grants.create(dict(user_id=cls.other_head.id, role='hod', department_id=cls.com.id))
        for department, user in [(cls.river, cls.head), (cls.com, cls.other_head)]:
            action = department.action_assign()
            department.env[action['res_model']].with_context(**action['context']).create(
                dict(user_id=user.id)).action_confirm()
        cls.grants.create(dict(user_id=cls.officer.id, role='faculty'))

    def make(self, foreign=False, **kw):
        vals = dict(code='MAT101', name='Mathematics', credits=4, subject_type='theory',
                    department_id=(self.river if foreign else self.cs).id)
        return (self.abroad if foreign else self.subjects).create(dict(vals, **kw))

    def demo(self):
        for code, name, kind, credits in DEMO:
            row = self.make(code=code, name=name, subject_type=kind, credits=credits,
                            requirement='elective' if code in ('WEB101', 'MM101') else 'compulsory')
            row.action_activate()
        return self.subjects.search([('state', '=', 'active')])

    def test_p11_01(self):
        self.assertEqual(self.make().display_name, '[MAT101] Mathematics')

    def test_p11_02(self):
        self.assertEqual(self.make().company_id, self.a)

    def test_p11_03(self):
        with self.assertRaisesRegex(ValidationError, 'subject name'):
            self.make(name=' ')

    def test_p11_04(self):
        with self.assertRaisesRegex(ValidationError, 'subject code'):
            self.make(code=False)

    def test_p11_05(self):
        row = self.make()
        with self.assertRaisesRegex(ValidationError, 'already exists'):
            self.subjects.with_user(self.other_head).with_context(allowed_company_ids=self.a.ids).create(dict(
                code='MAT101', name='Another', department_id=self.com.id))
        self.assertEqual((row.department_id, row.credits), (self.cs, 4))

    def test_p11_06(self):
        self.make()
        with self.assertRaises(ValidationError):
            self.make(code='mat101')

    def test_p11_07(self):
        self.assertEqual(self.make(code=' mat101 ').code, 'MAT101')

    def test_p11_08(self):
        self.assertNotEqual(self.make().id, self.make(True).id)

    def test_p11_09(self):
        self.make().action_archive()
        with self.assertRaises(ValidationError):
            self.make()

    def test_p11_10(self):
        row = self.make(subject_type=False, credits=0)
        self.assertEqual(row.state, 'draft')
        with self.assertRaises(ValidationError):
            row.action_activate()
        with self.assertRaises(AccessError):
            row.write(dict(state='active'))

    def test_p11_11(self):
        self.assertEqual(self.make().subject_type, 'theory')

    def test_p11_12(self):
        self.assertEqual(self.make(subject_type='practical').subject_type, 'practical')

    def test_p11_13(self):
        self.assertEqual(self.make(subject_type='combined').subject_type, 'combined')

    def test_p11_14(self):
        self.assertEqual(self.make(subject_type='laboratory').subject_type, 'laboratory')

    def test_p11_15(self):
        row = self.make()
        self.assertEqual(row.requirement, 'compulsory')
        row.requirement = 'elective'
        self.assertEqual((row.subject_type, row.requirement, row.credits), ('theory', 'elective', 4))

    def test_p11_16(self):
        row = self.make()
        row.action_activate()
        self.assertEqual(row.revision_ids.credits, 4)

    def test_p11_17(self):
        with self.assertRaises(ValidationError):
            self.make(credits=-0.001)

    def test_p11_18(self):
        row = self.make(credits=0)
        with self.assertRaises(ValidationError):
            row.action_activate()
        row.credit_type = 'non_credit'
        row.action_activate()
        self.assertEqual(row.credits, 0)
        with self.assertRaises(ValidationError):
            row.write(dict(credits=1, change_reason='Invalid'))

    def test_p11_19(self):
        row = self.make(credits=2.75)
        row.action_activate()
        self.assertEqual(row.credits, 2.75)
        with self.assertRaises(ValidationError):
            row.write(dict(credits=2.751, change_reason='Invalid'))

    def test_p11_20(self):
        chosen = self.demo().filtered(lambda s: s.code != 'MM101')
        self.assertEqual((len(chosen), sum(chosen.mapped('credits'))), (6, 20))

    def test_p11_21(self):
        core = self.demo().filtered(lambda s: s.requirement == 'compulsory')
        self.assertEqual((len(core), sum(core.mapped('credits'))), (5, 17))

    def test_p11_22(self):
        rows = self.demo()
        options = rows.filtered(lambda s: s.requirement == 'elective')
        self.assertEqual(set(options.mapped('code')), {'WEB101', 'MM101'})
        for choice in options:
            self.assertEqual(sum(((rows - options) | choice).mapped('credits')), 20)

    def test_p11_23(self):
        row = self.make(year_id=self.year.id)
        row.action_activate()
        self.bca.action_activate()
        line = self.programs.env['gt.cu.curriculum.line'].create(dict(
            name='First', code='FIRST', subject_id=row.id, version='1', program_id=self.bca.id))
        line.action_activate()
        with self.assertRaises(ValidationError):
            row.write(dict(credits=5))
        self.assertEqual(row.credits, 4)
        future = self.programs.env['gt.cu.academic.year'].create(dict(
            name='2027-28', code='AY27', start_date='2027-07-01', end_date='2028-06-30'))
        future.action_open()
        row.write(dict(credits=5, year_id=future.id, name='Mathematics I', change_reason='New curriculum'))
        self.assertEqual(row.revision_ids.sorted('version').mapped('year_id').ids, [self.year.id, future.id])
        self.assertEqual((line.approved_name, line.approved_credits), ('Mathematics', 4))
        self.assertEqual(row.revision_ids.sorted('version').mapped('credits'), [4, 5])
        with self.assertRaises(AccessError):
            row.revision_ids.write(dict(credits=10))
        with self.assertRaises(ValidationError):
            row.action_archive()

    def test_p11_24(self):
        self.assertEqual(self.make(theory_hours=3, practical_hours=2, tutorial_hours=1).total_hours, 6)

    def test_p11_25(self):
        for key in ('theory_hours', 'practical_hours', 'tutorial_hours'):
            with self.assertRaises(ValidationError):
                self.make(**{key: -1})

    def test_p11_26(self):
        row = self.make(description='Algebra', objectives='Solve equations')
        self.assertEqual((row.description, row.objectives), ('Algebra', 'Solve equations'))
        row.write(dict(syllabus_filename='outline.txt', syllabus=BinaryBytes(b'abc', 'outline.txt'), administrative_notes='Private'))
        row.action_activate()
        with self.assertRaises(AccessError):
            row.with_user(self.principal).read(['administrative_notes', 'syllabus'])
        lines = row.env['gt.cu.history'].search(row._history_domain()).line_ids
        self.assertEqual(lines.filtered(lambda line: line.field_name == 'syllabus').updated, 'Added')

    def test_p11_27(self):
        self.assertEqual(self.make().action_department()['res_id'], self.cs.id)

    def test_p11_28(self):
        with self.assertRaises(AccessError):
            self.make(department_id=self.com.id)

    def test_p11_29(self):
        row = self.subjects.with_user(self.reg).create(dict(
            name='Management', code='M', department_id=self.mgt.id, subject_type='project', credits=1))
        for program in (self.bba, self.mba):
            program.action_archive()
        self.mgt.action_archive()
        with self.assertRaisesRegex(ValidationError, 'department'):
            row.action_activate()

    def test_p11_30(self):
        row = self.make()
        dept = self.cs.with_user(self.head)
        ctx = dept.action_subjects()['context']
        self.assertEqual((ctx['default_department_id'], ctx['default_company_id']), (dept.id, self.a.id))
        self.assertTrue(ctx['create'])
        self.assertEqual(dept.subject_count, 1)
        row.action_archive()
        self.assertEqual(dept.subject_count, 0)

    def test_p11_31(self):
        self.make().action_activate()
        with self.assertRaisesRegex(ValidationError, 'active subjects'):
            self.cs.action_archive()

    def test_p11_32(self):
        row = self.make()
        row.action_activate()
        self.assertEqual(self.subjects.search([('my_department', '=', True), ('current_institution', '=', True)]), row)
        self.assertTrue(row.with_user(self.principal).has_access('read'))
        self.assertFalse(row.with_user(self.principal).has_access('write'))
        self.grants.create(dict(user_id=self.officer.id, role='management'))
        self.assertEqual(self.cs.with_user(self.officer).approved_subject_count, 1)
        self.assertFalse(row.with_user(self.officer).has_access('read'))
        with self.assertRaises(ValidationError):
            row.write(dict(code='NEW', change_reason='Rename'))

    def test_p11_33(self):
        row = self.make().with_user(self.other_head).with_context(allowed_company_ids=self.a.ids)
        self.assertFalse(row.has_access('read'))
        with self.assertRaises(AccessError):
            row.write(dict(credits=7))

    def test_p11_34(self):
        row = self.make().with_user(self.officer)
        self.assertNotIn(self.env.ref('gt_college_university.go_subject').id,
                         row.env['ir.ui.menu']._visible_menu_ids())
        self.assertFalse(row.has_access('read'))
        with self.assertRaises(AccessError):
            row.write(dict(credits=7))

    def test_p11_35(self):
        self.assertFalse(self.subjects.with_user(self.portal).has_access('read'))

    def test_p11_36(self):
        self.assertFalse(self.env['gt.cu.subject'].with_user(self.env.ref('base.public_user')).has_access('read'))

    def test_p11_37(self):
        self.assertEqual((self.make().credits, self.make(True, credits=5).credits), (4, 5))

    def test_p11_38(self):
        a, b = self.make(), self.make(True)
        self.assertEqual(self.subjects.search([]), a)
        self.assertEqual(self.abroad.search([]), b)
        with self.assertRaises(AccessError):
            b.with_env(a.env).write(dict(credits=1))

    def test_p11_39(self):
        with self.assertRaises(ValidationError):
            self.make(department_id=self.river.id)

    def test_p11_40(self):
        a, b = self.make(), self.make(True)
        b.credits = 5
        self.assertEqual(a.credits, 4)
        self.assertEqual(a.history_count, 1)

    def test_p11_41(self):
        row = self.make()
        row.action_activate()
        row.write(dict(credits=5, change_reason='Curriculum approval'))
        row.write(dict(credits=5))
        events = row.env['gt.cu.history'].search(row.action_history()['domain'])
        self.assertEqual(len(events), 3)
        revised = events.filtered(lambda e: e.action == 'subject_revised')
        line = revised.line_ids.filtered(lambda l: l.field_name == 'credits')
        self.assertEqual((float(line.previous), float(line.updated)), (4, 5))
        self.assertEqual((revised.actor_id, revised.reason), (self.head, 'Curriculum approval'))
        self.assertFalse(revised.with_user(self.other_head).with_context(allowed_company_ids=self.a.ids).has_access('read'))

    def test_p11_42(self):
        row = self.make()
        row.action_activate()
        row.action_archive()
        self.assertFalse(self.subjects.search([]))
        self.assertEqual(self.subjects.search([('active', '=', False)]), row)
        self.assertEqual(row.revision_ids.credits, 4)
        with self.assertRaises(AccessError):
            row.unlink()

    def test_p11_43(self):
        row = self.make()
        row.action_activate()
        row.action_archive()
        row.action_unarchive()
        self.assertEqual(self.subjects.search([]), row)
        self.assertEqual((row.version, row.state), (1, 'active'))

