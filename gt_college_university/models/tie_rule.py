import re
from decimal import Decimal

from odoo import Command, api, fields, models

from .foundation import link, require
from .history import atomic, required_reason


class TieRule(models.Model):
    _inherit = 'gt.cu.merit.run'

    tie_rule = fields.Char('Subjects in Priority Order', readonly=True)
    rule_by = fields.Many2one('res.users', string='Rule Approved By', ondelete='restrict', readonly=True)
    rule_at = fields.Datetime('Rule Approved On', readonly=True)
    rule_reason = fields.Text('Rule Justification', readonly=True)
    evidence_by = fields.Many2one('res.users', string='Values Approved By', ondelete='restrict', readonly=True)
    evidence_at = fields.Datetime('Values Approved On', readonly=True)
    evidence_note = fields.Text('Evidence Reference', readonly=True)

    has_equal_scores = fields.Boolean(compute='_compute_equal_scores')

    @api.depends('line_ids.primary_tie')
    def _compute_equal_scores(self):
        for run in self:
            run.has_equal_scores = any(run.line_ids.mapped('primary_tie'))

    def _tie_snapshot(self, change):
        if change:
            return change
        if not self or not self.tie_rule:
            return {}, {}
        return dict(tie_rule=self.tie_rule, rule_by=self.rule_by.id, rule_at=self.rule_at,
                    rule_reason=self.rule_reason, evidence_by=self.evidence_by.id,
                    evidence_at=self.evidence_at, evidence_note=self.evidence_note), {
            line.application_id.id: line.tie_values for line in self.line_ids if line.tie_values}

    def _check_tie_source(self):
        self._authorize('registrar')
        require(self._current_pool() and self.free_seats == self.intake_id._available(),
                self.env._("Use the latest ranking. Recalculate if eligibility or seats changed."))

    def _tie_dialog(self, resolve):
        self._check_tie_source()
        defaults = dict(default_run_id=self.id, default_operation='values' if resolve else 'rule',
                        default_subjects=self.tie_rule, default_company_id=self.company_id.id)
        if resolve:
            lines = self.line_ids.filtered('primary_tie')
            require(self.tie_rule and lines, self.env._("Approve a rule for a list with equal scores first."))
            defaults['default_entry_ids'] = [
                Command.create(dict(line_id=line.id, percentages=line.tie_values)) for line in lines]
        return dict(type='ir.actions.act_window', res_model='gt.cu.tie.wizard', target='new',
                    name=self.env._("Resolve Ties") if resolve else self.env._("Set Tie Rule"),
                    views=[(False, 'form')], context=defaults)

    def action_set_tie_rule(self):
        return self._tie_dialog(False)

    def action_resolve_ties(self):
        return self._tie_dialog(True)


class TieLine(models.Model):
    _inherit = 'gt.cu.merit.line'

    primary_tie = fields.Boolean('Equal Overall Score', readonly=True)
    tie_values = fields.Char('Tie Scores (%)', readonly=True)


class TieWizard(models.TransientModel):
    _name = 'gt.cu.tie.wizard'
    _inherit = 'gt.cu.wizard'
    _description = 'Approve merit tie criteria or evidence'

    run_id = link('merit.run', readonly=True)
    operation = fields.Selection([('rule', 'Set Tie Rule'), ('values', 'Resolve Ties')], required=True)
    subjects = fields.Char('Subjects in Priority Order', required=True)
    entry_ids = fields.One2many('gt.cu.tie.entry', 'wizard_id')
    reason = fields.Text(required=True)

    def _subjects(self):
        labels = [' '.join(label.split()) for label in self.subjects.split(',')]
        require(all(label and len(label) <= 80 for label in labels)
                and len(set(label.casefold() for label in labels)) == len(labels),
                self.env._("Use distinct subject names of 1 to 80 characters, separated by commas."))
        return ', '.join(labels)

    def _approved_values(self, run):
        lines = run.line_ids.filtered('primary_tie')
        require(run.tie_rule and self.subjects == run.tie_rule and lines
                and len(self.entry_ids) == len(lines) and set(self.entry_ids.line_id.ids) == set(lines.ids),
                self.env._("Provide each tied applicant exactly once under the approved rule."))
        values = {}
        for entry in self.entry_ids:
            entry._check()
            parts = [v.strip() for v in (entry.percentages or '').split(',')]
            require(len(parts) == len(run.tie_rule.split(','))
                    and all(re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,2})?', v) and Decimal(v) <= 100
                            for v in parts),
                    self.env._("Enter one percentage from 0 to 100 per subject for %s, in rule order.",
                               entry.line_id.name))
            values[entry.line_id.application_id.id] = ', '.join(format(Decimal(v), '.2f') for v in parts)
        return values

    @atomic
    def action_confirm(self):
        self._check()
        run = self.run_id
        run._authorize('registrar')
        intake = run.intake_id
        intake._lock()
        run._check_tie_source()
        note = required_reason(self, self.reason)
        if self.operation == 'rule':
            subjects = self._subjects()
            require(subjects.casefold() != (run.tie_rule or '').casefold(),
                    self.env._("This rule is already approved. Use Resolve Ties to enter or correct scores."))
            policy = dict(tie_rule=subjects, rule_by=self.env.uid, rule_at=fields.Datetime.now(), rule_reason=note)
            values = {}
            event = 'Tie rule approved'
        else:
            values = self._approved_values(run)
            policy, old = run._tie_snapshot(None)
            require(old != values, self.env._("The approved values have not changed."))
            policy.update(evidence_by=self.env.uid, evidence_at=fields.Datetime.now(), evidence_note=note)
            event = 'Tie scores approved'
        action = intake._generate_merit(tie_change=(policy, values))
        run._audit(event, run.name, self.env['gt.cu.merit.run'].browse(action['res_id']).name)
        return action


class TieEntry(models.TransientModel):
    _name = 'gt.cu.tie.entry'
    _inherit = 'gt.cu.wizard'
    _description = 'Verified subject percentages'

    wizard_id = fields.Many2one('gt.cu.tie.wizard', required=True, ondelete='cascade', check_company=True)
    line_id = link('merit.line', readonly=True)
    applicant = fields.Char(related='line_id.applicant')
    percentages = fields.Char('Subject Scores (%)')
