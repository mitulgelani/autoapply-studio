"""Page-side script that lists form controls. Shared by the interpreter and the interview."""
from __future__ import annotations

# Evaluated on the form root. `index` is the position among CONTROL_SELECTOR matches, so
# Python can address a control without writing anything into the page.
CONTROL_SELECTOR = "input, select, textarea"

EXTRACT_CONTROLS_JS = r"""
(root) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const textOf = node => {
    if (!node) return '';
    const copy = node.cloneNode(true);
    copy.querySelectorAll('input,select,textarea,button,script,style').forEach(n => n.remove());
    return clean(copy.textContent);
  };
  const byIds = ids => clean((ids || '').split(/\s+/).filter(Boolean)
    .map(id => textOf(document.getElementById(id))).join(' '));
  const ownLabel = el => byIds(el.getAttribute('aria-labelledby'))
    || clean(el.getAttribute('aria-label'))
    || clean(Array.from(el.labels || []).map(textOf).join(' '));
  const groupOf = el => el.closest('fieldset,[role=radiogroup],[role=group]');
  const groupLabel = group => {
    if (!group) return '';
    const legend = group.querySelector('legend');
    return byIds(group.getAttribute('aria-labelledby'))
      || clean(group.getAttribute('aria-label')) || textOf(legend);
  };
  const strip = s => s.replace(/\s*[*\u2731]+\s*$/, '');
  const shown = el => {
    const s = getComputedStyle(el);
    return el.getClientRects().length > 0 && s.visibility !== 'hidden';
  };
  // A custom-styled radio, checkbox or file input is often hidden behind its visible label.
  const reachable = el => shown(el)
    || (['radio', 'checkbox', 'file'].includes(el.type)
        && Array.from(el.labels || []).some(shown));

  const out = [];
  const radios = new Map();
  Array.from(root.querySelectorAll('input, select, textarea')).forEach((el, index) => {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type)) return;
    if (el.disabled || el.readOnly || !reachable(el)) return;
    const group = groupOf(el);
    const required = el.required || el.getAttribute('aria-required') === 'true';

    if (type === 'radio') {
      const key = el.name || ('#' + index);
      if (!radios.has(key)) {
        const item = {kind: 'radio', label: strip(groupLabel(group)), name: el.name || '',
                      id: '', required: false, filled: false, options: [], indices: []};
        radios.set(key, item);
        out.push(item);
      }
      const item = radios.get(key);
      item.required = item.required || required
        || !!(group && group.getAttribute('aria-required') === 'true');
      item.filled = item.filled || el.checked;
      item.options.push(ownLabel(el) || el.value);
      item.indices.push(index);
      return;
    }
    let kind = 'text', options = [], filled = el.value !== '';
    if (el.tagName === 'SELECT') {
      kind = 'select';
      options = Array.from(el.options).filter(o => o.value !== '' && !o.disabled)
        .map(o => clean(o.textContent));
    } else if (el.tagName === 'TEXTAREA') kind = 'textarea';
    else if (type === 'checkbox') { kind = 'checkbox'; filled = el.checked; }
    else if (type === 'file') { kind = 'file'; filled = el.files.length > 0; }
    else if (type === 'number') kind = 'number';
    out.push({kind, label: strip(ownLabel(el) || clean(el.getAttribute('placeholder'))),
              name: el.name || '', id: el.id || '', required, filled, options,
              indices: [index]});
  });
  return out;
}
"""
