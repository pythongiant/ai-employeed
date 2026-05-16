from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import get_settings
from .prompts import load_prompt
from .sql_guard import SQLGuardError, parameterize_merchant_id


# ---------------------------------------------------------------------------
# Tool schema (OpenAI-compatible — Together AI consumes this verbatim)
# ---------------------------------------------------------------------------

def tool_schema() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "query_metrics",
                "description": (
                    "Run a read-only SELECT against the events table and return rows. "
                    "Every row includes `source` and `source_id` — those are the "
                    "provenance fields you must use to cite numbers back to the user. "
                    "Use this for any aggregate or filter."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "sql": {
                            "type": "string",
                            "description": "A SELECT query against the events table. SQLite dialect.",
                        }
                    },
                    "required": ["sql"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_source_row",
                "description": "Fetch one raw source record by (source, source_id) for deep drill-down.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "source": {"type": "string"},
                        "source_id": {"type": "string"},
                    },
                    "required": ["source", "source_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "list_available_metrics",
                "description": "Describe the events schema and example questions. Call once at the start of a session.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ]


# ---------------------------------------------------------------------------
# Citation contract
# ---------------------------------------------------------------------------

# Matches the canonical citation: [shopify:order_8821], [meta_ads:ad_19].
CITATION_RE = re.compile(r"\[([a-z_]+):([A-Za-z0-9_\-\.]+)\]")

# Pulls out fenced SQL blocks the model wrote in lieu of calling the tool.
# The fence may or may not carry a `sql` language hint.
SQL_FENCE_RE = re.compile(
    r"```(?:sql)?[ \t]*\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)


def extract_sql_fences(text: str) -> list[str]:
    """Return SELECT statements found inside ``` fences in the model's text."""
    blocks: list[str] = []
    for m in SQL_FENCE_RE.finditer(text or ""):
        sql = m.group(1).strip().rstrip(";").strip()
        if sql and re.match(r"(?is)^\s*select\b", sql):
            blocks.append(sql)
    return blocks

# Matches numeric tokens we care about (rupees, percents, plain numbers, lakhs/crores).
# Skips years and small ordinals to reduce false positives.
NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:₹\s*)?"
    r"(?:\d{1,3}(?:,\d{2,3})+|\d+(?:\.\d+)?)"
    r"\s*(?:L|Cr|lakh|crore|%)?"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


@dataclass
class CitationAudit:
    cited_sources: set[tuple[str, str]] = field(default_factory=set)
    seen_in_text: list[tuple[str, str]] = field(default_factory=list)
    uncited_numbers: list[str] = field(default_factory=list)
    invalid_citations: list[tuple[str, str]] = field(default_factory=list)
    redacted_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "cited_sources": sorted([f"{s}:{sid}" for s, sid in self.seen_in_text]),
            "uncited_numbers": self.uncited_numbers,
            "invalid_citations": [f"{s}:{sid}" for s, sid in self.invalid_citations],
        }


def audit_citations(answer: str, allowed: set[tuple[str, str]]) -> CitationAudit:
    """
    Verify that every numeric claim in `answer` carries a citation that
    references a row actually returned by the tool calls in this turn.

    Numbers that fail the check are redacted to `[uncited]`. This makes the
    contract visible to the caller rather than silently ignored.
    """
    audit = CitationAudit()
    audit.cited_sources = set(allowed)

    # Walk text token-by-token; for each number, look right for the nearest citation.
    out: list[str] = []
    i = 0
    while i < len(answer):
        num_match = NUMBER_RE.search(answer, i)
        if not num_match:
            out.append(answer[i:])
            break

        # Append everything up to the number.
        out.append(answer[i : num_match.start()])
        number_text = num_match.group(0)

        # Look for a citation within ~80 chars to the right of the number.
        tail = answer[num_match.end() : num_match.end() + 80]
        cite_match = CITATION_RE.search(tail)
        cited_ok = False
        if cite_match:
            source, source_id = cite_match.group(1), cite_match.group(2)
            audit.seen_in_text.append((source, source_id))
            if (source, source_id) in allowed:
                cited_ok = True
            else:
                audit.invalid_citations.append((source, source_id))

        if cited_ok:
            out.append(number_text)
        else:
            audit.uncited_numbers.append(number_text.strip())
            out.append(f"[uncited:{number_text.strip()}]")

        i = num_match.end()

    audit.redacted_text = "".join(out)
    return audit


# ---------------------------------------------------------------------------
# LLM clients
# ---------------------------------------------------------------------------


class LLMClient(Protocol):
    def chat(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        ...


class TogetherClient:
    """
    Tool-use loop over Together AI (OpenAI-compatible API).

    Returns the raw message dict the API gives back. The caller is responsible
    for inspecting `tool_calls` and looping.
    """

    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model

    def chat(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from together import Together

        client = Together(api_key=self.api_key)
        full_messages = [{"role": "system", "content": system_prompt}] + messages
        response = client.chat.completions.create(
            model=self.model,
            messages=full_messages,
            tools=tools,
            tool_choice="auto",
            temperature=0.1,
            max_tokens=1024,
        )
        choice = response.choices[0]
        msg = choice.message
        # Normalize to a plain dict so the rest of the code doesn't depend on the SDK shape.
        return {
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                }
                for tc in (msg.tool_calls or [])
            ],
            "finish_reason": choice.finish_reason,
        }


class DeterministicFallbackClient:
    """
    Used when TOGETHER_API_KEY is not set.

    It does not hallucinate. It echoes the question and lists the tools the
    user can call directly. Keeps the demo functional offline.
    """

    def chat(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        user_msg = ""
        for m in reversed(messages):
            if m["role"] == "user":
                user_msg = m["content"]
                break
        return {
            "role": "assistant",
            "content": (
                "No LLM is configured (set TOGETHER_API_KEY).\n"
                f"Question: {user_msg}\n"
                "Call POST /metrics for schema, or /agent/margin-bleed for the agent's findings."
            ),
            "tool_calls": [],
            "finish_reason": "stop",
        }


def make_llm_client() -> LLMClient:
    settings = get_settings()
    if settings.together_api_key:
        return TogetherClient(settings.together_api_key, settings.together_model)
    return DeterministicFallbackClient()


# ---------------------------------------------------------------------------
# Chat service
# ---------------------------------------------------------------------------


# Single source of truth for the events schema. Used in two places:
#   - inlined into SYSTEM_PROMPT so the LLM never has to discover columns
#     via a tool call (it used to waste a step hallucinating `revenue`/`cost`),
#   - returned by `list_available_metrics` for the rare cases the LLM wants
#     a structured pull (or for debugging from the dashboard).
EVENTS_SCHEMA: dict[str, Any] = {
    "table": "events",
    "columns": {
        "id": "TEXT — internal UUID, ignore",
        "merchant_id": "TEXT — tenant key (bound automatically; your literal will be overridden)",
        "source": "TEXT — 'shopify' | 'shiprocket' | 'meta_ads'",
        "source_id": "TEXT — the source system's own id; USE THIS FOR CITATIONS",
        "event_type": "TEXT — 'order' (shopify) | 'shipment' (shiprocket) | 'ad_spend' (meta_ads)",
        "ts": "TIMESTAMP — when the event happened",
        "amount_inr": "NUMERIC — order total (shopify) or ad spend (meta_ads); NULL for shipments",
        "currency": "TEXT — usually 'INR'",
        "order_id": "TEXT — join key: shopify.orders ↔ shiprocket.shipments",
        "sku": "TEXT — join key: shopify.orders ↔ meta_ads.ad_spend (promoted sku)",
        "campaign_id": "TEXT — meta_ads only",
        "adset_id": "TEXT — meta_ads only",
        "shipping_cost_inr": "NUMERIC — shiprocket only",
        "cogs_estimate_inr": "NUMERIC — shopify only, may be NULL",
        "cod_flag": "BOOLEAN — shopify only",
        "pincode": "TEXT — shopify/shiprocket",
        "meta": "JSON — source-specific extras",
        "raw": "JSON — full original payload",
    },
    "join_keys": [
        "shopify.order_id = shiprocket.order_id  (orders to shipments)",
        "shopify.sku = meta_ads.sku              (orders to ad spend by SKU)",
    ],
    "common_patterns": [
        # Per-order contribution margin (note: source, source_id selected for citations)
        "SELECT o.source, o.source_id, o.sku, "
        "       o.amount_inr - o.cogs_estimate_inr - COALESCE(s.shipping_cost_inr, 0) AS cm_inr "
        "FROM events o "
        "LEFT JOIN events s ON s.source='shiprocket' AND s.event_type='shipment' AND s.order_id=o.order_id "
        "WHERE o.source='shopify' AND o.event_type='order'",
        # Ad spend by SKU, with one representative source_id per group for citation
        "SELECT source, MIN(source_id) AS source_id, sku, SUM(amount_inr) AS spend_inr "
        "FROM events WHERE source='meta_ads' AND event_type='ad_spend' "
        "GROUP BY source, sku",
    ],
}


def _format_schema_for_prompt(schema: dict[str, Any]) -> str:
    cols = "\n".join(f"  {name:<20} {desc}" for name, desc in schema["columns"].items())
    joins = "\n".join(f"  - {j}" for j in schema["join_keys"])
    patterns = "\n".join(f"  - {p}" for p in schema["common_patterns"])
    return (
        f"Table `{schema['table']}` columns:\n{cols}\n\n"
        f"Join keys:\n{joins}\n\n"
        f"Useful query shapes:\n{patterns}"
    )


# Loaded from `prompts/chat_system.md` — change phrasing there, not here.
# `$schema_block` is the only template variable and is computed from EVENTS_SCHEMA above.
SYSTEM_PROMPT = load_prompt(
    "chat_system",
    schema_block=_format_schema_for_prompt(EVENTS_SCHEMA),
)


class ChatService:
    def __init__(self, session: Session, merchant_id: str | None = None, llm: LLMClient | None = None):
        self.session = session
        self.merchant_id = merchant_id
        self.llm = llm or make_llm_client()
        self.settings = get_settings()

    # ----- tool implementations -----

    def _guard_sql(self, sql: str) -> tuple[str, dict[str, Any]]:
        """
        Parameterise `merchant_id` so the LLM literally cannot read another
        tenant's rows. See `sql_guard.parameterize_merchant_id` for details.
        """
        if not self.merchant_id:
            raise ValueError("ChatService.merchant_id must be set before running queries.")
        try:
            guarded = parameterize_merchant_id(sql, self.merchant_id)
        except SQLGuardError as e:
            raise ValueError(str(e)) from e
        return guarded.sql + f" LIMIT {self.settings.max_query_rows}", guarded.params

    def query_metrics(self, sql: str) -> list[dict[str, Any]]:
        sql, params = self._guard_sql(sql)
        rows = self.session.execute(text(sql), params).mappings().all()
        out: list[dict[str, Any]] = []
        for row in rows:
            d = dict(row)
            # Stringify datetimes/jsons for JSON-safe tool results.
            for k, v in list(d.items()):
                if isinstance(v, datetime):
                    d[k] = v.isoformat()
            out.append(d)
        return out

    def get_source_row(self, source: str, source_id: str) -> dict[str, Any] | None:
        row = self.session.execute(
            text(
                """
                SELECT *
                FROM events
                WHERE source = :source AND source_id = :source_id
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {"source": source, "source_id": source_id},
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k, v in list(d.items()):
            if isinstance(v, datetime):
                d[k] = v.isoformat()
        return d

    def list_available_metrics(self) -> dict[str, Any]:
        return {
            "schema": EVENTS_SCHEMA,
            "example_questions": [
                "What is revenue by SKU this month?",
                "Which SKUs are losing money once shipping is included?",
                "How much ad spend went to SKUs with negative contribution margin?",
            ],
        }

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "query_metrics":
            return self.query_metrics(args["sql"])
        if name == "get_source_row":
            return self.get_source_row(args["source"], args["source_id"])
        if name == "list_available_metrics":
            return self.list_available_metrics()
        raise ValueError(f"Unknown tool: {name}")

    # ----- the loop -----

    @staticmethod
    def _harvest_allowed(result: Any, allowed: set[tuple[str, str]]) -> None:
        """Add every (source, source_id) in a tool result to the allow-set."""
        rows = result if isinstance(result, list) else ([result] if isinstance(result, dict) else [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            s, sid = row.get("source"), row.get("source_id")
            if s and sid:
                allowed.add((str(s), str(sid)))

    def answer(self, merchant_id: str, question: str) -> dict[str, Any]:
        """
        Run a tool-use loop. Returns:
            {
              "answer": str,                # citation-redacted
              "raw_answer": str,            # what the LLM said
              "audit": {...},               # uncited / invalid citations
              "tool_trace": [...],          # for transparency / eval
            }
        """
        self.merchant_id = merchant_id
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    f"Merchant: {merchant_id}\n"
                    f"Question: {question}\n"
                    "All your SQL must include `WHERE merchant_id = '" + merchant_id + "'`."
                ),
            }
        ]
        allowed_citations: set[tuple[str, str]] = set()
        tool_trace: list[dict[str, Any]] = []
        final_text = ""

        for step in range(self.settings.max_tool_iterations):
            resp = self.llm.chat(SYSTEM_PROMPT, messages, tool_schema())
            tool_calls = resp.get("tool_calls") or []
            content = resp.get("content") or ""

            if not tool_calls:
                # Recovery path: model wrote SQL in its final answer instead of
                # calling the tool. Execute the fences, feed results back, and
                # let it retry. Without this, an entire turn is wasted as the
                # user sees "I would run this query…" with no data.
                sql_blocks = extract_sql_fences(content)
                if sql_blocks and step < self.settings.max_tool_iterations - 1:
                    messages.append({"role": "assistant", "content": content})
                    for sql in sql_blocks:
                        try:
                            result: Any = self.query_metrics(sql)
                            error = None
                        except Exception as e:
                            result = None
                            error = str(e)
                        self._harvest_allowed(result, allowed_citations)
                        tool_trace.append(
                            {
                                "step": step,
                                "tool": "auto_query_metrics",
                                "args": {"sql": sql},
                                "rows_returned": len(result) if isinstance(result, list) else 0,
                                "error": error,
                            }
                        )
                        messages.append(
                            {
                                "role": "user",
                                "content": json.dumps(
                                    {
                                        "note": (
                                            "You wrote SQL in your reply instead of calling "
                                            "query_metrics. The system executed it for you. "
                                            "Use the rows below to write the real markdown "
                                            "answer, with citations. Do NOT include another "
                                            "SQL fence in your reply."
                                        ),
                                        "sql": sql,
                                        "result": result,
                                        "error": error,
                                    },
                                    default=str,
                                ),
                            }
                        )
                    continue

                final_text = content
                break

            # Echo the assistant turn (with tool_calls) into the conversation.
            messages.append(
                {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": tc["arguments"]},
                        }
                        for tc in tool_calls
                    ],
                }
            )

            for tc in tool_calls:
                try:
                    args = json.loads(tc["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                try:
                    result = self._dispatch_tool(tc["name"], args)
                    error = None
                except Exception as e:  # tool errors are surfaced back to the model, not raised
                    result = None
                    error = str(e)

                self._harvest_allowed(result, allowed_citations)

                tool_trace.append(
                    {
                        "step": step,
                        "tool": tc["name"],
                        "args": args,
                        "rows_returned": len(result) if isinstance(result, list) else (1 if result else 0),
                        "error": error,
                    }
                )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": tc["name"],
                        "content": json.dumps({"result": result, "error": error}, default=str),
                    }
                )

        if not final_text:
            final_text = "Iteration budget exhausted before producing a final answer."

        audit = audit_citations(final_text, allowed_citations)
        return {
            "answer": audit.redacted_text,
            "raw_answer": final_text,
            "audit": audit.to_dict(),
            "tool_trace": tool_trace,
        }
