from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user

from .fixtures import make_profile


class TestHistory(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        a, b = [make_profile(cls.env, flag) for flag in (True, False)]
        cls.ids_ab = [a.company_id.id, b.company_id.id]

        def user(login, group='user'):
            return new_test_user(cls.env, login='p05_' + login, groups='base.group_' + group,
                                 company_id=cls.ids_ab[0], company_ids=[(6, 0, cls.ids_ab)])

        cls.admin, cls.staff, cls.registrar, cls.portal = (
            user('admin', 'system'), user('kamal'), user('registrar'), user('portal', 'portal'))
        cls.a = a.with_user(cls.admin).with_context(allowed_company_ids=cls.ids_ab)
        cls.b = b.with_user(cls.admin).with_context(allowed_company_ids=cls.ids_ab[::-1])
        cls.events = cls.a.env['gt.cu.history']
        cls.grants = cls.a.env['gt.cu.assignment']
        cls.grant = cls.grants.create(dict(user_id=cls.staff.id, role='faculty'))
        cls.other = cls.grants.create(dict(user_id=cls.staff.id, role='management', company_id=cls.ids_ab[1]))
        cls.grants.create(dict(user_id=cls.registrar.id, role='registrar'))

    def latest(self, row):
        return row.env['gt.cu.history'].search(row._history_domain(), limit=1)

    def wizard(self, reason):
        return self.a.env['gt.cu.revoke'].create(dict(assignment_id=self.grant.id, reason=reason))

    def test_p05_01_profile(self):
        self.a.write({'short_name': 'Sun'})
        self.assertEqual(self.latest(self.a).action, 'updated')

    def test_p05_02_values(self):
        self.a.write({'principal_id': self.a.registrar_id.id})
        line = self.latest(self.a).line_ids
        self.a.registrar_id.name = 'Changed'
        self.assertEqual((line.previous, line.updated), ('Dr. Meera Shah', 'Amit Desai'))

    def test_p05_03_actor(self):
        self.a.with_context(default_actor_id=self.staff.id).write({'district': 'North'})
        event = self.latest(self.a)
        self.assertEqual(event.actor_id, self.admin)
        self.assertEqual(event.create_uid, self.admin)
        self.assertTrue(event.create_date)

    def test_p05_04_owner(self):
        self.assertEqual(self.latest(self.other.with_env(self.b.env)).company_id, self.b.company_id)

    def test_p05_05_noop(self):
        first = self.latest(self.a)
        self.a.write({'code': ' sunrise '})
        self.assertEqual(first, self.latest(self.a))

    def test_p05_06_group(self):
        count = self.events.search_count([])
        self.a.write(dict(code='SUN', short_name='Test'))
        self.assertEqual(self.events.search_count([]), count + 1)
        self.assertEqual(set(self.latest(self.a).line_ids.mapped('field_name')), {'code', 'short_name'})

    def test_p05_07_validation(self):
        first = self.latest(self.a)
        with self.assertRaises(ValidationError):
            self.a.write(dict(established_year='bad'))
        self.assertEqual(self.latest(self.a), first)
        self.assertEqual(self.a.established_year, '2010')

    def test_p05_08_atomic(self):
        with patch.object(type(self.a), '_record_event', side_effect=ValidationError('failure')):
            with self.assertRaises(ValidationError):
                self.a.write({'code': 'FAIL'})
        self.assertEqual(self.a.code, 'SUNRISE')
        first = self.latest(self.a)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.a.write({'code': 'TEMP'})
            self.assertNotEqual(self.latest(self.a), first)
            raise UserError('Rollback')
        self.assertEqual(self.latest(self.a), first)

    def test_p05_09_role(self):
        event = self.latest(self.grant)
        self.assertEqual(event.action, 'assigned')
        self.assertIn('Professor', event.line_ids.mapped('updated'))
        self.assertEqual(event.record_name, self.staff.name)

    def test_p05_10_revocation(self):
        first = self.latest(self.grant)
        self.grant._revoke('End')
        event = self.latest(self.grant)
        self.assertEqual((event.previous_status, event.updated_status), ('Active', 'Revoked'))
        self.assertEqual(event.origin_id, first)

    def test_p05_11_reason(self):
        self.grant._revoke('  Completed  ')
        self.assertEqual(self.latest(self.grant).reason, 'Completed')

    def test_p05_12_reactivation(self):
        self.grant._revoke('End')
        new = self.grants.create(dict(user_id=self.staff.id, role='faculty'))
        self.assertEqual(self.latest(new).action, 'reactivated')
        self.assertEqual(self.latest(new).origin_id, self.latest(self.grant))
        self.assertEqual(self.grant.status, 'revoked')

    def test_p05_13_repeat(self):
        self.grant._revoke('End')
        with self.assertRaises(ValidationError):
            self.grant._revoke('End')
        self.assertEqual(self.events.search_count(self.grant._history_domain()), 2)

    def test_p05_14_unrelated(self):
        self.grant._revoke('End')
        self.assertEqual(self.other.status, 'active')

    def test_p05_15_missing(self):
        with self.assertRaises(ValidationError):
            self.grant._revoke(False)

    def test_p05_16_blank(self):
        with self.assertRaises(ValidationError):
            self.wizard('   ').action_confirm()

    def test_p05_17_cancel(self):
        self.wizard('Abandoned')
        self.assertEqual(self.grant.status, 'active')
        self.assertEqual(self.latest(self.grant).action, 'assigned')

    def test_p05_18_confirm(self):
        self.wizard('End').action_confirm()
        self.assertEqual(self.latest(self.grant).action, 'revoked')

    def test_p05_19_admin(self):
        self.assertEqual(set(self.events.search([]).mapped('category')), {'roles', 'institution'})

    def test_p05_20_registrar(self):
        self.assertFalse(self.events.with_user(self.registrar).search([]))
        self.assertFalse(self.a.env['gt.cu.history.line'].with_user(self.registrar).search([]))

    def test_p05_21_write(self):
        event = self.latest(self.grant)
        for record in (event, event.line_ids):
            with self.assertRaises(AccessError):
                record.write({})
            with self.assertRaises(AccessError):
                record.create({})
            with self.assertRaises(AccessError):
                record[:1].copy()

    def test_p05_22_delete(self):
        event = self.latest(self.grant)
        for record in (event, event.line_ids):
            with self.assertRaises(AccessError):
                record.unlink()

    def test_p05_23_external(self):
        for user in (self.staff, self.portal, self.env.ref('base.public_user')):
            for model in ('gt.cu.history', 'gt.cu.history.line'):
                self.assertFalse(self.env[model].with_user(user).has_access('read'))

    def test_p05_24_mask(self):
        self.a.write(dict(phone='123456', logo=self.b.logo))
        lines = self.latest(self.a).line_ids
        self.assertEqual(set(lines.mapped('field_name')), {'phone', 'logo'})
        self.assertTrue(set(lines.mapped('updated')) <= {'Added', 'Replaced'})

    def test_p05_25_company(self):
        self.assertFalse(self.events.search(self.other._history_domain()))
        with self.assertRaises(AccessError):
            self.latest(self.b).line_ids.with_env(self.a.env).read(['updated'])

    def test_p05_26_switch(self):
        self.assertEqual(self.events.with_env(self.b.env).search([]).company_id, self.b.company_id)

    def test_p05_27_compare_access(self):
        with self.assertRaises(AccessError):
            self.latest(self.b).with_env(self.a.env).action_compare()
        with self.assertRaises(AccessError):
            self.latest(self.a).with_user(self.staff).action_related()

    def test_p05_28_count(self):
        self.assertEqual(self.grant.history_count, 1)
        self.grant._revoke('Complete')
        self.assertEqual(self.grant.history_count, 2)
        self.assertEqual(self.events.search_count(self.grant.action_history()['domain']), 2)
        self.assertEqual(self.other.history_count, 0)
        with self.assertRaises(UserError):
            self.other.action_history()

    def test_p05_29_compare(self):
        self.a.write(dict(code='NEW'))
        event = self.latest(self.a)
        self.assertEqual(event.action_compare()['res_id'], event.id)
        self.assertEqual((event.line_ids.previous, event.line_ids.updated), ('SUNRISE', 'NEW'))
        self.assertEqual(event.action_related()['res_id'], self.a.id)

    def test_p05_30_missing(self):
        event = self.latest(self.a)
        self.a.sudo().unlink()
        self.assertFalse(event.available)
        with self.assertRaises(UserError):
            event.action_related()
        self.assertTrue(event.line_ids)

    def test_p05_replacement(self):
        wizard = self.a.env['gt.cu.replace'].create(dict(
            assignment_id=self.grant.id, date_from=fields.Date.today(),
            date_to=fields.Date.today() + timedelta(days=3), reason='Short term'))
        new = self.grants.browse(wizard.action_confirm()['res_id'])
        self.assertEqual(self.latest(new).action, 'changed')
        self.assertEqual(self.latest(new).origin_id, self.latest(self.grant))
        self.assertIn('date_to', self.latest(new).line_ids.mapped('field_name'))

    def test_p05_transfer(self):
        wizard = self.a.env['gt.cu.replace'].create(dict(
            assignment_id=self.grant.id, date_from=fields.Date.today(), company_id=self.b.company_id.id,
            reason='Transfer'))
        new = self.b.env['gt.cu.assignment'].browse(wizard.action_confirm()['res_id'])
        self.assertEqual(self.latest(new).action, 'changed')
        self.assertFalse(self.latest(new).origin_id)
        self.assertEqual(self.latest(self.grant).action, 'revoked')
        self.assertFalse(self.events.search(new._history_domain()))

    def test_p05_interval(self):
        first = self.latest(self.a)
        self.a.write({'code': 'TEMP'})
        self.a.write({'code': 'LAST'})
        action = (first | self.latest(self.a)).action_interval()
        lines = self.a.env[action['res_model']].search(action['domain'], order='id')
        self.assertEqual(lines.mapped('updated'), ['TEMP', 'LAST'])
        with self.assertRaises(UserError):
            (first | self.latest(self.grant)).action_interval()
        with self.assertRaises(AccessError):
            (first | self.latest(self.b)).action_interval()

    def test_p05_operation(self):
        origin = self.latest(self.a)
        values = dict(approval='DEC-1', operation='decision-1', automated=True, origin=origin, version='2')
        first = self.a._record_event('approved', self.a._snapshot(), **values)
        second = self.a._record_event('approved', self.a._snapshot(), **values)
        self.assertEqual(first, second)
        self.assertEqual((first.actor_id, first.origin_id, first.source), (self.admin, origin, 'automated'))
        self.assertEqual((first.approval, first.version), ('DEC-1', '2'))

    def test_p05_failed_replacement(self):
        before = self.latest(self.grant)
        wizard = self.a.env['gt.cu.replace'].create(dict(
            assignment_id=self.grant.id, date_from=fields.Date.today(),
            date_to=fields.Date.today() - timedelta(days=1), reason='Wrong dates'))
        with self.assertRaises(ValidationError):
            wizard.action_confirm()
        self.assertEqual(self.latest(self.grant), before)
        self.assertEqual(self.grant.status, 'active')
