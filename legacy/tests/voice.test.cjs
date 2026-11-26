const {test} = require('node:test');
const assert = require('node:assert/strict');
const {attach} = require('../web/voice.js');

function target() {
  return {value: '', textContent: '', disabled: false, readOnly: false, attrs: {}, events: {},
    setAttribute(key, value) { this.attrs[key] = value; },
    addEventListener(key, fn) { (this.events[key] ||= []).push(fn); },
    emit(key, event = {}) { for (const fn of this.events[key] || []) fn(event); }};
}
function setup({supported = true, secure = true, throws = false} = {}) {
  const sessions = [], timers = new Map();
  let timerId = 0;
  class Recognition {
    constructor() { sessions.push(this); }
    start() { if (throws) throw Error('unavailable'); this.onstart?.(); }
    stop() { this.stopped = true; }
    abort() { this.aborted = true; this.onend?.(); }
    result(...texts) { this.onresult({results: texts.map(transcript => [{transcript}])}); }
  }
  const environment = Object.assign(target(), {
    SpeechRecognition: supported ? Recognition : undefined, isSecureContext: secure,
    document: Object.assign(target(), {hidden: false}),
    setTimeout(fn, ms) { const id = ++timerId; timers.set(id, {fn, ms}); return id; },
    clearTimeout(id) { timers.delete(id); }
  });
  const elements = {button: target(), input: target(), status: target(), form: target()};
  elements.input.value = 'старый запрос';
  const controller = attach({...elements, environment});
  return {...elements, environment, sessions, timers, controller};
}

test('does not access the microphone until a user click; sets Russian language', () => {
  const v = setup();
  assert.equal(v.sessions.length, 0);
  v.button.emit('click');
  assert.equal(v.sessions[0].lang, 'ru-RU');
  assert.equal(v.input.readOnly, true);
  assert.equal(v.button.attrs['aria-pressed'], 'true');
});

test('interim results replace rather than duplicate words; final text stays editable', () => {
  const v = setup(); v.button.emit('click');
  const recognition = v.sessions[0];
  recognition.result('айфон семнадцать');
  recognition.result('айфон 17 про макс', '512 гигабайт');
  assert.equal(v.input.value, 'айфон 17 про макс 512 гигабайт');
  recognition.onend();
  assert.equal(v.input.readOnly, false);
  assert.match(v.status.textContent, /Проверьте/);
  assert.equal(v.timers.size, 0);
});

test('permission and network errors keep text and allow retry', () => {
  for (const error of ['not-allowed', 'network', 'audio-capture', 'service-not-allowed']) {
    const v = setup(); v.button.emit('click');
    v.sessions[0].onerror({error});
    assert.equal(v.input.value, 'старый запрос');
    assert.equal(v.input.readOnly, false);
    assert.equal(v.button.disabled, false);
    assert.ok(v.status.textContent);
    v.button.emit('click');
    assert.equal(v.sessions.length, 2);
  }
});

test('submit cancels recording and ignores late results without changing submitted text', () => {
  const v = setup(); v.button.emit('click');
  const recognition = v.sessions[0]; recognition.result('насос до 5000');
  v.form.emit('submit');
  recognition.result('неожиданный поздний результат');
  assert.equal(v.input.value, 'насос до 5000');
  assert.equal(recognition.aborted, true);
  assert.equal(v.input.readOnly, false);
});

test('stop waits for final words; missing end callback releases microphone via watchdog', () => {
  const v = setup(); v.button.emit('click'); v.button.emit('click');
  assert.equal(v.sessions[0].stopped, true);
  v.sessions[0].result('шуруповёрт Bosch');
  const watchdog = [...v.timers.values()].find(t => t.ms === 5000);
  watchdog.fn();
  assert.equal(v.sessions[0].aborted, true);
  assert.equal(v.input.value, 'шуруповёрт Bosch');
  assert.equal(v.button.disabled, false);
});

test('unsupported and insecure browsers explain fallback without breaking text input', () => {
  for (const config of [{supported:false}, {secure:false}]) {
    const v = setup(config);
    assert.equal(v.button.disabled, true);
    assert.equal(v.input.readOnly, false);
    assert.equal(v.sessions.length, 0);
    assert.ok(v.status.textContent.length > 20);
  }
});

test('start failure and hidden tab release input; old end event cannot end a new session', () => {
  const failed = setup({throws:true}); failed.button.emit('click');
  assert.equal(failed.input.readOnly, false);
  const v = setup(); v.button.emit('click'); const old = v.sessions[0];
  v.environment.document.hidden = true;
  v.environment.document.emit('visibilitychange');
  assert.equal(old.aborted, true);
  v.environment.document.hidden = false;
  v.button.emit('click'); old.onend();
  assert.equal(v.input.readOnly, true);
  v.environment.emit('pagehide');
  assert.equal(v.sessions[1].aborted, true);
});

test('one minute limit stops recording without submitting any search', () => {
  const v = setup(); let submitted = false;
  v.form.addEventListener('submit', () => { submitted = true; });
  v.button.emit('click');
  [...v.timers.values()].find(t => t.ms === 60000).fn();
  assert.equal(v.sessions[0].stopped, true);
  assert.equal(submitted, false);
});
