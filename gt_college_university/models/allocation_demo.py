from datetime import date

from odoo import api, fields, models

from . import roles


class DemoCurriculum(models.Model):
    _inherit = 'gt.cu.allocation'

    @api.model
    def _demo_curriculum(self):
        if not self.env.su or self.env.ref('gt_college_university.demo_allocation', False):
            return
        # Replay the fictional semester in this execution context only.
        token = roles._demo_date.set(date(2026, 9, 15))
        try:
            self._sunrise()
        finally:
            roles._demo_date.reset(token)

    def _sunrise(self):
        def register(key, record):
            self.env['ir.model.data'].create(dict(module='gt_college_university', name='demo_' + key,
                                                 model=record._name, res_id=record.id, noupdate=True))
            return record

        company = register('sunrise', self.env['res.company'].create(
            dict(name='Sunrise College of Commerce & Technology')))
        env = self.with_context({}, allowed_company_ids=company.ids, no_reset_password=True).env
        register('institution', env['gt.cu.institution'].create(dict(code='SUNRISE')))

        def user(login, name, role):
            u = register(login, env['res.users'].create(dict(
                login='cu.' + login + '@sunrise.example', name=name, company_id=company.id,
                company_ids=[fields.Command.set(company.ids)],
                group_ids=[fields.Command.set(env.ref('base.group_user').ids)])))
            register(login + '_role', env['gt.cu.assignment'].create(dict(user_id=u.id, role=role)))
            return u

        registrar = user('registrar', 'Sunrise Registrar', 'registrar')
        head = user('anita', 'Dr. Anita Shah', 'hod')
        reg = self.with_env(env).with_user(registrar).env
        hod = self.with_env(env).with_user(head).env
        cs = register('cs', reg['gt.cu.department'].create(dict(name='Computer Science', code='CS')))
        cs.action_activate()
        act = cs.action_assign()
        reg[act['res_model']].with_context(**act['context']).create(dict(user_id=head.id)).action_confirm()
        year = register('year', reg['gt.cu.academic.year'].create(dict(
            name='2026-27', code='AY26', start_date='2026-07-01', end_date='2027-06-30')))
        year.action_open()
        year.action_current()
        program = register('bca', reg['gt.cu.program'].create(dict(
            name='Bachelor of Computer Applications', code='BCA', department_id=cs.id, level='undergraduate',
            duration=3, total_semesters=6, required_credits=120, admissions_enabled=True)))
        program.action_activate()
        batch = register('batch', reg['gt.cu.batch'].create(dict(
            program_id=program.id, year_id=year.id, name='BCA 2026–29 — Batch A', code='A')))
        batch.action_activate()
        term = register('semester', reg['gt.cu.semester'].create(dict(
            batch_id=batch.id, year_id=year.id, number=1, start_date='2026-07-01', end_date='2026-12-31')))
        term.action_open()
        assignments = {}
        for key, name in [('kamal', 'Prof. Kamal Patel'), ('neha', 'Prof. Neha Desai')]:
            actor = user(key, name, 'faculty')
            profile = register(key + '_faculty', reg['gt.cu.faculty'].create(dict(
                name=name, user_id=actor.id, department_id=cs.id, designation='professor',
                faculty_type='full', qualification='PhD')))
            profile.action_activate()
            action = hod['gt.cu.teaching.wizard'].create(dict(
                faculty_id=profile.id, department_id=cs.id, program_id=program.id, batch_id=batch.id,
                semester_id=term.id, year_id=year.id, date_from=term.start_date, date_to=term.end_date)).action_confirm()
            assignments[key] = register(key + '_teaching', hod['gt.cu.teaching'].browse(action['res_id']))
        allocation = register('allocation', hod[self._name].create(dict(semester_id=term.id)))
        group = register('skills', hod['gt.cu.elective'].create(dict(
            name='Skill Development Electives', code='ELEC01', allocation_id=allocation.id)))
        for code, title, kind, value in [
            ('CS101', 'Programming in C', 'combined', 4), ('MAT101', 'Mathematics', 'theory', 4),
            ('DB101', 'Database Management', 'theory', 4), ('ENG101', 'English', 'theory', 3),
            ('LAB101', 'Computer Practical', 'laboratory', 2), ('WEB101', 'Web Designing', 'combined', 3),
            ('MM101', 'Introduction to Multimedia', 'combined', 3),
        ]:
            elective = code in ('WEB101', 'MM101')
            subject = register(code, hod['gt.cu.subject'].create(dict(
                name=title, code=code, subject_type=kind, department_id=cs.id, credits=value, year_id=year.id,
                requirement='elective' if elective else 'compulsory')))
            subject.action_activate()
            register('line_' + code, hod['gt.cu.allocation.line'].create(dict(
                allocation_id=allocation.id, subject_id=subject.id, group_id=group.id if elective else False,
                assignment_id=assignments['kamal' if code == 'MAT101' else 'neha'].id)))
        allocation.action_confirm()

    @api.model
    def _demo_limits(self):
        if not self.env.su or self.env.ref('gt_college_university.demo_policy', False):
            return
        a = self.env.ref('gt_college_university.demo_allocation')
        actor = self.env.ref('gt_college_university.demo_registrar')
        token = roles._demo_date.set(date(2026, 9, 15))
        try:
            policies = self.env['gt.cu.policy'].with_context({}, allowed_company_ids=a.company_id.ids).with_user(actor)
            if policies.search_count([('semester_id', '=', a.semester_id.id)]):
                return
            policy = policies.create(dict(semester_id=a.semester_id.id, minimum=18, maximum=24))
            policy.action_validate()
            self.env['ir.model.data'].create(dict(module='gt_college_university', name='demo_policy',
                                                 model=policy._name, res_id=policy.id, noupdate=True))
        finally:
            roles._demo_date.reset(token)

