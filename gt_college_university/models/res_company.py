from .history import atomic, PROFILE
from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError


class ResCompany(models.Model):
    _inherit = 'res.company'

    @api.model
    def get_college_institution_view(self):
        """Always resolve the selected company on mount, including after a switch."""
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(self.env._("Only system administrators can open Institution."))
        company = self.env.company
        company.check_access('read')
        profiles = self.env['gt.cu.institution']
        profile = profiles.search([('company_id', '=', company.id)], limit=1)
        if not profile:
            profile = profiles.create({'company_id': company.id})
        return {
            'resId': profile.id,
            'viewId': self.env.ref('gt_college_university.view_institution_form').id,
        }


class Institution(models.Model):
    """Private company extension. Standard company ACLs allow ERP managers across companies."""
    _name = 'gt.cu.institution'
    _description = 'Institution Profile'
    _inherit = 'gt.cu.history.source'
    _check_company_auto = True
    _rec_name = 'company_id'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 readonly=True, ondelete='cascade')
    _unique_company = models.Constraint('UNIQUE(company_id)', 'This company already has an institution profile.')
    _unique_code = models.Constraint('UNIQUE(code)', 'An institution with this code already exists.')

    name = fields.Char(related='company_id.name', readonly=False, string='Institution Name')
    logo = fields.Binary(related='company_id.logo', readonly=False, string='Institution Logo')
    street = fields.Char(related='company_id.street', readonly=False)
    street2 = fields.Char(related='company_id.street2', readonly=False, string='Street 2')
    city = fields.Char(related='company_id.city', readonly=False)
    state_id = fields.Many2one(related='company_id.state_id', readonly=False)
    country_id = fields.Many2one(related='company_id.country_id', readonly=False)
    zip = fields.Char(related='company_id.zip', readonly=False, string='Postal Code')
    phone = fields.Char(related='company_id.phone', readonly=False, string='Official Phone')
    email = fields.Char(related='company_id.email', readonly=False, string='Official Email')
    website = fields.Char(related='company_id.website', readonly=False, string='Official Website')
    currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')

    code = fields.Char(string='Institution Code', copy=False)
    institution_type = fields.Selection([
        ('college', 'College'), ('university', 'University'), ('autonomous', 'Autonomous College'),
        ('affiliated', 'Affiliated College'), ('institute', 'Institute'), ('other', 'Other'),
    ])
    short_name = fields.Char()
    established_year = fields.Char()
    affiliated_university = fields.Char()
    affiliation_number = fields.Char()
    registration_number = fields.Char()
    alternate_phone = fields.Char(string='Alternate Contact Number')
    district = fields.Char()
    principal_id = fields.Many2one('res.partner', string='Principal or Director', check_company=True)
    registrar_id = fields.Many2one('res.partner', string='Registrar', check_company=True)
    examination_contact_id = fields.Many2one('res.partner', string='Examination Office Contact', check_company=True)
    admission_contact_id = fields.Many2one('res.partner', string='Admission Office Contact', check_company=True)
    administrative_email = fields.Char()
    contact_id = fields.Many2one('res.partner', string='Institution Contact Person', check_company=True)
    header_text = fields.Text(string='Institution Header Text')
    footer_text = fields.Text(string='Institution Footer Text')
    signatory_name = fields.Char(string='Authorized Signatory Name')
    signatory_designation = fields.Char(string='Authorized Signatory Designation')
    document_contact = fields.Text(string='Document Contact Information')
    status = fields.Selection([('empty', 'Not Configured'), ('partial', 'Incomplete'),
                               ('ready', 'Configured')], compute='_compute_status', string='Configuration Status')

    @api.depends('name', 'code', 'institution_type')
    def _compute_status(self):
        for profile in self:
            if not profile.code and not profile.institution_type:
                profile.status = 'empty'
            elif profile.code and profile.institution_type and (profile.name or '').strip():
                profile.status = 'ready'
            else:
                profile.status = 'partial'

    def _require_configured(self):
        self.ensure_one()
        self.check_access('read')
        if self.status != 'ready':
            raise ValidationError(self.env._("Complete the institution name, code and type under Configuration > Institution."))
        self._validate_profile()

    @api.model
    def _clean_values(self, values):
        vals = dict(values)
        for key in ('code', 'name', 'established_year', 'email', 'administrative_email'):
            if key in vals:
                value = vals[key]
                vals[key] = False if value is None or value is False else (str(value).strip() or False)
        if vals.get('code'):
            vals['code'] = vals['code'].upper()
        if 'name' in vals and not vals['name']:
            raise ValidationError(self.env._("Please enter an institution name."))
        return vals

    @api.model_create_multi
    @atomic
    def create(self, vals_list):
        self.check_access('create')
        prepared = []
        for values in vals_list:
            vals = self._clean_values(self._add_missing_default_values(values))
            if vals.setdefault('company_id', self.env.company.id) != self.env.company.id:
                raise AccessError(self.env._("Select this company before configuring its institution."))
            prepared.append(vals)
        profiles = super().create(prepared)
        # Let an administrator open and repair legacy contact data on first visit.
        for profile, vals in zip(profiles, prepared):
            if profile.status != 'empty' or vals.keys() & {'email', 'administrative_email', 'state_id',
                                                           'country_id', 'established_year'}:
                profile._validate_profile()
            keys = vals.keys() & set(PROFILE)
            if keys:
                profile._record_event('created', {}, keys=keys, reference=profile.code)
        return profiles

    @atomic
    def write(self, vals):
        self.check_access('write')
        if 'company_id' in vals or self.filtered(lambda p: p.company_id != self.env.company):
            raise AccessError(self.env._("Only the active institution can be edited. Company ownership is fixed."))
        keys = vals.keys() & set(PROFILE)
        before = {row.id: row._snapshot(keys) for row in self}
        result = super().write(self._clean_values(vals))
        self._validate_profile()
        for row in self:
            row._record_event('updated', before[row.id], keys=keys, reference=row.code)
        return result

    def _validate_profile(self):
        for profile in self:
            year = profile.established_year
            if year:
                if not (len(year) == 4 and year.isascii() and year.isdigit() and int(year)):
                    raise ValidationError(self.env._("Enter a valid four-digit established year."))
                if int(year) > fields.Date.today().year:
                    raise ValidationError(self.env._("Established year cannot be in the future."))
            for email in (profile.email, profile.administrative_email):
                if email and not tools.email_normalize(email):
                    raise ValidationError(self.env._("Please enter a valid email address."))
            if profile.state_id and profile.state_id.country_id != profile.country_id:
                raise ValidationError(self.env._("Please select a state belonging to the selected country."))

    @api.onchange('country_id')
    def _onchange_country(self):
        if self.state_id.country_id != self.country_id:
            self.state_id = False

    def _check_preview(self):
        if not self.env.user.has_group('base.group_system') or len(self) != 1:
            raise AccessError(self.env._("Only administrators can preview a single institution."))
        self.check_access('read')
        if self.company_id != self.env.company:
            raise AccessError(self.env._("Open the active institution to preview its documents."))

    def action_preview(self):
        self._check_preview()
        return self.env.ref('gt_college_university.action_institution_preview').report_action(self, config=False)


class InstitutionPreview(models.AbstractModel):
    _name = 'report.gt_college_university.institution_preview'
    _description = 'Institution Document Preview'

    @api.model
    def _get_report_values(self, docids, data=None):
        profile = self.env['gt.cu.institution'].browse(docids)
        profile._check_preview()
        return {'docs': profile.with_context(bin_size=False), 'doc_ids': profile.ids, 'doc_model': profile._name}
