"""Agent « assistant contrat » : un LLM qui utilise des outils (function calling).

La boucle : le LLM choisit un outil, l'application l'exécute, le LLM regarde le résultat,
et ainsi de suite jusqu'à la réponse finale, 5 tours au maximum.

Tous les outils sont en LECTURE : ils regardent le document ou calculent, ils ne modifient
rien. L'agent peut donc s'en servir librement, sans demander l'accord de l'utilisateur.
"""

import calendar
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from app.config import BACKEND_DIR, Settings
from app.services import reperes
from app.services.llm import TEMPERATURE, LLMError, post_chat
from app.services.retrieval import RetrievalService, format_context

PROMPT_PATH = BACKEND_DIR / "prompts" / "agent.md"
MAX_TOURS = 5
# Taille maximale d'un résultat d'outil renvoyé au LLM (et de son résumé affiché).
MAX_RESULT_CHARS = 4000
MAX_SUMMARY_CHARS = 300

ToolFn = Callable[[dict[str, Any]], Awaitable[str]]


@dataclass
class Tool:
    """Un outil = une fonction de l'application + sa fiche (nom, description, paramètres)."""

    name: str
    description: str
    parameters: dict[str, Any]
    run: ToolFn

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class Step:
    """Une étape de l'agent : l'outil appelé, ses arguments et un résumé du résultat."""

    outil: str
    arguments: dict[str, Any]
    resultat: str


@dataclass
class AgentResult:
    reponse: str
    etapes: list[Step] = field(default_factory=list)
    tours: int = 0


def _params(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _text_arg(args: dict[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"le paramètre « {name} » est obligatoire")
    return value.strip()


# --- Outils sans document -------------------------------------------------------------


async def definir_terme(args: dict[str, Any]) -> str:
    terme = _text_arg(args, "terme").casefold()
    for mot, definition in reperes.GLOSSAIRE.items():
        if mot == terme or mot in terme or terme in mot:
            return json.dumps({"terme": mot, "definition": definition}, ensure_ascii=False)
    return json.dumps(
        {
            "terme": terme,
            "definition": None,
            "info": "Terme absent du glossaire. Termes connus : " + ", ".join(reperes.GLOSSAIRE),
        },
        ensure_ascii=False,
    )


_UNITS = {
    "jour": "jours",
    "jours": "jours",
    "semaine": "semaines",
    "semaines": "semaines",
    "mois": "mois",
    "an": "ans",
    "ans": "ans",
    "année": "ans",
    "années": "ans",
}


def parse_date(value: str) -> date:
    value = value.strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError("date illisible, utilisez le format JJ/MM/AAAA")


def add_duration(start: date, nombre: int, unite: str) -> date:
    """Ajoute une durée à une date ; pour les mois/ans, le jour est ramené à la fin du mois."""
    if unite == "jours":
        return start + timedelta(days=nombre)
    if unite == "semaines":
        return start + timedelta(weeks=nombre)
    months = nombre * (12 if unite == "ans" else 1)
    index = start.month - 1 + months
    year, month = start.year + index // 12, index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


async def calculer_echeance(args: dict[str, Any]) -> str:
    raw_date = args.get("date_depart")
    start = parse_date(raw_date) if isinstance(raw_date, str) and raw_date.strip() else date.today()
    nombre = args.get("nombre")
    if isinstance(nombre, str) and nombre.strip().lstrip("-").isdigit():
        nombre = int(nombre)
    if not isinstance(nombre, int) or isinstance(nombre, bool) or not 0 <= nombre <= 1200:
        raise ValueError("« nombre » doit être un entier entre 0 et 1200")
    unite = _UNITS.get(str(args.get("unite", "")).strip().casefold())
    if unite is None:
        raise ValueError("« unite » doit valoir jours, semaines, mois ou ans")
    end = add_duration(start, nombre, unite)
    return json.dumps(
        {
            "date_depart": start.strftime("%d/%m/%Y"),
            "duree": f"{nombre} {unite}",
            "echeance": end.strftime("%d/%m/%Y"),
            "jours_restants_depuis_aujourd_hui": (end - date.today()).days,
        },
        ensure_ascii=False,
    )


# --- Outils sur le document sélectionné -----------------------------------------------


@dataclass
class DocumentContext:
    """Document de l'utilisateur sur lequel l'agent peut travailler."""

    user_id: int
    document_id: int
    filename: str
    pages: list[str]
    retrieval: RetrievalService | None = None
    settings: Settings | None = None


def _document_tools(doc: DocumentContext) -> list[Tool]:
    async def rechercher(args: dict[str, Any]) -> str:
        expression = _text_arg(args, "expression")
        if len(expression) < 2:
            raise ValueError("l'expression doit faire au moins 2 caractères")
        total, hits = reperes.search(doc.pages, expression)
        return json.dumps(
            {"expression": expression, "total": total, "resultats": hits[:10]},
            ensure_ascii=False,
        )

    async def lire_page(args: dict[str, Any]) -> str:
        numero = args.get("numero")
        if isinstance(numero, str) and numero.strip().isdigit():
            numero = int(numero)
        if not isinstance(numero, int) or not 1 <= numero <= len(doc.pages):
            raise ValueError(f"« numero » doit être une page entre 1 et {len(doc.pages)}")
        text = " ".join(doc.pages[numero - 1].split())
        return json.dumps({"page": numero, "texte": text}, ensure_ascii=False)

    async def lister_reperes(args: dict[str, Any]) -> str:
        found = reperes.find_reperes(doc.pages)
        for kind in ("montants", "dates", "durees"):
            found[kind] = found[kind][:15]
        return json.dumps(found, ensure_ascii=False)

    async def chercher_passages(args: dict[str, Any]) -> str:
        question = _text_arg(args, "question")
        settings = doc.settings
        if doc.retrieval is not None and settings is not None and settings.embedding_base_url:
            try:
                await doc.retrieval.ensure_indexed(
                    user_id=doc.user_id,
                    document_id=doc.document_id,
                    pages=doc.pages,
                    budget_tokens=settings.chunk_budget_tokens,
                )
                passages = await doc.retrieval.retrieve_for_question(
                    user_id=doc.user_id,
                    document_id=doc.document_id,
                    question=question,
                    top_k=3,
                    min_score=settings.rag_min_score,
                )
                context = format_context(passages, MAX_RESULT_CHARS)
                if context:
                    return context
            except Exception:  # Ollama absent ou en panne : repli plus bas
                pass
        return json.dumps(
            {
                "info": "Recherche sémantique indisponible : utilisez rechercher_dans_document"
                " avec un mot-clé, ou lire_page.",
                "nombre_de_pages": len(doc.pages),
            },
            ensure_ascii=False,
        )

    return [
        Tool(
            name="rechercher_dans_document",
            description=(
                "Trouve toutes les occurrences exactes d'un mot ou d'une expression dans le"
                " contrat (ex. « préavis », « Article 3 », « dépôt de garantie »). Renvoie la"
                " page et un court extrait autour de chaque occurrence."
            ),
            parameters=_params(
                {"expression": {"type": "string", "description": "Mot ou expression à trouver"}},
                ["expression"],
            ),
            run=rechercher,
        ),
        Tool(
            name="chercher_passages",
            description=(
                "Recherche par le sens (RAG) : renvoie les passages du contrat les plus proches"
                " d'une question formulée librement, quand les mots exacts sont inconnus."
            ),
            parameters=_params(
                {"question": {"type": "string", "description": "La question, en français"}},
                ["question"],
            ),
            run=chercher_passages,
        ),
        Tool(
            name="lire_page",
            description=(
                f"Renvoie le texte complet d'une page du contrat (le document a"
                f" {len(doc.pages)} page(s)). À utiliser pour lire une clause en entier après"
                " l'avoir localisée."
            ),
            parameters=_params(
                {"numero": {"type": "integer", "description": "Numéro de page, à partir de 1"}},
                ["numero"],
            ),
            run=lire_page,
        ),
        Tool(
            name="lister_reperes",
            description=(
                "Liste les montants, dates, durées et termes juridiques détectés dans le contrat,"
                " avec leur page. Utile pour « combien », « quand », « quelle durée »."
            ),
            parameters=_params({}, []),
            run=lister_reperes,
        ),
    ]


def build_tools(document: DocumentContext | None) -> list[Tool]:
    """Outils disponibles : ceux du document seulement si un document est sélectionné."""
    tools = [
        Tool(
            name="definir_terme",
            description=(
                "Donne la définition simple d'un terme juridique courant (préavis, bailleur,"
                " dépôt de garantie, tacite reconduction…) à partir d'un glossaire relu."
            ),
            parameters=_params(
                {"terme": {"type": "string", "description": "Le terme à définir"}}, ["terme"]
            ),
            run=definir_terme,
        ),
        Tool(
            name="calculer_echeance",
            description=(
                "Calcule une date d'échéance : date de départ + durée (ex. fin d'un préavis de"
                " 3 mois). Sans date de départ, part d'aujourd'hui. À utiliser pour tout calcul"
                " de date plutôt que de calculer de tête."
            ),
            parameters=_params(
                {
                    "date_depart": {
                        "type": "string",
                        "description": "Date JJ/MM/AAAA ; vide pour aujourd'hui",
                    },
                    "nombre": {"type": "integer", "description": "Nombre d'unités"},
                    "unite": {
                        "type": "string",
                        "enum": ["jours", "semaines", "mois", "ans"],
                    },
                },
                ["nombre", "unite"],
            ),
            run=calculer_echeance,
        ),
    ]
    if document is not None:
        tools = _document_tools(document) + tools
    return tools


# --- La boucle ------------------------------------------------------------------------


def load_system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _summary(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_SUMMARY_CHARS else text[: MAX_SUMMARY_CHARS - 1] + "…"


async def run_tool(tools: dict[str, Tool], name: str, raw_arguments: Any) -> tuple[dict, str]:
    """Exécute un outil demandé par le LLM ; une erreur devient un message pour le LLM."""
    try:
        args = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
    except ValueError:
        args = None
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return {}, "Erreur : les arguments doivent être un objet JSON."
    tool = tools.get(name)
    if tool is None:
        return args, f"Erreur : l'outil « {name} » n'existe pas. Outils : {', '.join(tools)}."
    try:
        result = await tool.run(args)
    except ValueError as exc:
        return args, f"Erreur : {exc}."
    return args, result[:MAX_RESULT_CHARS]


def build_user_message(message: str, document: DocumentContext | None) -> str:
    today = date.today().strftime("%d/%m/%Y")
    head = f"Date du jour : {today}.\n"
    if document is None:
        head += "Aucun document n'est sélectionné.\n"
    else:
        head += f"Document sélectionné : « {document.filename} » ({len(document.pages)} page(s)).\n"
    return f"{head}<demande>\n{message}\n</demande>"


async def run_agent(
    client: httpx.AsyncClient,
    settings: Settings,
    message: str,
    document: DocumentContext | None = None,
) -> AgentResult:
    """Boucle de l'agent : choisir un outil, le faire, regarder le résultat ; 5 tours maximum.

    Au dernier tour, les outils sont retirés (tool_choice « none ») : le modèle doit répondre.
    """
    tools = build_tools(document)
    by_name = {tool.name: tool for tool in tools}
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": load_system_prompt()},
        {"role": "user", "content": build_user_message(message, document)},
    ]
    steps: list[Step] = []

    for tour in range(1, MAX_TOURS + 1):
        last = tour == MAX_TOURS
        payload: dict[str, Any] = {
            "model": settings.llm_model,
            "temperature": TEMPERATURE,
            "messages": messages,
            "tools": [tool.schema() for tool in tools],
            "tool_choice": "none" if last else "auto",
        }
        reply = await post_chat(client, settings, payload)
        calls = reply.get("tool_calls") or []
        content = reply.get("content")

        if not calls or last:
            if not isinstance(content, str) or not content.strip():
                raise LLMError("Le service d'IA a renvoyé une réponse vide.")
            return AgentResult(reponse=content.strip(), etapes=steps, tours=tour)

        # Mémoire : la demande d'outil puis chaque résultat sont ajoutés à la conversation.
        messages.append({"role": "assistant", "content": content or "", "tool_calls": calls})
        for call in calls:
            try:
                call_id = call["id"]
                name = call["function"]["name"]
                raw_arguments = call["function"].get("arguments", "{}")
            except (KeyError, TypeError):
                raise LLMError("Réponse inattendue du service d'IA.") from None
            args, result = await run_tool(by_name, name, raw_arguments)
            steps.append(Step(outil=name, arguments=args, resultat=_summary(result)))
            messages.append({"role": "tool", "tool_call_id": call_id, "content": result})

    raise AssertionError("inaccessible : le dernier tour renvoie toujours")
