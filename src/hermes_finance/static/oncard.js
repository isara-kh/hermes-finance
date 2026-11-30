/* A loan held on a credit card (oncard.py): an instalment plan whose unbilled rest the card's balance already includes,
 * so it counts once, in the card. Loaded before app.js; app.js calls the function below with its helpers
 * (window.HF_EXT) before the first page is drawn. It counts such a loan as nothing on its own where the page adds
 * balances up itself (HOOKS.counted: the sidebar's "Added by you" total, the Custom sheet's preview and rows), says
 * where its money is counted (HOOKS.manualNote: the Accounts row's line two and its details, the Custom sheet, All
 * debts and the loan panel;
 * HOOKS.groupNote under the Loans group on Accounts and on Loans & debt), and adds "Paid through card" to the loan form
 * (FORMS.loan: saved as on_card with the rest of the form). Every string from the server goes in as text (h()). */
(window.HF_EXT = window.HF_EXT || []).push((X) => {
  'use strict';
  const {h, icon, money2, moneyIn, acctName, plural, S, HOOKS, FORMS, ensureAccounts} = X;
  const held = (m) => Boolean(m && m.on_card && m.on_card.counted);
  const cardName = (oc) => acctName(oc.name) || 'its card';

  HOOKS.counted = (m) => (held(m) ? 0 : m.balance);

  HOOKS.manualNote = (m, where, rest) => {
    const oc = m.on_card;
    // The Accounts row keeps its two lines: line two's words (after its whole figure, a loan's % paid off or a card's
    // use of its limit; words that may end in an ellipsis, so never a sum of money) say it, and the details panel says
    // it in full, with the amount.
    if (where === 'rest') {
      if (oc) return oc.counted ? `inside ${cardName(oc)} · counted there` : `paid through ${cardName(oc)} · counted on its own`;
      if (!m.instalments) return null;
      const plans = m.instalment_loans || [];
      const what = plans.length === 1 ? acctName(plans[0].name) : plural(plans.length, 'instalment plan');
      return `includes ${what}${rest ? ` · ${rest}` : ''}`;
    }
    if (where === 'fact') {
      if (oc) return ['Paid through card', oc.counted ? `${cardName(oc)} · counted in the card` : `${cardName(oc)} · counted on its own (${oc.reason})`];
      if (!m.instalments) return null;
      const names = (m.instalment_loans || []).map((l) => acctName(l.name)).filter(Boolean);
      return ['Instalments', `${money2(m.instalments)} included${names.length ? ` (${names.join(', ')})` : ''}`];
    }
    if (!oc) return null;
    if (where === 'sheet') return oc.counted ? `in ${cardName(oc)}` : null;
    if (where === 'debt') return oc.counted ? `inside ${cardName(oc)}` : null;
    if (where === 'panel') {
      return h('div', {class: 'w2', dataset: {onCard: String(oc.id)}}, h('span', {}, 'Paid through card'),
        h('b', {}, oc.counted ? `${cardName(oc)} · counted in the card` : `${cardName(oc)} · counted on its own (${oc.reason})`));
    }
    return null;
  };

  // Under the Loans group (Accounts) and a loan type's group (Loans & debt): the money its total leaves out, and where.
  HOOKS.groupNote = (g, where, rows) => {
    const oc = g.on_cards;
    if (!oc || !oc.count || (where === 'accounts' && g.key !== 'loans')) return null;
    const inside = (rows || []).filter(held);
    const what = inside.length === 1 ? acctName(inside[0].name) : plural(oc.count, 'loan');
    const text = `${money2(oc.total)} (${what}) is in your card balance, so it counts there`;
    return where === 'debt'
      ? h('div', {class: 'meta ocm', dataset: {onCards: String(oc.total)}}, h('span', {}, text))
      : h('div', {class: 'note ocn', dataset: {onCards: String(oc.total)}}, icon('info'), h('span', {}, `${text}.`));
  };

  // The loan form's "Paid through card": None, or one of the active manual credit cards.
  const idOf = (v) => (v && typeof v === 'object' ? v.id : v == null || v === '' ? null : Number(v));
  const onCardField = {key: 'on_card', label: 'Paid through card', type: 'oncard', optional: true,
    render(f, value, kind, {id, eid, lab, err}) {
      const current = idOf(value);
      const sel = h('select', {id, name: f.key, 'aria-describedby': eid});
      const options = () => {
        const cards = ((S.accounts && S.accounts.manual) || []).filter((m) => m.kind === 'credit_card' && !m.archived_at);
        sel.replaceChildren(h('option', {value: ''}, cards.length ? 'None' : 'None (add the card first)'),
          ...cards.map((c) => h('option', {value: String(c.id), selected: current === c.id},
            `${acctName(c.name)} · ${moneyIn(c.currency, c.balance, true)} owed`)));
      };
      options();
      if (!S.accounts) ensureAccounts().then(options).catch(() => {});
      const wrap = h('div', {class: 'fld', dataset: {key: f.key}}, h('label', {for: id}, lab), h('div', {class: 'inp sel'}, sel), err,
        h('div', {class: 'hint'}, 'For a plan the card’s balance already includes: it counts once, in the card.'));
      sel.addEventListener('change', () => {
        wrap.classList.remove('bad');
        err.textContent = '';
        sel.removeAttribute('aria-invalid');
        wrap.dispatchEvent(new Event('input', {bubbles: true}));
      });
      wrap.getValue = () => sel.value;
      wrap.input = sel;
      wrap.focusFirst = () => sel.focus();
      return wrap;
    },
    check: (raw) => [idOf(raw), null],
    same: (value, old) => idOf(value) === idOf(old)};
  if (FORMS && FORMS.loan && !FORMS.loan.f.some((f) => f.key === 'on_card')) FORMS.loan.f.push(onCardField);
});
