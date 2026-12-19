const $ = (id) => document.getElementById(id);

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}

function formatDate(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("de-DE", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "UTC",
  }).format(new Date(value)) + " UTC";
}

function toast(message) {
  const element = $("toast");
  element.textContent = message;
  element.classList.add("show");
  clearTimeout(toast.timeout);
  toast.timeout = setTimeout(() => element.classList.remove("show"), 3500);
}

async function api(url, options = {}) {
  const response = await fetch(url, options);
  let data = {};
  try { data = await response.json(); } catch (_) {}
  if (response.status === 401) {
    location.href = "/login";
    return null;
  }
  if (!response.ok) throw new Error(data.error || "Anfrage fehlgeschlagen");
  return data;
}

async function loadStatus() {
  try {
    const data = await api("/api/status");
    if (!data) return;
    $("status-dot").classList.add("ok");
    $("server-status").textContent = "Online";
    $("server-version").textContent = "PostgreSQL 18 Project Server";
    $("db-size").textContent = formatBytes(data.databases.size);
    $("database-count").textContent = `${data.databases.count} Datenbanken`;
    $("backup-size").textContent = formatBytes(data.backups.size);
    $("backup-count").textContent = `${data.backups.count} Sicherungen`;
    $("daily-count").textContent = data.backups.counts.daily;
    $("monthly-count").textContent = data.backups.counts.monthly;
    $("manual-count").textContent = data.backups.counts.manual;
    $("next-daily").textContent = formatDate(data.schedule.next_daily);
    $("next-monthly").textContent = formatDate(data.schedule.next_monthly);
    $("backup-time").value = data.settings.backup_time;
    $("daily-retention").value = data.settings.daily_retention;
    $("monthly-retention").value = data.settings.monthly_retention;
    renderDatabases(data.databases.items);
    renderBackups(data.backups.items);
  } catch (error) {
    $("status-dot").classList.remove("ok");
    $("server-status").textContent = "Nicht erreichbar";
    toast(error.message);
  }
}

function renderDatabases(databases) {
  const tbody = $("database-list");
  if (!databases.length) {
    tbody.innerHTML = '<tr><td colspan="2">Keine Resolve-Datenbanken gefunden</td></tr>';
    return;
  }
  tbody.innerHTML = databases.map((database) => `
    <tr>
      <td>${escapeHtml(database.name)}</td>
      <td>${formatBytes(database.size)}</td>
    </tr>
  `).join("");
}

function renderBackups(items) {
  const tbody = $("backup-list");
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="6">Noch keine Backups vorhanden</td></tr>';
    return;
  }
  const typeNames = { daily: "Täglich", monthly: "Monatlich", manual: "Manuell" };
  tbody.innerHTML = items.map((item) => `
    <tr>
      <td><span class="tag ${item.type}">${typeNames[item.type] || item.type}</span></td>
      <td>${escapeHtml(item.database)}</td>
      <td>${escapeHtml(item.name)}</td>
      <td>${formatDate(item.created)}</td>
      <td>${formatBytes(item.size)}</td>
      <td>
        <div class="actions">
          <button type="button" data-action="download" data-name="${encodeURIComponent(item.name)}">Resolve</button>
          ${item.sql_name ? `<button type="button" data-action="download" data-name="${encodeURIComponent(item.sql_name)}">SQL</button>` : ""}
          <button type="button" data-action="restore" data-name="${encodeURIComponent(item.name)}">Restore</button>
        </div>
      </td>
    </tr>
  `).join("");
}

function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = value;
  return div.innerHTML;
}

$("backup-list").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const name = decodeURIComponent(button.dataset.name);
  if (button.dataset.action === "download") {
    location.href = `/api/backups/${encodeURIComponent(name)}`;
    return;
  }
  const databaseName = window.prompt("Name der neuen Bibliothek:");
  if (databaseName === null) return;
  if (!databaseName.trim()) {
    toast("Bitte einen Bibliotheksnamen eingeben.");
    return;
  }
  if (!window.confirm(`Neue Bibliothek „${databaseName}“ mit diesem Backup erstellen?`)) return;
  try {
    const data = await api(`/api/backups/${encodeURIComponent(name)}/restore`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ database_name: databaseName }),
    });
    toast(`Neue Bibliothek „${data.database}“ erstellt`);
    await loadStatus();
  } catch (error) {
    toast(error.message);
  }
});

$("backup-now").addEventListener("click", async (event) => {
  event.currentTarget.disabled = true;
  try {
    const data = await api("/api/backups", { method: "POST" });
    toast(`${data.count} Datenbanken gesichert`);
    await loadStatus();
  } catch (error) {
    toast(error.message);
  } finally {
    event.currentTarget.disabled = false;
  }
});

$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        backup_time: $("backup-time").value,
        daily_retention: Number($("daily-retention").value),
        monthly_retention: Number($("monthly-retention").value),
      }),
    });
    toast("Einstellungen gespeichert");
    await loadStatus();
  } catch (error) {
    toast(error.message);
  }
});

loadStatus();
