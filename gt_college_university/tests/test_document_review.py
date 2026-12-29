from io import BytesIO
from unittest.mock import patch

from PIL import Image

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import new_test_user
from odoo.tools.binary import BinaryBytes

from .test_academic import AcademicCase, application_data


class TestDocumentReview(AcademicCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.intake = cls.sessions.env['gt.cu.intake'].create(dict(
            name='Review', code='REV', capacity=20, program_id=cls.program.id,
            session_id=cls.session.id, cohort='2026', version='1', start_date='2026-05-01', end_date='2026-06-30'))
        cls.intake.action_activate()
        cls.intake.action_enable_online()
        cls.grant = cls.grants.create(dict(user_id=cls.officer.id, role='admissions', intake_id=cls.intake.id))
        cls.apps = cls.intake.with_user(cls.officer).env['gt.cu.application']
        cls.site = cls.env['website'].search([], limit=1)
        cls.site.company_id = cls.year.company_id
        cls.raj = new_test_user(cls.env, login='p19_raj', groups='base.group_portal',
                                company_id=cls.ids_ab[0], company_ids=[(6, 0, cls.ids_ab[:1])])
        vals = application_data(cls.intake, cls.raj.partner_id)
        cls.data = {k: v for k, v in vals.items() if not k.endswith('_id')}
        with patch.object(fields.Datetime, 'now', return_value=cls.session.opens_at):
            rid = cls.apps.with_user(cls.raj)._apply_online(cls.site, cls.intake.id, cls.data, submit=True)
        cls.app = cls.apps.browse(rid)
        cls.proof = cls.app.document_ids.filtered(lambda d: d.kind == 'identity_proof')
        stream = BytesIO()
        Image.new('RGB', (40, 40), 'green').save(stream, 'PNG')
        cls.new = BinaryBytes(stream.getvalue(), 'clear.png')

    def wizard(self, doc, operation, **kw):
        action = doc.action_request_correction() if operation == 'return' else doc.action_upload()
        return doc.env[action['res_model']].with_context(**action['context']).create(kw)

    def test_t115_return_replace(self):
        p, app = self.proof, self.app
        ref = app.name
        original = app.identity_proof.content
        self.wizard(p, 'return', correction='unreadable', reason='Number is blurred').action_confirm()
        self.assertEqual(app.state, 'returned')
        with self.assertRaises(ValidationError):
            p.action_verify()
        self.wizard(p, 'upload', replacement=self.new).action_confirm()
        self.assertEqual((app.name, app.state, app.identity_proof.content), (ref, 'submitted', self.new.content))
        self.assertEqual((p.current, p.reason, p.content.content), (False, 'Number is blurred', original))
        new = app.document_ids.filtered(lambda d: d.previous_id == p)
        self.assertEqual((new.revision, new.status), (2, 'pending'))
        new.action_verify()
        self.assertEqual(new.reviewed_by, self.officer)
        self.assertEqual(len(app.document_ids), 4)
        with self.assertRaises(ValidationError):
            p.action_verify()
        with self.assertRaises(ValidationError):
            p._replace(self.new)

    def test_t02_verification_only(self):
        app = self.app
        self.assertEqual(len(app.document_ids), 3)
        self.assertFalse(app.documents_verified)
        with self.assertRaises(ValidationError):
            app.action_verify()
        for d in app.document_ids:
            d.action_verify()
            stamp = d.reviewed_at
            d.action_verify()
            self.assertEqual(d.reviewed_at, stamp)
        self.assertTrue(app.documents_verified)
        self.assertEqual(app.action_verify()['domain'], [('application_id', '=', app.id)])
        self.assertEqual(app.state, 'submitted')
        self.assertFalse(self.intake._applications(['verified', 'waitlisted']))
        with self.assertRaises(ValidationError):
            self.proof._return_file('wrong', 'Already verified')

    def test_bad_files_and_reason(self):
        p = self.proof
        for code, reason in [('wrong', '   '), (False, 'unclear')]:
            with self.assertRaises(ValidationError):
                p._return_file(code, reason)
        p._return_file('unreadable', 'Unreadable image')
        for value in (False, p.content, BinaryBytes(b'not a file'), BinaryBytes(b'x' * 5242881)):
            with self.assertRaises(ValidationError):
                p._replace(value)
        self.assertEqual((p.current, self.app.state, len(self.app.document_ids)), (True, 'returned', 3))

    def test_multiple_corrections(self):
        marksheet = self.app.document_ids.filtered(lambda d: d.kind == 'evidence')
        for doc in (self.proof, marksheet):
            doc._return_file('wrong', 'Wrong file')
        self.proof._replace(self.new)
        self.assertEqual(self.app.state, 'returned')
        marksheet._replace(self.new)
        self.assertEqual(self.app.state, 'submitted')
        self.assertEqual(len(self.app.document_ids.filtered('current')), 3)

    def test_account_and_replay(self):
        p = self.proof
        p._return_file('incomplete', 'Missing reverse side')
        portal = self.apps.with_user(self.raj)
        self.assertEqual(portal._apply_online(self.site, self.intake.id, self.data, submit=True), self.app.id)
        self.assertEqual(self.app.state, 'returned')
        own = portal._owned_applications(self.site)
        own.document_ids.filtered(lambda d: d.id == p.id)._replace(self.new)
        latest = self.app.document_ids.filtered(lambda d: d.previous_id == p)
        self.assertEqual(latest.uploaded_by, self.raj)
        self.assertEqual(self.app.state, 'submitted')
        self.assertFalse(self.app.documents_verified)

    def test_protection(self):
        p = self.proof
        for user in (self.raj, self.site.user_id, self.reg, self.admin):
            with self.assertRaises(AccessError):
                p.with_user(user).read(['content'])
            with self.assertRaises(AccessError):
                p.with_user(user).action_verify()
        with self.assertRaises(AccessError):
            p.write({'status': 'verified'})
        with self.assertRaises(AccessError):
            p.unlink()
        with self.assertRaises(AccessError):
            p.create({'kind': 'photo'})
        with self.assertRaises(AccessError):
            p.with_context(allowed_company_ids=self.ids_ab[::-1]).action_verify()
        self.grant._revoke('Officer changed')
        with self.assertRaises(AccessError):
            p.action_verify()

    def test_t33_similar_people(self):
        other = self.env['res.partner'].create(dict(name=self.raj.partner_id.name, phone=self.data['phone']))
        with patch.object(fields.Datetime, 'now', return_value=self.session.opens_at):
            app = self.apps.create(dict(self.data, partner_id=other.id, intake_id=self.intake.id))
            app.action_submit()
        self.proof._return_file('wrong', 'Review identity')
        for doc in app.document_ids:
            doc.action_verify()
        self.assertTrue(app.documents_verified)
        self.assertFalse(self.app.documents_verified)
        self.assertEqual(self.app.state, 'returned')
        self.assertNotEqual(app.partner_id, self.app.partner_id)
