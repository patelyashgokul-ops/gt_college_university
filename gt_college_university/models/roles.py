from contextvars import ContextVar
from datetime import datetime, timezone

from .history import atomic, required_reason
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL

PREFIX = 'gt_college_university.group_'
ROLES = [
    ('principal', 'Principal'), ('management', 'Management'), ('registrar', 'Registrar'),
    ('admissions', 'Admission Officer'), ('hod', 'Head of Department'), ('faculty', 'Professor'),
    ('examiner', 'Examination Officer'), ('finance', 'Accountant'),
]
SCOPES = {'admissions': 'intake_id', 'hod': 'department_id', 'examiner': 'term_id'}
STATUS = [('scheduled', 'Scheduled'), ('active', 'Active'), ('expired', 'Expired'), ('revoked', 'Revoked')]


_demo_date = ContextVar('gt_cu_demo_date', default=None)


def utc_today(*args):
    return _demo_date.get() or datetime.now(timezone.utc).date()


class Assignment(models.Model):
    _name = 'gt.cu.assignment'
    _description = 'College Role Assignment'
    _rec_name = 'user_id'
    _order = 'create_date desc, id desc'
    _inherit = 'gt.cu.history.source'
    _check_company_auto = True

    user_id = fields.Many2one('res.users', required=True, ondelete='restrict', index=True)
    company_id = fields.Many2one('res.company', string='Institution', required=True,
                                 default=lambda self: self.env.company, ondelete='restrict')
    role = fields.Selection(ROLES, required=True, string='Application Role')
    department_id = fields.Many2one('gt.cu.department', check_company=True, ondelete='restrict')
    intake_id = fields.Many2one('gt.cu.intake', check_company=True, ondelete='restrict')
    term_id = fields.Many2one('gt.cu.term', check_company=True, ondelete='restrict', string='Examination Term')
    date_from = fields.Date('Effective From', required=True, default=utc_today)
    date_to = fields.Date('Effective Until')
    revoked_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    revoked_on = fields.Datetime(readonly=True)
    reason = fields.Text('Revocation Reason', readonly=True)
    status = fields.Selection(STATUS, compute='_status', compute_sql='_status_sql', compute_sudo=False)
    _dates = models.Constraint('CHECK(date_from <= date_to)', 'Effective Until must be on or after Effective From.')

    @api.depends('date_from', 'date_to', 'revoked_on')
    def _status(self):
        today = utc_today()
        for row in self:
            row.status = ('revoked' if row.revoked_on else 'expired' if row.date_to and row.date_to < today
                          else 'scheduled' if row.date_from and row.date_from > today else 'active')

    def _status_sql(self, table):
        today = utc_today()
        return SQL("CASE WHEN %s IS NOT NULL THEN 'revoked' WHEN %s < %s THEN 'expired' "
                   "WHEN %s > %s THEN 'scheduled' ELSE 'active' END",
                   table.revoked_on, table.date_to, today, table.date_from, today)

    @api.onchange('role', 'company_id')
    def _clear_scope(self):
        self.department_id = self.intake_id = self.term_id = False

    def _admin(self):
        if self.env.user.share or not self.env.user.has_group('base.group_system'):
            raise AccessError(self.env._("Only system administrators can manage college access."))

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        return self._create_grants(vals_list)

    def _create_grants(self, vals_list, replaced=None, reason=None):
        self._admin()
        allowed = {'user_id', 'company_id', 'role', 'date_from', 'date_to', *SCOPES.values()}
        if any(vals.keys() - allowed for vals in vals_list):
            raise AccessError(self.env._("Assignment history is protected."))
        for vals in vals_list:
            start = fields.Date.to_date(vals.get('date_from')) or utc_today()
            end = fields.Date.to_date(vals.get('date_to'))
            if end and end < start:
                raise ValidationError(self.env._("Effective Until must be on or after Effective From."))
            if not vals.get('user_id'):
                raise ValidationError(self.env._("Select an internal user."))
            self.env['res.users'].browse(vals['user_id']).check_access('read')
        clean = self.with_context({}, allowed_company_ids=self.env.companies.ids, lang=self.env.lang)
        # Serialize overlapping ranges even under repeatable read. A concurrent
        # writer must retry with a fresh snapshot before checking for conflicts.
        for uid in sorted({v.get('user_id') for v in vals_list if v.get('user_id')}):
            self.env.cr.execute('UPDATE res_users SET write_date=write_date WHERE id=%s', [uid])
        rows = super(Assignment, clean).create(vals_list)
        for row in rows:
            user = row.user_id
            if (not user.active or user.share or not user.has_group('base.group_user')
                    or row.company_id not in user.company_ids or row.company_id not in self.env.companies):
                raise ValidationError(self.env._("Select an active internal user authorized for this institution."))
            domain = [('id', '!=', row.id), ('user_id', '=', user.id), ('role', '=', row.role),
                      ('company_id', '=', row.company_id.id), ('revoked_on', '=', False),
                      '|', ('date_to', '=', False), ('date_to', '>=', row.date_from)]
            if row.date_to:
                domain.append(('date_from', '<=', row.date_to))
            for role, key in SCOPES.items():
                scope = row[key]
                if scope and (row.role != role or not scope.active or scope.company_id != row.company_id):
                    raise ValidationError(self.env._("Choose an active scope belonging to this role and institution."))
                domain.append((key, '=', scope.id))
            if clean.search_count(domain, limit=1):
                raise ValidationError(self.env._("This role is already assigned to the selected user for overlapping dates."))
            group = self.env.ref(PREFIX + row.role)
            if group not in user.group_ids:
                user.write({'group_ids': [fields.Command.link(group.id)]})
        # Resolve only the latest earlier grant per responsibility in a batch.
        domain = [('user_id', 'in', rows.user_id.ids), ('company_id', 'in', rows.company_id.ids),
                  ('role', 'in', rows.mapped('role')), ('id', 'not in', rows.ids)]
        latest = clean._read_group(domain, ['user_id', 'company_id', 'role', *SCOPES.values()], ['id:max'])
        prior = clean.browse([item[-1] for item in latest]).filtered('revoked_on')

        def identity(row):
            return (row.user_id.id, row.company_id.id, row.role, *(row[key].id for key in SCOPES.values()))

        previous = {identity(row): row for row in prior}
        for row in rows:
            old = replaced if replaced else previous.get(identity(row))
            if old and old.company_id != row.company_id:
                old = None  # Never transfer a scope snapshot or event link between institutions.
            action = 'changed' if replaced else 'reactivated' if old else 'assigned'
            origin = old and self.env['gt.cu.history'].sudo().search(old._history_domain(), limit=1)
            before = old._snapshot() if old and replaced else {}
            if old and not replaced:
                before['status'] = old._snapshot({'status'})['status']
            row._record_event(action, before, origin=origin, reason=reason, effective=row.date_from,
                              reference='GRANT-%s' % row.id, operation='grant')
        return rows.with_env(self.env)

    def write(self, vals):
        raise AccessError(self.env._("Revoke access and create a new assignment to change responsibilities."))

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise AccessError(self.env._("Assignment history must be preserved."))

    def action_replace(self):
        self.ensure_one()
        self._admin()
        self.check_access('write')
        defaults = {key: self[key].id for key in SCOPES.values()}
        defaults.update(assignment_id=self.id, company_id=self.company_id.id,
                        date_from=self.date_from, date_to=self.date_to)
        return dict(type='ir.actions.act_window', name=self.env._("Change Assignment"), target='new',
                    res_model='gt.cu.replace', views=[(False, 'form')],
                    context={'default_' + k: v for k, v in defaults.items()})

    def action_revoke(self):
        self.ensure_one()
        self._admin()
        self.check_access('write')
        return dict(type='ir.actions.act_window', name=self.env._("Revoke Access"), target='new',
                    res_model='gt.cu.revoke', views=[(False, 'form')], context={'default_assignment_id': self.id})

    @atomic
    def _revoke(self, reason):
        self.ensure_one()
        self._admin()
        self.check_access('write')
        reason = required_reason(self, reason)
        if self.status not in ('active', 'scheduled'):
            raise ValidationError(self.env._("Enter a reason for an active or scheduled assignment."))
        before = self._snapshot()
        origin = self.env['gt.cu.history'].sudo().search(self._history_domain(), limit=1)
        super().write(dict(revoked_on=fields.Datetime.now(), revoked_by=self.env.uid, reason=reason.strip()))
        self._record_event('revoked', before, reason=reason, origin=origin, effective=utc_today(),
                           reference='GRANT-%s' % self.id, operation='revoke')
        # The ORM invalidates status and dependent fields on write. Role
        # resolution and scoped menu traversal are deliberately uncached.

    @api.model
    def _current(self):
        user = self.env.user
        if user.share or not user.active or self.env.company not in user.company_ids:
            return self.browse()
        # Only the actor's grants, never returned over RPC. No cross-request role cache.
        rows = self.sudo().search([('company_id', '=', self.env.company.id), ('user_id', '=', user.id),
                                   ('status', '=', 'active')])
        return rows.filtered(lambda r: user.has_group(PREFIX + r.role))

    def _headed(self):
        return self.env['gt.cu.hod']._effective().filtered(
            lambda h: h.grant_id in self).department_id

    def _scoped(self):
        return bool(self._headed()) if self.role == 'hod' else self[SCOPES[self.role]].active

    def _require(self, role, responsible):
        if (not responsible or responsible == self.env.user or role not in self._current().mapped('role')):
            raise AccessError(self.env._("This operation requires an authorized independent reviewer."))

    def _approve_marks(self, author, department):
        self._require('hod', author)
        if not department or department not in self._current()._headed() or not department.sudo().active:
            raise AccessError(self.env._("No department assigned."))

    def _approve_correction(self, requester):
        self._require('registrar', requester)


class Revoke(models.TransientModel):
    _name = 'gt.cu.revoke'
    _description = 'Revoke College Access'

    assignment_id = fields.Many2one('gt.cu.assignment', required=True, readonly=True, ondelete='cascade')
    reason = fields.Text('Revocation Reason', required=True)

    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        self.assignment_id._revoke(self.reason)
        return {'type': 'ir.actions.act_window_close'}


class Replace(models.TransientModel):
    _name = 'gt.cu.replace'
    _description = 'Change College Assignment'

    assignment_id = fields.Many2one('gt.cu.assignment', required=True, readonly=True, ondelete='cascade')
    role = fields.Selection(related='assignment_id.role')
    company_id = fields.Many2one('res.company', string='New Institution', required=True,
                                 default=lambda self: self.env.company)
    department_id = fields.Many2one('gt.cu.department')
    intake_id = fields.Many2one('gt.cu.intake')
    term_id = fields.Many2one('gt.cu.term')
    date_from = fields.Date(required=True)
    date_to = fields.Date()
    reason = fields.Text(required=True)

    @api.onchange('company_id')
    def _reset_scope(self):
        if self.assignment_id and self.company_id != self.assignment_id.company_id:
            self.department_id = self.intake_id = self.term_id = False

    @atomic
    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        old = self.assignment_id
        reason = required_reason(self, self.reason)
        values = {key: self[key].id for key in SCOPES.values()}
        values.update(date_from=self.date_from, date_to=self.date_to)
        if self.company_id not in self.env.companies:
            raise AccessError(self.env._("Select an enabled institution."))
        if old.company_id == self.company_id and all(
                (old[key].id if key in SCOPES.values() else old[key]) == val for key, val in values.items()):
            raise ValidationError(self.env._("Change the institution, dates or responsibility scope first."))
        old._revoke(reason)
        values.update(user_id=old.user_id.id, company_id=self.company_id.id, role=old.role)
        new = old._create_grants([values], replaced=old, reason=reason)
        return dict(type='ir.actions.act_window', name=self.env._("Role Assignment"),
                    res_model=new._name, views=[(False, 'form')], res_id=new.id)
