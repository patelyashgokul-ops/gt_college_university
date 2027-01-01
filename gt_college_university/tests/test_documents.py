from datetime import date
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes

from .test_reexam import ReexamCase


class TestDocuments(ReexamCase):
    def setUp(self):
        super().setUp()
        self.original()
        self.wizards = self.s.env['gt.cu.record.issue.wizard']
        self.documents = self.e.env['gt.cu.academic.document']
        self.renderer = self.enterContext(patch.object(type(self.wizards), '_render',
            return_value=BinaryBytes(b'%PDF-original', filename='test.pdf')))

    def document_wizard(self, kind, **kw):
        if kind == 'semester':
            return self.wizards.create(dict(kind=kind, release_id=self.first.id))
        return self.wizards.with_user(self.reg).create(dict(kind=kind, enrollment_id=self.e.id, **kw))

    def test_t18_t24_t71_t106_t120(self):
        w = self.document_wizard('semester')
        w.action_preview()
        self.assertFalse(self.documents._released(self.student))
        with self.assertRaises(AccessError):
            w.with_user(self.actor).action_issue()
        d = self.documents.browse(w.action_issue()['res_id'])
        self.assertEqual(d.snapshot['terms'][0]['summary']['gpa'], '6.40')
        self.assertEqual(w.action_issue()['res_id'], d.id)
        with self.assertRaises(AccessError):
            d.with_user(self.officer).write({'version': 3})
        with self.assertRaises(AccessError):
            d.with_user(self.actor).read(['pdf'])
        r = self.signup(self.session())
        self.mark(r.entry_id, 53)
        self.first = self.release(r.entry_id.form_id)
        with self.assertRaises(ValidationError):
            w.action_issue()
        self.renderer.return_value = BinaryBytes(b'%PDF-updated', filename='test.pdf')
        new = self.documents.browse(self.document_wizard('semester').action_issue()['res_id'])
        self.assertEqual((new.prior_id, new.version), (d, 2))
        self.assertEqual(d.pdf.content, b'%PDF-original')
        self.assertEqual(new.pdf.content, b'%PDF-updated')
        self.assertEqual(self.documents._released(self.student), new)
        for mode, expected in [('all', ['F', 'B']), ('effective', ['B'])]:
            w = self.document_wizard('transcript', mode=mode)
            doc = self.documents.browse(w.action_issue()['res_id'])
            rows = doc.snapshot['terms'][0]['lines']
            self.assertEqual([x['grade'] for x in rows if x['code'] == 'MAT101'], expected)
            self.assertEqual(sum(float(x['credits']) for x in rows), 20)
            self.assertEqual(doc.snapshot['cumulative']['gpa'], '7.60')
        self.assertEqual(len(self.documents._released(self.student)), 2)

    def test_t69_t70_t72_t119(self):
        for kind in ('transcript', 'consolidated'):
            with self.assertRaises(ValidationError):
                self.document_wizard(kind, final=True, mode='effective').action_issue()
        for kind in ('certificate', 'card'):
            w = self.document_wizard(kind, purpose='Enrollment verification')
            with self.assertRaises(ValidationError):
                w.action_issue()
            year = self.e.term_ids.semester_id.year_id
            w.write(dict(year_id=year.id, valid_until=year.end_date))
            self.assertEqual(w.action_issue(), w.action_issue())
            w.valid_until = date(2025, 1, 1)
            with self.assertRaises(ValidationError):
                w.action_issue()
        self.assertEqual(len(self.documents._released(self.student)), 2)
