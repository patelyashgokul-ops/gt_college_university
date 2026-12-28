College & University Management System
======================================

Golok Technology | Odoo 20.0 Community | OPL-1 | USD 449

This development version adds an editable institution profile to the
released staff application. Existing tools cover admissions, registration,
fees, examination attempts, credit awards and transcript issuance. See
README.md for the original staff workflows and their limitations.

Installation
------------

Use an Odoo 20 Community server with PostgreSQL and the standard addons.
The direct dependencies are base, web, mail, account and
base_report_wkhtmltox. Configure wkhtmltopdf for PDF printing. Accounting
setup is required before billing.

#. Back up the database and matching filestore before upgrading.
#. Place gt_college_university in a configured addons directory, restart
   Odoo and update the Apps list in developer mode.
#. Search for College & University and install it, or upgrade the existing
   module in a staging copy first.
#. As a system administrator open College & University > Configuration >
   Institution. Choose the active company using the Odoo company selector.
   Set a unique code and institution type. Save the profile and use
   Preview Document to check branding. Changes to the name, contact details,
   address and logo update the Odoo company. Manage currency in Settings.

Scope
-----

Institution displays the current company only. Existing college roles retain
their staff menus. Detailed institution policies, expanded roles, online
applications, student self-service and GPA workflows are planned. This
build has not passed full release acceptance.

Support: patelyash.gokul@gmail.com
