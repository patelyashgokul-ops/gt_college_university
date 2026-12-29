{
    'name': 'College & University',
    'description': 'College & University Management System',
    'summary': 'Manage admissions, semester credits, fees, examinations, re-exams and academic transcripts.',
    'version': '20.0.1.13.0',
    'images': [
        'static/description/banner.png',
        'static/description/overview.png',
        'static/description/applications.png',
        'static/description/publication.png',
    ],
    'author': 'Golok Technology',
    'support': 'patelyash.gokul@gmail.com',
    'category': 'Education and Training',
    'license': 'OPL-1',
    'price': 449.0,
    'currency': 'USD',
    'depends': ['base', 'web', 'mail', 'account', 'base_report_wkhtmltox'],
    'data': [
        'security/groups.xml', 'security/ir.access.csv',
        'views/college.xml', 'views/report.xml',
        'views/institution.xml', 'report/institution.xml', 'views/assignment.xml', 'views/history.xml',
        'views/academic.xml', 'views/department.xml', 'views/batch.xml', 'views/faculty.xml', 'views/subject.xml',
    ],
    'demo': ['demo/allocation.xml'],
    'assets': {
        'web.assets_backend': [
            'gt_college_university/static/src/js/institution.js',
            'gt_college_university/static/src/xml/institution.xml',
            'gt_college_university/static/src/scss/institution.scss',
            'gt_college_university/static/src/dashboard.js',
            'gt_college_university/static/src/dashboard.xml',
        ],
    },
    'application': True,
    'installable': True,
    'auto_install': False,
}

