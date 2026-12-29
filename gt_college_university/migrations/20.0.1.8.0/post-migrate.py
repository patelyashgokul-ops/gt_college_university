import logging

from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    grants = env['gt.cu.assignment'].search([
        ('role', '=', 'hod'), ('department_id', '!=', False), ('revoked_on', '=', False),
        ('department_id.active', '=', True), ('department_id.state', '=', 'active')])
    for dept, group in grants.grouped('department_id').items():
        for grant in group:
            if any(other != grant and (not other.date_to or other.date_to >= grant.date_from)
                   and (not grant.date_to or grant.date_to >= other.date_from) for other in group):
                logging.getLogger(__name__).warning("Review overlapping legacy HOD grant %s", grant.id)
                continue
            if env['gt.cu.hod'].search_count([('grant_id', '=', grant.id)]):
                continue
            row = dept.with_company(dept.company_id)
            head = row._new('hod', name='LEGACY-%s' % grant.id, department_id=row.id, grant_id=grant.id,
                            user_id=grant.user_id.id, date_from=grant.date_from, date_to=grant.date_to,
                            notes='Migrated from scoped grant GRANT-%s' % grant.id)
            cr.execute("UPDATE gt_cu_hod SET create_uid=%s, create_date=%s WHERE id=%s",
                       [grant.create_uid.id, grant.create_date, head.id])
            row._record_event('appointed', row._snapshot(), reference=head.name, automated=True,
                              effective=head.date_from, leadership=(None, head))
