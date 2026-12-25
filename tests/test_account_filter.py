"""The Transactions page's per-account filter: ?account= (may repeat, any of them matches).

Unlike ?bank= (by institution, so every account at one bank matches together), ?account= names the account itself:
the Plaid account_id, or manual:<id> for a hand-entered account. It composes with search, kind, bank, category,
group, tags and the window like every other filter; its facet counts ignore the account picks but follow the rest.
Saved searches keep it (txmeta), the web route takes repeated picks, `finance txns --account-pick` mirrors it, and
the CLI's existing --account (by id, last digits or name) keeps its meaning.
"""

from __future__ import annotations

from datetime import date

import pytest

import factory as f
from hermes_finance import api, classify, cli, features, reads, txmeta
from hermes_finance.web import App

TODAY = date(2026, 10, 20)
LOCAL = {"Host": "127.0.0.1:8765"}


@pytest.fixture
def two_accounts(conn):
    """October: Chase Checking (acc_chk) 3 rows, Nova Checking (acc_nova) 2 rows, plus a manual card import."""
    f.bank(conn, "item_a", "Chase")
    f.acct(conn, "acc_chk", current=1000.0)
    f.bank(conn, "item_b", "Nova")
    f.acct(conn, "acc_nova", item_id="item_b", name="Nova Checking", mask="9876")
    t = {
        "lunch": f.tx(conn, "2026-10-06", 18.25, "Chipotle", cat="Eating Out", tid="t-lunch"),
        "coffee": f.tx(conn, "2026-10-07", 4.50, "Blue Bottle", cat="Eating Out", tid="t-coffee"),
        "pay": f.tx(conn, "2026-10-06", -2000.00, "Payroll", cat="Income", tid="t-pay"),
        "dinner": f.tx(conn, "2026-10-09", 22.40, "Sweetgreen", cat="Eating Out",
                       account_id="acc_nova", item_id="item_b", tid="t-dinner"),
        "movie": f.tx(conn, "2026-10-14", 21.50, "AMC", cat="Entertainment",
                      account_id="acc_nova", item_id="item_b", tid="t-movie"),
    }
    # a hand-entered (manual) account and one import row on it, as slip_add writes them
    conn.execute("INSERT INTO manual_accounts (kind, name, institution, balance, balance_as_of, created_at, updated_at) "
                 "VALUES ('credit_card', 'Test Card', 'TestBank', 100.0, '2026-10-01', "
                 "'2026-10-01T00:00:00Z', '2026-10-01T00:00:00Z')")
    mid = conn.execute("SELECT id FROM manual_accounts WHERE name = 'Test Card'").fetchone()[0]
    t["manual_row"] = f.tx(conn, "2026-10-11", 55.00, "Manual Shop", cat="Groceries",
                           account_id=f"manual:{mid}", item_id="import", tid="t-manual")
    conn.execute("UPDATE transactions SET source = 'import' WHERE transaction_id = 't-manual'")
    classify.set_category(conn, t["manual_row"], "Groceries")
    t["manual_account"] = f"manual:{mid}"
    t["manual_row"] = "t-manual"
    return t


def get(conn, **params):
    return api.transactions(conn, {"month": "2026-10", "limit": "500", **params}, TODAY)


def ids(page):
    return [r["transaction_id"] for r in page["rows"]]


def test_account_filter_matches_one_account_any_of(two_accounts, conn):
    t = two_accounts
    assert set(ids(get(conn, account="acc_chk"))) == {t["lunch"], t["coffee"], t["pay"]}
    assert set(ids(get(conn, account="acc_nova"))) == {t["dinner"], t["movie"]}
    both = get(conn, account=["acc_chk", "acc_nova"])
    assert set(ids(both)) == {t["lunch"], t["coffee"], t["pay"], t["dinner"], t["movie"]}
    assert both["total"] == 5
    # the same pick as one name or a list is the same filter
    assert ids(get(conn, account=["acc_chk"])) == ids(get(conn, account="acc_chk"))


def test_account_filter_matches_a_manual_account_by_its_id(two_accounts, conn):
    t = two_accounts
    page = get(conn, account=t["manual_account"])
    assert ids(page) == [t["manual_row"]] and page["total"] == 1
    assert page["rows"][0]["account_name"] == "Test Card"
    # unknown accounts match nothing (no error: the page shows "Nothing matches")
    assert get(conn, account="manual:9999")["total"] == 0
    assert get(conn, account="nope")["total"] == 0


def test_account_composes_with_kind_bank_category_q_and_window(two_accounts, conn):
    t = two_accounts
    assert set(ids(get(conn, account="acc_chk", kind="spend"))) == {t["lunch"], t["coffee"]}
    assert set(ids(get(conn, account="acc_chk", kind="income"))) == {t["pay"]}
    # bank is by institution: it narrows within the account picks, never widens them
    assert ids(get(conn, account="acc_chk", bank="Nova")) == []
    assert set(ids(get(conn, account="acc_chk", bank="Chase"))) == {t["lunch"], t["coffee"], t["pay"]}
    assert ids(get(conn, account="acc_chk", category="Entertainment")) == []
    assert ids(get(conn, account=["acc_chk", "acc_nova"], category="Eating Out", q="blue")) == [t["coffee"]]
    assert api.transactions(conn, {"account": "acc_chk", "since": "2026-10-07", "until": "2026-10-31",
                                   "limit": "500"}, TODAY)["total"] == 1
    # counts, sum and day totals follow the account picks
    page = get(conn, account="acc_nova")
    assert page["counts"] == {"all": 2, "review": 0, "spend": 2, "income": 0, "transfers": 0}
    assert page["sum"] == round(22.40 + 21.50, 2)
    assert page["days"]["2026-10-09"] == {"count": 1, "total": 22.40}


def test_account_facets_ignore_the_account_picks_but_follow_the_rest(two_accounts, conn):
    t = two_accounts
    facets = get(conn, facets="1")["facets"]["accounts"]
    assert facets == [
        {"account_id": "acc_chk", "name": "Checking", "mask": "1234", "institution": "Chase", "count": 3},
        {"account_id": "acc_nova", "name": "Nova Checking", "mask": "9876", "institution": "Nova", "count": 2},
        {"account_id": t["manual_account"], "name": "Test Card", "mask": None, "institution": "TestBank", "count": 1},
    ]
    # picking an account does not zero the others' counts (so another can be added)
    picked = get(conn, account="acc_chk", facets="1")["facets"]["accounts"]
    assert picked == facets
    # ...but the rest of the filters do narrow them
    spend = get(conn, account="acc_chk", kind="spend", facets="1")["facets"]["accounts"]
    assert spend == [
        {"account_id": "acc_chk", "name": "Checking", "mask": "1234", "institution": "Chase", "count": 2},
        {"account_id": "acc_nova", "name": "Nova Checking", "mask": "9876", "institution": "Nova", "count": 2},
        {"account_id": t["manual_account"], "name": "Test Card", "mask": None, "institution": "TestBank", "count": 1},
    ]
    by_cat = get(conn, category="Entertainment", facets="1")["facets"]["accounts"]
    assert by_cat == [
        {"account_id": "acc_chk", "name": "Checking", "mask": "1234", "institution": "Chase", "count": 0},
        {"account_id": "acc_nova", "name": "Nova Checking", "mask": "9876", "institution": "Nova", "count": 1},
        {"account_id": t["manual_account"], "name": "Test Card", "mask": None, "institution": "TestBank", "count": 0},
    ]


def test_saved_search_round_trips_account_picks(two_accounts, conn):
    t = two_accounts
    back = txmeta.save_filter(conn, "Chase only", {"account": "acc_chk"})["filters"]
    assert back == {"account": "acc_chk"}
    assert api.transactions(conn, {**back, "month": "2026-10"}, TODAY)["total"] == 3
    pair = txmeta.save_filter(conn, "Two accounts",
                              {"account": ["acc_chk", t["manual_account"]]})["filters"]
    assert pair == {"account": ["acc_chk", t["manual_account"]]}
    assert api.transactions(conn, {**pair, "month": "2026-10"}, TODAY)["total"] == 4
    got = features.saved_filters(conn, {"month": "2026-10"}, TODAY)["filters"]
    assert [(x["name"], x["count"]) for x in got] == [("Chase only", 3), ("Two accounts", 4)]


@pytest.mark.parametrize("filters,message", [
    ({"account": [f"manual:{i}" for i in range(api.MAX_PICKS + 1)]}, "at most 60"),
    ({"account": [3]}, "account must be text"),
])
def test_bad_saved_account_searches_are_refused(two_accounts, conn, filters, message):
    with pytest.raises(txmeta.TxMetaError, match=message):
        txmeta.save_filter(conn, "x", filters)


def test_the_route_takes_repeated_account_picks(two_accounts, conn, client):
    from hermes_finance import config
    app = App(config.db_path(), lambda: client)
    app.today = lambda: TODAY

    def call(path):
        status, _, raw = app.handle("GET", path, LOCAL, b"")
        return status, __import__("json").loads(raw)

    s, body = call("/api/transactions?month=2026-10&account=acc_chk&account=acc_nova&facets=1")
    assert s == 200 and body["total"] == 5 and "accounts" in body["facets"]
    s, body = call("/api/transactions?month=2026-10&account=acc_chk")
    assert s == 200 and body["total"] == 3


def test_finance_txns_mirrors_account_picks(two_accounts, conn, capsys, monkeypatch):
    t = two_accounts
    monkeypatch.setattr(cli, "_today", lambda: TODAY)
    assert cli.main(["txns", "--month", "2026-10", "--account-pick", "acc_chk", "--json"]) == 0
    import json
    got = json.loads(capsys.readouterr().out)
    assert {r["transaction_id"] for r in got["rows"]} == {t["lunch"], t["coffee"], t["pay"]}
    assert got["filters"]["account_pick"] == ["acc_chk"]
    assert cli.main(["txns", "--month", "2026-10", "--account-pick", "acc_chk",
                     "--account-pick", t["manual_account"], "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["total"] == 4 and got["filters"]["account_pick"] == ["acc_chk", t["manual_account"]]
    # the existing --account (by last digits or name) is untouched and composes the same SQL
    assert cli.main(["txns", "--month", "2026-10", "--account", "9876", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert {r["transaction_id"] for r in got["rows"]} == {t["dinner"], t["movie"]}
