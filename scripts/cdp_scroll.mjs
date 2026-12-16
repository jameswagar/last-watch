// Scroll a page over CDP. A real wheel event first; if Chrome does not acknowledge it in time (window covered,
// renderer busy), stop using the wheel for this run and scroll by script instead, so one hung event cannot fail a read.
export function makeScroller(send, ev, { wheelTimeoutMs = 5000, onFallback = () => {}, target = null } = {}) {
  let wheel = true;
  return async (box, deltaY) => {
    if (wheel) {
      const sent = send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: box.x, y: box.y, deltaX: 0, deltaY });
      sent.catch(() => {}); // a late rejection of the abandoned call must not crash the process
      let timer;
      const acked = await Promise.race([sent.then(() => true, () => false),
        new Promise(r => { timer = setTimeout(() => r(false), wheelTimeoutMs); })]);
      clearTimeout(timer);
      if (acked) return 'wheel';
      wheel = false;
      onFallback();
    }
    // `target` is an in-page expression for the element that scrolls (a dialog's list); otherwise <main> or the window.
    await ev(`(() => { const t = ${target ? `(${target})` : 'null'}; if (t) return t.scrollBy(0, ${Number(deltaY)});
      const m = document.querySelector('main');
      const own = m && m.scrollHeight > m.clientHeight + 10 && /auto|scroll/.test(getComputedStyle(m).overflowY);
      (own ? m : window).scrollBy(0, ${Number(deltaY)}); })()`);
    return 'script';
  };
}
