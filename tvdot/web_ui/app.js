(() => {
  const GMMA_FAST_COLORS = ["#facc15", "#eab308", "#f59e0b", "#fbbf24", "#d97706", "#ca8a04"];
  const GMMA_SLOW_COLORS = ["#38bdf8", "#0ea5e9", "#0284c7", "#60a5fa", "#818cf8", "#6366f1"];
  const GMMA_FAST_KEYS = ["EMA3", "EMA5", "EMA8", "EMA10", "EMA12", "EMA15"];
  const GMMA_SLOW_KEYS = ["EMA30", "EMA35", "EMA40", "EMA45", "EMA50", "EMA60"];
  const LOCAL_AGENT_NAMES = { antigravity: "Antigravity (agy)", codex: "Codex (codex)" };
  const CLAUDE_HARNESS_PROVIDER = "claude-code";
  const HARNESS_DEFAULT_MODEL = "gemini-4-neon-high";
  const HARNESS_MODEL_MAX_LEN = 64;
  const HARNESS_MODEL_RE = /^[a-z][a-z0-9]*(?:\.[a-z0-9]+)*-[a-z0-9]+(?:[._-][a-z0-9]+)*$/;
  const HTTP_MODEL_PLACEHOLDER = "gpt-4o-mini / deepseek-chat / gemini-2.5-flash";
  const EFFORT_OPTIONS = [
    ["low", "低 (low)"],
    ["medium", "中 (medium)"],
    ["high", "高 (high)"],
    ["xhigh", "极高 (xhigh)"],
    ["max", "最高 (max)"],
  ];

  const state = {
    symbol: "NVDA",
    period: "6mo",
    interval: "1d",
    prepost: false,
    autoRefreshSec: 0,
    autoRefreshTimer: null,
    overlays: new Set(["VRVP", "GMMA", "EMA20", "VWAP", "PA", "TD", "ST", "PROJ"]),
    subplots: new Set(["VOL", "MACD", "KDJ"]),
    chartPayload: null,
    briefPayload: null,
    mainChart: null,
    candleSeries: null,
    subCharts: [],
    subSeriesInfo: [],
    miniCharts: [],
    chatHistory: [],
    activeTradingDate: "",
    currentUsTradingDate: "",
    chatSessions: [],
    chatProviderNotice: null,
    chatHarnessModels: [],
    chatHarnessModelsLoaded: false,
    chatHarnessModelsLoading: false,
    chatHarnessModelsError: "",
    streaming: false,
    unreadAlerts: 0,
    overlayRaf: null,
    llmConfig: null,
    llmFormProvider: "openai",
    testedCli: null,
    localModelsCache: {},
    localModelsRequestId: 0,
    localModelCustomMode: false,
    localModelsLoading: false,
    watchlist: null,
    moomooConfig: null,
    dataSourceConfig: null,
    klineEventSource: null,
    klineStreamConnected: false,
    lastBarTime: null,
    streamResyncTimer: null,
    userHoveringChart: false,
    opendStatus: null,
    opendPollTimer: null,
    opendPollDeadline: 0,
    opendPollBusy: false,
    moomooSaveTimer: null,
    moomooGroups: [],
    moomooGroupsDefault: true,
    wlLogExpanded: false,
    wlSyncPollTimer: null,
    wlSyncWaitingForBusy: false,
    newsPayload: null,
    socialPayload: null,
    sentimentIndex: null,
    newsSymbol: "",
    newsSub: "news",
    newsAbort: null,
    newsConfig: null,
    newsRefreshTimer: null,
  };

  const els = {
    symbolForm: document.getElementById("symbol-form"),
    symbolInput: document.getElementById("symbol-input"),
    quickTickerSelect: document.getElementById("quick-ticker-select"),
    intervalPills: document.getElementById("interval-pills"),
    periodSelect: document.getElementById("period-select"),
    prepostToggle: document.getElementById("prepost-toggle"),
    autoRefreshSelect: document.getElementById("auto-refresh-select"),
    overlayToggles: document.getElementById("overlay-toggles"),
    subplotToggles: document.getElementById("subplot-toggles"),
    liveTickPrice: document.getElementById("live-tick-price"),
    liveTickPill: document.getElementById("live-tick-pill"),
    bellBtn: document.getElementById("bell-btn"),
    bellBadge: document.getElementById("bell-badge"),
    datasourceBtn: document.getElementById("datasource-btn"),
    llmBadge: document.getElementById("llm-badge"),
    settingsBtn: document.getElementById("settings-btn"),
    hudOhlcv: document.getElementById("hud-ohlcv"),
    hudEmas: document.getElementById("hud-emas"),
    hudScorePill: document.getElementById("hud-score-pill"),
    hudAtrPill: document.getElementById("hud-atr-pill"),
    refreshBtn: document.getElementById("refresh-btn"),
    chartLoading: document.getElementById("chart-loading"),
    chartMainWrap: document.getElementById("chart-main-wrap"),
    chartMain: document.getElementById("chart-main"),
    overlayCanvas: document.getElementById("chart-overlay-canvas"),
    chartSubpanes: document.getElementById("chart-subpanes"),
    bottomDock: document.getElementById("bottom-dock"),
    dockExpandBtn: document.getElementById("dock-expand-btn"),
    trackCountBadge: document.getElementById("track-count-badge"),
    trackLegend: document.getElementById("track-legend"),
    decisionTrackWrap: document.getElementById("decision-track-wrap"),
    matrixTableWrap: document.getElementById("matrix-table-wrap"),
    scrUniverse: document.getElementById("scr-universe"),
    scrStrategy: document.getElementById("scr-strategy"),
    scrSymbols: document.getElementById("scr-symbols"),
    scrExpr: document.getElementById("scr-expr"),
    scrRunBtn: document.getElementById("scr-run-btn"),
    scrStatus: document.getElementById("scr-status"),
    scrTableWrap: document.getElementById("scr-table-wrap"),
    btSymbol: document.getElementById("bt-symbol"),
    btStrategy: document.getElementById("bt-strategy"),
    btPeriod: document.getElementById("bt-period"),
    btCash: document.getElementById("bt-cash"),
    btComm: document.getElementById("bt-comm"),
    btOptimize: document.getElementById("bt-optimize"),
    btRunBtn: document.getElementById("bt-run-btn"),
    btMetricsGrid: document.getElementById("bt-metrics-grid"),
    btChartWrap: document.getElementById("bt-chart-wrap"),
    alSchedEnabled: document.getElementById("al-sched-enabled"),
    alSchedInterval: document.getElementById("al-sched-interval"),
    alCheckNowBtn: document.getElementById("al-check-now-btn"),
    alClearNotifBtn: document.getElementById("al-clear-notif-btn"),
    alSchedStatus: document.getElementById("al-sched-status"),
    alAddForm: document.getElementById("al-add-form"),
    alSymbol: document.getElementById("al-symbol"),
    alCondition: document.getElementById("al-condition"),
    alThreshold: document.getElementById("al-threshold"),
    alInterval: document.getElementById("al-interval"),
    alNote: document.getElementById("al-note"),
    alRulesWrap: document.getElementById("al-rules-wrap"),
    alNotifsWrap: document.getElementById("al-notifs-wrap"),
    briefSymTitle: document.getElementById("brief-sym-title"),
    briefTime: document.getElementById("brief-time"),
    briefBiasPill: document.getElementById("brief-bias-pill"),
    briefNarrative: document.getElementById("brief-narrative"),
    planStatusTag: document.getElementById("plan-status-tag"),
    planGrid: document.getElementById("plan-grid"),
    upgradeAiBtn: document.getElementById("upgrade-ai-btn"),
    refreshBriefBtn: document.getElementById("refresh-brief-btn"),
    miniMacroTitle: document.getElementById("mini-macro-title"),
    miniMacroPill: document.getElementById("mini-macro-pill"),
    miniChartMacro: document.getElementById("mini-chart-macro"),
    miniMicroTitle: document.getElementById("mini-micro-title"),
    miniMicroPill: document.getElementById("mini-micro-pill"),
    miniChartMicro: document.getElementById("mini-chart-micro"),
    levelsStrip: document.getElementById("levels-strip"),
    factorAgentsWrap: document.getElementById("factor-agents-wrap"),
    chatMessages: document.getElementById("chat-messages"),
    chatForm: document.getElementById("chat-form"),
    chatInput: document.getElementById("chat-input"),
    chatSendBtn: document.getElementById("chat-send-btn"),
    clearChatBtn: document.getElementById("clear-chat-btn"),
    chatSessionSelect: document.getElementById("chat-session-select"),
    chatDatePicker: document.getElementById("chat-date-picker"),
    chatTodayBtn: document.getElementById("chat-today-btn"),
    chatSessionMeta: document.getElementById("chat-session-meta"),
    chatProvider: document.getElementById("chat-provider"),
    chatHarnessModelWrap: document.getElementById("chat-harness-model-wrap"),
    chatHarnessModel: document.getElementById("chat-harness-model"),
    chatProviderStatus: document.getElementById("chat-provider-status"),
    sidebar: document.querySelector(".right-sidebar"),
    workspace: document.querySelector(".workspace"),
    sidebarPopoutBtn: document.getElementById("sidebar-popout-btn"),
    researchMode: document.getElementById("research-mode"),
    settingsModal: document.getElementById("settings-modal"),
    modalCloseBtn: document.getElementById("modal-close-btn"),
    llmConfigForm: document.getElementById("llm-config-form"),
    dsConfigForm: document.getElementById("datasource-config-form"),
    cfgProvider: document.getElementById("cfg-provider"),
    cfgApiKey: document.getElementById("cfg-api-key"),
    cfgKeyHint: document.getElementById("cfg-key-hint"),
    cfgModel: document.getElementById("cfg-model"),
    cfgModelRow: document.getElementById("cfg-model-row"),
    cfgLocalModelSelect: document.getElementById("cfg-local-model-select"),
    cfgModelsRefresh: document.getElementById("cfg-models-refresh"),
    cfgBaseUrl: document.getElementById("cfg-base-url"),
    cfgCliStatus: document.getElementById("cfg-cli-status"),
    cfgCliPath: document.getElementById("cfg-cli-path"),
    cfgEffort: document.getElementById("cfg-effort"),
    cfgEffortRow: document.getElementById("cfg-effort-row"),
    cfgEffortHint: document.getElementById("cfg-effort-hint"),
    cfgAttachChart: document.getElementById("cfg-attach-chart"),
    cfgChartRow: document.getElementById("cfg-chart-row"),
    cfgTestBtn: document.getElementById("cfg-test-btn"),
    cfgClearBtn: document.getElementById("cfg-clear-btn"),
    cfgFeedback: document.getElementById("cfg-feedback"),
    dsSource: document.getElementById("ds-source"),
    dsApiKey: document.getElementById("ds-api-key"),
    dsApiSecret: document.getElementById("ds-api-secret"),
    dsKeyHint: document.getElementById("ds-key-hint"),
    dsFeed: document.getElementById("ds-feed"),
    dsFeedback: document.getElementById("ds-feedback"),
    dsTestBtn: document.getElementById("ds-test-btn"),
    dsClearBtn: document.getElementById("ds-clear-btn"),
    dsMoomooEnabled: document.getElementById("ds-moomoo-enabled"),
    dsMoomooStream: document.getElementById("ds-moomoo-stream"),
    dsMoomooAutype: document.getElementById("ds-moomoo-autype"),
    dsMoomooSession: document.getElementById("ds-moomoo-session"),
    dsMoomooMaxSubs: document.getElementById("ds-moomoo-max-subs"),
    dsMoomooStatusBox: document.getElementById("ds-moomoo-status-box"),
    dsMoomooTestBtn: document.getElementById("ds-moomoo-test-btn"),
    dsOpenOpendBtn: document.getElementById("ds-open-opend-btn"),
    watchlistCountBadge: document.getElementById("watchlist-count-badge"),
    wlGroupSelect: document.getElementById("wl-group-select"),
    wlSyncBtn: document.getElementById("wl-sync-btn"),
    wlSettingsBtn: document.getElementById("wl-settings-btn"),
    wlStatus: document.getElementById("wl-status"),
    wlSchedEnabled: document.getElementById("wl-sched-enabled"),
    wlSchedInterval: document.getElementById("wl-sched-interval"),
    wlSchedStatus: document.getElementById("wl-sched-status"),
    wlSyncSummary: document.getElementById("wl-sync-summary"),
    wlTableWrap: document.getElementById("wl-table-wrap"),
    wlImportGroup: document.getElementById("wl-import-group"),
    wlImportReplace: document.getElementById("wl-import-replace"),
    wlImportBtn: document.getElementById("wl-import-btn"),
    wlImportText: document.getElementById("wl-import-text"),
    wlImportFeedback: document.getElementById("wl-import-feedback"),
    moomooConfigForm: document.getElementById("moomoo-config-form"),
    mmsSdk: document.getElementById("mms-sdk"),
    mmsHost: document.getElementById("mms-host"),
    mmsPort: document.getElementById("mms-port"),
    mmsGroups: document.getElementById("mms-groups"),
    mmsUsOnly: document.getElementById("mms-us-only"),
    mmsEquitiesOnly: document.getElementById("mms-equities-only"),
    mmsSdkStatus: document.getElementById("mms-sdk-status"),
    mmsFeedback: document.getElementById("mms-feedback"),
    mmsTestBtn: document.getElementById("mms-test-btn"),
    mmsSaveBtn: document.getElementById("mms-save-btn"),
    mmsSaveSyncBtn: document.getElementById("mms-save-sync-btn"),
    mmsLampSdk: document.getElementById("mms-lamp-sdk"),
    mmsLampBinary: document.getElementById("mms-lamp-binary"),
    mmsLampGateway: document.getElementById("mms-lamp-gateway"),
    mmsBinarySelect: document.getElementById("mms-binary-select"),
    mmsBinaryPath: document.getElementById("mms-binary-path"),
    mmsInstallSdkBtn: document.getElementById("mms-install-sdk-btn"),
    mmsStartBtn: document.getElementById("mms-start-btn"),
    mmsStopBtn: document.getElementById("mms-stop-btn"),
    mmsStartHint: document.getElementById("mms-start-hint"),
    mmsGatewayStatus: document.getElementById("mms-gateway-status"),
    mmsGroupStatus: document.getElementById("mms-group-status"),
    mmsGroupsWrap: document.getElementById("mms-groups-wrap"),
    mmsOpndMode: document.getElementById("mms-opend-mode"),
    mmsOpndPath: document.getElementById("mms-opend-path"),
    mmsLog: document.getElementById("mms-log"),
    mmsLogRefreshBtn: document.getElementById("mms-log-refresh-btn"),
    mmsRefreshStatusBtn: document.getElementById("mms-refresh-status-btn"),
    mmsIncludeSystemGroups: document.getElementById("mms-include-system-groups"),
    mmsSelectCustomBtn: document.getElementById("mms-select-custom-btn"),
    mmsClearGroupsBtn: document.getElementById("mms-clear-groups-btn"),
    newsCountBadge: document.getElementById("news-count-badge"),
    newsSourceFilter: document.getElementById("news-source-filter"),
    newsTagFilter: document.getElementById("news-tag-filter"),
    newsRefreshBtn: document.getElementById("news-refresh-btn"),
    newsZhBtn: document.getElementById("news-zh-btn"),
    newsStatus: document.getElementById("news-status"),
    newsSocialMetrics: document.getElementById("news-social-metrics"),
    newsListWrap: document.getElementById("news-list-wrap"),
    newsSourceStatus: document.getElementById("news-source-status"),
    sentSummary: document.getElementById("sent-summary"),
    sentBarNews: document.getElementById("sent-bar-news"),
    sentBarSocial: document.getElementById("sent-bar-social"),
    sentNewsVal: document.getElementById("sent-news-val"),
    sentSocialVal: document.getElementById("sent-social-val"),
    sentDisclaimer: document.getElementById("sent-disclaimer"),
    newsBriefList: document.getElementById("news-brief-list"),
    newsBriefMore: document.getElementById("news-brief-more"),
    newsConfigForm: document.getElementById("news-config-form"),
    newsFinnhubKey: document.getElementById("news-finnhub-key"),
    newsSecUa: document.getElementById("news-sec-ua"),
    newsRadarKey: document.getElementById("news-radar-key"),
    newsShujiKey: document.getElementById("news-shuji-key"),
    newsShujiMode: document.getElementById("news-shuji-mode"),
    newsShujiMaxItems: document.getElementById("news-shuji-max-items"),
    newsDefaultDays: document.getElementById("news-default-days"),
    newsDefaultLimit: document.getElementById("news-default-limit"),
    newsGoogleZh: document.getElementById("news-google-zh"),
    newsRedditId: document.getElementById("news-reddit-id"),
    newsRedditSecret: document.getElementById("news-reddit-secret"),
    newsRedditUa: document.getElementById("news-reddit-ua"),
    newsRedditSubs: document.getElementById("news-reddit-subs"),
    newsSocialMinScore: document.getElementById("news-social-min-score"),
    newsSocialOff: document.getElementById("news-social-off"),
    newsAutoSummary: document.getElementById("news-auto-summary"),
    newsSentimentEngine: document.getElementById("news-sentiment-engine"),
    newsLlmProvider: document.getElementById("news-llm-provider"),
    newsLlmModel: document.getElementById("news-llm-model"),
    newsLlmKey: document.getElementById("news-llm-key"),
    newsLlmBaseUrl: document.getElementById("news-llm-base-url"),
    newsLlmMaxItems: document.getElementById("news-llm-max-items"),
    newsConfigFeedback: document.getElementById("news-config-feedback"),
  };

  const CHAT_WELCOME_HTML = els.chatMessages
    ? els.chatMessages.innerHTML
    : '<div class="chat-empty"><p>对话已清空，请输入新的看盘问题。</p></div>';

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderMarkdown(md) {
    const lines = escapeHtml(md).split("\n");
    const out = [];
    let inList = false;
    let i = 0;

    const inlineFmt = (txt) =>
      txt.replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    const closeList = () => {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
    };

    while (i < lines.length) {
      const t = lines[i].trim();
      if (t.startsWith("|") && i + 1 < lines.length && /^\|\s*[-:]+/.test(lines[i + 1].trim())) {
        closeList();
        const parseRow = (r) =>
          r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => inlineFmt(c.trim()));
        const headers = parseRow(t);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim().startsWith("|")) {
          bodyRows.push(parseRow(lines[i]));
          i++;
        }
        out.push(
          `<table><thead><tr>${headers.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${bodyRows
            .map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`)
            .join("")}</tbody></table>`
        );
        continue;
      }
      if (/^---+$/.test(t)) {
        closeList();
        out.push("<hr />");
      } else if (t.startsWith("## ")) {
        closeList();
        out.push(`<h3>${inlineFmt(t.slice(3))}</h3>`);
      } else if (t.startsWith("### ")) {
        closeList();
        out.push(`<h4>${inlineFmt(t.slice(4))}</h4>`);
      } else if (t.startsWith("&gt; ")) {
        closeList();
        out.push(`<blockquote>${inlineFmt(t.slice(5))}</blockquote>`);
      } else if (t.startsWith("- ") || t.startsWith("* ")) {
        if (!inList) {
          out.push("<ul>");
          inList = true;
        }
        out.push(`<li>${inlineFmt(t.slice(2))}</li>`);
      } else if (!t) {
        closeList();
      } else {
        closeList();
        out.push(`<p>${inlineFmt(t)}</p>`);
      }
      i++;
    }
    closeList();
    return out.join("");
  }

  function switchDockTab(tabName) {
    document.querySelectorAll(".dock-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    document.querySelectorAll(".dock-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
    if (tabName !== "track") {
      els.bottomDock.classList.add("expanded");
      els.dockExpandBtn.textContent = "收起";
    }
    if (tabName === "watchlist") loadWatchlist();
    if (tabName === "news") loadNewsBundle(state.symbol);
    setTimeout(relayoutCharts, 60);
  }

  let sidebarPopout = null;

  function switchSidebarTab(name) {
    const sidebar = els.sidebar;
    if (!sidebar) return;
    sidebar.querySelectorAll(".sb-tab").forEach((b) => b.classList.toggle("active", b.dataset.sb === name));
    // Panels keep their static sb-* ids, so this works in the main or pop-out window.
    sidebar.querySelectorAll(".sb-panel").forEach((p) => p.classList.toggle("active", p.id === `sb-${name}`));
  }

  function mountSidebar(parent) {
    const scrolled = [...els.sidebar.querySelectorAll(".sb-panel, .chat-messages")]
      .map((el) => [el, el.scrollTop]);
    parent.appendChild(els.sidebar);
    const restore = () => scrolled.forEach(([el, top]) => { el.scrollTop = top; });
    restore();
    return restore;
  }

  function setSidebarPopoutButton(popped) {
    const btn = els.sidebarPopoutBtn;
    if (!btn) return;
    btn.textContent = popped ? "⤡ 停靠" : "⤢ 弹出";
    btn.title = popped ? "停靠回主窗口" : "弹出为独立窗口";
  }

  function popOutSidebar() {
    if (sidebarPopout || !els.sidebar || !els.workspace) return;
    const win = window.open("", "_blank", "width=430,height=920");
    if (!win) {
      if (els.sidebarPopoutBtn) els.sidebarPopoutBtn.title = "浏览器阻止了弹出窗口，请允许后重试";
      return;
    }
    const doc = win.document;
    const meta = doc.createElement("meta");
    meta.setAttribute("charset", "UTF-8");
    doc.head.appendChild(meta);
    doc.title = "QuantDesk · HUD / Copilot";
    const copies = [];
    document.querySelectorAll('link[rel="stylesheet"]').forEach((link) => {
      const copy = doc.createElement("link");
      copy.rel = "stylesheet";
      copy.href = link.href;
      doc.head.appendChild(copy);
      copies.push(copy);
    });
    doc.body.className = "sidebar-popout";
    const restoreScroll = mountSidebar(doc.body);
    // Stylesheets load async in the new window; re-apply scroll once layout is styled.
    copies.forEach((copy) => copy.addEventListener("load", () => {
      if (els.sidebar.ownerDocument === doc) restoreScroll();
    }));
    els.workspace.classList.add("sidebar-popped");
    sidebarPopout = { win };
    setSidebarPopoutButton(true);
    win.addEventListener("pagehide", () => {
      if (sidebarPopout?.win === win) dockSidebar();
    }, { once: true });
    relayoutCharts();
  }

  function dockSidebar() {
    if (!sidebarPopout) return;
    const { win } = sidebarPopout;
    sidebarPopout = null;
    els.workspace.classList.remove("sidebar-popped");
    if (els.sidebar.ownerDocument !== document) mountSidebar(els.workspace);
    if (win && !win.closed) win.close();
    setSidebarPopoutButton(false);
    relayoutCharts();
  }

  function scheduleOverlayDraw() {
    if (state.overlayRaf) cancelAnimationFrame(state.overlayRaf);
    state.overlayRaf = requestAnimationFrame(drawChartOverlay);
  }

  function drawPill(ctx, x, y, text, bgColor, textColor = "#ffffff", alignRight = true) {
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    const padX = 5;
    const h = 15;
    const w = ctx.measureText(text).width + padX * 2;
    const drawX = alignRight ? x - w : x;
    const drawY = y - h / 2;
    ctx.fillStyle = bgColor;
    ctx.beginPath();
    ctx.roundRect(drawX, drawY, w, h, 3);
    ctx.fill();
    ctx.fillStyle = textColor;
    ctx.textBaseline = "middle";
    ctx.fillText(text, drawX + padX, y);
  }

  function drawChartOverlay() {
    try {
      const canvas = els.overlayCanvas;
      const chart = state.mainChart;
      const series = state.candleSeries;
      const data = state.chartPayload;
      if (!canvas || !chart || !series || !data || !data.candles?.length) return;

      const rect = els.chartMainWrap.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;

      const dpr = window.devicePixelRatio || 1;
      const cw = Math.floor(rect.width * dpr);
      const ch = Math.floor(rect.height * dpr);
      if (canvas.width !== cw || canvas.height !== ch) {
        canvas.width = cw;
        canvas.height = ch;
      }
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, rect.width, rect.height);

      const plotRight = rect.width - 64;
      const plotHeight = rect.height - 26;
      const ts = chart.timeScale();

      // 1. VRVP (Visible Range Volume Profile + POC)
      if (state.overlays.has("VRVP")) {
        const range = ts.getVisibleLogicalRange();
        const fromIdx = Math.max(0, Math.floor(range ? range.from : 0));
        const toIdx = Math.min(data.candles.length - 1, Math.ceil(range ? range.to : data.candles.length - 1));
        if (toIdx >= fromIdx) {
          let minP = Infinity;
          let maxP = -Infinity;
          for (let i = fromIdx; i <= toIdx; i++) {
            const c = data.candles[i];
            if (c.low < minP) minP = c.low;
            if (c.high > maxP) maxP = c.high;
          }
          if (maxP > minP && Number.isFinite(minP)) {
            const bins = 34;
            const step = (maxP - minP) / bins;
            const buyVol = new Array(bins).fill(0);
            const sellVol = new Array(bins).fill(0);

            for (let i = fromIdx; i <= toIdx; i++) {
              const c = data.candles[i];
              const v = data.volumes[i]?.value || 0;
              const b = Math.min(bins - 1, Math.max(0, Math.floor((c.close - minP) / step)));
              if (c.close >= c.open) buyVol[b] += v;
              else sellVol[b] += v;
            }
            let maxTot = 0;
            let pocBin = 0;
            for (let b = 0; b < bins; b++) {
              const tot = buyVol[b] + sellVol[b];
              if (tot > maxTot) {
                maxTot = tot;
                pocBin = b;
              }
            }
            if (maxTot > 0) {
              const maxBarW = Math.min(130, plotRight * 0.16);
              for (let b = 0; b < bins; b++) {
                const pLow = minP + b * step;
                const pHigh = pLow + step;
                const y1 = series.priceToCoordinate(pHigh);
                const y2 = series.priceToCoordinate(pLow);
                if (y1 === null || y2 === null) continue;
                const barH = Math.max(1.5, Math.abs(y2 - y1) - 1);
                const topY = Math.min(y1, y2);
                const tot = buyVol[b] + sellVol[b];
                const totW = (tot / maxTot) * maxBarW;
                const buyW = (buyVol[b] / maxTot) * maxBarW;
                const sellW = totW - buyW;
                if (sellW > 0.5) {
                  ctx.fillStyle = b === pocBin ? "rgba(244, 63, 94, 0.45)" : "rgba(244, 63, 94, 0.22)";
                  ctx.fillRect(plotRight - totW, topY, sellW, barH);
                }
                if (buyW > 0.5) {
                  ctx.fillStyle = b === pocBin ? "rgba(16, 185, 129, 0.48)" : "rgba(16, 185, 129, 0.24)";
                  ctx.fillRect(plotRight - buyW, topY, buyW, barH);
                }
              }
              const pocPrice = minP + (pocBin + 0.5) * step;
              const pocY = series.priceToCoordinate(pocPrice);
              if (pocY !== null && pocY > 10 && pocY < plotHeight) {
                ctx.save();
                ctx.setLineDash([4, 4]);
                ctx.strokeStyle = "rgba(245, 158, 11, 0.85)";
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.moveTo(0, pocY);
                ctx.lineTo(plotRight, pocY);
                ctx.stroke();
                ctx.restore();
                drawPill(ctx, plotRight - 4, pocY, `POC ${pocPrice.toFixed(2)}`, "rgba(245, 158, 11, 0.9)", "#090c12");
              }
            }
          }
        }
      }

      // 2. Price Action Supply/Demand Zones + L1/L2/L3 + PDH/PDL
      const pa = data.price_action;
      if (state.overlays.has("PA") && pa) {
        const startX = Math.max(0, ts.logicalToCoordinate(Math.max(0, data.candles.length - 35)) ?? 0);
        const drawZone = (zone, fill, stroke, tag) => {
          if (!zone) return;
          const yTop = series.priceToCoordinate(zone.high);
          const yBot = series.priceToCoordinate(zone.low);
          if (yTop === null || yBot === null) return;
          const top = Math.min(yTop, yBot);
          const h = Math.max(4, Math.abs(yBot - yTop));
          ctx.fillStyle = fill;
          ctx.fillRect(startX, top, plotRight - startX, h);
          ctx.strokeStyle = stroke;
          ctx.lineWidth = 1;
          ctx.strokeRect(startX, top, plotRight - startX, h);
          ctx.font = "600 10px sans-serif";
          ctx.fillStyle = stroke;
          ctx.fillText(tag, startX + 6, top + 10);
        };
        drawZone(pa.supply_zone, "rgba(244, 63, 94, 0.12)", "rgba(244, 63, 94, 0.55)", `Supply ${pa.supply_zone?.low}-${pa.supply_zone?.high}`);
        drawZone(pa.demand_zone, "rgba(16, 185, 129, 0.12)", "rgba(16, 185, 129, 0.55)", `Demand ${pa.demand_zone?.low}-${pa.demand_zone?.high}`);

        (pa.levels || []).forEach((lv, idx) => {
          const y = series.priceToCoordinate(lv.price);
          if (y === null || y < 12 || y > plotHeight) return;
          const col = idx === 0 ? "#ef5350" : idx === 1 ? "#38bdf8" : "#10b981";
          ctx.strokeStyle = col;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(startX, y);
          ctx.lineTo(plotRight, y);
          ctx.stroke();

          ctx.fillStyle = col;
          ctx.beginPath();
          ctx.arc(startX + 10, y, 8, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = "#090c12";
          ctx.font = "700 9px sans-serif";
          ctx.textBaseline = "middle";
          ctx.fillText(lv.id, startX + 4, y);
        });

        [
          ["PDH", pa.pdh, "rgba(56, 189, 248, 0.85)"],
          ["PDL", pa.pdl, "rgba(244, 63, 94, 0.85)"],
        ].forEach(([lbl, price, color]) => {
          if (typeof price !== "number") return;
          const y = series.priceToCoordinate(price);
          if (y !== null && y > 12 && y < plotHeight) {
            drawPill(ctx, plotRight - 4, y, `${lbl} ${price.toFixed(2)}`, color, "#090c12");
          }
        });
      }

      // 3. Zero-Lookahead Projection Box & Arrows (PROJ)
      const sc = data.scenario;
      if (state.overlays.has("PROJ") && sc && typeof sc.entry === "number") {
        const lastIdx = data.candles.length - 1;
        const x0 = ts.logicalToCoordinate(lastIdx);
        const x1 = ts.logicalToCoordinate(lastIdx + 8);
        if (x0 !== null && x1 !== null && x1 > x0) {
          const yEntry = series.priceToCoordinate(sc.entry);
          const yTp = series.priceToCoordinate(sc.target);
          const ySl = series.priceToCoordinate(sc.stop);
          if (yEntry !== null && yTp !== null && ySl !== null) {
            // Profit zone
            ctx.fillStyle = "rgba(16, 185, 129, 0.14)";
            ctx.fillRect(x0, Math.min(yEntry, yTp), x1 - x0, Math.abs(yTp - yEntry));
            ctx.strokeStyle = "rgba(16, 185, 129, 0.5)";
            ctx.strokeRect(x0, Math.min(yEntry, yTp), x1 - x0, Math.abs(yTp - yEntry));

            // Stop zone
            ctx.fillStyle = "rgba(244, 63, 94, 0.14)";
            ctx.fillRect(x0, Math.min(yEntry, ySl), x1 - x0, Math.abs(ySl - yEntry));
            ctx.strokeStyle = "rgba(244, 63, 94, 0.5)";
            ctx.strokeRect(x0, Math.min(yEntry, ySl), x1 - x0, Math.abs(ySl - yEntry));

            // Primary arrow
            ctx.save();
            ctx.setLineDash([4, 3]);
            ctx.strokeStyle = sc.bias === "bear" ? "#f43f5e" : "#10b981";
            ctx.lineWidth = 1.6;
            ctx.beginPath();
            ctx.moveTo(x0, yEntry);
            ctx.lineTo((x0 + x1) / 2, (yEntry + yTp) * 0.5);
            ctx.lineTo(x1, yTp);
            ctx.stroke();
            ctx.restore();

            drawPill(ctx, x1 + 2, yTp, `TP ${sc.target.toFixed(2)}`, "rgba(16, 185, 129, 0.92)", "#090c12", false);
            drawPill(ctx, x1 + 2, ySl, `SL ${sc.stop.toFixed(2)}`, "rgba(244, 63, 94, 0.92)", "#ffffff", false);
          }
        }
      }

      // 4. Boxed TD Aggressive 13 (A13) & Standard 13 Badges
      if (state.overlays.has("TD") && Array.isArray(data.td_signals)) {
        const stackCounts = new Map();
        const highlightedBars = new Set();
        for (const sig of data.td_signals) {
          if (!["A13_BUY", "A13_SELL", "CD13_BUY", "CD13_SELL"].includes(sig.kind)) continue;
          const x = ts.logicalToCoordinate(sig.bar_idx);
          const yCandle = series.priceToCoordinate(sig.price);
          if (x === null || yCandle === null || x < 8 || x > plotRight - 8) continue;

          // Subtle candle highlight box around triggering bar (once per bar)
          const candle = data.candles[sig.bar_idx];
          if (candle && !highlightedBars.has(sig.bar_idx)) {
            highlightedBars.add(sig.bar_idx);
            const yH = series.priceToCoordinate(candle.high);
            const yL = series.priceToCoordinate(candle.low);
            if (yH !== null && yL !== null) {
              const topY = Math.min(yH, yL) - 3;
              const boxH = Math.max(10, Math.abs(yL - yH) + 6);
              ctx.save();
              ctx.strokeStyle = sig.bias === "bull" ? "rgba(56, 189, 248, 0.65)" : "rgba(244, 63, 94, 0.65)";
              ctx.fillStyle = sig.bias === "bull" ? "rgba(56, 189, 248, 0.08)" : "rgba(244, 63, 94, 0.08)";
              ctx.lineWidth = 1;
              ctx.fillRect(x - 6, topY, 12, boxH);
              ctx.strokeRect(x - 6, topY, 12, boxH);
              ctx.restore();
            }
          }

          const stackKey = `${sig.bar_idx}:${sig.bias}`;
          const stackIdx = stackCounts.get(stackKey) || 0;
          stackCounts.set(stackKey, stackIdx + 1);

          const isBull = sig.bias === "bull";
          const isA13 = sig.kind.startsWith("A13");
          const yOffset = (isBull ? 16 : -16) + (isBull ? 17 : -17) * stackIdx;
          const badgeY = Math.max(10, Math.min(plotHeight - 10, yCandle + yOffset));

          ctx.font = "700 10px ui-monospace, SFMono-Regular, Menlo, monospace";
          const txt = sig.label;
          const padX = 4;
          const bw = ctx.measureText(txt).width + padX * 2;
          const bh = 14;
          const bx = x - bw / 2;
          const by = badgeY - bh / 2;

          let bg = "#0c1824";
          let border = "#38bdf8";
          let fg = "#7dd3fc";
          if (!isBull && isA13) {
            bg = "#230d15";
            border = "#f43f5e";
            fg = "#fda4af";
          } else if (isBull && !isA13) {
            bg = "#0c1f1a";
            border = "#10b981";
            fg = "#6ee7b7";
          } else if (!isBull && !isA13) {
            bg = "#24160c";
            border = "#f59e0b";
            fg = "#fcd34d";
          }

          ctx.save();
          ctx.fillStyle = bg;
          ctx.strokeStyle = border;
          ctx.lineWidth = 1.1;
          ctx.beginPath();
          ctx.roundRect(bx, by, bw, bh, 3);
          ctx.fill();
          ctx.stroke();
          ctx.fillStyle = fg;
          ctx.textBaseline = "middle";
          ctx.fillText(txt, bx + padX, badgeY + 0.5);
          ctx.restore();
        }
      }
    } catch (_) {}
  }

  function destroyMainAndSubCharts() {
    if (state.mainChart) {
      state.mainChart.remove();
      state.mainChart = null;
    }
    state.subCharts.forEach((c) => c.remove());
    state.subCharts = [];
    state.subSeriesInfo = [];
    els.chartMain.innerHTML = "";
    els.chartSubpanes.innerHTML = "";
  }

  function baseChartOpts(width, height, isIntraday) {
    return {
      width: width || 800,
      height,
      layout: { background: { color: "#090c12" }, textColor: "#7f8ea3", fontSize: 10 },
      grid: { vertLines: { color: "#131926" }, horzLines: { color: "#131926" } },
      crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
      timeScale: { borderColor: "#1c2433", timeVisible: isIntraday, rightOffset: 16 },
      rightPriceScale: { borderColor: "#1c2433", minimumWidth: 62 },
    };
  }

  function renderCharts() {
    const data = state.chartPayload;
    if (!data || !window.LightweightCharts) return;

    destroyMainAndSubCharts();

    const w = els.chartMainWrap.clientWidth || 800;
    const h = els.chartMainWrap.clientHeight || 380;
    const mainChart = LightweightCharts.createChart(els.chartMain, baseChartOpts(w, h, data.is_intraday));
    state.mainChart = mainChart;

    const candleSeries = mainChart.addCandlestickSeries({
      upColor: "#10b981",
      downColor: "#f43f5e",
      borderVisible: false,
      wickUpColor: "#10b981",
      wickDownColor: "#f43f5e",
    });
    candleSeries.setData(data.candles);
    state.candleSeries = candleSeries;

    if (state.overlays.has("TD") && Array.isArray(data.td_markers) && data.td_markers.length) {
      candleSeries.setMarkers(data.td_markers);
    }

    const addLine = (pts, color, lineWidth = 1, lineStyle = 0) => {
      if (!pts || !pts.length) return null;
      const s = mainChart.addLineSeries({
        color,
        lineWidth,
        lineStyle,
        lastValueVisible: false,
        priceLineVisible: false,
      });
      s.setData(pts);
      return s;
    };

    if (state.overlays.has("GMMA") && data.gmma) {
      GMMA_FAST_KEYS.forEach((k, idx) => addLine(data.gmma.fast?.[k], GMMA_FAST_COLORS[idx], 1));
      GMMA_SLOW_KEYS.forEach((k, idx) => addLine(data.gmma.slow?.[k], GMMA_SLOW_COLORS[idx], 1));
    }
    if (state.overlays.has("EMA20")) {
      addLine(data.overlays.EMA20, "#38bdf8", 1.7);
      addLine(data.overlays.SMA200, "#facc15", 1.5, 2);
    }
    if (state.overlays.has("VWAP")) addLine(data.overlays.VWAP, "#e2e8f0", 1.3);
    if (state.overlays.has("BOLL")) {
      addLine(data.overlays.BB_UPPER, "#78909c", 1, 2);
      addLine(data.overlays.BB_MID, "#78909c", 1, 1);
      addLine(data.overlays.BB_LOWER, "#78909c", 1, 2);
    }
    if (state.overlays.has("ST")) {
      addLine(data.overlays.SUPERTREND_BULL, "#10b981", 1.8);
      addLine(data.overlays.SUPERTREND_BEAR, "#f43f5e", 1.8);
    }

    // Subpanes (VOL, MACD, KDJ, RSI)
    const allCharts = [mainChart];
    for (const subId of state.subplots) {
      const box = document.createElement("div");
      box.className = "subpane-box";
      box.innerHTML = `<div class="subpane-legend">${subId}</div><div class="subpane-canvas"></div>`;
      els.chartSubpanes.appendChild(box);
      const legendEl = box.querySelector(".subpane-legend");
      const canvasEl = box.querySelector(".subpane-canvas");

      const subChart = LightweightCharts.createChart(canvasEl, {
        ...baseChartOpts(w, 78, data.is_intraday),
        timeScale: { borderColor: "#1c2433", timeVisible: data.is_intraday, visible: false, rightOffset: 16 },
      });
      state.subCharts.push(subChart);
      allCharts.push(subChart);

      const osc = data.oscillators || {};
      const seriesRefs = {};
      if (subId === "VOL") {
        seriesRefs.vol = subChart.addHistogramSeries({ priceFormat: { type: "volume" }, priceLineVisible: false });
        seriesRefs.vol.setData(data.volumes);
        seriesRefs.ma5 = subChart.addLineSeries({ color: "#facc15", lineWidth: 1, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.ma5.setData(osc.VOL_MA5 || []);
        seriesRefs.ma10 = subChart.addLineSeries({ color: "#c084fc", lineWidth: 1, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.ma10.setData(osc.VOL_MA10 || []);
      } else if (subId === "MACD") {
        seriesRefs.hist = subChart.addHistogramSeries({ priceLineVisible: false });
        seriesRefs.hist.setData(osc.MACD_HIST || []);
        seriesRefs.macd = subChart.addLineSeries({ color: "#38bdf8", lineWidth: 1.2, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.macd.setData(osc.MACD || []);
        seriesRefs.sig = subChart.addLineSeries({ color: "#f59e0b", lineWidth: 1.2, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.sig.setData(osc.MACD_SIGNAL || []);
      } else if (subId === "KDJ") {
        seriesRefs.k = subChart.addLineSeries({ color: "#38bdf8", lineWidth: 1.1, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.k.setData(osc.KDJ_K || []);
        seriesRefs.d = subChart.addLineSeries({ color: "#facc15", lineWidth: 1.1, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.d.setData(osc.KDJ_D || []);
        seriesRefs.j = subChart.addLineSeries({ color: "#c084fc", lineWidth: 1.1, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.j.setData(osc.KDJ_J || []);
      } else if (subId === "RSI") {
        seriesRefs.rsi = subChart.addLineSeries({ color: "#c084fc", lineWidth: 1.3, lastValueVisible: false, priceLineVisible: false });
        seriesRefs.rsi.setData(osc.RSI || []);
        seriesRefs.rsi.createPriceLine({ price: 70, color: "#f43f5e", lineWidth: 1, lineStyle: 2 });
        seriesRefs.rsi.createPriceLine({ price: 30, color: "#10b981", lineWidth: 1, lineStyle: 2 });
      }
      state.subSeriesInfo.push({ subId, legendEl, seriesRefs });
    }

    // Sync timeScale across main + subpanes & redraw canvas overlay
    let syncing = false;
    allCharts.forEach((src) => {
      src.timeScale().subscribeVisibleLogicalRangeChange((range) => {
        if (src === mainChart) scheduleOverlayDraw();
        if (!range || syncing) return;
        syncing = true;
        allCharts.forEach((dst) => {
          if (dst !== src) dst.timeScale().setVisibleLogicalRange(range);
        });
        syncing = false;
      });
    });

    const updateHudForBar = (idx) => {
      const bar = data.candles[idx];
      if (!bar) return;
      const prev = data.candles[Math.max(0, idx - 1)] || bar;
      const chg = prev.close ? ((bar.close - prev.close) / prev.close) * 100 : 0;
      const sum = data.summary || {};
      els.hudOhlcv.innerHTML =
        `<strong>${data.symbol}</strong> · ${data.interval.toUpperCase()} · ${bar.time} ` +
        `开 ${bar.open} 高 ${bar.high} 低 ${bar.low} 收 <strong class="${chg >= 0 ? "pos" : "neg"}">${bar.close} (${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%)</strong>`;

      const ema20Val = data.overlays?.EMA20?.[idx]?.value ?? sum.ema20 ?? "-";
      const vwapVal = data.overlays?.VWAP?.[idx]?.value ?? sum.vwap ?? "-";
      const sma200Val = sum.sma200 ?? "-";
      els.hudEmas.innerHTML =
        `<span style="color:#facc15;">GMMA</span> · ` +
        `<span style="color:#38bdf8;">EMA20 ${ema20Val}</span> · ` +
        `<span style="color:#e2e8f0;">VWAP ${vwapVal}</span> · ` +
        `<span style="color:#facc15;">200MA ${sma200Val}</span>`;

      state.subSeriesInfo.forEach(({ subId, legendEl, seriesRefs }) => {
        if (subId === "VOL") {
          const v = data.volumes[idx]?.value ?? "-";
          const m5 = data.oscillators?.VOL_MA5?.[idx]?.value;
          legendEl.textContent = `VOL ${Number(v).toLocaleString()} | MA5 ${m5 ? Math.round(m5).toLocaleString() : "-"}`;
        } else if (subId === "MACD") {
          const m = data.oscillators?.MACD?.[idx]?.value ?? "-";
          const s = data.oscillators?.MACD_SIGNAL?.[idx]?.value ?? "-";
          const hVal = data.oscillators?.MACD_HIST?.[idx]?.value ?? "-";
          legendEl.textContent = `MACD(12,26,9) DIF ${m}  DEA ${s}  HIST ${hVal}`;
        } else if (subId === "KDJ") {
          const k = data.oscillators?.KDJ_K?.[idx]?.value ?? "-";
          const d = data.oscillators?.KDJ_D?.[idx]?.value ?? "-";
          const j = data.oscillators?.KDJ_J?.[idx]?.value ?? "-";
          legendEl.textContent = `KDJ(9,3,3) K ${k}  D ${d}  J ${j}`;
        } else if (subId === "RSI") {
          const r = data.oscillators?.RSI?.[idx]?.value ?? "-";
          legendEl.textContent = `RSI(14) ${r}`;
        }
      });
    };

    const lastIdx = data.candles.length - 1;
    updateHudForBar(lastIdx);

    const timeIndexMap = new Map(data.candles.map((c, idx) => [c.time, idx]));
    mainChart.subscribeCrosshairMove((param) => {
      if (!param || !param.time) {
        updateHudForBar(lastIdx);
        return;
      }
      const idx = timeIndexMap.get(param.time);
      if (idx !== undefined) updateHudForBar(idx);
    });

    setTimeout(scheduleOverlayDraw, 40);
  }

  function relayoutCharts() {
    if (!state.mainChart) return;
    const w = els.chartMainWrap.clientWidth;
    const h = els.chartMainWrap.clientHeight;
    if (w > 0 && h > 0) {
      state.mainChart.applyOptions({ width: w, height: h });
      state.subCharts.forEach((c) => c.applyOptions({ width: w }));
      scheduleOverlayDraw();
    }
  }

  function renderDecisionTrack(events) {
    els.trackCountBadge.textContent = String(events.length);
    const bulls = events.filter((e) => e.bias === "bull").length;
    const bears = events.filter((e) => e.bias === "bear").length;
    els.trackLegend.textContent = `总信号 ${events.length} · 看多 ${bulls} · 看空 ${bears}`;
    if (!events.length) {
      els.decisionTrackWrap.innerHTML = '<div class="empty-hint">近期 K 线暂无显著触发信号。</div>';
      return;
    }
    els.decisionTrackWrap.innerHTML = [...events]
      .reverse()
      .map((ev) => {
        const isTdHighlight = String(ev.kind || "").startsWith("td_a13") || String(ev.kind || "").startsWith("td_13");
        return `
        <div class="event-chip ${ev.bias} ${isTdHighlight ? "td-highlight" : ""}" title="${escapeHtml(ev.detail)}">
          <span class="event-chip-time">${escapeHtml(ev.time_label)}</span>
          <strong>${escapeHtml(ev.label)}</strong>
          <span>@${ev.price}</span>
        </div>`;
      })
      .join("");
  }

  function renderMatrixTable(rows) {
    if (!rows || !rows.length) {
      els.matrixTableWrap.innerHTML = '<div class="empty-hint">暂无指标明细</div>';
      return;
    }
    const cols = Object.keys(rows[0]);
    const head = cols.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
    const body = rows
      .map((r) => `<tr>${cols.map((c) => `<td>${r[c] === null || r[c] === undefined ? "-" : escapeHtml(r[c])}</td>`).join("")}</tr>`)
      .join("");
    els.matrixTableWrap.innerHTML = `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
  }

  function renderMiniChart(containerEl, payload) {
    containerEl.innerHTML = "";
    if (!payload || !payload.candles?.length || !window.LightweightCharts) {
      containerEl.innerHTML = '<div class="empty-hint">暂无数据</div>';
      return;
    }
    const isIntraday = ["1m", "5m", "15m", "30m", "1h", "4h"].includes(payload.interval);
    const mc = LightweightCharts.createChart(containerEl, {
      width: containerEl.clientWidth || 340,
      height: 105,
      layout: { background: { color: "#131a28" }, textColor: "#7f8ea3", fontSize: 9 },
      grid: { vertLines: { color: "#1c2433" }, horzLines: { color: "#1c2433" } },
      timeScale: { borderColor: "#1c2433", timeVisible: isIntraday },
      rightPriceScale: { borderColor: "#1c2433", minimumWidth: 48 },
    });
    state.miniCharts.push(mc);
    const cs = mc.addCandlestickSeries({
      upColor: "#10b981",
      downColor: "#f43f5e",
      borderVisible: false,
      wickUpColor: "#10b981",
      wickDownColor: "#f43f5e",
    });
    cs.setData(payload.candles);
    if (payload.ema20?.length) {
      mc.addLineSeries({ color: "#38bdf8", lineWidth: 1.2, lastValueVisible: false, priceLineVisible: false }).setData(payload.ema20);
    }
    if (payload.line2?.length) {
      mc.addLineSeries({ color: "#facc15", lineWidth: 1.2, lineStyle: 2, lastValueVisible: false, priceLineVisible: false }).setData(payload.line2);
    }
    mc.timeScale().fitContent();
  }

  function renderTerminalBrief(brief) {
    state.briefPayload = brief;
    state.miniCharts.forEach((c) => c.remove());
    state.miniCharts = [];

    const sc = brief.scenario || {};
    const bias = sc.bias || "neutral";
    els.briefSymTitle.textContent = `${brief.symbol} · ${state.interval.toUpperCase()}`;
    els.briefTime.textContent = brief.generated_at || "";
    els.briefBiasPill.textContent = `${sc.direction_label || "中性"} ${sc.confidence || 50}%`;
    els.briefBiasPill.className = `bias-pill ${bias}`;

    els.briefNarrative.textContent = brief.narrative || "";
    els.briefNarrative.className = `brief-narrative ${bias}`;
    els.planStatusTag.textContent = sc.status || "READY";

    const cells = [
      ["预测方向", `${sc.direction_label || "-"} (${sc.confidence || 0}%)`, bias === "bull" ? "pos" : bias === "bear" ? "neg" : ""],
      ["当前价", `${sc.entry ?? "-"}`, ""],
      ["主目标 TP", `${sc.target ?? "-"}`, "pos"],
      ["止损失效 SL", `${sc.stop ?? "-"}`, "neg"],
      ["备用反向位", `${sc.alt_target ?? "-"}`, ""],
      ["ATR(14)", `${sc.atr14 ?? "-"}`, ""],
      ["盈亏比 R:R", `${sc.rr_ratio ?? "-"}R`, ""],
      ["模型模式", `${brief.model_mode || "deterministic"}`, ""],
    ];
    els.planGrid.innerHTML = cells
      .map(([k, v, cls]) => `<div class="plan-cell"><span>${k}</span><strong class="${cls}">${escapeHtml(v)}</strong></div>`)
      .join("");

    // 2 Mini Charts
    const macro = brief.mini_charts?.macro;
    const micro = brief.mini_charts?.micro;
    if (macro) {
      const mSum = macro.summary || {};
      els.miniMacroTitle.textContent = `${macro.interval.toUpperCase()} 大周期结构 (EMA20 / ${macro.line2_label})`;
      els.miniMacroPill.textContent = `${mSum.trend || "-"} ${mSum.score >= 0 ? "+" : ""}${mSum.score ?? 0}`;
      els.miniMacroPill.className = `mini-pill ${mSum.score >= 15 ? "pos" : mSum.score <= -15 ? "neg" : ""}`;
      renderMiniChart(els.miniChartMacro, macro);
    }
    if (micro) {
      const uSum = micro.summary || {};
      els.miniMicroTitle.textContent = `${micro.interval.toUpperCase()} 短周期节奏 (EMA20 / ${micro.line2_label})`;
      els.miniMicroPill.textContent = `${uSum.trend || "-"} ${uSum.score >= 0 ? "+" : ""}${uSum.score ?? 0}`;
      els.miniMicroPill.className = `mini-pill ${uSum.score >= 15 ? "pos" : uSum.score <= -15 ? "neg" : ""}`;
      renderMiniChart(els.miniChartMicro, micro);
    }

    // Key Levels Strip
    const kl = brief.key_levels_strip || {};
    els.levelsStrip.innerHTML = [
      ["1D 200MA", kl.sma200_1d],
      ["1D EMA20", kl.ema20_1d],
      ["4H EMA20", kl.ema20_4h],
      ["1H EMA20", kl.ema20_1h],
      ["ATR14", kl.atr14],
    ]
      .map(([k, v]) => `<span class="level-tag">${k}: <strong>${v ?? "-"}</strong></span>`)
      .join("");

    // 4 Sub-Agent Factor Cards
    els.factorAgentsWrap.innerHTML = (brief.factor_agents || [])
      .map(
        (f) => `
        <div class="factor-card">
          <div class="factor-head">
            <span class="factor-title">${escapeHtml(f.title)}</span>
            <span class="bias-pill ${f.bias}">${escapeHtml(f.bias_label)}</span>
          </div>
          <div class="factor-bar-bg">
            <div class="factor-bar-fill ${f.bias}" style="width:${f.confidence || 50}%;"></div>
          </div>
          <div class="factor-summary">${escapeHtml(f.summary)}</div>
        </div>`
      )
      .join("");
  }

  function safeExternalUrl(value) {
    try {
      const url = new URL(String(value || ""));
      return url.protocol === "http:" || url.protocol === "https:" ? url.href : "";
    } catch (_) {
      return "";
    }
  }

  function relativeTimeHtml(iso) {
    const ts = Date.parse(iso || "");
    if (!Number.isFinite(ts)) return `<span>${escapeHtml(iso || "-")}</span>`;
    const diffMinutes = Math.round((Date.now() - ts) / 60000);
    let relative = `${Math.max(1, Math.round(diffMinutes / 1440))} 天前`;
    if (diffMinutes < 1) relative = "刚刚";
    else if (diffMinutes < 60) relative = `${diffMinutes} 分钟前`;
    else if (diffMinutes < 1440) relative = `${Math.round(diffMinutes / 60)} 小时前`;
    const local = new Date(ts).toLocaleString();
    return `<span title="${escapeHtml(local)}">${relative}</span>`;
  }

  function sentimentTone(value) {
    if (value == null) return "neutral";
    if (Number(value) >= 60) return "bull";
    if (Number(value) <= 40) return "bear";
    return "neutral";
  }

  function updateNewsZhButton() {
    if (!els.newsZhBtn) return;
    const ready = Boolean(state.newsConfig?.llm?.ready);
    els.newsZhBtn.disabled = !ready;
    els.newsZhBtn.title = ready
      ? `使用 ${state.newsConfig?.llm?.display_label || "已配置模型"} 生成中文摘要`
      : "请先在「新闻与舆情」设置中配置可用大模型";
  }

  function applyNewsConfigToForm(cfg) {
    const news = cfg.news || {};
    const social = cfg.social || {};
    const llm = cfg.llm || {};
    const sourceSet = new Set(news.sources || []);
    document.querySelectorAll("[data-news-src]").forEach((cb) => {
      cb.checked = sourceSet.has(cb.dataset.newsSrc);
    });
    if (els.newsFinnhubKey) {
      els.newsFinnhubKey.value = "";
      els.newsFinnhubKey.placeholder = news.finnhub_api_key ? `已配置 ${news.finnhub_api_key}` : "未配置，留空表示不修改";
    }
    if (els.newsSecUa) {
      els.newsSecUa.value = news.sec_user_agent_custom ? news.sec_user_agent : "";
      els.newsSecUa.placeholder = news.sec_user_agent_custom
        ? "留空表示使用默认 UA"
        : "默认 us-stock-dot-kit/0.1 (contact: unset)，建议配置邮箱";
    }
    if (els.newsRadarKey) {
      els.newsRadarKey.value = "";
      els.newsRadarKey.placeholder = news.radar_api_key
        ? `已配置 ${news.radar_api_key}`
        : "未配置，留空表示不修改";
    }
    if (els.newsShujiKey) {
      els.newsShujiKey.value = "";
      els.newsShujiKey.placeholder = news.shuji_api_key ? `已配置 ${news.shuji_api_key}` : "未配置，留空表示不修改";
    }
    if (els.newsShujiMode) els.newsShujiMode.value = news.shuji_mode === "rag" ? "rag" : "sse";
    if (els.newsShujiMaxItems) els.newsShujiMaxItems.value = news.shuji_max_items ?? 12;
    if (els.newsDefaultDays) els.newsDefaultDays.value = news.default_days ?? 7;
    if (els.newsDefaultLimit) els.newsDefaultLimit.value = news.default_limit ?? 30;
    if (els.newsGoogleZh) els.newsGoogleZh.checked = Boolean(news.google_zh);
    if (els.newsRedditId) {
      els.newsRedditId.value = "";
      els.newsRedditId.placeholder = social.reddit_client_id ? `已配置 ${social.reddit_client_id}` : "未配置";
    }
    if (els.newsRedditSecret) {
      els.newsRedditSecret.value = "";
      els.newsRedditSecret.placeholder = social.reddit_client_secret ? "已配置（留空不修改）" : "未配置";
    }
    if (els.newsRedditUa) els.newsRedditUa.value = social.reddit_user_agent || "";
    if (els.newsRedditSubs) els.newsRedditSubs.value = (social.subreddits || []).join(",");
    if (els.newsSocialMinScore) els.newsSocialMinScore.value = social.min_score ?? 2;
    if (els.newsSocialOff) els.newsSocialOff.checked = (social.sources || []).length === 0;
    if (els.newsAutoSummary) els.newsAutoSummary.checked = Boolean(llm.summary_enabled);
    if (els.newsSentimentEngine) els.newsSentimentEngine.value = llm.sentiment_engine || news.sentiment_engine || "lexicon";
    if (els.newsLlmProvider) els.newsLlmProvider.value = llm.provider || "";
    if (els.newsLlmModel) els.newsLlmModel.value = llm.model || "";
    if (els.newsLlmKey) {
      els.newsLlmKey.value = "";
      els.newsLlmKey.placeholder = llm.api_key ? `已配置 ${llm.api_key}` : "留空表示不修改";
    }
    if (els.newsLlmBaseUrl) els.newsLlmBaseUrl.value = llm.base_url || "";
    if (els.newsLlmMaxItems) els.newsLlmMaxItems.value = llm.max_items ?? 20;
    updateNewsZhButton();
  }

  async function loadNewsConfig() {
    try {
      const res = await fetch("/api/news/config");
      if (!res.ok) return;
      const cfg = await res.json();
      state.newsConfig = cfg;
      applyNewsConfigToForm(cfg);
      if (state.newsSub === "social") renderNewsPanel();
    } catch (_) {}
  }

  function newsProviderLabel(provider) {
    return { shuji: "薯鸡" }[provider] || provider || "-";
  }

  function populateNewsSourceFilter() {
    if (!els.newsSourceFilter) return;
    const providers = [...new Set((state.newsPayload?.items || []).map((item) => item.provider).filter(Boolean))].sort();
    const previous = new Set([...els.newsSourceFilter.selectedOptions].map((option) => option.value));
    const keep = previous.size ? previous : new Set(providers);
    els.newsSourceFilter.innerHTML = providers
      .map((provider) => `<option value="${escapeHtml(provider)}"${keep.has(provider) ? " selected" : ""}>${escapeHtml(newsProviderLabel(provider))}</option>`)
      .join("");
  }

  function filteredNewsItems() {
    const items = state.newsPayload?.items || [];
    const byKind = items.filter((item) =>
      state.newsSub === "filings" ? item.kind === "filing" : item.kind !== "filing"
    );
    const selected = new Set([...(els.newsSourceFilter?.selectedOptions || [])].map((option) => option.value));
    const tag = els.newsTagFilter?.value || "";
    return byKind.filter(
      (item) =>
        (!selected.size || selected.has(item.provider)) &&
        (!tag || (item.tags || []).includes(tag))
    );
  }

  function newsSentimentDot(label) {
    const tone = label === "利好" ? "bull" : label === "利空" ? "bear" : label === "中性" ? "neutral" : "unscored";
    return `<span class="sent-dot ${tone}" title="${escapeHtml(label || "未评分")}"></span>`;
  }

  function newsItemHtml(item) {
    const url = safeExternalUrl(item.url);
    const titleText = item.zh_headline || item.headline || "";
    const title = url
      ? `<a class="news-title" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(titleText)}</a>`
      : `<span class="news-title">${escapeHtml(titleText)}</span>`;
    const original = item.zh_headline && item.headline
      ? `<div class="news-orig">${escapeHtml(item.headline)}</div>`
      : "";
    const tags = (item.tags || [])
      .map((tag) => `<span class="news-tag">${escapeHtml(tag)}</span>`)
      .join("");
    const summary = item.summary
      ? `<div class="news-summary collapsed">${escapeHtml(item.summary)}</div>`
      : "";
    return `
      <div class="news-item">
        <div class="news-meta">
          ${relativeTimeHtml(item.published_at)} · ${escapeHtml(item.source || "-")} ·
          <span class="news-provider">${escapeHtml(newsProviderLabel(item.provider))}</span>
          ${newsSentimentDot(item.sentiment_label)}${escapeHtml(item.sentiment_label || "未评分")}
        </div>
        <div class="news-headline">${title}${original}</div>
        <div class="news-tags">${tags}</div>
        ${summary}
      </div>`;
  }

  function renderSocialMetrics() {
    if (!els.newsSocialMetrics) return;
    const visible = state.newsSub === "social";
    els.newsSocialMetrics.classList.toggle("hidden", !visible);
    if (!visible) return;
    const metrics = state.socialPayload?.metrics || {};
    const ratio = metrics.mention_ratio;
    const communities = (metrics.top_communities || [])
      .map((item) => `r/${escapeHtml(item.name)} (${Number(item.count) || 0})`)
      .join("、") || "-";
    els.newsSocialMetrics.innerHTML = `
      <span>24h 提及 <strong>${Number(metrics.mentions_24h) || 0}</strong></span>
      <span>7d 提及 <strong>${Number(metrics.mentions_7d) || 0}</strong></span>
      <span>热度 <strong>${ratio == null ? "样本不足" : `${escapeHtml(ratio)}x`}</strong></span>
      <span>24h 互动 <strong>${Number(metrics.engagement_24h) || 0}</strong></span>
      <span>热门板块 <strong>${communities}</strong></span>`;
  }

  function renderSocialList() {
    if (!els.newsListWrap) return;
    if (state.newsConfig && state.newsConfig.providers?.reddit?.configured === false) {
      els.newsListWrap.innerHTML = `
        <div class="empty-hint">
          Reddit 未配置。请前往「设置 → 新闻与舆情」填写官方 OAuth 应用 Client ID / Secret。
          <button type="button" class="btn btn-ghost btn-sm" data-open-news-settings>去设置</button>
        </div>`;
      return;
    }
    const posts = state.socialPayload?.posts || [];
    if (!posts.length) {
      els.newsListWrap.innerHTML = '<div class="empty-hint">暂无匹配的热帖（Reddit 可能未配置或本周无讨论）。</div>';
      return;
    }
    els.newsListWrap.innerHTML = posts
      .map((post) => {
        const url = safeExternalUrl(post.url);
        const title = url
          ? `<a class="news-title" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(post.title || "")}</a>`
          : `<span class="news-title">${escapeHtml(post.title || "")}</span>`;
        return `
          <div class="news-item">
            <div class="news-meta">
              r/${escapeHtml(post.community || "-")} · 👍${Number(post.likes) || 0} · 💬${Number(post.comments) || 0} ·
              ${relativeTimeHtml(post.created_at)} ${newsSentimentDot(post.sentiment_label)}
            </div>
            <div class="news-headline">${title}</div>
          </div>`;
      })
      .join("");
  }

  function renderNewsSourceStatus() {
    if (!els.newsSourceStatus) return;
    const labels = { ok: "✓", skipped: "未配置", error: "错误", unavailable: "不可用", not_implemented: "后续" };
    const parts = [];
    const sources = state.newsPayload?.meta?.sources || {};
    Object.entries(sources).forEach(([name, meta]) => {
      const status = meta?.status || "error";
      const count = status === "ok" ? `${Number(meta?.count) || 0}` : "";
      const detail = meta?.error || meta?.note || "";
      const hover = detail ? ` title="${escapeHtml(detail)}"` : "";
      parts.push(`<span${hover}>${escapeHtml(newsProviderLabel(name))} ${labels[status] || status}${count}</span>`);
    });
    const socialSources = state.socialPayload?.meta?.sources || {};
    Object.entries(socialSources).forEach(([name, meta]) => {
      if (name === "reddit" && !(state.newsPayload || state.socialPayload)) return;
      const status = meta?.status || "error";
      const count = status === "ok" ? `${Number(meta?.count) || 0}` : "";
      const detail = meta?.error || meta?.note || "";
      const hover = detail ? ` title="${escapeHtml(detail)}"` : "";
      parts.push(`<span${hover}>${escapeHtml(newsProviderLabel(name))} ${labels[status] || status}${count}</span>`);
    });
    els.newsSourceStatus.innerHTML = parts.join(" · ");
  }

  function renderNewsPanel() {
    if (!els.newsListWrap) return;
    const allItems = state.newsPayload?.items || [];
    if (els.newsCountBadge) els.newsCountBadge.textContent = String(allItems.length);
    document.querySelectorAll("[data-news-sub]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.newsSub === state.newsSub);
    });
    if (state.newsSub === "social") {
      renderSocialList();
      renderSocialMetrics();
      renderNewsSourceStatus();
      return;
    }
    renderSocialMetrics();
    if (!state.newsPayload) {
      const message = state.newsAbort
        ? "正在加载新闻与公告..."
        : "新闻与公告未能加载，请点击「刷新」重试。";
      els.newsListWrap.innerHTML = `<div class="empty-hint">${message}</div>`;
      renderNewsSourceStatus();
      return;
    }
    const items = filteredNewsItems();
    if (!items.length) {
      els.newsListWrap.innerHTML = `<div class="empty-hint">${state.newsSub === "filings" ? "暂无公告" : "暂无新闻"}。</div>`;
      renderNewsSourceStatus();
      return;
    }
    els.newsListWrap.innerHTML = items.map(newsItemHtml).join("");
    renderNewsSourceStatus();
  }

  function renderSentimentCard() {
    if (!els.sentSummary) return;
    const index = state.sentimentIndex;
    if (!index) {
      els.sentSummary.textContent = "样本不足";
      els.sentSummary.className = "sent-summary neutral";
      if (els.sentBarNews) {
        els.sentBarNews.style.width = "0%";
        els.sentBarNews.className = "sent-bar-fill neutral";
      }
      if (els.sentBarSocial) {
        els.sentBarSocial.style.width = "0%";
        els.sentBarSocial.className = "sent-bar-fill neutral";
      }
      if (els.sentNewsVal) els.sentNewsVal.textContent = "--";
      if (els.sentSocialVal) els.sentSocialVal.textContent = "--";
      return;
    }
    const value = index.value;
    els.sentSummary.textContent = value == null ? "样本不足" : `${value} / 100 · ${index.label || ""}`;
    els.sentSummary.className = `sent-summary ${sentimentTone(value)}`;
    const applyBar = (element, block, labelElement) => {
      const subValue = block?.value;
      if (element) {
        element.style.width = subValue == null ? "0%" : `${Math.max(0, Math.min(100, subValue))}%`;
        element.className = `sent-bar-fill ${sentimentTone(subValue)}`;
      }
      if (labelElement) {
        labelElement.textContent =
          subValue == null ? `样本不足 · ${Number(block?.count) || 0} 条` : `${subValue} · ${Number(block?.count) || 0} 条`;
      }
    };
    applyBar(els.sentBarNews, index.news, els.sentNewsVal);
    applyBar(els.sentBarSocial, index.social, els.sentSocialVal);
    if (index.social?.mention_ratio != null && els.sentSocialVal) {
      els.sentSocialVal.textContent += ` · ${index.social.mention_ratio}x`;
    }
    if (els.sentDisclaimer) {
      els.sentDisclaimer.textContent = index.disclaimer || "情绪指数仅供参考，不计入技术综合评分，不构成投资建议。";
    }
  }

  function renderNewsBrief() {
    if (!els.newsBriefList) return;
    const items = (state.newsPayload?.items || []).filter((item) => item.kind !== "filing").slice(0, 3);
    if (!items.length) {
      els.newsBriefList.innerHTML = '<div class="empty-hint">暂无要闻</div>';
      return;
    }
    els.newsBriefList.innerHTML = items
      .map((item) => {
        const url = safeExternalUrl(item.url);
        const title = item.zh_headline || item.headline || "";
        return url
          ? `<div class="news-brief-item"><a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(title)}</a></div>`
          : `<div class="news-brief-item"><span>${escapeHtml(title)}</span></div>`;
      })
      .join("");
  }

  async function loadNewsBundle(symbol, options = {}) {
    if (!symbol) return;
    const force = Boolean(options.force);
    const changed = state.newsSymbol !== symbol;
    if (!force && !changed && (state.newsPayload || state.newsAbort)) return;
    state.newsSymbol = symbol;
    if (state.newsAbort) state.newsAbort.abort();
    const controller = new AbortController();
    state.newsAbort = controller;
    if (changed) {
      state.newsPayload = null;
      state.socialPayload = null;
      state.sentimentIndex = null;
      populateNewsSourceFilter();
      renderNewsPanel();
      renderSentimentCard();
      renderNewsBrief();
    }
    if (!changed && !state.newsPayload) renderNewsPanel();
    if (els.newsStatus) els.newsStatus.textContent = "加载新闻与舆情...";
    const params = new URLSearchParams({ symbol });
    if (force) params.set("refresh", "true");
    const query = params.toString();
    const loadOne = async (kind, url) => {
      const res = await fetch(url, { signal: controller.signal });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        if (res.status === 404 && detail.detail === "Not Found") {
          throw new Error("后端未提供该接口，请确认 Web 服务已更新并重启");
        }
        throw new Error(typeof detail.detail === "string" ? detail.detail : `HTTP ${res.status}`);
      }
      return { kind, data: await res.json() };
    };
    const results = await Promise.allSettled([
      loadOne("news", `/api/news?${query}`),
      loadOne("social", `/api/social?${query}`),
      loadOne("sentiment", `/api/sentiment?${query}`),
    ]);
    if (controller.signal.aborted || state.newsSymbol !== symbol) return;
    state.newsAbort = null;
    const errors = [];
    const labels = ["新闻与公告", "Reddit 舆情", "情绪指数"];
    results.forEach((result, index) => {
      if (result.status === "rejected") {
        errors.push(`${labels[index]}：${result.reason?.message || "请求失败"}`);
        return;
      }
      const { kind, data } = result.value;
      if (kind === "news") {
        state.newsPayload = data;
        populateNewsSourceFilter();
      } else if (kind === "social") {
        state.socialPayload = data;
      } else {
        state.sentimentIndex = data.sentiment_index || null;
      }
    });
    renderNewsPanel();
    renderSentimentCard();
    renderNewsBrief();
    if (els.newsStatus) {
      const count = state.newsPayload?.items?.length || 0;
      els.newsStatus.textContent = errors.length
        ? `${errors.length === results.length ? "加载失败" : "部分加载失败"} · ${errors[0]}`
        : `已加载 ${count} 条 · ${state.newsPayload?.meta?.cached ? "缓存" : "实时"}`;
    }
  }

  async function generateNewsSummary() {
    if (!state.newsPayload?.items?.length) {
      if (els.newsStatus) els.newsStatus.textContent = "暂无可摘要的新闻。";
      return;
    }
    els.newsZhBtn.disabled = true;
    if (els.newsStatus) els.newsStatus.textContent = "调用大模型生成中文摘要...";
    try {
      const res = await fetch("/api/news/summarize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ symbol: state.newsSymbol || state.symbol }),
      });
      const out = await res.json().catch(() => ({}));
      if (!res.ok || !out.ok) throw new Error(out.error || out.detail || `HTTP ${res.status}`);
      if (Array.isArray(out.items) && out.items.length) state.newsPayload.items = out.items;
      renderNewsPanel();
      renderNewsBrief();
      if (els.newsStatus) {
        const failed = out.failed ? `，失败 ${out.failed}` : "";
        els.newsStatus.textContent = `中文摘要完成：更新 ${out.updated || 0}，缓存 ${out.cached || 0}${failed} · ${out.model || ""}`;
      }
    } catch (err) {
      if (els.newsStatus) els.newsStatus.textContent = `中文摘要失败：${err.message}`;
    } finally {
      updateNewsZhButton();
    }
  }

  async function saveNewsConfig(event) {
    event.preventDefault();
    const sources = [...document.querySelectorAll("[data-news-src]:checked")].map((cb) => cb.dataset.newsSrc);
    const payload = {
      news_sources: sources.join(","),
      finnhub_api_key: els.newsFinnhubKey.value.trim(),
      sec_user_agent: els.newsSecUa.value.trim(),
      news_default_days: Number(els.newsDefaultDays.value) || 7,
      news_default_limit: Number(els.newsDefaultLimit.value) || 30,
      news_google_zh: els.newsGoogleZh.checked,
      radar_api_key: els.newsRadarKey ? els.newsRadarKey.value.trim() : "",
      shuji_api_key: els.newsShujiKey ? els.newsShujiKey.value.trim() : "",
      shuji_mode: els.newsShujiMode ? els.newsShujiMode.value : "sse",
      shuji_max_items: Number(els.newsShujiMaxItems?.value) || 12,
      social_sources: els.newsSocialOff.checked ? "off" : "reddit",
      reddit_client_id: els.newsRedditId.value.trim(),
      reddit_client_secret: els.newsRedditSecret.value.trim(),
      reddit_user_agent: els.newsRedditUa.value.trim(),
      reddit_subreddits: els.newsRedditSubs.value.trim(),
      social_min_score: Number(els.newsSocialMinScore.value) || 0,
      news_sentiment_engine: els.newsSentimentEngine.value,
      news_llm_summary: els.newsAutoSummary.checked,
      news_llm_provider: els.newsLlmProvider.value,
      news_llm_model: els.newsLlmModel.value.trim(),
      news_llm_api_key: els.newsLlmKey.value.trim(),
      news_llm_base_url: els.newsLlmBaseUrl.value.trim(),
      news_llm_max_items: Number(els.newsLlmMaxItems.value) || 20,
    };
    if (els.newsConfigFeedback) {
      els.newsConfigFeedback.textContent = "保存中...";
      els.newsConfigFeedback.classList.remove("neg", "error");
    }
    try {
      const res = await fetch("/api/news/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const out = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(out.detail || out.error || `HTTP ${res.status}`);
      state.newsConfig = out;
      applyNewsConfigToForm(out);
      if (els.newsConfigFeedback) els.newsConfigFeedback.textContent = "新闻与舆情设置已保存。";
      loadNewsBundle(state.symbol, { force: true });
    } catch (err) {
      if (els.newsConfigFeedback) {
        els.newsConfigFeedback.textContent = `保存失败：${err.message}`;
        els.newsConfigFeedback.classList.add("neg", "error");
      }
    }
  }

  async function testNewsProvider(provider, button) {
    if (!els.newsConfigFeedback) return;
    button.disabled = true;
    els.newsConfigFeedback.textContent = `正在测试 ${provider}...`;
    els.newsConfigFeedback.classList.remove("neg", "error");
    try {
      const res = await fetch("/api/news/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider, symbol: state.symbol || "AAPL" }),
      });
      const out = await res.json().catch(() => ({}));
      if (res.ok && out.ok) {
        els.newsConfigFeedback.textContent = `${provider} 测试成功：${out.message || `${out.count || 0} 条`}`;
      } else {
        els.newsConfigFeedback.textContent = `${provider} 测试失败：${out.message || out.error || out.detail || `HTTP ${res.status}`}`;
        els.newsConfigFeedback.classList.add("neg", "error");
      }
    } catch (err) {
      els.newsConfigFeedback.textContent = `${provider} 测试失败：${err.message}`;
      els.newsConfigFeedback.classList.add("neg", "error");
    } finally {
      button.disabled = false;
    }
  }

  const chartSnapshots = new Map();
  let activeRefresh;

  async function requestPanel(url, signal, timeout) {
    const started = performance.now();
    const controller = new AbortController();
    const cancel = () => controller.abort();
    signal.addEventListener("abort", cancel);
    const timer = setTimeout(cancel, timeout);
    try {
      const res = await fetch(url, { signal: controller.signal });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      return data;
    } catch (err) {
      if (controller.signal.aborted) throw new Error("请求超时");
      throw err;
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", cancel);
      console.debug(url.split("?")[0], Math.round(performance.now() - started), "ms");
    }
  }

  function showChart(chartData) {
    const started = performance.now();
    state.chartPayload = chartData;
    applyDataSourceBadge(chartData);
    const sum = chartData.summary || {};
    const sc = Number(sum.score || 0);
    els.liveTickPrice.textContent = `${sum.close ?? "--"} (${sum.change_pct >= 0 ? "+" : ""}${sum.change_pct ?? 0}%)`;
    els.hudScorePill.textContent = `评分 ${sc >= 0 ? "+" : ""}${sc} · ${sum.trend || ""}`;
    els.hudScorePill.className = `hud-score-pill ${sc >= 15 ? "bull" : sc <= -15 ? "bear" : ""}`;
    els.hudAtrPill.textContent = `ATR ${sum.atr14 ?? "-"}`;
    renderCharts();
    renderDecisionTrack(chartData.events || []);
    renderMatrixTable(chartData.matrix);
    console.debug("图表渲染", Math.round(performance.now() - started), "ms");
  }

  async function refreshAll() {
    activeRefresh?.abort();
    activeRefresh = new AbortController();
    const { signal } = activeRefresh;
    const sym = state.symbol;
    closeKlineStream();
    els.symbolInput.value = sym;
    els.quickTickerSelect.value = [...els.quickTickerSelect.options].some((o) => o.value === sym) ? sym : "NVDA";
    els.btSymbol.value = sym;
    document.querySelectorAll("#interval-pills .pill").forEach((b) => b.classList.toggle("active", b.dataset.interval === state.interval));
    els.chartLoading.textContent = `正在加载 ${sym} · ${state.interval}…`;
    els.chartLoading.classList.remove("hidden");

    let preview = false;
    try {
      const qs = new URLSearchParams({
        symbol: sym,
        include_fundamentals: "false",
        period: state.period,
        interval: state.interval,
        prepost: state.prepost ? "true" : "false",
      });
      const briefQs = new URLSearchParams({
        symbol: sym,
        interval: state.interval,
        prepost: state.prepost ? "true" : "false",
      });
      state.briefPayload = null;
      state.miniCharts.forEach((chart) => chart.remove());
      state.miniCharts = [];
      els.briefSymTitle.textContent = `${sym} · ${state.interval.toUpperCase()}`;
      els.briefBiasPill.className = "bias-pill neutral";
      els.briefBiasPill.textContent = els.planStatusTag.textContent = "研判中";
      els.briefTime.textContent = els.briefNarrative.textContent = "";
      els.planGrid.textContent = els.levelsStrip.textContent = els.factorAgentsWrap.textContent = "";
      els.miniMacroTitle.textContent = els.miniMicroTitle.textContent = "";
      els.miniMacroPill.textContent = els.miniMicroPill.textContent = "--";
      requestPanel(`/api/terminal-brief?${briefQs}`, signal, 45000)
        .then((brief) => {
          if (!signal.aborted) renderTerminalBrief(brief);
        })
        .catch((err) => {
          if (signal.aborted) return;
          els.briefBiasPill.textContent = els.planStatusTag.textContent = "研判不可用";
          els.briefNarrative.textContent = err.message;
        });

      const key = qs.toString();
      const cached = chartSnapshots.get(key);
      if (cached && Date.now() - cached.at < 60000) {
        showChart(cached.data);
        preview = true;
        els.datasourceBtn.textContent += " · 缓存更新中";
        els.chartLoading.classList.add("hidden");
      }
      const chartData = await requestPanel(`/api/chart-data?${key}`, signal, 20000);
      if (signal.aborted) return;
      showChart(chartData);
      els.chartLoading.classList.add("hidden");
      // The live stream mutates candles and volumes in place.
      chartSnapshots.delete(key);
      chartSnapshots.set(key, { at: Date.now(), data: JSON.parse(JSON.stringify(chartData)) });
      if (chartSnapshots.size > 8) chartSnapshots.delete(chartSnapshots.keys().next().value);
      if (
        chartData.source_used === "moomoo" &&
        chartData.realtime_capable &&
        state.dataSourceConfig?.moomoo_kline_stream !== false
      ) {
        state.lastBarTime = null;
        connectKlineStream(sym, state.interval, state.prepost);
      }

    } catch (err) {
      if (signal.aborted) return;
      if (preview) els.datasourceBtn.textContent = "缓存 · 更新失败";
      else els.chartLoading.textContent = `${sym} · ${state.interval} 加载失败：${err.message}`;
      els.hudOhlcv.textContent = `加载失败: ${err.message}`;
    }
    loadNewsBundle(sym);
  }

  // Screener
  async function runScreener() {
    els.scrRunBtn.disabled = true;
    els.scrStatus.textContent = "正在并发扫描美股标的...";
    try {
      const params = new URLSearchParams({
        universe: els.scrUniverse.value,
        strategy: els.scrStrategy.value,
        symbols: els.scrSymbols.value.trim(),
        expr: els.scrExpr.value.trim(),
        top: "30",
      });
      const res = await fetch(`/api/screen?${params.toString()}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      const note = data.note ? ` ${data.note}` : "";
      els.scrStatus.textContent = `扫描 ${data.scanned} 只标的，命中 ${data.matched} 只（点击行切换主图）。${note}`;
      const rows = data.results || [];
      if (!rows.length) {
        els.scrTableWrap.innerHTML = '<div class="empty-hint">无匹配标的。</div>';
        return;
      }
      els.scrTableWrap.innerHTML = `
        <table>
          <thead><tr><th>代码</th><th>现价</th><th>涨跌%</th><th>评分</th><th>趋势</th><th>RSI14</th><th>MACD</th><th>SuperTrend</th><th>量比</th><th>收口</th></tr></thead>
          <tbody>${rows
            .map(
              (r) => `<tr class="clickable-row" data-symbol="${escapeHtml(r.symbol)}">
                <td><strong>${escapeHtml(r.symbol)}</strong></td><td>${r.close}</td>
                <td class="${r.change_pct >= 0 ? "pos" : "neg"}">${r.change_pct >= 0 ? "+" : ""}${r.change_pct}%</td>
                <td class="${r.score >= 15 ? "pos" : r.score <= -15 ? "neg" : ""}">${r.score >= 0 ? "+" : ""}${r.score}</td>
                <td>${escapeHtml(r.trend)}</td><td>${r.rsi14 ?? "-"}</td><td>${escapeHtml(r.macd_status)}</td>
                <td>${escapeHtml(r.supertrend_dir)}</td><td>${r.vol_ratio ?? "-"}</td><td>${r.bb_squeeze ? "Yes" : "No"}</td>
              </tr>`
            )
            .join("")}</tbody>
        </table>`;
    } catch (err) {
      els.scrStatus.textContent = `选股失败: ${err.message}`;
    } finally {
      els.scrRunBtn.disabled = false;
    }
  }

  // Backtest
  async function runBacktest() {
    els.btRunBtn.disabled = true;
    els.btChartWrap.innerHTML = '<div class="empty-hint">正在运行策略回测...</div>';
    try {
      const res = await fetch("/api/backtest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol: els.btSymbol.value.trim().toUpperCase() || state.symbol,
          strategy: els.btStrategy.value,
          period: els.btPeriod.value,
          interval: "1d",
          cash: Number(els.btCash.value) || 10000,
          commission: Number(els.btComm.value) || 0.001,
          optimize: els.btOptimize.checked,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      const m = data.metrics;
      els.btMetricsGrid.innerHTML = [
        ["策略总收益", `${m.return_pct >= 0 ? "+" : ""}${m.return_pct}%`, m.return_pct >= 0 ? "pos" : "neg"],
        ["买入持有", `${m.buy_hold_pct >= 0 ? "+" : ""}${m.buy_hold_pct}%`, ""],
        ["超额收益", `${m.excess_return_pct >= 0 ? "+" : ""}${m.excess_return_pct}%`, m.excess_return_pct >= 0 ? "pos" : "neg"],
        ["最大回撤", `${m.max_drawdown_pct}%`, "neg"],
        ["夏普比率", `${m.sharpe_ratio}`, ""],
        ["胜率 / 盈亏比", `${m.win_rate_pct}% / ${m.profit_factor}`, ""],
        ["交易次数", `${m.trades}`, ""],
        ["期末净值", `$${Number(m.final_equity).toLocaleString()}`, ""],
      ]
        .map(([k, v, cls]) => `<div class="diag-box"><div class="diag-k">${k}</div><div class="diag-v ${cls}">${escapeHtml(v)}</div></div>`)
        .join("");

      const s = data.series;
      if (s && window.Plotly) {
        els.btChartWrap.innerHTML = '<div id="bt-plotly-div" style="width:100%;height:260px;"></div>';
        window.Plotly.newPlot(
          "bt-plotly-div",
          [
            { x: s.dates, y: s.equity, name: `策略 (${data.strategy})`, type: "scatter", line: { color: "#10b981", width: 2 } },
            { x: s.dates, y: s.buy_hold, name: "Buy & Hold", type: "scatter", line: { color: "#7f8ea3", dash: "dash" } },
            { x: s.dates, y: s.drawdown, name: "回撤 %", type: "scatter", fill: "tozeroy", yaxis: "y2", line: { color: "#f43f5e", width: 1 } },
          ],
          {
            template: "plotly_dark",
            paper_bgcolor: "#0c1018",
            plot_bgcolor: "#111622",
            margin: { l: 48, r: 30, t: 26, b: 30 },
            yaxis: { title: "净值 ($)", domain: [0.34, 1] },
            yaxis2: { title: "回撤 %", domain: [0, 0.26] },
            legend: { orientation: "h", y: 1.15 },
          },
          { responsive: true }
        );
      }
    } catch (err) {
      els.btChartWrap.innerHTML = `<div class="empty-hint neg">回测失败: ${escapeHtml(err.message)}</div>`;
    } finally {
      els.btRunBtn.disabled = false;
    }
  }

  // Alerts
  async function loadAlerts() {
    try {
      const res = await fetch("/api/alerts");
      if (!res.ok) return;
      const data = await res.json();
      if (els.alCondition.options.length === 0 && Array.isArray(data.supported_conditions)) {
        els.alCondition.innerHTML = data.supported_conditions.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
      }
      const sched = data.scheduler || {};
      els.alSchedEnabled.checked = Boolean(sched.enabled);
      if (sched.interval_minutes) els.alSchedInterval.value = String(sched.interval_minutes);
      els.alSchedStatus.textContent = sched.last_run_utc ? `上次检查: ${sched.last_run_utc}` : "尚未自动检查";

      const rules = data.config?.rules || [];
      els.alRulesWrap.innerHTML = rules.length
        ? `<table><thead><tr><th>代码</th><th>周期</th><th>条件</th><th>阈值</th><th>操作</th></tr></thead><tbody>${rules
            .map(
              (r) => `<tr><td><strong>${escapeHtml(r.symbol)}</strong></td><td>${escapeHtml(r.interval)}</td><td><code>${escapeHtml(r.condition)}</code></td><td>${r.threshold ?? "-"}</td><td><button type="button" class="btn btn-danger btn-sm del-rule-btn" data-id="${escapeHtml(r.id)}">删</button></td></tr>`
            )
            .join("")}</tbody></table>`
        : '<div class="empty-hint">暂无预警规则</div>';

      const notifs = data.notifications || [];
      state.unreadAlerts = notifs.length;
      els.bellBadge.textContent = String(state.unreadAlerts);
      els.bellBadge.classList.toggle("hidden", state.unreadAlerts === 0);
      els.alNotifsWrap.innerHTML = notifs.length
        ? `<table><thead><tr><th>时间</th><th>代码</th><th>原因</th><th>现价</th></tr></thead><tbody>${notifs
            .map((n) => `<tr><td>${escapeHtml(n.notified_at_utc || "")}</td><td><strong>${escapeHtml(n.symbol)}</strong></td><td>${escapeHtml(n.reason)}</td><td>${n.close ?? "-"}</td></tr>`)
            .join("")}</tbody></table>`
        : '<div class="empty-hint">暂无触发记录</div>';
    } catch (_) {}
  }

  // Moomoo Watchlist
  const SCREENER_UNIVERSES = [
    ["us_top50", "US Top 50"],
    ["mag7", "Mag 7 科技七巨头"],
    ["semis", "半导体芯片"],
    ["etfs", "核心 ETF"],
  ];

  function renderQuickTickerWatchlist(snapshot) {
    const select = els.quickTickerSelect;
    if (!select) return;
    const existing = document.getElementById("quick-watchlist-group");
    if (existing) existing.remove();
    const symbols = Array.isArray(snapshot?.all_symbols) ? snapshot.all_symbols : [];
    if (!symbols.length) return;
    const group = document.createElement("optgroup");
    group.id = "quick-watchlist-group";
    group.label = "Moomoo 自选股";
    for (const symbol of symbols) {
      const option = document.createElement("option");
      option.value = symbol;
      option.textContent = symbol;
      group.appendChild(option);
    }
    select.appendChild(group);
    if ([...select.options].some((option) => option.value === state.symbol)) {
      select.value = state.symbol;
    }
  }

  function groupTypeOf(snapshot, name) {
    return String(snapshot?.groups?.[name]?.group_type || "");
  }

  function isCustomGroupType(type) {
    const low = String(type || "").toLowerCase();
    return low.includes("custom") || low.includes("manual") || low === "1";
  }

  function sortedGroupNames(snapshot) {
    const names = Array.isArray(snapshot?.group_names) ? [...snapshot.group_names] : [];
    return names.sort((a, b) => {
      const ac = isCustomGroupType(groupTypeOf(snapshot, a)) ? 0 : 1;
      const bc = isCustomGroupType(groupTypeOf(snapshot, b)) ? 0 : 1;
      return ac - bc;
    });
  }

  function groupOptionLabel(name, count) {
    return count == null ? name : `${name} (${count})`;
  }

  async function copyWatchlistCodes(text, button) {
    if (!text) return;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error("clipboard unavailable");
      }
    } catch (_) {
      const helper = document.createElement("textarea");
      helper.value = text;
      helper.style.position = "fixed";
      helper.style.opacity = "0";
      document.body.appendChild(helper);
      helper.select();
      try {
        document.execCommand("copy");
      } catch (_) {}
      helper.remove();
    }
    const original = button.textContent;
    button.textContent = "已复制";
    setTimeout(() => {
      button.textContent = original;
    }, 1200);
  }

  function renderScreenerUniverseOptions(snapshot) {
    const select = els.scrUniverse;
    if (!select) return;
    const current = select.value;
    const names = sortedGroupNames(snapshot);
    const custom = names.filter((name) => isCustomGroupType(groupTypeOf(snapshot, name)));
    const system = names.filter(
      (name) =>
        !isCustomGroupType(groupTypeOf(snapshot, name)) &&
        (snapshot?.groups?.[name]?.items?.length || 0) > 0
    );
    let html = [...SCREENER_UNIVERSES, ["watchlist", "我的自选股 (全部)"]]
      .map(([value, label]) => `<option value="${escapeHtml(value)}">${escapeHtml(label)}</option>`)
      .join("");
    if (custom.length) {
      html += `<optgroup label="自定义分组">${custom
        .map(
          (name) =>
            `<option value="${escapeHtml(`watchlist:${name}`)}">${escapeHtml(
              `自选 · ${name}`
            )}</option>`
        )
        .join("")}</optgroup>`;
    }
    if (system.length) {
      html += `<optgroup label="系统分组">${system
        .map(
          (name) =>
            `<option value="${escapeHtml(`watchlist:${name}`)}">${escapeHtml(
              `系统 · ${name}`
            )}</option>`
        )
        .join("")}</optgroup>`;
    }
    select.innerHTML = html;
    if ([...select.options].some((option) => option.value === current)) select.value = current;
  }

  function renderWatchlistGroupSelect(snapshot) {
    const select = els.wlGroupSelect;
    if (!select) return;
    const names = sortedGroupNames(snapshot);
    const active = snapshot?.active_group || "ALL";
    const custom = names.filter((name) => isCustomGroupType(groupTypeOf(snapshot, name)));
    const system = names.filter(
      (name) =>
        !isCustomGroupType(groupTypeOf(snapshot, name)) &&
        (snapshot?.groups?.[name]?.items?.length || 0) > 0
    );
    let html = '<option value="ALL">全部自选股 (ALL)</option>';
    if (custom.length) {
      html += `<optgroup label="自定义分组">${custom
        .map((name) => {
          const count = snapshot?.groups?.[name]?.items?.length || 0;
          return `<option value="${escapeHtml(name)}">${escapeHtml(
            groupOptionLabel(name, count)
          )}</option>`;
        })
        .join("")}</optgroup>`;
    }
    if (system.length) {
      html += `<optgroup label="系统分组">${system
        .map((name) => {
          const count = snapshot?.groups?.[name]?.items?.length || 0;
          return `<option value="${escapeHtml(name)}">${escapeHtml(
            groupOptionLabel(name, count)
          )}</option>`;
        })
        .join("")}</optgroup>`;
    }
    select.innerHTML = html;
    select.value = custom.includes(active) || system.includes(active) ? active : "ALL";
  }

  function renderSymbolTags(symbols, extraClass = "") {
    if (!symbols.length) return '<span class="wl-empty">无</span>';
    return `<div class="wl-symbol-tags">${symbols
      .map(
        (symbol) =>
          `<code class="wl-symbol-tag ${extraClass}">${escapeHtml(symbol)}</code>`
      )
      .join("")}</div>`;
  }

  function renderWatchlistSummary(snapshot) {
    if (!els.wlSyncSummary) return;
    const last = snapshot?.last_sync;
    if (!last || !last.synced_at_utc) {
      state.wlLogExpanded = false;
      els.wlSyncSummary.innerHTML =
        '<div class="wl-summary-bar"><span class="wl-hint">尚未同步 Moomoo 自选股。可点击「↻ 同步 Moomoo」，或在右侧手动导入代码 / CSV。</span></div>';
      return;
    }
    const added = Array.isArray(last.added) ? last.added : [];
    const removed = Array.isArray(last.removed) ? last.removed : [];
    const skipped = last.skipped || {};
    const warnings = Array.isArray(last.warnings) ? last.warnings : [];
    const skippedTotal =
      Number(skipped.non_us || 0) + Number(skipped.non_equity || 0) + Number(skipped.invalid || 0);
    const groupNames = sortedGroupNames(snapshot);
    const customCount = groupNames.filter((name) =>
      isCustomGroupType(groupTypeOf(snapshot, name))
    ).length;
    const symbolCount = Array.isArray(snapshot?.all_symbols) ? snapshot.all_symbols.length : 0;
    const expanded = Boolean(state.wlLogExpanded);
    const toggleLabel = expanded ? "▴ 收起同步日志" : "▾ 展开同步日志";
    const bar = [
      `<span class="wl-source">${escapeHtml(last.source || "moomoo")} · ${escapeHtml(
        last.host || "-"
      )}:${escapeHtml(last.port ?? "-")}</span>`,
      `<span class="wl-time">${escapeHtml(last.synced_at_utc || "")}</span>`,
      `<button type="button" class="wl-badge added" data-wl-log-toggle="1">+${added.length} 新增</button>`,
      `<button type="button" class="wl-badge removed" data-wl-log-toggle="1">-${removed.length} 移除</button>`,
      `<button type="button" class="wl-badge skipped" data-wl-log-toggle="1">跳过 ${skippedTotal}</button>`,
    ];
    if (warnings.length) {
      bar.push(
        `<button type="button" class="wl-badge warn" data-wl-log-toggle="1">⚠ ${warnings.length} 条警告</button>`
      );
    }
    bar.push(
      `<button type="button" class="wl-log-toggle" data-wl-log-toggle="1">${toggleLabel}</button>`
    );

    const groupNameTags = groupNames.length
      ? `<div class="wl-group-name-list">${groupNames
          .map(
            (name) =>
              `<span class="wl-group-name-tag ${
                isCustomGroupType(groupTypeOf(snapshot, name)) ? "custom" : "system"
              }">${escapeHtml(name)}</span>`
          )
          .join("")}</div>`
      : '<span class="wl-empty">无分组</span>';

    const details = `
      <div class="wl-sync-details ${expanded ? "" : "hidden"}">
        <section class="wl-log-section">
          <h5>本次同步分组汇总</h5>
          <div class="wl-log-meta">自定义分组 ${customCount} 个 · 总标的 ${symbolCount} 只</div>
          ${groupNameTags}
        </section>
        <section class="wl-log-section">
          <h5>新增标的 <span class="pos">+${added.length}</span></h5>
          ${renderSymbolTags(added, "added")}
          <button type="button" class="wl-copy-btn btn btn-ghost btn-sm" data-copy="${escapeHtml(
            added.join(",")
          )}" ${added.length ? "" : "disabled"}>复制代码</button>
        </section>
        ${
          removed.length
            ? `<section class="wl-log-section">
                <h5>移除标的 <span class="neg">-${removed.length}</span></h5>
                ${renderSymbolTags(removed, "removed")}
              </section>`
            : ""
        }
        <section class="wl-log-section">
          <h5>跳过明细</h5>
          <div class="wl-skip-grid">
            <span>非美股 <strong>${Number(skipped.non_us || 0)}</strong></span>
            <span>非正股 / 衍生品 <strong>${Number(skipped.non_equity || 0)}</strong></span>
            <span>无效或指数 <strong>${Number(skipped.invalid || 0)}</strong></span>
          </div>
        </section>
        <section class="wl-log-section">
          <h5>警告明细 <span class="${warnings.length ? "warn-text" : ""}">${warnings.length}</span></h5>
          ${
            warnings.length
              ? `<ul class="wl-warning-list">${warnings
                  .map((warning) => `<li>${escapeHtml(warning)}</li>`)
                  .join("")}</ul>`
              : '<span class="wl-empty">无警告</span>'
          }
        </section>
      </div>`;

    els.wlSyncSummary.innerHTML = `<div class="wl-summary-bar">${bar.join("")}</div>${details}`;
  }

  function renderWatchlistTable(snapshot) {
    if (!els.wlTableWrap) return;
    const selected = els.wlGroupSelect?.value || "ALL";
    const groups = snapshot?.groups || {};
    const names =
      selected === "ALL"
        ? sortedGroupNames(snapshot)
        : sortedGroupNames(snapshot).filter((name) => name === selected);
    const rowMap = new Map();
    for (const name of names) {
      const items = Array.isArray(groups[name]?.items) ? groups[name].items : [];
      for (const item of items) {
        const symbol = String(item.symbol || "").toUpperCase();
        if (!symbol) continue;
        if (!rowMap.has(symbol)) {
          rowMap.set(symbol, { ...item, group_names: [] });
        }
        const row = rowMap.get(symbol);
        if (!row.group_names.includes(name)) row.group_names.push(name);
      }
    }
    const rows = [...rowMap.values()];
    if (!rows.length) {
      const hint = snapshot?.all_symbols?.length
        ? "该分组暂无标的。"
        : "本地自选股为空。点击「↻ 同步 Moomoo」，或在右侧手动导入代码。";
      els.wlTableWrap.innerHTML = `<div class="empty-hint">${escapeHtml(hint)}</div>`;
      return;
    }
    els.wlTableWrap.innerHTML = `
      <table>
        <thead><tr><th>代码</th><th>名称</th><th>分组</th><th>市场 / 类型</th></tr></thead>
        <tbody>${rows
          .map((item) => {
            const groupTags = item.group_names
              .map(
                (name) =>
                  `<button type="button" class="wl-group-tag ${
                    isCustomGroupType(groupTypeOf(snapshot, name)) ? "custom" : "system"
                  }" data-group-name="${escapeHtml(name)}" title="切换到 ${escapeHtml(
                    name
                  )} 分组">${escapeHtml(name)}</button>`
              )
              .join("");
            return `<tr class="clickable-row" data-symbol="${escapeHtml(item.symbol)}">
              <td><strong>${escapeHtml(item.symbol)}</strong></td>
              <td>${escapeHtml(item.name || "-")}</td>
              <td class="wl-group-cell">${groupTags}</td>
              <td>${escapeHtml(item.market || "-")} / ${escapeHtml(item.stock_type || "-")}</td>
            </tr>`;
          })
          .join("")}</tbody>
      </table>`;
  }

  function formatSchedulerTime(iso) {
    if (!iso) return "";
    const value = new Date(iso);
    if (Number.isNaN(value.getTime())) return String(iso);
    return value.toLocaleString("zh-CN", { hour12: false });
  }

  function renderWatchlistScheduler(sched) {
    if (!sched) {
      if (els.wlSchedStatus) {
        els.wlSchedStatus.className = "tool-status-inline wl-sched-status";
        els.wlSchedStatus.textContent = "定时同步状态未知";
      }
      return;
    }
    const enabled = Boolean(sched.enabled);
    const interval = Number(sched.interval_minutes) || 15;
    if (els.wlSchedEnabled) els.wlSchedEnabled.checked = enabled;
    if (els.wlSchedInterval) {
      const hasOption = [...els.wlSchedInterval.options].some(
        (option) => Number(option.value) === interval
      );
      if (hasOption) els.wlSchedInterval.value = String(interval);
    }
    if (!els.wlSchedStatus) return;
    let text = "";
    let tone = "";
    if (!enabled) {
      text = "定时同步已关闭";
    } else {
      text = `自动同步每 ${interval} 分钟`;
      if (sched.next_run_utc) {
        text += ` · 下次 ${formatSchedulerTime(sched.next_run_utc)}`;
      }
      if (sched.last_status === "skipped") {
        tone = "skipped";
        text += ` · 已跳过${sched.last_error ? `：${sched.last_error}` : ""}`;
      } else if (sched.last_status === "error") {
        tone = "error";
        text += ` · 异常${sched.last_error ? `：${sched.last_error}` : ""}`;
      } else if (sched.last_status === "ok") {
        tone = "ok";
        if (sched.last_run_utc) {
          text += ` · 最近 ${formatSchedulerTime(sched.last_run_utc)}`;
        }
      }
    }
    els.wlSchedStatus.className = `tool-status-inline wl-sched-status${tone ? ` ${tone}` : ""}`;
    els.wlSchedStatus.textContent = text;
  }

  async function updateWatchlistScheduler() {
    const enabled = Boolean(els.wlSchedEnabled?.checked);
    const interval = Number(els.wlSchedInterval?.value || 15);
    try {
      const res = await fetch("/api/watchlist/scheduler", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled, interval_minutes: interval }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderWatchlistScheduler(data);
    } catch (err) {
      const sched = state.watchlist?.scheduler;
      if (sched) {
        if (els.wlSchedEnabled) els.wlSchedEnabled.checked = Boolean(sched.enabled);
        if (els.wlSchedInterval) {
          const intervalValue = Number(sched.interval_minutes) || 15;
          const hasOption = [...els.wlSchedInterval.options].some(
            (option) => Number(option.value) === intervalValue
          );
          if (hasOption) els.wlSchedInterval.value = String(intervalValue);
        }
      }
      if (els.wlSchedStatus) {
        els.wlSchedStatus.className = "tool-status-inline wl-sched-status error";
        els.wlSchedStatus.textContent = `更新定时同步失败: ${err.message}`;
      }
    }
  }

  function renderWatchlist(snapshot) {
    state.watchlist = snapshot || null;
    const count = Array.isArray(snapshot?.all_symbols) ? snapshot.all_symbols.length : 0;
    if (els.watchlistCountBadge) els.watchlistCountBadge.textContent = String(count);
    renderWatchlistGroupSelect(snapshot);
    renderWatchlistSummary(snapshot);
    renderWatchlistTable(snapshot);
    renderQuickTickerWatchlist(snapshot);
    renderScreenerUniverseOptions(snapshot);
    renderWatchlistScheduler(snapshot?.scheduler);
  }

  let watchlistRequest;
  async function loadWatchlist() {
    watchlistRequest?.abort();
    watchlistRequest = new AbortController();
    const { signal } = watchlistRequest;
    try {
      const snapshot = await requestPanel("/api/watchlist", signal, 15000);
      if (!signal.aborted) renderWatchlist(snapshot);
    } catch (err) {
      if (!signal.aborted) console.warn("自选股刷新失败", err);
    }
  }

  function clearWlSyncPolling() {
    if (state.wlSyncPollTimer) {
      clearInterval(state.wlSyncPollTimer);
      state.wlSyncPollTimer = null;
    }
  }

  function formatWlSyncProgress(progress) {
    if (!progress) return "";
    if (Number(progress.wait_seconds || 0) > 0) {
      const group = progress.current_group ? ` (${progress.current_group})` : "";
      return `同步分组 ${progress.current || 0}/${progress.total || 0}${group} · 限频冷却等待 ${
        progress.wait_seconds
      }s...`;
    }
    return progress.message || "正在同步自选股...";
  }

  async function pollWlSyncProgress() {
    try {
      const res = await fetch("/api/watchlist/sync/progress");
      if (!res.ok) return;
      const progress = await res.json();
      if (state.wlSyncWaitingForBusy && progress.running === false) {
        state.wlSyncWaitingForBusy = false;
        clearWlSyncPolling();
        await loadWatchlist();
        return;
      }
      const text = formatWlSyncProgress(progress);
      if (text) {
        if (els.wlStatus) els.wlStatus.textContent = text;
        setMoomooFeedback(text);
      }
    } catch (_) {}
  }

  function startWlSyncPolling() {
    clearWlSyncPolling();
    state.wlSyncPollTimer = setInterval(pollWlSyncProgress, 1000);
    pollWlSyncProgress();
  }

  async function syncWatchlist() {
    if (!els.wlSyncBtn) return;
    els.wlSyncBtn.disabled = true;
    state.wlSyncWaitingForBusy = false;
    if (els.wlStatus) els.wlStatus.textContent = "正在连接 Moomoo OpenD 拉取自选股...";
    startWlSyncPolling();
    let keepPolling = false;
    try {
      const res = await fetch("/api/watchlist/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ replace: true }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 409) {
        const message = data.detail || "自选股正在同步中，请稍候完成再试。";
        keepPolling = true;
        state.wlSyncWaitingForBusy = true;
        if (els.wlStatus) els.wlStatus.textContent = message;
        setMoomooFeedback(message, true);
        setTimeout(clearWlSyncPolling, 120000);
        return;
      }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      state.wlLogExpanded = false;
      renderWatchlist(data.snapshot);
      const added = data.sync?.added?.length || 0;
      const removed = data.sync?.removed?.length || 0;
      if (els.wlStatus) els.wlStatus.textContent = `同步完成 · 新增 ${added} / 移除 ${removed}`;
      setMoomooFeedback(`同步完成 · 新增 ${added} / 移除 ${removed}`);
    } catch (err) {
      if (els.wlStatus) els.wlStatus.textContent = `同步失败: ${err.message}`;
      setMoomooFeedback(`同步失败: ${err.message}`, true);
    } finally {
      if (!keepPolling) {
        clearWlSyncPolling();
        state.wlSyncWaitingForBusy = false;
      }
      els.wlSyncBtn.disabled = false;
    }
  }

  async function importWatchlist() {
    if (!els.wlImportBtn) return;
    const text = els.wlImportText.value.trim();
    if (!text) {
      els.wlImportFeedback.textContent = "请先粘贴股票代码或 CSV 内容。";
      els.wlImportFeedback.classList.add("error");
      return;
    }
    els.wlImportBtn.disabled = true;
    els.wlImportFeedback.classList.remove("error");
    els.wlImportFeedback.textContent = "正在导入...";
    try {
      const res = await fetch("/api/watchlist/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          group_name: els.wlImportGroup.value.trim(),
          text,
          replace: els.wlImportReplace.checked,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderWatchlist(data);
      els.wlImportFeedback.textContent = `已导入 · 当前共 ${data.counts?.symbols ?? 0} 只自选股。`;
      if (els.wlStatus) els.wlStatus.textContent = "手动导入完成";
    } catch (err) {
      els.wlImportFeedback.textContent = `导入失败: ${err.message}`;
      els.wlImportFeedback.classList.add("error");
    } finally {
      els.wlImportBtn.disabled = false;
    }
  }

  async function refreshWatchlistGroup() {
    const group = els.wlGroupSelect?.value || "ALL";
    try {
      const res = await fetch("/api/watchlist/active-group", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ group_name: group }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderWatchlist(data);
    } catch (err) {
      if (els.wlStatus) els.wlStatus.textContent = `切换分组失败: ${err.message}`;
      loadWatchlist();
    }
  }

  // Moomoo OpenD wizard
  function setOpendLamp(element, stateName) {
    if (element) element.className = `opend-lamp ${stateName}`;
  }

  function setMoomooFeedback(message, isError = false) {
    if (!els.mmsFeedback) return;
    els.mmsFeedback.textContent = message || "";
    els.mmsFeedback.classList.toggle("error", Boolean(isError));
  }

  function renderSdkStatus(installed, errorMessage = "") {
    if (!els.mmsSdkStatus) return;
    const names = Object.keys(installed || {}).filter((name) => installed[name]);
    if (errorMessage) {
      setOpendLamp(els.mmsLampSdk, "error");
      els.mmsSdkStatus.textContent = `检测失败: ${errorMessage}`;
      els.mmsSdkStatus.classList.add("error");
      els.mmsInstallSdkBtn?.classList.remove("hidden");
      return;
    }
    els.mmsSdkStatus.classList.remove("error");
    if (names.length) {
      setOpendLamp(els.mmsLampSdk, "ok");
      els.mmsSdkStatus.textContent = `已安装 ${names.join(" / ")}`;
      els.mmsInstallSdkBtn?.classList.add("hidden");
    } else {
      setOpendLamp(els.mmsLampSdk, "bad");
      els.mmsSdkStatus.textContent = "未安装 moomoo-api（点击右侧一键安装）";
      els.mmsInstallSdkBtn?.classList.remove("hidden");
    }
  }

  function updateSelectedBinaryPath() {
    const option = els.mmsBinarySelect?.selectedOptions?.[0];
    const value = option?.value || "";
    if (els.mmsBinaryPath) els.mmsBinaryPath.textContent = value || "未选择 OpenD 可执行文件";
    if (value && els.mmsOpndPath && !els.mmsOpndPath.value.trim()) {
      els.mmsOpndPath.value = value;
    }
  }

  function renderOpendBinaries(binaries, preferredPath = "") {
    const list = Array.isArray(binaries) ? binaries : [];
    if (!list.length) {
      setOpendLamp(els.mmsLampBinary, "bad");
      if (els.mmsBinarySelect) {
        els.mmsBinarySelect.innerHTML = '<option value="">未找到 OpenD 可执行文件</option>';
      }
      if (els.mmsBinaryPath) {
        els.mmsBinaryPath.textContent = "未找到 OpenD。可在高级设置填写路径，或先下载 Moomoo OpenD。";
      }
      return;
    }
    setOpendLamp(els.mmsLampBinary, "ok");
    const current = preferredPath || els.mmsBinarySelect?.value || "";
    els.mmsBinarySelect.innerHTML = list
      .map((item) => {
        const modeLabel = String(item.mode || "").toUpperCase() || "OPEND";
        return `<option value="${escapeHtml(item.path)}" data-mode="${escapeHtml(item.mode)}">${escapeHtml(
          modeLabel
        )} · ${escapeHtml(item.name)}</option>`;
      })
      .join("");
    const hasCurrent = [...els.mmsBinarySelect.options].some((option) => option.value === current);
    els.mmsBinarySelect.value = hasCurrent ? current : list[0].path;
    updateSelectedBinaryPath();
  }

  function renderOpendStatus(status) {
    if (!status) return;
    state.opendStatus = status;
    renderSdkStatus(status.sdk_installed || {}, status.sdk_error || "");
    renderOpendBinaries(
      status.detected_binaries,
      status.active_binary || els.mmsOpndPath?.value.trim() || ""
    );
    if (status.tcp_ready) {
      setOpendLamp(els.mmsLampGateway, "ok");
      els.mmsGatewayStatus.textContent = `在线 🟢 · ${status.host}:${status.port}`;
      els.mmsStartHint.textContent = status.has_login_cache
        ? "网关在线，且检测到本地登录缓存。现在可以测试连接并同步自选股。"
        : "网关在线。现在可以测试连接并同步自选股。";
    } else if (status.managed_running) {
      setOpendLamp(els.mmsLampGateway, "warn");
      els.mmsGatewayStatus.textContent = `进程已启动 (PID ${status.managed_pid})，等待登录/监听 ${status.host}:${status.port}`;
      els.mmsStartHint.textContent =
        "OpenD 已在后台启动。请在桌面 OpenD 窗口完成扫码/登录，本页会自动轮询网关状态。";
    } else {
      setOpendLamp(els.mmsLampGateway, "bad");
      els.mmsGatewayStatus.textContent = `未启动 🔴 · ${status.host}:${status.port}`;
      els.mmsStartHint.textContent =
        "未检测到运行中的网关。启动 GUI 后请在桌面 OpenD 窗口完成扫码/登录，本页会自动轮询 90 秒。";
    }
    els.mmsStartBtn.disabled = Boolean(status.tcp_ready || status.managed_running);
    els.mmsStopBtn.disabled = !status.managed_running;
    const logs = Array.isArray(status.log_tail) ? status.log_tail : [];
    els.mmsLog.textContent = logs.length ? logs.join("\n") : "暂无日志。";
  }

  function applyMoomooStatus(cfg) {
    state.moomooConfig = cfg;
    if (!cfg) return;
    els.mmsSdk.value = cfg.sdk || "moomoo";
    els.mmsHost.value = cfg.host || "127.0.0.1";
    els.mmsPort.value = cfg.port || 11111;
    els.mmsGroups.value =
      cfg.groups_text || (Array.isArray(cfg.groups) ? cfg.groups.join(", ") : "");
    els.mmsUsOnly.checked = Boolean(cfg.us_only);
    els.mmsEquitiesOnly.checked = Boolean(cfg.equities_only);
    els.mmsIncludeSystemGroups.checked = Boolean(cfg.include_system_groups);
    state.moomooGroupsDefault = !String(els.mmsGroups.value || "").trim();
    els.mmsOpndMode.value = cfg.opend_mode || "gui";
    els.mmsOpndPath.value = cfg.opend_path || "";
    if (
      cfg.opend_path &&
      [...els.mmsBinarySelect.options].some((option) => option.value === cfg.opend_path)
    ) {
      els.mmsBinarySelect.value = cfg.opend_path;
      updateSelectedBinaryPath();
    }
    renderSdkStatus(cfg.sdk_installed || {}, "");
  }

  async function loadMoomooConfig() {
    try {
      const res = await fetch("/api/moomoo/config");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      applyMoomooStatus(data);
    } catch (err) {
      renderSdkStatus({}, err.message);
      setMoomooFeedback(`配置加载失败: ${err.message}`, true);
    }
  }

  async function loadMoomooOpEndStatus() {
    try {
      const res = await fetch("/api/moomoo/opend/status");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderOpendStatus(data);
      return data;
    } catch (err) {
      renderSdkStatus({}, err.message);
      setOpendLamp(els.mmsLampBinary, "error");
      if (els.mmsBinarySelect) {
        els.mmsBinarySelect.innerHTML = '<option value="">状态读取失败</option>';
      }
      setOpendLamp(els.mmsLampGateway, "error");
      els.mmsGatewayStatus.textContent = `状态读取失败: ${err.message}`;
      setMoomooFeedback(`OpenD 状态读取失败: ${err.message}`, true);
      return null;
    }
  }

  function clearOpendPoll() {
    if (state.opendPollTimer) {
      clearInterval(state.opendPollTimer);
      state.opendPollTimer = null;
    }
    state.opendPollDeadline = 0;
  }

  async function pollOpendOnce() {
    if (state.opendPollBusy) return;
    state.opendPollBusy = true;
    try {
      if (Date.now() > state.opendPollDeadline) {
        clearOpendPoll();
        setMoomooFeedback(
          "等待 OpenD 网关超时（90 秒）。请在桌面窗口完成登录，或展开高级设置查看运行日志。",
          true
        );
        return;
      }
      const status = await loadMoomooOpEndStatus();
      if (status?.tcp_ready) {
        clearOpendPoll();
        setMoomooFeedback("OpenD 网关已在线，正在自动刷新自选分组...");
        await testMoomooConnection({ quiet: true });
      }
    } finally {
      state.opendPollBusy = false;
    }
  }

  function startOpendPoll() {
    clearOpendPoll();
    state.opendPollDeadline = Date.now() + 90000;
    state.opendPollTimer = setInterval(pollOpendOnce, 2000);
    pollOpendOnce();
  }

  function parseGroupSelection() {
    return new Set(
      String(els.mmsGroups?.value || "")
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean)
    );
  }

  function updateGroupSelectionSummary() {
    if (!els.mmsGroupsWrap) return;
    const boxes = [...els.mmsGroupsWrap.querySelectorAll("input[data-group-name]")];
    if (!boxes.length) return;
    const checked = boxes.filter((box) => box.checked);
    const defaultMode =
      state.moomooGroupsDefault && !String(els.mmsGroups?.value || "").trim();
    if (defaultMode) {
      els.mmsGroupStatus.textContent =
        "留空 = 自动同步全部自定义分组 + 美股兜底系统分组（大幅减少限频等待）。";
    } else {
      const customCount = checked.filter(
        (box) => box.closest(".opend-group-chip")?.classList.contains("custom")
      ).length;
      els.mmsGroupStatus.textContent = `已选择 ${checked.length} 个分组（自定义 ${customCount} / 系统 ${
        checked.length - customCount
      }）。`;
    }
    boxes.forEach((box) => box.closest(".opend-group-chip")?.classList.toggle("active", box.checked));
  }

  function renderMoomooGroups(groups) {
    if (!els.mmsGroupsWrap) return;
    const list = Array.isArray(groups) ? groups : [];
    state.moomooGroups = list;
    if (!list.length) {
      els.mmsGroupsWrap.innerHTML = '<span class="opend-hint">暂无分组数据，请先测试连接。</span>';
      els.mmsGroupStatus.textContent = "连接成功后自动加载分组。";
      return;
    }
    const selected = parseGroupSelection();
    const defaultMode = selected.size === 0;
    state.moomooGroupsDefault = defaultMode;
    const customGroups = list.filter((group) => isCustomGroupType(group.group_type));
    const systemGroups = list.filter((group) => !isCustomGroupType(group.group_type));
    const defaultChecked = new Set(
      customGroups.map((group) => String(group.group_name || "")).filter(Boolean)
    );
    if (defaultMode) {
      const fallback = ["美股", "us", "全部"].map((name) => name.toLowerCase());
      let fallbackGroup = null;
      for (const wanted of fallback) {
        fallbackGroup = systemGroups.find(
          (group) => String(group.group_name || "").trim().toLowerCase() === wanted
        );
        if (fallbackGroup) break;
      }
      if (fallbackGroup) {
        defaultChecked.add(String(fallbackGroup.group_name || ""));
      }
    }

    const renderChip = (group) => {
      const name = String(group.group_name || "");
      const type = String(group.group_type || "");
      const isCustom = isCustomGroupType(type);
      const checked = defaultMode
        ? defaultChecked.has(name)
        : selected.has(name) || selected.has(name.trim());
      return `<label class="opend-group-chip ${checked ? "active" : ""} ${
        isCustom ? "custom" : "system"
      }" title="${escapeHtml(type || "-")}">
        <input type="checkbox" data-group-name="${escapeHtml(name)}" ${
          checked ? "checked" : ""
        } />
        <span>${escapeHtml(name)}</span>
        <em>${isCustom ? "自定义" : "系统"}</em>
      </label>`;
    };

    els.mmsGroupsWrap.innerHTML = `
      <div class="opend-group-section">
        <div class="opend-group-section-head"><strong>我的自定义分组</strong><span>${customGroups.length}</span></div>
        <div class="opend-group-chip-list">${
          customGroups.length
            ? customGroups.map(renderChip).join("")
            : '<span class="opend-hint">暂无自定义分组</span>'
        }</div>
      </div>
      <div class="opend-group-section">
        <div class="opend-group-section-head"><strong>系统分组</strong><span>${systemGroups.length}</span></div>
        <div class="opend-group-chip-list">${
          systemGroups.length
            ? systemGroups.map(renderChip).join("")
            : '<span class="opend-hint">暂无系统分组</span>'
        }</div>
      </div>`;
    updateGroupSelectionSummary();
  }

  function syncGroupSelectionToInput() {
    if (!els.mmsGroupsWrap) return;
    const boxes = [...els.mmsGroupsWrap.querySelectorAll("input[data-group-name]")];
    if (!boxes.length) return;
    const checked = boxes.filter((box) => box.checked).map((box) => box.dataset.groupName).filter(Boolean);
    if (!checked.length) {
      els.mmsGroups.value = "";
      state.moomooGroupsDefault = true;
      renderMoomooGroups(state.moomooGroups);
      scheduleMoomooConfigSave();
      return;
    }
    state.moomooGroupsDefault = false;
    els.mmsGroups.value = checked.join(",");
    updateGroupSelectionSummary();
    scheduleMoomooConfigSave();
  }

  function scheduleMoomooConfigSave() {
    if (!state.moomooConfig) return;
    if (state.moomooSaveTimer) clearTimeout(state.moomooSaveTimer);
    state.moomooSaveTimer = setTimeout(() => {
      state.moomooSaveTimer = null;
      saveMoomooConfig({ quiet: true });
    }, 450);
  }

  function moomooFormPayload() {
    return {
      host: els.mmsHost.value.trim() || "127.0.0.1",
      port: Number(els.mmsPort.value) || 11111,
      sdk: els.mmsSdk.value,
      groups: els.mmsGroups.value.trim(),
      us_only: els.mmsUsOnly.checked,
      equities_only: els.mmsEquitiesOnly.checked,
      include_system_groups: els.mmsIncludeSystemGroups.checked,
      opend_path: els.mmsOpndPath.value.trim(),
      opend_mode: els.mmsOpndMode.value,
    };
  }

  async function saveMoomooConfig({ syncAfter = false, quiet = false } = {}) {
    if (!quiet) {
      setMoomooFeedback("保存中...");
    }
    try {
      const res = await fetch("/api/moomoo/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(moomooFormPayload()),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      applyMoomooStatus(data);
      if (!quiet) {
        setMoomooFeedback("Moomoo OpenD 配置已保存。");
        await loadMoomooOpEndStatus();
      }
      if (syncAfter) {
        await syncWatchlist();
        closeSettingsModal();
        switchDockTab("watchlist");
      }
    } catch (err) {
      setMoomooFeedback(`保存失败: ${err.message}`, true);
    }
  }

  async function testMoomooConnection({ quiet = false } = {}) {
    els.mmsTestBtn.disabled = true;
    if (!quiet) {
      setMoomooFeedback("正在测试 OpenD 连接...");
    }
    try {
      const res = await fetch("/api/moomoo/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(moomooFormPayload()),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      if (data.ok) {
        renderMoomooGroups(data.groups || []);
        const groups = data.groups || [];
        setMoomooFeedback(
          `连接成功 · SDK ${data.sdk_used || "-"} · ${data.latency_ms} ms · 已加载 ${groups.length} 个分组。`
        );
      } else {
        setMoomooFeedback(`连接失败: ${data.error || "未知错误"}`, true);
      }
    } catch (err) {
      setMoomooFeedback(`连接失败: ${err.message}`, true);
    } finally {
      els.mmsTestBtn.disabled = false;
    }
  }

  async function startMoomooOpEnd() {
    const selected = els.mmsBinarySelect?.selectedOptions?.[0];
    const binaryPath = els.mmsOpndPath.value.trim() || els.mmsBinarySelect?.value || "";
    const mode =
      els.mmsOpndMode.value && els.mmsOpndMode.value !== "auto"
        ? els.mmsOpndMode.value
        : selected?.dataset.mode || "auto";
    els.mmsStartBtn.disabled = true;
    setMoomooFeedback("正在启动 Moomoo OpenD...");
    try {
      const res = await fetch("/api/moomoo/opend/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          binary_path: binaryPath,
          mode,
          host: els.mmsHost.value.trim() || "127.0.0.1",
          port: Number(els.mmsPort.value) || 11111,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderOpendStatus(data);
      if (data.binary_path) els.mmsOpndPath.value = data.binary_path;
      if (!data.ok) {
        setMoomooFeedback(`启动失败: ${data.error || "未知错误"}`, true);
        return;
      }
      setMoomooFeedback(data.message || "OpenD 启动命令已发出。");
      if (!data.tcp_ready) {
        startOpendPoll();
      } else {
        await testMoomooConnection({ quiet: true });
      }
    } catch (err) {
      setMoomooFeedback(`启动失败: ${err.message}`, true);
      await loadMoomooOpEndStatus();
    }
  }

  async function stopMoomooOpEnd() {
    clearOpendPoll();
    els.mmsStopBtn.disabled = true;
    setMoomooFeedback("正在停止受管 OpenD 进程...");
    try {
      const res = await fetch("/api/moomoo/opend/stop", { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderOpendStatus(data);
      setMoomooFeedback(data.ok ? data.message || "OpenD 已停止。" : data.error || "停止失败。", !data.ok);
    } catch (err) {
      setMoomooFeedback(`停止失败: ${err.message}`, true);
      await loadMoomooOpEndStatus();
    }
  }

  async function installMoomooSdk() {
    els.mmsInstallSdkBtn.disabled = true;
    setMoomooFeedback("正在安装 moomoo-api，可能需要 1-2 分钟...");
    try {
      const res = await fetch("/api/moomoo/install-sdk", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sdk: "moomoo" }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      renderSdkStatus(data.sdk_installed || {}, "");
      if (data.ok) {
        setMoomooFeedback("moomoo-api 安装成功，已自动刷新 SDK 状态。");
        await loadMoomooConfig();
      } else {
        const tail = String(data.output || "").split("\n").slice(-4).join(" | ");
        setMoomooFeedback(`安装失败: ${data.error || "未知错误"}${tail ? ` · ${tail}` : ""}`, true);
      }
    } catch (err) {
      setMoomooFeedback(`安装失败: ${err.message}`, true);
    } finally {
      els.mmsInstallSdkBtn.disabled = false;
    }
  }

  // LLM & DataSource Settings
  function localModelMeta(provider, modelId) {
    const key = `${provider}:${els.cfgCliPath.value.trim()}`;
    const data = state.localModelsCache[key];
    const models = Array.isArray(data?.models) ? data.models : [];
    return models.find((m) => m?.id === modelId) || null;
  }

  function renderEffortOptions(efforts) {
    const select = els.cfgEffort;
    if (!select) return;
    const allowed = Array.isArray(efforts) && efforts.length
      ? EFFORT_OPTIONS.filter(([value]) => efforts.includes(value))
      : EFFORT_OPTIONS;
    const options = allowed.length ? allowed : EFFORT_OPTIONS;
    const current = select.value;
    select.innerHTML = options.map(([value, label]) => `<option value="${value}">${label}</option>`).join("");
    const values = options.map(([value]) => value);
    select.value = values.includes(current) ? current : values.includes("medium") ? "medium" : values[0];
  }

  function syncEffortField(provider, modelMeta) {
    const isCodex = provider === "codex";
    const isAntigravity = provider === "antigravity";
    els.cfgEffortRow.classList.toggle("hidden", !isCodex);
    els.cfgEffortHint.classList.toggle("hidden", !isAntigravity);
    if (isAntigravity) {
      els.cfgEffortHint.textContent = "Antigravity 的思考等级由所选模型型号决定，无需单独设置推理强度";
    }
    if (isCodex) renderEffortOptions(modelMeta?.efforts);
  }

  function populateLocalModelSelect(provider, cliPath) {
    const select = els.cfgLocalModelSelect;
    if (!select) return;
    const key = `${provider}:${cliPath || ""}`;
    const data = state.localModelsCache[key];
    const models = Array.isArray(data?.models) ? data.models : [];
    const currentModel = els.cfgModel.value.trim();

    select.innerHTML = "";
    const defaultOpt = document.createElement("option");
    defaultOpt.value = "";
    defaultOpt.textContent = "使用 CLI 内置默认模型";
    select.appendChild(defaultOpt);

    if (state.localModelsLoading && !data) {
      const loadingOpt = document.createElement("option");
      loadingOpt.value = "__loading__";
      loadingOpt.disabled = true;
      loadingOpt.textContent = "正在读取本机可用模型...";
      select.appendChild(loadingOpt);
      if (currentModel && !state.localModelCustomMode) {
        const currentOpt = document.createElement("option");
        currentOpt.value = currentModel;
        currentOpt.textContent = currentModel;
        select.appendChild(currentOpt);
      }
    } else if (data?.error && models.length === 0) {
      const errOpt = document.createElement("option");
      errOpt.value = "__error__";
      errOpt.disabled = true;
      errOpt.textContent = `列表读取失败: ${data.error}`;
      select.appendChild(errOpt);
    }

    const modelIds = new Set();
    for (const m of models) {
      if (!m?.id) continue;
      modelIds.add(m.id);
      const opt = document.createElement("option");
      opt.value = m.id;
      const label = m.label || m.id;
      const idSuffix = label !== m.id ? ` (${m.id})` : "";
      const defaultSuffix = m.id === data?.default_model ? " · 本机默认" : "";
      opt.textContent = `${label}${idSuffix}${defaultSuffix}`;
      if (m.description) opt.title = m.description;
      select.appendChild(opt);
    }

    const customOpt = document.createElement("option");
    customOpt.value = "__custom__";
    customOpt.textContent = "手动输入自定义型号...";
    select.appendChild(customOpt);

    const useCustom = state.localModelCustomMode || (Boolean(data) && Boolean(currentModel) && !modelIds.has(currentModel));
    if (useCustom) {
      select.value = "__custom__";
      els.cfgModelRow?.classList.remove("hidden");
    } else {
      select.value = currentModel || "";
      els.cfgModelRow?.classList.add("hidden");
    }
  }

  async function loadLocalModels(provider, { refresh = false } = {}) {
    if (!LOCAL_AGENT_NAMES[provider]) return;
    const cliPath = els.cfgCliPath.value.trim();
    const key = `${provider}:${cliPath}`;
    const reqId = ++state.localModelsRequestId;
    if (!refresh && state.localModelsCache[key]) {
      state.localModelsLoading = false;
      if (els.cfgModelsRefresh) els.cfgModelsRefresh.disabled = false;
      populateLocalModelSelect(provider, cliPath);
      syncEffortField(provider, localModelMeta(provider, els.cfgModel.value));
      return;
    }

    state.localModelsLoading = true;
    if (els.cfgModelsRefresh) els.cfgModelsRefresh.disabled = true;
    populateLocalModelSelect(provider, cliPath);

    try {
      const qs = new URLSearchParams({
        provider,
        cli_path: cliPath,
        refresh: refresh ? "true" : "false",
      });
      const res = await fetch(`/api/llm/models?${qs.toString()}`);
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) throw new Error(`HTTP ${res.status}`);
      if (reqId !== state.localModelsRequestId) return;
      state.localModelsCache[key] = data;
    } catch (err) {
      if (reqId !== state.localModelsRequestId) return;
      state.localModelsCache[key] = {
        provider,
        available: false,
        binary: "",
        default_model: "",
        models: [],
        error: err?.message || "加载模型列表失败",
      };
    } finally {
      if (reqId === state.localModelsRequestId) {
        state.localModelsLoading = false;
        if (els.cfgModelsRefresh) els.cfgModelsRefresh.disabled = false;
        if (LOCAL_AGENT_NAMES[els.cfgProvider.value]) {
          syncLlmForm();
        }
      }
    }
  }

  function syncLlmForm() {
    const provider = els.cfgProvider.value;
    const name = LOCAL_AGENT_NAMES[provider];
    document.querySelectorAll("[data-cfg-local]").forEach((el) => el.classList.toggle("hidden", !name));
    document.querySelectorAll("[data-cfg-http]").forEach((el) => el.classList.toggle("hidden", Boolean(name)));
    els.cfgChartRow.classList.toggle("hidden", provider !== "codex");
    els.cfgModel.placeholder = name ? "留空使用 CLI 默认模型" : HTTP_MODEL_PLACEHOLDER;
    if (!name) {
      els.cfgModelRow?.classList.remove("hidden");
      syncEffortField(provider);
      return;
    }

    const path = els.cfgCliPath.value.trim();
    const saved = state.llmConfig;
    const savedPath = saved?.provider === provider ? saved.cli_path : "";
    const tested = state.testedCli;
    const cachedModels = state.localModelsCache[`${provider}:${path}`];
    let agent = null;
    if (tested?.provider === provider && tested.path === path) {
      agent = tested.agent;
    } else if (path === savedPath) {
      agent = saved?.detected_agents?.[provider];
    } else if (cachedModels) {
      agent = { available: Boolean(cachedModels.available), path: cachedModels.binary };
    }
    const detected = Boolean(agent?.available);
    els.cfgCliStatus.classList.toggle("detected", detected);
    els.cfgCliStatus.classList.toggle("error", Boolean(agent) && !detected);
    els.cfgCliStatus.textContent = agent
      ? detected
        ? `已检测到 ${name}（仅可执行文件，登录未验证）· ${agent.path}`
        : `未检测到 ${name}。可手动填写 CLI 路径。`
      : `${name} · 点击「测试连接」检查当前路径。`;
    populateLocalModelSelect(provider, path);
    syncEffortField(provider, localModelMeta(provider, els.cfgModel.value));
  }

  function applyLlmStatus(cfg) {
    state.llmConfig = cfg;
    state.testedCli = null;
    state.localModelCustomMode = false;
    els.cfgProvider.value = cfg.provider || "openai";
    state.llmFormProvider = els.cfgProvider.value;
    els.cfgModel.value = cfg.model || "";
    els.cfgBaseUrl.value = cfg.base_url || "";
    els.cfgCliPath.value = cfg.cli_path || "";
    els.cfgEffort.value = cfg.effort || "medium";
    if (!els.cfgEffort.value) els.cfgEffort.value = "medium";
    els.cfgAttachChart.checked = Boolean(cfg.attach_chart);
    els.cfgKeyHint.textContent = cfg.api_key_configured ? "(已配置)" : "(未配置)";
    els.llmBadge.textContent = cfg.ready ? cfg.display_label : "规则模式";
    els.llmBadge.className = `llm-pill ${cfg.ready ? "online" : "offline"}`;
    syncLlmForm();
    syncChatHarnessModelVisibility();
    renderChatProviderStatus();
    if (LOCAL_AGENT_NAMES[els.cfgProvider.value]) {
      loadLocalModels(els.cfgProvider.value);
    }
  }

  async function loadLlmStatus() {
    try {
      const res = await fetch("/api/llm/config");
      if (!res.ok) return;
      applyLlmStatus(await res.json());
    } catch (_) {}
  }

  function applyDataSourceBadge(chartData) {
    if (!chartData || !chartData.source_used) return;
    const src = chartData.source_used;
    let label = "Yahoo";
    if (src === "moomoo") {
      const match = /opend:([A-Za-z0-9]+)/.exec(chartData.feed || "");
      label = `Moomoo(${(match && match[1]) || "LV2"})`;
    } else if (src === "alpaca") {
      label = `Alpaca(${String(chartData.feed || "iex").toUpperCase()})`;
    }
    els.datasourceBtn.textContent = label;
    els.datasourceBtn.title = chartData.fallback_reason
      ? String(chartData.fallback_reason)
      : `数据源：${label}`;
  }

  function renderMoomooKlineStatus(status) {
    if (!els.dsMoomooStatusBox) return;
    if (!status) {
      els.dsMoomooStatusBox.textContent = "Moomoo K 线状态不可用。";
      return;
    }
    const sdk = status.sdk_installed || {};
    const sdkText = sdk.moomoo ? "moomoo-api" : sdk.futu ? "futu-api" : "未安装";
    const connection = status.connected
      ? "已连接"
      : status.available
        ? "OpenD 可达"
        : "未连接";
    const subRemain = status.sub_remain == null ? "-" : status.sub_remain;
    const subUsed = status.sub_used == null ? "-" : status.sub_used;
    const histRemain = status.history_remain == null ? "-" : status.history_remain;
    const histUsed = status.history_used == null ? "-" : status.history_used;
    const error = status.error
      ? `<div class="ds-moomoo-error">${escapeHtml(status.error)}</div>`
      : "";
    els.dsMoomooStatusBox.innerHTML = `
      <div class="ds-moomoo-status-row">
        <span>SDK</span><strong>${escapeHtml(sdkText)}</strong>
        <span>连接</span><strong>${escapeHtml(connection)}</strong>
        <span>行情权限</span><strong>${escapeHtml(status.us_qot_right || "N/A")}</strong>
      </div>
      <div class="ds-moomoo-status-row">
        <span>实时</span><strong>${status.realtime_capable ? "支持" : "不支持"}</strong>
        <span>订阅</span><strong>${escapeHtml(`${status.active_subs ?? 0}/${status.max_subs ?? "-"}（剩 ${subRemain}，用 ${subUsed}）`)}</strong>
        <span>30天历史额度</span><strong>${escapeHtml(`剩 ${histRemain}，用 ${histUsed}`)}</strong>
      </div>
      ${error}`;
  }

  async function loadMoomooKlineStatus(refresh = false) {
    try {
      const res = await fetch(`/api/moomoo/kline/status?refresh=${refresh ? "true" : "false"}`);
      if (!res.ok) return;
      renderMoomooKlineStatus(await res.json());
    } catch (_) {}
  }

  function closeKlineStream() {
    if (state.streamResyncTimer) {
      clearTimeout(state.streamResyncTimer);
      state.streamResyncTimer = null;
    }
    if (state.klineEventSource) {
      state.klineEventSource.close();
      state.klineEventSource = null;
    }
    state.klineStreamConnected = false;
    els.liveTickPill?.classList.remove("streaming");
  }

  function barTimeIsNewer(candidate, previous) {
    if (previous == null) return true;
    if (typeof candidate === "number" && typeof previous === "number") return candidate > previous;
    return String(candidate) > String(previous);
  }

  function handleKlineEvent(data) {
    if (!state.chartPayload || !state.candleSeries || !data) return;
    const candles = state.chartPayload.candles || [];
    const bar = {
      time: data.time,
      open: Number(data.open),
      high: Number(data.high),
      low: Number(data.low),
      close: Number(data.close),
    };
    if (!Number.isFinite(bar.close)) return;
    const idx = candles.findIndex((c) => c.time === bar.time);
    let prevClose = null;
    if (idx >= 0) {
      prevClose = idx > 0 ? candles[idx - 1].close : candles[idx].close;
      candles[idx] = { ...candles[idx], ...bar };
    } else {
      prevClose = candles.length ? candles[candles.length - 1].close : bar.open;
      candles.push(bar);
    }
    state.candleSeries.update(bar);

    const volume = Number(data.volume) || 0;
    const volumes = state.chartPayload.volumes || (state.chartPayload.volumes = []);
    const vbar = {
      time: bar.time,
      value: volume,
      color: bar.close >= bar.open ? "rgba(16, 185, 129, 0.72)" : "rgba(244, 63, 94, 0.72)",
    };
    const vidx = volumes.findIndex((v) => v.time === bar.time);
    if (vidx >= 0) volumes[vidx] = { ...volumes[vidx], ...vbar };
    else volumes.push(vbar);
    const volInfo = state.subSeriesInfo.find((s) => s.subId === "VOL");
    volInfo?.seriesRefs?.vol?.update(vbar);

    const pct = prevClose ? ((bar.close - prevClose) / prevClose) * 100 : 0;
    els.liveTickPrice.textContent = `${bar.close} (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)`;
    els.liveTickPill?.classList.add("streaming");
    if (!state.userHoveringChart) {
      const cls = pct >= 0 ? "pos" : "neg";
      els.hudOhlcv.innerHTML =
        `<strong>${escapeHtml(state.symbol)}</strong> · ${escapeHtml(state.interval.toUpperCase())} · ${escapeHtml(String(bar.time))} ` +
        `开 ${bar.open} 高 ${bar.high} 低 ${bar.low} 收 <strong class="${cls}">${bar.close} (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)</strong>`;
    }

    if (state.lastBarTime !== null && barTimeIsNewer(bar.time, state.lastBarTime)) {
      if (state.streamResyncTimer) clearTimeout(state.streamResyncTimer);
      state.streamResyncTimer = setTimeout(() => {
        state.streamResyncTimer = null;
        refreshAll();
      }, 1500);
    }
    state.lastBarTime = bar.time;
  }

  function connectKlineStream(symbol, interval, prepost) {
    if (typeof window.EventSource === "undefined") return;
    closeKlineStream();
    const qs = new URLSearchParams({
      symbol,
      interval,
      prepost: prepost ? "true" : "false",
    });
    const source = new EventSource(`/api/chart-stream?${qs.toString()}`);
    state.klineEventSource = source;
    source.addEventListener("status", (event) => {
      let payload = {};
      try {
        payload = JSON.parse(event.data || "{}");
      } catch (_) {}
      if (payload.connected) {
        state.klineStreamConnected = true;
        els.liveTickPill?.classList.add("streaming");
      } else {
        state.klineStreamConnected = false;
        els.liveTickPill?.classList.remove("streaming");
        closeKlineStream();
      }
    });
    source.addEventListener("kline", (event) => {
      try {
        handleKlineEvent(JSON.parse(event.data || "{}"));
      } catch (_) {}
    });
    source.addEventListener("heartbeat", () => {
      state.klineStreamConnected = true;
    });
    source.onerror = () => {
      if (state.klineEventSource === source) closeKlineStream();
    };
  }

  async function loadDataSourceStatus() {
    try {
      const res = await fetch("/api/data-source/config");
      if (!res.ok) return;
      const ds = await res.json();
      state.dataSourceConfig = ds;
      els.dsSource.value = ds.source || "auto";
      els.dsFeed.value = ds.alpaca_feed || "iex";
      els.dsKeyHint.textContent = ds.alpaca_configured ? `(已配置 ${ds.alpaca_key_preview})` : "(未配置)";
      if (els.dsMoomooEnabled) els.dsMoomooEnabled.checked = ds.moomoo_kline_enabled !== false;
      if (els.dsMoomooStream) els.dsMoomooStream.checked = ds.moomoo_kline_stream !== false;
      if (els.dsMoomooAutype) els.dsMoomooAutype.value = ds.moomoo_kline_autype || "qfq";
      if (els.dsMoomooSession) els.dsMoomooSession.value = ds.moomoo_kline_session || "eth";
      if (els.dsMoomooMaxSubs) els.dsMoomooMaxSubs.value = ds.moomoo_kline_max_subs || 40;
      if (!state.chartPayload) {
        if (ds.source === "moomoo") els.datasourceBtn.textContent = "Moomoo(LV2)";
        else if (ds.source === "yfinance") els.datasourceBtn.textContent = "Yahoo";
        else if (ds.alpaca_configured) els.datasourceBtn.textContent = `Alpaca(${String(ds.alpaca_feed || "iex").toUpperCase()})`;
      }
      loadMoomooKlineStatus(false);
    } catch (_) {}
  }

  // Agent Chat
  function shortProviderName(provider) {
    return {
      antigravity: "Antigravity",
      codex: "Codex",
      "claude-code": "Claude Code + agy",
      openai: "OpenAI",
      gemini: "Gemini",
      anthropic: "Claude",
    }[provider] || provider || "模型";
  }

  function isSafeHarnessModel(id) {
    return typeof id === "string" && id.length <= HARNESS_MODEL_MAX_LEN && HARNESS_MODEL_RE.test(id);
  }

  function selectedHarnessModel() {
    const value = (els.chatHarnessModel?.value || "").trim();
    return isSafeHarnessModel(value) ? value : HARNESS_DEFAULT_MODEL;
  }

  function renderChatHarnessModelOptions() {
    const select = els.chatHarnessModel;
    if (!select) return;
    const current = (select.value || "").trim();
    const entries = [];
    const seen = new Set();
    const add = (id, label) => {
      const cleanId = typeof id === "string" ? id.trim() : "";
      if (!isSafeHarnessModel(cleanId) || seen.has(cleanId)) return;
      seen.add(cleanId);
      entries.push([cleanId, label || cleanId]);
    };
    add(HARNESS_DEFAULT_MODEL, `${HARNESS_DEFAULT_MODEL} · 默认`);
    for (const model of state.chatHarnessModels) {
      if (!model?.id) continue;
      const label = model.label && model.label !== model.id ? `${model.label} (${model.id})` : model.id;
      add(model.id, label);
    }
    select.innerHTML = entries
      .map(([id, label]) => `<option value="${escapeHtml(id)}">${escapeHtml(label)}</option>`)
      .join("");
    select.value = entries.some(([id]) => id === current) ? current : HARNESS_DEFAULT_MODEL;
  }

  async function loadChatHarnessModels({ refresh = false } = {}) {
    if (state.chatHarnessModelsLoaded && !refresh) {
      renderChatHarnessModelOptions();
      return;
    }
    if (state.chatHarnessModelsLoading) return;
    state.chatHarnessModelsLoading = true;
    if (els.chatHarnessModel) els.chatHarnessModel.disabled = true;
    try {
      // Reuses the existing agy models discovery via the claude-code provider.
      const qs = new URLSearchParams({ provider: CLAUDE_HARNESS_PROVIDER });
      if (refresh) qs.set("refresh", "true");
      const res = await fetch(`/api/llm/models?${qs.toString()}`);
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) throw new Error(`HTTP ${res.status}`);
      state.chatHarnessModels = (Array.isArray(data.models) ? data.models : []).filter(
        (model) => model && isSafeHarnessModel(model.id)
      );
      state.chatHarnessModelsLoaded = true;
      state.chatHarnessModelsError = data.error || "";
    } catch (err) {
      state.chatHarnessModels = [];
      state.chatHarnessModelsLoaded = false;
      state.chatHarnessModelsError = err?.message || "加载 agy 模型列表失败";
    } finally {
      state.chatHarnessModelsLoading = false;
      if (els.chatHarnessModel) els.chatHarnessModel.disabled = state.streaming;
      renderChatHarnessModelOptions();
      renderChatProviderStatus();
    }
  }

  function syncChatHarnessModelVisibility() {
    const show = els.chatProvider?.value === CLAUDE_HARNESS_PROVIDER;
    els.chatHarnessModelWrap?.classList.toggle("hidden", !show);
    if (!show) return;
    if (!state.chatHarnessModelsLoaded && !state.chatHarnessModelsLoading) {
      loadChatHarnessModels();
    } else {
      renderChatHarnessModelOptions();
    }
  }

  function isLoginErrorMessage(text) {
    return /(?:login|log\s*in|sign\s*in|unauthori[sz]ed|unauthenticated|not\s+authenticated|authentication|auth(?:entication)?\s+(?:required|failed)|invalid[\s_-]+(?:api[\s_-]*key|token|credentials?)|incorrect\s+api\s+key|token\s+(?:expired|invalid)|\b401\b|未登录|请(?:先)?登录|需要登录|登录(?:已)?(?:失效|过期)|认证失败)/i.test(
      String(text || "")
    );
  }

  const CHAT_PROVIDER_ERROR_TEXT = {
    not_logged_in: "未登录或登录已失效",
    cli_missing: "未检测到本机 CLI",
    not_configured: "未配置独立 API Key",
    not_ready: "模型未就绪",
    unavailable: "原生工具不可用",
    incompatible: "本机兼容性测试失败",
    failed: "调用失败",
  };

  const workspace = document.getElementById("research-workspace");
  const memory = document.getElementById("research-memory");
  const memoryKey = "tvdot.research.preferences";
  const checkButton = document.getElementById("check-runtime");
  const runtimeStatus = document.getElementById("runtime-status");
  const runtimeDetail = document.getElementById("runtime-detail");
  try { memory.value = localStorage.getItem(memoryKey) || ""; } catch (_) {}
  document.getElementById("save-research").onclick = () => {
    try {
      if (memory.value.trim()) localStorage.setItem(memoryKey, memory.value.trim());
      else localStorage.removeItem(memoryKey);
      runtimeDetail.textContent = memory.value.trim() ? "已在此浏览器保存。" : "已删除偏好。";
    } catch (_) {
      runtimeDetail.textContent = "浏览器不允许保存偏好。";
    }
  };
  document.getElementById("export-research").onclick = () => {
    const day = state.activeTradingDate || state.currentUsTradingDate || "research";
    const entries = state.chatHistory.map(m => `## ${m.role === "user" ? "问题" : "回答"}\n\n${m.content}`);
    if (!entries.length) {
      runtimeDetail.textContent = "当前交易日没有记录。";
      return;
    }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([`# ${day}\n\n`, entries.join("\n\n")], {type: "text/markdown"}));
    link.download = `research-${day}.md`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  checkButton.onclick = async () => {
    checkButton.disabled = true;
    runtimeStatus.textContent = "正在测试本机工具调用…";
    try {
      const res = await fetch("/api/agent/harness/check", {method: "POST"});
      const result = await res.json();
      if (!res.ok) throw new Error();
      runtimeStatus.textContent = `${result.version} · ${result.verified ? "通过" : "未通过"}`;
      runtimeDetail.textContent = result.verified
        ? "已验证隔离会话、只读工具列表和模拟行情调用。未测试 agy 登录。"
        : "兼容性检查失败，已阻止本模式发送。请检查 CLI 版本和 MCP 依赖。";
    } catch (_) {
      runtimeStatus.textContent = "无法检查，请确认已安装 claude、agy 和 mcp。";
    } finally {
      checkButton.disabled = false;
    }
  };

  function renderChatProviderStatus() {
    workspace.hidden = els.chatProvider?.value !== "claude-code";
    const el = els.chatProviderStatus;
    if (!el) return;
    const selected = els.chatProvider?.value || "";
    const cfg = state.llmConfig;
    const notice = state.chatProviderNotice;
    let text = "等待模型状态...";
    let tone = "";
    let title = "";

    if (notice) {
      const name = shortProviderName(notice.provider || selected || cfg?.provider);
      text = `${name} · ${CHAT_PROVIDER_ERROR_TEXT[notice.code] || "调用失败"}`;
      tone = "error";
      title = notice.message || text;
    } else if (!cfg) {
      // Keep the waiting placeholder until /api/llm/config resolves.
    } else if (!selected) {
      const provider = cfg.provider || "openai";
      const name = shortProviderName(provider);
      if (!cfg.ready) {
        if (LOCAL_AGENT_NAMES[provider]) {
          text = `全局 ${name} · 未检测到 CLI`;
          tone = "error";
        } else if (!cfg.api_key_configured) {
          text = `全局 ${name} · 未配置 API Key`;
          tone = "error";
        } else {
          text = `全局 ${name} · 配置未就绪`;
        }
        title = `${name} 当前不可用，已使用本地量化规则引擎。`;
      } else if (LOCAL_AGENT_NAMES[provider]) {
        const detected = cfg.detected_agents?.[provider];
        if (detected?.available) {
          text = `全局 ${name} · 登录未验证`;
          tone = "unverified";
          title = `跟随全局 ${LOCAL_AGENT_NAMES[provider]} · ${detected.path}。检测到 CLI 不等于已登录，实际调用失败时会明确提示未登录或失败。`;
        } else {
          text = `全局 ${name} · 未检测到 CLI`;
          tone = "error";
        }
      } else {
        text = `全局 ${name} · API Key 已配置`;
        title = "跟随全局模型配置；仅表示已配置 API Key，实际可用性以调用结果为准。";
      }
    } else {
      const name = shortProviderName(selected);
      if (selected === CLAUDE_HARNESS_PROVIDER) {
        const available = Boolean(cfg.claude_harness?.available);
        const model = selectedHarnessModel();
        const modelNote = state.chatHarnessModelsError
          ? ` agy 模型列表读取失败：${state.chatHarnessModelsError}（仍使用默认 ${HARNESS_DEFAULT_MODEL}）`
          : "";
        if (available) {
          text = "原生工具 · 本机 agy 模型 · 登录未验证";
          tone = "unverified";
          title =
            `Claude Code 仅作为工具循环 harness，真实推理由本机 Antigravity (agy) 模型（${model}）完成，不直连 Anthropic API 或 Claude OAuth。` +
            "不做原预计算或关键词流程；检测到 claude + agy + MCP 运行环境不等于已登录，" +
            `请在终端运行 agy 登录；仅本次请求覆盖，不修改全局配置。${modelNote}`;
        } else {
          text = "原生工具不可用 · 需 claude + agy + MCP";
          tone = "error";
          title =
            "Claude Code harness 不可用：需安装 claude、agy 与 mcp>=1.6,<2，并在本机终端运行 agy 登录" +
            "（真实推理由本机 Antigravity agy 模型提供，不直连 Anthropic API/OAuth）。失败不回退直连 Claude OAuth 或规则引擎。" +
            modelNote;
        }
      } else {
        const detected = cfg.detected_agents?.[selected];
        if (detected?.available) {
          text = `${name} · 登录未验证`;
          tone = "unverified";
          title = `已检测到 ${LOCAL_AGENT_NAMES[selected]} · ${detected.path}。检测到 CLI 不等于已登录；仅本次请求覆盖，不修改全局配置。`;
        } else {
          text = `${name} · 未检测到 CLI`;
          tone = "error";
          title = "仅本次请求覆盖，不修改全局配置；请在「模型设置」检查本机 CLI 路径。";
        }
      }
    }

    el.textContent = text;
    el.className = `copilot-provider-status${tone ? ` ${tone}` : ""}`;
    el.title = title || text;
  }

  function appendChatMessage(role, initialText = "", { scroll = true } = {}) {
    const empty = els.chatMessages.querySelector(".chat-empty");
    if (empty) empty.remove();
    const bubble = document.createElement("div");
    bubble.className = `msg-bubble ${role === "user" ? "msg-user" : "msg-ai"}`;
    let stepsEl = null;
    let mdEl = null;
    if (role === "user") {
      bubble.textContent = initialText;
    } else {
      stepsEl = document.createElement("div");
      stepsEl.className = "step-badges";
      mdEl = document.createElement("div");
      mdEl.className = "md-body";
      mdEl.innerHTML = '<span style="color:#7f8ea3;">正在调用量化工具并思考...</span>';
      bubble.appendChild(stepsEl);
      bubble.appendChild(mdEl);
    }
    els.chatMessages.appendChild(bubble);
    if (scroll) els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    return { stepsEl, mdEl, rawText: "" };
  }

  // US trading-day chat windows
  function formatChatSessionLabel(session) {
    const count = Number(session?.message_count || 0);
    const prefix = session?.is_current ? "美股今日 · " : "";
    return `${session?.trading_date || ""} (${prefix}${count}条)`;
  }

  function renderChatSessionSelect() {
    const select = els.chatSessionSelect;
    if (!select) return;
    const active = state.activeTradingDate;
    const options = [...state.chatSessions];
    if (active && !options.some((s) => s.trading_date === active)) {
      options.push({
        trading_date: active,
        message_count: 0,
        symbols: [],
        is_current: active === state.currentUsTradingDate,
      });
    }
    select.innerHTML = options
      .map((s) => `<option value="${escapeHtml(s.trading_date)}">${escapeHtml(formatChatSessionLabel(s))}</option>`)
      .join("");
    if (active) select.value = active;
    if (els.chatDatePicker && active) els.chatDatePicker.value = active;
  }

  function updateChatSessionMeta() {
    if (!els.chatSessionMeta) return;
    const active = state.activeTradingDate || state.currentUsTradingDate;
    if (!active) {
      els.chatSessionMeta.textContent = "正在加载美股交易日窗口...";
      return;
    }
    const session = state.chatSessions.find((s) => s.trading_date === active);
    const symbols = session?.symbols?.length ? session.symbols.join(" / ") : "暂无标的";
    const count = session?.message_count ?? 0;
    const suffix = active === state.currentUsTradingDate ? " · 美股今日" : "";
    els.chatSessionMeta.textContent = `美东交易日 ${active}${suffix} · ${symbols} · ${count} 条消息`;
  }

  function renderChatHistory(messages) {
    els.chatMessages.innerHTML = "";
    const list = Array.isArray(messages) ? messages : [];
    if (!list.length) {
      els.chatMessages.innerHTML = CHAT_WELCOME_HTML;
      return;
    }
    for (const message of list) {
      if (!message || !message.role) continue;
      if (message.role === "user") {
        appendChatMessage("user", message.content || "", { scroll: false });
        continue;
      }
      const ai = appendChatMessage("ai", "", { scroll: false });
      (Array.isArray(message.steps) ? message.steps : []).forEach((text) => {
        const pill = document.createElement("div");
        pill.className = "step-pill";
        pill.textContent = `⚙ ${text}`;
        ai.stepsEl.appendChild(pill);
      });
      ai.rawText = message.content || "";
      ai.mdEl.innerHTML = renderMarkdown(ai.rawText);
    }
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
  }

  async function loadChatSession(date) {
    if (!date || state.streaming) return;
    try {
      const res = await fetch(`/api/agent/sessions/${encodeURIComponent(date)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (state.streaming) return;
      state.activeTradingDate = data.trading_date || date;
      const messages = Array.isArray(data.messages) ? data.messages : [];
      state.chatHistory = messages
        .filter((m) => m && (m.role === "user" || m.role === "assistant"))
        .map((m) => ({ role: m.role, content: m.content || "" }));
      renderChatHistory(messages);
      renderChatSessionSelect();
      updateChatSessionMeta();
    } catch (err) {
      els.chatSessionMeta.textContent = `交易日窗口加载失败: ${err.message}`;
    }
  }

  async function loadChatSessions({ keepCurrent = false } = {}) {
    try {
      const res = await fetch("/api/agent/sessions");
      if (!res.ok) return;
      const data = await res.json();
      state.currentUsTradingDate = data.current_trading_date || "";
      state.chatSessions = Array.isArray(data.sessions) ? data.sessions : [];
      if (keepCurrent && state.activeTradingDate) {
        renderChatSessionSelect();
        updateChatSessionMeta();
        return;
      }
      const target = state.currentUsTradingDate || state.chatSessions[0]?.trading_date || "";
      await loadChatSession(target);
    } catch (_) {}
  }

  async function switchChatSession(date) {
    if (!date) return;
    if (state.streaming) {
      renderChatSessionSelect();
      return;
    }
    await loadChatSession(date);
  }

  async function sendAgentQuery(text) {
    const msg = text.trim();
    if (!msg || state.streaming) return;
    state.streaming = true;
    state.chatProviderNotice = null;
    renderChatProviderStatus();
    els.chatSendBtn.disabled = true;
    if (els.chatProvider) els.chatProvider.disabled = true;
    if (els.chatHarnessModel) els.chatHarnessModel.disabled = true;
    appendChatMessage("user", msg, { scroll: false });
    const ai = appendChatMessage("ai");
    const historyToSend = state.chatHistory.slice(-6);
    state.chatHistory.push({ role: "user", content: msg });
    const tradingDate = state.activeTradingDate || state.currentUsTradingDate || null;
    const providerOverride = els.chatProvider?.value || "";
    const harnessModel = providerOverride === CLAUDE_HARNESS_PROVIDER ? selectedHarnessModel() : "";
    const payload = {
      message: msg,
      history: historyToSend,
      symbol: state.symbol,
      period: state.period,
      interval: state.interval,
      trading_date: tradingDate,
    };
    if (providerOverride) payload.provider = providerOverride;
    if (providerOverride === CLAUDE_HARNESS_PROVIDER) payload.harness_model = harnessModel;
    if (providerOverride === "claude-code") {
      payload.research = {
        mode: els.researchMode?.value || "",
        preferences: memory.value.trim(),
      };
    }

    try {
      const res = await fetch("/api/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let currentEvent = "message";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";
        for (const rawLine of lines) {
          const line = rawLine.trimEnd();
          if (line.startsWith("event:")) currentEvent = line.slice(6).trim();
          else if (line.startsWith("data:")) {
            try {
              const payload = JSON.parse(line.slice(5).trim());
              if (currentEvent === "step" && payload.text) {
                const pill = document.createElement("div");
                pill.className = "step-pill";
                pill.textContent = `⚙ ${payload.text}`;
                ai.stepsEl.appendChild(pill);
              } else if (currentEvent === "delta" && payload.text) {
                ai.rawText += payload.text;
                ai.mdEl.innerHTML = renderMarkdown(ai.rawText);
              } else if (currentEvent === "provider_error" && payload.code) {
                state.chatProviderNotice = {
                  provider: payload.provider || providerOverride || state.llmConfig?.provider || "",
                  code: payload.code,
                  message: payload.message || "",
                };
                renderChatProviderStatus();
              } else if (currentEvent === "done" && payload.trading_date) {
                state.activeTradingDate = payload.trading_date;
              }
            } catch (_) {}
          }
        }
      }
      if (ai.rawText) state.chatHistory.push({ role: "assistant", content: ai.rawText });
    } catch (err) {
      ai.mdEl.innerHTML = `<span class="neg">请求失败: ${escapeHtml(err.message)}</span>`;
      state.chatProviderNotice = {
        provider: providerOverride || state.llmConfig?.provider || "",
        code: "failed",
        message: err.message,
      };
    } finally {
      state.streaming = false;
      els.chatSendBtn.disabled = false;
      if (els.chatProvider) els.chatProvider.disabled = false;
      if (els.chatHarnessModel) els.chatHarnessModel.disabled = state.chatHarnessModelsLoading;
      renderChatProviderStatus();
      await loadChatSessions({ keepCurrent: true });
    }
  }

  // Event Bindings
  els.symbolForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const sym = els.symbolInput.value.trim().toUpperCase();
    if (sym) {
      state.symbol = sym;
      refreshAll();
    }
  });
  els.quickTickerSelect.addEventListener("change", () => {
    state.symbol = els.quickTickerSelect.value;
    refreshAll();
  });
  els.intervalPills.addEventListener("click", (e) => {
    const btn = e.target.closest(".pill");
    if (!btn) return;
    state.interval = btn.dataset.interval;
    refreshAll();
  });
  els.periodSelect.addEventListener("change", () => {
    state.period = els.periodSelect.value;
    refreshAll();
  });
  els.prepostToggle.addEventListener("change", () => {
    state.prepost = els.prepostToggle.checked;
    refreshAll();
  });
  els.autoRefreshSelect.addEventListener("change", () => {
    if (state.autoRefreshTimer) clearInterval(state.autoRefreshTimer);
    state.autoRefreshSec = Number(els.autoRefreshSelect.value) || 0;
    if (state.autoRefreshSec > 0) {
      state.autoRefreshTimer = setInterval(refreshAll, state.autoRefreshSec * 1000);
    }
  });
  els.refreshBtn.addEventListener("click", refreshAll);
  els.refreshBriefBtn.addEventListener("click", refreshAll);

  els.overlayToggles.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-ind]");
    if (!btn) return;
    const id = btn.dataset.ind;
    if (state.overlays.has(id)) state.overlays.delete(id);
    else state.overlays.add(id);
    btn.classList.toggle("active", state.overlays.has(id));
    renderCharts();
  });

  els.subplotToggles.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-sub]");
    if (!btn) return;
    const id = btn.dataset.sub;
    if (state.subplots.has(id)) state.subplots.delete(id);
    else state.subplots.add(id);
    btn.classList.toggle("active", state.subplots.has(id));
    renderCharts();
  });

  document.querySelectorAll(".dock-tab").forEach((btn) =>
    btn.addEventListener("click", () => switchDockTab(btn.dataset.tab))
  );
  els.dockExpandBtn.addEventListener("click", () => {
    const exp = els.bottomDock.classList.toggle("expanded");
    els.dockExpandBtn.textContent = exp ? "收起" : "展开";
    setTimeout(relayoutCharts, 200);
  });

  els.sidebar?.querySelectorAll(".sb-tab").forEach((btn) =>
    btn.addEventListener("click", () => switchSidebarTab(btn.dataset.sb))
  );
  els.sidebarPopoutBtn?.addEventListener("click", () => {
    if (sidebarPopout) dockSidebar();
    else popOutSidebar();
  });

  els.upgradeAiBtn.addEventListener("click", () => {
    switchSidebarTab("chat");
    sendAgentQuery(
      `请对 ${state.symbol} (${state.interval}) 做深度多周期共振与价格行为推演，结合 GMMA、VRVP、供需区和 ATR(14) 给出操作剧本与止损风控。`
    );
  });

  els.bellBtn.addEventListener("click", () => {
    switchDockTab("alerts");
    loadAlerts();
  });

  els.scrRunBtn.addEventListener("click", runScreener);
  els.scrTableWrap.addEventListener("click", (e) => {
    const row = e.target.closest("tr.clickable-row");
    if (!row?.dataset.symbol) return;
    state.symbol = row.dataset.symbol;
    refreshAll();
  });

  els.wlSyncBtn?.addEventListener("click", syncWatchlist);
  els.wlSettingsBtn?.addEventListener("click", () => openModal("moomoo"));
  els.wlGroupSelect?.addEventListener("change", refreshWatchlistGroup);
  els.wlSchedEnabled?.addEventListener("change", updateWatchlistScheduler);
  els.wlSchedInterval?.addEventListener("change", updateWatchlistScheduler);
  els.wlImportBtn?.addEventListener("click", importWatchlist);
  els.wlTableWrap?.addEventListener("click", (e) => {
    const groupTag = e.target.closest(".wl-group-tag");
    if (groupTag?.dataset.groupName) {
      els.wlGroupSelect.value = groupTag.dataset.groupName;
      refreshWatchlistGroup();
      return;
    }
    const row = e.target.closest("tr.clickable-row");
    if (!row?.dataset.symbol) return;
    state.symbol = row.dataset.symbol;
    refreshAll();
  });
  els.wlSyncSummary?.addEventListener("click", (e) => {
    const copyBtn = e.target.closest(".wl-copy-btn");
    if (copyBtn) {
      copyWatchlistCodes(copyBtn.dataset.copy || "", copyBtn);
      return;
    }
    if (e.target.closest("[data-wl-log-toggle]")) {
      state.wlLogExpanded = !state.wlLogExpanded;
      renderWatchlistSummary(state.watchlist);
    }
  });
  els.newsRefreshBtn?.addEventListener("click", () => loadNewsBundle(state.symbol, { force: true }));
  els.newsZhBtn?.addEventListener("click", generateNewsSummary);
  els.newsBriefMore?.addEventListener("click", () => {
    switchDockTab("news");
    loadNewsBundle(state.symbol);
  });
  document.querySelectorAll("[data-news-sub]").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.newsSub = btn.dataset.newsSub || "news";
      renderNewsPanel();
    })
  );
  els.newsSourceFilter?.addEventListener("change", renderNewsPanel);
  els.newsTagFilter?.addEventListener("change", renderNewsPanel);
  els.newsListWrap?.addEventListener("click", (event) => {
    if (event.target.closest("[data-open-news-settings]")) {
      openModal("news");
      return;
    }
    const summary = event.target.closest(".news-summary");
    if (summary) summary.classList.toggle("collapsed");
  });
  els.newsConfigForm?.addEventListener("submit", saveNewsConfig);
  document.querySelectorAll("[data-news-test]").forEach((btn) =>
    btn.addEventListener("click", () => testNewsProvider(btn.dataset.newsTest, btn))
  );

  els.mmsTestBtn?.addEventListener("click", () => testMoomooConnection());
  els.mmsSaveBtn?.addEventListener("click", () => saveMoomooConfig());
  els.mmsSaveSyncBtn?.addEventListener("click", () => saveMoomooConfig({ syncAfter: true }));
  els.mmsStartBtn?.addEventListener("click", startMoomooOpEnd);
  els.mmsStopBtn?.addEventListener("click", stopMoomooOpEnd);
  els.mmsInstallSdkBtn?.addEventListener("click", installMoomooSdk);
  els.mmsRefreshStatusBtn?.addEventListener("click", loadMoomooOpEndStatus);
  els.mmsLogRefreshBtn?.addEventListener("click", loadMoomooOpEndStatus);
  els.mmsBinarySelect?.addEventListener("change", () => {
    const option = els.mmsBinarySelect.selectedOptions?.[0];
    if (option?.value) els.mmsOpndPath.value = option.value;
    if (option?.dataset.mode) els.mmsOpndMode.value = option.dataset.mode;
    updateSelectedBinaryPath();
  });
  els.mmsGroupsWrap?.addEventListener("change", (e) => {
    if (e.target.matches("input[data-group-name]")) syncGroupSelectionToInput();
  });
  els.mmsSelectCustomBtn?.addEventListener("click", () => {
    const names = (state.moomooGroups || [])
      .filter((group) => isCustomGroupType(group.group_type))
      .map((group) => String(group.group_name || ""))
      .filter(Boolean);
    els.mmsGroups.value = names.join(",");
    state.moomooGroupsDefault = false;
    renderMoomooGroups(state.moomooGroups);
    scheduleMoomooConfigSave();
  });
  els.mmsClearGroupsBtn?.addEventListener("click", () => {
    els.mmsGroups.value = "";
    state.moomooGroupsDefault = true;
    renderMoomooGroups(state.moomooGroups);
    scheduleMoomooConfigSave();
  });
  els.mmsGroups?.addEventListener("change", () => {
    if (state.moomooGroups.length) renderMoomooGroups(state.moomooGroups);
  });

  els.btRunBtn.addEventListener("click", runBacktest);

  async function updateScheduler() {
    await fetch("/api/alerts/scheduler", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        enabled: els.alSchedEnabled.checked,
        interval_minutes: Number(els.alSchedInterval.value) || 15,
      }),
    });
    loadAlerts();
  }
  els.alSchedEnabled.addEventListener("change", updateScheduler);
  els.alSchedInterval.addEventListener("change", updateScheduler);
  els.alCheckNowBtn.addEventListener("click", async () => {
    els.alCheckNowBtn.disabled = true;
    await fetch("/api/alerts/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: true }),
    });
    await loadAlerts();
    els.alCheckNowBtn.disabled = false;
  });
  els.alClearNotifBtn.addEventListener("click", async () => {
    await fetch("/api/alerts/notifications/clear", { method: "POST" });
    await loadAlerts();
  });
  els.alAddForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await fetch("/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        symbol: els.alSymbol.value.trim().toUpperCase(),
        condition: els.alCondition.value,
        threshold: els.alThreshold.value === "" ? null : Number(els.alThreshold.value),
        interval: els.alInterval.value,
        note: els.alNote.value.trim(),
      }),
    });
    if (res.ok) {
      els.alNote.value = "";
      await loadAlerts();
    }
  });
  els.alRulesWrap.addEventListener("click", async (e) => {
    const btn = e.target.closest(".del-rule-btn");
    if (!btn) return;
    await fetch(`/api/alerts/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
    await loadAlerts();
  });

  els.chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const txt = els.chatInput.value;
    els.chatInput.value = "";
    sendAgentQuery(txt);
  });
  els.chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      const txt = els.chatInput.value;
      els.chatInput.value = "";
      sendAgentQuery(txt);
    }
  });
  els.chatMessages.addEventListener("click", (e) => {
    const chip = e.target.closest(".prompt-chip");
    if (chip?.dataset.prompt) sendAgentQuery(chip.dataset.prompt);
  });
  els.chatProvider?.addEventListener("change", () => {
    state.chatProviderNotice = null;
    syncChatHarnessModelVisibility();
    renderChatProviderStatus();
  });
  els.chatHarnessModel?.addEventListener("change", () => {
    state.chatProviderNotice = null;
    renderChatProviderStatus();
  });
  els.chatSessionSelect?.addEventListener("change", () => {
    switchChatSession(els.chatSessionSelect.value);
  });
  els.chatDatePicker?.addEventListener("change", () => {
    switchChatSession(els.chatDatePicker.value);
  });
  els.chatTodayBtn?.addEventListener("click", () => {
    if (state.streaming) return;
    state.activeTradingDate = state.currentUsTradingDate;
    loadChatSessions();
  });
  els.clearChatBtn.addEventListener("click", async () => {
    if (state.streaming) return;
    const date = state.activeTradingDate;
    if (!date) return;
    try {
      await fetch(`/api/agent/sessions/${encodeURIComponent(date)}`, { method: "DELETE" });
    } catch (_) {}
    state.chatHistory = [];
    renderChatHistory([]);
    await loadChatSessions({ keepCurrent: true });
  });

  // Modal Tabs & Forms
  function setLlmFeedback(message, isError = false) {
    els.cfgFeedback.textContent = message;
    els.cfgFeedback.classList.toggle("error", isError);
  }

  function closeSettingsModal() {
    els.settingsModal.classList.add("hidden");
    clearOpendPoll();
    if (state.moomooSaveTimer) {
      clearTimeout(state.moomooSaveTimer);
      state.moomooSaveTimer = null;
    }
  }

  function openModal(tabName = "llm") {
    document.querySelectorAll(".modal-tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.modalTab === tabName));
    els.llmConfigForm.classList.toggle("hidden", tabName !== "llm");
    els.dsConfigForm.classList.toggle("hidden", tabName !== "datasource");
    els.newsConfigForm?.classList.toggle("hidden", tabName !== "news");
    els.moomooConfigForm.classList.toggle("hidden", tabName !== "moomoo");
    setLlmFeedback("");
    els.dsFeedback.textContent = "";
    if (els.newsConfigFeedback) {
      els.newsConfigFeedback.textContent = "";
      els.newsConfigFeedback.classList.remove("neg", "error");
    }
    setMoomooFeedback("");
    if (tabName !== "moomoo") clearOpendPoll();
    els.settingsModal.classList.remove("hidden");
    if (tabName === "llm") {
      syncLlmForm();
      if (LOCAL_AGENT_NAMES[els.cfgProvider.value]) {
        loadLocalModels(els.cfgProvider.value);
      }
    } else if (tabName === "news") {
      loadNewsConfig();
    } else if (tabName === "moomoo") {
      loadMoomooConfig();
      loadMoomooOpEndStatus().then((status) => {
        if (!status) return;
        if (status.tcp_ready) {
          testMoomooConnection({ quiet: true });
        } else if (status.managed_running) {
          startOpendPoll();
        }
      });
    }
  }
  document.querySelectorAll(".modal-tab-btn").forEach((btn) =>
    btn.addEventListener("click", () => openModal(btn.dataset.modalTab))
  );
  els.settingsBtn.addEventListener("click", () => openModal("llm"));

  const restartBtn = document.getElementById("restart-btn");
  async function checkService() {
    const res = await fetch("/api/health", { cache: "no-store", signal: AbortSignal.timeout(3000) });
    if (!res.ok) throw new Error("无法读取服务状态");
    return res.json();
  }

  checkService().then(({ can_restart, instance }) => {
    if (!can_restart) return;
    restartBtn.hidden = false;
    restartBtn.addEventListener("click", async () => {
      if (!confirm("重启本地服务？运行中的任务可能中断，页面将自动刷新，未保存的修改会丢失。")) return;
      restartBtn.disabled = true;
      restartBtn.textContent = "重启中…";
      try {
        const res = await fetch("/api/restart", {
          method: "POST",
          headers: { "X-Restart-Instance": instance },
          signal: AbortSignal.timeout(5000),
        });
        if (!res.ok) throw new Error("重启请求未获接受，请刷新页面后重试。");
        closeKlineStream();
        const deadline = Date.now() + 60000;
        while (Date.now() < deadline) {
          await new Promise((resolve) => setTimeout(resolve, 1000));
          const next = await checkService().catch(() => null);
          if (next?.instance && next.instance !== instance) {
            window.location.reload();
            return;
          }
        }
        throw new Error("未检测到新服务。请检查终端输出，必要时运行 ./start_web.sh。");
      } catch (err) {
        restartBtn.disabled = false;
        restartBtn.textContent = "重启服务";
        alert(err.message);
      }
    });
  }).catch(() => { restartBtn.hidden = true; });
  els.datasourceBtn.addEventListener("click", () => openModal("datasource"));
  els.modalCloseBtn.addEventListener("click", closeSettingsModal);
  els.settingsModal.addEventListener("click", (e) => {
    if (e.target === els.settingsModal) closeSettingsModal();
  });

  function changeLlmProvider(provider) {
    const oldProvider = state.llmFormProvider;
    const saved = state.llmConfig?.provider === provider ? state.llmConfig : null;
    if (oldProvider !== provider && (LOCAL_AGENT_NAMES[oldProvider] || LOCAL_AGENT_NAMES[provider])) {
      els.cfgModel.value = saved?.model || "";
      els.cfgCliPath.value = saved?.cli_path || "";
      els.cfgEffort.value = saved?.effort || "medium";
      if (!els.cfgEffort.value) els.cfgEffort.value = "medium";
      els.cfgAttachChart.checked = Boolean(saved?.attach_chart);
    }
    state.llmFormProvider = provider;
    state.localModelCustomMode = false;
    setLlmFeedback("");
    syncLlmForm();
    if (LOCAL_AGENT_NAMES[provider]) {
      loadLocalModels(provider);
    }
  }

  els.cfgProvider.addEventListener("change", () => changeLlmProvider(els.cfgProvider.value));
  els.cfgCliPath.addEventListener("input", syncLlmForm);
  els.cfgModel.addEventListener("input", () => {
    syncEffortField(els.cfgProvider.value, localModelMeta(els.cfgProvider.value, els.cfgModel.value));
  });
  els.cfgLocalModelSelect?.addEventListener("change", () => {
    const val = els.cfgLocalModelSelect.value;
    if (val === "__custom__") {
      state.localModelCustomMode = true;
      els.cfgModelRow?.classList.remove("hidden");
      els.cfgModel.focus();
    } else {
      state.localModelCustomMode = false;
      els.cfgModel.value = val;
      els.cfgModelRow?.classList.add("hidden");
    }
    syncEffortField(els.cfgProvider.value, localModelMeta(els.cfgProvider.value, els.cfgModel.value));
  });
  els.cfgModelsRefresh?.addEventListener("click", () => {
    if (LOCAL_AGENT_NAMES[els.cfgProvider.value]) {
      loadLocalModels(els.cfgProvider.value, { refresh: true });
    }
  });
  document.querySelectorAll(".preset-btn").forEach((btn) =>
    btn.addEventListener("click", () => {
      els.cfgProvider.value = btn.dataset.provider;
      state.localModelCustomMode = false;
      changeLlmProvider(btn.dataset.provider);
      els.cfgModel.value = btn.dataset.model;
      els.cfgBaseUrl.value = btn.dataset.base;
      syncLlmForm();
    })
  );

  function llmFormPayload(clearKey = false) {
    const provider = els.cfgProvider.value;
    const isLocal = Boolean(LOCAL_AGENT_NAMES[provider]);
    return {
      provider,
      api_key: clearKey || isLocal ? "" : els.cfgApiKey.value,
      model: els.cfgModel.value,
      base_url: isLocal ? "" : els.cfgBaseUrl.value,
      cli_path: isLocal ? els.cfgCliPath.value.trim() : "",
      effort: provider === "codex" ? els.cfgEffort.value : "",
      attach_chart: provider === "codex" && els.cfgAttachChart.checked,
      clear_api_key: clearKey,
    };
  }

  async function submitLlmForm(endpoint, payload) {
    const res = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`);
    return data;
  }

  async function saveLlmConfig(clearKey = false) {
    setLlmFeedback("保存中...");
    try {
      const cfg = await submitLlmForm("/api/llm/config", llmFormPayload(clearKey));
      els.cfgApiKey.value = "";
      applyLlmStatus(cfg);
      setLlmFeedback(clearKey ? "已切回离线规则模式。" : "已保存并立即生效！");
      await refreshAll();
    } catch (err) {
      setLlmFeedback(`保存失败 · ${err.message}`, true);
    }
  }
  els.llmConfigForm.addEventListener("submit", (e) => {
    e.preventDefault();
    saveLlmConfig(false);
  });
  els.cfgClearBtn.addEventListener("click", () => saveLlmConfig(true));
  els.cfgTestBtn.addEventListener("click", async () => {
    const payload = llmFormPayload();
    const testedForm = JSON.stringify(payload);
    els.cfgTestBtn.disabled = true;
    setLlmFeedback("测试连接中...");
    try {
      const data = await submitLlmForm("/api/llm/test", payload);
      if (testedForm !== JSON.stringify(llmFormPayload())) {
        setLlmFeedback("配置已变更，请重新测试当前设置。");
        return;
      }
      if (LOCAL_AGENT_NAMES[payload.provider]) {
        state.testedCli = {
          provider: payload.provider,
          path: payload.cli_path,
          agent: { available: Boolean(data.binary), path: data.binary },
        };
        syncLlmForm();
      }
      const elapsed = data.latency_ms == null ? "" : ` · ${data.latency_ms} ms`;
      if (data.ok) {
        setLlmFeedback(`连接成功${elapsed} · ${data.reply}`, false);
      } else {
        const authFailed = data.failure_kind === "not_logged_in" || isLoginErrorMessage(data.error);
        setLlmFeedback(
          `${authFailed ? "未登录或登录已失效" : "连接失败"}${elapsed} · ${data.error}`,
          true
        );
      }
    } catch (err) {
      setLlmFeedback(`测试失败 · ${err.message}`, true);
    } finally {
      els.cfgTestBtn.disabled = false;
    }
  });

  async function saveDataSourceConfig(clearKeys = false) {
    els.dsFeedback.textContent = "保存中...";
    closeKlineStream();
    const res = await fetch("/api/data-source/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source: els.dsSource.value,
        alpaca_api_key: clearKeys ? "" : els.dsApiKey.value,
        alpaca_api_secret: clearKeys ? "" : els.dsApiSecret.value,
        alpaca_feed: els.dsFeed.value,
        clear_alpaca_keys: clearKeys,
        moomoo_kline_enabled: els.dsMoomooEnabled?.checked,
        moomoo_kline_stream: els.dsMoomooStream?.checked,
        moomoo_kline_autype: els.dsMoomooAutype?.value,
        moomoo_kline_session: els.dsMoomooSession?.value,
        moomoo_kline_max_subs: Number(els.dsMoomooMaxSubs?.value) || 40,
      }),
    });
    if (res.ok) {
      els.dsFeedback.textContent = "数据源配置已保存！";
      els.dsApiKey.value = "";
      els.dsApiSecret.value = "";
      chartSnapshots.clear();
      await loadDataSourceStatus();
      refreshAll();
    } else {
      const out = await res.json().catch(() => ({}));
      els.dsFeedback.textContent = `保存失败: ${out.detail || out.error || `HTTP ${res.status}`}`;
    }
  }
  els.dsConfigForm.addEventListener("submit", (e) => {
    e.preventDefault();
    saveDataSourceConfig(false);
  });
  els.dsClearBtn.addEventListener("click", () => saveDataSourceConfig(true));
  els.dsTestBtn.addEventListener("click", async () => {
    els.dsFeedback.textContent = "正在测试 Alpaca 连接...";
    try {
      const res = await fetch("/api/data-source/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: "alpaca",
          alpaca_api_key: els.dsApiKey.value,
          alpaca_api_secret: els.dsApiSecret.value,
          alpaca_feed: els.dsFeed.value,
        }),
      });
      const out = await res.json().catch(() => ({}));
      if (res.ok && out.ok) {
        els.dsFeedback.textContent = `连接成功: ${out.message || `拿到 ${out.bars ?? 0} 根 K 线`}`;
        els.dsFeedback.classList.remove("neg");
      } else {
        els.dsFeedback.textContent = `连接失败: ${out.error || out.detail || `HTTP ${res.status}`}`;
        els.dsFeedback.classList.add("neg");
      }
    } catch (err) {
      els.dsFeedback.textContent = `连接失败: ${err.message}`;
      els.dsFeedback.classList.add("neg");
    }
  });
  els.dsMoomooTestBtn?.addEventListener("click", async () => {
    els.dsFeedback.textContent = "正在测试 Moomoo OpenD K 线...";
    try {
      const res = await fetch("/api/data-source/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: "moomoo" }),
      });
      const out = await res.json().catch(() => ({}));
      if (res.ok && out.ok) {
        els.dsFeedback.textContent = `Moomoo K 线正常: ${out.message || `拿到 ${out.bars ?? 0} 根`}`;
        els.dsFeedback.classList.remove("neg");
      } else {
        els.dsFeedback.textContent = `Moomoo K 线失败: ${out.error || out.detail || `HTTP ${res.status}`}`;
        els.dsFeedback.classList.add("neg");
      }
      loadMoomooKlineStatus(true);
    } catch (err) {
      els.dsFeedback.textContent = `Moomoo K 线失败: ${err.message}`;
      els.dsFeedback.classList.add("neg");
    }
  });
  els.dsOpenOpendBtn?.addEventListener("click", () => openModal("moomoo"));

  if (window.ResizeObserver) {
    const ro = new ResizeObserver(relayoutCharts);
    ro.observe(els.chartMainWrap);
  }

  els.chartMainWrap.addEventListener("mouseenter", () => {
    state.userHoveringChart = true;
  });
  els.chartMainWrap.addEventListener("mouseleave", () => {
    state.userHoveringChart = false;
  });
  window.addEventListener("beforeunload", closeKlineStream);
  window.addEventListener("pagehide", dockSidebar);

  // Boot
  refreshAll();
  loadAlerts();
  loadWatchlist();
  loadLlmStatus();
  loadDataSourceStatus();
  loadChatSessions();
  loadNewsConfig();
  setInterval(loadAlerts, 30000);
  setInterval(loadWatchlist, 60000);
  state.newsRefreshTimer = setInterval(() => {
    if (!document.hidden) loadNewsBundle(state.symbol, { force: true });
  }, 300000);
})();
