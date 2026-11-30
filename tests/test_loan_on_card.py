"""A loan held on a credit card (an instalment plan billed through the card): the `loan_on_card` setting, every total
that counts the card in full and the linked loan not at all, the views that say so, the writes (manual.py, the API, the
CLI) and loan payments matched from the card. Synthetic data only (\"Example Card\", \"Tyre plan\").

The link is written straight into the settings table in most tests (the JSON the app saves), so they run, and fail by
assertion, on code without the feature (oncard.py is imported only where it is the subject)."""

from __future__ import annotations

import json
from datetime import date

import pytest

from factory import tx
from hermes_finance import cli, config, db, insights, manual, portfolio, reads, tooldefs
from hermes_finance.web import App

TODAY = date(2026, 9, 26)
LOCAL = {"Host": "127.0.0.1:8765"}
POST = {**LOCAL, "Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"}
KEY = "loan_on_card"

BANK = {"kind": "bank", "name": "Example Checking", "institution": "Example Bank", "subtype": "checking",
        "balance": 5000.0, "balance_as_of": "2026-08-15"}
CARD = {"kind": "credit_card", "name": "Example Card", "institution": "Example Bank", "credit_limit": 10000.0,
        "balance": 2800.0, "balance_as_of": "2026-08-15"}
LOAN = {"kind": "loan", "name": "Tyre plan", "institution": "Example Bank", "subtype": "bnpl", "interest_rate": 0,
        "original_amount": 1800.0, "balance": 1200.0, "monthly_payment": 300.0, "match_pattern": "TYRE PLAN",
        "balance_as_of": "2026-09-01"}


def link(conn, links: dict) -> None:
    """Save the setting as the app does: {"<loan id>": <card id>}."""
    with conn:
        conn.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, '2026-09-26T00:00:00Z') "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (KEY, json.dumps(links)))


def setting(conn):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
    return json.loads(row[0]) if row else None


@pytest.fixture
def scene(conn):
    """A bank (5,000), a card owing 3,000 on TODAY (2,800 at the start of the month) whose balance includes the
    1,200 left on a 0% tyre plan, and that plan as a manual loan. Not linked yet."""
    bank = manual.create(conn, BANK, TODAY)
    card = manual.create(conn, CARD, TODAY)
    manual.edit(conn, card["id"], {"balance": 3000.0}, TODAY)           # a new balance, true today
    loan = manual.create(conn, LOAN, TODAY)
    insights.save_networth_excluded(conn, [])                          # Custom: every account
    return {"bank": bank["id"], "card": card["id"], "loan": loan["id"]}


@pytest.fixture
def linked(conn, scene):
    link(conn, {str(scene["loan"]): scene["card"]})
    return scene


def nw_id(i):
    return f"manual:{i}"


def group(nw, key):
    return next(g for g in nw["breakdown"] if g["key"] == key)


# --- the setting's read ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    (None, {}), ("", {}), ("not json", {}), ("[]", {}), ("[[3, 2]]", {}), ('"3"', {}), ("7", {}), ("null", {}),
    ('{"3": 2}', {3: 2}),
    ('{"3": 2, "4": 2, "5": 9}', {3: 2, 4: 2, 5: 9}),                     # a card may hold several loans
    ('{"3": "2", "4": 2}', {4: 2}),                                         # a bad entry is skipped, the rest apply
    ('{"x": 2, "0": 2, "03": 2, "-3": 2, "3.0": 2, "4": 2}', {4: 2}),
    ('{"3": true, "4": 0, "5": -2, "6": 2.5, "7": null, "8": [2], "9": 2}', {9: 2}),
    ('{"3": 3}', {}),                                                       # a loan is never its own card
])
def test_the_setting_reads_malformed_values_as_no_links(raw, want):
    from hermes_finance import oncard
    assert oncard.parse(raw) == want


def test_a_malformed_saved_value_counts_the_loan_on_its_own(conn, scene):
    with conn:
        conn.execute("INSERT INTO settings (key, value, updated_at) VALUES (?, '{\"broken', 'x')", (KEY,))
    nw = insights.net_worth(conn, history=False, today=TODAY)
    assert nw["debts"] == 4200.0 and group(nw, "loans")["total"] == 1200.0


# --- net worth --------------------------------------------------------------------------------------------------

def test_without_a_link_every_liability_counts_as_before(conn, scene):
    nw = insights.net_worth(conn, today=TODAY)
    assert (nw["assets"], nw["debts"], nw["net"]) == (5000.0, 4200.0, 800.0)
    assert group(nw, "loans")["total"] == 1200.0 and group(nw, "cards")["total"] == 3000.0
    assert [(p["date"], p["debts"]) for p in nw["history"]] == [
        ("2026-08-15", 2800.0), ("2026-09-01", 4000.0), (TODAY.isoformat(), 4200.0)]
    assert portfolio.debt(conn, TODAY)["total"] == 4200.0 and manual.summary(conn, TODAY)["debts"] == 4200.0


def test_a_linked_loan_is_counted_once_in_its_card(conn, linked):
    nw = insights.net_worth(conn, today=TODAY)
    assert (nw["assets"], nw["debts"], nw["net"]) == (5000.0, 3000.0, 2000.0)
    assert nw["manual"]["debts"] == 3000.0
    loans, cards = group(nw, "loans"), group(nw, "cards")
    assert (loans["count"], loans["total"], loans["signed"]) == (1, 0.0, 0.0)       # still listed, counted in the card
    assert loans["on_cards"] == {"count": 1, "total": 1200.0}
    assert (cards["count"], cards["total"], cards["instalments"]) == (1, 3000.0, 1200.0)
    # the invariant: the groups add up to the totals
    assert round(sum(g["total"] for g in nw["breakdown"] if not g["asset"]), 2) == nw["debts"]
    assert round(sum(g["signed"] for g in nw["breakdown"]), 2) == nw["net"]


def test_custom_counts_the_loan_through_its_card(conn, linked):
    nw = insights.net_worth(conn, history=False, today=TODAY)
    assert (nw["custom"]["debts"], nw["custom"]["net"]) == (3000.0, 2000.0)
    assert group(nw, "loans")["custom"] == {"count": 1, "total": 0.0, "signed": 0.0}
    left_card = insights.net_worth(conn, history=False, excluded=[nw_id(linked["card"])], today=TODAY)
    assert (left_card["custom"]["debts"], left_card["custom"]["net"]) == (0.0, 5000.0)   # the instalments go with it
    assert [a["id"] for a in left_card["custom"]["excluded"]] == [nw_id(linked["card"])]
    left_loan = insights.net_worth(conn, history=False, excluded=[nw_id(linked["loan"])], today=TODAY)
    assert left_loan["custom"]["debts"] == 3000.0                                     # nothing changes
    assert round(sum(g["custom"]["signed"] for g in left_card["breakdown"]), 2) == left_card["custom"]["net"]


def test_history_applies_the_link_to_every_point(conn, linked):
    nw = insights.net_worth(conn, today=TODAY)
    # the loan's own balance days (2026-09-01) add no point: it's in no point's total, like an account the policy hides
    assert [(p["date"], p["debts"], p["custom_debts"]) for p in nw["history"]] == [
        ("2026-08-15", 2800.0, 2800.0), (TODAY.isoformat(), 3000.0, 3000.0)]
    assert all(p["net"] == round(p["assets"] - p["debts"], 2) for p in nw["history"])
    # a direct call reads the saved links too (as it reads the saved account policy)
    assert insights.net_worth_history(conn)["history"] == nw["history"]


def test_month_change_leaves_the_linked_loan_out(conn, linked):
    nw = insights.net_worth(conn, history=False, today=TODAY)
    cards, loans = group(nw, "cards"), group(nw, "loans")
    assert cards["month_start"] == 2800.0 and cards["month_change"]["amount"] == -200.0
    assert loans["month_start"] is None and loans["month_change"] is None      # nothing in the group counts on its own


def test_month_change_without_a_link_is_unchanged(conn, scene):
    loans = group(insights.net_worth(conn, history=False, today=TODAY), "loans")
    assert loans["month_start"] == 1200.0 and loans["month_change"] == {"amount": 0.0, "pct": 0.0}


# --- when a link is ignored --------------------------------------------------------------------------------------

def test_the_link_is_ignored_while_the_card_is_excluded_by_the_account_policy(conn, linked):
    insights.save_excluded_accounts(conn, [nw_id(linked["card"])])
    nw = insights.net_worth(conn, history=False, today=TODAY)
    assert nw["debts"] == 1200.0 and group(nw, "loans")["total"] == 1200.0
    loan = next(m for m in manual.summary(conn, TODAY)["accounts"] if m["id"] == linked["loan"])
    assert loan["on_card"]["counted"] is False and "account policy" in loan["on_card"]["reason"]
    assert "counted on its own" in loan["on_card"]["label"]


def test_the_link_is_ignored_when_the_currencies_differ(conn, linked):
    with conn:
        conn.execute("UPDATE manual_accounts SET currency = 'EUR' WHERE id = ?", (linked["card"],))
    nw = insights.net_worth(conn, history=False, today=TODAY)
    assert nw["debts"] == 1200.0                                     # the EUR card is in no total; the loan counts
    loan = next(m for m in manual.summary(conn, TODAY)["accounts"] if m["id"] == linked["loan"])
    assert loan["on_card"]["counted"] is False and "EUR" in loan["on_card"]["reason"]


@pytest.mark.parametrize("which", ["card", "loan"])
def test_archiving_either_account_drops_the_link(conn, linked, which):
    manual.archive(conn, linked[which], TODAY)
    assert setting(conn) == {}
    nw = insights.net_worth(conn, history=False, today=TODAY)
    assert nw["debts"] == (1200.0 if which == "card" else 3000.0)


def test_a_link_to_an_account_gone_from_the_table_is_ignored(conn, linked):
    with conn:
        conn.execute("UPDATE manual_accounts SET archived_at = '2026-09-20T00:00:00Z' WHERE id = ?", (linked["card"],))
    assert insights.net_worth(conn, history=False, today=TODAY)["debts"] == 1200.0   # archived behind the app's back


# --- the views ---------------------------------------------------------------------------------------------------

def test_manual_summary_counts_once_and_labels_both_accounts(conn, linked):
    s = manual.summary(conn, TODAY)
    assert (s["assets"], s["debts"], s["net"]) == (5000.0, 3000.0, 2000.0)
    by_id = {m["id"]: m for m in s["accounts"]}
    loan, card = by_id[linked["loan"]], by_id[linked["card"]]
    assert loan["balance"] == 1200.0 and loan["signed"] == -1200.0           # its own balance, as before
    assert loan["on_card"] == {"id": linked["card"], "name": "Example Card", "counted": True, "reason": None,
                               "label": "Inside Example Card, counted in the card"}
    assert card["instalments"] == 1200.0
    assert card["instalment_loans"] == [{"id": linked["loan"], "name": "Tyre plan", "balance": 1200.0}]
    assert by_id[linked["bank"]].get("on_card") is None


def test_unlinked_accounts_carry_empty_link_fields(conn, scene):
    by_id = {m["id"]: m for m in manual.summary(conn, TODAY)["accounts"]}
    assert by_id[scene["loan"]]["on_card"] is None
    assert by_id[scene["card"]]["instalments"] == 0.0 and by_id[scene["card"]]["instalment_loans"] == []


def test_loans_and_debt_counts_the_card_in_full_and_lists_the_loan(conn, linked):
    d = portfolio.debt(conn, TODAY)
    assert d["total"] == 3000.0
    card, = d["cards"]
    assert (card["balance"], card["util"], card["instalments"]) == (3000.0, 30.0, 1200.0)   # util: the full balance
    loan, = d["loans"]
    assert (loan["balance"], loan["paid_pct"], loan["on_card"]["id"]) == (1200.0, 33.33, linked["card"])
    assert loan["payoff"]["payments_left"] == 4 and loan["monthly_payment"] == 300.0
    bnpl = next(g for g in d["groups"] if g["key"] == "loan:bnpl")
    assert (bnpl["count"], bnpl["total"], bnpl["on_cards"]) == (1, 0.0, {"count": 1, "total": 1200.0})
    assert round(sum(g["total"] for g in d["groups"]), 2) == d["total"]
    assert d["on_cards"] == {"count": 1, "total": 1200.0}
    assert d["monthly"]["loans"] == 300.0                                  # its payment is still a monthly payment
    assert portfolio.debt(conn, TODAY)["total"] == insights.net_worth(conn, history=False, today=TODAY)["debts"]


def test_reads_and_agent_tools_agree(conn, linked):
    nw = reads.networth(conn, TODAY)
    assert (nw["debts"], nw["net"]) == (3000.0, 2000.0)
    g = next(x for x in nw["groups"] if x["key"] == "loans")
    assert (g["total"], g["on_cards"]) == (0.0, {"count": 1, "total": 1200.0})
    acct = g["accounts"][0]
    assert acct["balance"] == 1200.0 and acct["on_card"]["id"] == linked["card"]
    card = next(x for x in nw["groups"] if x["key"] == "cards")["accounts"][0]
    assert card["instalments"] == 1200.0
    text = reads.networth_text(nw)
    assert "inside Example Card" in text and "1,200.00 in instalments" in text
    loans = reads.loans(conn, TODAY)
    assert (loans["total"], loans["inside_cards"]) == (0.0, 1200.0)
    assert loans["loans"][0]["remaining"] == 1200.0 and loans["loans"][0]["on_card"]["name"] == "Example Card"
    assert "inside credit cards" in reads.loans_text(loans)
    path = config.db_path()
    tool_nw = tooldefs.run_read("finance_networth", {}, path, TODAY)          # the plugin's and MCP's read: read-only
    assert (tool_nw["debts"], tool_nw["net"]) == (3000.0, 2000.0)
    assert tooldefs.run_read("finance_networth", {"custom": True}, path, TODAY)["debts"] == 3000.0
    tool_loans = tooldefs.run_read("finance_loans", {}, path, TODAY)
    assert tool_loans["inside_cards"] == 1200.0 and tool_loans["loans"][0]["on_card"]["id"] == linked["card"]


def test_networth_custom_lists_the_loan_as_counted_in_its_card(conn, linked):
    """`finance networth-custom`: the loan keeps its own balance, says which card it is counted in, and adds 0; the
    counted rows' amounts add up to Custom's net."""
    p = reads.networth_custom(conn, TODAY)
    by = {a["id"]: a for a in p["accounts"]}
    loan, card = by[nw_id(linked["loan"])], by[nw_id(linked["card"])]
    assert (loan["balance"], loan["signed"], loan["counted_in"]) == (1200.0, 0.0, nw_id(linked["card"]))
    assert (card["signed"], card["counted_in"]) == (-3000.0, None)
    assert round(sum(a["signed"] for a in p["accounts"] if a["counted"]), 2) == p["custom"]["net"] == 2000.0
    assert "in Example Card" in reads.networth_custom_text(p)
    link(conn, {})   # no link: the loan counts on its own again
    loan = next(a for a in reads.networth_custom(conn, TODAY)["accounts"] if a["id"] == nw_id(linked["loan"]))
    assert (loan["signed"], loan["counted_in"]) == (-1200.0, None)


def test_accounts_api_payload(conn, linked, client):
    app = App(config.db_path(), lambda: client, "127.0.0.1", 8765)
    app.today = lambda: TODAY
    status, _, out = app.handle("GET", "/api/accounts", LOCAL, b"")
    d = json.loads(out)
    assert status == 200 and d["net_worth"]["debts"] == 3000.0
    loan = next(m for m in d["manual"] if m["id"] == linked["loan"])
    assert loan["on_card"]["counted"] is True
    status, _, out = app.handle("GET", "/api/debt", LOCAL, b"")
    assert json.loads(out)["total"] == 3000.0
    status, _, out = app.handle("GET", "/api/overview", LOCAL, b"")
    ov = json.loads(out)
    assert ov["net_worth"]["debts"] == 3000.0 and ov["debt"]["total"] == 3000.0


# --- writes: manual.py ---------------------------------------------------------------------------------------------

def test_edit_links_and_unlinks(conn, scene):
    m = manual.edit(conn, scene["loan"], {"on_card": scene["card"]}, TODAY)
    assert m["on_card"]["id"] == scene["card"] and setting(conn) == {str(scene["loan"]): scene["card"]}
    assert m["balance"] == 1200.0
    m = manual.edit(conn, scene["loan"], {"on_card": None}, TODAY)
    assert m["on_card"] is None and setting(conn) == {}
    assert manual.edit(conn, scene["loan"], {"on_card": None}, TODAY)["on_card"] is None   # unlinking twice is fine


def test_edit_can_change_other_fields_with_the_link(conn, scene):
    m = manual.edit(conn, scene["loan"], {"on_card": scene["card"], "name": "Tyre plan 2"}, TODAY)
    assert m["name"] == "Tyre plan 2" and m["on_card"]["id"] == scene["card"]


def test_create_a_loan_on_a_card(conn, scene):
    m = manual.create(conn, {**LOAN, "name": "Sofa plan", "balance": 600.0, "on_card": scene["card"]}, TODAY)
    assert m["on_card"]["name"] == "Example Card" and setting(conn) == {str(m["id"]): scene["card"]}
    card = next(x for x in manual.summary(conn, TODAY)["accounts"] if x["id"] == scene["card"])
    assert card["instalments"] == 600.0


def _bad_targets(conn, scene):
    other = manual.create(conn, {**CARD, "name": "Old card"}, TODAY)
    manual.archive(conn, other["id"], TODAY)
    euro = manual.create(conn, {**CARD, "name": "Euro card", "currency": "EUR"}, TODAY)
    return {"bank": scene["bank"], "loan": scene["loan"], "archived": other["id"], "euro": euro["id"]}


@pytest.mark.parametrize("value,needle", [
    ("bank", "must be one of your credit cards"), ("loan", "must be one of your credit cards"),
    ("archived", "archived"), ("euro", "EUR"), (99, "must be one of your credit cards"),
    ("2", "must be one of your credit cards"), (True, "must be one of your credit cards"),
    (0, "must be one of your credit cards"), (1.5, "must be one of your credit cards"),
])
def test_bad_links_are_refused_and_write_nothing(conn, scene, value, needle):
    targets = _bad_targets(conn, scene)
    value = targets.get(value, value) if isinstance(value, str) and value in targets else value
    before = [tuple(r) for r in conn.execute("SELECT * FROM manual_accounts")]
    with pytest.raises(manual.ManualError) as e:
        manual.edit(conn, scene["loan"], {"on_card": value, "name": "Renamed"}, TODAY)
    assert e.value.field == "on_card" and needle in str(e.value)
    assert [tuple(r) for r in conn.execute("SELECT * FROM manual_accounts")] == before and setting(conn) is None


def test_only_a_loan_takes_a_card(conn, scene):
    with pytest.raises(manual.ManualError) as e:
        manual.edit(conn, scene["card"], {"on_card": scene["card"]}, TODAY)
    assert e.value.field == "on_card" and "loans only" in str(e.value)
    with pytest.raises(manual.ManualError):
        manual.create(conn, {**BANK, "on_card": scene["card"]}, TODAY)
    assert conn.execute("SELECT COUNT(*) FROM manual_accounts").fetchone()[0] == 3 and setting(conn) is None


def test_a_refused_create_adds_no_account(conn, scene):
    with pytest.raises(manual.ManualError):
        manual.create(conn, {**LOAN, "name": "Sofa plan", "on_card": scene["bank"]}, TODAY)
    assert conn.execute("SELECT COUNT(*) FROM manual_accounts").fetchone()[0] == 3


def test_a_card_may_hold_several_loans(conn, scene):
    sofa = manual.create(conn, {**LOAN, "name": "Sofa plan", "balance": 600.0, "on_card": scene["card"]}, TODAY)
    manual.edit(conn, scene["loan"], {"on_card": scene["card"]}, TODAY)
    nw = insights.net_worth(conn, history=False, today=TODAY)
    assert nw["debts"] == 3000.0 and group(nw, "loans")["on_cards"] == {"count": 2, "total": 1800.0}
    card = next(x for x in manual.summary(conn, TODAY)["accounts"] if x["id"] == scene["card"])
    assert card["instalments"] == 1800.0 and [x["id"] for x in card["instalment_loans"]] == [scene["loan"], sofa["id"]]


# --- loan payments from the card -----------------------------------------------------------------------------------

def test_match_payments_applies_the_billed_instalment_to_the_loan_only(conn, linked):
    card_acct = f"manual:{linked['card']}"
    tx(conn, "2026-09-17", 300.0, "TYRE PLAN 03/06", name="TYRE PLAN 03/06", cat="Other Shopping",
       account_id=card_acct, item_id="import", tid="inst_3")
    spend_billed = insights.spend_by(conn)
    nw_before = insights.net_worth(conn, history=False, today=TODAY)
    dry = manual.match_payments(conn, dry_run=True, today=TODAY)
    assert [p["transaction_id"] for p in dry["applied"]] == ["inst_3"] and dry["dry_run"]
    out = manual.match_payments(conn, today=TODAY)
    assert [(p["transaction_id"], p["loan_id"], p["balance_after"]) for p in out["applied"]] == [
        ("inst_3", linked["loan"], 900.0)]
    rows = {r["id"]: r for r in conn.execute("SELECT id, balance FROM manual_accounts")}
    assert rows[linked["loan"]]["balance"] == 900.0 and rows[linked["card"]]["balance"] == 3000.0
    assert insights.spend_by(conn) == spend_billed                    # a loan payment never changes spending
    nw = insights.net_worth(conn, history=False, today=TODAY)
    assert (nw["debts"], nw["net"]) == (nw_before["debts"], nw_before["net"]) == (3000.0, 2000.0)
    assert group(nw, "loans")["on_cards"] == {"count": 1, "total": 900.0}
    assert portfolio.debt(conn, TODAY)["loans"][0]["last_payment"]["date"] == "2026-09-17"
    assert manual.match_payments(conn, today=TODAY)["applied"] == []   # once
    manual.unapply_payment(conn, "inst_3")
    assert manual.get(conn, linked["loan"])["balance"] == 1200.0


def test_rebuild_keeps_the_link(conn, linked):
    manual.edit(conn, linked["loan"], {"balance": 1000.0}, TODAY)
    assert setting(conn) == {str(linked["loan"]): linked["card"]}
    assert insights.net_worth(conn, history=False, today=TODAY)["debts"] == 3000.0


# --- JSON API ------------------------------------------------------------------------------------------------------

@pytest.fixture
def app(scene, client):
    a = App(config.db_path(), lambda: client, "127.0.0.1", 8765)
    a.today = lambda: TODAY
    return a


def call(app, method, path, body=None):
    raw = json.dumps(body).encode() if body is not None else b""
    status, _, out = app.handle(method, path, POST if method == "POST" else LOCAL, raw)
    return status, json.loads(out)


def test_api_edit_links_and_null_unlinks(app, conn, scene):
    status, m = call(app, "POST", f"/api/manual/{scene['loan']}", {"on_card": scene["card"]})
    assert status == 200 and m["on_card"]["id"] == scene["card"]
    status, lst = call(app, "GET", "/api/manual")
    assert status == 200 and lst["debts"] == 3000.0
    status, m = call(app, "POST", f"/api/manual/{scene['loan']}", {"on_card": None})
    assert status == 200 and m["on_card"] is None and setting(conn) == {}


@pytest.mark.parametrize("body", [{"on_card": "x"}, {"on_card": 99}, {"on_card": True}, {"on_card": 1.5}])
def test_api_errors_carry_the_field(app, conn, scene, body):
    status, d = call(app, "POST", f"/api/manual/{scene['loan']}", body)
    assert status == 400 and d["field"] == "on_card" and d["error"]
    assert setting(conn) is None


def test_api_create_with_a_card(app, conn, scene):
    status, m = call(app, "POST", "/api/manual", {**LOAN, "name": "Sofa plan", "on_card": scene["card"]})
    assert status == 200 and m["on_card"]["id"] == scene["card"]
    status, d = call(app, "POST", "/api/manual", {**LOAN, "name": "Bad plan", "on_card": scene["bank"]})
    assert status == 400 and d["field"] == "on_card"


# --- CLI -----------------------------------------------------------------------------------------------------------

def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_add_edit_list(conn, scene, capsys):
    code, out, err = run(capsys, "manual", "edit", scene["loan"], "--on-card", scene["card"])
    assert code == 0, err
    assert f"on card #{scene['card']} Example Card" in out
    code, out, _ = run(capsys, "manual", "list")
    assert code == 0 and f"on card #{scene['card']} Example Card" in out and "1,200.00 in instalments" in out
    assert "liabilities $3,000" in out
    code, out, _ = run(capsys, "manual", "list", "--json")
    assert json.loads(out)["debts"] == 3000.0
    code, out, _ = run(capsys, "manual", "edit", scene["loan"], "--on-card", "none")
    assert code == 0 and "on card" not in out and setting(conn) == {}
    code, out, err = run(capsys, "manual", "add", "--kind", "loan", "--name", "Sofa plan", "--institution", "Example Bank",
                         "--subtype", "bnpl", "--original-amount", "900", "--balance", "600", "--monthly-payment", "150",
                         "--on-card", scene["card"], "--json")
    assert code == 0, err
    assert json.loads(out)["on_card"]["id"] == scene["card"]
    code, out, _ = run(capsys, "networth", "--json")
    assert json.loads(out)["debts"] == 4200.0          # the card (3,000, the sofa plan's 600 inside) + the tyre plan


def test_cli_refuses_a_bad_card(conn, scene, capsys):
    before = [tuple(r) for r in conn.execute("SELECT * FROM manual_accounts")]
    code, _, err = run(capsys, "manual", "edit", scene["loan"], "--on-card", scene["bank"])
    assert code == 2 and "credit cards" in err
    assert [tuple(r) for r in conn.execute("SELECT * FROM manual_accounts")] == before and setting(conn) is None
    with pytest.raises(SystemExit) as e:
        cli.main(["manual", "edit", str(scene["loan"]), "--on-card", "soon"])
    assert e.value.code == 2 and "--on-card" in capsys.readouterr().err


def test_read_only_connection_reads_the_links(conn, linked):
    ro = db.connect_readonly(config.db_path())
    try:
        assert insights.net_worth(ro, history=False, today=TODAY)["debts"] == 3000.0
        assert portfolio.debt(ro, TODAY)["total"] == 3000.0
    finally:
        ro.close()
