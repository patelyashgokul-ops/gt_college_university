from io import BytesIO

from PIL import Image, ImageDraw

from odoo.tools.binary import BinaryBytes


def make_profile(env, sunrise):
    code, short, year, city, kind, principal, registrar, color = (
        ('SUNRISE', 'SCCT', '2010', 'Ahmedabad', 'affiliated', 'Dr. Meera Shah', 'Amit Desai', '#165980')
        if sunrise else
        ('RIVERBANK', 'RBC', '2015', 'Surat', 'autonomous', 'Dr. Kiran Patel', 'Neha Joshi', '#08795c')
    )
    logo = Image.new('RGB', (120, 120), color)
    draw = ImageDraw.Draw(logo)
    draw.ellipse((7, 7, 113, 113), outline='white', width=3)
    draw.text((60, 60), short, anchor='mm', fill='white', font_size=26)
    stream = BytesIO()
    logo.save(stream, format='PNG')
    company = env['res.company'].create({
        'name': 'Sunrise College of Commerce & Technology' if sunrise else 'Riverbank College',
        'country_id': env.ref('base.in').id, 'state_id': env.ref('base.state_in_gj').id,
        'city': city, 'currency_id': env.ref('base.INR').id,
        'logo': BinaryBytes(stream.getvalue(), 'logo.png'),
    })
    company.email = f'office@{code.lower()}.example'
    people = env['res.partner'].create([{'name': person, 'company_id': company.id}
                                        for person in (principal, registrar)])
    return env['gt.cu.institution'].with_company(company).create({
        'code': code, 'short_name': short, 'established_year': year, 'institution_type': kind,
        'principal_id': people[0].id, 'registrar_id': people[1].id,
        'header_text': f'{short} Academic Office', 'footer_text': f'{short} Registry',
        'signatory_name': principal, 'signatory_designation': 'Principal',
    })
