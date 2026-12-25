"""The Account section of the Transactions Filters drawer, in headless Chrome: pick one or several accounts,
the draft counts what it would show, Apply puts ?account= in the hash and chips under the bar, and each chip
clears itself. Runs on the gate's "features" database (tests/gate_dbs.py), whose accounts are known.

Chip labels are the account's name + mask (no bank suffix), so the drawer label ("Name · Bank") is only
matched on its name part; the hash's ?account= values are the exact account ids and are asserted directly."""

from __future__ import annotations

import time
from datetime import date
from urllib.parse import parse_qs

import pytest

import gate_dbs
from cdp import Chrome, Server, find_chrome

pytestmark = pytest.mark.skipif(find_chrome() is None, reason="Chrome is not installed")
TODAY = date.today()
WAIT = "new Promise((r) => setTimeout(r, {ms}))"
T = "var T = (el) => (el ? el.textContent.replace(/\\s+/g, ' ').trim() : null);"

STATE = T + """({
  hash: location.hash,
  chips: [...document.querySelectorAll('#page .txchips > *')].filter((x) => x.getClientRects().length).map(T),
  badge: T(document.querySelector('#page .tfbtn .tfn:not([hidden])')),
  drawer: Boolean(document.querySelector('.tfd')),
  rows: document.querySelectorAll('#page .tx tr[data-tid]').length,
})"""


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    path = tmp_path_factory.mktemp("browseracct") / "finance.db"
    gate_dbs.build("features", path, TODAY)
    srv = Server(path, today=TODAY)
    yield srv
    srv.close()


@pytest.fixture(scope="module")
def chrome():
    with Chrome() as b:
        yield b


def go(b, site, width=1280):
    b.size(width, 900 if width > 800 else 844)
    b.goto(f"{site.url}/?t={time.time():.3f}#/transactions")
    b.settle()
    b.js(WAIT.format(ms=250))


def act(b, js, ms=450):
    b.js(f"(() => {{ {js}; return 1; }})()")
    b.js(WAIT.format(ms=ms))
    return b.js(STATE)


def params(hash_: str) -> dict:
    return parse_qs(hash_.partition("?")[2])


def accounts_in_drawer(b):
    return b.js(T + """[...document.querySelectorAll('.tfd .tfaccts .tfr')].map((r) => ({
      label: r.querySelector('.tft').textContent.trim(),
      checked: r.querySelector('.tfc').checked,
    }))""")


def chip_label_for(b, aria):
    return b.js("(() => { const c = [...document.querySelectorAll('#page .txchips .tfchip')]" +
                ".find((x) => (x.getAttribute('aria-label') || '') === " + repr("Remove account " + aria) + "); " +
                "return c ? c.getAttribute('aria-label') : null; })()")


def test_the_drawer_picks_accounts_applies_them_and_the_chips_clear_them(site, chrome):
    go(chrome, site)
    # the account ids the drawer rows stand for, in drawer order (facets.accounts order)
    facet_ids = chrome.js("fetch('/api/transactions?facets=1&limit=1').then((r) => r.json())"
                          ".then((d) => d.facets.accounts.map((a) => a.account_id))")
    act(chrome, "document.querySelector('#page .tfbtn').click()", 700)
    listed = accounts_in_drawer(chrome)
    assert len(listed) >= 2 and len(facet_ids) == len(listed), (facet_ids, listed)
    first_id, second_id = facet_ids[0], facet_ids[1]
    first_name = listed[0]["label"].split(" · ")[0]
    second_name = listed[1]["label"].split(" · ")[0]
    first_label = chrome.js(T + "(()=>{const r=document.querySelectorAll('.tfd .tfaccts .tfr')[0];" +
                            "return r?r.querySelector('.tfc').getAttribute('aria-label'):null;})()")
    # pick the first account: the button counts what the draft would show
    act(chrome, "[...document.querySelectorAll('.tfd .tfaccts .tfr')][0].querySelector('.tfc').click()", 700)
    listed = accounts_in_drawer(chrome)
    assert listed[0]["checked"]
    total_txt = chrome.js(T + "T(document.querySelector('.tfd .tfft .btn.w'))")
    assert total_txt.startswith("Show ") and ("payment" in total_txt), total_txt
    # Escape: nothing applied
    act(chrome, "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))", 300)
    s = chrome.js(STATE)
    assert not s["drawer"] and "account" not in params(s["hash"])
    # pick it for real and apply
    act(chrome, "document.querySelector('#page .tfbtn').click()", 600)
    act(chrome, "[...document.querySelectorAll('.tfd .tfaccts .tfr')][0].querySelector('.tfc').click()", 300)
    s = act(chrome, "document.querySelector('.tfd .tfft .btn.w').click()", 800)
    assert not s["drawer"] and params(s["hash"])["account"] == [first_id] and s["badge"] == "1"
    assert s["rows"] > 0
    assert any(first_name in c for c in s["chips"]), (first_name, s["chips"])
    # a second account (any-of), then clear the first chip alone
    act(chrome, "document.querySelector('#page .tfbtn').click()", 600)
    act(chrome, "[...document.querySelectorAll('.tfd .tfaccts .tfr')][1].querySelector('.tfc').click()", 300)
    s = act(chrome, "document.querySelector('.tfd .tfft .btn.w').click()", 800)
    assert sorted(params(s["hash"])["account"]) == sorted([first_id, second_id]) and s["badge"] == "2"
    label = chrome.js(T + "(()=>{const c=[...document.querySelectorAll('#page .txchips .tfchip')]" +
                      ".find((x)=>(x.getAttribute('aria-label')||'').startsWith('Remove account'));" +
                      "return c?c.getAttribute('aria-label'):null;})()")
    assert label and label.startswith("Remove account "), label
    s = act(chrome, f"document.querySelector('#page .txchips .tfchip[aria-label=\\\"{label}\\\"]').click()", 700)
    assert params(s["hash"])["account"] == [second_id] and s["badge"] == "1", params(s["hash"])
    assert any(second_name in c for c in s["chips"]), s["chips"]
    assert chrome.problems() == []


def test_account_picks_survive_a_reload_via_the_url(site, chrome):
    go(chrome, site)
    act(chrome, "document.querySelector('#page .tfbtn').click()", 600)
    act(chrome, "[...document.querySelectorAll('.tfd .tfaccts .tfr')][0].querySelector('.tfc').click()", 300)
    s = act(chrome, "document.querySelector('.tfd .tfft .btn.w').click()", 800)
    url = s["hash"]
    assert "account=" in url
    chrome.goto(f"{site.url}/{url}")
    chrome.settle()
    chrome.js(WAIT.format(ms=600))
    s = chrome.js(STATE)
    assert "account" in params(s["hash"]) and s["badge"] == "1" and s["rows"] > 0
    assert chrome.problems() == []
