from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook

from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes

from .test_duplicate_review import IdentityCase


class TestStudentImport(IdentityCase):
    def setUp(self):
        super().setUp()
        self.batch = self.admission_batch(self.session).with_user(self.reg)
        self.wizards = self.batch.env['gt.cu.student.import.wizard']
        self.students = self.batch.env['gt.cu.student']
        self.template = self.wizards.create({}).template.content

    def row(self, n):
        return [f'000{n}', f'PROOF-{n}', f'નીલા {n}', '2004-01-02', f'profile{n}@test.example',
                f'012345678{n}', self.program.code, self.batch.code, '1']

    def preview(self, *rows):
        book = load_workbook(BytesIO(self.template))
        for values in rows:
            book.active.append(values)
        output = BytesIO()
        book.save(output)
        wizard = self.wizards.create(dict(batch_id=self.batch.id,
                                         upload=BinaryBytes(output.getvalue(), filename='test.xlsx')))
        action = wizard.action_validate()
        self.assertFalse(wizard.upload)
        return wizard.env[action['res_model']].browse(action['res_id'])

    def test_t39_import_retry(self):
        a, b, c = map(self.row, (1, 2, 3))
        wrong = c.copy()
        wrong[7] = 'OTHER'
        first = self.preview(a, b, a, wrong)
        self.assertEqual(first.row_ids.mapped('number'), [2, 3, 4, 5])
        self.assertEqual((first.ready, first.rejected), (2, 2))
        self.assertIn('Unknown batch', first.row_ids[-1].reason)
        self.assertFalse(self.students.search([]))
        first.action_import()
        self.assertEqual(first.created, 2)
        original = first.row_ids[0].student_id
        self.assertEqual((original.import_source, original.partner_id.name, original.phone),
                         ('0001', a[2], a[5]))
        self.assertEqual(str(original.birth_date), a[3])
        self.assertEqual(original.import_semester_id.batch_id, self.batch)
        a[2] = 'Changed'
        second = self.preview(c, a, b, a)
        second.action_import()
        self.assertEqual((second.created, second.prior, second.rejected), (1, 2, 1))
        self.assertEqual(second.row_ids[1].student_id, original)
        self.assertEqual(original.partner_id.name, self.row(1)[2])
        self.assertEqual(self.preview(b, a, c).prior, 3)
        self.assertEqual(self.students.search_count([]), 3)
        self.assertFalse(self.students.search([]).enrollment_ids)
        with self.assertRaises(ValidationError):
            first.action_import()

    def test_t39_invalid_and_access(self):
        with self.assertRaises(ValidationError):
            self.preview()
        with self.assertRaises(AccessError):
            self.wizards.with_user(self.officer).create({})
        rows = [self.row(i) for i in range(1, 7)]
        for row, (pos, value) in zip(rows, [(0, 1), (2, ''), (3, '2000'), (6, 'unknown'), (8, '42'), (4, '=1')]):
            row[pos] = value
        run = self.preview(*rows)
        self.assertEqual(run.rejected, 6)
        with self.assertRaises(AccessError):
            run.with_user(self.officer).action_import()
        with self.assertRaises(AccessError):
            run.row_ids[0].write({'state': 'ready'})
        with self.assertRaises(ValidationError):
            run.action_import()
        wrong = self.wizards.with_context(allowed_company_ids=self.ids_ab[::-1])
        with self.assertRaises((ValidationError, AccessError)):
            wrong.create(dict(company_id=self.batch.company_id.id, batch_id=self.batch.id,
                              upload=BinaryBytes(self.template, filename='empty.xlsx'))).action_validate()

    def test_t39_ambiguity_and_recheck(self):
        a, b = self.row(1), self.row(2)
        b[1] = a[1]
        self.assertEqual(self.preview(a, b).rejected, 2)
        b = self.row(2)
        b[0] = a[0]
        self.assertEqual(self.preview(b, a).rejected, 2)
        first, stale = self.preview(a), self.preview(a)
        first.action_import()
        stale.action_import()
        self.assertEqual((stale.prior, stale.created), (1, 0))
        a[0] = 'NEW'
        self.assertEqual(self.preview(a).rejected, 1)
        b = self.row(3)
        b[4] = a[4].upper()
        self.assertEqual(self.preview(b).rejected, 1)

    def test_t39_rollback(self):
        run = self.preview(self.row(1), self.row(2))
        model = type(run.row_ids)
        create = model._create_profile

        def fail(row, term):
            if row.number == 3:
                raise ValidationError('Interrupted')
            create(row, term)

        with patch.object(model, '_create_profile', fail), self.assertRaisesRegex(ValidationError, 'Interrupted'):
            run.action_import()
        self.assertFalse(self.students.search([]))
        self.assertEqual(run.ready, 2)

    def test_t73_import_company(self):
        run = self.preview(self.row(1))
        foreign = run.with_context(allowed_company_ids=[self.ids_ab[1]])
        self.assertFalse(foreign.search([('id', '=', run.id)]))
        with self.assertRaises(AccessError):
            foreign.action_import()
        with self.assertRaises(AccessError):
            run.row_ids.with_user(self.officer).read(['email'])
        with self.assertRaises(AccessError):
            run.row_ids.read(['person_key'])
        self.assertEqual(run.ready, 1)
