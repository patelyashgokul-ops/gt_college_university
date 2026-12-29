from datetime import date, datetime
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import new_test_user

from ..models import roles
from .test_program import ProgramCase


class FacultyCase(ProgramCase):
    """P10-49 uses populated upgrades. P10-50 runs the existing module suite."""

    @classmethod
    def setUpClass(cls):
        clock = cls.enterClassContext(patch.object(roles, 'datetime'))
        clock.now.return_value = datetime(2026, 9, 15)
        super().setUpClass()
        for program in (cls.bca, cls.mca, cls.bcom):
            program.action_activate()
        cls.by = cls.foreign.env['gt.cu.academic.year'].create(dict(
            name='2026-27', code='AY26', start_date='2026-07-01', end_date='2027-06-30'))
        cls.by.action_open()
        cls.grants.create(dict(user_id=cls.head.id, company_id=cls.b.id, department_id=cls.river.id, role='hod'))
        act = cls.river.action_assign()
        cls.river.env[act['res_model']].with_context(**act['context']).create(dict(user_id=cls.head.id)).action_confirm()
        cls.profiles = cls.bca.env['gt.cu.faculty']
        cls.teaching = cls.profiles.with_user(cls.head).env['gt.cu.teaching']
        cls.batch, cls.second, cls.other_batch, cls.rb = [
            p.env['gt.cu.batch'].create(dict(program_id=p.id, year_id=y.id))
            for p, y in [(cls.bca, cls.year), (cls.mca, cls.year), (cls.bcom, cls.year), (cls.foreign, cls.by)]]
        for batch in (cls.batch, cls.second, cls.other_batch, cls.rb):
            batch.action_activate()
        cls.first, cls.next_term = cls.batch.env['gt.cu.semester'].create([
            dict(batch_id=cls.batch.id, year_id=cls.year.id, number=1, start_date='2026-07-01', end_date='2026-12-31'),
            dict(batch_id=cls.batch.id, year_id=cls.year.id, number=2, start_date='2027-01-01', end_date='2027-06-30')])
        cls.first.action_open()
        cls.next_term.action_open()
        cls.people = []
        for name, dept, title, kind, degree, area, joined, email in [
            ('Kamal Patel', cls.cs, 'assistant', 'full', 'MCA', 'Programming', '2022-07-01', 'kamal@sunrise.example'),
            ('Neha Desai', cls.cs, 'associate', 'full', 'PhD', 'Database Management', '2020-07-01', 'neha@sunrise.example'),
            ('Arjun Shah', cls.cs, 'visiting', 'visiting', 'M.Sc. Mathematics', 'Mathematics', '2026-07-01', False),
            ('Rina Mehta', cls.com, 'professor', 'full', 'M.Com', 'Accounting', False, False),
            ('Vijay Joshi', cls.mgt, 'assistant', 'part', 'MBA', 'Marketing', False, False),
            ('Rahul Mehta', cls.river, 'professor', 'full', 'PhD', False, False, False),
        ]:
            company = dept.company_id
            user = new_test_user(cls.env, login='p10_' + name, name='Prof. ' + name, groups='base.group_user',
                                 company_id=company.id, company_ids=[(6, 0, [cls.a.id, cls.b.id] if not cls.people else company.ids)])
            grant = cls.grants.create(dict(user_id=user.id, role='faculty', company_id=company.id))
            if not cls.people:
                cls.grant = grant
            profile = dept.env['gt.cu.faculty'].create(dict(name=user.name, department_id=dept.id, user_id=user.id,
                designation=title, faculty_type=kind, qualification=degree, specialization=area, joining_date=joined, email=email))
            profile.action_activate()
            cls.people.append(profile)
        cls.k, cls.n, cls.arjun, cls.rina, cls.vijay, cls.rahul = cls.people
        cls.grants.create(dict(user_id=cls.head.id, role='faculty'))

    def wizard(self, faculty=None, batch=None, term=None, **kw):
        batch = batch or self.batch
        faculty = faculty or self.k
        data = dict(department_id=batch.department_id.id, program_id=batch.program_id.id, faculty_id=faculty.id,
                    batch_id=batch.id, year_id=batch.year_id.id, semester_id=term.id if term else False,
                    date_from='2026-07-01', date_to='2026-12-31')
        return batch.with_user(self.head).env['gt.cu.teaching.wizard'].create(dict(data, **kw))

    def assign(self, *args, **kw):
        wiz = self.wizard(*args, **kw)
        return wiz.env['gt.cu.teaching'].browse(wiz.action_confirm()['res_id'])

    def change(self, action, **kw):
        return self.teaching.env[action['res_model']].with_context(**action['context']).create(
            dict({'reason': 'Teaching rotation', 'effective': '2026-09-14'}, **kw)).action_confirm()

    def draft(self, **kw):
        return self.profiles.create(dict({'name': 'Draft', 'department_id': self.cs.id}, **kw))


class TestFaculty(FacultyCase):
    def test_p10_01(self):
        self.assertEqual(self.k.display_name, '[FAC-0001] Prof. Kamal Patel')

    def test_p10_02(self):
        self.assertEqual(self.vijay.code, 'FAC-0005')

    def test_p10_03(self):
        self.assertEqual(self.rahul.code, 'FAC-0001')

    def test_p10_04(self):
        with self.assertRaises(ValidationError):
            self.draft(code=self.k.code)

    def test_p10_05(self):
        self.assertEqual(self.k.code, self.rahul.code)
        self.assertNotEqual(self.k.company_id, self.rahul.company_id)

    def test_p10_06(self):
        with self.assertRaises(ValidationError):
            self.draft(experience=-1)
        with self.assertRaises(ValidationError):
            self.draft(email='bad-email')

    def test_p10_07(self):
        self.assertFalse(self.draft().qualification)
        self.assertEqual(self.k.specialization, 'Programming')

    def test_p10_08(self):
        self.assertEqual(self.n.status, 'active')

    def test_p10_09(self):
        self.assign()
        with self.assertRaises(ValidationError):
            self.k.action_inactive()
        self.n.action_inactive()
        self.assertEqual(self.n.status, 'inactive')
        self.n.action_activate()
        self.assertTrue(self.n.user_id.active)

    def test_p10_10(self):
        row = self.assign()
        self.change(row.action_end())
        self.k.action_inactive()
        self.k.action_archive()
        self.assertEqual(row.faculty_id, self.k)
        self.assertEqual(self.k.historical_count, 1)
        self.k.action_unarchive()
        self.assertEqual(self.k.code, 'FAC-0001')

    def test_p10_11(self):
        self.assertEqual(self.k.partner_id, self.grant.user_id.partner_id)
        self.assertEqual(self.k.history_count, 2)
        self.k.write(dict(name=self.k.name))
        self.assertEqual(self.k.history_count, 2)
        self.k.write(dict(qualification='MCA (Honours)'))
        self.assertEqual(self.k.history_count, 3)

    def test_p10_12(self):
        with self.assertRaises(ValidationError):
            self.draft(user_id=self.k.user_id.id)

    def test_p10_13(self):
        with self.assertRaises((AccessError, ValidationError)):
            self.draft(user_id=self.rahul.user_id.id)

    def test_p10_14(self):
        with self.assertRaises(ValidationError):
            self.draft(user_id=self.portal.id)

    def test_p10_15(self):
        for profile in (self.draft(), self.draft(user_id=self.officer.id)):
            with self.assertRaises(ValidationError):
                profile.action_activate()
        self.grants.create(dict(user_id=self.officer.id, role='faculty', date_from='2025-01-01', date_to='2025-12-31'))
        with self.assertRaises(ValidationError):
            profile.action_activate()

    def test_p10_16(self):
        row = self.assign()
        self.grant._revoke('No longer teaching')
        self.assertFalse(row.with_user(self.k.user_id).has_access('read'))
        with self.assertRaises(AccessError):
            row.with_user(self.k.user_id).search([])
        self.assertEqual(row.search([('status', '=', 'suspended')]), row)
        self.assertTrue(row.exists())

    def test_p10_17(self):
        row = self.assign(term=self.first)
        self.assertEqual((row.assigned_by, row.user_id), (self.head, self.k.user_id))
        self.assertEqual(row._eligible_for(self.k, self.cs, self.bca, self.year, self.batch, self.first), row)
        self.assertFalse(row.search([('batch_id', '=', self.second.id)]))

    def test_p10_18(self):
        row = self.assign()
        self.assertEqual((row.department_id, row.program_id), (self.cs, self.bca))

    def test_p10_19(self):
        with self.assertRaises(ValidationError):
            self.assign(batch_id=self.second.id)

    def test_p10_20(self):
        with self.assertRaises(ValidationError):
            self.assign(batch=self.second, term=self.first)

    def test_p10_21(self):
        for start in ('2027-01-01', '2026-06-30'):
            with self.assertRaises(ValidationError):
                self.assign(date_from=start)

    def test_p10_22(self):
        self.assign()
        for term in (None, self.first):
            with self.assertRaisesRegex(ValidationError, 'already assigned'):
                self.assign(term=term)

    def test_p10_23(self):
        self.assign()
        self.assign(batch=self.second)
        self.assertEqual(self.k.current_count, 2)

    def test_p10_24(self):
        self.assign(term=self.first)
        self.assign(term=self.next_term, date_from='2027-01-01', date_to='2027-06-30')
        self.assertEqual((self.k.current_count, self.k.scheduled_count), (1, 1))

    def test_p10_25(self):
        row = self.assign(date_from='2026-10-01')
        self.assertFalse(row.with_user(self.k.user_id).search([]))
        self.change(row.action_cancel())
        self.assertEqual(row.status, 'cancelled')

    def test_p10_26(self):
        row = self.assign()
        with patch.object(roles, 'utc_today', return_value=date(2027, 1, 1)):
            self.assertFalse(row.with_user(self.k.user_id).search([]))
            self.assertEqual(row.search([('status', '=', 'ended')]), row)

    def test_p10_27(self):
        self.n.action_inactive()
        with self.assertRaises(ValidationError):
            self.assign(self.n)
        self.arjun.joining_date = '2026-12-25'
        with self.assertRaises(ValidationError):
            self.assign(self.arjun)
        self.k.user_id.sudo().active = False
        with self.assertRaises(ValidationError):
            self.assign(self.k)

    def test_p10_28(self):
        self.wizard()
        self.assertFalse(self.teaching.search([]))


    def test_p10_29(self):
        row = self.assign()
        action = row.action_end()
        self.change(action)
        self.assertEqual((row.status, row.ended_by, row.end_reason), ('ended', self.head, 'Teaching rotation'))
        with self.assertRaises(ValidationError):
            self.change(action)
        self.grant._revoke('Assignment finished')
        self.assertFalse(row.with_user(self.k.user_id).has_access('read'))
        with self.assertRaises(AccessError):
            row.with_user(self.k.user_id).search([])

    def test_p10_30(self):
        with self.assertRaises(ValidationError):
            self.change(self.assign().action_end(), reason='  ')

    def test_p10_31(self):
        row = self.assign()
        self.change(row.action_end())
        with self.assertRaises(AccessError):
            row.unlink()
        with self.assertRaises(ValidationError):
            self.k.department_id = self.com
        self.assertEqual(row.user_id, self.k.user_id)

    def replace(self):
        row = self.assign()
        action = self.change(row.action_replace(), replacement_id=self.n.id, effective='2026-10-01')
        return row, row.browse(action['res_id'])

    def test_p10_32(self):
        old, new = self.replace()
        self.assertEqual((new.previous_id, old.faculty_id, new.faculty_id), (old, self.k, self.n))

    def test_p10_33(self):
        old, new = self.replace()
        self.assertEqual((old.date_to, new.date_from), (date(2026, 9, 30), date(2026, 10, 1)))
        self.assertEqual((old.status, new.status), ('active', 'scheduled'))

    def test_p10_34(self):
        self.assign(self.n)
        row = self.assign()
        with self.assertRaises(ValidationError):
            self.change(row.action_replace(), replacement_id=self.n.id, effective='2026-10-01')
        self.assertEqual(row.date_to, date(2026, 12, 31))
        self.assertFalse(row.ended_on)
        self.assertEqual(row.history_count, 1)

    def test_p10_35(self):
        other = self.assign(batch=self.second)
        self.replace()
        self.assertEqual((other.status, other.date_to), ('active', date(2026, 12, 31)))

    def test_p10_36(self):
        rows = self.profiles.with_user(self.head).search([])
        self.assertEqual(rows, self.k | self.n | self.arjun)
        self.assertEqual(self.first.with_user(self.head).action_assign_faculty()['context']['default_batch_id'], self.batch.id)

    def test_p10_37(self):
        with self.assertRaises((AccessError, ValidationError)):
            self.assign(self.rina, self.other_batch)

    def test_p10_38(self):
        with self.assertRaises(AccessError):
            self.wizard().with_user(self.k.user_id).action_confirm()
        head = self.draft(user_id=self.head.id)
        head.action_activate()
        with self.assertRaises(ValidationError):
            self.assign(head)

    def test_p10_39(self):
        mine = self.assign()
        self.assign(self.n)
        self.assign(batch=self.second, date_from='2026-12-01')
        self.assertEqual(mine.with_user(self.k.user_id).search([]), mine)
        self.assertEqual(self.profiles.with_user(self.k.user_id).search([]), self.k)
        self.assertFalse(self.second.with_user(self.k.user_id).has_access('read'))
        self.assertFalse(mine.with_user(self.reg).can_change)
        self.assertEqual(self.cs.with_user(self.principal).faculty_count, 2)
        self.assertFalse(self.k.with_user(self.principal).has_access('read'))
        with self.assertRaises(AccessError):
            self.k.with_user(self.head).read(['administrative_notes'])

    def test_p10_40(self):
        self.assertFalse(self.profiles.with_user(self.portal).has_access('create'))

    def test_p10_41(self):
        self.assertFalse(self.env['gt.cu.teaching'].with_user(self.env.ref('base.public_user')).has_access('read'))

    def test_p10_42(self):
        with self.assertRaises((AccessError, ValidationError)):
            self.assign(self.rahul)
        self.assertFalse(self.teaching.search([]))

    def test_p10_43(self):
        self.assertEqual(self.profiles.with_company(self.b).search([]), self.rahul)
        self.assertEqual(self.profiles.search_count([]), 5)

    def both(self):
        self.grants.create(dict(user_id=self.k.user_id.id, role='faculty', company_id=self.b.id))
        partner = self.rahul.create(dict(name=self.k.name, department_id=self.river.id, user_id=self.k.user_id.id))
        partner.action_activate()
        return self.assign(), self.assign(partner, self.rb)

    def test_p10_44(self):
        a, b = self.both()
        mine = a.with_user(self.k.user_id)
        self.assertEqual(mine.search([]), a)
        self.assertEqual(mine.with_company(self.b).search([]), b)

    def test_p10_45(self):
        a, b = self.both()
        self.change(a.action_end())
        self.assertEqual((a.status, b.status), ('ended', 'active'))

    def test_p10_46(self):
        a, b = self.replace()
        history = a.env['gt.cu.history']
        self.assertEqual(set(history.search(a._history_domain()).mapped('action')), {'teaching_created', 'replaced'})
        event = history.search(b._history_domain())
        self.assertEqual((event.actor_id, event.origin_id.record_id), (self.head, a.id))
        self.assertFalse(history.search(self.k._history_domain()))

    def test_p10_47(self):
        self.assign()
        self.assign(self.n)
        self.assign(batch=self.second)
        self.assertEqual((self.cs.faculty_count, self.cs.teaching_count), (2, 3))
        self.assertEqual(self.batch.faculty_count, 2)
        self.assertEqual(self.profiles.search([('current_count', '>', 0)]), self.k | self.n)

    def test_p10_48(self):
        row = self.assign(term=self.first)
        with self.assertRaises(ValidationError):
            self.first.action_complete()
        self.change(row.action_end())
        for term in (self.first, self.next_term):
            term.action_complete()
            term.action_close()
        self.year._close('Year complete')
        year = self.year.create(dict(name='2027-28', code='AY27', start_date='2027-07-01', end_date='2028-06-30'))
        year.action_open()
        new = self.assign(self.n, year_id=year.id, date_from='2027-07-01', date_to='2027-12-31')
        self.assertEqual((row.year_id, row.semester_id, row.faculty_id), (self.year, self.first, self.k))
        self.assertEqual((new.year_id, new.faculty_id), (year, self.n))

