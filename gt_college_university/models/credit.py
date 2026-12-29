"""Exact semester loads. Keep one witness per reachable sum, never a Cartesian list."""
from decimal import Decimal

from odoo import models

from .foundation import require


def units(value):
    return int(Decimal(str(value)) * 100)


def reachable(options, count):
    # Descending cardinalities prevent the current subject from being used twice.
    states = [{0: ()}] + [{} for _ in range(count)]
    for index, (line_id, value) in enumerate(options, 1):
        for n in range(min(index, count), 0, -1):
            for subtotal, ids in states[n - 1].items():
                states[n].setdefault(subtotal + value, ids + (line_id,))
    return states[count]


def combine(base, groups):
    for choices in groups:
        merged = {}
        for subtotal, selected in base.items():
            for value, ids in choices.items():
                merged.setdefault(subtotal + value, selected + ids)
        base = merged
    return base


class AllocationCredits(models.Model):
    _inherit = 'gt.cu.allocation'

    def _credit_signature(self):
        return sorted((line.subject_id.id, units(line.credits), line.requirement,
                       line.group_id.code or '', line.group_id.required_count or 0)
                      for line in self.line_ids)

    def _feasibility(self, minimum, maximum):
        self.ensure_one()
        self.check_access('read')
        require(self.status in ('confirmed', 'superseded') and self.line_ids,
                self.env._("A confirmed subject allocation is required to validate these credit limits."))
        low, high = units(minimum), units(maximum)
        mandatory = self._mandatory()
        groups = (reachable(((line.id, units(line.credits)) for line in group.line_ids), group.required_count)
                  for group in self.group_ids)
        totals = combine({units(self.compulsory_credits): tuple(mandatory.ids)}, groups)
        require(totals, self.env._("Check the required elective counts and eligible subjects."))
        match = min((t for t in totals if low <= t <= high), default=None)
        below = max((t for t in totals if t < low), default=None)
        above = min((t for t in totals if t > high), default=None)
        if match is not None:
            message = self.env._("Credit limits are valid. At least one complete subject selection satisfies the configured requirements.")
        elif max(totals) < low:
            message = self.env._("The minimum requirement is %s credits, but the available subjects allow a maximum of %s credits.",
                                 minimum, max(totals) / 100)
        elif min(totals) > high:
            message = self.env._("The minimum achievable subject load is %s credits, which exceeds the configured maximum of %s credits.",
                                 min(totals) / 100, maximum)
        else:
            message = self.env._("No complete selection fits %s–%s credits. The nearest achievable loads are %s and %s credits.",
                                 minimum, maximum, below / 100, above / 100)
        return dict(feasible=match is not None, message=message, allocation_id=self.id, allocation_version=self.version,
                    compulsory=self.compulsory_credits, minimum=min(totals) / 100, maximum=max(totals) / 100,
                    example_ids=list(totals.get(match, ())), total=match / 100 if match is not None else None,
                    below=below / 100 if below is not None else None, above=above / 100 if above is not None else None)
