from datetime import datetime, timezone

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


def utc_today(*args):
    return datetime.now(timezone.utc).date()


class Assignment(models.Model):
    _name = 'gt.cu.assignment'
    _description = 'College Role Assignment'
    _rec_name = 'user_id'
    _order = 'create_date desc, id desc'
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
    def create(self, vals_list):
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
        return rows.with_env(self.env)

    def write(self, vals):
        raise AccessError(self.env._("Revoke access and create a new assignment to change responsibilities."))

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise AccessError(self.env._("Assignment history must be preserved."))

    def action_revoke(self):
        self.ensure_one()
        self._admin()
        self.check_access('write')
        return dict(type='ir.actions.act_window', name=self.env._("Revoke Access"), target='new',
                    res_model='gt.cu.revoke', views=[(False, 'form')], context={'default_assignment_id': self.id})

    def _revoke(self, reason):
        self.ensure_one()
        self._admin()
        self.check_access('write')
        if not (reason or '').strip() or self.status not in ('active', 'scheduled'):
            raise ValidationError(self.env._("Enter a reason for an active or scheduled assignment."))
        super().write(dict(revoked_on=fields.Datetime.now(), revoked_by=self.env.uid, reason=reason.strip()))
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

    def _require(self, role, responsible):
        if (not responsible or responsible == self.env.user or role not in self._current().mapped('role')):
            raise AccessError(self.env._("This operation requires an authorized independent reviewer."))

    def _approve_marks(self, author, department):
        self._require('hod', author)
        if not department or department not in self._current().mapped('department_id') or not department.sudo().active:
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

