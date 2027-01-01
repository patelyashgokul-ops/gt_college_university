from odoo import fields, models, api
from .foundation import link, require, PREFIX


class Award(models.Model):
    _name = 'gt.cu.credit.award'
    _inherit = 'gt.cu.record'
    _description = 'Credit award'
    _rec_name = 'registration_id'
    registration_id = link('registration')
    revision_id = link('result.revision', required=False)
    credits = fields.Float(digits=(14, 2))
    earned = fields.Boolean()
    _one = models.Constraint('UNIQUE(registration_id)', 'One award per registration.')


class Enrollment(models.Model):
    _inherit = 'gt.cu.enrollment'
    earned_credits = fields.Float(digits=(14, 2), compute='_totals', groups=PREFIX+'registrar,'+PREFIX+'examiner')
    backlogs = fields.Integer(compute='_totals', groups=PREFIX+'registrar,'+PREFIX+'examiner')

    @api.depends('registration_ids.backlog', 'registration_ids.award_ids.earned', 'registration_ids.award_ids.credits')
    def _totals(self):
        for student in self:
            regs = student.sudo().registration_ids
            if not self.env.su:
                regs = regs.with_env(self.env)._filtered_access('read')
            student.earned_credits = sum(regs.award_ids.filtered('earned').mapped('credits'))
            student.backlogs = len(regs.filtered('backlog'))


class Registration(models.Model):
    _inherit = 'gt.cu.registration'
    backlog = fields.Boolean()
    award_ids = fields.One2many('gt.cu.credit.award', 'registration_id')

    def _effective(self):
        if self.student_term_id:
            return self.effective_id
        return self.attempt_ids.sorted('number').current_id.filtered(lambda rev: rev.state == 'published')

    def _rebuild(self):
        self._lock()
        outcomes = self._effective()
        first = outcomes.filtered('passed')[:1]
        award = self.award_ids
        if award and award.earned and not first:
            dependent = self.enrollment_id.sudo().registration_ids.filtered(
                lambda r: r.line_id.prerequisite_id == self.line_id.subject_id and r.state == 'confirmed')
            require(not dependent, 'Review dependent registrations before removing this pass.')
        if first and not award:
            award = self._new('credit.award', registration_id=self.id, credits=self.credits)
        if award and award.revision_id != first:
            award._audit('Effective pass changed', award.revision_id.id, first.id)
            award._put(revision_id=first.id, earned=bool(first))
        backlog = bool(outcomes and not first)
        if self.backlog != backlog:
            self._audit('Backlog changed', self.backlog, backlog)
            self._put(backlog=backlog)


class SelectionWizard(models.TransientModel):
    _inherit = 'gt.cu.selection.wizard'

    def _passed(self, subject):
        return bool(self.enrollment_id.registration_ids.filtered(
            lambda r: r.line_id.subject_id == subject and r.award_ids.earned))


class RepeatWizard(models.TransientModel):
    _name = 'gt.cu.repeat.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Schedule a repeat'
    registration_id = link('registration', domain=[('backlog', '=', True)])
    exam_id = link('exam')

    def action_schedule(self):
        self._check()
        reg = self.registration_id
        reg._authorize('examiner')
        reg.enrollment_id._lock()
        reg.enrollment_id._require_active()
        self.exam_id.offering_id._lock()
        reg._lock()
        attempts = reg.attempt_ids.sorted('number')
        require(reg.backlog and reg.state == 'confirmed' and reg.enrollment_id.active and attempts
                and all(a.state == 'published' for a in attempts), 'Choose an open backlog with no pending attempt.')
        last = attempts[-1]
        offer = self.exam_id.offering_id
        require(offer.line_id.subject_id == reg.line_id.subject_id and self.exam_id.date > last.exam_id.date,
                'Choose a later sitting for the same subject.')
        require(self.env['gt.cu.attempt'].search_count([('exam_id', '=', self.exam_id.id)]) < offer.capacity,
                'This sitting is full.')
        source = last.current_id if reg.policy['carry'] and not last.current_id.absent else None
        return self.exam_id._schedule(reg, last.number+1, source)._open()


class Attempt(models.Model):
    _inherit = 'gt.cu.attempt'

    def action_correct(self):
        self._faculty()
        require(not self.entry_id, 'Use Examinations / Corrections for semester results.')
        reg = self.sudo().registration_id
        reg.enrollment_id._lock()
        reg._lock()
        self._lock()
        require(self.state == 'published' and all(a.state == 'published' for a in reg.attempt_ids),
                'Resolve pending attempts before opening a correction.')
        self._put(state='draft', reason=False)

    def _eligible(self):
        if self.number > 1 and not self.current_id:
            require(self.sudo().registration_id.backlog, 'Repeats after passing are not permitted.')


class Revision(models.Model):
    _inherit = 'gt.cu.result.revision'

    def _after_publish(self):
        reg = self.attempt_id.registration_id
        old = self.supersedes_id
        if old and (self.internal != old.internal or self.absent != old.absent):
            require(not reg.attempt_ids.filtered(lambda a: a.carry_id and a.carry_id.attempt_id == old.attempt_id),
                    'Review later attempts that carry these internal marks.')
        reg._rebuild()

