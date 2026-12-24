"""Marketplace de extensões/agentes declarativos da Pandora Astra.

Catálogo curado e fechado (sem publicação de terceiros nesta versão):
cada item é um manifesto declarativo no formato já validado por
``services.extensions`` — apenas modelos de prompt (``prompts.use``),
sem ferramentas webhook e sem nenhum código executável. Instalar um
item grava o manifesto em ``user_extensions`` (persistido por usuário,
isolado), reusando integralmente as regras existentes:

- cota de instaladas por plano (``PLAN_EXTENSION_LIMITS``, 429);
- ativar/desativar e remover a qualquer momento;
- renderização de prompt só com a extensão ativa e a permissão
  ``prompts.use`` concedida explicitamente na instalação;
- enviar o prompt gerado ao chat consome a cota diária de IA do plano
  (kind ``ai_message``), como qualquer mensagem.

Além da cota, alguns itens exigem plano mínimo (``min_plan``),
conferido no backend na instalação (403); o OWNER não tem essa trava.
Se o usuário fizer downgrade depois, o que já está instalado continua
instalado (mesma regra das demais cotas), mas novos itens acima do
plano voltam a ser recusados. Nenhum item é pago avulso: não há
cobrança no marketplace, só o plano da conta.
"""
from __future__ import annotations

from .quotas import effective_plan_id

import copy

from .. import db
from . import extensions as ext_svc
from .extensions import ExtensionError

PLAN_RANK = {"free": 0, "starter": 1, "creator": 2, "pro": 3,
             "ultra": 4, "business": 5}
PLAN_NAMES = {"free": "Grátis", "starter": "Starter", "creator": "Creator",
              "pro": "Pro", "ultra": "Ultra", "business": "Business"}

KINDS = {"agente": "Agente", "extensao": "Extensão"}


def _tpl(tid: str, title: str, template: str, variables: list[str]) -> dict:
    return {"id": tid, "title": title, "template": template,
            "variables": variables}


def _item(slug, kind, category, name, description, icon, tags, min_plan,
          templates, version="1.0.0"):
    return {
        "slug": slug, "kind": kind, "category": category, "name": name,
        "description": description, "icon": icon, "tags": tags,
        "min_plan": min_plan, "version": version,
        "author": "Pandora Astra",
        "manifest": {
            "id": slug, "name": name, "version": version,
            "description": description, "author": "Pandora Astra",
            "min_app_version": "0.6.0",
            "permissions": ["prompts.use"],
            "contributes": {"prompt_templates": templates, "tools": []},
        },
    }


CATALOG = [
    _item(
        "astra.resumo-rapido", "extensao", "Produtividade",
        "Resumo rápido",
        "Resume textos longos em tópicos, com os pontos de ação no fim.",
        "≡", ["resumo", "texto", "tópicos"], "free",
        [_tpl("resumir", "Resumir texto",
              "Resuma o texto abaixo em até {{topicos}} tópicos curtos, "
              "em português claro. Termine com uma linha 'Ações:' listando "
              "o que precisa ser feito, se houver.\n\n{{texto}}",
              ["texto", "topicos"])]),
    _item(
        "astra.revisor-texto", "agente", "Escrita",
        "Revisor de texto",
        "Agente que corrige ortografia e clareza sem mudar o seu tom, "
        "e explica as principais correções.",
        "✎", ["revisão", "português", "clareza"], "free",
        [_tpl("revisar", "Revisar texto",
              "Você é um revisor de português brasileiro. Revise o texto "
              "abaixo corrigindo ortografia, pontuação e clareza, sem "
              "mudar o tom nem o sentido. Entregue: 1) o texto revisado; "
              "2) uma lista curta das principais correções e o porquê.\n\n"
              "{{texto}}", ["texto"]),
         _tpl("reescrever", "Reescrever em outro tom",
              "Reescreva o texto abaixo em tom {{tom}}, mantendo todas "
              "as informações. Não invente dados novos.\n\n{{texto}}",
              ["texto", "tom"])]),
    _item(
        "astra.tutor-estudos", "agente", "Educação",
        "Tutor de estudos",
        "Explica qualquer tema passo a passo, com exemplo e um mini "
        "exercício para fixar.",
        "🎓", ["estudos", "explicação", "exercício"], "free",
        [_tpl("explicar", "Explicar um tema",
              "Você é um tutor paciente. Explique '{{tema}}' para alguém "
              "de nível {{nivel}}: comece pela ideia central em uma "
              "frase, depois detalhe passo a passo, dê um exemplo do "
              "dia a dia e termine com um exercício curto (sem a "
              "resposta).", ["tema", "nivel"]),
         _tpl("plano-estudo", "Plano de estudo",
              "Monte um plano de estudo de {{dias}} dias para aprender "
              "'{{tema}}', com metas diárias realistas de até 1 hora e "
              "uma revisão no último dia.", ["tema", "dias"])]),
    _item(
        "astra.gerador-ideias", "extensao", "Criatividade",
        "Gerador de ideias",
        "Gera ideias variadas para um tema, já com o próximo passo de "
        "cada uma.",
        "💡", ["ideias", "brainstorm", "criatividade"], "free",
        [_tpl("ideias", "Gerar ideias",
              "Gere {{quantidade}} ideias diferentes sobre '{{tema}}'. "
              "Para cada uma: título curto, uma frase de descrição e o "
              "primeiro passo prático. Evite ideias repetidas ou "
              "genéricas demais.", ["tema", "quantidade"])]),
    _item(
        "astra.tradutor", "extensao", "Produtividade",
        "Tradutor contextual",
        "Traduz mantendo o sentido e o tom, e sinaliza expressões sem "
        "equivalente direto.",
        "🌐", ["tradução", "idiomas"], "free",
        [_tpl("traduzir", "Traduzir texto",
              "Traduza o texto abaixo para {{idioma}}, mantendo sentido, "
              "tom e formatação. Se houver expressão sem equivalente "
              "direto, traduza da forma mais natural e sinalize com uma "
              "nota curta no fim.\n\n{{texto}}", ["texto", "idioma"])]),
    _item(
        "astra.roteiro-video", "agente", "Conteúdo",
        "Roteirista de vídeo curto",
        "Agente que monta roteiro de vídeo vertical com gancho nos "
        "primeiros segundos e chamada para ação.",
        "🎬", ["vídeo", "roteiro", "redes sociais"], "starter",
        [_tpl("roteiro", "Roteiro de vídeo",
              "Você é roteirista de vídeos curtos verticais. Crie um "
              "roteiro de até {{segundos}} segundos sobre '{{tema}}' "
              "para o público '{{publico}}': gancho forte nos 3 "
              "primeiros segundos, cenas numeradas com o que aparece na "
              "tela e a fala, e uma chamada para ação no fim. Sugira 5 "
              "hashtags.", ["tema", "publico", "segundos"])]),
    _item(
        "astra.criador-conteudo", "agente", "Conteúdo",
        "Criador de conteúdo",
        "Transforma um tema em post completo: título, texto, legenda e "
        "hashtags no seu tom.",
        "✦", ["post", "legenda", "marketing"], "starter",
        [_tpl("post", "Criar post",
              "Crie um post para {{rede}} sobre '{{tema}}', em tom "
              "{{tom}}. Entregue: título chamativo, texto do post, "
              "legenda curta e até 8 hashtags relevantes. Não prometa "
              "resultados nem invente números.",
              ["tema", "rede", "tom"])]),
    _item(
        "astra.planejador-negocios", "agente", "Negócios",
        "Planejador de negócios",
        "Agente que estrutura uma ideia de negócio: público, oferta, "
        "preço inicial e primeiros 30 dias.",
        "◆", ["negócio", "plano", "estratégia"], "creator",
        [_tpl("plano", "Estruturar ideia",
              "Você é um consultor de pequenos negócios. Estruture a "
              "ideia '{{ideia}}' (contexto: {{contexto}}): público-alvo, "
              "problema que resolve, oferta inicial simples, faixa de "
              "preço para testar e um plano de ação dos primeiros 30 "
              "dias, semana a semana. Seja prático e honesto sobre "
              "riscos.", ["ideia", "contexto"]),
         _tpl("concorrencia", "Olhar a concorrência",
              "Para o negócio '{{ideia}}', liste os tipos de concorrente "
              "que costumam existir, o que eles fazem bem e onde há "
              "espaço para se diferenciar sem gastar muito. Não invente "
              "nomes de empresas reais se não tiver certeza.",
              ["ideia"])]),
    _item(
        "astra.suporte-cliente", "agente", "Negócios",
        "Atendente de suporte",
        "Redige respostas cordiais e claras para clientes, no tom da "
        "sua empresa, sem prometer o que não foi combinado.",
        "💬", ["atendimento", "resposta", "cliente"], "creator",
        [_tpl("responder", "Responder cliente",
              "Você atende clientes da empresa '{{empresa}}' em tom "
              "{{tom}}. Escreva uma resposta para a mensagem abaixo: "
              "cordial, clara, com o próximo passo concreto. Não prometa "
              "prazo, desconto ou resultado que não esteja na mensagem. "
              "Se faltar informação, pergunte educadamente.\n\n"
              "Mensagem do cliente: {{mensagem}}",
              ["empresa", "tom", "mensagem"])]),
    _item(
        "astra.par-programacao", "agente", "Programação",
        "Par de programação",
        "Agente que explica código, encontra a causa provável de um "
        "erro e sugere a correção mínima.",
        "</>", ["código", "debug", "explicação"], "free",
        [_tpl("explicar-codigo", "Explicar código",
              "Explique o código abaixo em português simples: o que ele "
              "faz, como funciona passo a passo e onde estão os pontos "
              "frágeis.\n\n{{codigo}}", ["codigo"]),
         _tpl("corrigir-erro", "Diagnosticar erro",
              "Estou com este erro: {{erro}}\n\nCódigo envolvido:\n"
              "{{codigo}}\n\nAponte a causa mais provável, a correção "
              "mínima e como confirmar que resolveu.",
              ["erro", "codigo"])]),
    _item(
        "astra.analista-dados", "agente", "Dados",
        "Analista de dados",
        "Lê números que você colar e devolve leitura, padrões e "
        "próximas perguntas — sem inventar dado que não está lá.",
        "◔", ["dados", "análise", "relatório"], "pro",
        [_tpl("analisar", "Analisar números",
              "Você é um analista de dados cuidadoso. Analise os dados "
              "abaixo (contexto: {{contexto}}): resuma o que eles "
              "mostram, aponte padrões e valores fora da curva, e liste "
              "o que NÃO dá para concluir com esses dados. Nunca invente "
              "número que não esteja nos dados.\n\n{{dados}}",
              ["dados", "contexto"])]),
    _item(
        "astra.checklist-projeto", "extensao", "Produtividade",
        "Checklist de projeto",
        "Transforma um objetivo em checklist ordenada, com responsáveis "
        "e critérios de pronto.",
        "☰", ["checklist", "projeto", "organização"], "free",
        [_tpl("checklist", "Montar checklist",
              "Monte uma checklist para atingir o objetivo '{{objetivo}}' "
              "em {{prazo}}. Agrupe por fase, ordene por dependência e, "
              "para cada item, diga o critério de 'pronto'. Marque os 3 "
              "itens mais críticos.", ["objetivo", "prazo"])]),
    _item(
        "astra.formatador-markdown", "extensao", "Escrita",
        "Formatador Markdown",
        "Organiza texto solto em Markdown limpo, com títulos, listas e "
        "tabelas quando fizer sentido.",
        "#", ["markdown", "formatação", "documento"], "free",
        [_tpl("formatar", "Formatar em Markdown",
              "Reorganize o texto abaixo em Markdown limpo: títulos na "
              "hierarquia certa, listas onde houver enumeração e tabela "
              "onde houver dados comparáveis. Não mude o conteúdo nem "
              "acrescente informação.\n\n{{texto}}", ["texto"])]),
]

_BY_SLUG = {item["slug"]: item for item in CATALOG}


def _version_tuple(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in str(version).split("."))
    except ValueError:
        return (0,)


def get_item(slug: str) -> dict:
    item = _BY_SLUG.get((slug or "").strip().lower())
    if item is None:
        raise ExtensionError("Item não encontrado no marketplace.", 404)
    return item


def plan_allows(user, item: dict) -> bool:
    if user["role"] == "OWNER":
        return True
    return PLAN_RANK.get(effective_plan_id(user), 0) >= PLAN_RANK[item["min_plan"]]


def _installed_map(user) -> dict:
    ext_svc.ensure_schema()
    rows = db.query_all(
        "SELECT * FROM user_extensions WHERE user_id = ?", (user["id"],))
    return {row["ext_id"]: row for row in rows}


def _public_item(user, item: dict, installed: dict) -> dict:
    row = installed.get(item["slug"])
    templates = item["manifest"]["contributes"]["prompt_templates"]
    return {
        "slug": item["slug"], "kind": item["kind"],
        "kind_label": KINDS[item["kind"]], "category": item["category"],
        "name": item["name"], "description": item["description"],
        "icon": item["icon"], "tags": list(item["tags"]),
        "author": item["author"], "version": item["version"],
        "min_plan": item["min_plan"],
        "min_plan_name": PLAN_NAMES[item["min_plan"]],
        "plan_allowed": plan_allows(user, item),
        "permissions": list(item["manifest"]["permissions"]),
        "permissions_detail": [
            {"id": pid, "description": ext_svc.PERMISSIONS[pid]}
            for pid in item["manifest"]["permissions"]],
        "prompt_templates": [
            {"id": t["id"], "title": t["title"],
             "variables": list(t["variables"]), "template": t["template"]}
            for t in templates],
        "tools": [],
        "declarative_only": True,
        "installed": row is not None,
        "installation_id": int(row["id"]) if row is not None else None,
        "enabled": bool(row["enabled"]) if row is not None else False,
        "installed_version": row["version"] if row is not None else None,
        "update_available": bool(
            row is not None
            and _version_tuple(item["version"])
            > _version_tuple(row["version"])),
    }


def catalog(user, q: str = "", category: str = "", kind: str = "") -> dict:
    installed = _installed_map(user)
    items = [_public_item(user, item, installed) for item in CATALOG]
    needle = (q or "").strip().lower()
    if needle:
        items = [i for i in items if needle in " ".join(
            [i["name"], i["description"], i["category"],
             " ".join(i["tags"])]).lower()]
    if category:
        items = [i for i in items
                 if i["category"].lower() == category.strip().lower()]
    if kind:
        items = [i for i in items if i["kind"] == kind.strip().lower()]
    limit = ext_svc.extension_limit(user)
    return {
        "items": items,
        "total": len(items),
        "catalog_total": len(CATALOG),
        "categories": sorted({i["category"] for i in CATALOG}),
        "kinds": [{"id": k, "label": v} for k, v in KINDS.items()],
        "quota": {"used": len(installed), "limit": limit,
                  "remaining": max(0, limit - len(installed)),
                  "plan_id": effective_plan_id(user),
                  "plan_name": PLAN_NAMES.get(effective_plan_id(user),
                                              effective_plan_id(user))},
        "declarative_only": True,
        "note": "Itens do marketplace são declarativos (modelos de "
                "prompt): nenhum código roda no servidor e não há "
                "cobrança avulsa — vale o plano da sua conta e a cota "
                "de extensões instaladas dele.",
    }


def install_item(user, slug: str,
                 granted_permissions: list[str] | None = None
                 ) -> tuple[dict, bool]:
    """Instala (ou atualiza) um item do catálogo para o usuário.

    Retorna (item público já com estado, criado?). Reinstalar o mesmo
    item é idempotente e não consome cota nova.
    """
    item = get_item(slug)
    installed = _installed_map(user)
    already = item["slug"] in installed
    if not already and not plan_allows(user, item):
        raise ExtensionError(
            f"'{item['name']}' exige o plano "
            f"{PLAN_NAMES[item['min_plan']]} ou superior. Faça upgrade "
            "em Planos para instalar.", 403)
    declared = item["manifest"]["permissions"]
    granted = list(declared) if granted_permissions is None else list(
        dict.fromkeys(granted_permissions))
    not_declared = [p for p in granted if p not in declared]
    if not_declared:
        raise ExtensionError(
            "Permissão não declarada neste item: "
            + ", ".join(not_declared) + ".", 422)
    ext_svc.install(user, copy.deepcopy(item["manifest"]), granted, [])
    fresh = _public_item(user, item, _installed_map(user))
    return fresh, not already


def _own_row(user, slug: str):
    item = get_item(slug)
    row = _installed_map(user).get(item["slug"])
    if row is None:
        raise ExtensionError(
            "Este item não está instalado na sua conta.", 404)
    return item, row


def remove_item(user, slug: str) -> dict:
    item, row = _own_row(user, slug)
    ext_svc.remove(user, int(row["id"]))
    return {"removed": item["slug"], "name": item["name"]}


def set_item_enabled(user, slug: str, enabled: bool) -> dict:
    item, row = _own_row(user, slug)
    ext_svc.set_enabled(user, int(row["id"]), bool(enabled))
    return _public_item(user, item, _installed_map(user))
