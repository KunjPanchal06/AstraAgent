"""
tools.py — Bridge between the ReAct agent loop and the real tool library.

Previously this module contained stub/placeholder tool implementations.
Now it delegates entirely to ``backend.tools.registry``, keeping the same
public API so ``react_agent.py`` requires zero import changes.

Public interface (unchanged):
    tool_descriptions() -> str   — formatted tool list for the system prompt
    run_tool(name, args) -> str  — execute a tool, always returns a string

History:
    - Original: stub calculator + fake_search (placeholder for Student A).
    - Replaced: now delegates to the real tool registry built by Student A.
"""

import json
from dotenv import load_dotenv

# Load .env BEFORE importing the registry — the registry initializes tools
# at import time, and WebSearchTool reads SERPAPI_API_KEY from os.environ
# during __init__.  Without this, the key won't be found.
load_dotenv()

from tools.registry import get_all_tool_descriptions, execute_tool, TOOL_REGISTRY


# ---------------------------------------------------------------------------
# Argument-shape hints — tells the LLM what JSON keys each tool expects.
# These are appended to each tool's description in the system prompt so the
# model knows how to form the Action Input JSON.
# ---------------------------------------------------------------------------

_ARG_HINTS: dict[str, str] = {
    "calculator":   'Input: {"expression": "<math expression>"} — e.g. {"expression": "47 * 8"}',
    "wikipedia":    'Input: {"query": "<search query>"} — e.g. {"query": "Artificial intelligence"}',
    "web_search":   'Input: {"query": "<search query>"} — e.g. {"query": "capital of France"}',
    "python_repl":  'Input: {"code": "<python code>"} — e.g. {"code": "print(2 + 2)"}',
    "sql_query":    'Input: {"query": "<SELECT SQL query>"} — e.g. {"query": "SELECT * FROM users LIMIT 5"}',
}


def tool_descriptions() -> str:
    """
    Render all registered tools into a numbered list suitable for injection
    into the LLM system prompt.  Generated dynamically from the real tool
    registry so adding/removing a tool in ``registry.py`` automatically
    updates the agent's available actions.

    Returns a multi-line string like:
        1. calculator — Evaluates a mathematical expression ...
           Input: {"expression": "<math expression>"}
        2. wikipedia — Retrieves a concise summary ...
           Input: {"query": "<search query>"}
        ...
    """
    descriptions = get_all_tool_descriptions()  # list of {"name": ..., "description": ...}
    lines: list[str] = []
    for i, desc in enumerate(descriptions, start=1):
        name = desc["name"]
        text = desc["description"]
        hint = _ARG_HINTS.get(name, "")
        if hint:
            lines.append(f"{i}. {name} — {text}\n   {hint}")
        else:
            lines.append(f"{i}. {name} — {text}")
    return "\n".join(lines)


def run_tool(name: str, args: dict) -> str:
    """
    Execute a tool by name with the given arguments dict.

    This is the ONLY function the agent loop calls.  It:
    1. Unpacks ``args`` (a dict parsed from the LLM's JSON) into **kwargs
       expected by the real tool's ``execute()`` method.
    2. Calls ``execute_tool()`` from the real registry, which returns a
       ``ToolOutput`` Pydantic model (always — never raises).
    3. Normalises the result to a plain string for the Observation field:
       - On success: JSON-serialises ``ToolOutput.data`` (or str() if not
         JSON-serialisable) so the model can parse structured results.
       - On failure: returns a human-readable error string so the model
         can self-correct on the next turn.
    """
    # --- Guard: unknown tool ---
    if name not in TOOL_REGISTRY:
        available = list(TOOL_REGISTRY.keys())
        return f"Error: unknown tool '{name}'. Available tools: {available}"

    # --- Execute via the real registry ---
    # execute_tool() takes **kwargs, so we unpack the args dict.
    try:
        output = execute_tool(name, **args)
    except Exception as exc:
        # Defensive: execute_tool already catches internally, but just in case.
        return f"Error running tool '{name}': {exc}"

    # --- Normalise ToolOutput → plain string ---
    if not output.success:
        return f"Error running tool '{name}': {output.error_message}"

    # Convert the data payload to a string the LLM can reason about.
    data = output.data
    if data is None:
        return "(tool returned no data)"
    if isinstance(data, str):
        return data
    # For dicts, lists, numbers — JSON-serialise for clean formatting.
    try:
        return json.dumps(data, indent=2, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(data)
