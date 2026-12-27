"""Settings from environment variables."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

from invoice_agent.gst import gstin_problem


@dataclass(frozen=True)
class User:
    name: str
    role: str  # "submitter" or "approver"


@dataclass(frozen=True)
class Settings:
    database_url: str
    our_gstin: str
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    users: dict[str, User]  # by SHA-256 of the token, so tokens are not kept in memory

    @classmethod
    def from_env(cls) -> Settings:
        gstin = _required("INVOICE_AGENT_GSTIN")
        problem = gstin_problem(gstin)
        if problem:
            raise SystemExit(f"INVOICE_AGENT_GSTIN {problem}")
        return cls(
            database_url=_required("INVOICE_AGENT_DATABASE_URL"),
            our_gstin=gstin,
            llm_base_url=os.environ.get("INVOICE_AGENT_LLM_URL", "http://localhost:11434/v1"),
            llm_model=os.environ.get("INVOICE_AGENT_LLM_MODEL", "qwen2.5:7b"),
            llm_api_key=os.environ.get("INVOICE_AGENT_LLM_KEY", ""),
            users=parse_users(_required("INVOICE_AGENT_USERS")),
        )


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"Set {name}")
    return value


def token_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def parse_users(text: str) -> dict[str, User]:
    """`name:role:token` entries separated by commas."""
    users = {}
    for entry in text.split(","):
        name, role, token = [*entry.strip().split(":", 2), "", ""][:3]
        if not name or role not in ("submitter", "approver") or len(token) < 16:
            raise SystemExit(
                "INVOICE_AGENT_USERS needs name:submitter|approver:token entries, "
                "with tokens of at least 16 characters"
            )
        users[token_key(token)] = User(name, role)
    return users
