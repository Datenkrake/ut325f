/* The UT325F web UI.
 *
 * The browser is only a view: the server owns the device, the history and
 * the MQTT publisher.  The live values and the state arrive over SSE, the
 * commands go to the REST endpoints.
 */
'use strict';

const CHANNELS = ['CH1', 'CH2', 'CH3', 'CH4'];
const SERIES = [
  { key: 'ch1', label: 'CH1', color: '#4da3ff' },
  { key: 'ch2', label: 'CH2', color: '#4ec9a0' },
  { key: 'ch3', label: 'CH3', color: '#e5c07b' },
  { key: 'ch4', label: 'CH4', color: '#c678dd' },
  { key: 'aux', label: 'AUX (unidentified)', color: '#7f848e' },
];

const state = {
  labels: CHANNELS.slice(),
  auxLabel: 'AUX (unidentified)',
  unit: 'C',
  visible: { ch1: true, ch2: true, ch3: true, ch4: true, aux: false },
  autoY: true,
  window: '1',
  customMinutes: 10,
  plot: null,
  times: [],
  series: [],
  downloadJob: null,
  pollTimer: null,
  lastSample: null,
  /* The state of the meter as it was last received and the fields the
   * user has touched.  A field the user touched is never overwritten by an
   * incoming state - otherwise the edit is gone before it can be applied. */
  device: null,
  edited: new Set(),
};

/* The settings the UI can write: the id of the control, the name of the
 * field in the settings and how the value is read and written. */
const SETTINGS_FIELDS = [
  { id: 'set-hold', field: 'hold', read: (el) => el.checked, write: (el, v) => { el.checked = !!v; }, unknown: false },
  { id: 'set-ble', field: 'bluetooth', read: (el) => el.checked, write: (el, v) => { el.checked = !!v; }, unknown: false },
  { id: 'set-poweroff', field: 'auto_power_off', read: (el) => el.checked, write: (el, v) => { el.checked = !!v; }, unknown: false },
  { id: 'set-interval', field: 'interval', read: (el) => Number(el.value), write: (el, v) => { el.value = v; }, unknown: '' },
  { id: 'set-unit', field: 'unit', read: (el) => el.value, write: (el, v) => { el.value = v; }, unknown: 'C' },
];

/* ------------------------------------------------------------------ utils */

function $(id) { return document.getElementById(id); }
function $$(sel) { return Array.from(document.querySelectorAll(sel)); }

function showError(message) {
  $('error-text').textContent = message;
  $('error-banner').classList.remove('hidden');
}

function clearError() {
  $('error-banner').classList.add('hidden');
}

async function api(path, options) {
  const response = await fetch(path, Object.assign({
    headers: { 'Content-Type': 'application/json' },
  }, options || {}));
  let body = null;
  try {
    body = await response.json();
  } catch (err) {
    body = { ok: false, detail: 'the server answered with an unreadable body' };
  }
  if (!body || body.ok === false) {
    const detail = (body && body.detail) || ('the request failed (' + response.status + ')');
    showError(detail);
    const error = new Error(detail);
    error.body = body;
    throw error;
  }
  return body;
}

function post(path, payload) {
  return api(path, { method: 'POST', body: JSON.stringify(payload || {}) });
}

function put(path, payload) {
  return api(path, { method: 'PUT', body: JSON.stringify(payload || {}) });
}

function fmt(value, digits) {
  if (value === null || value === undefined || Number.isNaN(value)) return '--';
  return value.toFixed(digits === undefined ? 2 : digits);
}

/* ------------------------------------------------------------------ graph */

function visibleSeries() {
  return SERIES.filter((s) => state.visible[s.key]);
}

/* uPlot works in "mode 1": the data is an array of arrays, the first one
 * holds the x values (the timestamps) and every further one the values of a
 * series.  The series list starts with a placeholder for the x axis.
 */
function plotData() {
  const data = [state.times.slice()];
  visibleSeries().forEach((s, index) => {
    data.push(state.series[index].data.slice());
  });
  return data;
}

function buildPlot() {
  const width = $('graph').clientWidth;
  const height = $('graph').clientHeight;
  const visible = visibleSeries();

  // The graph is redrawn from scratch when the series change, so the
  // buffers are reset here - the history is loaded again afterwards.
  state.times = [];
  state.series = visible.map(() => ({ data: [] }));

  const series = [{}].concat(visible.map((s) => ({
    label: s.label,
    stroke: s.color,
    width: s.key === 'aux' ? 1 : 1.5,
    points: { show: false },
  })));

  const options = {
    width: width,
    height: height,
    series: series,
    cursor: { drag: { x: true, y: false }, focus: { prox: 30 } },
    scales: { x: { time: true } },
    axes: [
      { stroke: '#8b93a1', grid: { stroke: '#2f3540' }, font: '11px system-ui' },
      {
        stroke: '#8b93a1',
        grid: { stroke: '#2f3540' },
        font: '11px system-ui',
        label: state.unit,
        labelFont: '11px system-ui',
        labelSize: 24,
        size: 54,
      },
    ],
    legend: { show: false },
    hooks: {
      setCursor: [() => refreshReadout()],
      drawAxes: [() => updateUnitLabel()],
    },
  };

  if (state.plot) {
    state.plot.destroy();
  }
  state.plot = new uPlot(options, plotData(), $('graph'));
  state.plot.setScale('y', { auto: state.autoY });
  window.__ut325f = state;

  // Double click resets the zoom to the preset window.
  $('graph').ondblclick = () => {
    if (state.autoY) state.plot.setScale('y', { auto: true });
    applyWindow(state.window);
  };

  // The wheel zooms the time axis.
  $('graph').addEventListener('wheel', (event) => {
    event.preventDefault();
    const range = state.plot.scales.x.max - state.plot.scales.x.min;
    const factor = event.deltaY > 0 ? 1.2 : 1 / 1.2;
    const center = (state.plot.scales.x.max + state.plot.scales.x.min) / 2;
    const half = Math.max(5, (range * factor) / 2);
    state.plot.setScale('x', { min: center - half, max: center + half });
  }, { passive: false });
}

function updateUnitLabel() {
  const plot = state.plot;
  if (!plot) return;
  const axis = plot.axes[1];
  if (axis && axis.label !== state.unit) {
    axis.label = state.unit;
    plot.redraw(false, true);
  }
}

function pushSample(sample) {
  state.lastSample = sample;
  const t = sample.t;
  const values = sample.ch.concat([sample.aux]);
  const visible = visibleSeries();
  visible.forEach((s, index) => {
    const key = s.key === 'aux' ? 4 : ['ch1', 'ch2', 'ch3', 'ch4'].indexOf(s.key);
    state.series[index].data.push(values[key]);
  });
  state.times.push(t);
  // Keep the buffer bounded - the server keeps the full history anyway.
  if (state.times.length > 20000) {
    state.times.shift();
    state.series.forEach((bucket) => bucket.data.shift());
  }
  state.plot.setData(plotData());
}

function applyWindow(which) {
  state.window = which;
  const now = Date.now() / 1000;
  let from = null;
  let to = null;
  if (which === 'all') {
    from = undefined;
    to = undefined;
  } else if (which === 'custom') {
    from = now - state.customMinutes * 60;
  } else {
    from = now - Number(which) * 60;
  }

  const query = [];
  if (from !== null && from !== undefined) query.push('from=' + from);
  if (to !== null && to !== undefined) query.push('to=' + to);

  api('/api/history' + (query.length ? '?' + query.join('&') : ''))
    .then((body) => {
      const visible = visibleSeries();
      state.times = body.t.slice();
      state.series = visible.map((s) => ({
        data: (body[s.key] || []).slice(),
      }));
      state.plot.setData(plotData());
      if (state.autoY) state.plot.setScale('y', { auto: true });
      if (from !== undefined && to !== undefined) {
        state.plot.setScale('x', { min: from, max: to });
      } else if (from !== undefined) {
        state.plot.setScale('x', { min: from, max: undefined });
      } else {
        state.plot.setScale('x', { min: undefined, max: undefined });
      }
    })
    .catch(() => { /* the error banner already shows it */ });
}

function refreshReadout() {
  const readout = $('graph-readout');
  const plot = state.plot;
  if (!plot || plot.cursor.idx === null || plot.cursor.idx === undefined) {
    readout.textContent = 'move the pointer over the graph for the values';
    return;
  }
  const idx = plot.cursor.idx;
  const parts = visibleSeries().map((s, i) => {
    const value = state.series[i] ? state.series[i].data[idx] : null;
    return s.label + ' ' + fmt(value);
  });
  const time = state.times[idx] ? new Date(state.times[idx] * 1000) : null;
  readout.textContent = (time ? time.toLocaleTimeString() : '') + '  ' + parts.join('   ');
}

/* ------------------------------------------------------------------ values */

function updateValues(sample) {
  state.unit = sample.unit || state.unit;
  const chans = $$('#values .chan');
  for (let i = 0; i < 4; i += 1) {
    const el = chans[i];
    el.querySelector('.chan-value').textContent = fmt(sample.ch[i]);
    const probe = el.querySelector('.probe');
    probe.classList.toggle('on', !!sample.probe[i]);
    probe.title = sample.probe[i] ? 'a thermocouple is attached' : 'no thermocouple';
  }
  const aux = chans[4];
  aux.querySelector('.chan-value').textContent = fmt(sample.aux);
}

/* ------------------------------------------------------------------ state */

function applyLink(link) {
  const dot = $('link-dot');
  dot.className = 'dot ' + (link.state || 'disconnected');
  $('link-state').textContent = link.state || 'disconnected';
  $('link-transport').textContent = link.transport || '-';
  if (link.age_s === null || link.age_s === undefined) {
    $('link-age').textContent = 'no frame yet';
  } else {
    $('link-age').textContent = 'last frame ' + link.age_s.toFixed(1) + ' s ago';
  }
  // The rate is measured over the last seconds - it says how often the
  // meter sends, not how long the last silence was.
  $('link-rate').textContent = link.rate_hz
    ? link.rate_hz.toFixed(2) + ' Hz' : '';

  // The frames the link had to drop - a number that grows means the USB
  // link is losing bytes.
  const bad = $('link-bad-frames');
  if (link.bad_frames) {
    bad.textContent = link.bad_frames + ' corrupt frame(s)';
    bad.classList.remove('hidden');
  } else {
    bad.classList.add('hidden');
  }

  const ble = link.transport === 'ble';
  const warning = $('control-warning');
  if (ble) {
    warning.textContent = 'The Bluetooth link is read only - the control of the '
      + 'meter is only available over USB.';
    warning.classList.remove('hidden');
  } else {
    warning.classList.add('hidden');
  }
  $$('#tabs [data-page="settings"] .btn, #tabs [data-page="recording"] .btn, '
    + '#tabs [data-page="records"] .btn')
    .forEach((btn) => { btn.disabled = ble; });

  // A quiet link needs an explanation.  The meter only sends a frame when
  // the measurement changes, so a steady reading is quiet for a while -
  // that is normal.  A link that stays quiet and does not answer the
  // commands is the broken one.
  const stale = link.state === 'stale' || link.state === 'error';
  const hint = $('stale-hint');
  if (stale) {
    if (link.state === 'error') {
      $('stale-text').textContent = 'The link failed: '
        + (link.error || 'unknown reason')
        + ' - unplug the meter and plug it in again, or switch the transport.';
    } else if (link.transport === 'usb') {
      $('stale-text').textContent = 'The meter is not sending frames. Two '
        + 'different states look the same from here. If the display and the '
        + 'buttons still work, the meter is asleep: it reports only when the '
        + 'measurement changes, and the answers to the commands travel with '
        + 'those frames - touch the probe and the readings and the answers '
        + 'come back. If the display is dark and the buttons do nothing (not '
        + 'even the backlight), the meter has switched itself off (the auto '
        + 'power off after ten minutes without a button press): switch it on '
        + 'and unplug the USB cable, because the CH340 in the meter stops '
        + 'passing data when the meter is off. It reports continuously (about '
        + '2.8 frames a second) only in its timing measurement mode, the one '
        + 'that shows "MAX" on the display - and then it does not answer the '
        + 'commands either. The reset below is the other way out.';
    } else {
      $('stale-text').textContent = 'The meter is not sending frames over '
        + 'Bluetooth. It may be out of range or asleep - the reset below is '
        + 'the way out.';
    }
    hint.classList.remove('hidden');
  } else {
    hint.classList.add('hidden');
  }
}

function applyDevice(device) {
  if (!device) return;
  state.device = device;

  // The meter does not answer: the readings still come in, but the state of
  // the meter is unknown.
  const degraded = $('link-degraded');
  if (device.degraded) {
    degraded.textContent = 'degraded: '
      + (device.degraded_reason || 'the meter does not answer');
    degraded.classList.remove('hidden');
  } else {
    degraded.classList.add('hidden');
  }

  const settings = device.settings;
  SETTINGS_FIELDS.forEach((spec) => {
    // A field the user has touched keeps its value - the incoming state
    // must not wipe the edit that is about to be applied.
    if (state.edited.has(spec.field)) return;
    const el = $(spec.id);
    if (settings) {
      spec.write(el, settings[spec.field]);
    } else {
      // The settings are unknown - a stale value would be a lie.
      spec.write(el, spec.unknown);
    }
  });
  if (settings) {
    $('ro-measure').textContent = settings.measure_mode_name;
    $('ro-difference').textContent = settings.difference_mode_name;
    $('ro-mains').textContent = settings.mains_frequency_name;
    state.unit = settings.unit;
  } else {
    $('ro-measure').textContent = 'unknown';
    $('ro-difference').textContent = 'unknown';
    $('ro-mains').textContent = 'unknown';
  }
  updateSettingsHint(device);
  const record = $('record-state');
  if (device.recording) {
    record.textContent = 'recording';
    record.className = 'pill on';
  } else {
    record.textContent = 'stopped';
    record.className = 'pill off';
  }
  if (device.record_count !== null && device.record_count !== undefined) {
    $('record-count').textContent = device.record_count;
  }
}

/* What the settings panel says about itself: the changes that are not
 * applied yet and the state of the meter. */
function updateSettingsHint(device) {
  const hint = $('settings-hint');
  const parts = [];
  if (state.edited.size) {
    const names = SETTINGS_FIELDS
      .filter((spec) => state.edited.has(spec.field))
      .map((spec) => spec.field);
    parts.push('not applied yet: ' + names.join(', '));
  }
  if (device && device.degraded) {
    parts.push('the meter does not answer - its state is unknown, so only '
      + 'the fields you change are written');
  }
  hint.textContent = parts.join(' - ');
  hint.classList.toggle('hidden', parts.length === 0);
}

/* The values the user changed - only those are written to the meter. */
function editedSettings() {
  const values = {};
  SETTINGS_FIELDS.forEach((spec) => {
    if (!state.edited.has(spec.field)) return;
    values[spec.field] = spec.read($(spec.id));
  });
  return values;
}

function applyConfig(config) {
  if (!config) return;
  const labels = (config.channels && config.channels.labels) || CHANNELS;
  state.labels = labels.slice();
  state.auxLabel = (config.channels && config.channels.aux_label) || 'AUX (unidentified)';
  $$('.chan-label-input').forEach((input, i) => { input.value = state.labels[i] || CHANNELS[i]; });
  $('aux-label').textContent = state.auxLabel;
  SERIES[4].label = state.auxLabel;

  const mqtt = config.mqtt || {};
  $('mqtt-enabled').checked = !!mqtt.enabled;
  $('mqtt-host').value = mqtt.host || '';
  $('mqtt-port').value = mqtt.port || 1883;
  $('mqtt-prefix').value = mqtt.prefix || 'UT325F';
}

function applyMqtt(mqtt) {
  if (!mqtt) return;
  const pill = $('mqtt-state');
  if (!mqtt.enabled) {
    pill.textContent = 'disabled';
    pill.className = 'pill';
  } else if (mqtt.connected) {
    pill.textContent = 'connected to ' + mqtt.host;
    pill.className = 'pill on';
  } else {
    pill.textContent = mqtt.error || 'not connected';
    pill.className = 'pill off';
  }
}

/* ------------------------------------------------------------------ stream */

function connectStream() {
  const source = new EventSource('/api/stream');
  source.addEventListener('state', (event) => {
    const snapshot = JSON.parse(event.data);
    applyLink(snapshot.link);
    applyDevice(snapshot.device);
    applyConfig(snapshot.config);
    applyMqtt(snapshot.mqtt);
  });
  source.addEventListener('sample', (event) => {
    clearError();
    const sample = JSON.parse(event.data);
    updateValues(sample);
    pushSample(sample);
  });
  source.addEventListener('link', (event) => applyLink(JSON.parse(event.data)));
  source.addEventListener('device', (event) => applyDevice(JSON.parse(event.data)));
  source.addEventListener('mqtt', (event) => applyMqtt(JSON.parse(event.data)));
  source.addEventListener('config', (event) => applyConfig(JSON.parse(event.data)));
  source.addEventListener('log', (event) => {
    const data = JSON.parse(event.data);
    showError(data.message);
  });
  source.onerror = () => {
    // The browser reconnects on its own; the banner shows the link state.
  };
}

/* ------------------------------------------------------------------ actions */

async function refreshSnapshot() {
  try {
    const snapshot = await api('/api/state');
    applyLink(snapshot.link);
    applyDevice(snapshot.device);
    applyConfig(snapshot.config);
    applyMqtt(snapshot.mqtt);
  } catch (err) { /* the banner shows it */ }
}

function wireUp() {
  // -- the tabs
  $$('.tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      $$('.tab').forEach((t) => t.classList.remove('active'));
      $$('.tab-page').forEach((p) => p.classList.remove('active'));
      tab.classList.add('active');
      const page = document.querySelector('.tab-page[data-page="' + tab.dataset.tab + '"]');
      if (page) page.classList.add('active');
      if (tab.dataset.tab === 'logs') refreshLogs();
    });
  });

  // -- the window presets
  $$('#window-presets .btn[data-window]').forEach((btn) => {
    btn.addEventListener('click', () => {
      $$('#window-presets .btn[data-window]').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      applyWindow(btn.dataset.window);
    });
  });
  $('btn-custom-window').addEventListener('click', () => {
    state.customMinutes = Number($('custom-minutes').value) || 10;
    $$('#window-presets .btn[data-window]').forEach((b) => b.classList.remove('active'));
    applyWindow('custom');
  });

  // -- the Y axis
  $('btn-auto-y').addEventListener('click', () => {
    state.autoY = !state.autoY;
    $('btn-auto-y').classList.toggle('active', state.autoY);
    state.plot.setScale('y', state.autoY ? { auto: true } : { auto: false });
  });
  $('btn-reset-zoom').addEventListener('click', () => {
    state.plot.setScale('x', { min: undefined, max: undefined });
    if (state.autoY) state.plot.setScale('y', { auto: true });
    applyWindow(state.window);
  });
  // -- the series toggles
  const toggles = $('series-toggles');
  SERIES.forEach((s) => {
    const label = document.createElement('label');
    label.style.display = 'inline-flex';
    label.style.alignItems = 'center';
    label.style.gap = '.2rem';
    label.style.marginRight = '.5rem';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = state.visible[s.key];
    box.addEventListener('change', () => {
      state.visible[s.key] = box.checked;
      buildPlot();
      applyWindow(state.window);
    });
    const text = document.createElement('span');
    text.textContent = s.label;
    text.style.color = s.color;
    label.appendChild(box);
    label.appendChild(text);
    toggles.appendChild(label);
  });

  // -- the link
  $('btn-usb').addEventListener('click', () => post('/api/link/switch', { transport: 'usb' }));
  $('btn-ble').addEventListener('click', () => post('/api/link/switch', { transport: 'ble' }));
  $('btn-disconnect').addEventListener('click', () => post('/api/link/disconnect'));
  $('btn-error-dismiss').addEventListener('click', clearError);

  // -- the settings
  // A field the user touches is marked as edited: an incoming state does
  // not overwrite it any more, so the edit survives until it is applied.
  SETTINGS_FIELDS.forEach((spec) => {
    const el = $(spec.id);
    const mark = () => {
      state.edited.add(spec.field);
      updateSettingsHint(state.device);
    };
    el.addEventListener('input', mark);
    el.addEventListener('change', mark);
  });
  $('btn-apply-settings').addEventListener('click', async () => {
    // Only the fields the user changed are written - the rest of the form
    // may be a guess when the meter does not answer.
    const values = editedSettings();
    if (!Object.keys(values).length) {
      showError('nothing was changed');
      return;
    }
    const button = $('btn-apply-settings');
    button.disabled = true;
    button.textContent = 'Applying ...';
    try {
      await post('/api/device/settings', values);
      clearError();
      // The meter has the values now, so the form may follow the state.
      state.edited.clear();
      await refreshSnapshot();
    } catch (err) {
      // The banner shows it; the values the user chose stay in the form.
    } finally {
      button.disabled = false;
      button.textContent = 'Apply the settings';
    }
  });
  $('btn-revert-settings').addEventListener('click', () => {
    state.edited.clear();
    if (state.device) applyDevice(state.device);
  });
  $('btn-set-clock').addEventListener('click', async () => {
    try {
      await post('/api/device/clock', { timestamp: Date.now() / 1000 });
      clearError();
    } catch (err) { /* the banner shows it */ }
  });
  $$('.chan-label-input').forEach((input, i) => {
    input.addEventListener('change', () => {
      state.labels[i] = input.value;
      SERIES[i].label = input.value;
      put('/api/config', { channels: { labels: state.labels } });
    });
  });

  // -- the known state
  $('btn-known-state').addEventListener('click', showKnownStateDialog);
  $('btn-stale-reset').addEventListener('click', showKnownStateDialog);
  $('dlg-known-state-cancel').addEventListener('click',
                                               () => $('dlg-known-state').close());
  $('btn-known-state-confirm').addEventListener('click', async () => {
    await runKnownState();
  });

  // -- the recording
  $('btn-record-start').addEventListener('click', () => post('/api/device/recording', { action: 'start' }));
  $('btn-record-stop').addEventListener('click', () => post('/api/device/recording', { action: 'stop' }));

  // -- the records
  $('btn-download').addEventListener('click', async () => {
    const blocks = $('download-blocks').value;
    const body = { format: $('download-format').value };
    if (blocks) body.blocks = Number(blocks);
    try {
      const result = await post('/api/device/records/download', body);
      state.downloadJob = result.data.id;
      $('btn-download-cancel').disabled = false;
      pollJob();
    } catch (err) { /* the banner shows it */ }
  });
  $('btn-download-cancel').addEventListener('click', async () => {
    if (!state.downloadJob) return;
    await post('/api/jobs/' + state.downloadJob + '/cancel', {});
  });
  $('btn-erase').addEventListener('click', async () => {
    let count = '-';
    try {
      const result = await api('/api/device/records/count');
      count = result.data;
    } catch (err) { /* the banner shows it */ }
    $('erase-count').textContent = 'The meter holds ' + count + ' stored record(s).';
    $('erase-confirm').value = '';
    $('dlg-erase').showModal();
  });
  $('btn-erase-confirm').addEventListener('click', async () => {
    if ($('erase-confirm').value !== 'ERASE') {
      showError('the confirmation has to be exactly ERASE');
      return;
    }
    try {
      await post('/api/device/records/erase', { confirm: 'ERASE' });
      clearError();
      $('dlg-erase').close();
      await refreshSnapshot();
    } catch (err) { /* the banner shows it */ }
  });
  $('dlg-erase-cancel').addEventListener('click', () => $('dlg-erase').close());

  // -- MQTT
  $('btn-mqtt-save').addEventListener('click', async () => {
    try {
      await put('/api/config', {
        mqtt: {
          enabled: $('mqtt-enabled').checked,
          host: $('mqtt-host').value,
          port: Number($('mqtt-port').value),
          prefix: $('mqtt-prefix').value,
        },
      });
      clearError();
      showError('The MQTT settings were saved - they take effect after a restart.');
    } catch (err) { /* the banner shows it */ }
  });
  $('btn-mqtt-test').addEventListener('click', async () => {
    try {
      const result = await post('/api/mqtt/test', {
        host: $('mqtt-host').value,
        port: Number($('mqtt-port').value),
        prefix: $('mqtt-prefix').value,
      });
      clearError();
      showError(result.detail);
    } catch (err) { /* the banner shows it */ }
  });

  // -- the logs
  $('btn-refresh-logs').addEventListener('click', refreshLogs);

  // -- the resize
  window.addEventListener('resize', () => {
    if (!state.plot) return;
    state.plot.setSize({ width: $('graph').clientWidth, height: $('graph').clientHeight });
  });
}

function showDiff(data) {
  if (!data || !data.before || !data.final) return;
  const table = $('diff-table');
  table.innerHTML = '';
  Object.keys(data.final).forEach((key) => {
    const tr = document.createElement('tr');
    const th = document.createElement('th');
    th.textContent = key;
    const td = document.createElement('td');
    const before = data.before[key];
    const after = data.final[key];
    td.textContent = String(before) === String(after)
      ? String(after)
      : String(before) + ' → ' + String(after);
    tr.appendChild(th);
    tr.appendChild(td);
    table.appendChild(tr);
  });
  $('dlg-diff').showModal();
}

/* The reset to the known state: the way out of a meter that shows the
 * clock instead of the readings. */
async function showKnownStateDialog() {
  // The server owns the known state; the page only shows it.
  let preview;
  try {
    preview = (await api('/api/device/known-state')).data;
  } catch (err) {
    return;
  }
  const target = preview.target;
  const before = preview.current || {};
  const show = (field, value) => {
    if (typeof value === 'boolean') return value ? 'on' : 'off';
    if (field === 'interval') return value + ' s';
    return String(value);
  };
  const names = {
    hold: 'HOLD',
    measure_mode_name: 'Measure mode',
    difference_mode_name: 'Difference mode',
    unit: 'Temperature unit',
    mains_frequency_name: 'Mains frequency',
    interval: 'Sampling interval',
    bluetooth: "The meter's Bluetooth",
    auto_power_off: 'Auto power off',
  };
  const table = $('known-state-table');
  table.innerHTML = '';
  Object.keys(target).forEach((field) => {
    const tr = document.createElement('tr');
    const th = document.createElement('th');
    th.textContent = names[field] || field;
    const td = document.createElement('td');
    const wanted = show(field, target[field]);
    const current = before[field];
    td.textContent = (current === undefined || current === null)
      ? '→ ' + wanted
      : (current === target[field]
        ? 'already ' + wanted
        : show(field, current) + ' → ' + wanted);
    tr.appendChild(th);
    tr.appendChild(td);
    table.appendChild(tr);
  });
  $('dlg-known-state').showModal();
}

async function runKnownState() {
  const button = $('btn-known-state-confirm');
  button.disabled = true;
  button.textContent = 'Resetting ...';
  try {
    const result = await post('/api/device/known-state', { confirm: true });
    clearError();
    $('dlg-known-state').close();
    showDiff(result.data);
    await refreshSnapshot();
  } catch (err) {
    // The reset goes out even when the meter does not answer - the server
    // says what happened in the detail.
    showError((err.body && err.body.detail) || err.message);
  } finally {
    button.disabled = false;
    button.textContent = 'Reset';
  }
}

async function refreshLogs() {
  try {
    const result = await api('/api/events?lines=200');
    $('log-lines').textContent = (result.lines || []).join('\n');
  } catch (err) { /* the banner shows it */ }
}

function pollJob() {
  if (!state.downloadJob) return;
  api('/api/jobs/' + state.downloadJob)
    .then((job) => {
      const bar = document.querySelector('#download-progress .bar');
      const text = document.querySelector('#download-progress .text');
      bar.style.width = Math.round(job.progress * 100) + '%';
      text.textContent = job.state === 'running'
        ? Math.round(job.progress * 100) + '%'
        : job.detail;
      if (job.state === 'running') {
        setTimeout(pollJob, 500);
      } else {
        state.downloadJob = null;
        $('btn-download-cancel').disabled = true;
        loadRecordFiles();
      }
    })
    .catch(() => { state.downloadJob = null; });
}

async function loadRecordFiles() {
  try {
    const result = await api('/api/records');
    const list = $('record-files');
    list.innerHTML = '';
    (result.files || []).forEach((file) => {
      const li = document.createElement('li');
      const link = document.createElement('a');
      link.href = '/api/records/' + encodeURIComponent(file.name);
      link.textContent = file.name;
      link.style.color = '#4da3ff';
      const size = document.createElement('span');
      size.textContent = '  ' + Math.round(file.size / 1024) + ' kB  '
        + new Date(file.modified * 1000).toLocaleString();
      size.style.color = '#8b93a1';
      li.appendChild(link);
      li.appendChild(size);
      // The report of a recording is generated on demand: the link opens
      // it in a new tab, the second one downloads it as a file.
      const lower = file.name.toLowerCase();
      if (lower.endsWith('.csv') || lower.endsWith('.json')) {
        const view = document.createElement('a');
        view.href = '/api/records/' + encodeURIComponent(file.name) + '/report';
        view.textContent = 'HTML';
        view.target = '_blank';
        view.style.color = '#4ec9a0';
        view.style.marginLeft = '.6rem';
        const save = document.createElement('a');
        save.href = '/api/records/' + encodeURIComponent(file.name)
          + '/report?download=1';
        save.textContent = 'HTML ↓';
        save.style.color = '#4ec9a0';
        save.style.marginLeft = '.4rem';
        li.appendChild(view);
        li.appendChild(save);
      }
      list.appendChild(li);
    });
  } catch (err) { /* the banner shows it */ }
}

/* ------------------------------------------------------------------ start */

function start() {
  buildPlot();
  wireUp();
  connectStream();
  refreshSnapshot();
  applyWindow('1');
  loadRecordFiles();
  state.pollTimer = setInterval(refreshSnapshot, 5000);
}

document.addEventListener('DOMContentLoaded', start);
