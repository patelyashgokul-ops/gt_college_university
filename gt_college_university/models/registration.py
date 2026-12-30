from odoo import fields, models
from .foundation import link, require


class Intake(models.Model):
    _inherit = 'gt.cu.intake'
    curriculum_ids = fields.Many2many('gt.cu.curriculum.line', readonly=True, check_company=True)

    def action_activate(self):
        self._authorize('registrar')
        self._lock()
        self.program_id._lock()
        lines = self.env['gt.cu.curriculum.line'].search([
            ('program_id', '=', self.program_id.id), ('version', '=', self.version), ('state', '=', 'active')])
        require(lines, 'Activate the curriculum for this program and version first.')
        for line in lines:
            if line.prerequisite_id:
                require(lines.filtered(lambda x: x.semester < line.semester and x.subject_id == line.prerequisite_id),
                        'A prerequisite must appear in an earlier semester.')
            if line.elective_group:
                group = lines.filtered(lambda x: x.semester == line.semester and x.elective_group == line.elective_group)
                require(all(x.allowed_count == line.allowed_count <= len(group) for x in group),
                        'Use a consistent, achievable elective count.')
        self._put(curriculum_ids=[fields.Command.set(lines.ids)])
        return super().action_activate()


class Line(models.Model):
    _inherit = 'gt.cu.curriculum.line'

    approved_name = fields.Char(readonly=True)
    approved_credits = fields.Integer(readonly=True)

    def action_activate(self):
        self._authorize('registrar')
        self._lock()
        self.program_id._lock()
        subject = self.subject_id
        subject._lock()
        require(subject.credits.is_integer() and subject.credits > 0,
                self.env._("This legacy curriculum supports positive whole credits only."))
        require(self.semester <= self.program_id.total_semesters,
                self.env._("The semester exceeds this program's total semesters."))
        require(not self.env['gt.cu.intake'].with_context(active_test=False).search_count([
            ('program_id', '=', self.program_id.id), ('version', '=', self.version), ('state', '=', 'active')]),
            'This curriculum has an activated intake. Create a new version.')
        result = super().action_activate()
        self._put(approved_name=subject.name, approved_credits=int(subject.credits))
        return result


class Student(models.Model):
    _inherit = 'gt.cu.enrollment'
    registration_ids = fields.One2many('gt.cu.registration', 'enrollment_id', readonly=True,
                                       groups='gt_college_university.group_registrar')


class Registration(models.Model):
    _name = 'gt.cu.registration'
    _inherit = 'gt.cu.record'
    _description = 'Academic registration'
    name = fields.Char()
    enrollment_id = link('enrollment')
    line_id = link('curriculum.line', required=False)
    term_id = link('term', required=False)
    credits = fields.Float(digits=(14, 2))
    snapshot = fields.Json()
    state = fields.Selection([('confirmed', 'Confirmed'), ('withdrawn', 'Withdrawn')], default='confirmed')
    _once = models.Constraint('UNIQUE(enrollment_id,line_id)', 'Subject already registered.')

    def _can_withdraw(self):
        return True


class Selection(models.Model):
    _name = 'gt.cu.selection'
    _inherit = 'gt.cu.record'
    _description = 'Class roster'
    _rec_name = 'partner_id'
    _editable = 'reason'
    registration_id = link('registration', groups='gt_college_university.group_registrar,gt_college_university.group_examiner')
    partner_id = fields.Many2one('res.partner', check_company=True, ondelete='restrict')
    offering_id = link('offering')
    reason = fields.Char()
    state = fields.Selection([('confirmed', 'Confirmed'), ('withdrawn', 'Withdrawn')], default='confirmed')

    def _before_edit(self, vals):
        require(all(r.state == 'confirmed' for r in self), 'Withdrawn selection is final.')

    def action_withdraw(self):
        self._authorize('registrar')
        reg = self.registration_id
        reg.enrollment_id._lock()
        self.offering_id._lock()
        reg._lock()
        self._lock()
        require(self.state == 'confirmed' and reg._can_withdraw(), 'Cannot withdraw after a charge or sitting.')
        self._audit(self.reason, 'confirmed', 'withdrawn')
        self._put(state='withdrawn')
        reg._put(state='withdrawn')


class SelectionWizard(models.TransientModel):
    _name = 'gt.cu.selection.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Confirm semester subjects'
    enrollment_id = link('enrollment')
    term_id = link('term')
    semester = fields.Integer(required=True, default=1)
    offering_ids = fields.Many2many('gt.cu.offering', required=True, check_company=True)

    def _passed(self, subject):
        return False

    def _policy(self):
        return {}

    def action_confirm(self):
        self._check()
        student, term, offers = self.enrollment_id, self.term_id, self.offering_ids
        student._authorize('registrar')
        student._lock()
        student._require_active()
        require(not self.env['gt.cu.allocation'].sudo().with_context(active_test=False).search_count([
            ('semester_id', 'in', student.term_ids.semester_id.filtered(lambda s: s.number == self.semester).ids),
            ('confirmed_on', '!=', False)], limit=1), 'Use Subject Registration for allocated semesters.')
        offers.check_access('read')
        offers._lock()
        require(term._is_open() and offers, 'Choose an active student and an open term.')
        curriculum = student.application_id.intake_id.with_context(active_test=False).curriculum_ids
        lines = curriculum.filtered(lambda x: x.semester == self.semester)
        existing = student.registration_ids.filtered(lambda r: r.state == 'confirmed' and r.term_id == term)
        picked = offers.line_id
        require(len(picked) == len(offers) and not picked & existing.line_id, 'Choose each subject once.')
        chosen = picked | existing.line_id
        required = lines.filtered(lambda x: not x.elective_group)
        require(chosen <= lines and required <= chosen, 'Select all required subjects in the correct semester.')
        groups = {x.elective_group: x.allowed_count for x in lines if x.elective_group}
        for group, count in groups.items():
            require(len(chosen.filtered(lambda x: x.elective_group == group)) == count,
                    f'Choose exactly {count} electives for {group}.')
        require(sum(x.approved_credits for x in chosen) <= term.credit_limit, 'Term credit limit exceeded.')
        for offer in offers:
            line = offer.line_id
            require(offer.active and offer.state == 'active' and offer.term_id == term, 'Choose an active offering for this term.')
            require(not line.prerequisite_id or self._passed(line.prerequisite_id), 'A published prerequisite pass is missing.')
            require(self.env['gt.cu.selection'].search_count([
                ('offering_id', '=', offer.id), ('state', '=', 'confirmed')]) < offer.capacity,
                'No seats left in '+offer.name)
            old = student.registration_ids.filtered(lambda r: r.line_id == line)
            require(not old or old.state == 'withdrawn', 'This subject is already registered.')
        snapshot = dict(version=student.version, semester=self.semester, required=required.ids,
                        electives=groups, limit=term.credit_limit, selected=chosen.ids)
        for offer in offers:
            line = offer.line_id
            reg = student.registration_ids.filtered(lambda r: r.line_id == line)
            vals = dict(name=f'{student.name} / {line.subject_id.code}', enrollment_id=student.id,
                        term_id=term.id, line_id=line.id, credits=line.approved_credits,
                        snapshot=snapshot, state='confirmed', **self._policy())
            if reg:
                reg._put(**vals)
            else:
                reg = student._new('registration', **vals)
            sel = student._new('selection', registration_id=reg.id, partner_id=student.partner_id.id,
                               offering_id=offer.id)
            sel._audit('Semester selection', False, reg.id)
        return student._open()

