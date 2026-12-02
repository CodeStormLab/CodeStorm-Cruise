"""Adattatore per le API di tipo ``anthropic`` (Claude, SDK ``anthropic``)."""
from ..common import AgentError, Step, ToolCall, key_hint

MAX_TOKENS = 16000
# Modelli che accettano il fallback server-side sui rifiuti (fallbacks="default").
FALLBACK_MODELS = {
    'claude-opus-5-5', 'claude-opus-5', 'claude-sonnet-5-5',
    'claude-fable-5-1', 'claude-fable-5-2',
}
FALLBACK_BETA = 'server-side-fallback-2026-07-01'


def _detail(err):
    """Solo il testo dell'errore restituito dall'API, senza il JSON completo."""
    body = getattr(err, 'body', None)
    if isinstance(body, dict):
        message = (body.get('error') or {}).get('message')
        if message:
            return message
    return err.message


class AnthropicSession:
    def __init__(self, info, config, tools, history, user_text):
        try:
            import anthropic
        except ImportError as e:
            raise AgentError("Il pacchetto Python 'anthropic' non è installato "
                             "nel container Odoo.") from e
        self.anthropic = anthropic
        self.api_key = info['api_key']

        # Le key non legate a un workspace (es. service key) richiedono
        # l'header anthropic-workspace-id (LLM_<CODICE>_WORKSPACE_ID nel .env).
        headers = {}
        if info['workspace_id']:
            headers['anthropic-workspace-id'] = info['workspace_id']
        client_kwargs = {'api_key': self.api_key, 'default_headers': headers}
        if info['base_url']:
            client_kwargs['base_url'] = info['base_url']
        self.client = anthropic.Anthropic(**client_kwargs)

        self.messages = list(history) + [{'role': 'user', 'content': user_text}]
        model = config['model']
        self.request = {
            'model': model,
            'max_tokens': MAX_TOKENS,
            'system': config['system_prompt'],
            'thinking': {'type': 'adaptive'},
            'output_config': {'effort': config['effort']},
            'cache_control': {'type': 'ephemeral'},
        }
        if tools:
            self.request['tools'] = [{
                'name': t.name, 'description': t.description, 'input_schema': t.schema,
            } for t in tools]
        if model in FALLBACK_MODELS:
            self.request['betas'] = [FALLBACK_BETA]
            self.request['fallbacks'] = 'default'

    def _hint(self):
        return key_hint(self.api_key)

    def ping(self):
        """Chiamata minima per verificare il servizio: 1 carattere in
        ingresso e al massimo 1 token in uscita."""
        self._call(lambda: self.client.messages.create(
            model=self.request['model'], max_tokens=1,
            messages=[{'role': 'user', 'content': '.'}]))

    def step(self):
        response = self._call(lambda: self.client.beta.messages.create(
            messages=self.messages, **self.request))
        return self._handle(response)

    def _call(self, fn):
        """Esegue la chiamata API traducendo gli errori in AgentError."""
        anthropic = self.anthropic
        try:
            return fn()
        except anthropic.AuthenticationError as e:
            raise AgentError(f"API key Anthropic non valida. {self._hint()}") from e
        except anthropic.PermissionDeniedError as e:
            raise AgentError(f"API key Anthropic senza permessi: {_detail(e)} {self._hint()}") from e
        except anthropic.NotFoundError as e:
            raise AgentError(f"Modello Claude '{self.request['model']}' non trovato: {_detail(e)}") from e
        except anthropic.RateLimitError as e:
            raise AgentError("Limite di richieste Anthropic raggiunto, riprova tra poco.") from e
        except anthropic.BadRequestError as e:
            msg = f"Richiesta non valida: {_detail(e)}"
            text = msg.lower()
            if 'api key' in text or 'workspace' in text:
                msg += f" {self._hint()}"
            raise AgentError(msg) from e
        except anthropic.APIStatusError as e:
            raise AgentError(f"Errore API Anthropic ({e.status_code}): {_detail(e)}") from e
        except anthropic.APIConnectionError as e:
            raise AgentError("Impossibile contattare l'API Anthropic.") from e

    def _handle(self, response):
        # Il contenuto va rimandato invariato (thinking, fallback, tool_use...).
        self.messages.append({'role': 'assistant',
                              'content': [b.to_dict() for b in response.content]})
        text = '\n\n'.join(b.text for b in response.content if b.type == 'text').strip()
        calls = [ToolCall(b.id, b.name, b.input if isinstance(b.input, dict) else {})
                 for b in response.content if b.type == 'tool_use']

        if response.stop_reason == 'refusal':
            return Step(text, stop='refusal')
        if response.stop_reason == 'max_tokens':
            return Step(text, stop='max_tokens')
        if response.stop_reason == 'tool_use' and calls:
            return Step(text, calls, stop='tool')
        return Step(text)

    def add_results(self, results):
        # Tutti i tool_result in un unico messaggio utente.
        self.messages.append({'role': 'user', 'content': [{
            'type': 'tool_result', 'tool_use_id': call.id,
            'content': [{'type': 'text', 'text': output}], 'is_error': is_error,
        } for call, output, is_error in results]})

    def close_interrupted(self, text):
        self.messages.append({'role': 'assistant', 'content': [{'type': 'text', 'text': text}]})

    def history(self):
        return self.messages
