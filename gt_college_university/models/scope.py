from odoo import api, models
from odoo.addons.base.models.ir_access import IN_SELECTION
from odoo.fields import Domain
from odoo.http import request

from .roles import PREFIX, ROLES, SCOPES

# Relational paths from each existing business record to its authority.
INTAKE = {'student': 'enrollment_ids.application_id.intake_id',
          'enrollment': 'application_id.intake_id', 'student.term': 'enrollment_id.application_id.intake_id',
          'confirmation.wizard': 'application_id.intake_id',
          'intake': 'id', 'application': 'intake_id', 'merit.run': 'intake_id',
          'seat.list': 'intake_id', 'seat.entry': 'list_id.intake_id',
          'application.document': 'application_id.intake_id',
          'application.decision': 'application_id.intake_id',
          'processing.wizard': 'application_id.intake_id',
          'duplicate.review': 'application_id.intake_id',
          'duplicate.wizard': 'application_id.intake_id',
          'document.wizard': 'document_id.application_id.intake_id',
          'merit.line': 'run_id.intake_id', 'merit.wizard': 'intake_id',
          'tie.wizard': 'run_id.intake_id', 'tie.entry': 'wizard_id.run_id.intake_id'}
TERM = {'term': 'id', 'registration': 'term_id', 'offering': 'term_id',
        'selection': 'offering_id.term_id', 'exam': 'offering_id.term_id',
        'attempt': 'exam_id.offering_id.term_id', 'result.revision': 'attempt_id.exam_id.offering_id.term_id',
        'credit.award': 'registration_id.term_id', 'repeat.wizard': 'exam_id.offering_id.term_id'}
TEACHING = {'offering': 'id', 'selection': 'offering_id', 'exam': 'offering_id',
            'attempt': 'exam_id.offering_id', 'result.revision': 'attempt_id.exam_id.offering_id'}


class Scope(models.AbstractModel):
    _name = 'gt.cu.scope'
    _description = 'College responsibility boundaries'

    def _role_domain(self, role, grants):
        name = self._name.removeprefix('gt.cu.')
        company = self.env.company
        if name in ('result.release', 'result.backlog'):
            if role == 'examiner':
                path = 'result_id.' if name == 'result.release' else 'release_id.result_id.'
                return Domain(path + 'form_id.session_id.rules_id.term_id', 'in', grants.term_id.filtered('active').ids)
            return Domain.TRUE if role == 'registrar' else Domain.FALSE
        if name in ('academic.document', 'record.issue.wizard'):
            if role == 'examiner':
                return Domain('release_id.result_id.form_id.session_id.rules_id.term_id',
                              'in', grants.term_id.filtered('active').ids) & Domain('kind', '=', 'semester')
            return Domain.TRUE if role == 'registrar' else Domain.FALSE
        if name == 'academic.review':
            return Domain.TRUE if role == 'registrar' else Domain.FALSE
        if name == 'result.correction':
            if role == 'examiner':
                return Domain('source_id.attempt_id.entry_id.session_id.rules_id.term_id',
                              'in', grants.term_id.filtered('active').ids)
            return Domain.TRUE if role == 'registrar' else Domain.FALSE
        if name == 'semester.result':
            if role == 'examiner':
                return Domain('form_id.session_id.rules_id.term_id', 'in', grants.term_id.filtered('active').ids)
            return Domain.TRUE if role == 'registrar' else Domain.FALSE
        if name in ('attempt', 'result.revision') and role == 'examiner':
            prefix = 'attempt_id.' if name == 'result.revision' else ''
            terms = grants.term_id.filtered('active').ids
            return Domain(TERM[name], 'in', terms) | Domain(prefix + 'entry_id.session_id.rules_id.term_id', 'in', terms)
        if name in ('internal.sheet', 'assessment', 'internal.mark', 'internal.revision', 'repeat.mark'):
            path = '' if name in ('internal.sheet', 'repeat.mark') else 'sheet_id.'
            if role == 'hod':
                return Domain(path + 'line_id.allocation_id.department_id', 'in', grants._headed().ids)
            if role == 'faculty':
                periods = self.env['gt.cu.responsibility']
                lines = periods.sudo().browse(periods._personal_ids()).line_id
                return Domain(path + 'line_id', 'in', lines.ids)
            return Domain.FALSE
        if name in ('exam.session', 'exam.paper', 'exam.release', 'exam.form', 'exam.entry', 'hall.ticket', 'reexam'):
            path = '' if name == 'exam.session' else 'session_id.'
            if role == 'examiner':
                return Domain(path + 'rules_id.term_id', 'in', grants.term_id.filtered('active').ids)
            return Domain.FALSE
        if name in ('exam.rules', 'grade.band'):
            if role == 'examiner':
                path = 'term_id' if name == 'exam.rules' else 'rules_id.term_id'
                return Domain(path, 'in', grants.term_id.filtered('active').ids)
            return Domain.TRUE if role == 'registrar' else Domain.FALSE
        if name in ('subject.request', 'subject.return'):
            if role == 'hod':
                return Domain('department_id', 'in', grants._headed().ids)
            return Domain.TRUE if role == 'registrar' else Domain.FALSE
        if name == 'policy':
            if role == 'hod':
                return Domain('department_id', 'in', grants._headed().ids)
            if role == 'management':
                return Domain('validated_on', '!=', False)
            return Domain.TRUE if role in ('registrar', 'principal') else Domain.FALSE
        if name in ('allocation', 'allocation.line', 'elective', 'responsibility'):
            path = '' if name == 'allocation' else 'allocation_id.'
            if role == 'hod':
                return Domain(path + 'department_id', 'in', grants._headed().ids)
            if role == 'registrar':
                return Domain.TRUE
            if role in ('management', 'principal'):
                return Domain(path + 'status', 'in', ['confirmed', 'superseded'])
            if role == 'faculty' and name == 'responsibility':
                return Domain('id', 'in', self._personal_ids())
            return Domain.FALSE
        if name in ('subject', 'subject.revision'):
            if role == 'hod':
                return Domain('department_id', 'in', grants._headed().ids)
            if role == 'principal' and name == 'subject':
                return Domain('state', '=', 'active')
            if role not in ('registrar', 'faculty', 'examiner'):
                return Domain.FALSE
        if name in ('faculty', 'teaching'):
            if role == 'registrar':
                return Domain.TRUE
            if role == 'hod':
                scope = Domain('department_id', 'in', grants._headed().ids)
                return scope & Domain('status', '!=', 'draft') if name == 'faculty' else scope
            if role == 'faculty':
                return Domain('user_id', '=', self.env.uid) & Domain('status', '=', 'active')
            return Domain.FALSE
        if role == 'hod' and name == 'academic.year':
            return Domain('status', '=', 'open') if grants._headed() else Domain.FALSE
        if role == 'registrar' or role == 'finance':
            return Domain.TRUE
        if name in ('department', 'program', 'batch', 'semester') and role in ('principal', 'management'):
            return Domain.TRUE
        if role == 'faculty':
            offers = self.env['gt.cu.offering'].sudo().search([
                ('company_id', '=', company.id), ('faculty_id', '=', self.env.uid), ('state', '=', 'active')])
            if name == 'program':
                return Domain('id', 'in', offers.line_id.program_id.ids)
            if name == 'department':
                return Domain('id', 'in', offers.line_id.program_id.department_id.ids)
            if name in TEACHING:
                return Domain(TEACHING[name], 'in', offers.ids)
            related = {'term': 'term_id', 'curriculum.line': 'line_id', 'subject': 'line_id.subject_id'}
            return Domain('id', 'in', offers.mapped(related[name]).ids) if name in related else Domain.FALSE
        if role not in SCOPES:
            return Domain.FALSE
        if role == 'hod' and name == 'hod':
            return Domain('user_id', '=', self.env.uid) & Domain('status', '=', 'active')
        scope = (grants._headed() if role == 'hod' else grants.mapped(SCOPES[role]).filtered('active'))
        if not scope:
            return Domain.FALSE
        if role == 'hod':
            path = {'department': 'id', 'program': 'department_id', 'batch': 'department_id', 'semester': 'department_id'}.get(name)
        elif role == 'admissions':
            if name == 'batch':
                return (Domain('session_id', 'in', scope.session_id.ids) & Domain('active', '=', True)
                        & Domain('status', '=', 'active') & Domain('program_id.admissions_ready', '=', True))
            if name == 'admission.session':
                return Domain('id', 'in', scope.session_id.ids)
            if name == 'duplicate.review':
                return (Domain('application_id.intake_id', 'in', scope.ids)
                        & Domain('candidate_id.intake_id', 'in', scope.ids))
            if name == 'academic.year':
                return Domain('id', 'in', scope.session_id.year_id.ids)
            if name == 'program':
                return Domain('id', 'in', scope.program_id.ids) & Domain('admissions_ready', '=', True)
            path = INTAKE.get(name)
        else:
            if name == 'enrollment':
                return Domain('registration_ids.term_id', 'in', scope.ids)
            if name in ('program', 'subject', 'curriculum.line', 'scale'):
                if name == 'scale':
                    return Domain('id', 'in', scope.scale_id.ids)
                lines = self.env['gt.cu.offering'].sudo().search([
                    ('company_id', '=', company.id), ('term_id', 'in', scope.ids)]).line_id
                return Domain('id', 'in', {'program': lines.program_id, 'subject': lines.subject_id,
                                           'curriculum.line': lines}[name].ids)
            path = TERM.get(name)
        return Domain(path, 'in', scope.ids) if path else Domain.FALSE

    @api.model
    def _access_domain(self, operation):
        native = super()._access_domain(operation)
        if self.env.su or native.is_false():
            return native
        grants = self.env['gt.cu.assignment']._current()
        # Intersect each role with its own operation before taking the union.
        # A Registrar read must never expand an Officer write to other intakes.
        permitted = {a.group_id for a in self.env['ir.access']._get_all_access().get(self._name, ())
                     if a.operation in IN_SELECTION[operation]}
        domains = [self._role_domain(role, grants) for role in set(grants.mapped('role'))
                   if self.env.ref(PREFIX + role).id in permitted]
        if (operation == 'read' and self._name in ('gt.cu.term', 'gt.cu.department', 'gt.cu.intake')
                and self.env.user.has_group('base.group_system')):
            domains.append(Domain.TRUE)
        return native & Domain('company_id', '=', self.env.company.id) & Domain.OR(domains)

    def _has_field_access(self, field, operation):
        if not super()._has_field_access(field, operation):
            return False
        if not self.env.su and field.groups and PREFIX in field.groups:
            return any(PREFIX + row.role in field.groups.split(',')
                       and (row.role not in SCOPES or row._scoped())
                       for row in self.env['gt.cu.assignment']._current())
        return True


class Menu(models.Model):
    _inherit = 'ir.ui.menu'

    def _college_groups(self):
        ids = set(self.env.user._get_group_ids())
        return {role: group.id for role, _ in ROLES + [('manager', '')]
                if (group := self.env.ref(PREFIX + role, raise_if_not_found=False)) and group.id in ids}

    # Core caches these three methods by global groups or uid. Only bypass
    # those wrappers for college staff, keeping the native menu traversal.
    def _visible_menu_ids(self, debug=False):
        groups = self._college_groups()
        if not groups:
            return super()._visible_menu_ids(debug)
        visible = super()._visible_menu_ids.__wrapped__(self, debug)
        grants = self.env['gt.cu.assignment']._current()
        active = {groups[r.role] for r in grants if r.role not in SCOPES or r._scoped()}
        root = self.env.ref('gt_college_university.college')
        branch = self.sudo().search([('id', 'child_of', root.id), ('id', 'in', list(visible))])
        department_menu = self.env.ref('gt_college_university.go_department')
        keep = set()
        for menu in branch.filtered('action'):
            required = set(menu.group_ids.ids)
            if (menu == department_menu and required.intersection(active) == {groups.get('faculty')}
                    and not self.env['gt.cu.department'].search_count([], limit=1)):
                continue
            if (required.intersection(groups.values()) and not required.intersection(active)
                    and not required.intersection(self.env.user._get_group_ids()).difference(groups.values())):
                continue
            while menu and menu.id not in keep:
                keep.add(menu.id)
                menu = menu.parent_id
        return visible.difference(branch.ids).union(keep)

    def load_web_menus(self, debug):
        # The menu GET precedes RPC context setup. Match web/core/user.js,
        # validating the cookie against membership before using its ordering.
        menu = self
        if request and self._college_groups():
            raw = request.httprequest.cookies.get('cids', '')
            try:
                ids = [int(value) for value in raw.split('-') if value]
            except ValueError:
                ids = []
            if ids and set(ids) <= set(self.env.user.company_ids.ids):
                menu = self.with_context(allowed_company_ids=ids)
        return super(Menu, menu).load_web_menus(debug)

    def load_menus(self, debug):
        if self._college_groups():
            return super().load_menus.__wrapped__(self, debug)
        return super().load_menus(debug)

    def load_menus_root(self):
        if self._college_groups():
            return super().load_menus_root.__wrapped__(self)
        return super().load_menus_root()
