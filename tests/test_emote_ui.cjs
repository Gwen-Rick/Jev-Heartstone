// Runs the shipped page script with DOM/network boundaries replaced.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../web/index.html'), 'utf8');
class Element {
  constructor() { this.listeners = {}; this.style = {}; this.dataset = {}; this.children = []; this.options = []; this.value = ''; this.checked = false; this.classList = {add(){},remove(){},toggle(){}}; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  appendChild(e) { this.children.push(e); }
  setAttribute() {}
  getAttribute() { return null; }
  querySelectorAll() { return []; }
}
const elements = Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(m => [m[1], new Element()]));
const timers = new Map();
let nextTimer = 0;
const sandbox = {
  document: {getElementById:id=>elements[id],querySelectorAll:()=>[],addEventListener(){},createElement:()=>new Element(),body:new Element()},
  window: {addEventListener(){}}, location:{}, navigator:{}, console,
  setInterval(){},
  setTimeout(fn, delay){const id = ++nextTimer; timers.set(id, {fn, delay}); return id;},
  clearTimeout(id){timers.delete(id);},
  fetch:()=>new Promise(()=>{}), confirm:()=>true,
};
vm.createContext(sandbox);
vm.runInContext([...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)].map(m=>m[1]).join('\n'), sandbox);
const settings = {opening_enabled:true,opening_kind:'threaten',reply_enabled:false,reply_kind:'thanks'};
const status = {config:{},emotes:settings,running:false,phase:'idle'};
sandbox.render(status);
assert.equal(elements.chkOpeningEmote.checked,true);
assert.equal(elements.selOpeningEmote.value,'threaten');
elements.selReplyEmote.value='wow';
elements.selReplyEmote.listeners.change[0]();
sandbox.render(status);
assert.equal(elements.selReplyEmote.value,'wow'); // polling must preserve unsaved edits
sandbox.render({...status,running:true,phase:'playing'});
assert.equal(elements.btnSaveEmotes.disabled,true);
assert.equal(elements.selOpeningEmote.disabled,true);
let submitted;
sandbox.post=(route,body)=>{submitted={route,body};return Promise.resolve({ok:true,message:'saved'});};
sandbox.toast=()=>{}; sandbox.refreshStatus=()=>{};
elements.chkReplyEmote.checked=true;
elements.btnSaveEmotes.listeners.click[0]();
assert.equal(submitted.route,'/api/emotes');
assert.deepEqual(JSON.parse(JSON.stringify(submitted.body)),{
  opening_enabled:true,opening_kind:'threaten',reply_enabled:true,reply_kind:'wow'});
Promise.resolve().then(async ()=>{
  assert.equal(sandbox.dirtyEmotes,false);
  console.log('PASS: emote UI renders, preserves edits, locks during automation and posts selected settings');

  assert.doesNotMatch(html, /\b(?:box_fallback|box_dom|concede_detect|strategy_options)\b|盒子/);
  assert.match(html, /class="speech-bubble"/);
  sandbox.render(status);
  assert.equal(elements.speechBubble.hidden, true);
  assert.equal(elements.petIdle.hidden, false);
  sandbox.recordDecision({t:'10:25:00', msg:'DeepSeek #234 结束回合'});
  assert.equal(elements.speechBubble.hidden, true);
  sandbox.render({...status, running:true, phase:'playing'});
  sandbox.recordDecision({t:'10:25:07', msg:'[SYS] DeepSeek #124 打出 4 号位法术，目标是敌方 2 号随从'});
  assert.equal(elements.speechBubble.hidden, false);
  assert.equal(elements.petIdle.hidden, true);
  assert.equal(elements.petSpeaking.hidden, false);
  assert.equal(elements.decisionText.textContent,'打出 4 号位法术，目标是敌方 2 号随从');
  assert.equal(elements.decisionTime.textContent,'10:25:07');
  const firstReply = sandbox.decisionTimer;
  sandbox.recordDecision({t:'10:25:10', msg:'DeepSeek 请求超时，暂用通用策略。'});
  sandbox.recordDecision({t:'10:25:11', msg:'单一候选：结束回合'});
  assert.equal(elements.decisionTime.textContent,'10:25:07');
  sandbox.recordDecision({t:'10:25:12', msg:'DeepSeek #15 我方1号随从攻击敌方英雄'});
  assert.equal(timers.has(firstReply), false);
  const nextReply = timers.get(sandbox.decisionTimer);
  assert.equal(nextReply.delay, 6000);
  nextReply.fn();
  assert.equal(elements.speechBubble.hidden, true);
  assert.equal(elements.petIdle.hidden, false);
  sandbox.recordDecision({t:'10:25:13', msg:'DeepSeek #234 结束回合'});
  sandbox.render(status);
  assert.equal(elements.speechBubble.hidden, true);
  assert.equal(elements.petSpeaking.hidden, true);
  sandbox.render({...status, strategy:{key:'deepseek', credential_configured:false}});
  assert.equal(elements.deepseekCredentialHint.hidden, false);
  sandbox.render({...status, strategy:{key:'deepseek', credential_configured:true}});
  assert.equal(elements.deepseekCredentialHint.hidden, true);
  const calls = [];
  sandbox.post = (route, body) => {
    calls.push([route, JSON.stringify(body)]);
    return Promise.resolve({ok:true});
  };
  sandbox.render({...status, games:4, wins:3, win_rate:75});
  assert.equal(elements.stRate.textContent, '75%');
  assert.equal(elements.btnStart.disabled, false);
  elements.btnStart.listeners.click[0]();
  assert.equal(elements.btnStart.disabled, true);
  sandbox.render(status);
  assert.equal(elements.btnStart.disabled, true); // status polling must preserve the pending request
  await Promise.resolve();
  sandbox.render({...status, prepared:true});
  elements.btnStart.listeners.click[0]();
  await Promise.resolve();
  sandbox.render({...status, running:true, phase:'playing'});
  assert.equal(elements.btnStart.disabled, true);
  assert.equal(elements.btnAfterGame.disabled, false);
  elements.btnAfterGame.listeners.click[0]();
  elements.btnStopNow.listeners.click[0]();
  assert.deepEqual(calls, [
    ['/api/prepare', '{}'],
    ['/api/start', '{}'],
    ['/api/stop', '{"mode":"after_game"}'],
    ['/api/stop', '{"mode":"now"}'],
  ]);
  console.log('PASS: DeepSeek dashboard renders results and preserves the prepare, start and stop flow');
}).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
