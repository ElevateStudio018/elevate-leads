// Uppdaterar översikten medan insamlingen pågår.
(function () {
  if (!window.ELEVATE_POLL) return;
  const fmt = (n) => (n === undefined || n === null ? "–" : Number(n).toLocaleString("sv-SE"));
  let wasRunning = null;
  async function poll() {
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      const s = await res.json();
      document.getElementById("phase").textContent = s.phase;
      document.getElementById("rundot").classList.toggle("live", s.running);
      document.getElementById("qualified").textContent = fmt(s.qualified);
      document.getElementById("total").textContent = fmt(s.total);
      document.getElementById("remaining").textContent = fmt(s.remaining_web);
      document.getElementById("progresspct").textContent = s.progress_pct;
      document.getElementById("progressbar").style.width = s.progress_pct + "%";
      const log = document.getElementById("log");
      const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
      log.textContent = s.log.length ? s.log.join("\n") : "Loggen visas här när insamlingen körs.";
      if (atBottom) log.scrollTop = log.scrollHeight;
      if (wasRunning === true && !s.running) location.reload();
      wasRunning = s.running;
    } catch (e) { /* servern startar om – försök igen */ }
  }
  poll();
  setInterval(poll, 3000);
})();
