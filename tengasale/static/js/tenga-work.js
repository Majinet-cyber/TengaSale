/* Enhance the existing HQ pages without duplicating a row or its actions. */
(() => {
  'use strict';
  const work = document.querySelector('body.hq-ws .hq-content');
  if (!work) return;
  const input = work.querySelector('#find-report');
  if (input) {
    const sectionList = Array.from(work.querySelectorAll('.rpt-section'));
    const filters = input.closest('.work-report-search');
    filters.hidden = false;
    input.addEventListener('input', () => {
      const query = input.value.trim().toLowerCase();
      let count = 0;
      for (const section of sectionList) {
        const name = section.querySelector('.rpt-section-title')?.textContent || '';
        const links = section.querySelectorAll('.rpt-export-btn');
        let found = 0;
        for (const link of links) {
          link.hidden = !(name + ' ' + link.textContent).toLowerCase().includes(query);
          if (!link.hidden) found++;
        }
        section.hidden = links.length > 0 && !found;
        count += found;
      }
      filters.querySelector('[data-report-count]').textContent = query
        ? (count ? count + (count === 1 ? ' match' : ' matches') : 'No results. Try another search.') : '';
    });
  }
  // Keep grouping, totals, merged cells and already responsive People tables intact.
  work.querySelectorAll('table').forEach(table => {
    if (table.matches('.hqp-table, [data-no-cards]') || !table.tHead || table.tHead.rows.length !== 1 ||
        table.tFoot || !table.tBodies.length || table.closest('.investor-report')) return;
    const headers = Array.from(table.tHead.rows[0].cells);
    if (headers.length < 2 || headers.some(h => h.colSpan !== 1 || h.rowSpan !== 1 || !h.textContent.trim())) return;
    const rows = Array.from(table.tBodies).flatMap(body => Array.from(body.rows));
    if (!rows.length || rows.some(r => r.cells.length !== headers.length ||
        Array.from(r.cells).some(c => c.rowSpan !== 1 || c.colSpan !== 1))) return;
    const labels = headers.map(h => h.textContent.trim().replace(/\s+/g, ' '));
    rows.forEach(row => Array.from(row.cells).forEach((cell,i) => {
      cell.dataset.columnLabel = labels[i];
    }));
    table.classList.add('work-records');
  });
})();
