from collections import Counter
from fractions import Fraction

from odoo import api, fields, models

from .foundation import require
from .history import atomic


class MeritIntake(models.Model):
    _inherit = 'gt.cu.intake'

    merit_application_ids = fields.One2many('gt.cu.application', 'intake_id', readonly=True)

    def _merit_pool(self):
        return self._applications(['verified', 'waitlisted']).filtered('approved_at')

    @atomic
    def _generate_merit(self, allow_empty=True, tie_change=None):
        self._authorize('registrar' if tie_change else 'admissions')
        self._lock()
        require(self.state == 'active' and self.active and self.session_id,
                self.env._("Choose an active intake with an admission session."))
        free = self._available()
        require(self.capacity > 0 and free >= 0, self.env._("Check capacity and existing placements."))
        apps = self._merit_pool()
        require(allow_empty or apps, self.env._("Approve eligible applications before ranking."))
        scores = {}
        for app in apps:
            app._require_identity()
            require(app.maximum and app.marks and app.admission_minimum and app._percentage() == app.score
                    and app._meets_minimum(), self.env._("Review the approved marks for %s.", app.name))
            scores[app.id] = Fraction(app.marks) / Fraction(app.maximum)
        previous = self.env['gt.cu.merit.run'].search([('intake_id', '=', self.id)], order='number desc', limit=1)
        policy, values = previous._tie_snapshot(tie_change)
        primary = Counter(scores.values())
        incomplete = {s for rid, s in scores.items() if rid not in values}
        keys = {rid: (-s, () if s in incomplete else tuple(-Fraction(v) for v in values[rid].split(', ')))
                for rid, s in scores.items()}
        counts = Counter(keys.values())
        number = (previous.number or 0) + 1
        run = self._new('merit.run', name=f'{self.code}/{number}', intake_id=self.id, number=number,
                        session_label=self.session_id.display_name, generated_by=self.env.uid,
                        capacity=self.capacity, free_seats=free, minimum=self.minimum_percentage,
                        rule='Exact marks / maximum, descending', ranked_count=len(apps),
                        tie_count=sum(n for n in counts.values() if n > 1), **policy)
        # Reference orders the display within a tie. It never awards a better rank.
        prior = None
        for position, app in enumerate(apps.sorted(key=lambda a: (keys[a.id], a.name)), 1):
            score = keys[app.id]
            if score != prior:
                rank = position
                prior = score
            end = rank + counts[score] - 1
            projection = 'inside' if end <= free else 'outside' if rank > free else 'boundary'
            self._new('merit.line', run_id=run.id, application_id=app.id, rank=rank,
                      score=app.score, submitted_at=app.submitted_at, name=app.name,
                      applicant=app.applicant_name, marks=app.marks, maximum=app.maximum,
                      primary_tie=primary[scores[app.id]] > 1, tie_values=values.get(app.id),
                      approved_at=app.approved_at, tied=counts[score] > 1, projection=projection)
            app._put(state='waitlisted', rank=rank, run_id=run.id)
        self._retire_seats()
        self._audit('Merit ranking', previous.name or '', run.name)
        return run._open()


class MeritRun(models.Model):
    _inherit = 'gt.cu.merit.run'
    _order = 'id desc'

    generated_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    session_label = fields.Char('Admission Session', readonly=True)
    rule = fields.Char(readonly=True)
    minimum = fields.Char('Minimum (%)', readonly=True)
    capacity = fields.Integer(readonly=True)
    free_seats = fields.Integer(readonly=True)
    ranked_count = fields.Integer('Ranked', readonly=True)
    tie_count = fields.Integer('Applicants Tied', readonly=True)
    review = fields.Char(compute='_compute_review')
    inside = fields.Integer('Within Capacity', compute='_compute_counts')
    outside = fields.Integer('Beyond Capacity', compute='_compute_counts')
    boundary = fields.Integer('At Cutoff Tie', compute='_compute_counts')

    @api.depends('line_ids.projection')
    def _compute_counts(self):
        for run in self:
            totals = Counter(run.line_ids.mapped('projection'))
            run.inside, run.outside, run.boundary = totals['inside'], totals['outside'], totals['boundary']

    def _current_pool(self):
        intake = self.intake_id
        if not self.generated_by or not intake.active or intake.state != 'active' or self.capacity != intake.capacity:
            return False
        if self.search_count([('intake_id', '=', intake.id), ('number', '>', self.number)], limit=1):
            return False
        pool = intake._merit_pool()
        remaining = self.line_ids.application_id.filtered(
            lambda app: app.state not in ('offered', 'admitted')
            and not (app.state == 'withdrawn' and app.run_id == self))
        return (set(remaining.ids) == set(pool.ids)
                and all(a.run_id == self and a.documents_verified and a.identity_status in ('clear', 'linked')
                        for a in pool))

    def _can_offer(self):
        return not self.tie_count and self._current_pool()

    @api.depends('intake_id.merit_application_ids.approved_at', 'intake_id.capacity',
                 'line_ids.application_id.state', 'line_ids.application_id.run_id',
                 'line_ids.application_id.identity_status', 'tie_count')
    def _compute_review(self):
        for run in self:
            if not run._current_pool() or run.free_seats != run.intake_id._available():
                run.review = self.env._("Historical or changed inputs. Recalculate before using this list.")
            elif run.tie_count:
                run.review = self.env._("Unresolved scores block offers. Ask the Registrar to review the tie rule and evidence.")
            elif not run.ranked_count:
                run.review = self.env._("No eligible applications in this intake.")
            else:
                run.review = self.env._("Current ranking. Capacity figures are projections only.")

    def action_recalculate(self):
        self._authorize('admissions')
        return self.intake_id.action_generate_merit()


class MeritLine(models.Model):
    _inherit = 'gt.cu.merit.line'
    _order = 'rank, name'

    applicant = fields.Char(readonly=True)
    marks = fields.Char(readonly=True)
    maximum = fields.Char(readonly=True)
    approved_at = fields.Datetime(readonly=True)
    tied = fields.Boolean(readonly=True)
    projection = fields.Selection([('inside', 'Within capacity'), ('outside', 'Beyond capacity'),
                                   ('boundary', 'Unresolved cutoff')], readonly=True)
