def migrate(cr, version):
    # Preserve the original payload, actor and timestamp. Never infer a verification.
    cr.execute("""
        INSERT INTO gt_cu_application_document
            (company_id, application_id, kind, content, revision, current, status,
             uploaded_by, uploaded_at, create_uid, write_uid, create_date, write_date)
        SELECT a.company_id, a.id, d.kind, d.content, 1, TRUE, 'pending',
               a.submitted_by, a.submitted_at, a.create_uid, a.write_uid, NOW(), NOW()
          FROM gt_cu_application a
         CROSS JOIN LATERAL (VALUES ('photo', a.photo), ('identity_proof', a.identity_proof),
                                    ('evidence', a.evidence)) AS d(kind, content)
         WHERE a.state = 'submitted'
           AND NOT EXISTS (SELECT 1 FROM gt_cu_application_document v
                            WHERE v.application_id = a.id AND v.kind = d.kind)
    """)
