"""
short_term.py — Short-term (working) memory for the agent.

Short-term memory holds the agent's current, transient state for a single
run: the running message history, the task it's working on, and its status.
This is intentionally simple — a plain dict-like structure (AgentState) plus
a handful of functions that read and update it. Nothing here is persisted;
it lives only for the duration of a single agent run.

Flow:

    create_initial_state()
        ↓
    AgentState (messages=[], current_task="", agent_status="idle")
        ↓
    add_message() / update_task() / update_status()
        ↓
    get_messages() to read back what's been recorded

Moved here unchanged from the standalone agent_memory/memory/short_term.py
implementation as part of integrating memory into the main backend.
"""

from typing import TypedDict, List


class AgentState(TypedDict):
    """The shape of short-term memory: messages seen so far, the current
    task, and the agent's status (e.g. "idle", "planning", "running")."""

    messages: List[str]

    current_task: str

    agent_status: str


def create_initial_state() -> AgentState:
    """Return a fresh AgentState with no messages and an idle status."""

    return AgentState(
        messages=[],
        current_task="",
        agent_status="idle"
    )


def add_message(state: AgentState, message: str) -> AgentState:
    """Append a message to short-term memory and return the updated state."""

    state["messages"].append(message)

    return state


def get_messages(state: AgentState) -> List[str]:
    """Return all messages recorded in short-term memory."""

    return state["messages"]


def update_task(state: AgentState, task: str) -> AgentState:
    """Set the current task being worked on."""

    state["current_task"] = task

    return state


def update_status(state: AgentState, status: str) -> AgentState:
    """Set the agent's current status."""

    state["agent_status"] = status

    return state