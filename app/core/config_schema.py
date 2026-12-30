"""Descreve as configurações editáveis para o painel montar a tela.

Incluir uma opção nova: criar o campo em `Settings` e listá-lo aqui.
"""

from __future__ import annotations

from typing import Any

from app.core.config import Settings
from app.sources.registry import SOURCE_INFO

Option = tuple[str, str]

SENIORITIES: list[Option] = [
    ("intern", "Estágio"),
    ("trainee", "Trainee"),
    ("entry_level", "Entry-level"),
    ("junior", "Júnior"),
    ("pleno", "Pleno"),
    ("senior", "Sênior"),
    ("staff", "Staff / liderança"),
]
MODALITIES: list[Option] = [
    ("remoto", "Remoto"),
    ("hibrido", "Híbrido"),
    ("presencial", "Presencial"),
]
WEEKDAYS: list[Option] = [
    ("mon", "Segunda"),
    ("tue", "Terça"),
    ("wed", "Quarta"),
    ("thu", "Quinta"),
    ("fri", "Sexta"),
    ("sat", "Sábado"),
    ("sun", "Domingo"),
]
AREAS = {
    "mlops": "MLOps",
    "ml_engineering": "Engenharia de ML",
    "data_engineering": "Engenharia de dados",
    "software_engineering": "Engenharia de software",
    "data_science": "Ciência de dados",
    "ai_engineering": "Engenharia de IA",
    "golang": "Golang",
    "backend": "Backend",
    "devops_platform": "DevOps / plataforma",
    "analytics_engineering": "Analytics engineering",
    "data_analyst": "Análise de dados",
}


def _f(key: str, type_: str, label: str, help_: str = "", **extra: Any) -> dict[str, Any]:
    return {"key": key, "type": type_, "label": label, "help": help_, **extra}


SECTIONS: list[dict[str, Any]] = [
    {
        "id": "profile",
        "title": "Perfil e filtro",
        "help": "Define quais vagas entram no banco. As que não passam são descartadas na coleta.",
        "fields": [
            _f("filter_enabled", "bool", "Descartar vagas fora do perfil"),
            _f("accepted_seniorities", "multi", "Senioridades aceitas", options=SENIORITIES),
            _f(
                "accept_unknown_seniority",
                "bool",
                "Aceitar vagas sem senioridade informada",
                "Muitas vagas não informam o nível.",
            ),
            _f("accepted_modalities", "multi", "Modalidades aceitas", options=MODALITIES),
            _f("accept_unknown_modality", "bool", "Aceitar vagas sem modalidade informada"),
            _f(
                "max_experience_years",
                "int",
                "Descartar a partir de quantos anos de experiência",
                unit="anos",
            ),
            _f(
                "blocked_keywords",
                "list",
                "Termos bloqueados",
                "Descarta a vaga se o termo aparecer no título ou na descrição.",
            ),
            _f(
                "non_tech_keywords",
                "list",
                "Termos de vaga não técnica",
                "Descarta se não houver nenhuma tecnologia; caso contrário, só perde pontos.",
            ),
        ],
    },
    {
        "id": "queries",
        "title": "Buscas",
        "help": "Termos pesquisados no LinkedIn, Gupy, Vagas.com e Programathor. "
        "As outras fontes trazem a lista completa, filtrada depois.",
        "fields": [
            _f("search_queries", "queries", "Termos de busca"),
            _f(
                "linkedin_use_boolean",
                "bool",
                "Usar também as buscas booleanas no LinkedIn",
                "As demais fontes não entendem AND/OR.",
            ),
        ],
    },
    {
        "id": "sources",
        "title": "Fontes",
        "help": "De onde as vagas são coletadas. Para adicionar uma fonte nova, use a tela Fontes.",
        "fields": [
            _f(
                "enabled_sources",
                "multi",
                "Fontes ativas na coleta automática",
                options=[(n, d) for n, (d, _) in SOURCE_INFO.items()],
            ),
            _f("source_timeout", "int", "Tempo limite por requisição", unit="s"),
            _f("source_workers", "int", "Fontes lidas ao mesmo tempo"),
            _f(
                "linkedin_locations",
                "list",
                "LinkedIn: localizações",
                "Cada busca usa uma localização, em rodízio.",
            ),
            _f("linkedin_max_queries", "int", "LinkedIn: buscas por coleta"),
            _f("linkedin_max_per_query", "int", "LinkedIn: vagas por busca"),
            _f("jobicy_geos", "list", "Jobicy: países", "Em inglês, como spain ou usa."),
            _f("jobicy_count", "int", "Jobicy: vagas por país"),
            _f(
                "greenhouse_boards",
                "list",
                "Greenhouse: empresas",
                "Identificador no endereço boards.greenhouse.io/EMPRESA.",
            ),
            _f("greenhouse_max_per_board", "int", "Greenhouse: vagas por empresa"),
            _f("getonbrd_pages", "int", "Get on Board: páginas por coleta"),
            _f("landingjobs_remote", "bool", "Landing.jobs: incluir vagas remotas"),
            _f("landingjobs_countries", "list", "Landing.jobs: países", "Sigla, como PT ou ES."),
            _f("br_max_queries", "int", "Fontes brasileiras: buscas por coleta"),
            _f("br_max_per_query", "int", "Fontes brasileiras: vagas por busca"),
        ],
    },
    {
        "id": "scoring",
        "title": "Pontuação",
        "help": "A nota soma base, senioridade, área, modalidade e tecnologias, menos as "
        "penalidades, e fica entre 0 e 100. Mudanças valem para as próximas coletas; "
        "use “Reaplicar a todas as vagas” para as antigas.",
        "fields": [
            _f("score_base", "int", "Pontos de base"),
            _f("seniority_scores", "map", "Senioridade", labels=dict(SENIORITIES), fixed=True),
            _f(
                "modality_scores",
                "map",
                "Modalidade",
                labels={**dict(MODALITIES), "remoto_brasil": "Remoto (Brasil/LatAm)"},
                fixed=True,
            ),
            _f(
                "area_scores",
                "map",
                "Área",
                "Vale só a área de maior pontuação. Áreas novas são buscadas pelo nome.",
                labels=AREAS,
            ),
            _f(
                "tech_scores",
                "map",
                "Tecnologias",
                "Tecnologias novas são buscadas pelo nome exato no texto da vaga.",
            ),
            _f("tech_default_points", "int", "Pontos de tecnologia fora da lista"),
            _f("tech_cap", "int", "Máximo de pontos por tecnologias"),
            _f(
                "require_technical_match",
                "bool",
                "Exigir área ou tecnologia",
                "Sem área reconhecida no título nem tecnologias suficientes, a nota fica "
                "abaixo do score mínimo.",
            ),
            _f(
                "min_technologies",
                "int",
                "Tecnologias suficientes",
                "Quantas da lista acima valem como aderência quando o título não cita uma área.",
            ),
            _f(
                "experience_penalty_years",
                "int",
                "Penalizar a partir de quantos anos de experiência",
                unit="anos",
            ),
            _f("experience_penalty", "int", "Penalidade por experiência", unit="pontos"),
            _f(
                "onsite_penalty",
                "int",
                "Penalidade extra por presencial",
                "Soma-se aos pontos de modalidade.",
                unit="pontos",
            ),
            _f(
                "non_tech_penalty",
                "int",
                "Penalidade por termo não técnico",
                "Só conta quando o termo está no título.",
                unit="pontos",
            ),
            _f("band_excellent", "int", "“Excelente” a partir de"),
            _f("band_very_relevant", "int", "“Muito relevante” a partir de"),
            _f("band_relevant", "int", "“Relevante” a partir de"),
            _f("band_maybe", "int", "“Talvez relevante” a partir de"),
        ],
    },
    {
        "id": "llm",
        "title": "LLM",
        "help": "Segunda opinião, só para vagas que já atingiram o score mínimo.",
        "fields": [
            _f("llm_enabled", "bool", "Usar LLM"),
            _f(
                "llm_provider",
                "select",
                "Provedor",
                options=[
                    ("auto", "Automático (Ollama, depois OpenAI)"),
                    ("ollama", "Ollama"),
                    ("openai", "OpenAI"),
                    ("disabled", "Desativado"),
                ],
            ),
            _f(
                "llm_candidate_profile",
                "textarea",
                "Seu perfil",
                "Completa a frase “classificador de vagas para um candidato…”. "
                "Quanto mais específico, melhor a análise.",
            ),
            _f("llm_weight", "int", "Peso do LLM na nota final", unit="%"),
            _f(
                "llm_ignore_keeps_heuristic",
                "bool",
                "Manter a nota se o LLM sugerir ignorar uma vaga muito relevante",
                "Desligado, a opinião do LLM reduz a nota também nesses casos.",
            ),
            _f(
                "llm_throttle_seconds",
                "int",
                "Intervalo entre análises",
                "As vagas esperam a vez; nenhuma é pulada.",
                unit="s",
            ),
            _f(
                "llm_max_per_run",
                "int",
                "Análises por coleta",
                "As de maior nota vão primeiro. O resto fica para a coleta seguinte.",
            ),
            _f("ollama_base_url", "text", "Ollama: endereço"),
            _f("ollama_model", "text", "Ollama: modelo"),
            _f("ollama_api_key", "secret", "Ollama: chave de API", "Só para o Ollama Cloud."),
            _f("ollama_timeout", "int", "Ollama: tempo limite", unit="s"),
            _f("openai_model", "text", "OpenAI: modelo"),
            _f("openai_api_key", "secret", "OpenAI: chave de API"),
            _f("openai_base_url", "text", "OpenAI: endereço", "Vazio usa o oficial."),
        ],
    },
    {
        "id": "notifications",
        "title": "Notificações",
        "help": "Quando e por onde você é avisado.",
        "fields": [
            _f(
                "immediate_threshold",
                "int",
                "Avisar na hora a partir do score",
                "Cada vaga com essa nota vira uma mensagem, até o limite por dia.",
            ),
            _f(
                "immediate_daily_limit",
                "int",
                "Máximo de avisos imediatos por dia",
                "As melhores vão na hora; as demais concorrem ao resumo. Use 0 para só o resumo.",
            ),
            _f(
                "score_threshold",
                "int",
                "Score mínimo",
                "Entre este valor e o de cima, a vaga vai no resumo diário. "
                "Também define quais passam pelo LLM e aparecem em Recomendadas.",
            ),
            _f("telegram_enabled", "bool", "Telegram ativo"),
            _f("telegram_bot_token", "secret", "Telegram: token do bot"),
            _f("telegram_chat_id", "text", "Telegram: ID do chat"),
            _f(
                "telegram_buttons",
                "bool",
                "Telegram: botões nas mensagens",
                "Salvar, Candidatei e Descartar direto na conversa.",
            ),
            _f("telegram_throttle_seconds", "int", "Telegram: intervalo entre mensagens", unit="s"),
            _f("email_enabled", "bool", "Email ativo"),
            _f("smtp_host", "text", "Email: servidor SMTP"),
            _f("smtp_port", "int", "Email: porta", "587 usa STARTTLS e 465 usa TLS direto."),
            _f("smtp_username", "text", "Email: usuário"),
            _f("smtp_password", "secret", "Email: senha"),
            _f("smtp_from", "text", "Email: remetente"),
            _f("smtp_to", "text", "Email: destinatário"),
        ],
    },
    {
        "id": "schedule",
        "title": "Agenda",
        "help": "Coleta automática, resumo diário, lembretes e resumo semanal. "
        "Mudanças valem em até 20 segundos.",
        "fields": [
            _f("scheduler_enabled", "bool", "Coletar automaticamente", "Também liga o resumo."),
            _f("scheduler_interval_minutes", "int", "Intervalo entre coletas", unit="min"),
            _f("scheduler_collect_on_start", "bool", "Coletar ao iniciar a aplicação"),
            _f("digest_enabled", "bool", "Enviar resumo diário"),
            _f("digest_time", "time", "Horário do resumo"),
            _f("digest_limit", "int", "Vagas por resumo"),
            _f(
                "followup_enabled",
                "bool",
                "Lembrar candidaturas paradas",
                "Avisa no horário do resumo, com botões para marcar entrevista ou encerrar.",
            ),
            _f(
                "followup_days",
                "int",
                "Lembrar depois de quantos dias sem mudança",
                "Se nada mudar, o lembrete se repete no mesmo intervalo.",
                unit="dias",
            ),
            _f(
                "weekly_summary_enabled",
                "bool",
                "Enviar resumo semanal das candidaturas",
                "Candidaturas, entrevistas e vagas do exterior dos últimos 7 dias.",
            ),
            _f("weekly_summary_day", "select", "Dia do resumo semanal", options=WEEKDAYS),
            _f("display_timezone", "text", "Fuso horário", "Ex.: America/Sao_Paulo."),
            _f(
                "display_date_format",
                "text",
                "Formato de data nas mensagens",
                "Padrão strftime, como %d/%m/%Y às %H:%M.",
            ),
        ],
    },
]

FIELDS: dict[str, dict[str, Any]] = {f["key"]: f for s in SECTIONS for f in s["fields"]}


def bounds(key: str) -> dict[str, int]:
    """Limites numéricos declarados no campo do Settings."""
    out: dict[str, int] = {}
    for meta in Settings.model_fields[key].metadata:
        for attr, name in (("ge", "min"), ("le", "max")):
            if hasattr(meta, attr):
                out[name] = getattr(meta, attr)
    return out
