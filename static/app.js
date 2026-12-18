const $ = (id) => document.getElementById(id);

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}

function formatDate(value) {
  if (!value) return "Kein Kandidat";
  return new Intl.DateTimeFormat("de-DE", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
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
    $("status-dot").classList.toggle("ok", data.database.ok);
    $("server-status").textContent = data.database.ok ? "Online" : "Nicht erreichbar";
    $("server-version").textContent = data.database.version ? `PostgreSQL ${data.database.version}` : "Datenbankverbindung prüfen";
    $("db-size").textContent = formatBytes(data.database.size);
    $("backup-size").textContent = formatBytes(data.backups.size);
    $("backup-count").textContent = `${data.backups.count} Sicherungen`;
    $("daily-count").textContent = data.backups.counts.daily;
    $("monthly-count").textContent = data.backups.counts.monthly;
    $("manual-count").textContent = data.backups.counts.manual;
    $("next-daily").textContent = formatDate(data.schedule.next_daily);
    $("next-monthly").textContent = formatDate(data.schedule.next_monthly);
    $("next-delete").textContent = formatDate(data.schedule.next_delete);
    $("backup-time").value = data.settings.backup_time;
    $("daily-retention").value = data.settings.daily_retention;
    $("monthly-retention").value = data.settings.monthly_retention;
    renderBackups(data.backups.items);
  } catch (error) {
    toast(error.message);
  }
}

function renderBackups(items) {
  const tbody = $("backup-list");
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="5">Noch keine Backups vorhanden</td></tr>';
    return;
  }
  tbody.innerHTML = items.map((item) => `
    <tr>
      <td><span class="tag ${item.type}">${item.type}</span></td>
      <td>${escapeHtml(item.name)}</td>
      <td>${formatDate(item.created)}</td>
      <td>${formatBytes(item.size)}</td>
      <td>
        <div class="actions">
          <button type="button" onclick="downloadBackup('${encodeURIComponent(item.name)}')">Download</button>
          <button type="button" onclick="restoreBackup('${encodeURIComponent(item.name)}')">Restore</button>
          <button type="button" class="danger" onclick="deleteBackup('${encodeURIComponent(item.name)}')">Löschen</button>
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

async function downloadBackup(encodedName) {
  window.location.href = `/api/backups/${encodedName}`;
}

async function restoreBackup(encodedName) {
  const name = decodeURIComponent(encodedName);
  if (!confirm(`Datenbank mit „${name}“ wiederherstellen?\n\nDie Datenbank wird dabei überschrieben.`)) return;
  try {
    await api(`/api/backups/${encodedName}/restore`, { method: "POST" });
    toast("Wiederherstellung abgeschlossen");
  } catch (error) {
    toast(error.message);
  }
}

async function deleteBackup(encodedName) {
  const name = decodeURIComponent(encodedName);
  if (!confirm(`„${name}“ löschen?`)) return;
  try {
    await api(`/api/backups/${encodedName}`, { method: "DELETE" });
    toast("Backup gelöscht");
    await loadStatus();
  } catch (error) {
    toast(error.message);
  }
}

$("backup-now").addEventListener("click", async (event) => {
  event.currentTarget.disabled = true;
  try {
    const data = await api("/api/backups", { method: "POST" });
    toast(`Backup erstellt: ${data.name}`);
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
