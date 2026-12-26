from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    for reg in env['gt.cu.registration'].search([('attempt_ids.current_id', '!=', False)], order='id'):
        reg._rebuild()
