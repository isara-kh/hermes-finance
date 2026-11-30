"""A loan held on a credit card (oncard.js / oncard.py) in headless Chrome: the Accounts rows say where the money counts,
the page and its sidebar count it once (the "Added by you" figure and the Custom sheet add the balances up in the
page), Loans & debt says what its loan group leaves out, and the loan's editor sheet links and unlinks the card
("Paid through card"). Isolated: one temp database, one loopback server and one test-owned Chrome, all closed here."""

from __future__ import annotations

import re
import time
from datetime import date

import pytest

from cdp import Chrome, Server, find_chrome
from hermes_finance import db, insights, manual

pytestmark = pytest.mark.skipif(find_chrome() is None, reason="Chrome is not installed")
TODAY = date(2026, 9, 26)
MONEY = re.compile(r"([−-]?)\$([0-9][0-9,]*(?:\.[0-9]+)?)")


def money(text: str) -> float:
    m = MONEY.search(text or "")
    assert m, text
    v = float(m.group(2).replace(",", ""))
    return -v if m.group(1) else v


PAGE = r"""(() => {
  const T = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : null);
  const row = (id) => document.querySelector(`#page .li.r2[data-account="manual:${id}"]`);
  const line = (id) => T(row(id) && row(id).querySelector('.meta2'));
  return {
    big: T(document.querySelector('#page .card .big')),
    side: T(document.querySelector('#side .bank .row .link[href="#/accounts"] .v')),
    loanLine: line(%(loan)d), cardLine: line(%(card)d), bankLine: line(%(bank)d),
    nameTop: [%(loan)d, %(card)d].map((id) => Math.round(row(id).querySelector('.nm').getBoundingClientRect().top
      - row(id).querySelector('.amt').getBoundingClientRect().top)),
    note: T(document.querySelector('#page .acctgrp .ocn')),
  };
})()"""

SHEET = r"""(() => {
  const T = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : null);
  const s = document.getElementById('sheet');
  const r = s.querySelector('.nwr[data-id="manual:%(loan)d"]');
  return {preview: T(s.querySelector('.nwprev .big')), loan: r && T(r.querySelector('.amt')), sub: r && T(r.querySelector('.grow > span'))};
})()"""


def _scene(path):
    conn = db.connect(path)
    try:
        bank = manual.create(conn, {"kind": "bank", "name": "Example Checking", "institution": "Example Bank",
                                    "subtype": "checking", "balance": 5000.0}, TODAY)
        card = manual.create(conn, {"kind": "credit_card", "name": "Example Card", "institution": "Example Bank",
                                    "credit_limit": 10000.0, "balance": 3000.0}, TODAY)
        loan = manual.create(conn, {"kind": "loan", "name": "Tyre plan", "institution": "Example Bank", "subtype": "bnpl",
                                    "interest_rate": 0, "original_amount": 1800.0, "balance": 1200.0,
                                    "monthly_payment": 300.0}, TODAY)
        with conn:   # the link as the app saves it (the loan_on_card setting), so this runs on code without the feature
            conn.execute("INSERT INTO settings (key, value, updated_at) VALUES ('loan_on_card', ?, '2026-09-26T00:00:00Z')",
                         (f'{{"{loan["id"]}": {card["id"]}}}',))
        insights.save_networth_excluded(conn, [])
    finally:
        conn.close()
    return {"bank": bank["id"], "card": card["id"], "loan": loan["id"]}


def _edit(b, base, ids, value):
    """Open the loan's editor sheet from its panel, pick `value` in "Paid through card", save."""
    b.goto(f"{base}/?t={time.time():.3f}#/accounts")
    b.settled()
    b.js(f"document.querySelector('#page [data-loan=\"{ids['loan']}\"]').click()")
    assert b.until("!document.getElementById('panel').hidden && [...document.querySelectorAll('#panel button')]"
                   ".some((x) => x.textContent.trim() === 'Edit loan')")
    b.js("[...document.querySelectorAll('#panel button')].find((x) => x.textContent.trim() === 'Edit loan').click()")
    assert b.until("document.querySelector('#sheet select[name=on_card]')")
    before = b.js("document.querySelector('#sheet select[name=on_card]').value")
    labels = b.js("[...document.querySelector('#sheet select[name=on_card]').options].map((o) => o.textContent)")
    b.js(f"(() => {{ const s = document.querySelector('#sheet select[name=on_card]'); s.value = '{value}';"
         " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
    b.js("document.querySelector('#sheet form button[type=submit]').click()")
    assert b.until("!document.getElementById('modal').classList.contains('on')")
    b.settled()
    return before, labels


def test_a_loan_on_a_card_counts_once_and_its_editor_links_it(tmp_path):
    path = tmp_path / "finance.db"
    ids = _scene(path)
    srv = Server(path, TODAY)
    try:
        with Chrome() as b:
            b.size(1440, 900)
            b.pin_clock(TODAY)
            b.goto(f"{srv.url}/?t={time.time():.3f}#/accounts")
            b.settled()
            p = b.js(PAGE % ids)
            assert money(p["big"]) == 2000.0                        # 5,000 - 3,000: the plan's 1,200 is in the card
            assert money(p["side"]) == 2000.0                       # "Added by you" adds each account once
            # line two (the rows stay two lines: docs/ui-invariants.md), its figure first
            assert p["loanLine"] == "Manual33% paid off · inside Example Card · counted there"
            assert p["cardLine"] == "Manual30% of $10,000 · $1,200 in instalments · updated today"
            assert "instalments" not in p["bankLine"] and "counted there" not in p["bankLine"]
            assert all(abs(d) <= 5 for d in p["nameTop"])   # the amount stays on line one (density: two lines a row)
            assert p["note"] == "$1,200 (Tyre plan) is in your card balance, so it counts there."
            b.js("document.querySelector('#page .nwseg button[data-nw=custom]').click()")
            assert b.until("document.getElementById('sheet').classList.contains('nwsheet')")
            b.settled()
            s = b.js(SHEET % ids)
            assert money(s["preview"]) == 2000.0 and money(s["loan"]) == 0.0
            assert s["sub"].endswith("in Example Card")
            b.js("document.querySelector('#sheet .shd .ib[aria-label=Close]').click()")
            b.settled()

            b.goto(f"{srv.url}/?t={time.time():.3f}#/debt")
            b.settled()
            debt = b.js(r"""(() => ({total: document.querySelector('#page .card .big').textContent,
              note: (document.querySelector('#page .dg .ocm') || {}).textContent || null}))()""")
            assert money(debt["total"]) == 3000.0
            assert debt["note"] == "$1,200 (Tyre plan) is in your card balance, so it counts there"

            # the editor sheet: unlink, then link again
            before, labels = _edit(b, srv.url, ids, "")
            assert before == str(ids["card"]) and labels == ["None", "Example Card · $3,000 owed"]
            loan = next(m for m in srv.api("/api/manual")["accounts"] if m["id"] == ids["loan"])
            assert loan["on_card"] is None and srv.api("/api/accounts")["net_worth"]["debts"] == 4200.0
            before, _ = _edit(b, srv.url, ids, str(ids["card"]))
            assert before == ""
            loan = next(m for m in srv.api("/api/manual")["accounts"] if m["id"] == ids["loan"])
            assert loan["on_card"]["id"] == ids["card"] and srv.api("/api/accounts")["net_worth"]["debts"] == 3000.0
            assert b.problems() == []
    finally:
        srv.close()
