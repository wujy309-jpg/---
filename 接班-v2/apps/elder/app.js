/* 老人端。只做两件事：她说一句，给她一句；她要人，就叫人。
   这里没有导航、没有别的床位、没有档案——服务端也压根不会把这些发过来。
   页面每 5 秒对一次表：护士接了铃、或者家属改了探视时间，她这里能看到变化。 */
const { esc } = JB;
const $ = id => document.getElementById(id);
let busy = false, CAPS = { asr: null }, lastSay = '';
let voiceOn = localStorage.getItem('jb_voice') !== 'off';

let asrOn = false;
async function probe() {
  try { CAPS = await (await fetch('/api/health')).json(); } catch (e) { }
  asrOn = !!(CAPS.asr && CAPS.asr.ready) && window.Rec && Rec.supported;
  // 页脚只写真的成立的话：本地识别才敢说「录音不出这台机器」
  const lock = $('lock');
  if (lock) {
    const p = CAPS.asr && CAPS.asr.provider;
    lock.textContent = '字号 42px · 语速 0.8x'
      + (p === 'local' ? ' · 录音不出这台机器' : p === 'openai' ? ' · 录音只上传这一段' : '');
  }
}

function paintVoice() {
  const b = $('mute');
  if (!b) return;
  b.textContent = voiceOn ? '声音 开' : '声音 关';
  b.title = voiceOn ? '点一下静音' : '点一下打开声音';
  b.classList.toggle('off', !voiceOn);
}

function setVoice(on) {
  voiceOn = on;
  localStorage.setItem('jb_voice', on ? 'on' : 'off');
  if (!on) { try { speechSynthesis.cancel(); } catch (e) { } }
  paintVoice();
}

/* 呼叫铃的真实状态由服务端给：按了 / 有人接了 / 已处理 */
function paintCall(c) {
  const btn = $('call'), note = $('callnote');
  if (!c) { btn.textContent = '叫护士'; btn.classList.remove('done'); return; }
  if (c.open) {
    btn.classList.add('done');
    btn.textContent = c.by ? '护士收到，正在来' : '已呼叫，等护士';
    note.textContent = c.at ? `${c.at} 按的铃` : '';
  } else {
    btn.classList.remove('done');
    btn.textContent = '叫护士';
    note.textContent = c.by ? `上次 ${c.at} · ${c.by} 已处理` : '';
  }
}

async function paint(v, speakNew) {
  $('date').textContent = v.date || '';
  $('clock').textContent = v.clock;
  const say = v.say || '您想说什么，就按一下';
  $('say').textContent = say;
  $('say').classList.toggle('idle', !v.say);
  $('music').textContent = v.music ? '♪ 正在放《懂你》' : '';
  paintCall(v.call);
  if (speakNew && v.say && v.say !== lastSay) speak(v.say);
  lastSay = v.say || '';
}

async function refresh(speakNew) {
  try { paint((await JB.view()).view, speakNew); }
  catch (e) { if (e.status === 401) JB.renderAuthError(e); }
}

async function next() {
  if (busy) return;
  busy = true; $('talk').classList.add('wait');
  try {
    const v = (await JB.act({ action: 'elder.next' })).view;
    paint(v, true);
  } catch (e) { toast('没听清，您再说一遍？'); } finally {
    busy = false; $('talk').classList.remove('wait');
  }
}

async function callNurse() {
  if ($('call').classList.contains('done')) return;
  try {
    const v = (await JB.act({ action: 'elder.call' })).view;
    paint(v, false);
    toast('已经在叫了，护士马上来。');
  } catch (e) { toast('叫人失败了，我再试一次。'); }
}

let toastTimer = null;
function toast(msg) {
  $('toast').textContent = msg;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 4000);
}

function speak(text) {
  if (!voiceOn || !window.speechSynthesis) return;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = 'zh-CN'; u.rate = .8;
  speechSynthesis.speak(u);
}

/* 语音配好了就按住说话；没配就按脚本说下一句，演示不能卡住。 */
function bindTalk() {
  if (asrOn) {
    Rec.hold($('talk'), {
      onStart: () => { $('talk').classList.add('wait'); toast('在听……松手我说给您听'); },
      onBusy: b => $('talk').classList.toggle('wait', b),
      onText: async text => {
        $('talk').classList.remove('wait');
        try {
          const v = (await JB.act({ action: 'elder.say', text })).view;
          paint(v, true);
        } catch (e) { toast('我没听清，您再说一遍？'); }
      },
      onError: m => { $('talk').classList.remove('wait'); toast(m); }
    });
  } else {
    $('talk').addEventListener('click', next);
  }
}

$('call').addEventListener('click', callNurse);
$('mute').addEventListener('click', () => setVoice(!voiceOn));
(async () => {
  await probe(); bindTalk(); paintVoice();
  await refresh(false);
  // 对表：护士接了铃、家属改了时间、护士关了事项——她这里都能看到
  setInterval(() => refresh(true), 5000);
})();
