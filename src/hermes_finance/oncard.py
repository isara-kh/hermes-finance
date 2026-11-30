"""Loans held on a credit card: an instalment plan billed through a card.

Some card issuers turn a purchase into an instalment plan (say 6 x 0%) and count the whole unbilled rest in the card's
owed balance: it uses up the card's limit. The owner enters the card's balance as the bank shows it (instalments
included) and tracks the plan as a manual loan (its own balance, progress, payoff and next payment). The link says the
loan's remaining balance is PART OF the card's balance, so every total counts that money once: the card in full, the
linked loan's balance not at all. That holds for net worth (All and Custom), its history points, the month change, the
Accounts page's group totals, Loans & debt's total, the read commands and the agent tools. With no link saved, every
number is exactly what it was.

Storage: the `loan_on_card` setting (no schema change), a JSON object {"<loan id>": <card id>}: one card per loan, a
card may hold several loans. A value that isn't a JSON object reads as no links; an entry whose key isn't a manual
account id or whose value isn't a positive whole number is skipped.

A link applies (`counted`) only while the loan is an active manual loan, the card an active manual credit card,
neither is left out by the account policy, and both are in the same currency. Otherwise it is ignored (the loan counts
on its own, as without a link) and `reason` says why. Archiving either account drops its links.

History: the links as they are now apply to every history point (as Custom applies today's selection to every day): a
linked loan adds nothing to any day's totals, and its card counts what its history says.

Custom: a linked loan counts nothing on its own, so leaving it out changes nothing; leaving its card out leaves the
instalments out with it.

Loan payments don't change: each month the bank bills one instalment as a card transaction, the loan's match pattern
applies it to the loan (manual.match_payments), lowering the loan; the card's balance isn't touched by it (it already
holds that instalment). A loan payment never changes spending.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from .db import ACCOUNT_POLICY_KEY, account_policy_value, display_currency, now

SETTING = "loan_on_card"
FIELD = "on_card"               # the field the manual-account create / edit takes (a card id, or null to unlink)
LABEL = "Paid through card"     # its label, so errors read like the form
MAX_LINKS = 1000
ID_RE = re.compile(r"[1-9][0-9]{0,8}")
UNSET = object()                # create / edit: no on_card in the data


def _r(x: float) -> float:
    return round(x + 0.0, 2)


def parse(raw: str | None) -> dict[int, int]:
    """The saved links, {loan id: card id}, from the setting's raw JSON. Not a JSON object: no links. An entry whose key
    isn't a manual account id ("12") or whose value isn't a positive whole number is skipped."""
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    out: dict[int, int] = {}
    for k, v in value.items():
        if len(out) >= MAX_LINKS:
            break
        if not isinstance(k, str) or not ID_RE.fullmatch(k):
            continue
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 999_999_999:
            continue
        if int(k) != v:
            out[int(k)] = v
    return out


def saved(conn: sqlite3.Connection) -> dict[int, int]:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTING,)).fetchone()
    return parse(row[0] if row else None)


def _policy(conn: sqlite3.Connection) -> set[str]:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (ACCOUNT_POLICY_KEY,)).fetchone()
    return set(account_policy_value(row[0] if row else None)[0])


def _code(row: Any, display: str) -> str:
    return (row["currency"] or "").strip().upper() or display


def _why_not(loan: Any, card: Any, policy: set[str], display: str) -> str | None:
    """Why a saved link doesn't apply now (None: it does)."""
    if loan is None:
        return "the loan is gone"
    if loan["kind"] != "loan":
        return "it isn't a loan"
    if loan["archived_at"]:
        return "the loan is archived"
    if card is None:
        return "the card is gone"
    if card["kind"] != "credit_card":
        return f"{card['name']} isn't a credit card"
    if card["archived_at"]:
        return "the card is archived"
    if f"manual:{loan['id']}" in policy:
        return "the loan is excluded by the account policy"
    if f"manual:{card['id']}" in policy:
        return "the card is excluded by the account policy"
    if _code(loan, display) != _code(card, display):
        return f"the loan is in {_code(loan, display)} and the card in {_code(card, display)}"
    return None


def status(conn: sqlite3.Connection, policy: set[str] | None = None) -> dict[int, dict[str, Any]]:
    """Every saved link and whether it applies now: {loan id: {loan_id, card_id, card_name, counted, reason}}.
    `policy`: the account policy's ids (read when None). Reads only."""
    links = saved(conn)
    if not links:
        return {}
    policy = _policy(conn) if policy is None else set(policy)
    display = display_currency(conn)
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, kind, name, institution, currency, archived_at FROM manual_accounts")}
    out = {}
    for loan_id, card_id in links.items():
        loan, card = rows.get(loan_id), rows.get(card_id)
        reason = _why_not(loan, card, policy, display)
        out[loan_id] = {"loan_id": loan_id, "card_id": card_id, "card_name": card["name"] if card else None,
                        "counted": reason is None, "reason": reason}
    return out


def counted(conn: sqlite3.Connection, policy: set[str] | None = None) -> dict[int, int]:
    """The links that apply now: {loan id: card id}."""
    return {k: v["card_id"] for k, v in status(conn, policy).items() if v["counted"]}


def counted_nw_ids(conn: sqlite3.Connection, policy: set[str] | None = None) -> set[str]:
    """The net-worth ids ("manual:<id>") of the loans held on a card now: every total counts them through their card."""
    return {f"manual:{k}" for k in counted(conn, policy)}


def loan_view(link: dict[str, Any] | None) -> dict[str, Any] | None:
    """A loan's `on_card`: the card it's billed through, whether it's counted there, and a plain label."""
    if link is None:
        return None
    name = link["card_name"] or f"card #{link['card_id']}"
    label = (f"Inside {name}, counted in the card" if link["counted"]
             else f"Paid through {name}, counted on its own ({link['reason']})")
    return {"id": link["card_id"], "name": link["card_name"], "counted": link["counted"], "reason": link["reason"],
            "label": label}


def card_view(conn: sqlite3.Connection, card_id: int, links: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """A card's `instalments`: the remaining balance of the loans held on it (counted links only), and those loans."""
    ids = [k for k, v in links.items() if v["counted"] and v["card_id"] == card_id]
    loans = [{"id": r["id"], "name": r["name"], "balance": r["balance"]} for r in conn.execute(
        f"SELECT id, name, balance FROM manual_accounts WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id",
        ids)] if ids else []
    return {"instalments": _r(sum(x["balance"] for x in loans)), "instalment_loans": loans}


# --- writes (inside the caller's transaction; nothing is committed here) ---------------------------------------

def take(data: Any) -> tuple[Any, Any]:
    """Split `on_card` off a create / edit body: (its value or UNSET, the rest)."""
    if not isinstance(data, dict) or FIELD not in data:
        return UNSET, data
    rest = {k: v for k, v in data.items() if k != FIELD}
    return data[FIELD], rest


def check(conn: sqlite3.Connection, loan: Any, value: Any) -> int | None:
    """The card id to link `loan` to (None: unlink), or a ManualError (field on_card) saying what's wrong."""
    from .manual import ManualError   # manual imports this module
    if loan["kind"] != "loan":
        raise ManualError(f"{LABEL} applies to loans only", FIELD)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ManualError(f"{LABEL} must be one of your credit cards (or none)", FIELD)
    card = conn.execute("SELECT id, kind, name, currency, archived_at FROM manual_accounts WHERE id = ?",
                        (value,)).fetchone()
    if card is None or card["kind"] != "credit_card":
        raise ManualError(f"{LABEL} must be one of your credit cards (or none)", FIELD)
    if card["archived_at"]:
        raise ManualError("That card is archived: pick an active one (or none)", FIELD)
    display = display_currency(conn)
    if _code(card, display) != _code(loan, display):
        raise ManualError(f"{card['name']} is in {_code(card, display)} and this loan in {_code(loan, display)}: "
                          "pick a card in the loan's currency", FIELD)
    return value


def _save(conn: sqlite3.Connection, links: dict[int, int]) -> None:
    conn.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE "
                 "SET value = excluded.value, updated_at = excluded.updated_at",
                 (SETTING, json.dumps({str(k): v for k, v in sorted(links.items())}), now()))


def write(conn: sqlite3.Connection, loan: Any, value: Any) -> int | None:
    """Check, then save (or with None remove) the loan's link. Returns the card id linked (None: none)."""
    card_id = check(conn, loan, value)
    links = saved(conn)
    if links.get(loan["id"]) == card_id or (card_id is None and loan["id"] not in links):
        return card_id
    if card_id is None:
        links.pop(loan["id"], None)
    else:
        links[loan["id"]] = card_id
    _save(conn, links)
    return card_id


def drop(conn: sqlite3.Connection, account_id: int) -> None:
    """Remove every link that names `account_id` (as the loan or as the card): it was archived."""
    links = saved(conn)
    kept = {k: v for k, v in links.items() if account_id not in (k, v)}
    if kept != links:
        _save(conn, kept)
