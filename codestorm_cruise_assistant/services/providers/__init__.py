"""Registro dei provider LLM, letto dalle variabili d'ambiente (file .env).

Ogni LLM è una sezione di variabili con prefisso ``LLM_<CODICE>_``, dove
CODICE è fatto solo di lettere maiuscole e cifre:

    LLM_<CODICE>_TYPE          tipo di API: anthropic | gemini | openai (obbligatorio)
    LLM_<CODICE>_LABEL         nome mostrato nelle impostazioni di Odoo
    LLM_<CODICE>_API_KEY       API key
    LLM_<CODICE>_BASE_URL      endpoint (obbligatorio per il tipo openai)
    LLM_<CODICE>_MODEL         modello predefinito
    LLM_<CODICE>_WORKSPACE_ID  solo tipo anthropic: workspace per le key non legate a un workspace
    LLM_DEFAULT                codice del provider predefinito (facoltativo)

Per aggiungere un LLM basta una nuova sezione nel file .env, purché usi una
delle API supportate (la maggior parte dei provider è compatibile OpenAI).
Gli SDK vengono importati solo quando il provider viene usato.
"""
import logging
import os
import re

_logger = logging.getLogger(__name__)

API_TYPES = ('anthropic', 'gemini', 'openai')
_TYPE_VAR = re.compile(r'LLM_([A-Z0-9]+)_TYPE')


def load_providers(environ=None):
    """Restituisce {codice: info} per ogni LLM configurato, ordinati per nome."""
    env = os.environ if environ is None else environ
    providers = {}
    for var in env:
        match = _TYPE_VAR.fullmatch(var)
        if not match:
            continue
        code = match.group(1)

        def get(field, code=code):
            return (env.get(f'LLM_{code}_{field}') or '').strip()

        api_type = get('TYPE').lower()
        if api_type not in API_TYPES:
            _logger.warning("Cruise assistant: LLM_%s_TYPE=%r non valido (usa %s), ignorato.",
                            code, api_type, ', '.join(API_TYPES))
            continue
        if api_type == 'openai' and not get('BASE_URL'):
            _logger.warning("Cruise assistant: LLM_%s_BASE_URL mancante, provider ignorato.", code)
            continue
        providers[code.lower()] = {
            'code': code.lower(),
            'label': get('LABEL') or code.title(),
            'type': api_type,
            'env': f'LLM_{code}_API_KEY',
            'api_key': get('API_KEY'),
            'base_url': get('BASE_URL'),
            'default_model': get('MODEL'),
            'workspace_id': get('WORKSPACE_ID'),
        }
    return dict(sorted(providers.items(), key=lambda item: item[1]['label'].lower()))


def default_provider(providers, environ=None):
    """Provider predefinito: LLM_DEFAULT se valido, altrimenti il primo."""
    env = os.environ if environ is None else environ
    code = (env.get('LLM_DEFAULT') or '').strip().lower()
    if code in providers:
        return code
    return next(iter(providers), False)


def create_session(info, config, tools, history, user_text):
    if info['type'] == 'anthropic':
        from .anthropic_provider import AnthropicSession as cls
    elif info['type'] == 'gemini':
        from .gemini_provider import GeminiSession as cls
    else:
        from .openai_compat import OpenAICompatSession as cls
    return cls(info, config, tools, history, user_text)
