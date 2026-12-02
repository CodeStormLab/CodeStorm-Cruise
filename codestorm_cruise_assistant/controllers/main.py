import json
import logging
import time

from odoo import fields, http
from odoo.exceptions import AccessError, UserError
from odoo.http import request

from ..models.res_config_settings import (
    CRUISE_CARDS_PROMPT, DEFAULT_SYSTEM_PROMPT, PARAM_PREFIX,
)
from ..services.agent import AgentError, ping_provider, run_turn
from ..services.providers import default_provider, load_providers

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
    # Stato degli LLM (sezione delle impostazioni, solo amministratori)
    # ------------------------------------------------------------------
    @staticmethod
    def _check_admin():
        if not request.env.user.has_group('base.group_system'):
            raise AccessError("Solo gli amministratori possono verificare gli LLM.")

    @staticmethod
    def _model_for(code, info):
        icp = request.env['ir.config_parameter'].sudo()
        return icp.get_param(PARAM_PREFIX + 'model_' + code) or info['default_model']

    @http.route('/cruise_assistant/llm/list', type='jsonrpc', auth='user')
    def llm_list(self):
        """LLM definiti nel file .env (variabili LLM_<CODICE>_*)."""
        self._check_admin()
        return [{
            'code': code,
            'label': info['label'],
            'type': info['type'],
            'model': self._model_for(code, info),
            'has_key': bool(info['api_key']),
        } for code, info in load_providers().items()]

    @http.route('/cruise_assistant/llm/test', type='jsonrpc', auth='user')
    def llm_test(self, code):
        """Chiamata minima all'LLM indicato per verificarne lo stato."""
        self._check_admin()
        info = load_providers().get(code)
        if not info:
            return {'ok': False, 'message': "LLM non più presente nel file .env."}
        start = time.monotonic()
        try:
            ping_provider(info, self._model_for(code, info))
        except AgentError as e:
            return {'ok': False, 'message': str(e)}
        except Exception as e:
            _logger.exception("Cruise assistant: verifica dell'LLM %s fallita", code)
            return {'ok': False, 'message': f"Errore inatteso: {e}"}
        return {'ok': True, 'seconds': round(time.monotonic() - start, 1)}

    # ------------------------------------------------------------------
    @staticmethod
    def _config():
        icp = request.env['ir.config_parameter'].sudo()

        def get(key, default=''):
            return icp.get_param(PARAM_PREFIX + key) or default

        providers = load_providers()
        provider = get('provider')
        if provider not in providers:
            provider = default_provider(providers)
        if not provider:
            raise UserError("Nessun LLM configurato: aggiungi le variabili LLM_<CODICE>_* nel file .env.")
        return {
            'provider': provider,
            'model': get('model_' + provider, providers[provider]['default_model']),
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
