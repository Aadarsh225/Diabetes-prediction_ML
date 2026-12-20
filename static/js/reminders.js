// Medicine reminder alerts: while any GlucoSense tab is open, check every minute for doses that are due.
// shortcut: works only while a tab is open; true background push needs a service worker and a push server.
(function () {
  if (!('Notification' in window)) return;
  const seen = new Set(JSON.parse(localStorage.getItem('gs-notified') || '[]'));

  async function check() {
    if (Notification.permission !== 'granted') return;
    try {
      const res = await fetch('/api/reminders/due', { headers: { Accept: 'application/json' } });
      if (!res.ok) return;
      const { due } = await res.json();
      for (const r of due) {
        if (seen.has(r.key)) continue;
        const n = new Notification(`Time for ${r.medicine}`, { body: `${r.dose}, due at ${r.time}`, tag: `gs-${r.id}` });
        n.onclick = () => { window.focus(); location.href = '/show_reminder'; };
        seen.add(r.key);  // id + date, so a daily reminder alerts again tomorrow
      }
      localStorage.setItem('gs-notified', JSON.stringify([...seen].slice(-200)));
    } catch (e) { /* offline: try again next minute */ }
  }

  // The reminders page has a button that asks for permission (browsers require a click).
  const btn = document.getElementById('enable-alerts');
  if (btn) {
    const sync = () => {
      btn.hidden = Notification.permission !== 'default';
      const note = document.getElementById('alerts-status');
      if (note) note.textContent = Notification.permission === 'granted' ? 'Alerts are on for this browser.'
        : Notification.permission === 'denied' ? 'Alerts are blocked. Allow notifications for this site in your browser settings.' : '';
    };
    btn.addEventListener('click', () => Notification.requestPermission().then(() => { sync(); check(); }));
    sync();
  }
  check();
  setInterval(check, 60 * 1000);
})();
