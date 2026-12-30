def migrate(cr, version):
    # The former active flag meant seat occupancy. Preserve ongoing academic work,
    # without attributing an activation decision to the original admissions officer.
    cr.execute("""
        UPDATE gt_cu_enrollment e
           SET student_status = CASE
                WHEN NOT e.active THEN 'cancelled'
                WHEN EXISTS (SELECT 1 FROM gt_cu_registration r WHERE r.enrollment_id=e.id)
                     OR e.student_id IS NULL THEN 'active'
                ELSE 'enrolled' END,
               status_since = COALESCE(e.cancelled_at::date, e.admission_date, e.create_date::date, CURRENT_DATE),
               status_version = 1
         WHERE COALESCE(status_version, 0) = 0
    """)
    cr.execute("""
        INSERT INTO gt_cu_status_event
            (company_id, enrollment_id, sequence, new_status, effective_date, reason, actor_id,
             recorded_at, create_uid, write_uid, create_date, write_date)
        SELECT company_id, id, 1, student_status, status_since,
               'Opening status from existing admission and registration records', 1,
               NOW() AT TIME ZONE 'UTC', 1, 1, NOW() AT TIME ZONE 'UTC', NOW() AT TIME ZONE 'UTC'
          FROM gt_cu_enrollment e WHERE e.status_version=1 AND NOT EXISTS
            (SELECT 1 FROM gt_cu_status_event h WHERE h.enrollment_id=e.id)
    """)
