import ast
from pathlib import Path

from lxml import etree

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user


MODULE = 'gt_college_university'
ROOT = Path(__file__).resolve().parents[1]


class TestFoundation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sunrise, cls.riverbank = cls.env['res.company'].create([
            {'name': 'Sunrise College of Commerce & Technology'},
            {'name': 'Riverbank College'},
        ])
        cls.admin = new_test_user(
            cls.env, login='cu_foundation_admin', groups='base.group_system',
            company_id=cls.sunrise.id, company_ids=[(6, 0, [cls.sunrise.id, cls.riverbank.id])],
        )
        cls.staff = new_test_user(cls.env, login='cu_foundation_staff')
        cls.portal = new_test_user(cls.env, login='cu_foundation_portal', groups='base.group_portal')
        cls.menu = cls.env.ref(f'{MODULE}.menu_institution')
        cls.view = cls.env.ref(f'{MODULE}.view_institution_form')

    def _open(self, user, *companies):
        companies_model = self.env['res.company'].with_user(user).with_context(
            allowed_company_ids=[company.id for company in companies],
        )
        action = companies_model.get_college_institution_view()
        profile = companies_model.env['gt.cu.institution'].browse(action['resId'])
        self.assertEqual(profile.company_id, companies_model.env.company)
        return action

    def test_installed_dependencies(self):
        module = self.env['ir.module.module'].search([('name', '=', MODULE)])
        self.assertEqual(module.state, 'installed')
        self.assertEqual(module.category_id.name, 'Education and Training')
        self.assertEqual(set(module.dependencies_id.mapped('name')),
                         {'base', 'web', 'account', 'mail', 'base_report_wkhtmltox', 'website'})
        self.assertEqual(set(module.dependencies_id.mapped('state')), {'installed'})

    def test_navigation(self):
        root = self.env.ref(f'{MODULE}.college')
        self.assertFalse(root.parent_id)
        self.assertEqual(root.name, 'College & University')
        self.assertEqual(self.menu.parent_id, self.env.ref(f'{MODULE}.menu6'))
        self.assertEqual(self.menu.parent_id.parent_id, root)
        self.assertEqual(self.menu.action, self.env.ref(f'{MODULE}.action_institution'))
        self.assertEqual(self.menu.action.tag, f'{MODULE}.institution')
        self.assertIn(self.menu.id, self.menu.with_user(self.admin)._visible_menu_ids())

    def test_unique_navigation(self):
        for menu in (self.menu, self.menu.parent_id, self.menu.parent_id.parent_id):
            self.assertEqual(menu.search_count([
                ('name', '=', menu.name), ('parent_id', '=', menu.parent_id.id),
            ]), 1)
        self.assertEqual(self.env['ir.actions.client'].search_count([
            ('tag', '=', f'{MODULE}.institution'),
        ]), 1)

    def test_admin_form(self):
        target = self._open(self.admin, self.sunrise)
        self.assertEqual(target['viewId'], self.view.id)
        # An unbound Owl expression would silently open a blank company form.
        template = etree.parse(str(ROOT / 'static/src/xml/institution.xml'))
        embedded, = template.xpath('//t[@t-name="gt_college_university.Institution"]/View')
        for key in ('viewId', 'resId'):
            self.assertEqual(embedded.get(key), f'this.institution.{key}')
        self.assertIsNone(embedded.get('readonly'))
        self.assertEqual(embedded.get('loadActionMenus'), 'false')
        companies = self.env['res.company'].with_user(self.admin).with_context(
            allowed_company_ids=[self.sunrise.id])
        arch = etree.fromstring(companies.env['gt.cu.institution'].get_view(target['viewId'], 'form')['arch'])
        for op in ('create', 'delete', 'duplicate'):
            self.assertEqual(arch.get(op), '0')
        self.assertNotEqual(arch.get('edit'), '0')
        self.assertTrue({'name', 'logo', 'street', 'street2', 'city', 'state_id', 'country_id',
                         'zip', 'phone', 'email', 'website', 'currency_id', 'code', 'status'}
                        <= set(arch.xpath('//sheet//field/@name')))
        self.assertNotEqual(companies.get_view(view_type='form')['id'], self.view.id)

    def _assert_denied(self, user):
        menus = self.menu.with_user(user)
        if user.share:
            with self.assertRaises(AccessError):
                menus._visible_menu_ids()
        else:
            self.assertNotIn(self.menu.id, menus._visible_menu_ids())
        with self.assertRaises(AccessError):
            self._open(user)
        with self.assertRaises(AccessError):
            self.view.with_user(user)._check_view_access()

    def test_staff_denied(self):
        self._assert_denied(self.staff)

    def test_portal_denied(self):
        self._assert_denied(self.portal)

    def test_public_denied(self):
        self._assert_denied(self.env.ref('base.public_user'))

    def test_active_company(self):
        self._open(self.admin)
        self._open(self.admin, self.riverbank)

    def test_switch_company(self):
        for first, second in ((self.sunrise, self.riverbank), (self.riverbank, self.sunrise)):
            self._open(self.admin, first, second)

    def test_unauthorized_company(self):
        foreign = self.env.ref('base.main_company')
        self.assertNotIn(foreign, self.admin.company_ids)
        with self.assertRaises(AccessError):
            self._open(self.admin, foreign)
        with self.assertRaises(AccessError):
            self._open(self.admin, self.sunrise, foreign)

    def test_manifest(self):
        path = ROOT / '__manifest__.py'
        self.assertEqual(list(ROOT.rglob('__manifest__.py')), [path])
        manifest = ast.literal_eval(path.read_text(encoding='utf-8'))
        self.assertTrue(manifest['application'] and manifest['installable'])
        self.assertFalse(manifest['auto_install'])
        for entry in manifest['data'] + manifest['images']:
            self.assertTrue((ROOT / entry).is_file(), entry)
        for assets in manifest['assets'].values():
            for entry in assets:
                self.assertTrue(entry.startswith(MODULE + '/'))
                self.assertTrue((ROOT.parent / entry).is_file(), entry)
