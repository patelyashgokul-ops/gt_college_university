# College & University Management System

Golok Technology · Odoo 20 Community · USD 449 · OPL-1

[Schedule Demo](mailto:patelyash.gokul@gmail.com?subject=Schedule%20Demo%20-%20College%20%26%20University%20Management%20System&body=Please%20Schedule%20Demo%20for%20College%20%26%20University%20Management%20System%20%28gt_college_university%29.)
 | [Support](mailto:patelyash.gokul@gmail.com)

## Installation and setup

1. Back up the database and filestore as a pair. Extract the single gt_college_university folder into an addons directory, restart Odoo, update the Apps list and install the application. Check that the Odoo service can run wkhtmltopdf. The dependencies are base, web, mail, account and base_report_wkhtmltox.
2. Configure one institution per company, the company currency, chart of accounts, customer taxes, sales journal and tuition products. A tax-exempt product may have an empty sales tax set. Verify the fiscal position before posting.
3. In Settings → Users, assign internal users only. Academic Manager maintains configuration. Admissions verifies evidence and ranks candidates. Registrar offers places, admits, records selections and issues transcripts. Faculty enters marks for assigned sittings. Examiner schedules and reviews. Finance prepares charges and needs independent Invoicing rights. Give users only their required companies and roles. Combined roles grant the union of their read permissions. Never combine a sitting's author and approver.
4. Choose the institution in the company switcher. Open College → Configuration. Create and activate a department, program and subjects in that order. Codes are uppercase and unique per model and company. Use separate subject codes for distinct subjects. Use Archive for retired records. Keep current teaching assignments active.
5. Optionally activate a grading scale. Create a term with inclusive dates and a positive credit limit. Its dates control registration and exam scheduling. Create and activate one curriculum line per program, version and subject. Use the same version text across a cohort. For a required subject leave the elective group empty and the count at zero. For electives give every member of a group the same positive selection count. Prerequisites must occur earlier.
6. Activate offerings with term, line, faculty and seats. Activate the intake with program, version, cohort, capacity and inclusive application dates. Activation freezes its curriculum. Use a new version for changes. Check local merit rules and grades before rollout.

## Staff workflow

- In Admissions → Applications create a reference, choose the intake and contact, upload evidence and enter a score from 0 to 100. Verify and use Rank applicants. Ranks use descending score, ascending server submission timestamp, then reference. Runs retain input snapshots. Confirmed and offered places remain reserved. The registrar offers the highest remaining applicant, then admits. A reasoned withdrawal of an offer promotes the next candidate.
- In Academics → Select subjects choose the enrollment, term, semester and complete set of offerings. A prerequisite needs a published effective pass. A registrar can withdraw a roster entry with a reason before a charge or sitting exists. Reconfirm the complete remaining requirements with the replacement selection.
- In Billing → New term charge enter one code per obligation, a sales product, company sales journal and unit price. Odoo applies the configured tax treatment. Reusing the code opens the original obligation, including canceled or reversed invoices. Use the invoice for posting, payment, reconciliation, correction and credit notes. Unapplied credit shows the open amount of posted linked credit notes. Arrears do not block academics.
- In Examinations → Exam sittings assign an independent examiner and select Schedule to create first attempts for the roster. Faculty opens Unsubmitted marks, enters whole-number marks and submits. Leave both marks blank for an explicit absence unless an internal mark is carried. Examiner uses Awaiting review to publish or return with a reason. Only the designated reviewer may approve.
- The default scale uses internal 30 and written 70. F is 0–39, D 40–49, C 50–59, B 60–69 and A 70–100. Custom ordered bands must cover 0–100. The threshold starts a band. The scale and carry policy are copied at registration. A repeat needs a published unresolved failure or absence and a later same-subject sitting. Carry uses the immediately preceding present result when enabled. Absence earns zero. A pass closes the backlog. The earliest effective pass earns the original credits once.
- Faculty opens Correct on a published attempt, enters a reason and submits the revision for independent review. The previous result remains effective until approval. Resolve dependent registrations or carried marks through academic review before approval. Corrections preserve history.
- In Records → Issue transcript choose the enrollment. For a replacement, select the latest issue and enter a reason. Reprint retrieves the original private PDF. No automatic reissue occurs after corrections. A daily scheduled action checks up to 50 overdue marks and 50 reviews per institution. Check server logs for deferred reminders and rerun after resolving access or assignment issues.

## Recovery and boundaries

Test updates on a restored copy first. Stop concurrent writes, save the database, matching filestore and current addon, deploy the replacement and run an Odoo module upgrade. Compare issue numbers, original PDF bytes, results, credit totals and invoice references. If recovery is needed, restore the matching code, database and filestore together. Uninstall removes academic data. Never use it as an upgrade step. Retain backups according to institutional policy.

This staff application excludes portals, housing, transport, HR, quotas, transfers, GPA, grade improvement after passing, payment gateways, external reporting and legacy imports. Activated records are immutable apart from archiving. Plan a new offering for staffing changes. Dates use the server day. Use standard Odoo accounting controls for changes to draft invoices. This build does not automate downstream academic decisions.

