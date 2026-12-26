{
    'name': 'College & University Management System',
    'summary': 'Manage admissions, semester rosters, student fees and academic records',
    'version': '20.0.1.0.0',
    'author': 'Golok Technology',
    'support': 'patelyash.gokul@gmail.com',
    'category': 'Education',
    'license': 'OPL-1',
    'price': 449.0,
    'currency': 'USD',
    'depends': ['base', 'mail', 'account'],
    'data': [
        'security/groups.xml', 'security/ir.model.access.csv',
        'security/rules.xml', 'views/college.xml',
    ],
    'application': True,
    'installable': True,
}
