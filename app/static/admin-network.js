(() => {
  const cfg = window.PECAN_WIFI;
  const statusBox = document.getElementById("wifi-status");
  if (!cfg || !statusBox) return;

  const list = document.getElementById("wifi-list");
  const scanNote = document.getElementById("wifi-scan-note");
  const passwordLabel = document.getElementById("wifi-password-label");
  const passwordInput = document.getElementById("wifi-password");
  const rescanBtn = document.getElementById("wifi-rescan");
  const connectBtn = document.getElementById("wifi-connect");
  const apEnabled = document.getElementById("ap-enabled");
  const apSsid = document.getElementById("ap-ssid");
  const apPassword = document.getElementById("ap-password");
  const apSave = document.getElementById("ap-save");
  const apMsg = document.getElementById("ap-msg");
  const apLive = document.getElementById("ap-live");
  const hostname = document.getElementById("net-hostname");

  let networks = [];
  let pollTimer = null;
  let scanning = false;
  let savingAp = false;
  let apEdited = false;
  let fillingAp = false;

  function quote(value) {
    return '"' + (value || "the network") + '"';
  }

  function selectedSsid() {
    const picked = list && list.querySelector('input[name="wifi-ssid"]:checked');
    return picked ? picked.value : "";
  }

  function selectedNetwork() {
    const ssid = selectedSsid();
    return networks.find((network) => network.ssid === ssid) || null;
  }

  function syncPasswordField() {
    const network = selectedNetwork();
    const open = Boolean(network && network.open);
    if (passwordLabel) passwordLabel.hidden = open;
  }

  function markSelected() {
    if (!list) return;
    list.querySelectorAll("label").forEach((label) => {
      const radio = label.querySelector("input");
      label.classList.toggle("is-selected", Boolean(radio && radio.checked));
    });
    syncPasswordField();
  }

  function renderNetworks(rows) {
    networks = Array.isArray(rows) ? rows : [];
    if (!list) return;
    const previous = selectedSsid();
    const inUse = networks.find((network) => network.in_use);
    const wanted = previous || (inUse && inUse.ssid) || "";
    list.replaceChildren();
    if (!networks.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "No networks found.";
      list.append(empty);
      syncPasswordField();
      return;
    }
    let checked = false;
    networks.forEach((network) => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "wifi-ssid";
      input.value = network.ssid;
      if (!checked && network.ssid === wanted) {
        input.checked = true;
        checked = true;
      }
      const name = document.createElement("span");
      name.className = "wifi-ssid";
      name.textContent = network.ssid;
      const meta = document.createElement("span");
      meta.className = "wifi-meta";
      const security = network.open ? "Open" : (network.security || "Secured");
      meta.textContent = security + " · " + (network.signal || 0) + "%" + (network.in_use ? " · joined" : "");
      input.addEventListener("change", markSelected);
      label.append(input, name, meta);
      list.append(label);
    });
    if (!checked) {
      const first = list.querySelector("input");
      if (first) first.checked = true;
    }
    markSelected();
  }

  function renderState(data) {
    const state = data.state || "disconnected";
    const classes = {
      disconnected: "is-off",
      connecting: "is-busy",
      failed: "is-bad",
      connected: "is-on",
    };
    statusBox.className = "net-status " + (classes[state] || "is-off");
    const title = document.createElement("div");
    title.className = "net-status-title";
    if (!data.ok && data.error && state !== "connecting") {
      statusBox.className = "net-status is-bad";
      title.textContent = data.error;
      statusBox.replaceChildren(title);
    } else if (state === "connecting") {
      title.textContent = "Trying to connect to " + quote(data.ssid) + "…";
      statusBox.replaceChildren(title);
    } else if (state === "failed") {
      title.textContent = data.ssid
        ? "Could not connect to " + quote(data.ssid) + "."
        : (data.error || "Could not connect.");
      statusBox.replaceChildren(title);
      if (data.error && data.ssid) {
        const error = document.createElement("p");
        error.textContent = data.error;
        statusBox.append(error);
      }
      if (data.still_connected) {
        const still = document.createElement("p");
        still.textContent = "Still connected to " + quote(data.still_connected) + (data.ip ? " (" + data.ip + ")." : ".");
        statusBox.append(still);
      }
    } else if (state === "connected") {
      title.textContent = "Connected to " + quote(data.ssid) + ".";
      statusBox.replaceChildren(title);
      if (data.ip) {
        const address = document.createElement("p");
        address.textContent = "Address " + data.ip;
        statusBox.append(address);
      }
    } else {
      title.textContent = "Not connected to a Wi-Fi network.";
      statusBox.replaceChildren(title);
    }
    const busy = state === "connecting" || savingAp;
    if (connectBtn) connectBtn.disabled = busy || scanning;
    if (rescanBtn) rescanBtn.disabled = busy;
    if (apSave) apSave.disabled = busy;
    if (state === "connecting") ensurePoll();
    else stopPoll();
  }

  function renderAp(ap) {
    if (!ap) return;
    if (!apEdited) {
      fillingAp = true;
      if (apSsid) apSsid.value = ap.ssid || ap.default_ssid || "";
      if (apPassword) apPassword.value = ap.password || ap.default_password || "";
      if (apEnabled) apEnabled.checked = Boolean(ap.enabled);
      fillingAp = false;
    }
    if (!apLive) return;
    if (ap.active) {
      apLive.textContent = "The access point is on. Phones join it and open http://" + (ap.address || "10.42.0.1") + ":8080.";
    } else if (ap.enabled) {
      apLive.textContent = "The access point is saved, but it is not on right now.";
    } else {
      apLive.textContent = "The access point is off.";
    }
  }

  async function readJson(res) {
    try {
      return await res.json();
    } catch (err) {
      return {};
    }
  }

  async function refreshStatus() {
    try {
      const res = await fetch(cfg.statusUrl);
      const data = await readJson(res);
      if (hostname && data.hostname) hostname.textContent = data.hostname;
      renderState(data);
      renderAp(data.ap);
    } catch (err) {
      renderState({
        ok: false,
        state: "disconnected",
        error: "The page could not read Wi-Fi status.",
      });
      stopPoll();
    }
  }

  function ensurePoll() {
    if (pollTimer) return;
    pollTimer = setInterval(refreshStatus, 1500);
  }

  function stopPoll() {
    if (!pollTimer) return;
    clearInterval(pollTimer);
    pollTimer = null;
  }

  async function scan() {
    scanning = true;
    if (rescanBtn) rescanBtn.disabled = true;
    if (scanNote) scanNote.textContent = "Looking for networks…";
    try {
      const res = await fetch(cfg.scanUrl, {method: "POST"});
      const data = await readJson(res);
      renderNetworks(data.networks || []);
      if (scanNote) scanNote.textContent = data.ok === false ? (data.error || "Could not list networks.") : "";
    } catch (err) {
      if (scanNote) scanNote.textContent = "Could not list networks.";
    } finally {
      scanning = false;
      if (rescanBtn) rescanBtn.disabled = savingAp || (connectBtn && connectBtn.disabled && statusBox.classList.contains("is-busy"));
      if (connectBtn && !statusBox.classList.contains("is-busy") && !savingAp) connectBtn.disabled = false;
    }
  }

  async function connect() {
    const ssid = selectedSsid();
    if (!ssid) {
      renderState({ok: true, state: "failed", ssid: "", error: "Choose a network first."});
      return;
    }
    const network = selectedNetwork();
    const open = Boolean(network && network.open);
    const password = open || !passwordInput ? "" : passwordInput.value;
    if (!open && !password) {
      renderState({ok: true, state: "failed", ssid: ssid, error: "Enter the password for this network."});
      return;
    }
    if (connectBtn) connectBtn.disabled = true;
    renderState({ok: true, state: "connecting", ssid: ssid});
    try {
      const res = await fetch(cfg.connectUrl, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ssid: ssid, password: password}),
      });
      const data = await readJson(res);
      if (!res.ok || data.ok === false) {
        renderState({
          ok: true,
          state: "failed",
          ssid: ssid,
          error: data.error || "Could not connect.",
        });
        return;
      }
      ensurePoll();
      refreshStatus();
    } catch (err) {
      renderState({
        ok: true,
        state: "failed",
        ssid: ssid,
        error: "The page could not reach the kit. Refresh and try again.",
      });
    }
  }

  async function saveAp() {
    savingAp = true;
    if (apSave) apSave.disabled = true;
    if (apMsg) apMsg.textContent = "Saving access point…";
    try {
      const res = await fetch(cfg.apUrl, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          enabled: Boolean(apEnabled && apEnabled.checked),
          ssid: apSsid ? apSsid.value : "",
          password: apPassword ? apPassword.value : "",
        }),
      });
      const data = await readJson(res);
      if (!res.ok || data.ok === false) {
        if (apMsg) apMsg.textContent = data.error || "Could not save the access point.";
        return;
      }
      apEdited = false;
      if (apMsg) {
        apMsg.textContent = (apEnabled && apEnabled.checked)
          ? "Access point saved and turned on."
          : "Access point saved and turned off.";
      }
      await refreshStatus();
    } catch (err) {
      if (apMsg) apMsg.textContent = "The page could not reach the kit. Refresh and try again.";
    } finally {
      savingAp = false;
      if (apSave && !statusBox.classList.contains("is-busy")) apSave.disabled = false;
    }
  }

  function markApEdited() {
    if (!fillingAp) apEdited = true;
  }

  [apEnabled, apSsid, apPassword].forEach((el) => {
    if (!el) return;
    el.addEventListener("input", markApEdited);
    el.addEventListener("change", markApEdited);
  });
  if (rescanBtn) rescanBtn.addEventListener("click", scan);
  if (connectBtn) connectBtn.addEventListener("click", connect);
  if (apSave) apSave.addEventListener("click", saveAp);

  refreshStatus();
  scan();
})();
