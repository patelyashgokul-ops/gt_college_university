from datetime import date, datetime
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError

from .test_program import ProgramCase


class TestBatch(ProgramCase):
    """P09-49 runs in the external upgrade harness. P09-50 is the complete module suite."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for program in (cls.bca, cls.mca, cls.cca, cls.bcom):
            program.action_activate()
        cls.batches = cls.bca.env['gt.cu.batch']
        cls.terms = cls.bca.env['gt.cu.semester']
        cls.data = dict(program_id=cls.bca.id, year_id=cls.year.id)
        cls.batch = cls.batches.create(cls.data)
        cls.dates = dict(year_id=cls.year.id, start_date='2026-07-01', end_date='2026-12-31')
        cls.river_year = cls.foreign.env['gt.cu.academic.year'].create(dict(
            name='2026-27', code='AY26', start_date='2026-07-01', end_date='2027-06-30'))

    def make(self, program):
        return self.batches.create(dict(self.data, program_id=program.id))

    def generate(self, batch):
        batch.action_activate()
        batch._generate()
        return batch.semester_ids

    def term(self, **vals):
        return self.terms.create(dict(batch_id=self.batch.id, **vals))

    def first(self, opened=False):
        self.batch.action_activate()
        s = self.term(number=1, **self.dates)
        if opened:
            s.action_open()
        return s

    def revise(self):
        self.bca.write(dict(duration=4, total_semesters=8, required_credits=160,
                            change_reason='Approved for next intake'))

    def test_p09_01(self):
        self.assertEqual((self.batch.department_id, self.batch.end_date), (self.cs, date(2029, 6, 30)))

    def test_p09_02(self):
        self.assertEqual(self.make(self.mca).end_date, date(2028, 6, 30))

    def test_p09_03(self):
        cca = self.make(self.cca)
        self.assertEqual((cca.end_date, cca.name), (date(2026, 12, 31), 'CCA July 2026'))

    def test_p09_04(self):
        self.assertEqual(self.batch.name, 'BCA 2026–29')
        evening = self.batch.create(dict(self.data, code='evening', name='BCA Evening'))
        self.assertEqual(evening.end_date, self.batch.end_date)
        self.assertEqual(self.make(self.mca).name, 'MCA 2026–28')

    def test_p09_05(self):
        self.assertEqual(self.batch.code, 'BCA-2026-29')
        self.batch.code = ' morning '
        self.assertEqual(self.batch.code, 'MORNING')

    def test_p09_06(self):
        self.batch.action_archive()
        with self.assertRaisesRegex(ValidationError, 'already exists'):
            self.batches.create(dict(self.data, code=' bca-2026-29 '))

    def test_p09_07(self):
        b = self.foreign.env['gt.cu.batch'].create(dict(program_id=self.foreign.id, year_id=self.river_year.id,
                                                       code=self.batch.code))
        self.assertEqual(len(self.generate(b)), 8)
        self.assertEqual((b.company_id, b.required_credits), (self.b, 160))

    def test_p09_08(self):
        with self.assertRaises(ValidationError):
            self.batch.end_date = '2025-01-01'

    def test_p09_09(self):
        self.bca.action_archive()
        with self.assertRaises(ValidationError):
            self.batch.action_activate()

    def test_p09_10(self):
        session = self.sessions.create(dict(self.window, program_id=self.mca.id))
        with self.assertRaises(ValidationError):
            self.batch.session_id = session.id

    def test_p09_11(self):
        self.batch.action_activate()
        self.assertEqual((self.batch.approved_semesters, self.batch.approved_credits, self.batch.activated_by),
                         (6, 120, self.reg))

    def test_p09_12(self):
        self.batch.action_activate()
        self.revise()
        self.assertEqual((self.bca.duration_months, self.bca.total_semesters, self.bca.required_credits), (48, 8, 160))

    def test_p09_13(self):
        self.batch.action_activate()
        self.revise()
        self.batch._generate()
        self.assertEqual((len(self.batch.semester_ids), self.batch.duration_months, self.batch.required_credits),
                         (6, 36, 120))

    def test_p09_14(self):
        self.batch.action_activate()
        self.revise()
        year = self.year.create(dict(name='2027-28', code='AY27', start_date='2027-07-01', end_date='2028-06-30'))
        b = self.batches.create(dict(self.data, year_id=year.id))
        b.action_activate()
        self.assertEqual((b.name, b.total_semesters, b.required_credits), ('BCA 2027–31', 8, 160))

    def test_p09_15(self):
        self.batch.action_activate()
        for values in (dict(approved_credits=1), dict(status='closed'), dict(program_id=self.mca.id)):
            with self.assertRaises((ValidationError, AccessError)):
                self.batch.write(values)
        self.revise()
        with self.assertRaises(ValidationError):
            self.batch._correct('')
        self.batch._correct('Council approved correction')
        self.assertEqual([v['required_credits'] for v in self.batch.revisions], [120, 160])

    def test_p09_16(self):
        self.assertEqual(self.generate(self.batch).mapped('status'), ['draft'] * 6)

    def test_p09_17(self):
        self.assertEqual(len(self.generate(self.make(self.mca))), 4)

    def test_p09_18(self):
        self.assertEqual(self.generate(self.make(self.cca)).number, 1)

    def test_p09_19(self):
        ids = self.generate(self.batch).ids
        count = self.batch.history_count
        self.batch._generate()
        self.assertEqual((self.batch.semester_ids.ids, self.batch.history_count), (ids, count))

    def test_p09_20(self):
        s = self.first()
        t = self.term(number=2)
        self.batch._generate()
        self.assertEqual(self.batch.semester_ids[:2], s | t)
        self.assertEqual(self.batch.semester_count, 6)
        t.action_archive()
        self.batch._generate()
        self.assertEqual(len(self.batch.with_context(active_test=False).semester_ids), 6)
        with self.assertRaisesRegex(ValidationError, 'already exists'):
            self.term(number=2)
        t.action_unarchive()

    def test_p09_21(self):
        s = self.first()
        self.batch._generate()
        self.assertEqual((s.start_date, s.year_id), (date(2026, 7, 1), self.year))

    def test_p09_22(self):
        self.assertEqual(self.generate(self.batch).mapped('number'), list(range(1, 7)))

    def test_p09_23(self):
        action = self.batch.action_generate()
        w = self.batch.env[action['res_model']].with_context(**action['context']).create({})
        self.assertEqual(w.missing, 6)
        self.assertFalse(self.batch.semester_ids)
        with self.assertRaises(ValidationError):
            w.action_confirm()

    def test_p09_24_T28(self):
        s = self.first()
        original = (s.id, s.name, s.start_date, s.end_date, s.year_id)
        for n, message in [(1, 'already exists'), (7, 'maximum of 6')]:
            with self.assertRaisesRegex(ValidationError, message):
                self.term(number=n)
        for _ in range(2):
            self.batch._generate()
            self.assertEqual(self.batch.semester_ids.mapped('number'), [1, 2, 3, 4, 5, 6])
            self.assertEqual((s.id, s.name, s.start_date, s.end_date, s.year_id), original)
        self.assertEqual((self.batch.duration_months, self.batch.total_semesters, self.batch.required_credits),
                         (36, 6, 120))

    def test_p09_25(self):
        self.batch.action_activate()
        for n in (0, 1.5, True):
            with self.assertRaises(ValidationError):
                self.term(number=n)

    def test_p09_26(self):
        self.batch.action_activate()
        with self.assertRaises(ValidationError):
            self.term(number=-1)

    def test_p09_27(self):
        self.batch.action_activate()
        with self.assertRaisesRegex(ValidationError, 'maximum of 6'):
            self.term(number=7)

    def test_p09_28(self):
        self.assertNotEqual(self.first(), self.generate(self.make(self.mca))[0])

    def test_p09_29(self):
        terms = self.generate(self.batch)
        year = self.year
        for i, term in enumerate(terms):
            y = 2026 + i // 2
            if i and not i % 2:
                year = year.create(dict(name=str(y), code=str(y), start_date=date(y, 7, 1), end_date=date(y+1, 6, 30)))
            start, end = (date(y+1, 1, 1), year.end_date) if i % 2 else (year.start_date, date(y, 12, 31))
            term.write(dict(year_id=year.id, start_date=start, end_date=end))
            self.assertEqual(term.duration, (end-start).days+1)
        self.assertEqual(self.batch.configuration, 'ready')
        self.assertEqual((year.batch_count, year.semester_count), (0, 2))

    def test_p09_30(self):
        s = self.first()
        for vals in (dict(end_date='2026-06-30'), dict(teaching_start='2026-08-01', teaching_end='2026-07-10'),
                     dict(opens_at='2026-07-02', closes_at='2026-07-01')):
            with self.assertRaises(ValidationError):
                s.write(vals)

    def test_p09_31(self):
        self.first()
        with self.assertRaisesRegex(ValidationError, 'overlap'):
            self.term(number=2, **self.dates)

    def test_p09_32(self):
        s = self.first(True)
        with self.assertRaisesRegex(ValidationError, 'open semesters'):
            self.year._close()
        s.action_complete()
        self.year._close()
        self.assertEqual((s.year_id, s.status, self.batch.required_credits), (self.year, 'completed', 120))

    def test_p09_33(self):
        terms = self.generate(self.batch)
        self.assertFalse(terms.year_id)
        terms[0].write(self.dates)
        terms[0].action_open()
        self.assertEqual(self.batch.planned_count, 5)

    def test_p09_34(self):
        s = self.first()
        s.write(dict(opens_at='2026-06-01 09:00:00', closes_at='2026-06-02 09:00:00'))
        s.action_open()
        for now in (s.opens_at, s.closes_at):
            with patch.object(fields.Datetime, 'now', return_value=now):
                self.assertEqual(s.registration_availability(), 'open')
                self.assertIn(s, s.search([('availability', '=', 'open')]))

    def test_p09_35(self):
        s = self.first(True)
        with self.assertRaises(ValidationError):
            s.opens_at = '2026-07-01'
        s.write(dict(opens_at='2026-06-01', closes_at='2026-06-02', change_reason='New deadline'))
        self.assertEqual(s._decision(datetime(2026, 6, 2, 0, 0, 1)), 'expired')

    def test_p09_36(self):
        s = self.first(True)
        self.assertEqual(s.status, 'open')
        with self.assertRaises(ValidationError):
            s.action_open()
        with self.assertRaises(AccessError):
            s.number = 2
        with self.assertRaises(AccessError):
            s.unlink()

    def test_p09_37(self):
        with self.assertRaises(ValidationError):
            self.generate(self.batch)[0].action_open()

    def test_p09_38(self):
        s = self.first(True)
        s.action_complete()
        self.assertEqual(s.status, 'completed')

    def test_p09_39(self):
        s = self.first(True)
        s.action_complete()
        s.action_close()
        self.assertEqual(self.batch.closed_count, 1)

    def test_p09_40(self):
        s = self.first(True)
        s.action_complete()
        s.action_close()
        with self.assertRaises(ValidationError):
            s._reopen(' ')
        s._reopen('Approved extra teaching')
        self.assertEqual(s.status, 'open')

    def test_p09_41(self):
        s = self.first(True)
        for operation in [self.batch.action_complete, self.batch.action_close, self.batch.action_archive]:
            with self.assertRaises(ValidationError):
                operation()
        s.action_complete()
        with self.assertRaises(ValidationError):
            self.batch.action_complete()
        b = self.make(self.cca)
        t = self.generate(b)
        t.write(self.dates)
        t.action_open()
        t.action_complete()
        t.action_close()
        b.action_complete()
        b.action_close()
        b.action_archive()
        b.action_unarchive()
        b._reopen('Approved extra teaching')
        self.assertEqual(b.status, 'active')

    def test_p09_42(self):
        self.batch.action_activate()
        with self.assertRaisesRegex(ValidationError, 'active'):
            self.bca.action_archive()

    def test_p09_43(self):
        self.first()
        self.assertEqual((self.bca.batch_count, self.year.batch_count, self.year.semester_count), (1, 1, 1))

    def test_p09_44(self):
        s = self.first()
        self.generate(self.make(self.bcom))
        self.assertEqual(self.cs.with_user(self.head).batch_count, 1)
        self.assertEqual(self.batches.with_user(self.head).search([]), self.batch)
        self.assertEqual(self.bca.with_user(self.head).batch_count, 1)
        self.assertEqual(s.with_user(self.head).availability, 'closed')
        self.assertEqual(self.terms.with_user(self.head).search([]), s)
        with self.assertRaises(AccessError):
            s.with_user(self.head).action_open()

    def test_p09_45(self):
        s = self.first()
        for user in (self.portal, self.principal, self.officer):
            with self.assertRaises(AccessError):
                s.with_user(user).action_open()
            with self.assertRaises(AccessError):
                self.batch.with_user(user)._generate()

    def test_p09_46(self):
        s = self.first()
        with self.assertRaises((ValidationError, AccessError)):
            self.batches.create(dict(self.data, program_id=self.foreign.id))
        with self.assertRaises((ValidationError, AccessError)):
            s.year_id = self.river_year.id

    def test_p09_47(self):
        self.first()
        self.assertFalse(self.foreign.env['gt.cu.batch'].search([]))
        self.assertFalse(self.foreign.env['gt.cu.semester'].search([]))

    def test_p09_48(self):
        s = self.first(True)
        events = self.batches.env['gt.cu.history']
        self.assertIn('batch_activated', events.search(self.batch._history_domain()).mapped('action'))
        self.assertIn('opened', events.search(s._history_domain()).mapped('action'))
        s.action_complete()
        s._reopen('Late teaching approved')
        self.assertEqual(events.search(s._history_domain() + [('action', '=', 'reopened')]).reason,
                         'Late teaching approved')

