from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger
from odoo.tools.binary import BinaryBytes

from .fixtures import make_profile


class TestInstitution(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a, cls.b = (make_profile(cls.env, flag) for flag in (True, False))
        cls.ca, cls.cb = cls.a.company_id, cls.b.company_id

        def user(login, group, both=False):
            ids = [cls.ca.id, cls.cb.id] if both else [cls.ca.id]
            return new_test_user(cls.env, login=login, groups='base.group_' + group,
                                 company_id=cls.ca.id, company_ids=[(6, 0, ids)])

        cls.admin = user('cu_both', 'system', True)
        cls.single = user('cu_single', 'system')
        cls.staff = user('cu_restricted', 'user')
        cls.portal = user('cu_student', 'portal')
        cls.report = cls.env.ref('gt_college_university.action_institution_preview')

    def _open(self, company, user=None):
        companies = self.env['res.company'].with_user(user or self.admin).with_context(
            allowed_company_ids=[company.id])
        target = companies.get_college_institution_view()
        return companies.env['gt.cu.institution'].browse(target['resId'])

    def _render(self, profile):
        return profile.env['ir.actions.report']._render_qweb_html(
            self.report.report_name, profile.ids)[0].decode()

    def test_01_valid(self):
        self.assertEqual(self.a.status, 'ready')
        self.assertEqual(self.a.principal_id.name, 'Dr. Meera Shah')
        self.assertEqual(self.a.currency_id, self.env.ref('base.INR'))

    def test_02_update(self):
        profile = self._open(self.ca)
        profile.write({'name': '  Sunrise Academy ', 'city': 'Mumbai', 'phone': '+91 123',
                       'email': 'new@sunrise.example', 'district': 'Central'})
        self.env.invalidate_all()
        self.assertEqual(self.ca.name, 'Sunrise Academy')
        self.assertEqual(self.ca.city, 'Mumbai')
        self.assertEqual(self.ca.email, 'new@sunrise.example')
        self.assertEqual(profile.district, 'Central')

    def test_03_preserve(self):
        keys = ['name', 'partner_id', 'currency_id', 'logo', 'city']
        before = self.ca.read(keys)
        self.a.write({'registration_number': 'IC-14'})
        self.assertEqual(self.ca.read(keys), before)

    @mute_logger('odoo.sql_db')
    def test_04_duplicate(self):
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.b.write({'code': ' sunrise '})
            self.env.flush_all()

    def test_05_normalize(self):
        self.a.code = '   scCt  '
        self.assertEqual(self.a.code, 'SCCT')

    def test_06_future(self):
        with self.assertRaisesRegex(ValidationError, 'future'):
            self.a.established_year = str(fields.Date.today().year + 1)

    def test_07_invalid_year(self):
        for year in (0, '0000', '-300', '19XX', '2014.5', '99'):
            with self.assertRaises(ValidationError):
                self.a.established_year = year

    def test_08_email_state_logo_name(self):
        for vals in ({'email': 'bad'}, {'administrative_email': 'bad'}, {'name': '  '},
                     {'state_id': self.env.ref('base.state_us_1').id},
                     {'logo': BinaryBytes(b'invalid image', 'bad.png')}):
            with self.subTest(vals=vals), self.assertRaises(UserError):
                self.a.write(vals)

    def test_09_optional(self):
        profile = self.env['gt.cu.institution'].create({'code': 'MIN', 'institution_type': 'other'})
        profile._require_configured()
        self.assertIn('Institution Document Preview', self._render(profile))

    def test_10_status(self):
        profile = self.env['gt.cu.institution'].create({})
        self.assertEqual(profile.status, 'empty')
        profile.code = 'TEST'
        self.assertEqual(profile.status, 'partial')
        with self.assertRaises(ValidationError):
            profile._require_configured()
        profile.institution_type = 'college'
        profile.short_name = False
        profile._require_configured()
        profile.code = '  '
        self.assertEqual(profile.status, 'partial')

    def test_11_action(self):
        action = self._open(self.ca).action_preview()
        self.assertEqual(action['report_name'], self.report.report_name)
        self.assertEqual(action['report_type'], 'qweb-html')

    def test_12_branding(self):
        profile = self._open(self.ca)
        profile.write({'phone': '+91 123', 'website': 'https://sunrise.example',
                       'document_contact': 'Room 22', 'street': 'College Road'})
        html = self._render(profile)
        for expected in ('SUNRISE', 'Sunrise College', 'Ahmedabad', 'Gujarat', 'India', 'College Road',
                         '+91 123', 'office@sunrise.example', 'https://sunrise.example', 'Room 22',
                         'SCCT Academic Office', 'SCCT Registry', 'Dr. Meera Shah', 'Principal',
                         'data:image/', 'PREVIEW ONLY'):
            self.assertIn(expected, html)

    def test_13_sunrise(self):
        self.assertEqual(self._open(self.ca, self.single).code, 'SUNRISE')

    def test_14_riverbank(self):
        self.assertEqual(self._open(self.cb).city, 'Surat')

    def test_15_switch(self):
        self.assertEqual([self._open(c).id for c in (self.ca, self.cb)], [self.a.id, self.b.id])

    def test_16_foreign(self):
        foreign = self.b.with_user(self.single).with_context(allowed_company_ids=[self.ca.id])
        with self.assertRaises(AccessError):
            foreign.read(['signatory_name'])
        with self.assertRaises(AccessError):
            foreign.write({'code': 'OTHER'})
        with self.assertRaises(AccessError):
            self._open(self.cb, self.single)
        self.assertEqual(foreign.search([]).ids, self.a.ids)

    def test_17_both(self):
        for company in (self.ca, self.cb):
            self._open(company).short_name = 'Updated'
            self.assertEqual(self._open(company).short_name, 'Updated')

    def test_18_independent(self):
        self._open(self.ca).write({'city': 'Mumbai', 'header_text': 'Changed'})
        self.assertEqual(self.cb.city, 'Surat')
        self.assertEqual(self.b.header_text, 'RBC Academic Office')

    def test_19_selected_branding(self):
        html = self._render(self._open(self.cb))
        self.assertIn('Dr. Kiran Patel', html)
        self.assertNotIn('Sunrise', html)
        self.assertNotIn('Dr. Meera Shah', html)
        self.assertNotEqual(self.a.logo.content, self.b.logo.content)
        with self.assertRaises(AccessError):
            self._render(self._open(self.ca).with_context(allowed_company_ids=[self.cb.id, self.ca.id]))

    def test_20_relations(self):
        for field in ('principal_id', 'registrar_id', 'admission_contact_id', 'examination_contact_id', 'contact_id'):
            with self.assertRaises(UserError):
                self.a.write({field: self.b.principal_id.id})

    def test_21_ownership(self):
        self.assertEqual(self.a.company_id.name, 'Sunrise College of Commerce & Technology')
        self.assertEqual(self.b.company_id.name, 'Riverbank College')
        with self.assertRaises(AccessError):
            self.a.write({'company_id': self.cb.id})
        with self.assertRaises(AccessError):
            self._open(self.ca).create({'company_id': self.cb.id})

    def test_22_repeat(self):
        for profile in (self.b, self.a) * 3:
            self.assertEqual(self._open(profile.company_id).short_name, profile.short_name)

    def _denied(self, user):
        profile = self.a.with_user(user).with_context(allowed_company_ids=[user.company_id.id])
        for attempt in (lambda: profile.write({'header_text': 'X'}), lambda: profile.create({}),
                        lambda: profile.read(['code']), profile.action_preview, lambda: self._render(profile)):
            with self.assertRaises(AccessError):
                attempt()

    def test_23_internal(self):
        self._denied(self.staff)

    def test_24_portal(self):
        self._denied(self.portal)

    def test_25_public(self):
        self._denied(self.env.ref('base.public_user'))

    def test_26_rpc(self):
        inactive = self._open(self.ca).with_context(allowed_company_ids=[self.cb.id, self.ca.id])
        with self.assertRaises(AccessError):
            inactive.write({'name': 'Other'})
        with self.assertRaises(AccessError):
            inactive.action_preview()
        with self.assertRaises(AccessError):
            self._open(self.ca).unlink()

    def test_27_ordinary(self):
        ordinary = self.env['res.company'].create({'name': 'Ordinary Company'})
        ordinary.phone = '123'
        self.assertFalse(self.env['gt.cu.institution'].search([('company_id', '=', ordinary.id)]))
        self.assertEqual(ordinary.phone, '123')
