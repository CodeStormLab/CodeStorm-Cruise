import { Component, onWillStart, useState } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";
import { registry } from "@web/core/registry";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

/**
 * Elenco degli LLM definiti nel file .env (variabili LLM_<CODICE>_*), mostrato
 * nelle impostazioni. Il pulsante di ogni riga lancia una chiamata minima
 * all'LLM e ne mostra lo stato. Non salva nulla e non modifica il form.
 */
export class CruiseAssistantLlmStatus extends Component {
    static template = "codestorm_cruise_assistant.LlmStatus";
    static props = { ...standardWidgetProps };

    setup() {
        this.state = useState({ loading: true, error: "", providers: [] });
        onWillStart(() => this.load());
    }

    async load() {
        try {
            const providers = await rpc("/cruise_assistant/llm/list");
            this.state.providers = providers.map((p) => ({
                ...p,
                status: p.has_key ? "idle" : "nokey",
                message: "",
            }));
        } catch (e) {
            this.state.error = (e.data && e.data.message) || e.message || "Errore";
        } finally {
            this.state.loading = false;
        }
    }

    async test(provider) {
        if (provider.status === "running") {
            return;
        }
        provider.status = "running";
        provider.message = "";
        try {
            const res = await rpc("/cruise_assistant/llm/test", { code: provider.code });
            provider.status = res.ok ? "ok" : "error";
            provider.message = res.ok ? `Attivo · ${res.seconds} s` : res.message;
        } catch (e) {
            provider.status = "error";
            provider.message = (e.data && e.data.message) || e.message || "Errore";
        }
    }

    statusText(provider) {
        switch (provider.status) {
            case "running": return "Verifica in corso…";
            case "ok": return "✔ " + provider.message;
            case "error": return "✘ " + provider.message;
            case "nokey": return "API key mancante nel file .env";
            default: return "Non verificato";
        }
    }

    statusClass(provider) {
        return {
            ok: "text-success",
            error: "text-danger",
            nokey: "text-warning",
        }[provider.status] || "text-muted";
    }
}

registry.category("view_widgets").add("cruise_assistant_llm_status", {
    component: CruiseAssistantLlmStatus,
});
