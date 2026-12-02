// Only scripts from this plugin's asset directory are allowed by Magpie's CSP.
// The host publishes process metadata there; commands use the options bridge.
(async () => {
  const element = (id) => document.getElementById(id);
  const status = element("status");
  const actions = ["open"];
  const extraButtons = ["saveApiUrl", "agentAuth"];
  const injectionActions = {
    injectionEnable: "injection-enable",
    injectionDisable: "injection-disable",
    injectionUpdate: "injection-update",
  };
  let options;
  let port;
  let pending = null;
  let loading = false;
  let apiUrlDirty = false;
  let fastPollTimer = null;
  const scheduleFastPoll = () => {
    if (fastPollTimer) return;
    fastPollTimer = setTimeout(() => {
      fastPollTimer = null;
      refresh();
    }, 350);
  };
  const clearFastPoll = () => {
    if (!fastPollTimer) return;
    clearTimeout(fastPollTimer);
    fastPollTimer = null;
  };
  const setText = (id, text) => {
    const target = element(id);
    if (target) target.textContent = text;
  };
  const setDisabled = (id, value) => {
    const target = element(id);
    if (target) target.disabled = value;
  };
  function renderVersions(versions) {
    setText("injectionInstalledVersion", versions?.installed || "未检测到");
    setText("injectionTargetVersion", versions?.target || "未找到安装包");
    for (const [id, buildId] of [
      ["injectionInstalledBuildId", versions?.installedBuildId],
      ["injectionTargetBuildId", versions?.targetBuildId],
    ]) {
      const code = element(id);
      if (code) {
        code.textContent = buildId?.slice(0, 12) || "未读取到";
        code.title = buildId || "";
      }
    }
    setText(
      "injectionVersionStatus",
      versions?.matches === true
        ? "版本与校验码一致"
        : versions?.matches === false
          ? "版本或校验码不一致"
          : "无法确认一致性"
    );
    const badge = element("injectionVersionStatus");
    if (badge) badge.dataset.state = versions?.matches === true ? "on" : "off";
  }
  const escapeHtml = (value) =>
    String(value).replace(
      /[&<>"']/g,
      (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]
    );
  const disable = () => {
    [...actions, ...extraButtons, ...Object.keys(injectionActions)].forEach((action) => {
      setDisabled(action, true);
    });
    const hostList = element("hostList");
    if (hostList && typeof hostList.querySelectorAll === "function") {
      hostList.querySelectorAll("button").forEach((btn) => {
        btn.disabled = true;
      });
    }
  };
  function renderHosts(state, fresh, busy) {
    const container = element("hostList");
    if (!container) return;
    const hosts = Array.isArray(state?.injection?.hosts) ? state.injection.hosts : null;
    if (!hosts) {
      container.innerHTML = '<p class="note">等待插件宿主上报各宿主状态。</p>';
      return;
    }
    const showAll = Boolean(element("showAllHosts")?.checked);
    const visible = showAll ? hosts : hosts.filter((h) => h.detected || h.installed);
    if (!visible.length) {
      container.innerHTML =
        '<p class="note">未检测到本地宿主环境。可勾选“显示未检测到的宿主”查看全部支持列表。</p>';
      return;
    }
    const globalEnabled = state.injection?.enabled !== false;
    const lockButtons = !fresh || busy;
    const lockInstall = lockButtons || !state.injection.versions?.targetBuildId;
    container.innerHTML = visible
      .map((host) => {
        const installBadge = host.installed
          ? '<span class="badge" data-state="on">已安装</span>'
          : '<span class="badge" data-state="off">未安装</span>';
        const detectBadge =
          !host.detected && !host.installed
            ? '<span class="badge" data-state="off">未检测到环境</span>'
            : "";
        let injectBadge = "";
        if (host.installed) {
          if (!globalEnabled) {
            injectBadge = '<span class="badge" data-state="off">总开关已暂停</span>';
          } else if (host.harnessDisabled) {
            injectBadge = '<span class="badge" data-state="off">注入已暂停</span>';
          } else {
            injectBadge = '<span class="badge" data-state="on">注入已开启</span>';
          }
        }
        const hostName = escapeHtml(host.name);
        const hostLabel = escapeHtml(host.label || host.name);
        const toggleButtons = host.installed
          ? `<button type="button" data-host-action="host-enable" data-host="${hostName}" ${
              lockButtons || !host.harnessDisabled ? "disabled" : ""
            }>开启</button>` +
            `<button type="button" data-host-action="host-disable" data-host="${hostName}" ${
              lockButtons || host.harnessDisabled ? "disabled" : ""
            }>暂停</button>` +
            `<button type="button" data-host-action="host-uninstall" data-host="${hostName}" ${
              lockButtons ? "disabled" : ""
            }>卸载</button>`
          : `<button type="button" data-host-action="host-install" data-host="${hostName}" ${
              lockInstall ? "disabled" : ""
            }>安装</button>`;
        return `<div class="host-item">
          <div class="host-meta">
            <div class="host-title">
              <strong>${hostLabel}</strong>
              <code>${hostName}</code>
            </div>
            <div class="host-title">${installBadge}${injectBadge}${detectBadge}</div>
          </div>
          <div class="host-actions">${toggleButtons}</div>
        </div>`;
      })
      .join("");
  }
  function render() {
    const state = window.hindsightProcessState;
    disable();
    if (!state || state.port !== port || Date.now() - state.checkedAt > 15000) {
      setText("running", "状态未更新");
      setText("daemonStatus", "状态未更新");
      setText("injectionStatus", "状态未更新");
      renderVersions(null);
      status.textContent = "等待插件宿主更新状态。可点击“刷新状态”重新读取。";
      renderHosts(state, false, true);
      return;
    }
    const hasUrl = Boolean(state.apiUrl);
    setText("running", !hasUrl ? "未配置" : state.running ? "在线" : "未连接");
    const runningEl = element("running");
    if (runningEl) runningEl.dataset.running = String(hasUrl && state.running);
    setText("serverMode", state.serverMode || "self-hosted");
    setText("address", state.url || "未配置");
    const apiUrlInput = element("apiUrlInput");
    if (apiUrlInput && !apiUrlDirty && document.activeElement !== apiUrlInput) {
      apiUrlInput.value = state.apiUrl || "";
    }
    const authBadge = element("agentAuthBadge");
    if (authBadge) {
      authBadge.textContent = state.agentAuthConfigured ? "已配置" : "未配置";
      authBadge.dataset.running = String(Boolean(state.agentAuthConfigured));
    }
    setText("daemon", !hasUrl ? "未配置" : state.daemonHealthy ? "正常" : "不可达");
    setText("checked", new Date(state.checkedAt).toLocaleTimeString());
    const injection = state.injection;
    const injectionEnabled = injection ? injection.enabled !== false : true;
    const injectionStatusEl = element("injectionStatus");
    if (injectionStatusEl) {
      injectionStatusEl.textContent = injection
        ? injectionEnabled
          ? "已开启"
          : "已暂停"
        : "未上报";
      if (injection) injectionStatusEl.dataset.enabled = String(injectionEnabled);
    }
    setText("injectionConfigPath", injection?.configPath || "—");
    renderVersions(injection?.versions);
    const operation = state.operation;
    if (
      pending &&
      operation &&
      operation.phase !== "running" &&
      (operation.id === pending || Number(operation.id.slice(0, 13)) > Number(pending.slice(0, 13)))
    ) {
      if (operation.action === "set-api-url" && operation.phase === "done") {
        apiUrlDirty = false;
      }
      pending = null;
    }
    const timedOut =
      pending &&
      Date.now() - Number(pending.slice(0, 13)) > 120000 &&
      operation?.phase !== "running";
    if (timedOut) {
      pending = null;
    }
    const busy = pending || operation?.phase === "running";
    renderHosts(state, true, Boolean(busy));
    if (busy) {
      status.textContent = "正在执行，请稍候…";
      scheduleFastPoll();
      return;
    }
    clearFastPoll();
    const hasConfiguredUrl = Boolean(state.apiUrl);
    setDisabled("open", !hasConfiguredUrl);
    setDisabled("saveApiUrl", false);
    setDisabled("agentAuth", !hasConfiguredUrl);
    setDisabled("injectionEnable", !injection || injectionEnabled);
    setDisabled("injectionDisable", !injection || !injectionEnabled);
    setDisabled(
      "injectionUpdate",
      !injection?.versions?.targetBuildId || injection.versions.matches === true
    );
    status.textContent = timedOut
      ? "操作未收到结果，请刷新状态后重试。"
      : operation?.message || "状态每 3 秒更新。";
  }
  function refresh() {
    if (loading) return;
    loading = true;
    const script = document.createElement("script");
    script.src = ".runtime/state.js?t=" + Date.now();
    script.onload = () => {
      loading = false;
      script.remove();
      render();
    };
    script.onerror = (event) => {
      // Keep a missing asset's error within this page, rather than Magpie's
      // global error boundary replacing the controls.
      event.stopPropagation();
      loading = false;
      script.remove();
      disable();
      const runningEl = document.getElementById("running");
      if (runningEl) runningEl.textContent = "宿主不可用";
      status.textContent = "无法读取进程状态，请重新打开 Hindsight 插件页面。";
    };
    document.head.append(script);
  }
  try {
    await window.magpie.ready;
    const host = location.hostname;
    if (host && !["localhost", "127.0.0.1", "[::1]", "wails.localhost"].includes(host)) {
      throw new Error("请在运行 Hindsight 的本机 Magpie 窗口中管理进程");
    }
    options = await window.magpie.options.get();
    port = Number(options.port ?? 8888);
    if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error("端口配置无效");
    const submitAction = (buttonId, action) => {
      const button = element(buttonId);
      if (!button) return;
      button.addEventListener("click", async () => {
        disable();
        pending = Date.now() + "-" + Math.random().toString(36).slice(2, 12).padEnd(10, "0");
        status.textContent = "正在提交操作…";
        try {
          options = await window.magpie.options.get();
          await window.magpie.options.set({
            ...options,
            port,
            processRequest: { id: pending, action },
          });
          refresh();
        } catch (error) {
          pending = null;
          render();
          status.textContent = error.message;
        }
      });
    };
    for (const action of actions) {
      submitAction(action, action);
    }
    for (const [buttonId, action] of Object.entries(injectionActions)) {
      submitAction(buttonId, action);
    }
    const showAllHostsEl = element("showAllHosts");
    if (showAllHostsEl) {
      showAllHostsEl.addEventListener("change", render);
    }
    const hostListEl = element("hostList");
    if (hostListEl) {
      hostListEl.addEventListener("click", async (event) => {
        const target = event?.target?.closest?.("button[data-host-action]");
        if (!target || target.disabled) return;
        const action = target.dataset.hostAction;
        const host = target.dataset.host;
        if (!action || !host) return;
        disable();
        pending = Date.now() + "-" + Math.random().toString(36).slice(2, 12).padEnd(10, "0");
        status.textContent = "正在提交宿主操作…";
        try {
          options = await window.magpie.options.get();
          await window.magpie.options.set({
            ...options,
            port,
            processRequest: { id: pending, action, host },
          });
          refresh();
        } catch (error) {
          pending = null;
          render();
          status.textContent = error.message;
        }
      });
    }
    const apiUrlInputEl = element("apiUrlInput");
    const saveApiUrlBtn = element("saveApiUrl");
    const submitApiUrl = async () => {
      let apiUrl = (apiUrlInputEl?.value ?? "").trim();
      if (apiUrl && !/^https?:\/\//i.test(apiUrl)) {
        const isLoopback = /^(localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:\/|$)/i.test(apiUrl);
        apiUrl = (isLoopback ? "http://" : "https://") + apiUrl;
        if (apiUrlInputEl) apiUrlInputEl.value = apiUrl;
      }
      apiUrlDirty = true;
      disable();
      pending = Date.now() + "-" + Math.random().toString(36).slice(2, 12).padEnd(10, "0");
      status.textContent = apiUrl ? "正在保存服务地址…" : "正在清空服务地址…";
      try {
        options = await window.magpie.options.get();
        await window.magpie.options.set({
          ...options,
          port,
          processRequest: { id: pending, action: "set-api-url", apiUrl },
        });
        refresh();
      } catch (error) {
        pending = null;
        render();
        status.textContent = error.message;
      }
    };
    if (apiUrlInputEl) {
      apiUrlInputEl.addEventListener("input", () => {
        apiUrlDirty = true;
      });
      apiUrlInputEl.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          void submitApiUrl();
        }
      });
    }
    if (saveApiUrlBtn) {
      saveApiUrlBtn.addEventListener("click", () => {
        void submitApiUrl();
      });
    }
    const refreshEl = element("refresh");
    if (refreshEl) refreshEl.addEventListener("click", refresh);
    refresh();
    setInterval(refresh, 3000);
  } catch (error) {
    disable();
    status.textContent = error.message;
  }
})();
