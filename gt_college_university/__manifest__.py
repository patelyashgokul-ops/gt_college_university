{
    'name': 'College & University Management System',
    'summary': 'Manage admissions, semester rosters, student fees and academic records',
    'version': '20.0.1.1.0',
    'author': 'Golok Technology',
    'support': 'patelyash.gokul@gmail.com',
    'category': 'Education',
    'license': 'OPL-1',
    'price': 449.0,
    'currency': 'USD',
    'depends': ['base', 'mail', 'account', 'base_report_wkhtmltox'],
    'data': [
        'security/groups.xml', 'security/ir.access.csv',
        'views/college.xml', 'views/report.xml',
    ],
    'application': True,
    'installable': True,
}
