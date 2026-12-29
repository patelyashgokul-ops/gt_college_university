from hashlib import sha256
import json

from odoo import api, fields, models
from odoo.exceptions import AccessError

from .foundation import require
from .history import atomic


class OnlineIntake(models.Model):
    _inherit = 'gt.cu.intake'

    online_enabled = fields.Boolean('Online Applications', readonly=True)

    @atomic
    def _set_online(self, enabled):
        self._authorize('registrar')
        self._lock()
        if self.online_enabled == enabled:
            return True
        require(not enabled or (self.active and self.state == 'active' and self.session_id),
                self.env._("Activate an intake with an admission session first."))
        self._put(online_enabled=enabled)
        self._audit('Online applications', not enabled, enabled)
        return True

    def action_enable_online(self):
        return self._set_online(True)

    def action_disable_online(self):
        return self._set_online(False)


class OnlineApplication(models.Model):
    _inherit = 'gt.cu.application'

    application_channel = fields.Selection([('portal', 'Applicant account'), ('guest', 'Guest')],
                                           string='Online Channel', readonly=True)
    applicant_user_id = fields.Many2one('res.users', readonly=True, ondelete='restrict', index=True)
    application_site_id = fields.Many2one('website', readonly=True, ondelete='restrict')
    guest_key = fields.Char(readonly=True, groups='base.group_system', copy=False)
    _one_request = models.Constraint('UNIQUE(company_id, intake_id, guest_key)', 'Application already received.')

    @api.model
    def _site_model(self, site):
        site.ensure_one()
        return self.sudo().with_context({}, allowed_company_ids=site.sudo().company_id.ids,
                                        lang=self.env.lang, tracking_disable=True, no_reset_password=True)

    @api.model
    def _online_intakes(self, site):
        model = self._site_model(site)
        return model.env['gt.cu.intake'].search([
            ('company_id', '=', model.env.company.id), ('state', '=', 'active'),
            ('online_enabled', '=', True), ('session_id', '!=', False)], order='name,id')

    @api.model
    def _owned_applications(self, site):
        user = self.env.user
        if not user._is_portal() or user._is_public():
            return self.browse()
        model = self._site_model(site)
        return model.search([('company_id', '=', model.env.company.id), ('application_site_id', '=', site.id),
                             ('application_channel', '=', 'portal'), ('applicant_user_id', '=', user.id),
                             ('partner_id', '=', user.partner_id.id)], order='id desc')

    @api.model
    @atomic
    def _apply_online(self, site, intake_id, inputs, *, submit, guest_key=None):
        """Only the website controller supplies the site and session key. Reuse the F16 workflow."""
        user = self.env.user
        guest = user._is_public()
        if not guest and not user._is_portal():
            raise AccessError(self.env._("Use an applicant account."))
        if inputs.keys() - {'full_name', 'email', 'phone', 'birth_date', 'prior_exam', 'marks', 'maximum',
                            'photo', 'identity_proof', 'evidence'}:
            raise AccessError(self.env._("Unexpected application fields."))
        model = self._site_model(site)
        intake = self._online_intakes(site).filtered(lambda row: row.id == intake_id)
        require(intake, self.env._("This intake is closed or unavailable."))
        model._lock_intakes(intake)
        require(intake.online_enabled and intake.company_id == model.env.company and intake.active,
                self.env._("This intake is closed or unavailable."))
        vals = dict(inputs)
        name = vals.pop('full_name', '')
        existing = model.browse()
        domain = [('company_id', '=', model.env.company.id), ('intake_id', '=', intake.id)]
        if guest:
            require(submit and guest_key, self.env._("Refresh the application form and try again."))
            # A shared browser may be used by multiple applicants for the same intake.
            identity = [guest_key, site.id, name.strip().casefold(), str(vals.get('birth_date')),
                        (vals.get('email') or '').strip().casefold()]
            guest_key = sha256(json.dumps(identity).encode()).hexdigest()
            if model.search_count(domain + [('guest_key', '=', guest_key)], limit=1):
                return False
            require(name.strip(), self.env._("Enter your full name."))
        else:
            partner = user.partner_id
            require(not partner.company_id or partner.company_id == model.env.company,
                    self.env._("Use an applicant account for this institution."))
            existing = model.search(domain + [('partner_id', '=', partner.id)], limit=1)
            if existing:
                require(existing in self._owned_applications(site),
                        self.env._("Contact admissions for help with this intake."))
                if existing.submitted_at:
                    return existing.id
        require(intake._is_open(), self.env._("This intake is closed."))
        if guest:
            # Never resolve public input to an existing person or account.
            partner = model.env['res.partner'].create(dict(name=name.strip(), company_id=model.env.company.id,
                                                         phone=vals.get('phone'), email=vals.get('email')))
        if existing:
            app = existing
            app.write(vals)
        else:
            app = model.create(dict(vals, intake_id=intake.id, partner_id=partner.id))
            app._put(application_channel='guest' if guest else 'portal', application_site_id=site.id,
                     applicant_user_id=False if guest else user.id, guest_key=guest_key if guest else False)
        if submit:
            app.action_submit()
        else:
            app.action_save_draft()
        return False if guest else app.id
