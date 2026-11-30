import json
import logging

from odoo import fields, http
from odoo.exceptions import UserError
from odoo.http import request

from ..models.res_config_settings import (
    CRUISE_CARDS_PROMPT, DEFAULT_SYSTEM_PROMPT, PARAM_PREFIX,
)
from ..services.agent import AgentError, run_turn
from ..services.providers import DEFAULT_PROVIDER, PROVIDERS

_logger = logging.getLogger(__name__)

MAX_MESSAGE_CHARS = 20000
STALE_HOURS = 12   # conversazioni inattive da più ore vengono eliminate


class CruiseAssistantController(http.Controller):

    # ------------------------------------------------------------------
    # Pagina web
    # ------------------------------------------------------------------
    @http.route('/cruise_assistant', type='http', auth='user', methods=['GET'])
    def chat_page(self, **kw):
        # Le conversazioni non vengono salvate: la pagina cancella la sua
        # quando viene chiusa. Qui si rimuovono quelle rimaste (pagina chiusa
        # senza riuscire ad avvisare il server, o create prima di questa regola).
        request.env['cruise.assistant.conversation'].search([
            ('user_id', '=', request.env.uid),
            ('write_date', '<', fields.Datetime.subtract(fields.Datetime.now(), hours=STALE_HOURS)),
        ]).unlink()
        return request.render('codestorm_cruise_assistant.chat_page', {
            'user_name': request.env.user.name,
        })

    @http.route('/cruise_assistant/home', type='http', auth='user', methods=['GET'])
    def home_page(self, **kw):
        return request.render('codestorm_cruise_assistant.home_page', {})

    # ------------------------------------------------------------------
    # API JSON-RPC usate dalla pagina
    # ------------------------------------------------------------------
    def _conversation(self, conversation_id):
        conv = request.env['cruise.assistant.conversation'].browse(int(conversation_id)).exists()
        if not conv:
            raise UserError("Conversazione non trovata.")
        conv.check_access('read')
        return conv

    @http.route('/cruise_assistant/delete', type='jsonrpc', auth='user')
    def delete(self, conversation_id):
        """Chiamata dalla pagina quando viene chiusa: la conversazione non va salvata."""
        conv = request.env['cruise.assistant.conversation'].browse(int(conversation_id)).exists()
        if conv:
            conv.check_access('unlink')
            conv.unlink()
        return True

    @http.route('/cruise_assistant/send', type='jsonrpc', auth='user')
    def send(self, message, conversation_id=None):
        text = (message or '').strip()
        if not text:
            raise UserError("Messaggio vuoto.")
        if len(text) > MAX_MESSAGE_CHARS:
            raise UserError("Messaggio troppo lungo.")

        Conversation = request.env['cruise.assistant.conversation']
        conv = self._conversation(conversation_id) if conversation_id else Conversation

        config = self._config()
        # Lo storico API ha un formato diverso per ogni provider: se la
        # conversazione è nata con un altro provider si riparte senza contesto.
        history = (conv.get_api_history()
                   if conv and conv.api_provider == config['provider'] else [])
        try:
            result = run_turn(config, history, text)
        except AgentError as e:
            return {'error': str(e)}
        except Exception:
            _logger.exception("Errore inatteso nel Cruise Assistant")
            return {'error': "Errore inatteso, controlla il log del server."}

        if not conv:
            conv = Conversation.create({'name': text[:60] + ('…' if len(text) > 60 else '')})
        Message = request.env['cruise.assistant.message']
        new_msgs = Message.create(
            [{'conversation_id': conv.id, 'role': 'user', 'content': text}]
            + [dict(ev, conversation_id=conv.id) for ev in result.events])
        conv.write({
            'api_history': json.dumps(result.history, ensure_ascii=False, default=str),
            'api_provider': config['provider'],
        })
        return {
            'conversation': conv.to_summary()[0],
            'messages': Message.to_client(new_msgs),
        }

    # ------------------------------------------------------------------
    @staticmethod
    def _config():
        icp = request.env['ir.config_parameter'].sudo()

        def get(key, default=''):
            return icp.get_param(PARAM_PREFIX + key) or default

        provider = get('provider', DEFAULT_PROVIDER)
        if provider not in PROVIDERS:
            provider = DEFAULT_PROVIDER
        return {
            'provider': provider,
            'model': get('model_' + provider, PROVIDERS[provider]['default_model']),
            'effort': get('effort', 'medium'),
            'mcp_url': get('mcp_url', 'http://localhost:8069/mcp'),
            'mcp_api_key': get('mcp_api_key'),
            'system_prompt': '%s\n\n%s\n\nUtente corrente: %s. Data odierna: %s.' % (
                get('system_prompt', DEFAULT_SYSTEM_PROMPT),
                CRUISE_CARDS_PROMPT,
                request.env.user.name,
                fields.Date.context_today(request.env.user),
            ),
        }
