/* The report of a recording.
 *
 * The file is self-contained: the data comes from the JSON in the page and
 * the plot library is inlined above it.
 */
'use strict';

const DATA = JSON.parse(document.getElementById('report-data').textContent);

const CHANNELS = ['ch1', 'ch2', 'ch3', 'ch4'];
const COLORS = {
  ch1: '#4da3ff',
  ch2: '#4ec9a0',
  ch3: '#e5c07b',
  ch4: '#c678dd',
};

const state = {
  visible: { ch1: true, ch2: true, ch3: true, ch4: true },
  autoY: true,
  plot: null,
  page: 0,
  pageSize: (DATA.meta && DATA.meta.page_size) || 500,
};

function $(id) { return document.getElementById(id); }

function fmt(value, digits) {
  if (value === null || value === undefined || Number.isNaN(value)) return '--';
  return value.toFixed(digits === undefined ? 2 : digits);
}

function label(key) {
  const labels = (DATA.meta && DATA.meta.labels) || [];
  return labels[CHANNELS.indexOf(key)] || key;
}

function visibleChannels() {
  return CHANNELS.filter((key) => state.visible[key]);
}

/* uPlot works in "mode 1": the data is an array of arrays, the first one
 * holds the x values (the timestamps) and every further one the values of a
 * series.  The series list starts with a placeholder for the x axis.
 */
function plotData() {
  const chart = DATA.chart;
  const data = [chart.t.slice()];
  visibleChannels().forEach((key) => {
    data.push(chart[key].slice());
  });
  return data;
}

function buildPlot() {
  const visible = visibleChannels();
  const series = [{}].concat(visible.map((key) => ({
    label: label(key),
    stroke: COLORS[key],
    width: 1.5,
    points: { show: false },
  })));

  const options = {
    width: $('graph').clientWidth,
    height: $('graph').clientHeight,
    series: series,
    cursor: { drag: { x: true, y: false }, focus: { prox: 30 } },
    scales: { x: { time: true } },
    axes: [
      { stroke: '#8b93a1', grid: { stroke: '#2f3540' }, font: '11px system-ui' },
      {
        stroke: '#8b93a1',
        grid: { stroke: '#2f3540' },
        font: '11px system-ui',
        label: (DATA.meta && DATA.meta.unit) || '°C',
        labelFont: '11px system-ui',
        labelSize: 24,
        size: 54,
      },
    ],
    legend: { show: false },
    hooks: {
      setCursor: [() => refreshReadout()],
    },
  };

  if (state.plot) {
    state.plot.destroy();
  }
  state.plot = new uPlot(options, plotData(), $('graph'));
  state.plot.setScale('y', { auto: state.autoY });
  window.__ut325f = state;
}

function refreshReadout() {
  const readout = $('graph-readout');
  const plot = state.plot;
  if (!plot || plot.cursor.idx === null || plot.cursor.idx === undefined) {
    readout.textContent = 'move the pointer over the graph for the values';
    return;
  }
  const idx = plot.cursor.idx;
  const chart = DATA.chart;
  const parts = visibleChannels().map((key) => {
    return label(key) + ' ' + fmt(chart[key][idx]);
  });
  // The time of the meter is what the record carries; the time of the
  // browser is what the axis shows.
  const meter = chart.raw[idx] || '';
  const local = chart.t[idx] ? new Date(chart.t[idx] * 1000) : null;
  if (!meter) {
    // The point under the pointer is the break of a gap - there is no
    // measurement there.
    readout.textContent = (local ? local.toLocaleString() + '   ' : '')
      + 'no measurement here - the meter was not measuring';
    return;
  }
  readout.textContent = (local ? local.toLocaleString() + '   ' : '')
    + 'meter ' + meter + '   ' + parts.join('   ');
}

function resetZoom() {
  /* uPlot keeps the range of the time axis when it is set to undefined,
   * so the whole recording is put back by hand. */
  const plot = state.plot;
  if (!plot) return;
  const times = plot.data[0] || [];
  if (times.length) {
    plot.setScale('x', { min: times[0], max: times[times.length - 1] });
  }
  if (state.autoY) plot.setScale('y', { auto: true });
}

function buildToggles() {
  const toggles = $('series-toggles');
  toggles.innerHTML = '';
  CHANNELS.forEach((key) => {
    const wrap = document.createElement('label');
    wrap.style.display = 'inline-flex';
    wrap.style.alignItems = 'center';
    wrap.style.gap = '.2rem';
    wrap.style.marginRight = '.5rem';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = state.visible[key];
    box.addEventListener('change', () => {
      state.visible[key] = box.checked;
      buildPlot();
    });
    const text = document.createElement('span');
    text.textContent = label(key);
    text.style.color = COLORS[key];
    wrap.appendChild(box);
    wrap.appendChild(text);
    toggles.appendChild(wrap);
  });
}

function buildTableHead() {
  const head = $('record-head');
  head.innerHTML = '';
  ((DATA.records && DATA.records.columns) || []).forEach((name) => {
    const th = document.createElement('th');
    th.textContent = name;
    head.appendChild(th);
  });
}

function renderTable() {
  const rows = (DATA.records && DATA.records.rows) || [];
  const size = state.pageSize;
  const pages = Math.max(1, Math.ceil(rows.length / size));
  if (state.page > pages - 1) state.page = pages - 1;
  if (state.page < 0) state.page = 0;
  const start = state.page * size;
  const end = Math.min(rows.length, start + size);

  const body = $('record-body');
  body.innerHTML = '';
  const fragment = document.createDocumentFragment();
  for (let i = start; i < end; i += 1) {
    const tr = document.createElement('tr');
    rows[i].forEach((value) => {
      const td = document.createElement('td');
      td.textContent = (value === null || value === undefined) ? '' : String(value);
      tr.appendChild(td);
    });
    fragment.appendChild(tr);
  }
  body.appendChild(fragment);

  $('page-info').textContent = rows.length
    ? 'records ' + (start + 1) + '-' + end + ' of ' + rows.length
      + ' - page ' + (state.page + 1) + ' of ' + pages
    : 'the file holds no records';
  $('btn-prev-page').disabled = state.page <= 0;
  $('btn-next-page').disabled = state.page >= pages - 1;
}

function wireUp() {
  $('btn-auto-y').addEventListener('click', () => {
    state.autoY = !state.autoY;
    $('btn-auto-y').classList.toggle('active', state.autoY);
    state.plot.setScale('y', state.autoY ? { auto: true } : { auto: false });
  });

  $('btn-reset-zoom').addEventListener('click', resetZoom);

  // The wheel zooms the time axis.
  $('graph').addEventListener('wheel', (event) => {
    event.preventDefault();
    const range = state.plot.scales.x.max - state.plot.scales.x.min;
    const factor = event.deltaY > 0 ? 1.2 : 1 / 1.2;
    const center = (state.plot.scales.x.max + state.plot.scales.x.min) / 2;
    const half = Math.max(5, (range * factor) / 2);
    state.plot.setScale('x', { min: center - half, max: center + half });
  }, { passive: false });

  // A double click resets the zoom.
  $('graph').ondblclick = resetZoom;

  $('btn-prev-page').addEventListener('click', () => {
    state.page -= 1;
    renderTable();
  });
  $('btn-next-page').addEventListener('click', () => {
    state.page += 1;
    renderTable();
  });

  window.addEventListener('resize', () => {
    if (!state.plot) return;
    state.plot.setSize({ width: $('graph').clientWidth, height: $('graph').clientHeight });
  });
}

function start() {
  buildToggles();
  buildTableHead();
  buildPlot();
  wireUp();
  renderTable();
}

document.addEventListener('DOMContentLoaded', start);
