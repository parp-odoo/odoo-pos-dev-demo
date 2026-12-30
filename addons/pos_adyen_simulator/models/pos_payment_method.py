from urllib.parse import urlencode

from odoo import Command, api, models

SIMULATOR_METHOD_NAME = 'Adyen Simulator'


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    def _get_adyen_simulator_url(self):
        return (self.env['ir.config_parameter'].sudo().get_str('pos_adyen_simulator.url') or '').rstrip('/')

    def _get_adyen_endpoints(self):
        simulator_url = self._get_adyen_simulator_url()
        if not simulator_url:
            return super()._get_adyen_endpoints()
        # Tells the simulator where to send its webhooks.
        query = urlencode({'odoo_url': self.get_base_url(), 'db': self.env.cr.dbname})
        # The caller formats these URLs with the environment (test or live).
        simulator_url, query = simulator_url.replace('%', '%%'), query.replace('%', '%%')
        return {
            operation: f'{simulator_url}/%s/{path}?{query}'
            for operation, path in {
                'terminal_request': 'async',
                'payment_status': 'sync',
                'display': 'sync',
                'adjust': 'pal/servlet/Payment/v52/adjustAuthorisation',
                'capture': 'pal/servlet/Payment/v52/capture',
            }.items()
        }

    def action_open_adyen_simulator(self):
        return {'type': 'ir.actions.act_url', 'url': '/pos_adyen_simulator/', 'target': 'new'}

    @api.model
    def _create_adyen_simulator_demo_method(self):
        """Add an "Adyen Simulator" terminal to the shops of the current company (demo databases)."""
        company = self.env.company
        configs = self.env['pos.config'].search([('company_id', '=', company.id)])
        journal = self.env['account.journal'].search([
            *self.env['account.journal']._check_company_domain(company),
            ('type', '=', 'bank'),
        ], limit=1)
        if not configs or not journal:
            return self
        method = self.search([('name', '=', SIMULATOR_METHOD_NAME), ('company_id', '=', company.id)], limit=1)
        if not method:
            method = self.create({
                'name': SIMULATOR_METHOD_NAME,
                'company_id': company.id,
                'type': 'bank',
                'journal_id': journal.id,
                'payment_method_type': 'terminal',
                'payment_provider': 'adyen',
                'adyen_api_key': 'simulator-key',
                'adyen_merchant_account': 'SimulatorPOS',
                # A terminal can only be used once across all companies.
                'adyen_terminal_identifier': f'V400m-{company.id:09d}',
                'adyen_test_mode': True,
            })
        configs.filtered(lambda c: method not in c.payment_method_ids).write({
            'payment_method_ids': [Command.link(method.id)],
        })
        return method
