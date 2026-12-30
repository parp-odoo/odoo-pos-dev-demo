{
    'name': 'POS Adyen Simulator',
    'version': '1.2.0',
    'category': 'Sales/Point of Sale',
    'summary': 'Route POS Adyen traffic to the local Adyen terminal simulator (development only)',
    'description': """
Development helper: when installed, the POS Adyen integration talks to the Adyen
simulator (simulators/adyen-terminal/server.py) instead of adyen.com, and the
simulator sends its webhooks back to this database. Set the system parameter
``pos_adyen_simulator.url`` to the simulator URL as seen from the Odoo server.

Never install this module on a production database.
""",
    'depends': ['pos_adyen'],
    'data': [
        'data/ir_config_parameter.xml',
        'views/pos_payment_method_views.xml',
    ],
    'demo': [
        'data/demo_data.xml',
    ],
    'author': 'Odoo S.A.',
    'license': 'LGPL-3',
}
