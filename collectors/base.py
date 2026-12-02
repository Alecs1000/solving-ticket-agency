"""Ticket intake adapters: fixture JSON, Gmail (IMAP), Obsidian notes.
Add more (M365, Notion, Sheets, GitHub issues) by implementing TicketSource."""
from dataclasses import dataclass
from typing import Protocol


@dataclass
class RawTicket:
    source: str
    ext_id: str
    title: str
    body: str
    product: str | None = None  # repo key (config/repos.yaml) or IT, if the source knows
    # Set when ext_id is a conversation (e.g. a Gmail thread) holding several messages:
    # a new msg_id on a known ext_id is a reply, attached to the existing ticket.
    msg_id: str | None = None


class TicketSource(Protocol):
    name: str

    def fetch(self) -> list[RawTicket]: ...
