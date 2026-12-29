def migrate(cr, version):
    # Legacy approved lines read the live master. Preserve their last known defaults once.
    cr.execute("""
        UPDATE gt_cu_curriculum_line l
           SET approved_name = s.name, approved_credits = s.credits
          FROM gt_cu_subject s
         WHERE l.subject_id = s.id AND l.state = 'active' AND l.approved_name IS NULL
    """)
