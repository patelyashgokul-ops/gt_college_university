from io import BytesIO

from PIL import Image

from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes

from .test_duplicate_review import IdentityCase


class TestProcessing(IdentityCase):

    def setUp(self):
        super().setUp()
        self.intake.write(dict(minimum_percentage='35'))

    def ready(self, **kw):
        app = self.candidate(**kw)
        app._check_identity('REG-100')
        return app

    def test_t02_cutoff_and_approval(self):
        a = self.ready(marks='175')
        self.assertEqual(a.processing_status, 'pending')
        with self.assertRaises(ValidationError):
            self.confirm(a.action_reject(), reason='No evidence')
        a.action_approve()
        stamp = a.approved_at
        a.action_approve()
        self.assertEqual(a.approved_at, stamp)
        self.assertEqual(a.processing_status, 'eligible')
        self.assertEqual(a.decision_ids.outcome, 'approved')
        self.assertEqual(a.decision_ids.actor_id, self.officer)
        self.assertEqual(a.decision_ids.minimum, '35.00')
        with self.assertRaises(ValidationError):
            self.intake.write(dict(minimum_percentage='36'))
        with self.assertRaises(ValidationError):
            a.action_reject()
        self.intake.with_user(self.officer).action_rank()
        self.assertEqual((a.state, a.processing_status, a.rank), ('waitlisted', 'eligible', 1))
        a.action_approve()
        self.assertEqual(len(a.decision_ids), 1)

    def test_reject_unrounded(self):
        a = self.ready(marks='3499.99', maximum='10000')
        self.assertEqual(a.score, 35)
        with self.assertRaises(ValidationError):
            a.action_approve()
        with self.assertRaises(ValidationError):
            self.confirm(a.action_reject(), reason='  ')
        self.confirm(a.action_reject(), reason='Private review note')
        self.assertEqual(a.processing_status, 'rejected')
        self.assertNotIn('Private', a.public_outcome)
        self.assertIn('35.00%', a.public_outcome)
        a._final_decision(False, 'Retry')
        self.assertEqual(a.decision_ids.reason, 'Private review note')
        with self.assertRaises(ValidationError):
            a.action_approve()
        with self.assertRaises(ValidationError):
            self.intake.with_user(self.officer).action_rank()

    def test_t115_return_replace_approve_once(self):
        a = self.candidate(verify=False)
        proof = a.document_ids.filtered(lambda d: d.kind == 'identity_proof')
        for d in a.document_ids - proof:
            d.action_verify()
        self.confirm(a.action_return_for_correction(), document_id=proof.id,
                     correction='unreadable', reason='Private note about reverse side')
        self.assertEqual((a.processing_status, a.decision_ids.outcome), ('returned', 'returned'))
        with self.assertRaises(ValidationError):
            a.action_approve()
        stream = BytesIO()
        Image.new('RGB', (32, 32), 'red').save(stream, 'PNG')
        proof._replace(BinaryBytes(stream.getvalue(), 'proof.png'))
        self.assertEqual(a.processing_status, 'pending')
        a.document_ids.filtered(lambda d: d.previous_id == proof).action_verify()
        a._check_identity('NEW-115')
        a.action_approve()
        a.action_approve()
        self.assertEqual(a.decision_ids.mapped('outcome'), ['approved', 'returned'])
        self.assertEqual(a.processing_status, 'eligible')
        self.assertIn('Private note', proof.reason)
        self.assertNotIn('Private', a.public_outcome)

    def test_t32_missing_proof_and_identity(self):
        a = self.candidate(verify=False)
        with self.assertRaisesRegex(ValidationError, 'Verify all'):
            a.action_approve()
        with self.assertRaises(ValidationError):
            self.confirm(a.action_reject(), reason='No proof')
        for doc in a.document_ids:
            doc.action_verify()
        with self.assertRaisesRegex(ValidationError, 'Resolve identity'):
            a.action_approve()
        self.assertFalse(a.decision_ids)

    def test_t33_separate_and_return(self):
        a, b = self.candidate(), self.candidate(verify=False)
        a._check_identity('ID-301')
        with self.assertRaises(ValidationError):
            a.action_approve()
        proof = b.document_ids.filtered(lambda d: d.kind == 'identity_proof')
        with self.assertRaises(ValidationError):
            self.confirm(a.action_return_for_correction(), document_id=proof.id, correction='wrong', reason='Wrong')
        self.confirm(b.action_return_for_correction(), document_id=proof.id, correction='unreadable', reason='Blurred')
        a.match_ids._resolve('distinct', 'Independent register evidence')
        a.action_approve()
        self.assertEqual((a.processing_status,b.processing_status), ('eligible','returned'))
        self.intake.with_user(self.officer).action_rank()
        self.assertEqual((a.rank,b.rank), (1,0))

    def test_duplicate_rejection(self):
        a = self.ready()
        b = self.candidate()
        b._check_identity('REG-100')
        b.match_ids._resolve('linked', 'Confirmed same register entry')
        with self.assertRaises(ValidationError):
            b.action_approve()
        self.confirm(b.action_reject(), reason='Duplicate of ' + a.name)
        self.assertNotIn(a.name, b.public_outcome)
        self.assertEqual(b.processing_status, 'rejected')
        self.assertEqual(a.processing_status, 'pending')

    def test_cancelled(self):
        a = self.ready()
        reg = a.with_user(self.reg)
        reg.write({'reason':'Applicant withdrew'})
        reg.action_withdraw()
        self.assertEqual(a.processing_status, 'cancelled')
        self.assertIn('withdrawn', a.public_outcome)
        self.assertEqual(a.decision_ids.outcome, 'cancelled')
        with self.assertRaises(ValidationError):
            a.action_approve()

    def test_threshold_and_rights(self):
        for value in ('-1', 'NaN', '100.01', '1.234', ''):
            with self.assertRaises(ValidationError):
                self.intake.write(dict(minimum_percentage=value))
        with self.assertRaises(AccessError):
            self.intake.with_user(self.officer).write(dict(minimum_percentage='1'))
        a = self.ready()
        self.intake._put(minimum_percentage=False)
        with self.assertRaisesRegex(ValidationError, 'Registrar'):
            a.action_approve()
        self.intake.write(dict(minimum_percentage='35'))
        for user in (self.reg, self.admin, self.env.ref('base.public_user')):
            with self.assertRaises(AccessError):
                a.with_user(user).action_approve()
        with self.assertRaises(AccessError):
            a.with_context(allowed_company_ids=self.ids_ab[::-1]).action_approve()
        with self.assertRaises(AccessError):
            a.write(dict(approved_at=False))
        a.action_approve()
        event = a.decision_ids
        with self.assertRaises(AccessError):
            event.write(dict(reason='Edited'))
        with self.assertRaises(AccessError):
            event.unlink()
        self.grant._revoke('Changed')
        with self.assertRaises(AccessError):
            event.read(['reason'])
