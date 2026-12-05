/** 录音。浏览器只负责采音上传，识别在服务端做——
   这样录音可以在本机就结束（whisper 本地跑），也符合「语音不出院」。 */
export const Rec = (function () {
  /* 手机浏览器只在安全上下文里给麦克风：http://192.168.x.x 打开时
     navigator.mediaDevices 直接是 undefined。这时说「不支持录音」是错怪浏览器，
     要说清楚是协议的问题，否则现场会以为麦克风坏了。 */
  const insecure = !window.isSecureContext && location.protocol !== 'file:';
  const why = insecure
    ? '这个页面是 http 打开的，浏览器不给麦克风。换成 https 地址打开就能按住说话。'
    : '这个浏览器不支持录音';
  const supported = !insecure && !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  let rec = null, chunks = [], stream = null;

  function pickMime() {
    const cands = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg'];
    return cands.find(t => MediaRecorder.isTypeSupported(t)) || '';
  }

  async function start() {
    if (!supported) throw new Error(why);
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    });
    chunks = [];
    rec = new MediaRecorder(stream, pickMime() ? { mimeType: pickMime() } : undefined);
    rec.ondataavailable = e => { if (e.data && e.data.size) chunks.push(e.data); };
    rec.start();
  }

  function stop() {
    return new Promise(resolve => {
      if (!rec) return resolve(null);
      rec.onstop = () => {
        const blob = new Blob(chunks, { type: rec.mimeType || 'audio/webm' });
        if (stream) stream.getTracks().forEach(t => t.stop());
        rec = null; stream = null;
        resolve(blob.size > 1200 ? blob : null);   // 太短就是误触
      };
      rec.stop();
    });
  }

  async function upload(blob) {
    const r = await fetch('/api/asr', {
      method: 'POST',
      headers: JB.headers({ 'Content-Type': blob.type || 'audio/webm' }),
      body: blob
    });
    return r.json();
  }

  /* 按住说话：按下开始录，松开转写，回掉文字。 */
  function hold(el, { onStart, onText, onError, onBusy }) {
    let holding = false, busy = false;
    const begin = async e => {
      if (busy) return;
      e.preventDefault();
      holding = true;
      try { await start(); onStart && onStart(); }
      catch (err) { holding = false; onError && onError('麦克风打不开：' + err.message); }
    };
    const end = async e => {
      if (!holding) return;
      holding = false;
      busy = true; onBusy && onBusy(true);
      try {
        const blob = await stop();
        if (!blob) { onError && onError('没听清，再说一次？'); return; }
        const res = await upload(blob);
        if (res.ok) onText && onText(res.text, res.provider);
        else onError && onError(res.error || '转写失败');
      } catch (err) {
        onError && onError(err.message);
      } finally { busy = false; onBusy && onBusy(false); }
    };
    el.addEventListener('mousedown', begin);
    el.addEventListener('touchstart', begin, { passive: false });
    el.addEventListener('mouseup', end);
    el.addEventListener('touchend', end);
    el.addEventListener('mouseleave', end);
  }

  return { supported, why, start, stop, upload, hold };
})();
