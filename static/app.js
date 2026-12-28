const $ = (id) => document.getElementById(id);
let restorePollTimer = null;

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
    timeZone: "Europe/Berlin",
  }).format(new Date(value)) + " (Berlin)";
}

function toast(message) {
  const element = $("toast");
  element.textContent = message;
  element.classList.add("show");
  clearTimeout(toast.timeout);
  toast.timeout = setTimeout(() => element.classList.remove("show"), 3500);
}

function showRestoreStatus(status) {
  const element = $("restore-status");
  const finished = status && ["complete", "error"].includes(status.state);
  const statusKey = finished ? JSON.stringify(status) : null;
  if (!status || !status.message || (finished && localStorage.getItem("dismissed_restore_status") === statusKey)) {
    element.hidden = true;
    return;
  }
  element.hidden = false;
  element.replaceChildren(document.createTextNode(status.message));
  element.className = `restore-status ${status.state || ""}`;
  if (finished) {
    const close = document.createElement("button");
    close.type = "button";
    close.className = "restore-status-close";
    close.setAttribute("aria-label", "Restore-Meldung schließen");
    close.textContent = "×";
    close.addEventListener("click", () => {
      localStorage.setItem("dismissed_restore_status", statusKey);
      element.hidden = true;
    });
    element.appendChild(close);
  }
}

function saveClientRestoreStatus(state, message) {
  const status = { state, message, updated: new Date().toISOString() };
  localStorage.setItem("restore_status", JSON.stringify(status));
  showRestoreStatus(status);
  return status;
}

function stopRestoreStatusPolling() {
  if (restorePollTimer !== null) {
    clearInterval(restorePollTimer);
    restorePollTimer = null;
  }
}

async function refreshRestoreStatus() {
  try {
    const status = await api("/api/restore-status");
    if (!status) {
      stopRestoreStatusPolling();
      return;
    }
    const clientStatus = JSON.parse(localStorage.getItem("restore_status"));
    const clientUpdated = Date.parse(clientStatus?.updated || "") || 0;
    const serverUpdated = Date.parse(status.updated || "") || 0;
    if (clientStatus && clientUpdated > serverUpdated) return;
    showRestoreStatus(status);
    if (["complete", "error"].includes(status.state)) {
      stopRestoreStatusPolling();
      localStorage.removeItem("restore_status");
    }
  } catch (error) {
    stopRestoreStatusPolling();
    showRestoreStatus({ state: "error", message: `Fehler: ${error.message}` });
  }
}

function startRestoreStatusPolling() {
  stopRestoreStatusPolling();
  refreshRestoreStatus();
  restorePollTimer = setInterval(refreshRestoreStatus, 1000);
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
    $("next-retries").textContent = data.schedule.retries.length
      ? data.schedule.retries.map((retry) => `${retry.database}: ${formatDate(retry.next_attempt)}`).join("; ")
      : "Keine";
    $("sql-dump").checked = data.settings.sql_dump;
    $("backup-time").value = data.settings.backup_time;
    $("daily-retention").value = data.settings.daily_retention;
    $("monthly-retention").value = data.settings.monthly_retention;
    renderDatabases(data.databases.items);
    renderBackups(data.backups.items);
    let clientStatus = null;
    try {
      clientStatus = JSON.parse(localStorage.getItem("restore_status"));
    } catch (_) {
      localStorage.removeItem("restore_status");
    }
    const clientUpdated = Date.parse(clientStatus?.updated || "") || 0;
    const serverUpdated = Date.parse(data.restore_status.updated || "") || 0;
    const clientHasUnreportedState = clientStatus && clientUpdated > serverUpdated;
    showRestoreStatus(clientHasUnreportedState ? clientStatus : data.restore_status);
  } catch (error) {
    $("status-dot").classList.remove("ok");
    $("server-status").textContent = "Nicht erreichbar";
    toast(error.message);
  }
}

function renderDatabases(databases) {
  const tbody = $("database-list");
  if (!databases.length) {
    tbody.innerHTML = '<tr><td colspan="3">Keine Resolve-Datenbanken gefunden</td></tr>';
    return;
  }
  tbody.innerHTML = databases.map((database) => `
    <tr>
      <td>${escapeHtml(database.name)}</td>
      <td>${formatBytes(database.size)}</td>
      <td><div class="actions"><button type="button" class="danger" data-action="delete-database" data-name="${encodeURIComponent(database.name)}">Datenbank löschen</button></div></td>
    </tr>
  `).join("");
}

function renderBackups(items) {
  const tbody = $("backup-list");
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="7">Noch keine Backups vorhanden</td></tr>';
    return;
  }
  const typeNames = { daily: "Täglich", monthly: "Monatlich", manual: "Manuell" };
  tbody.innerHTML = items.map((item) => `
    <tr>
      <td><span class="tag ${item.type}">${typeNames[item.type] || item.type}</span></td>
      <td>${escapeHtml(item.database)}</td>
      <td>${escapeHtml(item.name)}</td>
      <td>${item.checksum_available ? "Gespeichert" : "Nicht geprüft"}</td>
      <td>${formatDate(item.created)}</td>
      <td>${formatBytes(item.size)}</td>
      <td>
        <div class="actions">
          <button type="button" data-action="download" data-name="${encodeURIComponent(item.name)}">Resolve</button>
          <button type="button" data-action="restore" data-name="${encodeURIComponent(item.name)}">Restore</button>
          ${item.type === "manual" ? `<button type="button" class="danger" data-action="delete-backup" data-name="${encodeURIComponent(item.name)}">Löschen</button>` : ""}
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
  if (button.dataset.action === "delete-backup") {
    if (!window.confirm(`Manuelle Sicherung „${name}“ und die zugehörigen SQL-/Prüfsummendateien löschen?`)) return;
    try {
      await api(`/api/backups/${encodeURIComponent(name)}/delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm: true }),
      });
      toast("Manuelle Sicherung gelöscht");
      await loadStatus();
    } catch (error) {
      toast(error.message);
    }
    return;
  }
  const databaseName = window.prompt("Name der neuen Bibliothek:");
  if (databaseName === null) return;
  if (!databaseName.trim()) {
    toast("Bitte einen Bibliotheksnamen eingeben.");
    return;
  }
  if (!window.confirm(`Neue Bibliothek „${databaseName}“ mit diesem Backup erstellen?`)) return;
  saveClientRestoreStatus("restoring", "Wiederherstellung läuft");
  startRestoreStatusPolling();
  try {
    const data = await api(`/api/backups/${encodeURIComponent(name)}/restore`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ database_name: databaseName }),
    });
    stopRestoreStatusPolling();
    localStorage.removeItem("restore_status");
    showRestoreStatus(data.restore_status);
    toast(`Neue Bibliothek „${data.database}“ erstellt`);
    await loadStatus();
  } catch (error) {
    stopRestoreStatusPolling();
    saveClientRestoreStatus("error", `Fehler: ${error.message}`);
    toast(error.message);
  }
});

$("database-list").addEventListener("click", async (event) => {
  const button = event.target.closest('button[data-action="delete-database"]');
  if (!button) return;
  const databaseName = decodeURIComponent(button.dataset.name);
  const confirmation = window.prompt(
    `Achtung: Beim Löschen der Bibliothek „${databaseName}“ werden alle darin enthaltenen Projekte gelöscht. ` +
    `Gib zur Bestätigung exakt den Bibliotheksnamen ein: ${databaseName}`,
  );
  if (confirmation === null) return;
  try {
    await api(`/api/databases/${encodeURIComponent(databaseName)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirmation }),
    });
    toast(`Bibliothek „${databaseName}“ gelöscht`);
    await loadStatus();
  } catch (error) {
    toast(error.message);
  }
});

$("backup-now").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const data = await api("/api/backups", { method: "POST" });
    toast(`${data.count} Datenbanken gesichert`);
    await loadStatus();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

$("backup-upload").addEventListener("click", () => $("backup-upload-file").click());

$("backup-upload-file").addEventListener("change", async (event) => {
  const fileInput = event.currentTarget;
  const file = fileInput.files[0];
  if (!file) return;
  if (!file.name.endsWith(".resolve.backup")) {
    toast("Bitte eine .resolve.backup-Datei auswählen.");
    fileInput.value = "";
    return;
  }
  const databaseName = window.prompt("Name der neuen Netzwerkbibliothek:");
  if (databaseName === null) {
    fileInput.value = "";
    return;
  }
  saveClientRestoreStatus("uploading", "Upload läuft");
  try {
    const started = await api("/api/restore-status", { method: "POST" });
    if (!started) return;
    startRestoreStatusPolling();
    const formData = new FormData();
    formData.append("database_name", databaseName);
    formData.append("backup_file", file);
    const result = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/restore-upload");
      xhr.onload = () => {
        let response = {};
        try { response = JSON.parse(xhr.responseText); } catch (_) {}
        if (xhr.status >= 200 && xhr.status < 300) resolve(response);
        else reject(new Error(response.error || "Upload fehlgeschlagen"));
      };
      xhr.onerror = () => reject(new Error("Upload fehlgeschlagen; Netzwerkverbindung prüfen."));
      xhr.send(formData);
    });
    stopRestoreStatusPolling();
    localStorage.removeItem("restore_status");
    showRestoreStatus(result.restore_status);
    toast(`Neue Bibliothek „${result.database}“ erstellt`);
    await loadStatus();
  } catch (error) {
    stopRestoreStatusPolling();
    saveClientRestoreStatus("error", `Fehler: ${error.message}`);
    toast(error.message);
  } finally {
    fileInput.value = "";
  }
});

$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sql_dump: $("sql-dump").checked,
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
