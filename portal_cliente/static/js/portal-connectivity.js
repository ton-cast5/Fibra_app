/**
 * Conectividad: no asumir que navigator.onLine = Internet real.
 * Hace un ping ligero a /health y muestra banner si falla.
 */
(function () {
  var banner = document.getElementById('offline-banner');
  if (!banner) return;

  var lastOk = true;

  function setOnline(ok) {
    lastOk = ok;
    banner.classList.toggle('show', !ok);
  }

  function probe() {
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = setTimeout(function () {
      if (ctrl) ctrl.abort();
    }, 4000);
    fetch('/health', {
      method: 'GET',
      cache: 'no-store',
      signal: ctrl ? ctrl.signal : undefined,
    })
      .then(function (r) {
        clearTimeout(timer);
        setOnline(!!r && r.ok);
      })
      .catch(function () {
        clearTimeout(timer);
        setOnline(false);
      });
  }

  probe();
  setInterval(probe, 20000);
  window.addEventListener('online', probe);
  window.addEventListener('offline', function () {
    // Señal del SO: aún verificamos; no bloqueamos UI solo por esto.
    probe();
  });

  window.TONYLEX_CONNECTIVITY = {
    lastOk: function () { return lastOk; },
    probe: probe,
  };
})();
