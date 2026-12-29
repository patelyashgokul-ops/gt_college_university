from odoo import fields, models

from .foundation import Record, link, require
from .history import atomic


class SeatIntake(models.Model):
    _inherit = 'gt.cu.intake'

    def _retire_seats(self):
        lists = self.env['gt.cu.seat.list'].sudo().search([
            ('intake_id', 'in', self.ids), ('current', '=', True)])
        if lists:
            lists._put(current=False)

    def _put(self, **vals):
        result = super()._put(**vals)
        if {'capacity', 'active', 'state'} & vals.keys():
            self._retire_seats()
        return result


class SeatApplication(models.Model):
    _inherit = 'gt.cu.application'

    def _put(self, **vals):
        invalidate = (vals.get('state') in ('verified', 'offered', 'admitted', 'withdrawn', 'rejected')
                      or ('identity_status' in vals and any(self.mapped('approved_at'))))
        result = super()._put(**vals)
        if invalidate:
            self.intake_id._retire_seats()
        return result


class SeatMerit(models.Model):
    _inherit = 'gt.cu.merit.run'

    seat_list_ids = fields.One2many('gt.cu.seat.list', 'run_id', readonly=True)

    def action_allocate_seats(self):
        return self._allocate_seats()

    def action_refresh_waiting(self):
        self._authorize('admissions')
        require(self.seat_list_ids, self.env._("Allocate seats for this version first."))
        return self._allocate_seats()

    @atomic
    def _allocate_seats(self):
        self._authorize('admissions')
        intake = self.intake_id
        intake._lock()
        require(not self.tie_count, self.env._("Resolve all merit ties before allocating seats."))
        require(self._current_pool(), self.env._("The ranking is stale. Recalculate merit before allocation."))
        placed = intake._applications(['offered', 'admitted'])
        free = intake.capacity - len(placed)
        require(intake.capacity > 0 and free >= 0, self.env._("Review intake capacity and existing placements."))
        lines = self.line_ids.filtered(lambda l: l.application_id.state == 'waitlisted').sorted('rank')
        require(len(lines) == len(intake._merit_pool()), self.env._("Recalculate the missing ranks."))
        seen = set(placed.sudo().mapped('person_key'))
        for line in lines:
            app = line.application_id
            app._require_identity()
            require(app.partner_id.active and app.rank == line.rank and app.approved_at == line.approved_at,
                    self.env._("Check the approved ranking for %s.", app.name))
            key = app.sudo().person_key
            require(key not in seen, self.env._("Resolve the repeated identity before allocating seats."))
            seen.add(key)

        lists = self.env['gt.cu.seat.list']
        latest = lists.search([('intake_id', '=', intake.id)], order='number desc', limit=1)
        if latest and latest.current and latest.run_id == self and latest.free_seats == free:
            return latest._open()
        intake._retire_seats()
        number = (latest.number or 0) + 1
        selected = min(free, len(lines))
        allocation = self._new('seat.list', name=f'{self.name}/S{number}', number=number,
                               intake_id=intake.id, run_id=self.id, current=True, officer_id=self.env.uid,
                               capacity=intake.capacity, free_seats=free, selected_count=selected,
                               waiting_count=len(lines) - selected, allocated_at=fields.Datetime.now())
        if lines:
            entries = self.env['gt.cu.seat.entry'].sudo().with_context({}, allowed_company_ids=[intake.company_id.id])
            super(Record, entries).create([
                dict(company_id=intake.company_id.id, list_id=allocation.id, line_id=line.id,
                     name=line.name, rank=line.rank, decision='selected' if i <= selected else 'waiting',
                     position=max(0, i - selected))
                for i, line in enumerate(lines, 1)])
        self._audit('Seat allocation', latest.name or '', allocation.name)
        return allocation._open()


class SeatList(models.Model):
    _name = 'gt.cu.seat.list'
    _inherit = 'gt.cu.record'
    _description = 'Seat and waiting list'
    _order = 'id desc'

    name = fields.Char(required=True)
    number = fields.Integer(required=True)
    intake_id = link('intake', index=True)
    run_id = link('merit.run', index=True)
    current = fields.Boolean(index=True)
    officer_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    allocated_at = fields.Datetime(required=True)
    capacity = fields.Integer()
    free_seats = fields.Integer('Free Seats at Allocation')
    selected_count = fields.Integer('Selected')
    waiting_count = fields.Integer('Waiting')
    entry_ids = fields.One2many('gt.cu.seat.entry', 'list_id')
    selected_ids = fields.One2many('gt.cu.seat.entry', 'list_id', domain=[('decision', '=', 'selected')])
    waiting_ids = fields.One2many('gt.cu.seat.entry', 'list_id', domain=[('decision', '=', 'waiting')])

    _version = models.Constraint('UNIQUE(intake_id, number)', 'Allocation version already exists.')
    _current = models.UniqueIndex('(intake_id) WHERE current')

    def action_refresh_waiting(self):
        self._authorize('admissions')
        return self.run_id.action_refresh_waiting()


class SeatEntry(models.Model):
    _name = 'gt.cu.seat.entry'
    _inherit = 'gt.cu.record'
    _description = 'Seat allocation entry'
    _order = 'rank'

    name = fields.Char('Reference', required=True)
    list_id = link('seat.list', index=True)
    line_id = link('merit.line')
    applicant = fields.Char(related='line_id.applicant')
    score = fields.Float(related='line_id.score')
    rank = fields.Integer('Overall Rank', required=True)
    decision = fields.Selection([('selected', 'Selected'), ('waiting', 'Waiting')], required=True)
    position = fields.Integer('Waiting Position', required=True)

    _line = models.Constraint('UNIQUE(list_id, line_id)', 'An application can appear only once.')
    _rank = models.Constraint('UNIQUE(list_id, rank)', 'Resolve tied ranks before allocation.')
    _position = models.UniqueIndex('(list_id, position) WHERE position > 0')
    _valid = models.Constraint(
        "CHECK(rank > 0 AND ((decision='selected' AND position=0) OR (decision='waiting' AND position>0)))",
        'Check the allocation decision and waiting position.')
