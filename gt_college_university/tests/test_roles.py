from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user

from ..models.roles import PREFIX, ROLES


class TestRoles(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a, cls.b = cls.env['res.company'].create([
            {'name': 'Sunrise College of Commerce & Technology'}, {'name': 'Riverbank College'}])
        cls.both = [cls.a.id, cls.b.id]

        def user(login, group='user', single=False):
            return new_test_user(cls.env, login='p04_' + login, groups='base.group_' + group,
                                 company_id=cls.a.id, company_ids=[(6, 0, cls.both[:1] if single else cls.both)])

        cls.admin = user('administrator', 'system')
        cls.portal = user('student', 'portal', True)
        cls.public = cls.env.ref('base.public_user')
        cls.staff = user('ordinary', single=True)
        cls.dual, cls.reviewer, cls.kamal = user('teacher'), user('reviewer'), user('kamal')
        cls.expired, cls.revoked, cls.future = user('expired'), user('revoked'), user('scheduled')
        cls.grants = cls.env['gt.cu.assignment'].with_user(cls.admin).with_context(allowed_company_ids=cls.both)
        cls.today = fields.Date.today()
        cls.yesterday, cls.tomorrow = cls.today - timedelta(days=1), cls.today + timedelta(days=1)
        cls.dept, cls.other = cls.env['gt.cu.department'].create([
            dict(name='Commerce', code='COM', company_id=c.id) for c in (cls.a, cls.b)])
        cls.users = {role: user(role) for role, _ in ROLES}
        for role, actor in cls.users.items():
            cls.grant(actor, role)
        cls.teacher = cls.grant(cls.kamal, 'faculty')
        cls.head = cls.grant(cls.kamal, 'hod', cls.b, department_id=cls.other.id)
        cls.grant(cls.dual, 'faculty')
        cls.grant(cls.dual, 'hod', department_id=cls.dept.id)
        cls.grant(cls.reviewer, 'examiner')
        cls.grant(cls.reviewer, 'registrar')
        cls.grant(cls.reviewer, 'registrar', cls.b)
        # A role alone no longer appoints a department head.
        for department, actor in ((cls.dept, cls.dual), (cls.other, cls.kamal)):
            row = department.with_user(cls.reviewer).with_context(allowed_company_ids=[department.company_id.id])
            row.action_activate()
            row.env['gt.cu.hod.wizard'].create(dict(department_id=row.id, user_id=actor.id)).action_confirm()

    @classmethod
    def grant(cls, user, role, company=None, **kw):
        return cls.grants.create(dict(user_id=user.id, role=role, company_id=(company or cls.a).id, **kw))

    def policy(self, user, *companies):
        return self.grants.with_user(user).with_context(allowed_company_ids=list(companies) or self.both)

    def roles(self, user, *companies):
        return set(self.policy(user, *companies)._current().mapped('role'))

    def deny(self, user):
        policy = self.policy(user, user.company_id.id)
        for model in ('gt.cu.assignment', 'gt.cu.revoke', 'gt.cu.institution'):
            self.assertFalse(policy.env[model].has_access('read'))
        with self.assertRaises(AccessError):
            policy.create(dict(user_id=self.staff.id, role='faculty'))
        if user.share:
            with self.assertRaises(AccessError):
                policy.env['ir.ui.menu']._visible_menu_ids()
            return
        self.assertNotIn(self.env.ref('gt_college_university.menu_assignments').id,
                         policy.env['ir.ui.menu']._visible_menu_ids())

    def test_p04_01_definitions(self):
        self.assertEqual(len(ROLES), 8)
        self.assertTrue(self.admin.has_group('base.group_system'))
        for role, actor in self.users.items():
            self.assertTrue(actor.has_group(PREFIX + role))
            self.assertEqual(self.roles(actor), {role})
            self.assertFalse(actor.has_group('base.group_system'))

    def test_p04_02_assign(self):
        row = self.grant(self.staff, 'registrar')
        self.assertEqual(row.create_uid, self.admin)
        self.assertEqual(row.status, 'active')
        self.assertTrue(self.dept.with_env(self.policy(self.staff, self.a.id).env).has_access('write'))

    def test_p04_03_duplicate(self):
        with self.assertRaises(ValidationError):
            self.grant(self.kamal, 'faculty', date_from=self.tomorrow)

    def test_p04_04_dates(self):
        with self.assertRaises(ValidationError):
            self.grant(self.staff, 'faculty', date_to=self.yesterday)

    def test_p04_05_future(self):
        row = self.grant(self.future, 'registrar', date_from=self.tomorrow)
        self.assertEqual(row.status, 'scheduled')
        self.assertFalse(self.roles(self.future))
        self.assertNotIn(self.env.ref('gt_college_university.college').id,
                         self.policy(self.future).env['ir.ui.menu'].load_menus(False))

    def test_p04_06_expired(self):
        row = self.grant(self.expired, 'registrar', date_from=self.yesterday, date_to=self.yesterday)
        self.assertEqual(row.status, 'expired')
        self.assertFalse(self.roles(self.expired))
        self.assertIn(('expired', 1), self.grants._read_group([], ['status'], ['__count']))

    def test_p04_07_revoke(self):
        row = self.grant(self.revoked, 'registrar')
        opened = self.dept.with_env(self.policy(self.revoked).env)
        opened.check_access('write')
        action = row.action_revoke()
        row.env[action['res_model']].with_context(**action['context']).create({'reason': 'Transfer'}).action_confirm()
        with self.assertRaises(AccessError):
            opened.write({'name': 'Changed'})
        self.assertFalse(self.roles(self.revoked))

    def test_p04_08_history(self):
        self.teacher._revoke('Transfer')
        self.assertEqual(self.teacher.revoked_by, self.admin)
        self.assertTrue(self.teacher.revoked_on)
        self.assertEqual(self.teacher.reason, 'Transfer')
        with self.assertRaises(AccessError):
            self.teacher.unlink()
        self.assertTrue(self.grant(self.kamal, 'faculty') != self.teacher)
        with self.assertRaises(ValidationError):
            self.head._revoke('   ')

    def test_p04_09_combination(self):
        self.assertEqual(self.roles(self.dual), {'faculty', 'hod'})
        self.deny(self.dual)

    def test_p04_10_no_company_grant(self):
        self.grant(self.staff, 'finance')
        self.assertEqual(self.staff.company_ids, self.a)

    def test_p04_11_department(self):
        env = self.policy(self.dual).env
        self.assertEqual(env['gt.cu.department'].search([]), self.dept)
        self.assertFalse(self.other.with_env(env).has_access('read'))
        self.assertFalse(env['gt.cu.subject'].search([]))
        registrar = self.policy(self.users['registrar']).env
        program = registrar['gt.cu.program'].create(dict(name='Arts', code='BA', department_id=self.dept.id,
                level='undergraduate', duration=3, total_semesters=6, required_credits=120, admissions_enabled=True))
        self.assertEqual(program.department_id.state, 'active')
        program.action_activate()
        subject = registrar['gt.cu.subject'].create(dict(name='History', code='HIS', credits=4,
                                                         department_id=self.dept.id, subject_type='theory'))
        subject.action_activate()
        line = registrar['gt.cu.curriculum.line'].create(dict(
            name='History I', code='HI', version='V1', program_id=program.id, subject_id=subject.id))
        line.action_activate()
        term = registrar['gt.cu.term'].create(dict(
            name='First', code='T1', start_date=self.yesterday, end_date=self.tomorrow))
        term.action_activate()
        offer = registrar['gt.cu.offering'].create(dict(
            name='Morning', code='AM', line_id=line.id, term_id=term.id, faculty_id=self.dual.id, capacity=20))
        offer.action_activate()
        self.assertEqual(env['gt.cu.subject'].search([]), subject)
        self.assertFalse(self.policy(self.kamal).env['gt.cu.subject'].search([]))
        self.assertFalse(offer.with_env(env).has_access('write'))
        self.assertFalse(self.policy(self.users['examiner']).env['gt.cu.exam'].has_access('read'))
        self.grant(self.reviewer, 'examiner', term_id=term.id)
        self.assertTrue(self.policy(self.reviewer).env['gt.cu.exam'].has_access('create'))

    def test_p04_12_independent(self):
        self.assertEqual(self.roles(self.kamal, self.a.id), {'faculty'})
        self.assertEqual(self.roles(self.kamal, self.b.id), {'hod'})

    def test_p04_13_switch(self):
        for company, expected in [(self.a, False), (self.b, True)]:
            env = self.policy(self.kamal, company.id).env
            self.assertEqual(self.other.with_env(env).has_access('read'), expected)
            self.assertEqual(self.env.ref('gt_college_university.go_department').id in
                             env['ir.ui.menu'].load_menus(False), expected)

    def test_p04_14_unrelated(self):
        self.grant(self.kamal, 'management')
        self.assertEqual(self.roles(self.kamal, self.b.id), {'hod'})

    def test_p04_15_revoke_one(self):
        self.teacher._revoke('End')
        self.assertEqual(self.roles(self.kamal, self.b.id), {'hod'})
        self.assertFalse(self.roles(self.kamal, self.a.id))

    def test_p04_16_membership(self):
        with self.assertRaises(ValidationError):
            self.grant(self.staff, 'faculty', self.b)

    def test_p04_17_repeat_switch(self):
        for _ in range(3):
            self.test_p04_12_independent()

    def test_p04_18_combined(self):
        self.assertEqual(self.roles(self.kamal, *self.both), {'faculty'})
        self.assertEqual(self.roles(self.kamal, *reversed(self.both)), {'hod'})

    def test_p04_19_configuration(self):
        profile = self.grants.env['gt.cu.institution'].create({'code': 'SR'})
        profile.short_name = 'Sunrise'
        self.assertEqual(profile.short_name, 'Sunrise')

    def test_p04_20_staff(self):
        self.deny(self.staff)
        self.staff.write({'group_ids': [fields.Command.link(self.env.ref(PREFIX + 'registrar').id)]})
        self.assertFalse(self.dept.with_env(self.policy(self.staff, self.a.id).env).has_access('read'))

    def test_p04_21_management(self):
        self.deny(self.users['management'])

    def test_p04_22_professor(self):
        self.deny(self.dual)

    def test_p04_23_accountant(self):
        env = self.policy(self.users['finance']).env
        self.assertFalse(self.dept.with_env(env).has_access('write'))
        self.assertFalse(env.user.has_group('account.group_account_manager'))

    def test_p04_24_tampering(self):
        with self.assertRaises(AccessError):
            self.teacher.with_user(self.dual).action_revoke()
        with self.assertRaises(AccessError):
            self.teacher.write({'role': 'registrar'})
        with self.assertRaises(AccessError):
            self.teacher.with_context(default_revoked_by=self.dual.id).create({'revoked_by': self.dual.id})

    def test_p04_25_portal(self):
        self.deny(self.portal)

    def test_p04_26_public(self):
        self.deny(self.public)

    def test_p04_27_external(self):
        for actor in (self.portal, self.public):
            with self.assertRaises((AccessError, ValidationError)):
                self.grant(actor, 'faculty')
            self.assertTrue(actor.share)

    def test_p04_28_unlinked(self):
        env = self.policy(self.portal, self.a.id).env
        for name in ('transcript', 'application', 'attempt', 'enrollment', 'fee'):
            self.assertFalse(env['gt.cu.' + name].has_access('read'))

    def test_p04_29_marks(self):
        policy = self.policy(self.dual)
        with self.assertRaises(AccessError):
            policy._approve_marks(self.dual, self.dept)
        policy._approve_marks(self.kamal, self.dept)
        with self.assertRaises(AccessError):
            policy._approve_marks(self.kamal, self.other)

    def test_p04_30_correction(self):
        policy = self.policy(self.reviewer)
        with self.assertRaises(AccessError):
            policy._approve_correction(self.reviewer)
        policy._approve_correction(self.dual)
        with self.assertRaises(AccessError):
            policy._approve_correction(None)

    def test_p04_31_no_academic(self):
        for actor in (self.admin, self.users['finance'], self.users['admissions']):
            with self.assertRaises(AccessError):
                self.policy(actor)._approve_correction(self.dual)

    def test_p04_32_summary(self):
        for actor in (self.users['management'], self.users['principal']):
            env = self.policy(actor).env
            for name in ('enrollment', 'application', 'fee', 'attempt'):
                self.assertFalse(env['gt.cu.' + name].has_access('read'))
            self.assertFalse(env['gt.cu.department'].college_overview()['items'])

    def test_p04_33_profile(self):
        self.assertTrue(self.grants.env['res.company'].get_college_institution_view()['resId'])

    def test_p04_34_switch_profile(self):
        self.assertEqual(len({self.policy(self.admin, cid).env['res.company'].get_college_institution_view()['resId']
                              for cid in self.both}), 2)
