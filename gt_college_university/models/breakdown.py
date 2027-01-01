from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from markupsafe import Markup

from odoo import fields, models

from .exam_rules import select_sitting
from .foundation import require


def display_gpa(points, credits):
    if not credits:
        return 'Not available'
    return str((points / credits).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def totals(rows):
    sums = {key: sum((r[key] for r in rows), Decimal(0))
            for key in ('registered', 'earned', 'weighted', 'eligible', 'failures')}
    return dict(sums, remaining=sums['registered'] - sums['earned'],
                gpa=display_gpa(sums['weighted'], sums['eligible']))


def calculate(obligations):
    """One input per confirmed registration. Keep full precision through cumulative division."""
    terms = defaultdict(list)
    scales, seen = set(), set()
    for item in obligations:
        key = item['term'], item['subject']
        require(key not in seen, 'Review duplicate subject obligations in this semester.')
        seen.add(key)
        credits = Decimal(str(item['credits']))
        require(credits.is_finite() and credits >= 0, 'Review invalid credits.')
        rows = sorted(item['attempts'], key=lambda r: r['number'])
        valid = [r for r in rows if r['counts'] and r['outcome'] in ('passed', 'failed')]
        require(len({r['number'] for r in valid}) == len(valid) and all(r['number'] > 0 for r in valid),
                'Review ambiguous sitting numbers.')
        chosen = None
        reason = 'No counted sitting'
        if valid:
            policy = valid[0]['policy']
            require(all(r['policy'] == policy for r in valid), 'Review conflicting subject policies.')
            require(policy['denominator'] in ('include', 'exclude'), 'Review the GPA denominator policy.')
            bands = policy['bands']
            scales.add(tuple((b['lower'], b['upper'], b['grade'], b['points']) for b in bands))
            require(len(scales) == 1, 'Review incompatible grading scales before combining semesters.')
            for row in valid:
                matches = [b for b in bands if b['grade'] == row['grade'] and b['points'] == row['points']]
                require(len(matches) == 1 and (row['outcome'] == 'passed') == (row['points'] > 0),
                        'Review grade and points against the approved scale.')
            chosen = select_sitting(policy, valid)
            reason = 'Latest sitting' if policy['selection'] == 'latest' else 'Highest grade points'
            if policy['selection'] == 'best' and sum(r['points'] == chosen['points'] for r in valid) > 1:
                reason += ' / ' + policy['tie_break'] + ' tied sitting'
        passed = chosen and chosen['outcome'] == 'passed'
        eligible = credits if chosen and (passed or policy['denominator'] == 'include') else Decimal(0)
        terms[item['term']].append(dict(item, attempts=rows, selected=chosen, reason=reason,
                                        registered=credits, earned=credits if passed else Decimal(0),
                                        eligible=eligible, failures=int(bool(chosen and not passed)),
                                        weighted=eligible * Decimal(str(chosen['points'])) if chosen else Decimal(0)))
    breakdown = {term: dict(totals(rows), rows=rows) for term, rows in terms.items()}
    return dict(terms=breakdown, cumulative=totals(breakdown.values()))


class SemesterResult(models.Model):
    _inherit = 'gt.cu.semester.result'

    breakdown_html = fields.Html(compute='_compute_breakdown', sanitize=True)

    def _projection(self):
        self.ensure_one()
        self.check_access('read')
        require(self.state in ('draft', 'submitted', 'approved'), 'Review a current result.')
        result = self.sudo()
        form = result.form_id
        term = result.student_term_id
        enrollment = term.enrollment_id
        require(enrollment == form.enrollment_id and enrollment.company_id == self.company_id,
                'Check the enrollment for this result.')
        proposed = result.line_ids
        expected = 'approved' if self.state == 'approved' else 'review'
        require(proposed and len(proposed) == len(result.snapshot)
                and len(proposed.attempt_id) == len(proposed), 'Review incomplete candidate revisions.')
        changes = {}
        for line in proposed:
            attempt = line.attempt_id
            reg = attempt.registration_id
            require(line.state == expected and attempt.pending_id == line and reg.student_term_id == term
                    and reg.state == 'confirmed' and attempt.entry_id.form_id == form
                    and attempt.entry_id.state == 'registered' and attempt.entry_id.result_id == line,
                    'Review stale or unrelated candidate revisions.')
            changes[attempt.id] = line
        data = self._weighted(enrollment, changes)
        require(all(row['attempts'] for row in data['terms'][term.id]['rows']),
                'Review missing subject results before calculating this candidate.')
        return data

    def _weighted(self, enrollment, changes):
        """Private adapter. Empty changes use only current published revisions."""
        enrollment.ensure_one()
        regs = enrollment.sudo().registration_ids.filtered(
            lambda r: r.student_term_id and r.state == 'confirmed')
        revisions = enrollment.env['gt.cu.result.revision'].sudo().search([
            ('company_id', '=', enrollment.company_id.id), ('attempt_id', 'in', regs.attempt_ids.ids),
            ('state', '=', 'published')])
        heads = revisions - revisions.supersedes_id
        by_attempt = heads.grouped('attempt_id')
        obligations = []
        used = set()
        for reg in regs.sorted(lambda r: (r.student_term_id.semester_id.number, r.id)):
            term = reg.student_term_id
            require(term.enrollment_id == enrollment and reg.company_id == enrollment.company_id,
                    'Review the original semester and institution.')
            history = []
            for a in reg.attempt_ids:
                current = by_attempt.get(a, revisions.browse())
                require(len(current) <= 1 and current == a.current_id,
                        'Review conflicting published revisions for this sitting.')
                line = changes.get(a.id, current)
                if not line:
                    continue
                if a.id in changes:
                    used.add(a.id)
                candidate = line.semester_result_id
                evidence = [r for r in candidate.snapshot or [] if r['attempt'] == a.id]
                require(len(evidence) == 1 and candidate.student_term_id == term and line.attempt_id == a
                        and line.company_id == reg.company_id, 'Review the original sitting evidence.')
                row = evidence[0]
                require(row['registration'] == reg.id and row['credits'] == reg.credits
                        and row['counts'] == a.counts and row['outcome'] == line.outcome
                        and row['entry'] == a.entry_id.id and row['total'] == (line.total if not line.absent else None)
                        and row['scale'] == line.policy and (row['grade'] or False) == line.grade
                        and (row['points'] or 0) == line.points and line.passed == (line.outcome == 'passed'),
                        'Review changed result evidence.')
                history.append(dict(number=a.number, attempt=a.id, revision=line.id,
                                    source='Candidate' if a.id in changes else 'Published',
                                    grade=line.grade, points=line.points, policy=line.policy,
                                    outcome=line.outcome, counts=a.counts, total=row['total']))
            if history or term == self.sudo().student_term_id:
                obligations.append(dict(term=term.id, semester=term.semester_id.number,
                                        subject=reg.subject_id.id, registration=reg.id, credits=reg.credits,
                                        code=reg.allocation_line_id.code, title=reg.allocation_line_id.name,
                                        attempts=history))
        require(used == set(changes), 'Review candidate registrations outside this enrollment.')
        return calculate(obligations)

    def action_breakdown(self):
        self._projection()
        return dict(self._open(), name='Credit and GPA breakdown',
                    views=[(self.env.ref('gt_college_university.breakdown_form').id, 'form')])

    def action_attempt_history(self):
        self.ensure_one()
        self.check_access('read')
        view = self.env.ref('gt_college_university.sitting_history_list')
        # The officer may read sittings without direct access to the enrollment register.
        ids = self.sudo().student_term_id.subject_ids.attempt_ids.ids
        visible = self.env['gt.cu.attempt'].search([('id', 'in', ids)])
        return dict(type='ir.actions.act_window', name='Attempt History', res_model='gt.cu.attempt',
                    views=[(view.id, 'list')], domain=[('id', 'in', visible.ids)])

    def _compute_breakdown(self):
        for result in self:
            result.breakdown_html = result._render_breakdown(result._projection())

    def _render_breakdown(self, data):
        def table(labels, rows):
            header = Markup('').join(Markup('<th>{}</th>').format(x) for x in labels)
            body = Markup('').join(Markup('<tr>{}</tr>').format(Markup('').join(
                Markup('<td>{}</td>').format(v) for v in row)) for row in rows)
            return Markup('<table class="table table-striped"><thead><tr>{}</tr></thead><tbody>{}</tbody></table>').format(header, body)

        def summary(title, x):
            return [title, x['registered'], x['earned'], x['remaining'], x['failures'],
                    x['weighted'], x['eligible'], x['gpa']]

        terms = data['terms']
        rows = terms[self.sudo().student_term_id.id]['rows']
        totals_rows = [summary('Semester %s' % t['rows'][0]['semester'], t) for t in terms.values()]
        totals_rows.append(summary('Cumulative', data['cumulative']))
        details, history = [], []
        for r in rows:
            pick = r['selected']
            details.append([r['code'], r['title'], r['registered'], r['earned'], pick['grade'] if pick else '-',
                            pick['points'] if pick else '-', r['weighted'], r['eligible'], r['reason']])
            for a in r['attempts']:
                history.append([r['code'], a['number'], a['revision'], a['source'],
                                a['total'] if a['total'] is not None else '-', a['grade'] or '-',
                                a['points'] if a['counts'] else '-', 'Selected' if a == pick else
                                ('Excluded' if not a['counts'] else 'Earlier or lower priority')])
        return (Markup('<h4>Semester and cumulative GPA</h4>') +
                table(['Period', 'Registered', 'Earned', 'Remaining', 'Failures', 'Weighted points', 'Eligible credits', 'GPA'], totals_rows) +
                Markup('<h4>Credit details</h4>') +
                table(['Code', 'Subject', 'Credits', 'Earned', 'Grade', 'Points', 'Weighted', 'Eligible', 'Selection rule'], details) +
                Markup('<h4>Attempt history</h4>') +
                table(['Code', 'Sitting', 'Revision', 'Source', 'Total', 'Grade', 'Points', 'Decision'], history))
