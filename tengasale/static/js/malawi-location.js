/* The JSON and the server form share a single, versioned directory. */
(function () {
  'use strict';
  const region = document.getElementById('id_region');
  const district = document.getElementById('id_district');
  const area = document.getElementById('id_traditional_authority');
  const label = document.getElementById('place-label');
  const lookup = document.getElementById('place-lookup');
  const matches = document.getElementById('place-results');
  const feedback = document.getElementById('place-feedback');
  if (!region || !district || !area) return;
  let data;
  try {
    data = JSON.parse(document.getElementById('geography-data').textContent);
    if (!Object.keys(data).length) throw Error();
  } catch (_) {
    feedback.textContent = 'Could not load locations. Reload the page to try again.';
    return; // preserve the server-rendered values
  }
  const entries = [];
  for (const [r, children] of Object.entries(data)) {
    for (const [d, names] of Object.entries(children)) {
      entries.push([r, d, '']);
      for (const name of names) entries.push([r, d, name]);
    }
  }
  function selectOptions(field, names, prompt, saved) {
    field.replaceChildren(new Option(prompt, ''));
    for (const name of names) field.add(new Option(name, name));
    field.disabled = !names.length;
    field.value = names.includes(saved) ? saved : '';
  }
  function areas(saved) {
    const city = district.value.endsWith(' City');
    const part = city ? 'Ward or area' : 'Traditional authority or town';
    label.textContent = part;
    const names = (data[region.value] || {})[district.value] || [];
    selectOptions(area, names, district.value ? 'Select ' + part.toLowerCase() : 'Choose district or city first', saved);
  }
  function districts(saved, savedArea) {
    const names = Object.keys(data[region.value] || {});
    selectOptions(district, names, region.value ? 'Select district or city' : 'Choose region first', saved);
    areas(savedArea);
  }
  function clear() {
    lookup.value = '';
    matches.replaceChildren();
    feedback.textContent = '';
  }
  region.addEventListener('change', () => { clear(); districts('', ''); });
  district.addEventListener('change', () => { clear(); areas(''); });
  area.addEventListener('change', clear);
  districts(district.value, area.value);
  const key = s => s.toLowerCase().replace(/[^a-z0-9]/g, '');
  lookup.parentElement.hidden = false;
  lookup.addEventListener('keydown', e => {
    if (e.key === 'Escape') clear();
    if (e.key === 'Enter') { e.preventDefault(); matches.querySelector('button')?.focus(); }
  });
  lookup.addEventListener('input', () => {
    matches.replaceChildren();
    const q = key(lookup.value.trim().replace(/^s?t\/?a\s+/i, ''));
    if (!q) { feedback.textContent = ''; return; }
    const hits = entries.filter(([,d,n]) => key(n || d).includes(q));
    hits.sort((a,b) => key(b[2] || b[1]).startsWith(q) - key(a[2] || a[1]).startsWith(q));
    feedback.textContent = hits.length ? '' : 'No match. Choose from the lists below.';
    for (const [r,d,n] of hits.slice(0,6)) {
      const row = document.createElement('button');
      row.type = 'button';
      row.textContent = n ? n + ' · ' + d : d + ' · ' + r;
      row.addEventListener('click', () => {
        region.value = r;
        districts(d, n);
        clear();
        feedback.textContent = [r, d, n].filter(Boolean).join(' › ');
        area.dispatchEvent(new Event('input', { bubbles: true }));
        if (!n) area.focus();
      });
      matches.append(row);
    }
  });
}());
