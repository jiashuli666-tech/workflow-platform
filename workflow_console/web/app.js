const PIPELINE_STAGE_IDS = new Set([
  "split",
  "split_check",
  "assets",
  "previz",
  "storyboard",
  "storyboard_check",
]);

const VIEWER_SCOPES = [
  { id: "split", label: "分集 TXT" },
  { id: "assets", label: "资产清单" },
  { id: "asset_gen_flat", label: "全部候选图" },
  { id: "previz", label: "白膜预演" },
  { id: "storyboard", label: "分镜脚本" },
  { id: "storyboard_batch", label: "批量分镜（已完成）" },
  { id: "raw", label: "原始剧本" },
];
const VIEWER_SCOPE_LABELS = {
  split: "分集 TXT",
  assets: "资产清单",
  asset_gen: "分资产文件",
  asset_gen_flat: "全部候选图",
  previz: "白膜预演",
  previz_all: "批量预演概览",
  storyboard: "分镜脚本",
  storyboard_batch: "批量分镜",
  prompts_current: "提示词（现行）",
  prompts_archive: "提示词（归档）",
  raw: "原始剧本",
};

const FALLBACK_BLUEPRINT = {
  groups: [
    {
      id: "pre",
      name: "前期",
      stages: [
        { id: "split", label: "拆集", desc: "按“第N集”拆分整本剧本，先出预览", executor: "pipeline" },
        { id: "split_check", label: "拆集质检", desc: "逐字比对原文", executor: "pipeline" },
        { id: "assets", label: "提资产", desc: "用 magpie 生成资产清单", executor: "pipeline" },
        { id: "asset_gen", label: "生资产", desc: "按资产清单生成人物、场景、道具图", executor: "manual" },
        { id: "previz", label: "白膜预演", desc: "基于已定稿资产生成白膜预演", executor: "pipeline" },
        { id: "storyboard", label: "出分镜", desc: "生成分镜", executor: "pipeline" },
        { id: "storyboard_check", label: "分镜质检", desc: "检查分镜", executor: "pipeline" },
      ],
    },
  ],
  deliverables: [
    { id: "split_txt", label: "分集 TXT", stage: "split", kind: "folder" },
    { id: "asset_manifest", label: "资产清单", stage: "assets", kind: "folder" },
    { id: "asset_images", label: "资产图 / 资产卡", stage: "asset_gen", kind: "manual" },
    { id: "previz_pack", label: "白膜预演包", stage: "previz", kind: "manual" },
    { id: "storyboard_txt", label: "分镜 TXT", stage: "storyboard", kind: "folder" },
  ],
};

let BLUEPRINT = FALLBACK_BLUEPRINT;
let STAGES = [];
let STAGE_MAP = {};

function rebuildStageIndex() {
  STAGES = (BLUEPRINT.groups || []).flatMap((group) => group.stages || []);
  STAGE_MAP = Object.fromEntries(STAGES.map((item) => [item.id, item]));
}

rebuildStageIndex();
const STATUS_TEXT = {
  pending: "待开始",
  running: "运行中",
  needs_confirmation: "待确认",
  done: "已完成",
  error: "未通过",
};

const state = {
  runs: [],
  runId: null,
  run: null,
  models: [],
  modelRecords: [],
  modelStatuses: {},
  account: null,
  accountLoginRequired: false,
  accountBusy: false,
  envCheck: null,
  setupWarning: "",
  executorBusy: null,
  executorResults: {},
  executorBgmAction: "config",
  executorBgmDraft: "",
  executorVideoDraft: "",
  model: localStorage.getItem("pipeline-model") || "workbuddy/auto",
  autoRun: localStorage.getItem("pipeline-auto") === "1",
  view: localStorage.getItem("workbench-view") || "dashboard",
  collapsed: new Set(),
  sidebarHidden: localStorage.getItem("pipeline-sidebar-hidden") === "1",
  busy: null,
  external: null,
  chatBusy: false,
  chatPending: null,
  messageQueue: [],
  queueProcessing: false,
  busyTimer: null,
  progress: null,
  progressTimer: null,
  presenceTimer: null,
  batchTimer: null,
  batchBusy: false,
  pendingStoryboardRetry: null,
  repairBusy: false,
  hanshuang: null,
  hanshuangBusy: false,
  hanshuangAssetSelected: new Set(),
  hanshuangAssetPlanToken: null,
  hanshuangAssetSelections: {},
  hanshuangAssetFilter: "",
  hanshuangAssetType: "全部",
  hanshuangAssetViewRegion:
    localStorage.getItem("hanshuang-asset-region") || null,
  hanshuangAssetPlanBusy: new Set(),
  hanshuangAssetActiveRegions: new Set(),
  hanshuangAssetImportTimer: null,
  voiceBusy: false,
  qcBusy: false,
  coverBusy: false,
  coverPlan: null,
  coverDraft: {},
  highlightDraft: {},
  subtitleSummary: null,
  subtitleFailure: null,
  subtitleBusy: false,
  subtitleError: "",
  subtitleLoadedFor: null,
  subtitleTimer: null,
  subtitleCheck: null,
  subtitleCheckBusy: false,
  dataExport: { kind: "cost", busy: false, report: null, error: "" },
  assetPollTimer: null,
  assetBusy: false,
  assetGenEntities: [],
  assetGenSelected: new Set(),
  assetCandidateExpanded: new Set(),
  assetCandidatePreview: {},
  assetPreviewSlides: [],
  assetPreviewIndex: 0,
  assetPreviewZoom: 1,
  assetPreviewPanX: 0,
  assetPreviewPanY: 0,
  assetPreviewVersionSnapshot: null,
  assetPhotoshopSessions: {},
  photoshopPollTimer: null,
  photoshopBusy: false,
  photoshopMissTicks: {},
  photoshopSeenRunning: {},
  assetQuickModifyTarget: null,
  assetRegenerateMode: false,
  assetHistoryItems: [],
  assetHistoryArchives: [],
  assetHistorySelected: new Set(),
  assetViewMode: localStorage.getItem("asset-view-mode") || "list",
  missingReport: null,
  missingSelected: new Set(),
  missingTypeOverrides: {},
  storyboardRerunSelected: new Set(),
  repairTarget: null,
  repairBusy: false,
  styleDraft: null,
  styleBusy: false,
  stylePromptItems: [],
  styleLibraryImages: [],
  promptLibrary: { current: [], archive: [], selected: null },
  assetViewerCount: 0,
  lastRenderSignature: null,
  viewer: {
    open: localStorage.getItem("viewer-open") === "1",
    collapsed: localStorage.getItem("viewer-collapsed") === "1",
    scope: localStorage.getItem("viewer-scope") || "previz",
    items: [],
    selected: null,
  },
  focusStage: null,
  editStage: null,
  uploadFile: null,
  agentEpisode: null,
  agentMessages: [],
  agentContentCache: {},
  agentLoading: {},
  agentPopoverSignature: null,
  agentViewSignature: null,
  agentClockTimer: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function formatText(value) {
  return escapeHtml(value).replaceAll("\n", "<br>");
}

function toast(message) {
  const el = $("toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.remove("show"), 2600);
}

function fmtTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

function statusText(status) {
  return STATUS_TEXT[status] || "待开始";
}

function stageStatus(name) {
  const pipeline = state.run?.stages?.[name];
  if (pipeline) return pipeline.status || "pending";
  const manual = state.run?.manual_stages?.[name];
  if (manual?.status) return manual.status;
  return "pending";
}

function stageResult(name) {
  return state.run?.stages?.[name]?.result || {};
}

function previzPrerequisite() {
  if (stageStatus("assets") !== "done") {
    return { ok: false, message: "先确认提资产清单入库" };
  }
  const groups = assetGroups();
  if (groups.location?.status !== "approved") {
    return {
      ok: false,
      message:
        groups.location?.status === "ready"
          ? "场景候选已回齐，点「场景先通过」后即可预演"
          : `场景组还没回齐，还差 ${groups.location?.remaining || 0} 个`,
    };
  }
  return { ok: true, message: "" };
}

function assetProgress() {
  const result = stageResult("asset_gen");
  const manifestCounts = stageResult("assets").counts || {};
  const counts = {
    character:
      Number(result.entity_counts?.character || 0) ||
      Number(manifestCounts["人物"] || 0),
    location:
      Number(result.entity_counts?.location || 0) ||
      Number(manifestCounts["场景"] || 0),
    item:
      Number(result.entity_counts?.item || 0) ||
      Number(manifestCounts["道具"] || 0),
  };
  const total = Object.values(counts).reduce(
    (sum, value) => sum + (Number(value) || 0),
    0
  );
  const keys = new Set();
  for (const item of result.candidates || []) {
    keys.add(`${item.entity_type}:${item.name}`);
  }
  for (const item of result.user_final || []) {
    if (item.matched) keys.add(`${item.entity_type}:${item.name}`);
  }
  const ready = total ? Math.min(total, keys.size) : keys.size;
  return {
    total,
    ready,
    remaining: Math.max(0, total - ready),
    jobs: (result.jobs || []).length,
    queue: (result.queue || []).length,
    candidates: (result.candidates || []).length,
    finals: (result.user_final || []).length,
  };
}

function assetGroups(result = stageResult("asset_gen")) {
  const counts = result.entity_counts || stageResult("assets").counts || {};
  const candidateNames = { character: new Set(), location: new Set(), item: new Set() };
  const finalNames = { character: new Set(), location: new Set(), item: new Set() };
  for (const item of result.candidates || []) {
    if (candidateNames[item.entity_type]) candidateNames[item.entity_type].add(item.name);
  }
  for (const item of result.user_final || []) {
    if (item.matched && finalNames[item.entity_type]) {
      finalNames[item.entity_type].add(item.name);
    }
  }
  const saved = result.asset_groups || {};
  const countValue = {
    character: counts.character ?? counts["人物"],
    location: counts.location ?? counts["场景"],
    item: counts.item ?? counts["道具"],
  };
  const labels = { character: "人物", location: "场景", item: "道具" };
  const groups = {};
  for (const type of ["character", "location", "item"]) {
    const total = Number(countValue[type] || 0);
    const ready =
      type === "character"
        ? finalNames.character.size
        : new Set([...candidateNames[type], ...finalNames[type]]).size;
    let status = saved[type]?.status || "pending";
    if (status !== "approved" && total && ready >= total) status = "ready";
    groups[type] = {
      label: labels[type],
      total,
      ready: Math.min(total || ready, ready),
      candidate_ready: Math.min(
        total || candidateNames[type].size,
        candidateNames[type].size
      ),
      remaining: Math.max(0, total - ready),
      status,
    };
  }
  return groups;
}

function assetGroupBoard(result = stageResult("asset_gen")) {
  const groups = assetGroups(result);
  const types = ["character", "location", "item"];
  let pendingAction = null;
  const chips = types
    .map((type) => {
      const group = groups[type];
      if (!group.total) return "";
      const approved = group.status === "approved";
      const ready = group.status === "ready";
      const needsReview =
        type === "character" &&
        !approved &&
        !ready &&
        group.candidate_ready >= group.total;
      if ((needsReview || ready) && !pendingAction) {
        pendingAction = { type, group, needsReview };
      }
      const detail = approved
        ? "已通过"
        : type === "character"
          ? `终稿 ${group.ready}/${group.total}${
              group.remaining ? ` · 差 ${group.remaining}` : ""
            }`
          : `回图 ${group.candidate_ready}/${group.total}${
              group.remaining ? ` · 差 ${group.remaining}` : ""
            }`;
      return `<span class="asset-group-chip ${
        approved ? "approved" : needsReview || ready ? "ready" : "waiting"
      }">
        <span class="asset-group-dot ${type}"></span>
        <b>${group.label}</b>
        <span>${detail}</span>
      </span>`;
    })
    .join("");
  const action = pendingAction
    ? `<button class="mini-btn" type="button" data-action="${
        pendingAction.needsReview
          ? "asset-review-character"
          : "asset-approve-group"
      }" data-group="${pendingAction.type}">${
        pendingAction.type === "character"
          ? "人物终审"
          : `${pendingAction.group.label}通过`
      }</button>`
    : "";
  return `<div class="asset-group-strip">${chips}${action}</div>`;
}

function assetShortfallPanel(result = stageResult("asset_gen")) {
  const groups = assetGroups(result);
  const types = ["character", "location", "item"].filter(
    (type) => groups[type].remaining > 0
  );
  if (!types.length) return "";
  const total = types.reduce(
    (sum, type) => sum + groups[type].remaining,
    0
  );
  const labels = { character: "人物", location: "场景", item: "道具" };
  return `<div class="asset-shortfall">
    <div class="asset-shortfall-head">
      <span>还有 <b>${total}</b> 个资产未完成</span>
      <span>点开可直接查看名单并补齐</span>
    </div>
    <div class="asset-shortfall-list">${types
      .map(
        (type) => `<button class="asset-shortfall-chip" type="button" data-action="asset-open-unfinished" data-type="${type}">
          <b>${labels[type]}</b>
          <span>${groups[type].remaining} 个未完成</span>
          <i>查看 ›</i>
        </button>`
      )
      .join("")}</div>
  </div>`;
}

function stageStatusText(stage, status) {
  if (!state.run) return "待开始";
  if (stage?.executor === "manual" && status === "pending") return "待开始";
  if (stage?.executor === "manual" && status === "done") return "已完成";
  return statusText(status);
}

function isApplicable(stage) {
  if (!stage) return false;
  if (!stage.styles || !state.run) return true;
  return stage.styles.includes(state.run.style);
}

function applicableStages() {
  return STAGES.filter(isApplicable);
}

function nextStage() {
  for (const stage of applicableStages()) {
    const status = stageStatus(stage.id);
    if (status !== "done") return { stage, status };
  }
  return null;
}

function activeProcess() {
  if (state.busy) return state.busy;
  if (state.external) return state.external;
  if (!state.run) return null;
  const running = applicableStages().find((stage) => stageStatus(stage.id) === "running");
  if (!running) return null;
  const started = Date.parse(state.run.stages?.[running.id]?.updated_at || "");
  return {
    stage: running.id,
    started: Number.isNaN(started) ? Date.now() : started,
    external: true,
  };
}

function styleLabel(run) {
  return run?.style_dir || (run?.style === "3d" ? "3D漫" : "仿真人");
}

async function apiJson(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.account) {
    headers["X-Actor-Id"] = state.account.id || "";
    const actorName =
      state.account.executor_name ||
      state.account.display_name ||
      state.account.username ||
      "";
    headers["X-Actor-Name"] = actorName ? encodeURIComponent(actorName) : "";
  }
  const response = await fetch(path, {
    cache: "no-store",
    ...options,
    headers,
  });
  let data = null;
  try {
    data = await response.json();
  } catch {
    throw new Error(`${response.status} ${response.statusText}`);
  }
  if (!response.ok && !data?.error) {
    throw new Error(data?.error || `${response.status} ${response.statusText}`);
  }
  // 会话失效（不是「没有权限」，而是「没登录」）：停掉所有需要身份的后台轮询，
  // 只弹一次登录框。否则未登录的客户端会每 20 秒发一次 401、反复打断工作。
  if (response.status === 401 && data?.requires_login) {
    handleSessionExpired();
  }
  return data;
}

let sessionExpiredHandled = false;

function stopSessionScopedTimers() {
  stopPresenceHeartbeat();
  stopPhotoshopPolling();
  stopAssetPolling();
  stopBusyTimer();
  stopProgressPolling();
  if (state.hanshuangAssetImportTimer) {
    clearInterval(state.hanshuangAssetImportTimer);
    state.hanshuangAssetImportTimer = null;
  }
  if (state.batchTimer) {
    clearInterval(state.batchTimer);
    state.batchTimer = null;
  }
}

function handleSessionExpired(hint = {}) {
  setAccountToken("");
  state.account = null;
  state.accountLoginRequired = true;
  stopSessionScopedTimers();
  if (sessionExpiredHandled) return;
  sessionExpiredHandled = true;
  showLoginModal(hint);
}

function accountToken() {
  try {
    return localStorage.getItem("workbench-account-token") || "";
  } catch {
    return "";
  }
}

function setAccountToken(token) {
  try {
    if (token) localStorage.setItem("workbench-account-token", token);
    else localStorage.removeItem("workbench-account-token");
  } catch {}
}

function accountHeaders(extra = {}) {
  const headers = { ...extra };
  const token = accountToken();
  if (token) headers["X-Session-Token"] = token;
  return headers;
}

// 「对外监听 + 还没设密码」时挂一条顶部横幅。
// 只在后端给了 setup_warning 时出现；设完密码后下一轮 bootstrap 自然消失。
function renderSecurityBanner() {
  const banner = $("security-banner");
  const text = $("security-banner-text");
  if (!banner || !text) return;
  const warning = state.setupWarning || "";
  text.textContent = warning;
  banner.classList.toggle("hidden", !warning);
}

function applyAccountUser(user, session = null) {
  if (!user) return;
  sessionExpiredHandled = false;
  state.account = user;
  if (session?.token) setAccountToken(session.token);
  const initials = user.initials || "我";
  $("profile-initials").textContent = initials;
  $("profile").style.background = user.avatar_color || "#72867a";
  $("profile").style.color = "#fff";
  $("profile-popover-name").textContent = user.display_name || user.username;
  $("profile-popover-role").textContent = `${
    user.role_label || "成员"
  } · ${user.team_name || "我的工作台"}`;
  $("profile-popover-login").textContent = user.has_password
    ? `账号密码已设置 · @${user.username}`
    : "本机自动登录 · 尚未设置密码";
  if ($("account-modal")) {
    $("account-avatar").textContent = initials;
    $("account-avatar").style.background = user.avatar_color || "#72867a";
    $("account-display-name").textContent = user.display_name || user.username;
    $("account-hero-meta").textContent = `${user.role_label || "成员"} · ${
      user.team_name || "我的工作台"
    }${user.title ? ` · ${user.title}` : ""}`;
    $("account-session-badge").textContent = user.has_password
      ? "账号密码登录"
      : "本机自动登录";
    $("account-display-input").value = user.display_name || "";
    $("account-executor-input").value =
      user.executor_name || user.display_name || "";
    $("account-username-input").value = user.username || "";
    $("account-title-input").value = user.title || "";
    $("account-team-input").value = user.team_name || "我的工作台";
    $("account-email-input").value = user.email || "";
    $("account-color-input").value = user.avatar_color || "#72867a";
    $("account-password-note").textContent = user.has_password
      ? "密码已设置。修改密码需要输入当前密码。"
      : "尚未设置登录密码。设置后，其他成员可以使用账号密码登录。";
    $("account-session-info").innerHTML = [
      `账号：@${escapeHtml(user.username || "")}`,
      `执行者：${escapeHtml(user.executor_name || user.display_name || "未设置")}`,
      `角色：${escapeHtml(user.role_label || "成员")}`,
      `创建：${escapeHtml(user.created_at || "-")}`,
      `最近登录：${escapeHtml(user.last_login_at || "-")}`,
    ].join("<br>");
  }
}

async function loadAccount() {
  try {
    const data = await apiJson("/api/account/bootstrap", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Session-Token": accountToken(),
      },
      body: JSON.stringify({ token: accountToken() }),
    });
    if (data.requires_setup) {
      state.accountLoginRequired = true;
      stopSessionScopedTimers();
      showLoginModal(data.owner_hint || {});
      $("login-status").textContent =
        data.error || "请先在本机设置所有者登录密码";
      return false;
    }
    if (!data.ok) throw new Error(data.error || "账号读取失败");
    // 服务对外监听且所有者还没设密码时，后端会带一条 setup_warning。
    // 挂在界面上，比只打日志有用 —— 启动脚本把 stdout 直接丢了。
    state.setupWarning = data.setup_warning || "";
    renderSecurityBanner();
    if (data.requires_login) {
      state.accountLoginRequired = true;
      setAccountToken("");
      stopSessionScopedTimers();
      sessionExpiredHandled = true;
      showLoginModal(data.owner_hint || {});
      return false;
    }
    state.accountLoginRequired = false;
    applyAccountUser(data.user, data.session);
    startPresenceHeartbeat();
    return true;
  } catch (error) {
    $("profile-popover-login").textContent = `账号读取失败：${error.message}`;
    return false;
  }
}

function presenceActivity() {
  const active = activeProcess();
  if (active) {
    return `执行 ${STAGE_MAP[active.stage]?.label || active.stage}`;
  }
  const next = nextStage();
  if (next) return `查看 ${next.stage.label}`;
  return "使用工作台";
}

async function sendPresence() {
  if (!state.account) return false;
  try {
    await apiJson("/api/team/presence", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        project_id: state.runId || "",
        activity: presenceActivity(),
      }),
    });
    return true;
  } catch {
    return false;
  }
}

function startPresenceHeartbeat() {
  stopPresenceHeartbeat();
  void sendPresence();
  state.presenceTimer = setInterval(() => {
    void sendPresence();
  }, 20000);
}

function stopPresenceHeartbeat() {
  if (state.presenceTimer) clearInterval(state.presenceTimer);
  state.presenceTimer = null;
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) void sendPresence();
});

function showLoginModal(hint = {}) {
  // 已经弹着就别重置表单 —— 用户输到一半被清空比弹窗更打断人。
  if (!$("login-modal").classList.contains("hidden")) return;
  const joinCode = new URLSearchParams(location.search).get("join") || "";
  $("account-modal").classList.add("hidden");
  $("login-username").value = hint.username || "owner";
  $("login-password").value = "";
  $("login-status").textContent = "";
  $("login-join-code").value = joinCode;
  $("login-join-username").value = "";
  $("login-join-name").value = "";
  $("login-join-password").value = "";
  $("login-join-status").textContent = "";
  $("login-join-submit").disabled = false;
  $("login-join-block").open = Boolean(joinCode);
  $("login-hint-name").textContent = hint.display_name
    ? `${hint.display_name} · @${hint.username}`
    : "所有者账号";
  $("login-modal").classList.remove("hidden");
  setTimeout(
    () => (joinCode ? $("login-join-username") : $("login-password")).focus(),
    50
  );
}

async function loginAccount() {
  if (state.accountBusy) return false;
  const username = $("login-username").value.trim();
  const password = $("login-password").value;
  if (!username || !password) {
    $("login-status").textContent = "请输入用户名和密码";
    return false;
  }
  state.accountBusy = true;
  $("login-submit").disabled = true;
  $("login-status").textContent = "正在登录…";
  try {
    const data = await apiJson("/api/account/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (!data.ok) throw new Error(data.error || "登录失败");
    applyAccountUser(data.user, data.session);
    state.accountLoginRequired = false;
    closeModal("login-modal");
    $("login-status").textContent = "";
    toast(`已登录：${data.user.display_name}`);
    await loadWorkspaceData();
    startPresenceHeartbeat();
    return true;
  } catch (error) {
    $("login-status").textContent = error.message;
    return false;
  } finally {
    state.accountBusy = false;
    $("login-submit").disabled = false;
  }
}

async function registerWithInvite() {
  if (state.accountBusy) return false;
  const code = $("login-join-code").value.trim().toUpperCase();
  const username = $("login-join-username").value.trim();
  const displayName = $("login-join-name").value.trim();
  const password = $("login-join-password").value;
  if (!code) {
    $("login-join-status").textContent = "请输入邀请码";
    return false;
  }
  if (!/^[A-Za-z0-9_.-]{3,32}$/.test(username)) {
    $("login-join-status").textContent = "用户名需为 3-32 位字母、数字或 . _ -";
    return false;
  }
  if (password.length < 8) {
    $("login-join-status").textContent = "密码至少 8 位";
    return false;
  }
  state.accountBusy = true;
  $("login-join-submit").disabled = true;
  $("login-join-status").textContent = "正在注册…";
  try {
    const data = await apiJson("/api/team/join", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        code,
        username,
        display_name: displayName || username,
        password,
      }),
    });
    if (!data.ok) throw new Error(data.error || "邀请码注册失败");
    applyAccountUser(data.user, data.session);
    state.accountLoginRequired = false;
    closeModal("login-modal");
    $("login-join-status").textContent = "";
    const url = new URL(location.href);
    url.searchParams.delete("join");
    history.replaceState({}, "", url);
    toast(`已加入：${data.user.display_name} · ${data.user.role_label}`);
    await loadWorkspaceData();
    return true;
  } catch (error) {
    $("login-join-status").textContent = error.message;
    return false;
  } finally {
    state.accountBusy = false;
    $("login-join-submit").disabled = false;
  }
}

async function openAccountModal() {
  $("profile-popover").classList.add("hidden");
  if (!state.account) {
    const ok = await loadAccount();
    if (!ok) return;
  }
  applyAccountUser(state.account);
  $("account-save-status").textContent = "";
  $("account-password-status").textContent = "";
  $("account-current-password").value = "";
  $("account-new-password").value = "";
  $("account-confirm-password").value = "";
  $("account-modal").classList.remove("hidden");
  void loadDeviceScan();
  void loadEnvCheck();
  // owner/admin 才有这一区；普通成员接口返回 ok:false，界面自动留空
  void loadTeam();
}

function deviceStatusMeta(item) {
  if (item.running) return { className: "running", label: "运行中" };
  if (item.installed) return { className: "installed", label: "已安装" };
  return { className: "missing", label: "未找到" };
}

function renderDeviceScan(data) {
  const list = $("device-list");
  const summary = $("device-summary");
  const hint = $("device-agent-hint");
  if (!list || !summary) return;
  const device = data.device || {};
  const software = data.software || [];
  const isAgent = data.source === "agent";
  const missingAgent = Boolean(data.agent_missing);
  const sourceLabel = isAgent
    ? "当前电脑 · 设备代理"
    : missingAgent
      ? "工作台主机 · 当前电脑未接入代理"
      : "工作台主机";
  summary.innerHTML = [
    sourceLabel,
    `主机 ${device.hostname || "-"}`,
    `用户 ${device.username || "-"}`,
    `${device.os || "Windows"} · ${device.arch || ""}`.trim(),
    `IP ${device.local_ip || "-"}`,
    `已识别 ${software.filter((item) => item.installed || item.running).length} 项`,
  ]
    .map((text) => `<span>${escapeHtml(text)}</span>`)
    .join("");
  if (hint) {
    if (missingAgent) {
      hint.classList.remove("hidden");
      hint.innerHTML = `<b>当前访问电脑未接入设备代理</b>
        <span>下面显示的是工作台主机 ${escapeHtml(
          device.hostname || ""
        )} 的信息。下载客户端 ZIP，解压后双击 WorkFlowDeviceClient.exe，客户端会自动上报并自动更新。</span>
        <span class="device-agent-actions">
          <button class="mini-btn" type="button" data-device-agent-download>下载配置包</button>
          <button class="mini-btn" type="button" data-device-agent-exe>仅下载 EXE</button>
          <button class="mini-btn" type="button" data-device-agent-token>复制设备令牌</button>
        </span>`;
    } else if (isAgent) {
      hint.classList.remove("hidden");
      hint.innerHTML = `<b>设备代理在线</b><span>当前面板显示这台电脑自己的软件；最近上报 ${escapeHtml(
        data.scanned_at || data.agent?.last_seen || "-"
      )}。</span>`;
    } else {
      hint.classList.add("hidden");
      hint.innerHTML = "";
    }
  }
  const directoryKeys = {
    hanshuang: "hanshuang_data",
    jianying: "jianying_drafts",
    zizi: "zizi_data",
    magpie: "magpie_models",
  };
  list.innerHTML = software.length
    ? software
        .map((item) => {
          const status = deviceStatusMeta(item);
          const activation = item.activation?.present
            ? `<div class="device-activation">激活：${escapeHtml(
                item.activation.masked || "已检测 · 内容隐藏"
              )}${item.activation.updated_at ? ` · ${escapeHtml(item.activation.updated_at)}` : ""}</div>`
            : "";
          const service = item.service?.port
            ? `<div class="device-service">端口 ${item.service.port} · ${
                item.service.online ? "在线" : "离线"
              }</div>`
            : "";
          const key = directoryKeys[item.id];
          const actions = key
            ? `<div class="device-actions"><button class="mini-btn" type="button" data-device-open="${key}">打开目录</button></div>`
            : "";
          return `<div class="device-card ${status.className}">
            <div class="device-card-head">
              <span class="device-status-dot"></span>
              <span class="device-name">${escapeHtml(item.name || "未命名")}</span>
              ${item.version ? `<span class="device-version">v${escapeHtml(item.version)}</span>` : ""}
              <span class="device-state">${status.label}</span>
            </div>
            <div class="device-detail">${escapeHtml(item.detail || item.category || "")}</div>
            ${item.exe ? `<div class="device-path" title="${escapeHtml(item.exe)}">${escapeHtml(item.exe)}</div>` : ""}
            ${activation}
            ${service}
            ${actions}
          </div>`;
        })
        .join("")
    : `<div class="viewer-empty">没有识别到本机软件。</div>`;
}

async function copyDeviceAgentCommand() {
  try {
    const data = await apiJson("/api/device/agent_setup");
    if (!data.ok) throw new Error(data.error || "读取接入命令失败");
    const text =
      `# 在 device_agent_bundle 文件夹内运行\n${data.command}`;
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.append(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    toast("设备代理接入命令已复制");
  } catch (error) {
    toast(`复制失败：${error.message}`);
  }
}

async function copyDeviceToken() {
  try {
    const data = await apiJson("/api/device/agent_setup");
    if (!data.ok || !data.token) {
      throw new Error(data.error || "读取设备令牌失败");
    }
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(data.token);
    } else {
      const area = document.createElement("textarea");
      area.value = data.token;
      document.body.append(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    toast("设备令牌已复制");
  } catch (error) {
    toast(`复制失败：${error.message}`);
  }
}

async function loadDeviceScan(force = false) {
  const list = $("device-list");
  if (!list) return false;
  const button = $("device-refresh");
  if (button) button.disabled = true;
  list.innerHTML = `<div class="viewer-empty">正在扫描本机软件…</div>`;
  try {
    const data = await apiJson(
      `/api/device/scan?refresh=${force ? "1" : "0"}`
    );
    if (!data.ok) throw new Error(data.error || "扫描失败");
    renderDeviceScan(data);
    return true;
  } catch (error) {
    list.innerHTML = `<div class="viewer-empty">扫描失败：${escapeHtml(
      error.message
    )}</div>`;
    return false;
  } finally {
    if (button) button.disabled = false;
  }
}

function envCheckRow(item) {
  const ok = Boolean(item?.ok);
  const optional = Boolean(item?.optional);
  const state = ok ? "正常" : optional ? "未配置" : "异常";
  const stateClass = ok ? "ok" : optional ? "optional" : "bad";
  const detail = String(item?.detail || "");
  const name = escapeHtml(item?.name || "");
  const title = escapeHtml(detail);
  return `<div class="env-check-item ${stateClass}">
    <span class="env-check-dot"></span>
    <span class="env-check-name">${name}</span>
    <span class="env-check-state">${state}</span>
    <span class="env-check-detail" title="${title}">${title}</span>
  </div>`;
}

// ===== 项目级协同（M3 前端）=====
// 后端按 docs/项目协同架构_20261127.md 第十节契约提供：
// /api/projects 每项带 owner_id / my_role / members[]（含在线状态）。
// 前端不做任何权限判断：接口没返回的项目列表里就没有，被拒按后端原文提示。

function projectMemberStack(members) {
  const rows = Array.isArray(members) ? members : [];
  if (!rows.length) return "";
  const shown = rows.slice(0, 4);
  const extra = rows.length - shown.length;
  const chips = shown
    .map(
      (member) =>
        `<span class="pm-avatar${member.online ? " on" : ""}" title="${escapeHtml(
          `${member.display_name || ""} · ${member.role_label || ""}${member.online ? " · 在线" : ""}`
        )}" style="background:${escapeHtml(member.avatar_color || "#72867a")}">${escapeHtml(
          member.initials || "成"
        )}</span>`
    )
    .join("");
  const more = extra > 0 ? `<span class="pm-avatar pm-more">+${extra}</span>` : "";
  return `<span class="pm-stack">${chips}${more}</span>`;
}

function projectBadge(project) {
  const role = String(project.my_role || "");
  if (role === "owner") return `<span class="pm-badge owner">我创建的</span>`;
  if (role === "editor") return `<span class="pm-badge editor">编辑</span>`;
  if (role === "viewer") return `<span class="pm-badge viewer">只读</span>`;
  return "";
}

// ===== M3：项目卡片上的「设为私密」+「邀请进项目」=====
// 后端契约（OpenCode 17:27 抽的实表，别按定稿的"统一 pid"写）：
//   GET  /api/project/members?pid=            （query）
//   POST /api/project/visibility              （body: project_id + visibility）
//   POST /api/project/invite → /api/team/invite（body: project_ids + role/有效期/次数）

function currentProjectMeta() {
  const run = state.run || state.runs.find((item) => item.id === state.runId);
  if (!run) return null;
  return {
    projectId: String(run.project_id || ""),
    myRole: String(run.my_role || ""),
    visibility: String(run.visibility || ""),
  };
}

function canManageCurrentProject() {
  const meta = currentProjectMeta();
  return Boolean(meta && (meta.myRole === "owner" || state.account?.role === "owner" || state.account?.role === "admin"));
}

function renderProjectCollab() {
  const wrap = $("project-collab");
  const meta = currentProjectMeta();
  const toggle = $("project-visibility-toggle");
  const show = Boolean(meta && meta.projectId && canManageCurrentProject());
  if (wrap) wrap.classList.toggle("hidden", !show);
  // 窄屏顶部放不下这两个按钮，同一入口在头像菜单里也放一份。
  const moreVisibility = $("more-visibility");
  const moreInvite = $("more-invite");
  moreVisibility?.classList.toggle("hidden", !show);
  moreInvite?.classList.toggle("hidden", !show);
  if (!show || !toggle) return;
  const isPrivate = meta.visibility === "private";
  toggle.textContent = isPrivate ? "设为团队可见" : "设为私密";
  if (moreVisibility) {
    moreVisibility.textContent = isPrivate ? "恢复团队可见" : "设为私密";
  }
  toggle.title = isPrivate
    ? "现在只有成员能看这部剧；点一下恢复全员可见"
    : "现在所有登录成员都能看这部剧；点一下只保留成员可见";
}

async function toggleProjectVisibility() {
  const meta = currentProjectMeta();
  if (!meta?.projectId) return;
  const goingPrivate = meta.visibility !== "private";
  const label = goingPrivate ? "设为私密" : "恢复团队可见";
  const detail = goingPrivate
    ? "没被邀请进这部剧的人会立刻看不到它（项目还在，随时可恢复）。"
    : "所有登录成员都会重新看到这部剧。";
  if (!window.confirm(`${label}？\n${detail}`)) return;
  try {
    const data = await apiJson("/api/project/visibility", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        project_id: meta.projectId,
        visibility: goingPrivate ? "private" : "team",
      }),
    });
    if (!data.ok) throw new Error(data.error || "操作失败");
    const run = state.runs.find((item) => item.id === state.runId);
    if (run) run.visibility = goingPrivate ? "private" : "team";
    renderProjectCollab();
    toast(goingPrivate ? "已设为私密" : "已恢复团队可见");
  } catch (error) {
    toast(`操作失败：${error.message}`);
  }
}

function renderProjectInviteMembers(data) {
  const list = $("team-invite-members");
  if (!list) return;
  const rows = Array.isArray(data.members) ? data.members : [];
  list.innerHTML = rows
    .map(
      (member) => `<div class="team-member${member.online ? " online" : ""}">
        <span class="team-avatar" style="background:${escapeHtml(member.avatar_color || "#72867a")}">${escapeHtml(member.display_name?.slice(0, 1) || "成")}</span>
        <span class="team-main"><b>${escapeHtml(member.display_name)}</b>
        <small>${member.online ? "在线" : "离线"}${member.is_owner ? " · 项目创建者" : ""}</small></span>
        <span class="team-role">${escapeHtml(member.role === "owner" ? "所有者" : member.role === "editor" ? "编辑" : "只读")}</span>
      </div>`
    )
    .join("");
}

async function openProjectInvite() {
  const meta = currentProjectMeta();
  if (!meta?.projectId) return;
  const modal = $("project-invite-modal");
  if (!modal) return;
  // 头像墙数据来自团队摘要；如果用户没先开过账号面板，这里要自己拉一次，
  // 否则第一次打开就是空墙（Gemini 截图时踩到的真实体验问题）。
  if (!Array.isArray(state.team?.members)) {
    await loadTeam();
  }
  $("project-invite-status").textContent = "";
  $("project-invite-result").innerHTML = "";
  modal.classList.remove("hidden");
  try {
    const data = await apiJson(
      `/api/project/members?pid=${encodeURIComponent(meta.projectId)}`
    );
    if (!data.ok) throw new Error(data.error || "读取失败");
    $("project-invite-visibility").textContent =
      data.visibility === "private" ? "仅成员可见" : "团队可见";
    renderProjectInviteMembers(data);
    renderInviteAvatarWall(meta.projectId, data);
  } catch (error) {
    $("project-invite-status").textContent = error.message;
  }
}

async function createProjectInviteCode() {
  const meta = currentProjectMeta();
  const status = $("project-invite-status");
  if (!meta?.projectId || !status) return;
  const role = $("project-invite-role")?.value || "editor";
  const hours = Number($("project-invite-hours")?.value) || 72;
  const uses = Number($("project-invite-uses")?.value) || 1;
  status.textContent = "生成中…";
  try {
    const data = await apiJson("/api/team/invite", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        role,
        expires_hours: hours,
        max_uses: uses,
        project_ids: [meta.projectId],
      }),
    });
    if (!data.ok) throw new Error(data.error || "生成失败");
    const code = data.invite?.code || "";
    $("project-invite-result").innerHTML = `<code>${escapeHtml(code)}</code>`;
    try {
      await navigator.clipboard.writeText(code);
      status.textContent = "已复制";
    } catch {
      status.textContent = "请手动复制";
    }
  } catch (error) {
    status.textContent = error.message;
  }
}

function renderEnvCheck(data) {
  const list = $("env-check-list");
  const summary = $("env-check-summary");
  if (!list || !summary) return;
  const checks = Array.isArray(data?.checks) ? data.checks : [];
  summary.classList.remove("ok", "bad");
  summary.classList.remove("partial");
  if (!checks.length) {
    summary.textContent = "没有拿到检测结果。";
    list.innerHTML = "";
    return;
  }
  // 可选依赖（magpie、寒霜、剪映、业务路径）在新机器上没配置是正常的，
  // 单独算「未配置」，不进异常；摘要只按必需项给红绿。
  const requiredFailed = checks.filter((item) => !item.ok && !item.optional);
  const optionalFailed = checks.filter((item) => !item.ok && item.optional);
  const passed = checks.filter((item) => item.ok);
  const optionalMissing = optionalFailed.length;
  if (requiredFailed.length) {
    summary.classList.add("bad");
    summary.textContent = `${requiredFailed.length} 项异常 · 共 ${checks.length} 项，异常项已排在最前`;
  } else if (optionalMissing) {
    summary.classList.add("partial");
    summary.textContent = `必需项全部正常 · ${optionalMissing} 项可选依赖未配置（不影响基本使用）· 共 ${checks.length} 项`;
  } else {
    summary.classList.add("ok");
    summary.textContent = `全部正常 · 共 ${checks.length} 项`;
  }
  // 排序：异常最前，其次未配置的可选依赖，再是正常项
  const rank = (item) => (item.ok ? 2 : item.optional ? 1 : 0);
  list.innerHTML = [...checks].sort((a, b) => rank(a) - rank(b)).map(envCheckRow).join("");
}

async function loadEnvCheck() {
  const list = $("env-check-list");
  const summary = $("env-check-summary");
  const button = $("env-check-refresh");
  if (!list || !summary) return false;
  state.envCheck = null;
  if (button) button.disabled = true;
  summary.classList.remove("ok", "bad");
  summary.classList.remove("partial");
  summary.textContent = "正在检测…";
  list.innerHTML = `<div class="viewer-empty">正在检测路径与依赖…</div>`;
  try {
    const data = await apiJson("/api/config/check");
    if (!Array.isArray(data?.checks)) {
      throw new Error(data?.error || "检测失败");
    }
    state.envCheck = data;
    renderEnvCheck(data);
    return true;
  } catch (error) {
    summary.classList.remove("ok", "bad");
    summary.textContent = "检测失败";
    list.innerHTML = `<div class="viewer-empty">检测失败：${escapeHtml(
      error.message
    )}</div>`;
    return false;
  } finally {
    if (button) button.disabled = false;
  }
}

// ===== 项目成员与协同（账号面板）=====
// 后端现成：/api/team/summary（成员+在线+活动）、/api/team/invite、
// /api/team/members/role、/api/team/members/remove。这里只做展示和操作。

function teamMemberRow(member, canManage, meId) {
  const onlineDot = `<span class="team-dot ${member.online ? "on" : "off"}"></span>`;
  const status = member.online
    ? escapeHtml(member.activity || "在线")
    : `最后在线 ${escapeHtml(member.last_seen_at || "-")}`;
  const self = member.user_id === meId;
  const controls = canManage && !self
    ? `<select data-team-role="${escapeHtml(member.user_id)}" aria-label="修改角色">
        ${["editor", "viewer", "admin"]
          .map(
            (role) =>
              `<option value="${role}"${member.role === role ? " selected" : ""}>${
                { editor: "编辑", viewer: "只读", admin: "管理员" }[role]
              }</option>`
          )
          .join("")}
      </select>
      <button class="mini-btn" type="button" data-team-remove="${escapeHtml(
        member.user_id
      )}">移除</button>`
    : self
      ? `<span class="team-self">我</span>`
      : "";
  return `<div class="team-member${member.online ? " online" : ""}">
    <span class="team-avatar" style="background:${escapeHtml(member.avatar_color || "#72867a")}">${escapeHtml(member.initials || "成")}</span>
    <span class="team-main">
      <b>${escapeHtml(member.display_name)}</b>
      <small>${onlineDot}${status}</small>
    </span>
    <span class="team-role">${escapeHtml(member.role_label || "")}</span>
    ${controls}
  </div>`;
}

function teamInviteRow(invite) {
  const remaining = Number(invite.remaining_uses || 0);
  return `<div class="team-invite-row">
    <code>${escapeHtml(invite.code)}</code>
    <span class="team-invite-meta">${escapeHtml(invite.role_label)} · 剩 ${remaining}/${invite.max_uses} 次 · ${escapeHtml(invite.expires_at || "")}</span>
  </div>`;
}

// ---------------- 点名邀请（点头像邀请 + 收到邀请的提醒） ----------------
// 存储/接口在 accounts.py：direct_invites 落盘，所以对方不在线也不会丢，
// 下次登录 /api/team/summary 会把 pending_invites 带回来补弹。

function inviteQueue() {
  if (!Array.isArray(state.pendingInvites)) state.pendingInvites = [];
  return state.pendingInvites;
}

// SSE 实时通道：对方正好开着工作台时秒弹；不在线靠 pending_invites 补弹。
// EventSource 不能自定义请求头，服务端对这条路径额外认 ?token=。
function connectTeamEvents() {
  if (state.teamEvents || typeof EventSource !== "function") return;
  const token = accountToken();
  if (!token) return;
  let source;
  try {
    source = new EventSource(`/api/team/events?token=${encodeURIComponent(token)}`);
  } catch {
    return;
  }
  state.teamEvents = source;
  const read = (event) => {
    try {
      return JSON.parse(event.data || "{}");
    } catch {
      return null;
    }
  };
  source.addEventListener("hello", (event) => {
    const payload = read(event);
    if (Array.isArray(payload?.pending_invites)) offerPendingInvites(payload.pending_invites);
  });
  source.addEventListener("invite", (event) => {
    const payload = read(event);
    const invite = payload?.data || payload;
    if (invite?.invite_id) offerPendingInvites([invite]);
  });
  source.addEventListener("invite_answer", (event) => {
    const payload = read(event);
    const invite = payload?.data || payload;
    if (!invite) return;
    const who = invite.target_name || "对方";
    const where = invite.project_title || "项目";
    if (invite.status === "accepted") toast(`${who} 已接受，加入了《${where}》`);
    else if (invite.status === "declined") toast(`${who} 婉拒了加入《${where}》`);
    const modal = $("project-invite-modal");
    if (modal && !modal.classList.contains("hidden")) void openProjectInvite();
  });
  // 断线不用手动 close，浏览器会自己重连；close 了就再也不连了
  source.onerror = () => {};
}

function offerPendingInvites(items) {
  if (!Array.isArray(items) || !items.length) return;
  const queue = inviteQueue();
  const known = new Set(queue.map((item) => item.invite_id));
  if (state.activeInvite?.invite_id) known.add(state.activeInvite.invite_id);
  for (const item of items) {
    if (!item?.invite_id || known.has(item.invite_id)) continue;
    queue.push(item);
    known.add(item.invite_id);
  }
  showNextPendingInvite();
}

function showNextPendingInvite() {
  const modal = $("invite-arrive-modal");
  if (!modal || !modal.classList.contains("hidden")) return;
  const invite = inviteQueue().shift();
  if (!invite) return;
  state.activeInvite = invite;
  const title = $("invite-arrive-title");
  const sub = $("invite-arrive-sub");
  const text = $("invite-arrive-text");
  const avatar = $("invite-arrive-avatar");
  const projectName = invite.project_title || "这个项目";
  if (title) title.textContent = `${invite.from_name || "团队成员"} 邀请你加入《${projectName}》`;
  if (sub) {
    sub.textContent = [`角色：${invite.role_label || invite.role || "成员"}`, invite.expires_at ? `有效期至 ${invite.expires_at}` : ""]
      .filter(Boolean)
      .join(" · ");
  }
  if (text) {
    text.textContent = `点「进入这部剧」，它就会出现在你的项目列表里；不想加入点「先不加入」即可，不会通知对方的其他人。`;
  }
  if (avatar) {
    avatar.textContent = invite.from_initials || (invite.from_name || "?").slice(0, 1);
    avatar.style.background = invite.from_avatar_color || "#72867a";
  }
  const status = $("invite-arrive-status");
  if (status) status.textContent = "";
  for (const id of ["invite-arrive-accept", "invite-arrive-decline"]) {
    const button = $(id);
    if (button) button.disabled = false;
  }
  modal.classList.remove("hidden");
}

async function answerPendingInvite(accept) {
  const invite = state.activeInvite;
  const status = $("invite-arrive-status");
  if (!invite?.invite_id) return;
  const acceptBtn = $("invite-arrive-accept");
  const declineBtn = $("invite-arrive-decline");
  if (acceptBtn) acceptBtn.disabled = true;
  if (declineBtn) declineBtn.disabled = true;
  if (status) status.textContent = accept ? "正在加入…" : "正在处理…";
  try {
    const data = await apiJson("/api/project/invite/answer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ invite_id: invite.invite_id, accept: Boolean(accept) }),
    });
    if (!data.ok) throw new Error(data.error || "处理失败");
    state.activeInvite = null;
    $("invite-arrive-modal")?.classList.add("hidden");
    if (accept) {
      toast(`已加入《${invite.project_title || "项目"}》`);
      void loadRuns();
    } else {
      toast("已忽略这条邀请");
    }
  } catch (error) {
    if (status) status.textContent = error.message;
    if (acceptBtn) acceptBtn.disabled = false;
    if (declineBtn) declineBtn.disabled = false;
    return;
  }
  showNextPendingInvite();
}

function inviteWallState(user, projectData) {
  const me = state.team?.me || {};
  const myId = me.user_id || me.id || "";
  const members = Array.isArray(projectData?.members) ? projectData.members : [];
  const pending = Array.isArray(projectData?.pending_invites)
    ? projectData.pending_invites
    : [];
  if (user.user_id === myId) return "self";
  if (members.some((item) => item.user_id === user.user_id)) return "member";
  if (
    pending.some(
      (item) => item.user_id === user.user_id || item.target_user_id === user.user_id
    )
  ) {
    return "pending";
  }
  // 服务端还没把 pending_invites 拼进 /api/project/members 时，
  // 至少记住本次会话里刚发出去的邀请，别让人重复点。
  const localPending = state.directInvited?.[projectData?.project_id || ""];
  if (localPending?.has(user.user_id)) return "pending";
  return "open";
}

function renderInviteAvatarWall(projectId, projectData) {
  const wall = $("project-invite-avatar-wall");
  if (!wall) return;
  const hint = $("project-invite-visibility-hint");
  if (hint) {
    hint.classList.remove("hidden");
    hint.textContent =
      projectData?.visibility === "private"
        ? "这部剧现在是私密的：邀请后对方才能看到它。"
        : "这部剧全团队可见：点头像会把他登记为正式成员，以后改成私密时仍保留。";
  }
  const teamMembers = Array.isArray(state.team?.members) ? state.team.members : [];
  const people = teamMembers.filter((user) => inviteWallState(user, projectData) !== "self");
  if (!people.length) {
    wall.innerHTML = `<span class="invite-avatar-empty">团队里还没有其他成员，先在上方生成邀请码让人注册。</span>`;
    return;
  }
  const labels = { member: "已加入", pending: "待回复" };
  wall.innerHTML = people
    .map((user) => {
      const status = inviteWallState(user, projectData);
      const disabled = status === "member" || status === "pending";
      return `<button type="button" class="invite-avatar is-${status}" data-invite-user="${escapeHtml(
        user.user_id
      )}"${disabled ? " disabled" : ""} title="${
        status === "open" ? `邀请 ${escapeHtml(user.display_name)}` : labels[status] || ""
      }">
        ${user.online ? '<span class="invite-avatar-online"></span>' : ""}
        <span class="invite-avatar-dot" style="background:${escapeHtml(
          user.avatar_color || "#72867a"
        )}">${escapeHtml(user.initials || (user.display_name || "?").slice(0, 1))}</span>
        <span class="invite-avatar-name">${escapeHtml(user.display_name || "")}</span>
        <span class="invite-avatar-state">${labels[status] || "点头邀请"}</span>
      </button>`;
    })
    .join("");
  wall.onclick = (event) => {
    const button = event.target.closest?.("[data-invite-user]");
    if (!button || button.disabled) return;
    void sendDirectInvite(projectId, button.dataset.inviteUser, button);
  };
}

async function sendDirectInvite(projectId, userId, button) {
  const status = $("project-invite-wall-status");
  const role = $("project-invite-role")?.value || "editor";
  if (button) button.classList.add("is-busy");
  if (status) status.textContent = "正在发送邀请…";
  try {
    const data = await apiJson("/api/project/members/invite", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_id: projectId, user_id: userId, role }),
    });
    if (!data.ok) throw new Error(data.error || "邀请失败");
    if (!state.directInvited) state.directInvited = {};
    const bucket = state.directInvited[projectId] || new Set();
    bucket.add(userId);
    state.directInvited[projectId] = bucket;
    if (status) {
      status.textContent = data.duplicate ? "已经邀请过了，等他回复" : "邀请已发出，等他确认";
    }
    toast(data.duplicate ? "已经邀请过这个人了" : "邀请已发出");
    void openProjectInvite();
  } catch (error) {
    if (status) status.textContent = error.message;
    if (button) button.classList.remove("is-busy");
  }
}

function renderTeam(data) {
  const summary = $("team-summary");
  const list = $("team-members");
  const invites = $("team-invite-list");
  if (!summary || !list) return;
  const canManage = Boolean(data.can_manage);
  const members = Array.isArray(data.members) ? data.members : [];
  summary.textContent = `${data.team_name || "工作台"} · ${members.length} 名成员 · ${data.online_count || 0} 人在线`;
  list.innerHTML = members
    .map((member) => teamMemberRow(member, canManage, data.me?.user_id || data.me?.id || ""))
    .join("");
  if (invites) {
    const items = canManage && Array.isArray(data.invites) ? data.invites.filter((item) => Number(item.remaining_uses) > 0) : [];
    invites.innerHTML = items.length
      ? items.map(teamInviteRow).join("")
      : "";
  }
  state.team = data;
  const search = $("global-search-input");
  if (search?.value) renderTopSearch(search.value);
  offerPendingInvites(data.pending_invites);
  connectTeamEvents();
}

async function loadTeam() {
  const summary = $("team-summary");
  const list = $("team-members");
  const button = $("team-refresh");
  if (!summary || !list) return false;
  if (button) button.disabled = true;
  try {
    const data = await apiJson("/api/team/summary");
    if (!data.ok) throw new Error(data.error || "读取失败");
    renderTeam(data);
    return true;
  } catch (error) {
    summary.textContent = `成员读取失败：${error.message}`;
    list.innerHTML = "";
    return false;
  } finally {
    if (button) button.disabled = false;
  }
}

async function createTeamInvite() {
  const status = $("team-invite-status");
  const button = $("team-invite-create");
  const role = $("team-invite-role")?.value || "editor";
  const hours = Number($("team-invite-hours")?.value) || 72;
  const uses = Number($("team-invite-uses")?.value) || 1;
  if (status) status.textContent = "生成中…";
  if (button) button.disabled = true;
  try {
    const data = await apiJson("/api/team/invite", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role, expires_hours: hours, max_uses: uses }),
    });
    if (!data.ok) throw new Error(data.error || "生成失败");
    const invite = data.invite || {};
    $("team-invite-result").innerHTML = `<code>${escapeHtml(invite.code || "")}</code>`;
    try {
      await navigator.clipboard.writeText(invite.code || "");
      toast(`邀请码 ${invite.code} 已生成并复制`);
    } catch {
      toast(`邀请码已生成：${invite.code}`);
    }
    if (status) status.textContent = "";
    void loadTeam();
    return true;
  } catch (error) {
    if (status) status.textContent = error.message;
    return false;
  } finally {
    if (button) button.disabled = false;
  }
}

async function changeTeamRole(userId, role) {
  try {
    const data = await apiJson("/api/team/members/role", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: userId, role }),
    });
    if (!data.ok) throw new Error(data.error || "修改失败");
    toast("权限已更新");
    void loadTeam();
  } catch (error) {
    toast(`修改失败：${error.message}`);
    void loadTeam();
  }
}

async function removeTeamMember(userId) {
  if (!window.confirm("移除后该成员无法再登录这个工作台，确定吗？")) return;
  try {
    const data = await apiJson("/api/team/members/remove", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: userId }),
    });
    if (!data.ok) throw new Error(data.error || "移除失败");
    toast("成员已移除");
    void loadTeam();
  } catch (error) {
    toast(`移除失败：${error.message}`);
  }
}

async function copyEnvCheck() {
  const data = state.envCheck;
  if (!Array.isArray(data?.checks)) {
    toast("还没有检测结果，先点「重新检测」");
    return;
  }
  const failed = data.checks.filter((item) => !item.ok);
  const lines = [
    `环境自检 · ${data.now || ""} · 异常 ${failed.length} / 共 ${data.checks.length}`,
    ...data.checks.map(
      (item) =>
        `${item.ok ? "OK  " : "FAIL"} ${item.name || ""}${item.detail ? " — " + item.detail : ""}`
    ),
  ];
  const text = lines.join("\n");
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast(`已复制自检结果（${failed.length} 项异常）`);
}

async function openDeviceDirectory(key) {
  try {
    const data = await apiJson("/api/device/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    if (!data.ok) throw new Error(data.error || "打开目录失败");
    toast("已打开目录");
  } catch (error) {
    toast(`打开目录失败：${error.message}`);
  }
}

async function saveAccountProfile() {
  if (state.accountBusy) return false;
  state.accountBusy = true;
  $("account-save").disabled = true;
  $("account-save-status").textContent = "正在保存…";
  try {
    const data = await apiJson("/api/account/profile", {
      method: "POST",
      headers: accountHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        display_name: $("account-display-input").value.trim(),
        executor_name: $("account-executor-input").value.trim(),
        username: $("account-username-input").value.trim(),
        title: $("account-title-input").value.trim(),
        team_name: $("account-team-input").value.trim(),
        email: $("account-email-input").value.trim(),
        // 手机号字段已从界面移除（账号只按用户名 + 密码 / 邀请码走），
        // 这里固定送空串，保存时把历史残留值一并清掉。
        phone: "",
        avatar_color: $("account-color-input").value,
      }),
    });
    if (!data.ok) throw new Error(data.error || "保存失败");
    applyAccountUser(data.user);
    $("account-save-status").textContent = "已保存";
    toast("个人资料已更新");
    return true;
  } catch (error) {
    $("account-save-status").textContent = error.message;
    return false;
  } finally {
    state.accountBusy = false;
    $("account-save").disabled = false;
  }
}

async function saveAccountPassword() {
  if (state.accountBusy) return false;
  const currentPassword = $("account-current-password").value;
  const newPassword = $("account-new-password").value;
  const confirmPassword = $("account-confirm-password").value;
  if (newPassword.length < 8) {
    $("account-password-status").textContent = "新密码至少 8 位";
    return false;
  }
  if (newPassword !== confirmPassword) {
    $("account-password-status").textContent = "两次输入的新密码不一致";
    return false;
  }
  state.accountBusy = true;
  $("account-password-save").disabled = true;
  $("account-password-status").textContent = "正在保存…";
  try {
    const data = await apiJson("/api/account/password", {
      method: "POST",
      headers: accountHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        current_password: currentPassword,
        new_password: newPassword,
      }),
    });
    if (!data.ok) throw new Error(data.error || "密码修改失败");
    applyAccountUser(data.user);
    state.setupWarning = "";
    renderSecurityBanner();
    $("account-current-password").value = "";
    $("account-new-password").value = "";
    $("account-confirm-password").value = "";
    $("account-password-status").textContent = "密码已设置";
    toast("登录密码已更新");
    return true;
  } catch (error) {
    $("account-password-status").textContent = error.message;
    return false;
  } finally {
    state.accountBusy = false;
    $("account-password-save").disabled = false;
  }
}

async function logoutAccount() {
  if (!state.account) return false;
  if (!state.account.has_password) {
    toast("请先设置登录密码，再退出当前账号");
    return false;
  }
  if (!window.confirm("退出当前账号？工作台数据仍保留在本机。")) return false;
  try {
    await apiJson("/api/account/logout", {
      method: "POST",
      headers: accountHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ token: accountToken() }),
    });
  } catch {}
  setAccountToken("");
  stopSessionScopedTimers();
  state.account = null;
  state.accountLoginRequired = true;
  sessionExpiredHandled = true;
  $("profile-initials").textContent = "我";
  $("profile").style.background = "var(--bg)";
  $("profile").style.color = "var(--muted)";
  closeModal("account-modal");
  showLoginModal({ username: "owner", display_name: "所有者账号" });
  return true;
}

function applyTheme(theme, persist = true) {
  const value = theme === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = value;
  if (persist) {
    try {
      localStorage.setItem("workbench-theme", value);
    } catch {}
  }
  const dark = value === "dark";
  $("theme-icon").textContent = dark ? "☀" : "☾";
  $("theme-label").textContent = dark ? "浅色" : "深色";
  $("theme-toggle").title = dark ? "切换到浅色模式" : "切换到深色模式";
}

function restorePrefs() {
  try {
    const width = Number(localStorage.getItem("pipeline-sidebar-width"));
    if (width >= 220 && width <= 520) {
      document.documentElement.style.setProperty("--sidebar-width", `${width}px`);
    }
    const savedCollapsed = localStorage.getItem("pipeline-collapsed");
    if (savedCollapsed === null) {
      // 首次进入：18 条工序全展开约 1690px，可视区只有 717px，
      // 后面几组会被裁掉且没有任何提示。默认只留「前期」展开；
      // 用户点过分组后 saveCollapsed() 会写 localStorage，之后尊重用户选择。
      state.collapsed = new Set(["post", "delivery"]);
    } else {
      const collapsed = JSON.parse(savedCollapsed);
      state.collapsed = new Set(Array.isArray(collapsed) ? collapsed : []);
    }
  } catch {}
  const viewerWidth = Number(localStorage.getItem("viewer-width"));
  if (viewerWidth >= 280 && viewerWidth <= 680) {
    document.documentElement.style.setProperty("--viewer-width", `${viewerWidth}px`);
  }
  $("layout").classList.toggle("sidebar-hidden", state.sidebarHidden);
  $("layout").classList.toggle("viewer-hidden", !state.viewer.open);
  $("toggle-viewer").classList.toggle("active", state.viewer.open);
  $("toggle-viewer").setAttribute("aria-pressed", String(state.viewer.open));
  applyViewerCollapsed(state.viewer.collapsed);
  $("auto-run").checked = state.autoRun;
  applyTheme(document.documentElement.dataset.theme || "light", false);
  renderViewerScopes();
}

function applyResponsiveDefaults() {
  if (
    window.matchMedia("(max-width: 860px)").matches &&
    localStorage.getItem("pipeline-sidebar-hidden") === null
  ) {
    state.sidebarHidden = true;
    $("layout").classList.add("sidebar-hidden");
  }
}

function saveCollapsed() {
  try {
    localStorage.setItem("pipeline-collapsed", JSON.stringify([...state.collapsed]));
  } catch {}
}

const MODEL_STATUS_ICON = {
  online: "●",
  reachable: "◐",
  auth: "⊘",
  offline: "○",
  unknown: "·",
};

function modelStatusFor(modelId = state.model) {
  return (
    state.modelStatuses[modelId] || {
      status: "unknown",
      status_text: "未检测",
    }
  );
}

function renderModelStatus() {
  const dot = $("model-status-dot");
  if (!dot) return;
  const status = modelStatusFor();
  dot.className = `model-status-dot ${status.status || "unknown"}`;
  dot.title = `${state.model} · ${status.status_text || "未检测"}`;
}

function renderModels() {
  const select = $("model-select");
  select.innerHTML = state.models
    .map((model) => {
      const status = modelStatusFor(model.id);
      return `<option value="${escapeHtml(model.id)}">${MODEL_STATUS_ICON[status.status] || "·"} ${escapeHtml(
        model.name
      )}</option>`;
    })
    .join("");
  if (!state.models.some((model) => model.id === state.model)) {
    state.model = state.models[0]?.id || "workbuddy/auto";
  }
  select.value = state.model;
  renderModelStatus();
}

function renderRunSelect() {
  const select = $("drama-select");
  if (!state.runs.length) {
    select.innerHTML = `<option value="">剧名</option>`;
    select.disabled = true;
    $("project-menu-list").innerHTML = "";
    closeProjectMenu();
    renderProjectTrigger();
    return;
  }
  select.disabled = false;
  select.innerHTML = state.runs
    .map((run) => {
      const title = `${run.drama || "未命名"} · ${styleLabel(run)} · ${fmtTime(run.updated_at)}`;
      return `<option value="${escapeHtml(run.id)}" title="${escapeHtml(title)}"${
        run.id === state.runId ? " selected" : ""
      }>${escapeHtml(run.drama || "未命名")}</option>`;
    })
    .join("");
  renderProjectMenu();
  renderProjectTrigger();
}

function renderProjectTrigger() {
  const button = $("project-trigger");
  if (!button) return;
  const run = state.run || state.runs.find((item) => item.id === state.runId);
  $("project-trigger-title").textContent = run?.drama || "剧名";
  button.disabled = !state.runs.length;
  button.title = run ? `${run.drama || "未命名"} · ${styleLabel(run)}` : "选择项目";
  // M3：项目卡片上的「设为私密」+「邀请」只对有管理权的人出现
  renderProjectCollab();
}

function renderProjectMenu() {
  const list = $("project-menu-list");
  if (!list) return;
  list.innerHTML = state.runs
    .map(
      (run) => `<button class="project-menu-item${
        run.id === state.runId ? " active" : ""
      }" type="button" data-project-run="${escapeHtml(run.id)}" role="menuitem">
<span class="project-menu-name">${escapeHtml(run.drama || "未命名")}${projectBadge(run)}</span>
${projectMemberStack(run.members)}
        <span class="project-menu-meta">${escapeHtml(styleLabel(run))} · ${escapeHtml(
          fmtTime(run.updated_at)
        )}</span>
      </button>`
    )
    .join("");
}

function closeProjectMenu() {
  const menu = $("project-menu");
  const trigger = $("project-trigger");
  if (menu) menu.classList.add("hidden");
  if (trigger) trigger.setAttribute("aria-expanded", "false");
}

function toggleProjectMenu() {
  const menu = $("project-menu");
  const trigger = $("project-trigger");
  if (!menu || !trigger || trigger.disabled) return;
  const open = menu.classList.toggle("hidden");
  trigger.setAttribute("aria-expanded", open ? "false" : "true");
  if (!open) renderProjectMenu();
}

function renderHeader() {
  document.title = state.run?.drama ? `${state.run.drama} · 工作台` : "工作台";
  renderProjectTrigger();
}

function renderSidebar() {
  const next = state.run ? nextStage() : null;
  const groups = (BLUEPRINT.groups || [])
    .map((group) => {
      const items = (group.stages || []).filter(isApplicable);
      if (!items.length) return "";
      const collapsed = state.collapsed.has(group.id);
      const steps = items
        .map((stage) => {
          const status = state.run ? stageStatus(stage.id) : "pending";
          const active = state.focusStage === stage.id ? " active" : "";
          const isNext = next?.stage?.id === stage.id;
          const visualStatus =
            status === "pending" && !isNext ? "idle" : status;
          const statusHint = ["running", "needs_confirmation", "error"].includes(
            visualStatus
          )
            ? `<span class="step-status">${escapeHtml(
                statusText(visualStatus)
              )}</span>`
            : "";
          return `<button class="step state-${visualStatus}${isNext ? " next" : ""}${active}" type="button" data-stage="${stage.id}" title="${escapeHtml(
            `${stage.label} · ${stageStatusText(stage, status)}`
          )}"${
            state.run ? "" : " disabled"
          }>
            <span class="step-indicator" aria-hidden="true"></span>
            <span class="step-title">${escapeHtml(stage.label)}</span>
            ${statusHint}
            ${isNext ? `<span class="step-next-arrow" aria-hidden="true">›</span>` : ""}
          </button>`;
        })
        .join("");
      return `<div class="group${collapsed ? " collapsed" : ""}">
        <button class="group-title" type="button" data-group="${escapeHtml(group.id)}" aria-expanded="${
          collapsed ? "false" : "true"
        }">
          <span class="group-label">${escapeHtml(group.name)}</span>
          <span class="group-count">${items.length}</span>
          <span class="chevron" aria-hidden="true"></span>
        </button>
        <div class="group-items">${steps}</div>
      </div>`;
    })
    .join("");
  $("step-list").innerHTML = groups || `<div class="loading">工作流蓝图为空。</div>`;

  const deliveries = (BLUEPRINT.deliverables || []).filter((item) => {
    const stage = STAGE_MAP[item.stage];
    return !stage || isApplicable(stage);
  });
  const collapsed = state.collapsed.has("deliverables");
  $("artifact-list").innerHTML = `<div class="group${collapsed ? " collapsed" : ""}">
    <button class="group-title" type="button" data-group="deliverables" aria-expanded="${
      collapsed ? "false" : "true"
    }">
      <span class="group-label">交付物</span>
      <span class="group-count">${deliveries.length}</span>
      <span class="chevron" aria-hidden="true"></span>
    </button>
    <div class="group-items">
      ${deliveries
        .map((item) => {
          const stage = STAGE_MAP[item.stage];
          const status = stage ? stageStatus(stage.id) : "pending";
          const done = status === "done";
          const canOpen = Boolean(state.run && stage && stage.executor === "pipeline" && done);
          const canFocus = Boolean(state.run && stage);
          const action = canOpen ? "open" : "focus-stage";
          const label = canOpen
            ? "打开"
            : done
              ? "已标记"
              : state.run && stage?.executor === "manual"
                ? "待人工"
                : "未生成";
          return `<button class="artifact" type="button" data-${action}="${escapeHtml(
            stage?.id || ""
          )}"${canFocus ? "" : " disabled"}>
            <span>${escapeHtml(item.label)}</span>
            <span>${label}</span>
          </button>`;
        })
        .join("")}
    </div>
  </div>`;
}

function eventDetails(event) {
  const data = event.data || {};
  const blocks = [];
  if (Array.isArray(data.files) && data.files.length) {
    blocks.push(data.files.map((file) => `${file.name}  ${Math.round((file.bytes || 0) / 1024)} KB`).join("\n"));
  }
  if (data.stdout) blocks.push(data.stdout);
  if (data.stderr) blocks.push(data.stderr);
  if (!blocks.length) return "";
  const open = event.stage === "storyboard_check" && data.status === "error";
  return `<details class="event-detail"${open ? " open" : ""}>
    <summary>执行输出</summary>
    <pre>${escapeHtml(blocks.join("\n\n"))}</pre>
  </details>`;
}

function chatImagesHtml(event) {
  const images = Array.isArray(event.data?.images) ? event.data.images.slice(0, 10) : [];
  if (!images.length) return "";
  const typeLabels = { character: "人物", location: "场景", item: "道具" };
  return `<div class="chat-images count-${Math.min(images.length, 5)}">${images
    .map(
      (image) => `<button class="chat-image-tile" type="button" data-chat-image="1" data-viewer-scope="asset_gen" data-viewer-path="${escapeHtml(
        image.rel
       )}" data-chat-image-name="${escapeHtml(image.name || "未命名资产")}" data-chat-image-kind="${escapeHtml(
         typeLabels[image.entity_type] || "资产"
       )}" title="${escapeHtml(
        `${typeLabels[image.entity_type] || "资产"} · ${image.name}`
      )}">
        <img loading="lazy" src="${assetThumbUrl(image.rel)}" alt="">
        <span class="chat-image-meta">
          <span class="chat-image-name">${escapeHtml(image.name || "未命名资产")}</span>
          <span class="chat-image-kind">${escapeHtml(
            typeLabels[image.entity_type] || "资产"
          )}</span>
          ${image.source === "repair" ? `<b class="chat-image-flag">返修</b>` : ""}
        </span>
      </button>`
    )
    .join("")}</div>`;
}

function eventHtml(event) {
  const time = fmtTime(event.at);
  const actorName =
    event.actor?.executor_name || event.actor?.display_name || "";
  if (event.role === "user") {
    return `<div class="msg user">
      <div class="msg-meta">${escapeHtml(actorName || "你")} · ${time}</div>
      <div class="bubble">${formatText(event.text)}</div>
    </div>`;
  }
  if (event.kind === "system") {
    return `<div class="msg system"><div class="bubble">${formatText(event.text)}</div></div>`;
  }
  const stage = STAGE_MAP[event.stage];
  const status = event.data?.status;
  const statusHtml = stage
    ? `<span class="status-line"><span class="dot ${escapeHtml(status || "")}"></span>${escapeHtml(
        statusText(status)
      )}</span>`
    : "";
  const errorClass = event.kind === "error" ? " error" : "";
  const assetImages = Boolean(
    event.stage === "asset_gen" && (event.data?.images || []).length
  );
  return `<div class="msg assistant${errorClass}" data-event-stage="${escapeHtml(event.stage || "")}">
    <div class="msg-meta">${stage ? escapeHtml(stage.label) : "工作流"}${
      actorName ? ` · ${escapeHtml(actorName)}` : ""
    } · ${time}</div>
    <div class="bubble${assetImages ? " asset-event" : ""}">${statusHtml}${formatText(
      event.text
    )}${chatImagesHtml(event)}</div>
    ${eventDetails(event)}
  </div>`;
}

function episodeOptions(run) {
  const files = run?.stages?.split?.result?.files || [];
  const numbers = [];
  for (const file of files) {
    const match = String(file.name || "").match(/-(\d{2,3})\.txt$/);
    if (match && match[1] !== "00") numbers.push(match[1]);
  }
  if (numbers.length) return numbers;
  return Array.from({ length: 12 }, (_, index) => String(index + 1).padStart(2, "0"));
}

function selectedEpisode(run) {
  const value = String(run?.selected_episode || "01").replace(/\D/g, "") || "1";
  return value.padStart(2, "0");
}

function nextEpisode(run) {
  const options = episodeOptions(run);
  const current = selectedEpisode(run);
  const index = options.indexOf(current);
  if (index >= 0 && index < options.length - 1) return options[index + 1];
  return null;
}

function episodePicker(selected) {
  const options = episodeOptions(state.run);
  return `<select class="episode-select" data-episode-picker aria-label="选择集号">
    ${options
      .map(
        (item) =>
          `<option value="${escapeHtml(item)}"${item === selected ? " selected" : ""}>第 ${escapeHtml(
            item
          )} 集</option>`
      )
      .join("")}
  </select>`;
}

function storyboardBatchEpisodePicker() {
  const batch = state.run?.storyboard_batch || {};
  const episodes = Object.values(batch.results || {})
    .filter((item) => item.ok)
    .map((item) => String(item.episode).padStart(2, "0"))
    .sort();
  if (!episodes.length) return "";
  return `<select class="episode-select" data-batch-episode aria-label="选择要编辑的集">
    ${episodes
      .map((episode) => `<option value="${episode}">第 ${episode} 集</option>`)
      .join("")}
  </select>`;
}

function storyboardBatchLabel() {
  const count = episodeOptions(state.run).length;
  return count ? `批量生成全部 ${count} 集` : "批量生成全部集";
}

function storyboardBatchConcurrencyPicker() {
  const current = Number(state.run?.storyboard_batch?.concurrency) || 3;
  return `<select class="episode-select" data-batch-concurrency aria-label="并行子智能体数量">
    ${[3, 4, 5]
      .map(
        (value) =>
          `<option value="${value}"${value === current ? " selected" : ""}>并行 ${value}</option>`
      )
      .join("")}
  </select>`;
}

function storyboardBatchRemaining(batch) {
  const explicit = Number(batch?.remaining);
  if (Number.isFinite(explicit) && explicit >= 0) return explicit;
  return Math.max((Number(batch?.total) || 0) - (Number(batch?.success) || 0), 0);
}

function storyboardBatchInterrupted(batch) {
  if (!batch || batch.status !== "error") return false;
  if (batch.interrupted) return true;
  return (
    Number(batch.completed || 0) < Number(batch.total || 0) &&
    Boolean(batch.error)
  );
}

function missingAssetsInfo() {
  const report = state.run?.storyboard_missing || {};
  const items = (report.items || []).filter((item) =>
    ["pending", "waiting_final", "ready"].includes(item.status)
  );
  const counts = report.counts || {};
  return {
    report,
    items,
    pending: Number(counts.pending) || 0,
    waiting: Number(counts.waiting_final) || 0,
    ready: Number(counts.ready) || 0,
    affected: (report.affected_episodes || []).length,
    readyEpisodes: (report.ready_episodes || []).length,
  };
}

function missingAssetsPanel() {
  const info = missingAssetsInfo();
  if (!info.items.length) return "";
  const unresolved = info.pending + info.waiting;
  if (!unresolved) return "";
  return `<div class="asset-missing-panel">
    <div class="asset-missing-panel-main">
      <b>分镜缺资产 ${info.items.length} 项 · 影响 ${info.affected} 集</b>
      <span>待补录 ${info.pending} · 待终稿 ${info.waiting} · 可回归 ${
        info.readyEpisodes
      } 集</span>
    </div>
    <button class="mini-btn" type="button" data-action="missing-assets-open">处理缺资产</button>
  </div>`;
}

function storyboardBatchCard(batch) {
  const total = Number(batch.total) || 0;
  const completed = Number(batch.completed) || 0;
  const success = Number(batch.success) || 0;
  const failed = Number(batch.failed) || 0;
  const remaining = storyboardBatchRemaining(batch);
  const running = batch.status === "running";
  const dirtyEpisodes = (batch.asset_dirty_episodes || []).map(Number);
  const stale = Boolean(dirtyEpisodes.length) && !running;
  const percent = total ? Math.round((completed / total) * 100) : 3;
  const results = Object.values(batch.results || {});
  const successes = results
    .filter((item) => item.ok)
    .sort((a, b) => Number(a.episode) - Number(b.episode));
  const failures = results
    .filter((item) => !item.ok)
    .sort((a, b) => Number(a.episode) - Number(b.episode));
  const current = batch.current
    ? `第 ${String(batch.current).padStart(2, "0")} 集`
    : "";
  const interrupted = storyboardBatchInterrupted(batch);
  const statusLabel = running
    ? "批量生成中"
    : interrupted
      ? "已中断"
      : stale
        ? "资产已更新"
      : batch.status === "needs_confirmation" || success
        ? failed
          ? "部分失败"
          : "待确认"
        : "全部失败";
  const desc = running
    ? `已完成 ${completed}/${total} 集 · 成功 ${success} · 失败 ${failed}${
        current ? ` · 最近完成 ${current}` : ""
      }。最多 ${batch.concurrency || 3} 集并行，生成后仍需人工确认。`
    : interrupted
      ? `已生成 ${success}/${total} 集，剩余 ${remaining} 集未完成。已生成的 staging 会保留，续跑不会重跑完成集。`
      : stale
        ? `资产终稿已重新生成，${dirtyEpisodes.length} 集分镜需要重跑；旧 staging 保留。`
    : `共 ${total} 集：成功 ${success}，失败 ${failed}。可先查看或编辑，再确认入库。`;
  const failLine = failures.length
    ? `<div class="asset-error">失败：${failures
        .slice(0, 3)
        .map(
          (item) =>
            `第 ${String(item.episode).padStart(2, "0")} 集${
              item.error ? `（${escapeHtml(item.error)}）` : ""
            }`
        )
        .join("；")}${failures.length > 3 ? ` 等 ${failures.length} 集` : ""}</div>`
    : batch.error
      ? `<div class="asset-error">${escapeHtml(batch.error)}</div>`
      : "";
  const episodeSelect = successes.length ? storyboardBatchEpisodePicker() : "";
  const buttons = [];
  if (running) {
    buttons.push(
      `<button class="btn" data-action="view-files" data-scope="storyboard_batch">查看已生成</button>`
    );
    const pendingRetry =
      state.pendingStoryboardRetry?.runId === state.runId
        ? state.pendingStoryboardRetry.episodes.length
        : 0;
    if (failed) {
      buttons.push(
        `<button class="btn" data-action="queue-storyboard-retry"${
          pendingRetry ? " disabled" : ""
        }>${
          pendingRetry
            ? `失败集已排队 ${pendingRetry} 集`
            : `重试失败集 ${failed} 集（排队）`
        }</button>`
      );
    }
  } else if (interrupted) {
    buttons.push(storyboardBatchConcurrencyPicker());
    if (remaining > 0) {
      buttons.push(
        `<button class="btn primary" data-action="resume-storyboard-batch">${
          state.batchBusy ? "续跑启动中…" : `继续剩余 ${remaining} 集`
        }</button>`
      );
    }
    buttons.push(
      `<button class="btn" data-action="open-storyboard-rerun">重抽分镜</button>`
    );
    buttons.push(
      `<button class="btn" data-action="view-files" data-scope="storyboard_batch">查看已生成</button>`
    );
    buttons.push(
      `<button class="btn" data-action="open-storyboard-batch">打开 staging 目录</button>`
    );
  } else if (stale) {
    buttons.push(storyboardBatchConcurrencyPicker());
    buttons.push(
      `<button class="btn primary" data-action="rerun-stale-storyboards">重跑受影响分镜 ${dirtyEpisodes.length} 集</button>`
    );
    buttons.push(
      `<button class="btn" data-action="open-storyboard-rerun">重抽分镜</button>`
    );
    buttons.push(
      `<button class="btn" data-action="view-files" data-scope="storyboard_batch">查看旧分镜</button>`
    );
    buttons.push(
      `<button class="btn" data-action="open-storyboard-batch">打开 staging 目录</button>`
    );
  } else {
    buttons.push(storyboardBatchConcurrencyPicker());
    buttons.push(
      `<button class="btn" data-action="open-storyboard-rerun">重抽分镜</button>`
    );
    if (success) {
      buttons.push(
        `<button class="btn primary" data-action="confirm-storyboard-batch"${
          state.batchBusy ? " disabled" : ""
        }>${state.batchBusy ? "写入中…" : "确认全部入库"}</button>`
      );
      if (episodeSelect) {
        buttons.push(episodeSelect);
        buttons.push(
          `<button class="btn" data-action="edit-storyboard-batch">编辑选中集</button>`
        );
      }
    }
    if (failed) {
      buttons.push(
        `<button class="btn" data-action="retry-storyboard-batch">重试失败集</button>`
      );
    }
    buttons.push(
      `<button class="btn" data-action="view-files" data-scope="storyboard_batch">查看批量分镜</button>`
    );
    buttons.push(
      `<button class="btn" data-action="open-storyboard-batch">打开 staging 目录</button>`
    );
  }
  return `<div class="action-card batch-card${running ? " batch-running" : ""}">
    <div class="batch-head">
      <div class="batch-title">
        <span class="dot ${
          running ? "running" : interrupted || failed ? "error" : "needs_confirmation"
        }"></span>
        <b>批量出分镜</b>
        <span class="batch-state">${escapeHtml(statusLabel)}</span>
      </div>
      <div class="batch-overall">
        <b>${percent}%</b>
        <span>${completed} / ${total} 集</span>
      </div>
    </div>
    <div class="progress-track batch-track"><div class="progress-fill" style="width:${percent}%"></div></div>
    <div class="batch-stats">
      <div class="batch-stat"><span>已完成</span><b>${completed}</b></div>
      <div class="batch-stat ok"><span>成功</span><b>${success}</b></div>
      <div class="batch-stat${failed ? " bad" : ""}"><span>失败</span><b>${failed}</b></div>
      <div class="batch-stat"><span>剩余</span><b>${remaining}</b></div>
    </div>
    <div class="batch-meta">
      <span>${current ? `最近完成 ${escapeHtml(current)}` : "等待生成"}</span>
      <span class="batch-meta-sep">·</span>
      <span>${Number(batch.concurrency) || 3} 集并行</span>
    </div>
    ${running ? "" : `<div class="batch-desc">${escapeHtml(desc)}</div>`}
    ${failLine}
    ${interrupted || batch.status === "needs_confirmation" ? missingAssetsPanel() : ""}
    <div class="action-desc">${
      running
        ? "后台并行生成，页面可以继续浏览；不要重复启动。"
        : interrupted
          ? "中断不会删除已生成分镜；续跑只补未完成集。"
          : "编辑会写回 staging，确认后才写正式分镜目录。"
    }</div>
    ${buttons.length ? `<div class="action-row">${buttons.join("")}</div>` : ""}
  </div>`;
}

function storyboardRepairCard(repair) {
  const episode = String(repair.episode || 1).padStart(2, "0");
  const beforeCount = Number(repair.before?.count) || 0;
  const afterCount = Number(repair.after?.count) || 0;
  const fixed = repair.fixed_segments || [];
  const passed = Boolean(repair.after?.ok);
  const busy = state.repairBusy;
  const output = String(repair.after?.stdout || repair.before?.stdout || "");
  const issues = output
    .split("\n")
    .filter((line) => {
      const text = line.trim();
      return text.startsWith("✗") && !text.endsWith(":");
    })
    .slice(0, 6);
  const preview = issues.length
    ? `<details class="event-detail" open><summary>修复后剩余问题</summary><pre>${escapeHtml(
        issues.join("\n")
      )}</pre></details>`
    : `<details class="event-detail"><summary>修复后质检输出</summary><pre>${escapeHtml(
        output.slice(0, 6000)
      )}</pre></details>`;
  return card({
    status: passed ? "done" : "error",
    statusLabel: busy ? "处理中" : passed ? "修复通过" : "仍有问题",
    title: "分镜质检 · 修复预览",
    desc: `第 ${episode} 集：修复前 ${beforeCount} 项 → 修复后 ${afterCount} 项；已修 ${
      fixed.length ? fixed.map((item) => `分镜${item}`).join("、") : "0 段"
    }。${
      passed
        ? "复检已通过，确认后写入正式分镜。"
        : "可查看剩余问题后继续修复。"
    }`,
    buttons: `<button class="btn primary" data-action="confirm-storyboard-repair"${
      busy ? " disabled" : ""
    }>${busy ? "处理中…" : "确认修复入库"}</button>
      <button class="btn" data-action="edit-storyboard-repair"${
        busy ? " disabled" : ""
      }>查看/编辑修复内容</button>
      <button class="btn" data-action="recheck-storyboard-repair"${
        busy ? " disabled" : ""
      }>再次质检</button>
      ${
        passed
          ? ""
          : `<button class="btn" data-action="repair-storyboard"${
              busy ? " disabled" : ""
            }>继续修复剩余</button>`
      }
      <button class="btn" data-action="discard-storyboard-repair"${
        busy ? " disabled" : ""
      }>放弃修复</button>`,
    preview,
  });
}

function assetRunningCard(process) {
  const result = stageResult("asset_gen");
  const progress = assetProgress();
  const jobs = result.jobs || [];
  const queue = result.queue || [];
  const candidates = result.candidates || [];
  const repairs = result.repair_jobs || [];
  const total = Math.max(
    progress.total,
    progress.ready + jobs.length + queue.length + repairs.length
  );
  const done = Math.min(total || progress.ready, progress.ready);
  const percent = total ? Math.max(0, Math.min(100, Math.round((done / total) * 100))) : 0;
  const typeLabels = { character: "人物", location: "场景", item: "道具" };
  const typeClass = { character: "character", location: "location", item: "item" };
  const currentJobs = jobs.slice(0, 5);
  const queuePreview = queue.slice(0, 8);
  const recent = candidates.slice(-4).reverse();
  const jobRows = currentJobs.length
    ? currentJobs
        .map(
          (item, index) => `<div class="asset-live-job">
            <span class="asset-live-slot">${String(index + 1).padStart(2, "0")}</span>
            <span class="asset-type-pill ${typeClass[item.entity_type] || ""}">${
              typeLabels[item.entity_type] || "资产"
            }</span>
            <span class="asset-live-name" title="${escapeHtml(item.name || "")}">${escapeHtml(
              item.name || "未命名"
            )}</span>
            <span class="asset-live-job-state">生成中</span>
          </div>`
        )
        .join("")
    : `<div class="asset-live-empty">正在分配下一批资产…</div>`;
  const queueTags = queuePreview.length
    ? queuePreview
        .map(
          (item) => `<span class="asset-queue-chip" title="${escapeHtml(item.name || "")}">
            <i class="${typeClass[item.entity_type] || ""}"></i>${escapeHtml(item.name || "未命名")}
          </span>`
        )
        .join("")
    : `<span class="asset-live-empty">队列已清空</span>`;
  const recentStrip = recent.length
    ? `<div class="asset-live-recent-strip">${recent
        .map(
          (item) => `<button class="asset-live-thumb" type="button" data-viewer-scope="asset_gen" data-viewer-path="${escapeHtml(
            item.rel
          )}" title="${escapeHtml(item.name || "")}">
            <img loading="lazy" src="${assetThumbUrl(item.rel)}" alt="">
            <span>${escapeHtml(item.name || "未命名")}</span>
          </button>`
        )
        .join("")}</div>`
    : "";
  const errors = (result.last_errors || []).slice(-2);
  const groups = assetGroups(result);
  const unfinished = Object.values(groups).reduce(
    (sum, group) => sum + group.remaining,
    0
  );
  const startedAt = result.last_generate_at || result.synced_at || "";
  const startedMs = Date.parse(startedAt);
  const elapsed = Number.isNaN(startedMs)
    ? "本批运行中"
    : `本批已运行 ${formatDuration((Date.now() - startedMs) / 1000)}`;
  return `<div class="action-card asset-live-card">
    <div class="action-head">
      <span class="dot running"></span>
      <span>生资产 · 实时生成</span>
      <span class="action-status" data-asset-elapsed data-asset-start="${escapeHtml(
        startedAt
      )}">${escapeHtml(elapsed)}</span>
    </div>
    <div class="asset-live-method">
      <span class="done">清单已同步 ${total || 0}</span>
      <i>→</i>
      <span class="active">5 路并行提交</span>
      <i>→</i>
      <span class="${done ? "done" : ""}">候选自动回传</span>
      <i>→</i>
      <span>等待人工确认</span>
    </div>
    <div class="asset-live-progress-head">
      <span>总进度</span>
      <b>${done} / ${total || 0}<em>${percent}%</em></b>
    </div>
    <div class="progress-track asset-live-track">
      <div class="progress-fill" style="width:${percent}%"></div>
    </div>
    <div class="asset-live-kpis">
      <div><b>${done}</b><span>已回图</span></div>
      <div><b>${jobs.length}</b><span>正在生成</span></div>
      <div><b>${queue.length}</b><span>排队中</span></div>
      <div><b>${candidates.length}</b><span>候选图</span></div>
      <div class="warn"><b>${unfinished}</b><span>未完成</span></div>
    </div>
    ${assetGroupBoard(result)}
    ${assetShortfallPanel(result)}
    <div class="asset-live-columns">
      <section class="asset-live-section">
        <div class="asset-live-section-head">
          <span>当前生成</span>
          <span>${jobs.length} / 5</span>
        </div>
        <div class="asset-live-job-list">${jobRows}</div>
      </section>
      <section class="asset-live-section">
        <div class="asset-live-section-head">
          <span>等待队列</span>
          <span>${queue.length} 个</span>
        </div>
        <div class="asset-queue-list">${queueTags}${
          queue.length > queuePreview.length
            ? `<span class="asset-queue-more">另有 ${queue.length - queuePreview.length} 个</span>`
            : ""
        }</div>
      </section>
    </div>
    ${
      recentStrip
        ? `<section class="asset-live-section asset-live-recent">
            <div class="asset-live-section-head">
              <span>最近回图</span>
              <span>${candidates.length} 张候选</span>
            </div>
            ${recentStrip}
          </section>`
        : ""
    }
    ${
      errors.length
        ? `<div class="asset-error">${errors.map((item) => escapeHtml(item)).join("<br>")}</div>`
        : ""
    }
    <div class="asset-live-foot">候选图会自动回到工作台；全部完成后在这里统一挑选终稿并确认。</div>
    <div class="action-row asset-live-actions">
      <button class="btn" data-action="view-files" data-scope="asset_gen_flat">打开全部候选图</button>
      ${
        groups.location?.status === "approved"
          ? `<button class="btn primary" data-action="run-previz">开始白膜预演</button>`
          : ""
      }
    </div>
  </div>`;
}

function backgroundTaskBars(focusStage) {
  const bars = [];
  const process = activeProcess();
  if (process && process.stage !== focusStage) {
    const label = STAGE_MAP[process.stage]?.label || process.stage;
    let meta = "";
    if (process.stage === "asset_gen") {
      const progress = assetProgress();
      meta = `已回图 ${progress.ready}/${progress.total} · 运行 ${progress.jobs} · 排队 ${progress.queue}`;
    } else {
      const percent =
        state.progress?.stage === process.stage
          ? Number(state.progress.percent) || 0
          : 0;
      meta = `${percent ? `${percent}%` : "正在执行"} · 后台运行`;
    }
    bars.push(`<div class="background-run-bar">
      <span class="dot running"></span>
      <span class="background-run-label">后台 · ${escapeHtml(label)}</span>
      <span class="background-run-meta">${escapeHtml(meta)}</span>
      <button class="mini-btn" type="button" data-action="focus-bg-stage" data-stage="${escapeHtml(
        process.stage
      )}">查看</button>
    </div>`);
  }
  const previzBatch = state.run?.previz_batch;
  if (
    focusStage !== "previz" &&
    ["running", "needs_confirmation", "error"].includes(previzBatch?.status)
  ) {
    const total = Number(previzBatch.total) || 0;
    const completed = Number(previzBatch.completed) || 0;
    const pending = previzBatch.status === "needs_confirmation";
    bars.push(`<div class="background-run-bar">
      <span class="dot ${pending ? "needs_confirmation" : previzBatch.status}"></span>
      <span class="background-run-label">${
        pending ? "白膜预演待确认" : "后台 · 批量白膜预演"
      }</span>
      <span class="background-run-meta">${completed}/${total} 集${
        pending ? " · 可查看后写入" : ""
      }</span>
      <button class="mini-btn" type="button" data-action="focus-bg-stage" data-stage="previz">${
        pending ? "去确认" : "查看"
      }</button>
    </div>`);
  }
  const storyboardBatch = state.run?.storyboard_batch;
  if (
    focusStage !== "storyboard" &&
    ["running", "needs_confirmation", "error"].includes(storyboardBatch?.status)
  ) {
    const total = Number(storyboardBatch.total) || 0;
    const completed = Number(storyboardBatch.completed) || 0;
    const pending = storyboardBatch.status === "needs_confirmation";
    const interrupted = storyboardBatchInterrupted(storyboardBatch);
    const remaining = storyboardBatchRemaining(storyboardBatch);
    bars.push(`<div class="background-run-bar">
      <span class="dot ${
        pending ? "needs_confirmation" : interrupted ? "error" : storyboardBatch.status
      }"></span>
      <span class="background-run-label">${
        pending
          ? "批量分镜待确认"
          : interrupted
            ? "批量分镜已中断"
            : "后台 · 批量出分镜"
      }</span>
      <span class="background-run-meta">${completed}/${total} 集${
        pending
          ? " · 可查看后写入"
          : interrupted
            ? ` · 剩余 ${remaining}`
            : ""
      }</span>
      <button class="mini-btn" type="button" data-action="focus-bg-stage" data-stage="storyboard">${
        pending ? "去确认" : interrupted ? "继续" : "查看"
      }</button>
    </div>`);
  }
  return bars.join("");
}

function actionCard() {
  if (!state.run) return "";
  const sbBatch = state.run?.storyboard_batch;
  const previzBatch = state.run?.previz_batch;
  if (
    state.focusStage &&
    STAGE_MAP[state.focusStage]
  ) {
    const process = activeProcess();
    if (
      state.focusStage === "storyboard" &&
      ["running", "needs_confirmation", "error"].includes(sbBatch?.status)
    ) {
      return (
        backgroundTaskBars(state.focusStage) +
        storyboardBatchCard(sbBatch)
      );
    }
    if (
      state.focusStage === "previz" &&
      ["running", "needs_confirmation", "error"].includes(previzBatch?.status)
    ) {
      return (
        backgroundTaskBars(state.focusStage) +
        batchCard(previzBatch)
      );
    }
    if (process?.stage !== state.focusStage) {
      return (
        backgroundTaskBars(state.focusStage) +
        stageDetailCard(STAGE_MAP[state.focusStage])
      );
    }
  }
  if (sbBatch?.status === "running") {
    return storyboardBatchCard(sbBatch);
  }
  const process = activeProcess();
  if (process) {
    if (process.stage === "asset_gen") {
      return backgroundTaskBars(process.stage) + assetRunningCard(process);
    }
    const stageLabel = STAGE_MAP[process.stage]?.label || process.stage;
    const progress =
      state.progress?.stage === process.stage ? state.progress : null;
    const percent = Math.max(0, Math.min(100, Number(progress?.percent) || 3));
    const message = progress?.message || "正在启动工序…";
    const busyDesc =
      process.stage === "assets" || process.stage === "storyboard"
        ? "后台运行中，可以继续浏览其他项目；完成后会停下等待确认。"
        : "正在执行本地工序，完成后会自动更新。";
    const assetLine =
      process.stage === "asset_gen"
        ? (() => {
            const progressInfo = assetProgress();
            return `<div class="asset-progress-line">资产进度：已出图 ${progressInfo.ready}/${progressInfo.total} · 剩余 ${progressInfo.remaining} · 运行 ${progressInfo.jobs} · 排队 ${progressInfo.queue}</div>`;
          })()
        : "";
    return backgroundTaskBars(process.stage) + `<div class="action-card running-card">
      <div class="action-head"><span class="dot running"></span><span>正在执行 · ${escapeHtml(
        stageLabel
      )}</span><span class="action-status" data-busy-elapsed>已运行 0 秒</span></div>
      <div class="progress-wrap clean-progress">
        <div class="progress-meta">
          <span data-progress-message>${escapeHtml(message)}</span>
          <b><span data-progress-percent>${percent}</span>%</b>
        </div>
        <div class="progress-track">
          <div class="progress-fill" data-progress-fill style="width:${percent}%"></div>
        </div>
      </div>
      <div class="action-desc">${busyDesc}</div>
      ${assetLine}
    </div>`;
  }

  const batch = previzBatch;
  if (batch && ["running", "needs_confirmation", "error"].includes(batch.status)) {
    return batchCard(batch);
  }

  if (
    sbBatch &&
    ["needs_confirmation", "error"].includes(sbBatch.status)
  ) {
    return storyboardBatchCard(sbBatch);
  }

  const repair = state.run?.storyboard_repair;
  if (repair?.status === "needs_confirmation") {
    return storyboardRepairCard(repair);
  }

  if (state.focusStage && STAGE_MAP[state.focusStage]) {
    return stageDetailCard(STAGE_MAP[state.focusStage]);
  }

  const next = nextStage();
  if (!next) {
    return card({
      status: "done",
      title: "全链路完成",
      desc: `${state.run.drama} 的所有已登记工序都已完成，交付物可以归档。`,
      buttons: "",
    });
  }
  if (next.stage.id === "asset_gen") {
    return assetGenCard(next.stage, next.status);
  }
  if (next.stage.executor === "manual") {
    return manualCard(next.stage, next.status, false);
  }
  return pipelineCard(next.stage, next.status, false);
}

function batchCard(batch) {
  const total = Number(batch.total) || 0;
  const completed = Number(batch.completed) || 0;
  const success = Number(batch.success) || 0;
  const failed = Number(batch.failed) || 0;
  const percent = total ? Math.round((completed / total) * 100) : 0;
  const status = state.batchBusy ? "running" : batch.status;
  const dirtyEpisodes = (batch.asset_dirty_episodes || []).map(Number);
  const stale = Boolean(dirtyEpisodes.length) && status !== "running";
  const label = state.batchBusy
    ? "写入中"
    : status === "running"
      ? "生成中"
      : stale
        ? "资产已更新"
      : status === "needs_confirmation"
        ? "待确认"
        : "有失败";
  const desc = state.batchBusy
    ? `正在把 ${success} 集白膜预演写入正式 _预演 目录，请稍候，不要重复点击。`
    : status === "running"
      ? `后台正在逐集生成：${completed}/${total} 集，当前第 ${batch.current || "-"} 集。成功后 ${success}，失败 ${failed}。可以继续浏览，完成后会停在这里等你确认。`
      : stale
        ? `资产终稿已更新，${dirtyEpisodes.length} 集预演需要重跑；旧预演结果保留。`
      : status === "needs_confirmation"
        ? `批量生成完成：${completed}/${total} 集，成功 ${success}，失败 ${failed}。可以先看文件，再确认全部写入预演目录。`
        : `批量生成结束但有失败：成功 ${success}，失败 ${failed}。可以重新批量生成。`;
  let buttons = "";
  if (state.batchBusy) {
    buttons = "";
  } else if (stale) {
    buttons = `<button class="btn primary" data-action="rerun-stale-previz">重跑受影响预演 ${
      dirtyEpisodes.length
    } 集</button>
      <button class="btn" data-action="view-previz-all">查看旧预演</button>`;
  } else if (status === "needs_confirmation") {
    buttons = `<button class="btn" data-action="view-previz-all">查看批量预演文件</button>
      <button class="btn primary" data-action="confirm-previz-batch">确认全部写入预演目录</button>`;
  } else if (status === "error") {
    buttons = `<button class="btn primary" data-action="start-previz-batch">重新批量生成</button>`;
  } else {
    buttons = `<button class="btn" data-action="view-previz-all">查看已生成</button>`;
  }
  return `<div class="action-card">
    <div class="action-head">
      <span class="dot ${escapeHtml(stale ? "needs_confirmation" : status)}"></span>
      <span>白膜预演 · 批量</span>
      <span class="action-status">${label}</span>
    </div>
    <div class="action-stats">
      <span class="action-stat"><b>${completed}/${total}</b><span>已完成</span></span>
      <span class="action-stat"><b>${success}</b><span>成功</span></span>
      <span class="action-stat"><b>${failed}</b><span>失败</span></span>
    </div>
    <div class="progress-wrap">
      <div class="progress-meta"><span>${status === "running" ? "逐集生成中" : label}</span><span>${percent}%</span></div>
      <div class="progress-track"><div class="progress-fill" style="width:${percent}%"></div></div>
    </div>
    <div class="action-desc">${escapeHtml(desc)}</div>
    ${previzMissingRerunPanel()}
    <div class="action-row">${buttons}</div>
  </div>`;
}

function storyboardRerunMeta(episode) {
  const batch = state.run?.storyboard_batch || {};
  const result = batch.results?.[String(Number(episode))];
  const dirty = new Set(
    (batch.asset_dirty_episodes || []).map((value) => Number(value))
  );
  const isDirty = dirty.has(Number(episode));
  if (!result) {
    return {
      status: "未生成",
      className: "waiting",
      detail: "还没有 staging 分镜",
      isDirty,
    };
  }
  if (!result.ok) {
    return {
      status: "失败",
      className: "failed",
      detail: result.error || "上次生成失败",
      isDirty,
    };
  }
  if (isDirty) {
    return {
      status: "资产已更新",
      className: "dirty",
      detail: "需要按新资产重抽",
      isDirty,
    };
  }
  return {
    status: "已完成",
    className: "",
    detail: `${result.chars || 0} 字${result.generated_at ? ` · ${fmtTime(result.generated_at)}` : ""}`,
    isDirty,
  };
}

function renderStoryboardRerunModal() {
  const batch = state.run?.storyboard_batch || {};
  const running = batch.status === "running";
  const search = $("storyboard-rerun-search").value.trim();
  const searchNumber = search.replace(/\D/g, "");
  const options = episodeOptions(state.run).filter((episode) =>
    searchNumber ? episode.includes(searchNumber) : true
  );
  $("storyboard-rerun-list").innerHTML = options.length
    ? options
        .map((episode) => {
          const meta = storyboardRerunMeta(episode);
          const checked = state.storyboardRerunSelected.has(episode);
          return `<label class="storyboard-rerun-row ${meta.className}">
            <input type="checkbox" data-storyboard-rerun-episode="${episode}"${
              checked ? " checked" : ""
            }${running ? " disabled" : ""}>
            <span class="storyboard-rerun-episode">第 ${episode} 集</span>
            <span class="storyboard-rerun-meta">${escapeHtml(meta.detail)}</span>
            <span class="storyboard-rerun-status">${escapeHtml(meta.status)}</span>
          </label>`;
        })
        .join("")
    : '<div class="viewer-empty">没有匹配的分集。</div>';
  const count = state.storyboardRerunSelected.size;
  $("storyboard-rerun-count").textContent = `已选 ${count} 集`;
  $("storyboard-rerun-start").disabled = !count || running;
  $("storyboard-rerun-everything").disabled = running;
}

function openStoryboardRerunModal() {
  if (!state.runId) return toast("先打开项目");
  const batch = state.run?.storyboard_batch || {};
  if (batch.status === "running") {
    return toast("批量出分镜正在运行，完成后再重抽");
  }
  const dirty = (batch.asset_dirty_episodes || []).map((value) =>
    String(value).padStart(2, "0")
  );
  state.storyboardRerunSelected = new Set(
    dirty.filter((episode) => episodeOptions(state.run).includes(episode))
  );
  $("storyboard-rerun-search").value = "";
  $("storyboard-rerun-modal").classList.remove("hidden");
  renderStoryboardRerunModal();
}

async function rerunStoryboardEpisodes(episodes, label = "选中") {
  if (!state.runId || state.batchBusy) return false;
  const values = [...new Set(episodes)].map((episode) =>
    String(episode).padStart(2, "0")
  );
  if (!values.length) {
    toast("先选择要重抽的分镜集");
    return false;
  }
  const batch = state.run?.storyboard_batch || {};
  if (batch.status === "running") {
    toast("批量出分镜正在运行");
    return false;
  }
  const concurrency = Math.max(
    1,
    Math.min(
      8,
      Number($("storyboard-rerun-concurrency")?.value) || 3
    )
  );
  const ok = window.confirm(
    `将重抽${label} ${values.length} 集分镜，最多 ${concurrency} 集并行；其他集保留。继续吗？`
  );
  if (!ok) return false;
  state.batchBusy = true;
  renderStoryboardRerunModal();
  try {
    const data = await apiJson("/api/pipeline/storyboard_batch/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        episodes: values,
        model: state.model,
        concurrency,
      }),
    });
    if (!data.ok) throw new Error(data.error || "重抽分镜失败");
    state.storyboardRerunSelected.clear();
    closeModal("storyboard-rerun-modal");
    await loadRun(state.runId);
    toast(`已开始重抽 ${values.length} 集分镜`);
    return true;
  } catch (error) {
    toast(`重抽分镜失败：${error.message}`);
    return false;
  } finally {
    state.batchBusy = false;
    renderStoryboardRerunModal();
  }
}

function assetGenCard(stage, status, detail = false) {
  const result = stageResult("asset_gen");
  const progress = assetProgress();
  const manifestCounts = stageResult("assets").counts || {};
  const counts = {
    character:
      Number(result.entity_counts?.character || 0) ||
      Number(manifestCounts["人物"] || 0),
    location:
      Number(result.entity_counts?.location || 0) ||
      Number(manifestCounts["场景"] || 0),
    item:
      Number(result.entity_counts?.item || 0) ||
      Number(manifestCounts["道具"] || 0),
  };
  const jobs = (result.jobs || []).length;
  const queued = (result.queue || []).length;
  const candidateList = result.candidates || [];
  const candidates = candidateList.length;
  const finals = (result.user_final || []).length;
  const repairs = (result.repair_jobs || []).length;
  const style = result.style || {};
  const busy = state.assetBusy;
  const missingInfo = missingAssetsInfo();
  const label = busy
    ? "处理中"
    : status === "done"
      ? "已归档"
      : jobs || repairs || queued
        ? "生成中"
        : finals
          ? "待归档"
          : candidates
            ? "待挑选"
            : "待生成";
  const stats = [
    { label: "人物", value: counts.character || 0 },
    { label: "场景", value: counts.location || 0 },
    { label: "道具", value: counts.item || 0 },
    { label: "候选", value: candidates },
    { label: "终稿", value: finals },
  ];
  let desc = "同步清单后生成资产，候选回工作台，终稿确认后归档。";
  if (busy) {
    desc = "正在调用字字动画。";
  } else if (status === "done") {
    desc = `已归档 ${result.archive?.count || 0} 张资产图。`;
  } else if (jobs) {
    desc = `生成中：${jobs} 个运行，${queued} 个排队${repairs ? `，${repairs} 个返修` : ""}。`;
  } else if (queued) {
    desc = `排队 ${queued} 个，正在自动补位。`;
  } else if (repairs) {
    desc = `${repairs} 张图片正在返修。`;
  } else if (finals) {
    desc = `终稿 ${finals} 张；确认后归档并进入下一工序。`;
  } else if (candidates) {
    desc = `候选 ${candidates} 张，可挑选或一键确认。`;
  } else if (!counts.character && !counts.location && !counts.item) {
    desc = "先把资产清单同步到字字动画。";
  }
  const recent = candidateList.slice(-6).reverse();
  const strip = recent.length
    ? `<details class="asset-candidate-drawer">
        <summary>最近候选 ${recent.length} 张</summary>
        <div class="asset-strip">${recent
        .map((item) => {
          const typeLabel =
            { character: "人物", location: "场景", item: "道具" }[item.entity_type] ||
            "资产";
          return `<button class="asset-tile" type="button" data-viewer-scope="asset_gen" data-viewer-path="${escapeHtml(
            item.rel
          )}" title="${escapeHtml(item.name || "")}">
            <img loading="lazy" src="${assetThumbUrl(item.rel)}" alt="">
            <span>${escapeHtml(item.name || "未命名")}</span>
            <b>${escapeHtml(typeLabel)}${item.source === "repair" ? " · 返修" : ""}</b>
          </button>`;
        })
        .join("")}</div>
      </details>`
    : "";
  const styleLine =
    style.image_count || style.prompt_count
      ? `风格锚点：垫图 ${style.image_count || 0} 张 · 提示词 ${
          style.prompt_count || 0
        } 类${style.inherited ? " · 继承上一部剧" : ""}`
      : "风格锚点：未设置；生成时会自动沿用上一部剧的垫图和提示词。";
  const errors = (result.last_errors || []).slice(-2);
  const errorLine = errors.length
    ? `<div class="asset-error">${errors
        .map((item) => escapeHtml(item))
        .join("<br>")}</div>`
    : "";
  const primaryButtons = [];
  const moreButtons = [];
  if (!busy) {
    if (candidates || finals) {
      primaryButtons.push(`<button class="btn" data-action="asset-generate">继续生图</button>`);
      primaryButtons.push(`<button class="btn primary" data-action="asset-confirm">确认并归档</button>`);
      moreButtons.push(
        `<button class="btn" data-action="asset-sync-finals" title="只同步到工作台终稿区，不改字字动画主图">同步终稿（工作台）</button>`
      );
    } else {
      primaryButtons.push(
        `<button class="btn primary" data-action="asset-generate">字字动画生图</button>`
      );
    }
    moreButtons.push(`<button class="btn" data-action="asset-sync">同步清单到字字</button>`);
    moreButtons.push(`<button class="btn" data-action="asset-regenerate-batch">批量选择重抽</button>`);
    moreButtons.push(`<button class="btn" data-action="style-anchor">风格垫图 / 提示词</button>`);
    moreButtons.push(`<button class="btn" data-action="asset-import">导入我的终稿</button>`);
    if (jobs || queued) {
      moreButtons.push(`<button class="btn" data-action="asset-poll">刷新生成结果</button>`);
    }
    if (finals) moreButtons.push(`<button class="btn" data-action="asset-archive">仅归档终稿</button>`);
    moreButtons.push(`<button class="btn" data-action="view-files" data-scope="asset_gen_flat">打开全部候选图</button>`);
    moreButtons.push(`<button class="btn" data-action="view-files" data-scope="asset_gen">查看生资产文件</button>`);
    if (assetGroups(result).location?.status === "approved" && stageStatus("previz") !== "done") {
      moreButtons.push(`<button class="btn" data-action="run-previz">开始白膜预演</button>`);
    }
    if (detail) moreButtons.push(`<button class="btn" data-action="clear-focus">返回下一步</button>`);
  }
  const progressLine =
    jobs || queued || repairs
      ? `<div class="asset-progress-line">资产进度：${progress.ready}/${progress.total} · 运行 ${jobs} · 排队 ${queued}</div>`
      : "";
  const more = moreButtons.length
    ? `<details class="asset-more-actions">
        <summary>更多操作</summary>
        <div class="asset-style-line">${escapeHtml(styleLine)}</div>
        <div class="action-row">${moreButtons.join("")}</div>
      </details>`
    : "";
  return `<div class="action-card asset-card-clean">
    <div class="action-head">
      <span class="dot ${status}"></span>
      <span>下一步 · 生资产</span>
      <span class="action-status">${label}</span>
    </div>
    <div class="asset-compact-stats">${stats
      .map(
        (item) =>
          `<span class="asset-compact-stat"><b>${item.value}</b><span>${item.label}</span></span>`
      )
      .join("")}</div>
    ${assetGroupBoard(result)}
    ${assetShortfallPanel(result)}
    ${missingAssetsPanel()}
    <div class="action-desc asset-desc-compact">${escapeHtml(desc)}</div>
    ${progressLine}
    ${strip}
    <div class="asset-primary-row">${primaryButtons.join("")}</div>
    ${previzMissingRerunPanel()}
    ${more}
    ${errorLine}
  </div>`;
}

function assetThumbUrl(relative) {
  return `/api/pipeline/file_raw?id=${encodeURIComponent(
    state.runId
  )}&scope=asset_gen&path=${encodeURIComponent(relative)}&thumb=1`;
}

function assetEntityKey(item) {
  return `${item.entity_type}:${item.name}`;
}

function assetFilterTypes() {
  const types = [];
  if ($("asset-type-character").checked) types.push("character");
  if ($("asset-type-location").checked) types.push("location");
  if ($("asset-type-item").checked) types.push("item");
  return types;
}

async function shareSelectedAssets() {
  if (!state.runId) return false;
  const selectedItems = state.assetGenEntities.filter((item) =>
    state.assetGenSelected.has(assetEntityKey(item))
  );
  const items = selectedItems.length
    ? selectedItems
    : filteredAssetEntities();
  if (!items.length) {
    toast("没有可分享的资产");
    return false;
  }
  const scope = selectedItems.length
    ? `已选 ${items.length} 个资产`
    : `当前筛选的 ${items.length} 个资产`;
  if (!window.confirm(`将${scope}打包为 ZIP 分享包。继续吗？`)) return false;
  const button = $("asset-share");
  if (button) {
    button.disabled = true;
    button.textContent = "打包中…";
  }
  try {
    const data = await apiJson("/api/asset_gen/share", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        keys: items.map(assetEntityKey),
      }),
    });
    if (!data.ok) throw new Error(data.error || "分享包生成失败");
    assetShareResult = data;
    $("asset-share-summary").textContent =
      `已打包 ${data.count} 个资产` +
      (data.skipped?.length ? `，跳过 ${data.skipped.length} 个` : "") +
      "。文件已保存到项目「分享」目录。";
    $("asset-share-name").textContent = data.zip_name;
    $("asset-share-path").textContent = data.zip_path || data.share_dir || "";
    $("asset-share-modal").classList.remove("hidden");
    toast(
      `分享包已生成：${data.count} 个资产` +
        (data.skipped?.length ? `，跳过 ${data.skipped.length} 个` : "")
    );
    return true;
  } catch (error) {
    toast(`分享失败：${error.message}`);
    return false;
  } finally {
    if (button) button.disabled = false;
    renderAssetPicker();
  }
}

let assetShareResult = null;

function downloadAssetShare() {
  if (!assetShareResult || !state.runId) return;
  const url = `/api/asset_gen/share_file?id=${encodeURIComponent(
    state.runId
  )}&name=${encodeURIComponent(assetShareResult.zip_name)}`;
  const link = document.createElement("a");
  link.href = url;
  link.download = assetShareResult.zip_name;
  document.body.append(link);
  link.click();
  link.remove();
}

async function openAssetShareFolder() {
  if (!assetShareResult || !state.runId) return;
  try {
    const data = await apiJson("/api/asset_gen/share_open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "打开分享文件夹失败");
    toast("已打开分享文件夹");
  } catch (error) {
    toast(`打开分享文件夹失败：${error.message}`);
  }
}

function filteredAssetEntities() {
  const types = new Set(assetFilterTypes());
  const query = $("asset-search").value.trim().toLowerCase();
  const status = $("asset-status-filter").value;
  return (state.assetGenEntities || []).filter((item) => {
    if (!types.has(item.entity_type)) return false;
    if (query && !item.name.toLowerCase().includes(query)) return false;
    if (status === "ungenerated" && (item.has_candidate || item.has_final || item.in_progress))
      return false;
    if (status === "unfinished" && item.has_final) return false;
    if (status === "candidate" && !item.has_candidate) return false;
    if (status === "final" && !item.has_final) return false;
    return true;
  });
}

function assetStatusMeta(item) {
  if (item.in_progress) return { className: "progress", label: "队列中" };
  if (item.has_final) return { className: "final", label: "终稿" };
  if (item.has_candidate)
    return {
      className: "candidate",
      label: `候选 ${item.candidate_count || 1}`,
    };
  if (item.synced === false) {
    return { className: "ungenerated", label: "待同步" };
  }
  return { className: "ungenerated", label: "未生成" };
}

function assetRoleBadge(item) {
  if (!item.role_label) return "";
  return `<span class="asset-role-badge ${
    item.role_label === "主角" ? "lead" : "support"
  }" title="${escapeHtml(item.identity || item.role_label)}">${escapeHtml(
    item.role_label
  )}</span>`;
}

function assetCandidateStrip(item, roleLabel = "") {
  const key = assetEntityKey(item);
  if (!state.assetCandidateExpanded.has(key)) return "";
  const candidates = item.candidate_images || [];
  if (!candidates.length) return "";
  const previewRel = state.assetCandidatePreview[key] || "";
  return `<div class="asset-candidate-strip">
    <div class="asset-candidate-strip-head">
      <span>全部候选</span>
      <span>先点选预览，再在下方定稿</span>
    </div>
    <div class="asset-candidate-options">
      ${candidates
        .map((candidate, index) => {
          const active =
            candidate.rel === previewRel ||
            (!previewRel && item.final_rel && candidate.rel === item.final_rel);
          return `<div class="asset-candidate-option${active ? " active" : ""}">
            <button class="asset-candidate-choice" type="button" data-asset-preview-candidate="${escapeHtml(
              key
            )}" data-rel="${escapeHtml(candidate.rel)}" title="预览这张候选">
              <img loading="lazy" src="${assetThumbUrl(candidate.rel)}" alt="">
              <span>${
                candidate.rel === item.final_rel
                  ? "当前终稿"
                  : active
                    ? "预览中"
                    : `预览候选 ${index + 1}`
              }</span>
            </button>
            <button class="asset-candidate-view" type="button" data-asset-view-candidate="${escapeHtml(
              key
            )}" data-rel="${escapeHtml(candidate.rel)}">看大图</button>
          </div>`;
        })
        .join("")}
    </div>
    <div class="asset-candidate-confirm-row">
      <span>${previewRel ? "已选择预览图" : "先点一张候选预览"}</span>
      <button class="btn primary" type="button" data-asset-confirm-candidate="${escapeHtml(
        key
      )}"${!previewRel || previewRel === item.final_rel ? " disabled" : ""}>${
        previewRel === item.final_rel && item.final_rel ? "当前终稿" : "定稿"
      }</button>
    </div>
  </div>`;
}

function assetCandidateToggle(item) {
  const key = assetEntityKey(item);
  const hasCandidates = (item.candidate_images || []).length > 0;
  if (!hasCandidates) return "";
  if (state.assetCandidateExpanded.has(key)) {
    return `<button class="asset-candidate-toggle" type="button" data-asset-collapse-candidate="${escapeHtml(
      key
    )}">收起候选</button>`;
  }
  if (item.has_final) {
    return `<button class="asset-candidate-toggle" type="button" data-asset-reopen-candidate="${escapeHtml(
      key
    )}">重新拍板</button>`;
  }
  return "";
}

function reopenAllCharacterFinals() {
  const characters = (state.assetGenEntities || []).filter(
    (item) =>
      item.entity_type === "character" &&
      item.has_final &&
      (item.candidate_images || []).length > 1
  );
  if (!characters.length) {
    return toast("没有可重新拍板的人物终稿");
  }
  if (
    characters.length > 20 &&
    !window.confirm(
      `将展开 ${characters.length} 个人物的候选图。候选较多，确认重新拍板吗？`
    )
  ) {
    return false;
  }
  for (const item of characters) {
    const key = assetEntityKey(item);
    state.assetCandidateExpanded.add(key);
    if (item.final_rel) state.assetCandidatePreview[key] = item.final_rel;
  }
  $("asset-type-character").checked = true;
  $("asset-type-location").checked = false;
  $("asset-type-item").checked = false;
  $("asset-search").value = "";
  $("asset-status-filter").value = "all";
  renderAssetPicker();
  $("asset-picker-list").scrollTop = 0;
  toast(
    `已展开 ${characters.length} 个人物候选；重新选择后逐个点“定稿”`
  );
  return true;
}

function renderAssetPicker() {
  const items = filteredAssetEntities();
  const typeLabels = { character: "人物", location: "场景", item: "道具" };
  const groups = { character: [], location: [], item: [] };
  for (const item of items) groups[item.entity_type]?.push(item);
  const gridMode = state.assetViewMode === "grid";
  $("asset-view-list").classList.toggle("active", !gridMode);
  $("asset-view-grid").classList.toggle("active", gridMode);
  $("asset-picker-list").innerHTML = items.length
    ? Object.entries(groups)
        .filter(([, rows]) => rows.length)
        .map(
          ([type, rows]) => `<div class="asset-picker-group">
            <div class="asset-picker-group-title"><span>${typeLabels[type]}</span><span>${rows.length} 个</span></div>
            <div class="${gridMode ? "asset-picker-grid" : "asset-picker-rows"}">${rows
              .map((item) => {
                const key = assetEntityKey(item);
                const selected = state.assetGenSelected.has(key);
                const previewRel = state.assetCandidatePreview[key] || "";
                const status =
                  previewRel && previewRel !== item.final_rel
                    ? { className: "candidate", label: "预览中" }
                    : assetStatusMeta(item);
                const viewRel =
                  previewRel ||
                  item.final_rel ||
                  item.latest_candidate_rel ||
                  "";
                if (gridMode) {
                  const media = viewRel
                    ? `<img class="asset-picker-card-image" loading="lazy" src="${assetThumbUrl(
                        viewRel
                      )}" alt="">`
                    : `<span class="asset-picker-card-placeholder">${typeLabels[type][0]}</span>`;
                  return `<div class="asset-picker-card${selected ? " selected" : ""}">
                    <button class="asset-picker-card-media" type="button" data-asset-image-view="${escapeHtml(
                      key
                    )}" title="点击放大并左右浏览">${media}
                      <span class="asset-status-badge ${status.className}">${status.label}</span>
                    </button>
                    <label class="asset-picker-card-select" title="点击勾选这个资产">
                      <input type="checkbox" data-asset-key="${escapeHtml(key)}"${selected ? " checked" : ""}>
                      <span class="asset-picker-card-body">
                        <span class="asset-picker-card-name" title="${escapeHtml(item.name)}">${escapeHtml(
                          item.name
                        )}</span>
                        <span class="asset-picker-card-meta">${typeLabels[type]}${assetRoleBadge(
                          item
                        )}</span>
                      </span>
                    </label>
                    <span class="asset-edit-actions">
                      ${
                        viewRel
                          ? `<button class="asset-view-btn" type="button" data-asset-quick-modify="${escapeHtml(key)}" title="按文字要求修改细节">快速修改</button>
                             <button class="asset-view-btn" type="button" data-asset-enhance="${escapeHtml(key)}" title="不改构图，AI 4K 超分并降噪；无显卡自动 CPU 4K">4K高清</button>
                             <button class="asset-view-btn" type="button" data-asset-photoshop="${escapeHtml(key)}" title="用 Photoshop 编辑并收回候选区">${
                               state.assetPhotoshopSessions[key] ? "收回 PS" : "PS 编辑"
                             }</button>`
                          : ""
                      }
                    </span>
                    ${assetCandidateToggle(item)}
                    ${assetCandidateStrip(item)}
                  </div>`;
                }
                const thumb = viewRel
                  ? `<img class="asset-picker-thumb" loading="lazy" src="/api/pipeline/file_raw?id=${encodeURIComponent(
                      state.runId
                    )}&scope=asset_gen&path=${encodeURIComponent(
                      viewRel
                    )}&thumb=1" alt="">`
                  : `<span class="asset-picker-placeholder">${typeLabels[type][0]}</span>`;
                return `<div class="asset-picker-row-wrap">
                  <div class="asset-picker-row${selected ? " selected" : ""}">
                    <button class="asset-picker-row-media" type="button" data-asset-image-view="${escapeHtml(
                      key
                    )}" title="点击放大并左右浏览">${thumb}</button>
                    <label class="asset-picker-row-select" title="点击勾选这个资产">
                      <input type="checkbox" data-asset-key="${escapeHtml(key)}"${selected ? " checked" : ""}>
                      <span class="asset-picker-name">${escapeHtml(item.name)}</span>
                      ${assetRoleBadge(item)}
                    </label>
                    <span class="asset-edit-actions">
                      ${
                        viewRel
                          ? `<button class="asset-view-btn" type="button" data-asset-quick-modify="${escapeHtml(key)}">快速修改</button>
                             <button class="asset-view-btn" type="button" data-asset-enhance="${escapeHtml(key)}" title="不改构图，AI 4K 超分并降噪；无显卡自动 CPU 4K">4K高清</button>
                             <button class="asset-view-btn" type="button" data-asset-photoshop="${escapeHtml(key)}">${
                               state.assetPhotoshopSessions[key] ? "收回 PS" : "PS 编辑"
                             }</button>`
                          : ""
                      }
                    </span>
                    ${assetCandidateToggle(item)}
                    <span class="asset-type-badge">${typeLabels[type]}</span>
                    <span class="asset-status-badge ${status.className}">${status.label}</span>
                  </div>
                  ${assetCandidateStrip(item)}
                </div>`;
              })
              .join("")}</div>
          </div>`
        )
        .join("")
    : `<div class="viewer-empty">没有符合条件的资产。</div>`;
  const selected = state.assetGenSelected.size;
  $("asset-picker-count").textContent = `筛选 ${items.length} / 共 ${state.assetGenEntities.length} · 已选 ${selected}`;
  $("asset-selected-count").textContent = `已选 ${selected} 个`;
  const shareButton = $("asset-share");
  if (shareButton && !shareButton.disabled) {
    shareButton.textContent = selected
      ? `分享已选 ${selected}`
      : "分享筛选结果";
  }
  const pickButton = $("asset-pick-selected");
  if (pickButton) {
    pickButton.disabled = !selected;
    pickButton.textContent = selected
      ? `一键定稿已选（${selected}）`
      : "一键定稿已选";
  }
}

function closeAssetQuickPreview() {
  $("asset-quick-preview").classList.add("hidden");
  resetAssetPreviewZoom();
  $("asset-preview-image").removeAttribute("src");
  state.assetPreviewSlides = [];
  state.assetPreviewIndex = 0;
  state.assetPreviewVersionSnapshot = null;
}

function buildAssetPreviewSlides(startKey, startRelative = "") {
  const slides = [];
  for (const item of filteredAssetEntities()) {
    const key = assetEntityKey(item);
    const candidates = (item.candidate_images || []).filter(
      (candidate) => candidate.rel
    );
    if (!item.has_final && candidates.length) {
      candidates.forEach((candidate, index) =>
        slides.push({
          key,
          item,
          relative: candidate.rel,
          version: `候选 ${index + 1}/${candidates.length}`,
        })
      );
      continue;
    }
    const relative =
      state.assetCandidatePreview[key] ||
      item.final_rel ||
      item.latest_candidate_rel ||
      "";
    if (relative) {
      slides.push({
        key,
        item,
        relative,
        version:
          relative === item.final_rel && item.final_rel ? "当前终稿" : "当前预览",
      });
    }
  }
  if (startRelative && !slides.some((slide) => slide.relative === startRelative)) {
    const item = state.assetGenEntities.find(
      (entry) => assetEntityKey(entry) === startKey
    );
    if (item) slides.unshift({ key: startKey, item, relative: startRelative, version: "候选预览" });
  }
  return slides;
}

function renderAssetPreviewSlide() {
  const slides = state.assetPreviewSlides;
  const slide = slides[state.assetPreviewIndex];
  if (!slide) return closeAssetQuickPreview();
  const typeLabels = { character: "人物", location: "场景", item: "道具" };
  $("asset-preview-image").src = `/api/pipeline/file_raw?id=${encodeURIComponent(
    state.runId
  )}&scope=${encodeURIComponent(slide.scope || "asset_gen")}&path=${encodeURIComponent(
    slide.relative
  )}`;
  const typeLabel = slide.item.entity_type
    ? typeLabels[slide.item.entity_type] || "资产"
    : slide.kind || "图片";
  $("asset-preview-name").textContent = `${typeLabel} · ${slide.item.name}${
    slide.version ? ` · ${slide.version}` : ""
  }`;
  $("asset-preview-counter").textContent = `${state.assetPreviewIndex + 1} / ${slides.length}`;
  $("asset-preview-prev").disabled = slides.length < 2;
  $("asset-preview-next").disabled = slides.length < 2;
  const canEditAsset = Boolean(
    (slide.scope || "asset_gen") === "asset_gen" &&
      slide.key &&
      slide.item.entity_type
  );
  const editActionIds = [
    "asset-preview-pick",
    "asset-preview-modify",
    "asset-preview-enhance",
    "asset-preview-photoshop",
    "asset-preview-versions",
  ];
  $("asset-preview-actions").classList.remove("hidden");
  editActionIds.forEach((id) => $(id).classList.toggle("hidden", !canEditAsset));
  $("asset-preview-wechat")?.classList.toggle("hidden", !slide.relative);
  const isFinal = Boolean(
    canEditAsset && slide.item.final_rel && slide.relative === slide.item.final_rel
  );
  const versions = (slide.item.candidate_images || []).filter(
    (candidate) => candidate.rel
  );
  $("asset-preview-pick").disabled = isFinal;
  $("asset-preview-pick").textContent = isFinal ? "当前终稿" : "拍板当前";
  $("asset-preview-versions").disabled =
    !state.assetPreviewVersionSnapshot && versions.length < 2;
  $("asset-preview-versions").textContent = state.assetPreviewVersionSnapshot
    ? "退出多版"
    : "查看多版";
  $("asset-preview-photoshop").textContent = state.assetPhotoshopSessions[slide.key]
    ? "收回 PS"
    : "PS 编辑";
  resetAssetPreviewZoom();
}

function stepAssetPreview(offset) {
  const count = state.assetPreviewSlides.length;
  if (count < 2) return;
  state.assetPreviewIndex = (state.assetPreviewIndex + offset + count) % count;
  renderAssetPreviewSlide();
}

function currentAssetPreviewSlide() {
  return state.assetPreviewSlides[state.assetPreviewIndex] || null;
}

const ASSET_PREVIEW_MIN_ZOOM = 1;
const ASSET_PREVIEW_MAX_ZOOM = 6;

function renderAssetPreviewZoom() {
  const canvas = $("asset-preview-canvas");
  const image = $("asset-preview-image");
  const badge = $("asset-preview-zoom");
  if (!canvas || !image || !badge) return;
  const zoom = state.assetPreviewZoom;
  image.style.transform = `translate3d(${state.assetPreviewPanX}px, ${state.assetPreviewPanY}px, 0) scale(${zoom})`;
  canvas.classList.toggle("zoomed", zoom > 1.001);
  badge.textContent = `${Math.round(zoom * 100)}%`;
  badge.classList.toggle("hidden", zoom <= 1.001);
  if (state.assetPreviewSlides.length) {
    $("asset-preview-counter").textContent = `${
      state.assetPreviewIndex + 1
    } / ${state.assetPreviewSlides.length}${
      zoom > 1.001 ? ` · ${Math.round(zoom * 100)}%` : ""
    }`;
  }
}

function resetAssetPreviewZoom() {
  state.assetPreviewZoom = 1;
  state.assetPreviewPanX = 0;
  state.assetPreviewPanY = 0;
  renderAssetPreviewZoom();
}

function setAssetPreviewZoom(nextZoom, clientX = null, clientY = null) {
  const previousZoom = state.assetPreviewZoom;
  const zoom = Math.min(
    ASSET_PREVIEW_MAX_ZOOM,
    Math.max(ASSET_PREVIEW_MIN_ZOOM, nextZoom)
  );
  if (Math.abs(zoom - previousZoom) < 0.0005) return;
  if (zoom <= 1.001) {
    state.assetPreviewPanX = 0;
    state.assetPreviewPanY = 0;
  } else if (Number.isFinite(clientX) && Number.isFinite(clientY)) {
    const rect = $("asset-preview-canvas").getBoundingClientRect();
    const originX = clientX - (rect.left + rect.width / 2);
    const originY = clientY - (rect.top + rect.height / 2);
    const ratio = zoom / previousZoom;
    state.assetPreviewPanX =
      originX - (originX - state.assetPreviewPanX) * ratio;
    state.assetPreviewPanY =
      originY - (originY - state.assetPreviewPanY) * ratio;
  }
  state.assetPreviewZoom = zoom;
  renderAssetPreviewZoom();
}

async function openChatImagePreview(button) {
  if (!state.runId || !button) return;
  const scope = button.dataset.viewerScope || "asset_gen";
  const relative = button.dataset.viewerPath || "";
  if (!relative) return;
  if (scope === "asset_gen") {
    if (!state.assetGenEntities.length) {
      try {
        const data = await apiJson(
          `/api/asset_gen/entities?id=${encodeURIComponent(state.runId)}`
        );
        state.assetGenEntities = data.items || [];
      } catch {}
    }
    const item = state.assetGenEntities.find(
      (entry) =>
        entry.final_rel === relative ||
        entry.latest_candidate_rel === relative ||
        (entry.candidate_images || []).some(
          (candidate) => candidate.rel === relative
        )
    );
    if (item) {
      openAssetCandidatePreview(assetEntityKey(item), relative);
      return;
    }
  }
  const group = button.closest(".chat-images");
  const buttons = group
    ? [...group.querySelectorAll("[data-chat-image][data-viewer-path]")]
    : [button];
  state.assetPreviewVersionSnapshot = null;
  state.assetPreviewSlides = buttons.map((entry) => ({
    key: "",
    scope: entry.dataset.viewerScope || scope,
    relative: entry.dataset.viewerPath || "",
    kind: entry.dataset.chatImageKind || "图片",
    item: {
      entity_type: "",
      name: entry.dataset.chatImageName || entry.title || "图片预览",
      candidate_images: [],
    },
    version: "",
  }));
  state.assetPreviewIndex = Math.max(0, buttons.indexOf(button));
  renderAssetPreviewSlide();
  $("asset-quick-preview").classList.remove("hidden");
}

function showCurrentAssetVersions() {
  if (state.assetPreviewVersionSnapshot) {
    const snapshot = state.assetPreviewVersionSnapshot;
    state.assetPreviewSlides = snapshot.slides;
    const restoredIndex = state.assetPreviewSlides.findIndex(
      (slide) => slide.key === snapshot.key && slide.relative === snapshot.relative
    );
    state.assetPreviewIndex =
      restoredIndex >= 0
        ? restoredIndex
        : Math.min(snapshot.index, Math.max(0, state.assetPreviewSlides.length - 1));
    state.assetPreviewVersionSnapshot = null;
    renderAssetPreviewSlide();
    return;
  }
  const current = currentAssetPreviewSlide();
  if (!current) return;
  const candidates = (current.item.candidate_images || []).filter(
    (candidate) => candidate.rel
  );
  if (candidates.length < 2) return toast("这个资产没有更多版本");
  state.assetPreviewVersionSnapshot = {
    slides: state.assetPreviewSlides,
    index: state.assetPreviewIndex,
    key: current.key,
    relative: current.relative,
  };
  state.assetPreviewSlides = candidates.map((candidate, index) => ({
    key: current.key,
    item: current.item,
    relative: candidate.rel,
    version:
      candidate.rel === current.item.final_rel
        ? `当前终稿 · ${index + 1}/${candidates.length}`
        : `候选 ${index + 1}/${candidates.length}`,
  }));
  state.assetPreviewIndex = Math.max(
    0,
    state.assetPreviewSlides.findIndex(
      (slide) => slide.relative === current.relative
    )
  );
  renderAssetPreviewSlide();
}

function assetEditTarget(key) {
  const item = state.assetGenEntities.find(
    (entry) => assetEntityKey(entry) === key
  );
  if (!item) return null;
  const relative =
    state.assetCandidatePreview[key] ||
    item.final_rel ||
    item.latest_candidate_rel ||
    "";
  return relative ? { item, relative } : null;
}

async function reloadAssetEntities() {
  const types = assetFilterTypes();
  const params = new URLSearchParams({ id: state.runId });
  if (types.length) params.set("types", types.join(","));
  const data = await apiJson(`/api/asset_gen/entities?${params.toString()}`);
  state.assetGenEntities = data.items || [];
  renderAssetPicker();
}

function quickModifyAsset(key, relative = "") {
  const target = assetEditTarget(key);
  if (!target) return toast("这个资产还没有可修改的图片");
  if (relative) target.relative = relative;
  state.assetQuickModifyTarget = target;
  $("asset-quick-modify-title").textContent = `快速修改 · ${target.item.name}`;
  const input = $("asset-quick-modify-input");
  input.value = "";
  $("asset-quick-modify-modal").classList.remove("hidden");
  window.setTimeout(() => input.focus(), 30);
}

async function submitAssetQuickModify() {
  const target = state.assetQuickModifyTarget;
  const input = $("asset-quick-modify-input");
  const instruction = input.value.trim();
  if (!target) return closeModal("asset-quick-modify-modal");
  if (!instruction) return toast("先填写需要修改的细节");
  const button = $("asset-quick-modify-submit");
  button.disabled = true;
  button.textContent = "提交中…";
  try {
    const data = await apiJson("/api/asset_gen/repair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        path: target.relative,
        instruction,
      }),
    });
    if (!data.ok) throw new Error(data.error || "提交快速修改失败");
    state.run = data.state;
    updateSummaryFromRun();
    startAssetPolling();
    state.assetQuickModifyTarget = null;
    closeModal("asset-quick-modify-modal");
    toast("已提交快速修改；完成后会自动回到候选区");
  } catch (error) {
    toast(`快速修改失败：${error.message}`);
  } finally {
    button.disabled = false;
    button.textContent = "提交修改";
  }
}

async function enhanceAsset(key, relative = "") {
  const target = assetEditTarget(key);
  if (!target) return toast("这个资产还没有可处理的图片");
  if (relative) target.relative = relative;
  toast(`正在 4K 高清处理「${target.item.name}」…`);
  try {
    const data = await apiJson("/api/asset_gen/enhance", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, path: target.relative }),
    });
    if (!data.ok) throw new Error(data.error || "高清降噪失败");
    state.run = data.state;
    await reloadAssetEntities();
    updateSummaryFromRun();
    if (!$("asset-quick-preview").classList.contains("hidden")) {
      closeAssetQuickPreview();
    }
    const modeLabel = data.mode === "ai_gpu_4k" ? "AI GPU 4K" : "CPU 4K";
    toast(`${modeLabel} 完成（${data.size?.width || "?"}×${
      data.size?.height || "?"
    }）；新图已放入候选区，原图保留`);
  } catch (error) {
    toast(`高清降噪失败：${error.message}`);
  }
}

function photoshopSessionKey(item) {
  return `${item.entity_type}:${item.name}`;
}

async function syncPhotoshopSessions() {
  if (!state.runId) return;
  try {
    const data = await apiJson(
      `/api/asset_gen/photoshop_sessions?id=${encodeURIComponent(state.runId)}`
    );
    if (!data.ok) return;
    const next = {};
    for (const session of data.sessions || []) {
      if (!session.entity_type || !session.name) continue;
      next[photoshopSessionKey(session)] = session.token;
    }
    state.assetPhotoshopSessions = next;
  } catch {}
}

async function collectPhotoshopSession(key, token, options = {}) {
  const auto = Boolean(options.auto);
  try {
    const data = await apiJson("/api/asset_gen/photoshop_collect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, token }),
    });
    if (!data.ok) {
      if (data.code === "session_missing") {
        delete state.assetPhotoshopSessions[key];
        delete state.photoshopSeenRunning[token];
        renderAssetPicker();
        if (!$("asset-quick-preview").classList.contains("hidden")) {
          renderAssetPreviewSlide();
        }
        if (!auto) toast("PS 编辑会话已失效，已重置，请重新打开 PS");
        return;
      }
      if ((data.code === "no_save" || data.code === "no_change") && !auto) {
        const exit = window.confirm(
          `${data.error || "还没有检测到 Photoshop 的保存结果"}。\n\n如果你已经改好，请在 Photoshop 里按 Ctrl+S，或“另存为”PSD/PNG 后再点“收回 PS”。\n\n是否退出本次 PS 编辑？`
        );
        if (exit) await cancelPhotoshopSession(key, token);
        return;
      }
      throw new Error(data.error || "收回 PS 结果失败");
    }
    delete state.assetPhotoshopSessions[key];
    delete state.photoshopSeenRunning[token];
    state.run = data.state || state.run;
    await reloadAssetEntities();
    updateSummaryFromRun();
    if (!$("asset-quick-preview").classList.contains("hidden")) {
      renderAssetPreviewSlide();
    }
    toast(
      data.skipped === "no_change"
        ? "PS 中没有检测到实际修改，本次编辑已结束"
        : "PS 修改已收回候选区，原图保留"
    );
  } catch (error) {
    if (!auto) toast(`PS 编辑失败：${error.message}`);
  }
}

async function cancelPhotoshopSession(key, token, options = {}) {
  const auto = Boolean(options.auto);
  try {
    const data = await apiJson("/api/asset_gen/photoshop_cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, token }),
    });
    if (!data.ok) throw new Error(data.error || "退出 PS 编辑失败");
    delete state.assetPhotoshopSessions[key];
    delete state.photoshopSeenRunning[token];
    state.run = data.state || state.run;
    await reloadAssetEntities();
    updateSummaryFromRun();
    if (!$("asset-quick-preview").classList.contains("hidden")) {
      renderAssetPreviewSlide();
    }
    toast(
      auto ? "PS 已退出且没有保存结果，本次编辑已自动结束" : "已退出本次 PS 编辑"
    );
  } catch (error) {
    delete state.assetPhotoshopSessions[key];
    renderAssetPicker();
    if (!auto) toast(`退出 PS 失败：${error.message}`);
  }
}

function stopPhotoshopPolling() {
  if (state.photoshopPollTimer) clearInterval(state.photoshopPollTimer);
  state.photoshopPollTimer = null;
}

function startPhotoshopPolling() {
  stopPhotoshopPolling();
  if (!state.runId) return;
  state.photoshopPollTimer = setInterval(() => {
    void photoshopStatusTick();
  }, 3000);
}

async function photoshopStatusTick() {
  if (!state.runId) return stopPhotoshopPolling();
  if (state.photoshopBusy) return;
  if (
    $("asset-gen-modal")?.classList.contains("hidden") &&
    $("asset-quick-preview")?.classList.contains("hidden")
  ) {
    return stopPhotoshopPolling();
  }
  if (!Object.keys(state.assetPhotoshopSessions).length) {
    return stopPhotoshopPolling();
  }
  state.photoshopBusy = true;
  try {
    const data = await apiJson(
      `/api/asset_gen/photoshop_sessions?id=${encodeURIComponent(state.runId)}`
    );
    if (!data.ok) return;
    const sessions = data.sessions || [];
    const next = {};
    for (const session of sessions) {
      if (!session.entity_type || !session.name) continue;
      next[photoshopSessionKey(session)] = session.token;
    }
    const beforeKeys = Object.keys(state.assetPhotoshopSessions);
    const changed =
      beforeKeys.length !== Object.keys(next).length ||
      beforeKeys.some(
        (key) => state.assetPhotoshopSessions[key] !== next[key]
      );
    state.assetPhotoshopSessions = next;
    if (data.photoshop_running === true) {
      for (const session of sessions) {
        state.photoshopSeenRunning[session.token] = true;
      }
    }
    const canAuto =
      data.running_known === true && data.photoshop_running === false;
    for (const session of sessions) {
      const key = photoshopSessionKey(session);
      if (session.saved && session.changed !== false) {
        delete state.photoshopMissTicks[session.token];
        if (canAuto && state.assetPhotoshopSessions[key]) {
          await collectPhotoshopSession(key, session.token, { auto: true });
        }
        continue;
      }
      if (!canAuto) {
        delete state.photoshopMissTicks[session.token];
        continue;
      }
      const seen = Boolean(state.photoshopSeenRunning[session.token]);
      const openedAt = new Date(session.opened_at || "").getTime();
      if (!seen && Number.isFinite(openedAt) && Date.now() - openedAt < 15000) {
        continue;
      }
      state.photoshopMissTicks[session.token] =
        (state.photoshopMissTicks[session.token] || 0) + 1;
      const threshold = seen ? 2 : 3;
      if (state.photoshopMissTicks[session.token] >= threshold) {
        delete state.photoshopMissTicks[session.token];
        delete state.photoshopSeenRunning[session.token];
        await cancelPhotoshopSession(key, session.token, { auto: true });
      }
    }
    if (changed) {
      renderAssetPicker();
      if (!$("asset-quick-preview").classList.contains("hidden")) {
        renderAssetPreviewSlide();
      }
    }
  } catch {
  } finally {
    state.photoshopBusy = false;
  }
}

async function editAssetInPhotoshop(key, relative = "") {
  const existingToken = state.assetPhotoshopSessions[key];
  if (existingToken) {
    await collectPhotoshopSession(key, existingToken);
    return;
  }
  const target = assetEditTarget(key);
  if (!target) return toast("这个资产还没有可编辑的图片");
  if (relative) target.relative = relative;
  try {
    const data = await apiJson("/api/asset_gen/photoshop_open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, path: target.relative }),
    });
    if (!data.ok) throw new Error(data.error || "打开 Photoshop 失败");
    state.assetPhotoshopSessions[key] = data.token;
    renderAssetPicker();
    if (!$("asset-quick-preview").classList.contains("hidden")) {
      renderAssetPreviewSlide();
    }
    startPhotoshopPolling();
    toast(
      data.saved
        ? "已找到这张图之前的 PS 保存结果，点“收回 PS”取回"
        : "已用 Photoshop 打开副本；修改后按 Ctrl+S（或另存为 PSD/PNG），再点“收回 PS”"
    );
  } catch (error) {
    toast(`PS 编辑失败：${error.message}`);
  }
}

function selectedOrAllAssetItems(items, selectedOnly = false) {
  if (!selectedOnly) return items;
  return items.filter((item) =>
    state.assetGenSelected.has(assetEntityKey(item))
  );
}

async function downloadFinalAssetJson(selectedOnly = false) {
  if (!state.runId) return toast("先添加项目");
  try {
    const data = await apiJson(
      `/api/asset_gen/entities?id=${encodeURIComponent(state.runId)}`
    );
    const items = selectedOrAllAssetItems(data.items || [], selectedOnly);
    if (!items.length) {
      return toast(selectedOnly ? "先勾选要组合的资产" : "资产库还没有可导出的资产");
    }
    const sections = {
      character: { title: "人物设定", nameKey: "角色名称", rows: [] },
      location: { title: "场景设定", nameKey: "场景名称", rows: [] },
      item: { title: "道具设定", nameKey: "道具名称", rows: [] },
    };
    for (const item of items) {
      const section = sections[item.entity_type];
      if (!section) continue;
      section.rows.push({
        [section.nameKey]: item.name || "",
        身份: item.identity || "",
        角色定位: item.role_label || "",
        资产ID: item.entity_id || "",
        资产状态: item.has_final
          ? "终稿"
          : item.in_progress
            ? "生成中"
            : item.has_candidate
              ? "有候选"
              : "未生成",
        同步状态: item.synced === false ? "待同步" : "已同步",
        终稿图: item.final_rel || "",
        最新候选图: item.latest_candidate_rel || "",
        候选数: item.candidate_count || 0,
        候选图: (item.candidate_images || []).map((candidate) => ({
          路径: candidate.rel || "",
          来源: candidate.source || "zizi",
        })),
      });
    }
    const stats = Object.fromEntries(
      Object.entries(sections).map(([type, section]) => [
        section.title,
        {
          总数: section.rows.length,
          终稿: section.rows.filter((row) => row.资产状态 === "终稿").length,
        },
      ])
    );
    const payload = {
      项目: state.run?.drama || "",
      运行ID: state.runId,
      风格: state.run?.style_dir || state.run?.style || "",
      导出时间: new Date().toLocaleString("zh-CN"),
      统计: stats,
      组合范围: selectedOnly ? "用户勾选资产" : "全部资产",
      说明:
        "最终版资产 JSON：终稿图字段为该资产当前采用的终稿相对路径；候选图保留全部候选路径。人物、场景、道具可自由混合组合。",
      ...Object.fromEntries(
        Object.entries(sections).map(([, section]) => [section.title, section.rows])
      ),
    };
    const safeName = String(state.run?.drama || "资产库")
      .replace(/[<>:"/\\|?*]+/g, "_")
      .slice(0, 80);
    const blob = new Blob([JSON.stringify(payload, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${safeName}_资产清单_${selectedOnly ? `自由组合_${items.length}项` : "最终版"}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1200);
    toast(
      `${selectedOnly ? "自由组合" : "最终版"}资产 JSON 已生成：${items.length} 项，包含 ${
        stats["人物设定"].终稿
      } 个人物终稿`
    );
  } catch (error) {
    toast(`生成最终版资产 JSON 失败：${error.message}`);
  }
}

function manifestRowMap(manifest) {
  return {
    character: new Map(
      (manifest["人物设定"] || []).map((row) => [row["角色名称"], row])
    ),
    location: new Map(
      (manifest["场景设定"] || []).map((row) => [row["场景名称"], row])
    ),
    item: new Map(
      (manifest["道具设定"] || []).map((row) => [row["道具名称"], row])
    ),
  };
}

function exportAssetSections(items, mode, manifest = {}) {
  const sections = {
    character: { title: "人物设定", nameKey: "角色名称", rows: [] },
    location: { title: "场景设定", nameKey: "场景名称", rows: [] },
    item: { title: "道具设定", nameKey: "道具名称", rows: [] },
  };
  const manifestRows = manifestRowMap(manifest);
  for (const item of items) {
    const section = sections[item.entity_type];
    if (!section) continue;
    const source = manifestRows[item.entity_type]?.get(item.name) || {};
    const identity = source["身份"] || item.identity || "";
    if (mode === "字字动画") {
      section.rows.push({
        [section.nameKey]: item.name || "",
        角色映射:
          item.entity_type === "character"
            ? source["角色映射"] || `@${item.name || ""}`
            : "",
        身份: identity,
        外观描述:
          item.entity_type === "character"
            ? source["外观描述"] || identity
            : "",
        场景描述:
          item.entity_type === "location"
            ? source["场景描述"] || identity
            : "",
        剧情功能:
          item.entity_type === "item" ? source["剧情功能"] || "" : "",
        道具描述:
          item.entity_type === "item"
            ? source["道具描述"] || identity
            : "",
      });
    } else {
      section.rows.push({
        [section.nameKey]: item.name || "",
        身份: identity,
        外观描述: source["外观描述"] || identity,
        场景描述:
          item.entity_type === "location"
            ? source["场景描述"] || identity
            : "",
        剧情功能:
          item.entity_type === "item" ? source["剧情功能"] || "" : "",
        道具描述:
          item.entity_type === "item"
            ? source["道具描述"] || identity
            : "",
        最终图: item.final_rel || "",
      });
    }
  }
  return sections;
}

function exportZiziAssetPayload(items, manifest = {}) {
  const manifestRows = manifestRowMap(manifest);
  const payload = {};
  const keyByType = {
    character: "characters",
    location: "locations",
    item: "props",
  };
  for (const item of items) {
    const key = keyByType[item.entity_type];
    if (!key) continue;
    const source = manifestRows[item.entity_type]?.get(item.name) || {};
    let description = "";
    if (item.entity_type === "character") {
      description = [
        (source["身份"] || item.identity || "").trim(),
        (source["外观描述"] || item.identity || "").trim(),
      ]
        .filter(Boolean)
        .join("\n");
    } else if (item.entity_type === "location") {
      description = (source["场景描述"] || item.identity || "").trim();
    } else {
      description = [
        (source["剧情功能"] || "").trim(),
        (source["道具描述"] || item.identity || "").trim(),
      ]
        .filter(Boolean)
        .join("\n");
    }
    if (!description) continue;
    const entry = {
      name: item.name || "",
    };
    const alias =
      source["别名"] ||
      source["场景别名"] ||
      source["道具别名"] ||
      "";
    if (alias) entry.alias = alias;
    entry.description = description;
    if (item.final_rel) entry.images = [item.final_rel];
    payload[key] = payload[key] || [];
    payload[key].push(entry);
  }
  return payload;
}

function downloadJsonBlob(payload, filename) {
  const blob = new Blob([JSON.stringify(payload, null, 2)], {
    type: "application/json;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1200);
}

async function downloadAssetJsonFor(mode, selectedOnly = false) {
  if (mode === "最终版") {
    return downloadFinalAssetJson(selectedOnly);
  }
  if (!state.runId) return toast("先添加项目");
  try {
    const [data, manifestData] = await Promise.all([
      apiJson(`/api/asset_gen/entities?id=${encodeURIComponent(state.runId)}`),
      apiJson(
        `/api/pipeline/content?id=${encodeURIComponent(state.runId)}&stage=assets`
      ).catch(() => ({})),
    ]);
    const items = selectedOrAllAssetItems(data.items || [], selectedOnly);
    if (!items.length) {
      return toast(selectedOnly ? "先勾选要组合的资产" : "资产库还没有可导出的资产");
    }
    let manifest = {};
    try {
      manifest = JSON.parse(manifestData.content || "{}") || {};
    } catch {
      manifest = {};
    }
    const safeName = String(state.run?.drama || "资产库")
      .replace(/[<>:"/\\|?*]+/g, "_")
      .slice(0, 80);
    if (mode === "字字动画") {
      const ziziPayload = exportZiziAssetPayload(items, manifest);
      const count = Object.values(ziziPayload).reduce(
        (total, rows) => total + rows.length,
        0
      );
      if (!count) throw new Error("资产缺少可用描述");
      downloadJsonBlob(
        ziziPayload,
        `${safeName}_资产清单_${selectedOnly ? `自由组合_${items.length}项_` : ""}字字动画.json`
      );
      toast(`字字动画 JSON 已生成：${count} 项`);
      return;
    }
    const sections = exportAssetSections(items, mode, manifest);
    const payload = {
      项目: state.run?.drama || "",
      运行ID: state.runId,
      风格: state.run?.style_dir || state.run?.style || "",
      导出时间: new Date().toLocaleString("zh-CN"),
      组合范围: selectedOnly ? "用户勾选资产" : "全部资产",
      格式: "hanshuang.asset.import",
      说明: "寒霜资产参考结构：按人物/场景/道具名称与最终图整理，便于交接和导入。",
      ...Object.fromEntries(
        Object.entries(sections).map(([, section]) => [section.title, section.rows])
      ),
    };
    downloadJsonBlob(
      payload,
      `${safeName}_资产清单_${selectedOnly ? `自由组合_${items.length}项_` : ""}寒霜.json`
    );
    toast(`${selectedOnly ? "自由组合 " : ""}${mode} JSON 已生成：${items.length} 项`);
  } catch (error) {
    toast(`生成${mode} JSON 失败：${error.message}`);
  }
}

async function hanshuangBundleAction(
  selectedOnly = false,
  importNow = false,
  options = {}
) {
  if (!state.runId || state.assetBusy) return false;
  const items = selectedOnly
    ? state.assetGenEntities.filter((item) =>
        state.assetGenSelected.has(assetEntityKey(item))
      )
    : state.assetGenEntities;
  if (!items.length) {
    toast(selectedOnly ? "先勾选要打包的资产" : "资产库还没有可打包资产");
    return false;
  }
  const region = options.region || localStorage.getItem("hanshuang-asset-region") || "cn";
  const label = { cn: "国内", databao: "CZ", wan3: "万相" }[region] || region;
  if (importNow) {
    const confirmed = window.confirm(
      `将 ${items.length} 个资产的终稿图片和 JSON 一起打包，并直接导入寒霜「${label}」资产库。\n\n` +
      "寒霜必须完全退出；写库前会自动备份。继续吗？"
    );
    if (!confirmed) return false;
  }
  state.assetBusy = true;
  renderAssetPicker();
  try {
    const data = await apiJson(
      importNow
        ? "/api/asset_gen/hanshuang_bundle_import"
        : "/api/asset_gen/hanshuang_bundle",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id: state.runId,
          keys: items.map(assetEntityKey),
          region,
          create_project: options.createProject !== false,
        }),
      }
    );
    if (data.state) state.run = data.state;
    const bundle = data.bundle || data;
    assetShareResult = bundle;
    if (!data.ok) {
      if (bundle?.zip_name) {
        $("asset-share-summary").textContent =
          `图文包已生成 ${bundle.count || 0} 个，但自动导入未完成：${data.error || "未知错误"}`;
        $("asset-share-name").textContent = bundle.zip_name;
        $("asset-share-path").textContent = bundle.zip_path || bundle.package_dir || "";
        $("asset-share-modal").classList.remove("hidden");
      }
      const skipped = data.skipped || bundle?.skipped || [];
      const detail = skipped.length
        ? `；${skipped.slice(0, 5).join("、")}${skipped.length > 5 ? ` 等 ${skipped.length} 项` : ""}`
        : "";
      throw new Error(`${data.error || "寒霜图文打包失败"}${detail}`);
    }
    $("asset-share-summary").textContent = importNow
      ? `图片 + JSON 已打包 ${bundle.count || 0} 个，并直接导入寒霜；上传 Active ${data.import?.active || 0} 个。`
      : `已按寒霜预设格式打包 ${bundle.count || 0} 个：presets.json + images/。`;
    $("asset-share-name").textContent = bundle.zip_name;
    $("asset-share-path").textContent =
      bundle.hanshuang_package_dir || bundle.zip_path || bundle.package_dir || "";
    $("asset-share-modal").classList.remove("hidden");
    toast(data.message || `寒霜图文包已生成：${bundle.count || 0} 个`);
    return true;
  } catch (error) {
    toast(error.message);
    return false;
  } finally {
    state.assetBusy = false;
    updateSummaryFromRun();
    renderAll(true);
  }
}

function openHanshuangBundleModal() {
  if (!state.runId) return toast("先打开项目");
  const selected = state.assetGenSelected.size;
  $("asset-hanshuang-subtitle").textContent = selected
    ? `当前将处理已勾选的 ${selected} 个资产；只有已拍板终稿会进入包和寒霜。`
    : "当前未勾选资产，将处理全部已拍板终稿。";
  const saved = localStorage.getItem("hanshuang-asset-region") || "cn";
  const input = document.querySelector(
    `input[name="asset-hanshuang-region"][value="${saved}"]`
  );
  if (input) input.checked = true;
  renderHanshuangBundleOptions();
  $("asset-hanshuang-modal").classList.remove("hidden");
}

function renderHanshuangBundleOptions() {
  for (const option of $("asset-hanshuang-modal").querySelectorAll(".asset-rerun-option")) {
    option.classList.toggle("selected", Boolean(option.querySelector("input")?.checked));
  }
}

function selectedHanshuangBundleOptions() {
  const region = document.querySelector(
    'input[name="asset-hanshuang-region"]:checked'
  )?.value || "cn";
  localStorage.setItem("hanshuang-asset-region", region);
  state.hanshuangAssetViewRegion = region;
  return {
    region,
    createProject: $("asset-hanshuang-create-project").checked,
  };
}

function hideAssetJsonMenu() {
  document.getElementById("asset-json-menu")?.remove();
}

function showAssetJsonMenu(anchor) {
  hideAssetJsonMenu();
  const menu = document.createElement("div");
  menu.id = "asset-json-menu";
  menu.className = "asset-json-menu";
  const selected = state.assetGenSelected.size;
  menu.innerHTML = `
    <button class="asset-json-option asset-json-combine" type="button" data-json-target="最终版" data-json-selected="1"${selected ? "" : " disabled"}>
      <span>自由组合已选 JSON${selected ? `（${selected} 项）` : ""}</span>
      <small>${selected ? "只组合当前勾选的人物、场景和道具" : "先在资产库勾选资产"}</small>
    </button>
    <button class="asset-json-option" type="button" data-json-target="字字动画" data-json-selected="1"${selected ? "" : " disabled"}>
      <span>已选 · 字字动画 JSON</span>
      <small>只导出已选资产，保留人物映射与描述</small>
    </button>
    <button class="asset-json-option" type="button" data-json-target="寒霜" data-json-selected="1"${selected ? "" : " disabled"}>
      <span>已选 · 寒霜 JSON</span>
      <small>只导出已选资产与终稿图</small>
    </button>
    <button class="asset-json-option" type="button" data-hanshuang-bundle="1" data-bundle-selected="1"${selected ? "" : " disabled"}>
      <span>已选 · 图片 + JSON 寒霜包</span>
      <small>把已选终稿图和 JSON 放进同一 ZIP</small>
    </button>
    <button class="asset-json-option" type="button" data-hanshuang-bundle-import="1" data-bundle-selected="1"${selected ? "" : " disabled"}>
      <span>已选 · 打包并直接导入寒霜</span>
      <small>自动归档、打包、上传并写入寒霜资产库</small>
    </button>
    <button class="asset-json-option asset-json-divider" type="button" data-json-target="字字动画">
      <span>全部 · 字字动画 JSON</span>
      <small>全部人物映射、外观描述、场景/道具结构</small>
    </button>
    <button class="asset-json-option" type="button" data-json-target="寒霜">
      <span>全部 · 寒霜 JSON</span>
      <small>全部人物、场景、道具与最终图</small>
    </button>
    <button class="asset-json-option" type="button" data-hanshuang-bundle="1">
      <span>全部 · 图片 + JSON 寒霜包</span>
      <small>全部已拍板终稿与寒霜 JSON 一起打包</small>
    </button>
    <button class="asset-json-option" type="button" data-hanshuang-bundle-import="1">
      <span>全部 · 打包并直接导入寒霜</span>
      <small>无需手搬，直接同步到当前寒霜资产库</small>
    </button>
    <button class="asset-json-option" type="button" data-json-target="最终版">
      <span>全部 · 最终版 JSON</span>
      <small>终稿路径、候选路径、状态统计</small>
    </button>`;
  document.body.append(menu);
  const rect = anchor.getBoundingClientRect();
  const left = Math.min(
    Math.max(12, rect.right - 260),
    window.innerWidth - menu.offsetWidth - 12
  );
  const top = Math.min(
    rect.bottom + 6,
    window.innerHeight - menu.offsetHeight - 12
  );
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

document.addEventListener("click", (event) => {
  const directImport = event.target.closest?.("[data-hanshuang-bundle-import]");
  if (directImport) {
    hideAssetJsonMenu();
    openHanshuangBundleModal();
    return;
  }
  const bundle = event.target.closest?.("[data-hanshuang-bundle]");
  if (bundle) {
    hideAssetJsonMenu();
    openHanshuangBundleModal();
    return;
  }
  const option = event.target.closest?.("[data-json-target]");
  if (option) {
    const mode = option.dataset.jsonTarget;
    const selectedOnly = option.dataset.jsonSelected === "1";
    hideAssetJsonMenu();
    void downloadAssetJsonFor(mode, selectedOnly);
    return;
  }
  if (!event.target.closest?.("#asset-json-menu")) hideAssetJsonMenu();
});

function openAssetQuickPreview(key) {
  const item = state.assetGenEntities.find(
    (entry) => assetEntityKey(entry) === key
  );
  if (!item) return;
  const relative =
    state.assetCandidatePreview[key] || item.final_rel || item.latest_candidate_rel;
  if (!relative) return toast("这个资产还没有可查看的图");
  state.assetPreviewVersionSnapshot = null;
  state.assetPreviewSlides = buildAssetPreviewSlides(key, relative);
  state.assetPreviewIndex = Math.max(
    0,
    state.assetPreviewSlides.findIndex(
      (slide) => slide.key === key && slide.relative === relative
    )
  );
  renderAssetPreviewSlide();
  $("asset-quick-preview").classList.remove("hidden");
}

function openAssetCandidatePreview(key, relative) {
  const item = state.assetGenEntities.find(
    (entry) => assetEntityKey(entry) === key
  );
  if (!item || !relative) return;
  state.assetPreviewVersionSnapshot = null;
  state.assetPreviewSlides = buildAssetPreviewSlides(key, relative);
  state.assetPreviewIndex = Math.max(
    0,
    state.assetPreviewSlides.findIndex(
      (slide) => slide.key === key && slide.relative === relative
    )
  );
  renderAssetPreviewSlide();
  $("asset-quick-preview").classList.remove("hidden");
}

async function pickAssetCandidate(key, relative) {
  if (!state.runId || !relative) return;
  try {
    const data = await apiJson("/api/asset_gen/pick", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, path: relative }),
    });
    if (!data.ok) throw new Error(data.error || "设为终稿失败");
    state.run = data.state;
    state.assetCandidateExpanded.delete(key);
    delete state.assetCandidatePreview[key];
    updateSummaryFromRun();
    const types = assetFilterTypes();
    const params = new URLSearchParams({ id: state.runId });
    if (types.length) params.set("types", types.join(","));
    const entities = await apiJson(
      `/api/asset_gen/entities?${params.toString()}`
    );
    state.assetGenEntities = entities.items || [];
    renderAssetPicker();
    if (!$("asset-quick-preview").classList.contains("hidden")) {
      closeAssetQuickPreview();
    }
    toast("已拍板为终稿；需要修改时可点「重新拍板」");
  } catch (error) {
    toast(`拍板失败：${error.message}`);
  }
}

async function bulkPickSelectedCandidates() {
  if (!state.runId || state.assetBusy) return false;
  const selectedItems = [...state.assetGenSelected]
    .map((key) =>
      state.assetGenEntities.find((item) => assetEntityKey(item) === key)
    )
    .filter(Boolean);
  if (!selectedItems.length) {
    toast("先勾选要定稿的资产");
    return false;
  }
  const paths = [];
  const skipped = [];
  for (const item of selectedItems) {
    const key = assetEntityKey(item);
    const candidates = item.candidate_images || [];
    let relative = state.assetCandidatePreview[key] || "";
    if (!candidates.some((candidate) => candidate.rel === relative)) {
      relative = item.latest_candidate_rel || "";
    }
    if (relative) paths.push(relative);
    else skipped.push(item.name);
  }
  const uniquePaths = [...new Set(paths)];
  if (!uniquePaths.length) {
    toast("所选资产没有可定稿的候选图");
    return false;
  }
  const ok = window.confirm(
    `将按每张卡当前选中的候选图，一键定稿 ${uniquePaths.length} 个资产。继续吗？`
  );
  if (!ok) return false;
  state.assetBusy = true;
  try {
    const data = await apiJson("/api/asset_gen/pick_many", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, paths: uniquePaths }),
    });
    if (!data.ok) throw new Error(data.error || "批量定稿失败");
    if (data.state) state.run = data.state;
    if (data.storyboard_missing && state.run) {
      state.run.storyboard_missing = data.storyboard_missing;
    }
    for (const item of selectedItems) {
      const key = assetEntityKey(item);
      state.assetCandidateExpanded.delete(key);
      delete state.assetCandidatePreview[key];
    }
    state.assetGenSelected.clear();
    updateSummaryFromRun();
    const types = assetFilterTypes();
    const params = new URLSearchParams({ id: state.runId });
    if (types.length) params.set("types", types.join(","));
    const entities = await apiJson(
      `/api/asset_gen/entities?${params.toString()}`
    );
    state.assetGenEntities = entities.items || [];
    renderAssetPicker();
    toast(
      `已批量定稿 ${data.selected || uniquePaths.length} 张`
      + (data.skipped?.length ? `；${data.skipped.length} 张未处理` : "")
    );
    if (skipped.length) toast(`没有候选图：${skipped.slice(0, 3).join("、")}`);
    if (data.skipped?.length) toast(data.skipped[0]);
    return true;
  } catch (error) {
    toast(`批量定稿失败：${error.message}`);
    return false;
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

async function openAssetGenerateModal(options = {}) {
  if (!state.runId) return toast("先添加项目");
  const types = Array.isArray(options.types) ? options.types : null;
  state.assetRegenerateMode = Boolean(options.regenerate);
  $("asset-generate-start").textContent = state.assetRegenerateMode
    ? "重新抽取所选"
    : "加入字字队列";
  $("asset-gen-title").textContent =
    options.status === "unfinished"
      ? "补齐未完成资产"
      : state.assetRegenerateMode
        ? "批量重新抽取资产"
        : "字字动画生图";
  $("asset-gen-subtitle").textContent =
    options.status === "unfinished"
      ? "当前只显示未生成或未终稿资产；全选筛选结果后加入字字队列即可补齐。"
      : state.assetRegenerateMode
        ? "所选资产会保留旧候选并重新排队；新图回来后自行对比挑选"
        : "挑选资产后加入队列；最多 5 个同时生成，完成一个自动补位";
  $("asset-status-filter").value = options.status || "all";
  if (typeof syncIosSelect === "function") {
    syncIosSelect($("asset-status-filter"));
  }
  if (types) {
    $("asset-type-character").checked = types.includes("character");
    $("asset-type-location").checked = types.includes("location");
    $("asset-type-item").checked = types.includes("item");
  }
  state.assetGenEntities = [];
  state.assetGenSelected.clear();
  closeAssetQuickPreview();
  $("asset-gen-modal").classList.remove("hidden");
  $("asset-picker-list").innerHTML = `<div class="viewer-empty">正在读取资产实体…</div>`;
  $("asset-picker-count").textContent = "正在读取资产…";
  $("asset-selected-count").textContent = "已选 0 个";
  try {
    const params = new URLSearchParams({ id: state.runId });
    if (types?.length) params.set("types", types.join(","));
    const data = await apiJson(
      `/api/asset_gen/entities?${params.toString()}`
    );
    state.assetGenEntities = data.items || [];
    state.assetCandidateExpanded = new Set(
      state.assetGenEntities
        .filter(
          (item) =>
            !item.has_final &&
            (item.candidate_images || []).length > 1
        )
        .map(assetEntityKey)
    );
    state.assetCandidatePreview = {};
    if (!state.assetGenEntities.length) {
      throw new Error((data.errors || []).join("；") || "没有可用资产");
    }
    const localCount = Number(data.local_count ?? state.assetGenEntities.length) || 0;
    const syncedCount = Number(data.synced_count) || 0;
    $("asset-sync-summary").textContent = `本地 ${localCount} · 字字已同步 ${syncedCount} · 待同步 ${Math.max(
      0,
      localCount - syncedCount
    )} · 最多 5 个并发`;
    if (data.errors?.length) toast(data.errors.join("；"));
    await syncPhotoshopSessions();
    renderAssetPicker();
    if (Object.keys(state.assetPhotoshopSessions).length) startPhotoshopPolling();
  } catch (error) {
    $("asset-picker-list").innerHTML = `<div class="viewer-empty">读取资产失败：${escapeHtml(
      error.message
    )}</div>`;
    $("asset-picker-count").textContent = "读取失败";
  }
}

function missingAssetTypeLabel(type) {
  return { character: "人物", location: "场景", item: "道具" }[type] || "人物";
}

function missingAssetStatusLabel(status) {
  return {
    pending: "待补录",
    waiting_final: "待出终稿",
    ready: "已可回归",
    covered: "清单已有",
    mapped: "已映射",
    identity_review: "需身份确认",
  }[status] || status;
}

function missingEpisodeLabel(episodes) {
  const values = (episodes || []).map((value) =>
    String(value).padStart(2, "0")
  );
  if (!values.length) return "来源集未知";
  if (values.length <= 8) return `第 ${values.join("、")} 集`;
  return `第 ${values.slice(0, 8).join("、")} 集等 ${values.length} 集`;
}

function updateMissingSelectionState() {
  const selected = state.missingSelected.size;
  const report = state.missingReport || {};
  const counts = report.counts || {};
  const unresolved =
    Number(counts.pending || 0) + Number(counts.waiting_final || 0);
  const readyEpisodes = (report.ready_episodes || []).length;
  $("missing-assets-status").textContent = `已选 ${selected} 项`;
  $("missing-apply").disabled = !selected;
  $("missing-rerun").disabled = unresolved > 0 || !readyEpisodes;
  $("missing-rerun").textContent = unresolved
    ? `还有 ${unresolved} 项待完成`
    : readyEpisodes
      ? `重跑受影响分镜 ${readyEpisodes} 集`
      : "重跑受影响分镜";
}

function previzMissingInfo() {
  const report = state.run?.storyboard_missing || {};
  const counts = report.counts || {};
  const unresolved =
    Number(counts.pending || 0) + Number(counts.waiting_final || 0);
  const episodes = (report.affected_episodes || []).map(Number);
  const batch = state.run?.previz_batch || {};
  const done = new Set((batch.missing_asset_rerun_done || []).map(Number));
  const previzAffected = episodes.filter((episode) => !done.has(episode));
  return {
    unresolved,
    episodes: previzAffected,
    readyEpisodes: (report.ready_episodes || []).length,
  };
}

function previzMissingRerunPanel() {
  const info = previzMissingInfo();
  if (!info.episodes.length || info.unresolved) return "";
  const running = state.run?.previz_batch?.status === "running";
  return `<div class="asset-missing-panel">
    <div class="asset-missing-panel-main">
      <b>缺资产预演回归 ${info.episodes.length} 集</b>
      <span>缺资产终稿已齐，可重跑受影响预演</span>
    </div>
    <button class="mini-btn" type="button" data-action="rerun-missing-previz"${
      running ? " disabled" : ""
    }>${
      running ? "预演运行中" : "重跑受影响预演"
    }</button>
  </div>`;
}

function renderMissingAssetsModal() {
  const report = state.missingReport || {};
  const counts = report.counts || {};
  const search = ($("missing-assets-search").value || "").trim().toLowerCase();
  const items = (report.items || []).filter(
    (item) =>
      item.status !== "covered" &&
      (!search ||
        item.name.toLowerCase().includes(search) ||
        (item.fallback || "").toLowerCase().includes(search))
  );
  $("missing-assets-summary").textContent = `共 ${
    counts.total || 0
  } 项 · 影响 ${(report.affected_episodes || []).length} 集 · 待补录 ${
    counts.pending || 0
  } · 待终稿 ${counts.waiting_final || 0} · 可回归 ${
    (report.ready_episodes || []).length
  } 集`;
  $("missing-assets-subtitle").textContent =
    "缺项来自分镜顶部提示；补入后进入字字动画生图，终稿齐全后只重跑受影响分镜。";
  if (!items.length) {
    $("missing-assets-list").innerHTML =
      '<div class="viewer-empty">当前筛选下没有缺资产。</div>';
    updateMissingSelectionState();
    return;
  }
  $("missing-assets-list").innerHTML = items
    .map((item) => {
      const selected = state.missingSelected.has(item.name);
      const type =
        state.missingTypeOverrides[item.name] || item.entity_type || "character";
      const locked = item.status !== "pending";
      const fallback = item.fallback
        ? ` · 原替代 ${item.fallback}`
        : "";
      return `<div class="missing-asset-row ${
        item.status === "ready"
          ? "ready"
          : item.status === "waiting_final"
            ? "waiting"
            : ""
      }">
        <input type="checkbox" data-missing-select="${escapeHtml(
          item.name
        )}"${selected && !locked ? " checked" : ""}${
          locked ? " disabled" : ""
        }>
        <div class="missing-asset-main">
          <div class="missing-asset-name">
            <span>${escapeHtml(item.name)}</span>
            <span class="missing-asset-status">${escapeHtml(
              missingAssetStatusLabel(item.status)
            )}</span>
          </div>
          <div class="missing-asset-meta">${escapeHtml(
            `${missingEpisodeLabel(item.episodes)}${fallback}`
          )}</div>
        </div>
        <select class="missing-asset-type" data-missing-type="${escapeHtml(
          item.name
        )}"${locked ? " disabled" : ""}>
          ${["character", "location", "item"]
            .map(
              (value) =>
                `<option value="${value}"${
                  value === type ? " selected" : ""
                }>${missingAssetTypeLabel(value)}</option>`
            )
            .join("")}
        </select>
        <span class="missing-asset-status">${escapeHtml(
          item.has_final ? "终稿已齐" : item.in_manifest ? "已入清单" : "未入清单"
        )}</span>
      </div>`;
    })
    .join("");
  updateMissingSelectionState();
}

async function openMissingAssetsModal() {
  if (!state.runId) return toast("先打开项目");
  $("missing-assets-modal").classList.remove("hidden");
  $("missing-assets-list").innerHTML =
    '<div class="viewer-empty">正在扫描分镜缺资产…</div>';
  $("missing-assets-summary").textContent = "正在扫描…";
  try {
    const data = await apiJson(
      `/api/pipeline/storyboard_missing?id=${encodeURIComponent(state.runId)}`
    );
    if (!data.ok) throw new Error(data.error || "缺资产扫描失败");
    state.missingReport = data.report || {};
    if (state.run) state.run.storyboard_missing = state.missingReport;
    state.missingSelected = new Set();
    state.missingTypeOverrides = {};
    renderMissingAssetsModal();
  } catch (error) {
    $("missing-assets-list").innerHTML = `<div class="viewer-empty">扫描失败：${escapeHtml(
      error.message
    )}</div>`;
    $("missing-assets-summary").textContent = "扫描失败";
  }
}

async function applyMissingAssets() {
  const report = state.missingReport || {};
  const items = (report.items || [])
    .filter((item) => state.missingSelected.has(item.name))
    .map((item) => ({
      name: item.name,
      entity_type:
        state.missingTypeOverrides[item.name] || item.entity_type || "character",
    }));
  if (!items.length) return toast("先选择要补入的缺资产");
  const ok = window.confirm(
    `将把 ${items.length} 项缺资产补入资产清单，并同步创建到字字动画。继续吗？`
  );
  if (!ok) return false;
  const button = $("missing-apply");
  button.disabled = true;
  button.textContent = "补入并同步中…";
  try {
    const data = await apiJson("/api/pipeline/storyboard_missing/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, items }),
    });
    if (!data.ok) throw new Error(data.error || "补入失败");
    state.missingReport = data.report || {};
    if (state.run) state.run.storyboard_missing = state.missingReport;
    state.missingSelected = new Set();
    state.missingTypeOverrides = {};
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    renderMissingAssetsModal();
    toast(
      `已补入 ${data.added?.length || 0} 项并同步字字动画；请生图后选终稿`
    );
    closeModal("missing-assets-modal");
    await openAssetGenerateModal();
    return true;
  } catch (error) {
    toast(`缺资产补入失败：${error.message}`);
    return false;
  } finally {
    button.disabled = false;
    button.textContent = "补入选中并同步字字";
    updateMissingSelectionState();
  }
}

async function rerunMissingAssetStoryboards() {
  const report = state.missingReport || {};
  const episodes = report.ready_episodes || [];
  const unresolved =
    Number(report.counts?.pending || 0) +
    Number(report.counts?.waiting_final || 0);
  if (unresolved) {
    return toast(`还有 ${unresolved} 项缺资产未完成，不能重跑分镜`);
  }
  if (!episodes.length) return toast("没有可重跑的受影响分镜");
  const ok = window.confirm(
    `将只重跑受缺资产影响的 ${episodes.length} 集分镜，其他已完成集不会重跑。继续吗？`
  );
  if (!ok) return false;
  const button = $("missing-rerun");
  button.disabled = true;
  button.textContent = "正在启动…";
  try {
    const data = await apiJson("/api/pipeline/storyboard_missing/rerun", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        episodes,
        model: state.model,
      }),
    });
    if (!data.ok) throw new Error(data.error || "重跑分镜失败");
    closeModal("missing-assets-modal");
    await loadRun(state.runId);
    toast(`已开始重跑 ${episodes.length} 集分镜`);
    return true;
  } catch (error) {
    toast(`重跑分镜失败：${error.message}`);
    return false;
  } finally {
    button.disabled = false;
    updateMissingSelectionState();
  }
}

async function rerunMissingAssetPreviz() {
  const info = previzMissingInfo();
  if (info.unresolved) {
    return toast(`还有 ${info.unresolved} 项缺资产未出终稿`);
  }
  if (!info.episodes.length) return toast("没有受影响的预演集");
  const ok = window.confirm(
    `将只重跑受缺资产影响的 ${info.episodes.length} 集白膜预演，其他已完成预演保留。继续吗？`
  );
  if (!ok) return false;
  try {
    const data = await apiJson("/api/pipeline/previz_batch/rerun_missing", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, episodes: info.episodes }),
    });
    if (!data.ok) throw new Error(data.error || "预演重跑失败");
    await loadRun(state.runId);
    toast(`已开始重跑 ${data.episodes?.length || info.episodes.length} 集预演`);
    return true;
  } catch (error) {
    toast(`预演重跑失败：${error.message}`);
    return false;
  }
}

async function assetSync() {
  if (!state.runId || state.assetBusy) return;
  state.assetBusy = true;
  renderAll();
  try {
    const data = await apiJson("/api/asset_gen/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "同步失败");
    state.run = data.state;
    toast("已同步资产到字字动画");
  } catch (error) {
    toast(`同步失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

async function approveAssetGroup(group) {
  if (!state.runId || state.assetBusy) return;
  state.assetBusy = true;
  renderAll();
  try {
    const data = await apiJson("/api/asset_gen/approve_group", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, group }),
    });
    if (!data.ok) throw new Error(data.error || "分组通过失败");
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    const label = { character: "人物", location: "场景", item: "道具" }[group] || "资产";
    toast(`${label}组已通过`);
  } catch (error) {
    toast(`分组通过失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

async function ensureAssetEntitiesSynced(items) {
  if (!items.some((item) => !item.entity_id)) return items;
  toast("首次提交前，正在把本地资产同步到字字动画…");
  const syncData = await apiJson("/api/asset_gen/sync", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: state.runId }),
  });
  if (!syncData.ok) {
    throw new Error(syncData.error || "同步资产到字字动画失败");
  }
  if (syncData.state) state.run = syncData.state;
  const data = await apiJson(
    `/api/asset_gen/entities?id=${encodeURIComponent(state.runId)}`
  );
  state.assetGenEntities = data.items || [];
  const localCount = Number(data.local_count ?? state.assetGenEntities.length) || 0;
  const syncedCount = Number(data.synced_count) || 0;
  $("asset-sync-summary").textContent = `本地 ${localCount} · 字字已同步 ${syncedCount} · 待同步 ${Math.max(
    0,
    localCount - syncedCount
  )} · 最多 5 个并发`;
  const keys = new Set(items.map(assetEntityKey));
  const resolved = state.assetGenEntities.filter(
    (item) => keys.has(assetEntityKey(item)) && item.entity_id
  );
  if (resolved.length !== items.length) {
    const missing = items
      .filter((item) => !resolved.some((row) => assetEntityKey(row) === assetEntityKey(item)))
      .slice(0, 5)
      .map((item) => item.name)
      .join("、");
    throw new Error(`同步后仍缺少实体：${missing || "未知资产"}`);
  }
  state.assetGenSelected = new Set(resolved.map(assetEntityKey));
  renderAssetPicker();
  return resolved;
}

async function syncAllAssetsToZizi() {
  if (!state.runId || state.assetBusy) return;
  const button = $("asset-sync-all");
  state.assetBusy = true;
  button.disabled = true;
  button.textContent = "同步中…";
  try {
    const data = await apiJson("/api/asset_gen/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "同步失败");
    state.run = data.state;
    await openAssetGenerateModal();
    toast("全部资产已同步到字字动画");
  } catch (error) {
    toast(`同步资产失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    button.disabled = false;
    button.textContent = "同步全部到字字";
  }
}

async function startAssetGenerate() {
  if (!state.runId || state.assetBusy) return;
  let selectedItems = state.assetGenEntities.filter((item) =>
    state.assetGenSelected.has(assetEntityKey(item))
  );
  if (!selectedItems.length) return toast("先选择要生成的资产");
  const batch = Math.max(1, Math.min(4, Number($("asset-generate-batch").value) || 1));
  state.assetBusy = true;
  renderAll();
  try {
    if (state.assetRegenerateMode) {
      const hasFinals = selectedItems.some((item) => item.has_final) ||
        state.assetGenEntities.some((item) => item.has_final);
      if (hasFinals) {
        const archive = await apiJson("/api/asset_gen/archive", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: state.runId }),
        });
        if (!archive.ok) {
          throw new Error(`重抽前归档失败：${archive.error || "未知错误"}`);
        }
        if (archive.state) state.run = archive.state;
        toast(`旧版已归档 ${archive.result?.archive?.count || 0} 张，再开始重抽`);
      }
    }
    selectedItems = await ensureAssetEntitiesSynced(selectedItems);
    const data = await apiJson("/api/asset_gen/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        items: selectedItems.map((item) => ({
          entity_type: item.entity_type,
          entity_id: item.entity_id,
          name: item.name,
        })),
        batch_num: batch,
      }),
    });
    if (!data.ok) throw new Error(data.error || "提交生图失败");
    state.run = data.state;
    closeModal("asset-gen-modal");
    toast(
      `${state.assetRegenerateMode ? "已重新提交" : "已选择"} ${selectedItems.length} 个；当前跑 ${
        data.running || 0
      } 个，排队 ${data.queued || 0} 个`
    );
    state.assetGenSelected.clear();
    startAssetPolling();
  } catch (error) {
    toast(`提交生图失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

async function assetPoll() {
  if (!state.runId || state.assetBusy) return;
  state.assetBusy = true;
  try {
    const data = await apiJson("/api/asset_gen/poll", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "刷新失败");
    state.run = data.state;
    updateSummaryFromRun();
    await refreshAssetViewerIfChanged(data.result || {});
  } catch (error) {
    toast(`刷新失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(false);
  }
}

async function refreshAssetViewerIfChanged(result) {
  const count =
    (result.candidates || []).length +
    (result.repair_jobs || []).length +
    (result.jobs || []).length +
    (result.queue || []).length;
  if (count === state.assetViewerCount) return;
  state.assetViewerCount = count;
  if (!state.viewer.open || state.viewer.scope !== "asset_gen") return;
  await loadViewerScope("asset_gen", state.viewer.selected?.path || "");
}

function stopAssetPolling() {
  if (state.assetPollTimer) clearInterval(state.assetPollTimer);
  state.assetPollTimer = null;
}

function startAssetPolling() {
  stopAssetPolling();
  state.assetPollTimer = setInterval(async () => {
    if (!state.runId || state.assetBusy) return;
    try {
      const data = await apiJson("/api/asset_gen/poll", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: state.runId }),
      });
      if (!data.ok || !data.state) return;
      const before = state.lastRenderSignature;
      state.run = preserveLiveStoryboardBatch(data.state);
      updateSummaryFromRun();
      const jobs = data.result?.jobs?.length || 0;
      const repairs = data.result?.repair_jobs?.length || 0;
      const queued = data.result?.queue?.length || 0;
      const stillRunning =
        state.run?.stages?.asset_gen?.status === "running";
      // 后端在「队列空但仍有排队的实体」时会保持 running 状态
      //（等下一轮 poll 由 _fill_asset_slots 补位提交）。
      // 原来只看 jobs/queue 数量，0 个就停轮询 —— 正好卡在两批之间，
      // 用户看到的界面就再也不动了。状态还是 running 就继续轮询。
      if (!jobs && !repairs && !queued) stopAssetPolling();
      if (stillRunning && !state.assetPollTimer) startAssetPolling();
      void refreshAssetViewerIfChanged(data.result || {});
      if (renderSignature() !== before) renderAll(false);
    } catch {}
  }, 5000);
}

function syncAssetPolling() {
  const jobs = state.run?.stages?.asset_gen?.result?.jobs?.length || 0;
  const repairs = state.run?.stages?.asset_gen?.result?.repair_jobs?.length || 0;
  const queued = state.run?.stages?.asset_gen?.result?.queue?.length || 0;
  if ((jobs || repairs || queued) && !state.assetPollTimer) startAssetPolling();
  if (!jobs && !repairs && !queued && state.assetPollTimer) stopAssetPolling();
}

async function confirmAssetGeneration() {
  if (!state.runId || state.assetBusy) return;
  state.assetBusy = true;
  renderAll();
  let confirmed = false;
  let archived = 0;
  try {
    const request = (force) =>
      apiJson("/api/asset_gen/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: state.runId, force }),
      });
    let data = await request(false);
    if (!data.ok && data.requires_force) {
      const ok = window.confirm(
        data.error || "当前资产图没有覆盖全部资产，仍要确认并进入下一工序吗？"
      );
      if (!ok) return;
      data = await request(true);
    }
    if (!data.ok) throw new Error(data.error || "一键确认失败");
    state.run = data.state;
    updateSummaryFromRun();
    archived = data.result?.archive?.count || 0;
    state.assetViewerCount = -1;
    confirmed = true;
    toast(`已确认并归档 ${archived} 张资产图，进入下一工序`);
  } catch (error) {
    toast(`一键确认失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
  if (confirmed && state.autoRun) {
    await runStage("previz", { episode: selectedEpisode(state.run) });
  }
}

async function syncAssetFinals(items = null) {
  if (!state.runId || state.assetBusy) return;
  if (items && !items.length) return toast("先选择要同步终稿的资产");
  state.assetBusy = true;
  renderAll();
  try {
    const data = await apiJson("/api/asset_gen/sync_finals", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        items: items || undefined,
      }),
    });
    if (!data.ok) throw new Error(data.error || "同步终稿失败");
    state.run = data.state;
    updateSummaryFromRun();
    state.assetViewerCount = -1;
    if (!$("asset-gen-modal").classList.contains("hidden")) {
      const entities = await apiJson(
        `/api/asset_gen/entities?id=${encodeURIComponent(state.runId)}`
      );
      if (entities.ok) {
        state.assetGenEntities = entities.items || [];
        renderAssetPicker();
      }
    }
    toast(
      `工作台终稿：新同步 ${data.synced || 0} 个，保留已有 ${
        data.kept || 0
      } 个${data.errors?.length ? `；${data.errors.length} 个未同步` : ""}`
    );
    if (data.storyboard_missing && state.run) {
      state.run.storyboard_missing = data.storyboard_missing;
    }
    if (data.errors?.length) toast(data.errors[0]);
  } catch (error) {
    toast(`同步终稿失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

async function assetArchive() {
  if (!state.runId || state.assetBusy) return;
  const ok = window.confirm("把 final 目录里的终稿归档到资产库？同名文件会先备份。");
  if (!ok) return;
  state.assetBusy = true;
  renderAll();
  try {
    const data = await apiJson("/api/asset_gen/archive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "归档失败");
    state.run = data.state;
    toast(`已归档 ${data.result?.archive?.count || 0} 张资产终稿`);
  } catch (error) {
    toast(`归档失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

async function importAssetFinals(files) {
  if (!state.runId || !files?.length) return;
  state.assetBusy = true;
  renderAll();
  let ok = 0;
  try {
    for (const file of files) {
      const response = await fetch(
        `/api/asset_gen/import?id=${encodeURIComponent(state.runId)}`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Filename": encodeURIComponent(file.name),
          },
          body: file,
        }
      );
      const data = await response.json();
      if (data.ok) {
        ok += 1;
        state.run = data.state;
      }
    }
    toast(`已导入 ${ok}/${files.length} 张终稿；未匹配文件在 _unmatched`);
  } catch (error) {
    toast(`导入失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

function styleImageUrl(name) {
  return `/api/style/file?id=${encodeURIComponent(
    state.runId
  )}&name=${encodeURIComponent(name)}`;
}

function styleLibraryImageUrl(name) {
  return `/api/style/library/file?name=${encodeURIComponent(name)}`;
}

function renderStyleImageHistory() {
  const items = state.styleLibraryImages || [];
  const selected = state.styleDraft?.images || [];
  $("style-image-history-count").textContent = `${items.length} 张`;
  $("style-image-history-grid").innerHTML = items.length
    ? items
        .map((item) => {
          const isSelected = selected.some(
            (image) =>
              image.library_name === item.name || image.name === item.name
          );
          return `<button class="style-image${isSelected ? " selected" : ""}" type="button" data-library-image="${escapeHtml(
            item.name
          )}" title="${escapeHtml(item.label || item.name)}">
            <img src="${styleLibraryImageUrl(item.name)}" alt="">
          </button>`;
        })
        .join("")
    : `<div class="viewer-empty" style="grid-column:1/-1">还没有历史垫图；保存或上传后会进入这里。</div>`;
}

function renderStylePromptVersions() {
  const items = state.stylePromptItems || [];
  const select = $("style-character-version");
  const current = $("style-prompt-character").value.trim();
  select.innerHTML = `<option value="">当前编辑</option>${items
    .map(
      (item) =>
        `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`
    )
    .join("")}`;
  const matched = items.find((item) => item.prompt.trim() === current);
  select.value = matched?.id || "";
}

async function loadStyleLibraries() {
  const [prompts, images] = await Promise.all([
    apiJson("/api/style/prompts"),
    apiJson("/api/style/library/images"),
  ]);
  state.stylePromptItems = prompts.ok ? prompts.items || [] : [];
  state.styleLibraryImages = images.ok ? images.items || [] : [];
  renderStylePromptVersions();
  renderStyleImageHistory();
}

function renderStyleImages() {
  const images = state.styleDraft?.images || [];
  $("style-image-grid").innerHTML = images.length
    ? images
        .map(
          (image) => `<div class="style-image">
            <img src="${styleImageUrl(image.name)}" alt="${escapeHtml(
              image.original || image.name
            )}">
            <button type="button" data-style-remove="${escapeHtml(
              image.name
            )}" title="移除">×</button>
          </div>`
        )
        .join("")
    : `<div class="viewer-empty" style="grid-column:1/-1">还没有垫图；添加后会一起应用到人物、场景、道具。</div>`;
  $("style-add-image").disabled = images.length >= 4 || state.styleBusy;
  $("style-status").textContent = `${images.length}/4 张垫图${
    state.styleBusy ? " · 处理中…" : ""
  }`;
}

function fillStylePrompts(prompts) {
  for (const entityType of ["character", "location", "item"]) {
    const item = prompts?.[entityType] || {};
    $(`style-prompt-${entityType}`).value =
      item.start_prompt || item.end_prompt || "";
  }
}

async function openStyleModal() {
  if (!state.runId) return toast("先打开项目");
  try {
    const [data, prompts, images] = await Promise.all([
      apiJson(`/api/style?id=${encodeURIComponent(state.runId)}`),
      apiJson("/api/style/prompts"),
      apiJson("/api/style/library/images"),
    ]);
    if (!data.ok) throw new Error(data.error || "读取风格设置失败");
    const style = data.style || {};
    state.stylePromptItems = prompts.ok ? prompts.items || [] : [];
    state.styleLibraryImages = images.ok ? images.items || [] : [];
    state.styleDraft = {
      images: style.images || [],
      prompts: style.prompts || {},
    };
    fillStylePrompts(style.prompts || {});
    const note = $("style-inherit-note");
    if (data.inherited && style.inherited_from) {
      note.textContent = `已自动继承《${style.inherited_from}》的垫图和前置提示词；保存后以本剧为准。`;
      note.classList.remove("hidden");
    } else {
      note.classList.add("hidden");
    }
    renderStyleImages();
    renderStylePromptVersions();
    renderStyleImageHistory();
    $("style-modal").classList.remove("hidden");
  } catch (error) {
    toast(`读取风格设置失败：${error.message}`);
  }
}

async function uploadStyleFiles(files) {
  if (!state.runId || state.styleBusy || !files?.length) return;
  const room = Math.max(0, 4 - (state.styleDraft?.images?.length || 0));
  const chosen = [...files].slice(0, room);
  if (!chosen.length) return toast("最多 4 张垫图");
  state.styleBusy = true;
  renderStyleImages();
  try {
    for (const file of chosen) {
      const response = await fetch(
        `/api/style/upload?id=${encodeURIComponent(state.runId)}`,
        {
          method: "POST",
          headers: {
            "Content-Type": file.type || "application/octet-stream",
            "X-Filename": encodeURIComponent(file.name),
          },
          body: file,
        }
      );
      const data = await response.json();
      if (!data.ok) throw new Error(data.error || "上传垫图失败");
      state.styleDraft.images.push(data.image);
    }
    toast(`已添加 ${chosen.length} 张垫图`);
  } catch (error) {
    toast(`添加垫图失败：${error.message}`);
  } finally {
    state.styleBusy = false;
    renderStyleImages();
    try {
      const images = await apiJson("/api/style/library/images");
      if (images.ok) {
        state.styleLibraryImages = images.items || [];
        renderStyleImageHistory();
      }
    } catch {}
  }
}

async function saveStylePreset() {
  if (!state.runId || state.styleBusy) return;
  const prompts = {};
  for (const entityType of ["character", "location", "item"]) {
    prompts[entityType] = {
      start_prompt: $(`style-prompt-${entityType}`).value.trim(),
      end_prompt: state.styleDraft?.prompts?.[entityType]?.end_prompt || "",
    };
  }
  state.styleBusy = true;
  renderStyleImages();
  try {
    const data = await apiJson("/api/style/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        prompts,
        images: (state.styleDraft?.images || []).map((item) => item.name),
      }),
    });
    if (!data.ok) throw new Error(data.error || "保存风格失败");
    state.run = data.state;
    if (data.style) {
      state.styleDraft = {
        images: data.style.images || [],
        prompts: data.style.prompts || prompts,
      };
    }
    state.assetViewerCount = -1;
    closeModal("style-modal");
    renderAll(true);
    toast(
      `风格锚点已应用：${data.style?.images?.length || 0} 张垫图${
        data.errors?.length ? `；${data.errors.length} 项未写入` : ""
      }`
    );
  } catch (error) {
    toast(`保存风格失败：${error.message}`);
  } finally {
    state.styleBusy = false;
    renderStyleImages();
  }
}

function promptDisplayName(item) {
  return String(item.name || item.path || "").replace(/\.(txt|md)$/i, "");
}

function promptVersion(item) {
  const match = String(item.name || "").match(
    /[Vv](\d+(?:\.\d+){0,2}(?:-[A-Za-z0-9.]+)?)/
  );
  return match ? `v${match[1]}` : "";
}

function promptItemsHtml(items, scope) {
  return items
    .map((item) => {
      const kind = String(item.suffix || "").replace(".", "").toUpperCase();
      const version = promptVersion(item);
      return `<button class="prompt-item" type="button" data-prompt-scope="${escapeHtml(
        scope
      )}" data-prompt-path="${escapeHtml(item.path)}">
        <span class="prompt-kind">${escapeHtml(kind || "FILE")}</span>
        <span class="prompt-item-main">
          <span class="prompt-item-name">${escapeHtml(promptDisplayName(item))}</span>
          <span class="prompt-item-path">${escapeHtml(item.path)}</span>
        </span>
        ${version ? `<span class="prompt-version">${escapeHtml(version)}</span>` : ""}
      </button>`;
    })
    .join("");
}

function renderPromptLibrary() {
  const current = state.promptLibrary.current || [];
  const archive = state.promptLibrary.archive || [];
  const ledger = current.find((item) => item.path === "提示词台账.md");
  const main = current.filter((item) => item.suffix === ".txt");
  if (ledger) main.unshift(ledger);
  const docs = current.filter(
    (item) => item.suffix === ".md" && item.path !== "提示词台账.md"
  );
  $("prompt-current-count").textContent = `${main.length} 个`;
  $("prompt-docs-count").textContent = `${docs.length} 个`;
  $("prompt-archive-count").textContent = `${archive.length} 个`;
  $("prompt-current-list").innerHTML = promptItemsHtml(main, "prompts_current");
  $("prompt-docs-list").innerHTML = promptItemsHtml(docs, "prompts_current");
  $("prompt-archive-list").innerHTML = promptItemsHtml(
    archive,
    "prompts_archive"
  );
}

async function loadPromptPreview(scope, path) {
  if (!state.runId) return;
  $("prompt-library-status").textContent = "读取中…";
  try {
    const data = await apiJson(
      `/api/pipeline/file?id=${encodeURIComponent(
        state.runId
      )}&scope=${encodeURIComponent(scope)}&path=${encodeURIComponent(path)}`
    );
    if (!data.ok) throw new Error(data.error || "提示词读取失败");
    state.promptLibrary.selected = { scope, path };
    for (const button of $("prompt-library-modal").querySelectorAll(
      "[data-prompt-path]"
    )) {
      button.classList.toggle(
        "active",
        button.dataset.promptPath === path &&
          button.dataset.promptScope === scope
      );
    }
    $("prompt-library-preview").innerHTML = `<div class="prompt-preview-head">
      <span class="prompt-preview-title">${escapeHtml(data.name)}</span>
      <span class="prompt-preview-path">${escapeHtml(path)}</span>
      <span class="viewer-size">${formatSize(data.size)}</span>
    </div>
    ${
      data.kind === "text"
        ? `<pre class="prompt-preview-text">${escapeHtml(data.content || "")}</pre>`
        : `<div class="viewer-empty">该文件不是文本提示词。</div>`
    }`;
    $("prompt-open-system").disabled = false;
    $("prompt-open-viewer").disabled = false;
    $("prompt-library-status").textContent = data.truncated
      ? "内容较长，已截断预览"
      : "";
  } catch (error) {
    $("prompt-library-status").textContent = `读取失败：${error.message}`;
  }
}

async function openPromptLibrary() {
  if (!state.runId) return toast("先打开项目");
  try {
    const [current, archive] = await Promise.all([
      apiJson(
        `/api/pipeline/files?id=${encodeURIComponent(
          state.runId
        )}&scope=prompts_current`
      ),
      apiJson(
        `/api/pipeline/files?id=${encodeURIComponent(
          state.runId
        )}&scope=prompts_archive`
      ),
    ]);
    if (!current.ok || !archive.ok) {
      throw new Error(current.error || archive.error || "提示词库读取失败");
    }
    state.promptLibrary.current = current.items || [];
    state.promptLibrary.archive = archive.items || [];
    state.promptLibrary.selected = null;
    renderPromptLibrary();
    $("prompt-library-modal").classList.remove("hidden");
    const preferred =
      state.promptLibrary.current.find((item) => item.path === "提示词台账.md") ||
      state.promptLibrary.current.find((item) => item.suffix === ".txt") ||
      state.promptLibrary.current[0];
    if (preferred) {
      await loadPromptPreview("prompts_current", preferred.path);
    }
  } catch (error) {
    toast(`提示词库读取失败：${error.message}`);
  }
}

function stageSummary(stage) {
  const result = stageResult(stage.id);
  if (stage.id === "split") {
    const files = result.files || [];
    return `已生成 ${files.length} 个分集文件`;
  }
  if (stage.id === "assets") {
    const counts = result.counts;
    if (counts) {
      return `人物 ${counts["人物"] || 0} / 场景 ${counts["场景"] || 0} / 道具 ${
        counts["道具"] || 0
      }（共 ${counts.total || 0} 项）`;
    }
  }
  if (stage.id === "previz") {
    return `第 ${String(result.episode || selectedEpisode(state.run)).padStart(2, "0")} 集 · ${
      result.scenes || 0
    } 场 / ${result.segs || 0} 段 / ${result.shots || 0} 镜 / ${result.images || 0} 张 16:9 图`;
  }
  if (stage.id === "storyboard" && result.batch) {
    return `批量 ${result.count || 0} 集 · ${result.chars || 0} 字${
      result.failed ? ` · 失败 ${result.failed} 集` : ""
    }`;
  }
  if (stage.id === "assets" || stage.id === "storyboard") {
    const episode = result.episode ? `第 ${String(result.episode).padStart(2, "0")} 集 · ` : "";
    return `${episode}${result.chars || 0} 字${result.model ? ` · ${result.model}` : ""}`;
  }
  if (stage.id === "split_check" || stage.id === "storyboard_check") {
    return "质检已通过";
  }
  return "已完成";
}

function stageStats(stage) {
  if (stage.id === "previz") {
    const result = stageResult("previz");
    if (!result || result.scenes === undefined) return null;
    return [
      { label: "场", value: result.scenes || 0 },
      { label: "段", value: result.segs || 0 },
      { label: "镜", value: result.shots || 0 },
      { label: "16:9 图", value: result.images || 0 },
    ];
  }
  if (stage.id !== "assets") return null;
  const counts = stageResult("assets").counts;
  if (!counts) return null;
  return [
    { label: "人物", value: counts["人物"] || 0 },
    { label: "场景", value: counts["场景"] || 0 },
    { label: "道具", value: counts["道具"] || 0 },
  ];
}

function stagePreview(stage) {
  if (stage.id !== "previz" || !state.runId) return "";
  const result = stageResult("previz");
  const files = result.preview_files || [];
  if (!files.length) return "";
  return `<div class="preview-strip">${files
    .map(
      (file) =>
        `<img loading="lazy" src="/api/pipeline/preview?id=${encodeURIComponent(
          state.runId
        )}&file=${encodeURIComponent(file)}&thumb=1" data-viewer-scope="previz" data-viewer-path="${escapeHtml(
          file
        )}" alt="">`
    )
    .join("")}</div>`;
}

function pipelineDesc(stage, status) {
  const episode = selectedEpisode(state.run);
  const record = state.run?.stages?.[stage.id] || {};
  if (status === "error") {
    if (stage.id === "storyboard_check") {
      const output = String(record.result?.stdout || "");
      const issues = output
        .split("\n")
        .filter((line) => {
          const text = line.trim();
          return text.startsWith("✗") && !text.endsWith(":");
        })
        .slice(0, 6);
      if (issues.length) {
        return `分镜质检未通过：\n${issues.join(
          "\n"
        )}\n\n可展开“执行输出”查看逐段详情。`;
      }
    }
    return `${stage.desc} 上次执行未完成：${record.error || "查看执行输出"}`;
  }
  if (status === "running") return `${stage.desc} 正在执行，稍后刷新。`;
  if (
    stage.id === "previz" &&
    (state.run?.previz_batch?.asset_dirty_episodes || []).length
  ) {
    return `资产终稿已更新，${
      state.run.previz_batch.asset_dirty_episodes.length
    } 集白膜预演需要重跑；旧预演文件保留。`;
  }
  if (stage.id === "previz" && status !== "done") {
    const prerequisite = previzPrerequisite();
    if (!prerequisite.ok) {
      return `${prerequisite.message}。完成并确认后，才进入白膜预演。`;
    }
  }
  if (stage.id === "split" && status === "needs_confirmation") {
    const files = stageResult("split").files || [];
    const names = files.slice(0, 5).map((file) => file.name).join("、");
    return `已生成 ${files.length} 个文件：${names}${files.length > 5 ? " …" : ""}`;
  }
  if (stage.id === "assets" && status === "needs_confirmation") {
    const result = stageResult("assets");
    const counts = result.counts;
    if (counts) {
      const repaired = counts.repaired
        ? " 模型末尾不完整，已自动补齐 JSON，请重点检查最后一个道具。"
        : "";
      return `资产清单已生成，共 ${counts.total || 0} 项${repaired} 可先编辑，再确认入库。`;
    }
    return `资产清单已生成，共 ${result.chars || 0} 字${result.model ? ` · ${result.model}` : ""}。可先编辑，再确认入库。`;
  }
  if (stage.id === "previz" && status === "needs_confirmation") {
    const result = stageResult("previz");
    return `第 ${String(result.episode || episode).padStart(2, "0")} 集白膜预演已生成：${
      result.scenes || 0
    } 场 / ${result.segs || 0} 段 / ${result.shots || 0} 镜 / ${
      result.images || 0
    } 张严格 16:9 图。可先看预览，再确认入库。`;
  }
  if (stage.id === "storyboard" && status === "needs_confirmation") {
    const result = stageResult("storyboard");
    if (result.batch) {
      return `批量出分镜完成：成功 ${result.count || 0} 集，失败 ${
        result.failed || 0
      } 集，共 ${result.chars || 0} 字。可先查看或编辑，再确认入库。`;
    }
    return `第 ${String(result.episode || episode).padStart(2, "0")} 集分镜已生成，共 ${
      result.chars || 0
    } 字${result.model ? ` · ${result.model}` : ""}。可先编辑，再确认入库。`;
  }
  if (status === "done") return `${stage.desc} 已完成：${stageSummary(stage)}。`;
  return stage.desc;
}

function pipelineButtons(stage, status, detail) {
  const extra = detail ? `<button class="btn" data-action="clear-focus">返回下一步</button>` : "";
  if (status === "running") return extra;
  switch (stage.id) {
    case "previz": {
      const dirtyEpisodes = (
        state.run?.previz_batch?.asset_dirty_episodes || []
      ).map(Number);
      if (dirtyEpisodes.length) {
        return `<button class="btn primary" data-action="rerun-stale-previz">重跑受影响预演 ${
          dirtyEpisodes.length
        } 集</button>
          <button class="btn" data-action="view-previz">查看旧预演</button>${extra}`;
      }
      const prerequisite = previzPrerequisite();
      const blocked = !prerequisite.ok;
      const blockedTitle = blocked
        ? ` title="${escapeHtml(prerequisite.message)}"`
        : "";
      const disabled = blocked ? " disabled" : "";
      if (status === "needs_confirmation") {
        return `<button class="btn" data-action="view-previz">在工具中查看</button>
          <button class="btn primary" data-action="confirm-previz"${disabled}${blockedTitle}>确认写入预演目录</button>
          <button class="btn" data-action="run-previz"${disabled}${blockedTitle}>重新生成</button>
          <button class="btn" data-action="start-previz-batch"${disabled}${blockedTitle}>批量生成全部集</button>${extra}`;
      }
      if (status === "done") {
        return `${episodePicker(selectedEpisode(state.run))}
          <button class="btn primary" data-action="run-previz"${disabled}${blockedTitle}>生成所选集</button>
          <button class="btn" data-action="view-previz">在工具中查看</button>
          <button class="btn" data-action="start-previz-batch"${disabled}${blockedTitle}>批量生成全部集</button>
          <button class="btn" data-action="open-previz">打开预演目录</button>${extra}`;
      }
      if (blocked) {
        return `${episodePicker(
          selectedEpisode(state.run)
        )}<button class="btn primary" disabled title="${escapeHtml(
          prerequisite.message
        )}">${escapeHtml(prerequisite.message)}</button>${extra}`;
      }
      return `${episodePicker(selectedEpisode(state.run))}
        <button class="btn primary" data-action="run-previz">${
          status === "error" ? "重试白膜预演" : "生成白膜预演"
        }</button>
        <button class="btn" data-action="start-previz-batch">批量生成全部集</button>${extra}`;
    }
    case "split":
      if (status === "needs_confirmation") {
        return `<button class="btn primary" data-action="apply-split">确认写入分集</button>
          <button class="btn" data-action="retry-split">重新试拆</button>
          <button class="btn" data-action="view-files" data-scope="split">在工具中查看</button>${extra}`;
      }
      if (status === "done") {
        return `<button class="btn" data-action="view-files" data-scope="split">在工具中查看</button>
          <button class="btn" data-action="open-split">打开分集目录</button>${extra}`;
      }
      return `<button class="btn primary" data-action="run-split">${
        status === "error" ? "重试拆集" : "开始拆集"
      }</button>${extra}`;
    case "split_check":
      if (status === "done") return extra;
      return `<button class="btn primary" data-action="run-split-check">${
        status === "error" ? "重试拆集质检" : "运行拆集质检"
      }</button>${extra}`;
    case "assets":
      if (status === "needs_confirmation") {
        return `<button class="btn" data-action="edit-assets">编辑资产清单</button>
          <button class="btn primary" data-action="confirm-assets">确认入库</button>
          <button class="btn" data-action="run-assets">重新生成</button>
          <button class="btn" data-action="view-files" data-scope="assets" data-file="资产清单.json">查看资产清单</button>${extra}`;
      }
      if (status === "done") {
        return `<button class="btn" data-action="view-files" data-scope="assets" data-file="资产清单.json">查看资产清单</button>
          <button class="btn" data-action="open-assets">打开资产目录</button>${extra}`;
      }
      return `<button class="btn primary" data-action="run-assets">${
        status === "error" ? "重试提资产" : "生成资产清单"
      }</button>${extra}`;
    case "storyboard":
      if ((state.run?.storyboard_batch?.asset_dirty_episodes || []).length) {
        return `${storyboardBatchConcurrencyPicker()}
          <button class="btn primary" data-action="rerun-stale-storyboards">重跑受影响分镜 ${
            state.run.storyboard_batch.asset_dirty_episodes.length
          } 集</button>
          <button class="btn" data-action="view-files" data-scope="storyboard_batch">查看旧分镜</button>
          <button class="btn" data-action="open-storyboard-batch">打开 staging 目录</button>${extra}`;
      }
      if (
        status === "error" &&
        storyboardBatchInterrupted(state.run?.storyboard_batch)
      ) {
        const remaining = storyboardBatchRemaining(
          state.run?.storyboard_batch
        );
        return `${storyboardBatchConcurrencyPicker()}
          <button class="btn primary" data-action="resume-storyboard-batch">继续剩余 ${remaining} 集</button>
          <button class="btn" data-action="view-files" data-scope="storyboard_batch">查看已生成</button>
          <button class="btn" data-action="open-storyboard-batch">打开 staging 目录</button>${extra}`;
      }
      if (status === "needs_confirmation") {
        const batch = state.run?.storyboard_batch;
        if (batch && batch.status === "needs_confirmation") {
          return `${storyboardBatchEpisodePicker()}
            <button class="btn" data-action="edit-storyboard-batch">编辑选中集</button>
            <button class="btn primary" data-action="confirm-storyboard-batch">确认全部入库</button>
            <button class="btn" data-action="open-storyboard-rerun">重抽分镜</button>
            ${storyboardBatchConcurrencyPicker()}
            ${
              batch.failed
                ? `<button class="btn" data-action="retry-storyboard-batch">重试失败集</button>`
                : ""
            }
            <button class="btn" data-action="view-files" data-scope="storyboard_batch">查看批量分镜</button>
            <button class="btn" data-action="open-storyboard-batch">打开 staging 目录</button>${extra}`;
        }
        return `<button class="btn" data-action="edit-storyboard">编辑分镜</button>
          <button class="btn primary" data-action="confirm-storyboard">确认入库</button>
          <button class="btn" data-action="run-storyboard">重新生成</button>
          ${storyboardBatchConcurrencyPicker()}
          <button class="btn" data-action="start-storyboard-batch">${storyboardBatchLabel()}</button>
          <button class="btn" data-action="view-files" data-scope="storyboard">查看分镜</button>${extra}`;
      }
      if (status === "done") {
        const result = stageResult("storyboard");
        const retry =
          result.failed
            ? `<button class="btn" data-action="retry-storyboard-batch">重试失败集</button>`
            : "";
        return `<button class="btn" data-action="view-files" data-scope="storyboard">查看分镜</button>
          <button class="btn" data-action="open-storyboard">打开分镜目录</button>
          ${retry}
          <button class="btn" data-action="open-storyboard-rerun">重抽分镜</button>
          ${storyboardBatchConcurrencyPicker()}
          <button class="btn" data-action="start-storyboard-batch">批量重新出分镜</button>${extra}`;
      }
      return `${episodePicker(selectedEpisode(state.run))}
        <button class="btn primary" data-action="run-storyboard">${
          status === "error" ? "重试出分镜" : "生成分镜"
        }</button>
        ${storyboardBatchConcurrencyPicker()}
        <button class="btn" data-action="start-storyboard-batch">${storyboardBatchLabel()}</button>${extra}`;
    case "storyboard_check":
      if (status === "done") return extra;
      return `<button class="btn primary" data-action="run-storyboard-check">${
        status === "error" ? "重试分镜质检" : "运行分镜质检"
      }</button>
        ${
          status === "error"
            ? `<button class="btn" data-action="repair-storyboard">针对性修复第 ${selectedEpisode(
                state.run
              )} 集</button>`
            : ""
        }${extra}`;
    default:
      return extra;
  }
}

function pipelineCard(stage, status, detail) {
  return card({
    status,
    title: stage.label,
    desc: pipelineDesc(stage, status),
    buttons: pipelineButtons(stage, status, detail),
    stats: stageStats(stage),
    preview: stagePreview(stage),
  });
}

function hanshuangStoryboardCard(stage, status, detail) {
  const pre = state.hanshuang;
  const plan = state.run?.hanshuang_plan;
  const busy = state.hanshuangBusy;
  const running = Boolean(pre?.running);
  const planReady = Boolean(plan?.token);
  const stuck = Number(pre?.imported_stuck) || 0;
  const root = pre?.root;
  const rootLabel = !pre
    ? "未读取"
    : root?.ambiguous
      ? "多个同名根项目"
      : root?.name
        ? `已有：${root.name}`
        : "未建立（写入时新建）";
  const desc = [
    pre
      ? running
        ? `寒霜运行中（${pre.processes?.length || 0} 个进程），写库前必须完全退出寒霜AI。`
        : "寒霜已完全退出，可以预检、备份和写库。"
      : "先做寒霜预检，读取进程、库和根项目状态。",
    pre
      ? `库：${((pre.db?.bytes || 0) / 1024 / 1024).toFixed(1)} MB；分镜：${
          pre.storyboards?.count || 0
        } 集；根项目：${rootLabel}；子项目：${
          pre.children?.length || 0
        } 个；资产：国内 ${pre.asset_regions?.cn || 0} / CZ ${
          pre.asset_regions?.databao || 0
        } / 万相 ${pre.asset_regions?.wan3 || 0}。`
      : "",
    plan
      ? `试运行计划：${plan.groups?.length || 0} 个子项目。点「确认写入寒霜」前请确认寒霜已完全退出。`
      : "",
    stuck
      ? `导入状态异常：${stuck} 条已导入分镜显示“生成中”，正常应为“—”。`
      : "",
  ]
    .filter(Boolean)
    .join("\n");
  const blockers = pre?.blockers || [];
  const blockerHtml = blockers.length
    ? `<div class="asset-error">${blockers
        .map((item) => escapeHtml(item))
        .join("<br>")}</div>`
    : "";
  const planDetails = plan?.summary
    ? `<details class="event-detail"><summary>落库试运行计划</summary><pre>${escapeHtml(
        plan.summary
      )}</pre></details>`
    : "";
  const buttons = [
    `<button class="btn" data-action="hanshuang-preflight"${
      busy ? " disabled" : ""
    }>${busy ? "处理中…" : "寒霜预检"}</button>`,
    stuck
      ? `<button class="btn" data-action="hanshuang-fix-status"${
          busy ? " disabled" : ""
        }>修复导入状态（${stuck}）</button>`
      : "",
    `<select class="episode-select" data-hanshuang-grouping>
      <option value="episode"${
        !plan || plan.grouping === "episode" ? " selected" : ""
      }>按集入库</option>
      <option value="block30"${
        plan?.grouping === "block30" ? " selected" : ""
      }>每30集合并</option>
      <option value="custom"${
        plan?.grouping === "custom" ? " selected" : ""
      }>自定义组合</option>
    </select>`,
    `<input class="episode-select" data-hanshuang-custom-groups
      placeholder="自定义：1-10,11-25,26-80"
      value="${escapeHtml((plan?.custom_groups || []).join(","))}"
      ${plan?.grouping === "custom" ? "" : "disabled"}>`,
    `<button class="btn" data-action="hanshuang-dry-run"${
      busy ? " disabled" : ""
    }>试运行导入计划</button>`,
    `<button class="btn primary" data-action="hanshuang-apply"${
      busy || !planReady ? " disabled" : ""
    }>确认写入寒霜</button>`,
    `<button class="btn" data-action="hanshuang-backup"${
      busy ? " disabled" : ""
    }>备份寒霜库</button>`,
    `<button class="btn" data-action="manual-note" data-stage="${stage.id}">备注并标记完成</button>`,
    detail
      ? `<button class="btn" data-action="clear-focus">返回下一步</button>`
      : "",
  ]
    .filter(Boolean)
    .join("");
  return card({
    status:
      status === "done"
        ? "done"
        : running
          ? "needs_confirmation"
          : planReady
            ? "needs_confirmation"
            : "pending",
    statusLabel:
      status === "done"
        ? "已完成"
        : running
          ? "寒霜运行中"
          : planReady
            ? "待写入"
            : "待预检",
    title: "导分镜 · 寒霜落库",
    desc,
    buttons,
    preview: blockerHtml + planDetails,
  });
}

const HANSHUANG_ASSET_KINDS = ["全部", "人物", "场景", "道具", "预演", "未分类"];

function hanshuangAssetPlans() {
  return state.run?.hanshuang_asset_plans || {};
}

function hanshuangAssetPlanFor(region) {
  const plans = hanshuangAssetPlans();
  if (plans[region]) return plans[region];
  const legacy = state.run?.hanshuang_asset_plan;
  return legacy?.region === region ? legacy : null;
}

function hanshuangAssetProgressFor(region) {
  const imports = state.run?.hanshuang_asset_imports || {};
  if (imports[region]) return imports[region];
  const legacy = state.run?.hanshuang_asset_import;
  return legacy?.region === region ? legacy : null;
}

function currentHanshuangAssetRegion() {
  return (
    state.hanshuangAssetViewRegion ||
    state.run?.hanshuang_asset_plan?.region ||
    "cn"
  );
}

function ensureHanshuangAssetSelection(plan) {
  if (!plan?.token) {
    state.hanshuangAssetPlanToken = null;
    state.hanshuangAssetSelected = new Set();
    return;
  }
  if (state.hanshuangAssetPlanToken === plan.token) return;
  const available = (plan.items || [])
    .filter((item) => !item.existing)
    .map((item) => item.name);
  let selection = state.hanshuangAssetSelections[plan.token];
  if (!selection) {
    const defaults = (plan.default_selected || available).filter((name) =>
      available.includes(name)
    );
    selection = new Set(defaults);
    state.hanshuangAssetSelections[plan.token] = selection;
  }
  state.hanshuangAssetPlanToken = plan.token;
  state.hanshuangAssetSelected = selection;
}

function hanshuangAssetVisibleItems(plan) {
  const query = state.hanshuangAssetFilter.trim().toLowerCase();
  const type = state.hanshuangAssetType;
  return (plan?.items || []).filter(
    (item) =>
      !item.existing &&
      (type === "全部" || item.type === type) &&
      (!query || item.name.toLowerCase().includes(query))
  );
}

function hanshuangAssetListHtml(plan) {
  const items = hanshuangAssetVisibleItems(plan);
  if (!items.length) {
    return `<div class="hs-asset-empty">没有匹配的可导入资产</div>`;
  }
  const groups = new Map();
  for (const item of items) {
    if (!groups.has(item.type)) groups.set(item.type, []);
    groups.get(item.type).push(item);
  }
  const ordered = [...groups.entries()].sort(
    (left, right) =>
      HANSHUANG_ASSET_KINDS.indexOf(left[0]) -
      HANSHUANG_ASSET_KINDS.indexOf(right[0])
  );
  return ordered
    .map(([type, rows]) => {
      const selected = rows.filter((item) =>
        state.hanshuangAssetSelected.has(item.name)
      ).length;
      return `<div class="hs-asset-group">
        <div class="hs-asset-group-head"><span>${escapeHtml(
          type
        )}</span><span>${selected}/${rows.length}</span></div>
        ${rows
          .map((item) => {
            const checked = state.hanshuangAssetSelected.has(item.name);
            return `<label class="asset-picker-row${
              checked ? " selected" : ""
            }">
              <input type="checkbox" data-hanshuang-asset-name="${escapeHtml(
                item.name
              )}"${checked ? " checked" : ""}>
              <span class="asset-type-badge">${escapeHtml(item.type)}</span>
              <span class="asset-picker-name">${escapeHtml(item.name)}</span>
              ${
                item.source === "previz"
                  ? `<span class="asset-status-badge progress">预演段图</span>`
                  : !item.listed
                    ? `<span class="asset-status-badge candidate">清单外</span>`
                    : ""
              }
              ${
                item.duplicate_files > 1
                  ? `<span class="asset-status-badge progress">同名图 ${item.duplicate_files}</span>`
                  : ""
              }
            </label>`;
          })
          .join("")}
      </div>`;
    })
    .join("");
}

function hanshuangAssetProgressHtml(progress) {
  if (!progress?.total) return "";
  const total = Number(progress.total) || 0;
  const done = Number(progress.done) || 0;
  const percent = total ? Math.round((done / total) * 100) : 0;
  const recent = (progress.recent || [])
    .slice(-3)
    .map((item) => {
      const failed = item.status !== "Active";
      return `<div class="hs-asset-progress-row${failed ? " bad" : ""}">
        <span>${escapeHtml(item.name)}</span>
        <span>${escapeHtml(item.status || "Failed")}</span>
      </div>`;
    })
    .join("");
  const statusText =
    progress.status === "running"
      ? "上传中"
      : progress.status === "done"
        ? "已全部完成"
        : progress.status === "partial"
          ? "部分完成"
          : "上传失败";
  return `<div class="hs-asset-progress">
    <div class="hs-asset-progress-head">
      <span>${statusText}</span>
      <b>${done} / ${total}</b>
    </div>
    <div class="hs-asset-progress-bar"><i style="width:${percent}%"></i></div>
    <div class="hs-asset-progress-meta">Active ${progress.active || 0} · 失败 ${
      progress.failed || 0
    }${progress.finished_at ? ` · ${escapeHtml(progress.finished_at)}` : ""}</div>
    ${recent ? `<div class="hs-asset-progress-list">${recent}</div>` : ""}
  </div>`;
}

function hanshuangAssetOverviewHtml() {
  const regions = [
    { id: "cn", label: "国内" },
    { id: "databao", label: "CZ" },
    { id: "wan3", label: "万相" },
  ];
  const current = currentHanshuangAssetRegion();
  const runningCount = regions.filter((item) => {
    const progress = hanshuangAssetProgressFor(item.id);
    return (
      state.hanshuangAssetActiveRegions.has(item.id) ||
      progress?.status === "running"
    );
  }).length;
  return `<div class="hs-asset-overview">
    <div class="hs-asset-overview-head">
      <span>三库同步总览</span>
      <span>${runningCount ? `${runningCount} 个库同步中` : "三个库独立进度"}</span>
    </div>
    ${regions
      .map((item) => {
        const plan = hanshuangAssetPlanFor(item.id);
        const progress = hanshuangAssetProgressFor(item.id);
        const running =
          state.hanshuangAssetActiveRegions.has(item.id) ||
          progress?.status === "running";
        const total = Number(progress?.total) || 0;
        const done = Number(progress?.done) || 0;
        const percent = total ? Math.round((done / total) * 100) : 0;
        const status = running
          ? "上传中"
          : progress?.status === "done"
            ? "已完成"
            : progress?.status === "partial"
              ? "部分完成"
              : progress?.status === "failed"
                ? "失败"
                : plan?.new > 0
                  ? "待同步"
                  : "未开始";
        const detail = total
          ? `${done}/${total} · Active ${progress.active || 0}`
          : plan?.new > 0
            ? `待 ${plan.new} 个`
            : "—";
        return `<div class="hs-asset-overview-row${
          item.id === current ? " current" : ""
        }${running ? " running" : ""}">
          <div class="hs-asset-overview-label">
            <span>${item.label}</span>
            <span>${status}</span>
          </div>
          <div class="hs-asset-overview-track"><i style="width:${percent}%"></i></div>
          <div class="hs-asset-overview-meta">${detail}</div>
        </div>`;
      })
      .join("")}
  </div>`;
}

function hanshuangAssetPickerHtml(plan) {
  if (!plan?.items?.length) return "";
  const available = plan.items.filter((item) => !item.existing);
  const selected = available.filter((item) =>
    state.hanshuangAssetSelected.has(item.name)
  ).length;
  const unlisted = available.filter(
    (item) => item.source === "asset" && !item.listed
  ).length;
  const preview = available.filter((item) => item.source === "previz").length;
  return `<div class="hs-asset-picker">
      <div class="hs-asset-toolbar">
        <input class="asset-search hs-asset-search" data-hanshuang-asset-search
          placeholder="搜索资产名…" value="${escapeHtml(
            state.hanshuangAssetFilter
          )}">
        <select class="asset-status-filter" data-hanshuang-asset-type>
          ${HANSHUANG_ASSET_KINDS.map(
            (kind) =>
              `<option value="${kind}"${
                state.hanshuangAssetType === kind ? " selected" : ""
              }>${kind}</option>`
          ).join("")}
        </select>
      </div>
      <div class="hs-asset-actions">
        <button class="btn hs-mini" data-action="hanshuang-asset-select-visible">全选当前筛选</button>
        <button class="btn hs-mini" data-action="hanshuang-asset-select-unlisted">只选清单外（${unlisted}）</button>
        <button class="btn hs-mini" data-action="hanshuang-asset-select-preview">只选预演（${preview}）</button>
        <button class="btn hs-mini" data-action="hanshuang-asset-clear">清空选择</button>
      </div>
      <div class="hs-asset-summary">
        <span>已选 <b data-hanshuang-selected-count>${selected}</b> / ${available.length} 个</span>
        <span>预演 ${preview} 个 · 清单外 ${unlisted} 个 · 库内已有 ${plan.skipped || 0} 个</span>
      </div>
      <div class="hs-asset-list" data-hanshuang-asset-list>${hanshuangAssetListHtml(
        plan
      )}</div>
      ${
        plan.summary
          ? `<details class="event-detail"><summary>导入预检明细</summary><pre>${escapeHtml(
              plan.summary
            )}</pre></details>`
          : ""
      }
    </div>`;
}

function renderHanshuangAssetList() {
  const region = currentHanshuangAssetRegion();
  const plan = hanshuangAssetPlanFor(region);
  const list = document.querySelector("[data-hanshuang-asset-list]");
  if (!plan || !list) return;
  list.innerHTML = hanshuangAssetListHtml(plan);
  const count = document.querySelector("[data-hanshuang-selected-count]");
  if (count) count.textContent = String(state.hanshuangAssetSelected.size);
  const apply = document.querySelector('[data-action="hanshuang-asset-apply"]');
  if (apply) {
    apply.textContent = `上传 ${state.hanshuangAssetSelected.size} 个资产`;
    apply.disabled =
      state.hanshuangBusy ||
      state.hanshuangAssetPlanBusy.has(region) ||
      state.hanshuangAssetActiveRegions.has(region) ||
      !state.hanshuangAssetSelected.size;
  }
}

function hanshuangAssetsCard(stage, status, detail) {
  const pre = state.hanshuang;
  const initialRegion =
    state.hanshuangAssetViewRegion ||
    state.run?.hanshuang_asset_plan?.region ||
    "cn";
  if (!state.hanshuangAssetViewRegion) {
    state.hanshuangAssetViewRegion = initialRegion;
  }
  const region = currentHanshuangAssetRegion();
  const plan = hanshuangAssetPlanFor(region);
  const progress = hanshuangAssetProgressFor(region);
  ensureHanshuangAssetSelection(plan);
  const busy = state.hanshuangBusy;
  const planBusy = state.hanshuangAssetPlanBusy.has(region);
  const regionBusy =
    state.hanshuangAssetActiveRegions.has(region) ||
    progress?.status === "running";
  const labels = { cn: "国内", databao: "CZ", wan3: "万相" };
  const otherRunning = [
    ...new Set([
      ...[...state.hanshuangAssetActiveRegions].filter((item) => item !== region),
      ...Object.entries(state.run?.hanshuang_asset_imports || {})
        .filter(
          ([itemRegion, item]) =>
            itemRegion !== region && item?.status === "running"
        )
        .map(([itemRegion]) => itemRegion),
    ]),
  ];
  const regionLabel = labels[region] || region;
  const existing = pre?.asset_regions?.[region] || 0;
  const root = pre?.root;
  const selectedCount = plan
    ? (plan.items || []).filter(
        (item) => !item.existing && state.hanshuangAssetSelected.has(item.name)
      ).length
    : 0;
  const desc = [
    pre
      ? `目标项目：根项目 ${root?.id || "-"} ${root?.name || ""}；资产库：${regionLabel}（库内 ${existing} 个）。`
      : "先做寒霜预检，读取根项目和三个资产库。",
    plan
      ? `资产图 ${plan.asset_images} 张 · 预演段图 ${plan.previz_images} 张 · 已有 ${plan.skipped} · 可选新增 ${plan.new}。`
      : "",
    otherRunning.length
      ? `其他资产库同步中：${otherRunning
          .map((item) => labels[item] || item)
          .join("、")}`
      : "",
    "预演段图来自 `_预演/_寒霜上传_分镜图`，与人物/场景/道具一起作为资产同步。",
    "清单外图片会按所在文件夹识别类型，默认勾选但可取消。",
    "正式上传前会自动备份寒霜库；寒霜必须完全退出。",
  ]
    .filter(Boolean)
    .join("\n");
  const overview = hanshuangAssetOverviewHtml();
  const picker = hanshuangAssetPickerHtml(plan);
  const buttons = [
    `<button class="btn" data-action="hanshuang-preflight"${
      busy ? " disabled" : ""
    }>${busy ? "处理中…" : "寒霜预检"}</button>`,
    `<select class="episode-select" data-hanshuang-asset-library>
      <option value="cn"${region === "cn" ? " selected" : ""}>资产库：国内</option>
      <option value="databao"${
        region === "databao" ? " selected" : ""
      }>资产库：CZ</option>
      <option value="wan3"${
        region === "wan3" ? " selected" : ""
      }>资产库：万相</option>
    </select>`,
    `<button class="btn" data-action="hanshuang-asset-plan"${
      busy || planBusy || regionBusy ? " disabled" : ""
    }>${planBusy ? "刷新中…" : "试运行资产导入计划"}</button>`,
    `<button class="btn primary" data-action="hanshuang-asset-apply"${
      busy ||
      planBusy ||
      regionBusy ||
      !plan?.token ||
      !selectedCount
        ? " disabled"
        : ""
    }>${regionBusy ? "该库同步中…" : `上传 ${selectedCount} 个资产`}</button>`,
    `<button class="btn" data-action="hanshuang-asset-dedupe"${
      busy ? " disabled" : ""
    }>检查并清理重复资产</button>`,
    `<button class="btn" data-action="hanshuang-backup"${
      busy ? " disabled" : ""
    }>备份寒霜库</button>`,
    `<button class="btn" data-action="manual-note" data-stage="${stage.id}">备注并标记完成</button>`,
    detail
      ? `<button class="btn" data-action="clear-focus">返回下一步</button>`
      : "",
  ]
    .filter(Boolean)
    .join("");
  const stats = plan
    ? [
        { value: plan.asset_images, label: "资产图" },
        { value: plan.previz_images, label: "预演段图" },
        { value: plan.new, label: "待新增" },
        { value: plan.skipped, label: "库内已有" },
      ]
    : undefined;
  return card({
    status:
      regionBusy
        ? "running"
        : plan && plan.new > 0
          ? "needs_confirmation"
          : status === "done"
            ? "done"
            : plan
              ? "needs_confirmation"
              : "pending",
    statusLabel:
      regionBusy
        ? "同步中"
        : plan && plan.new > 0
          ? "待同步"
          : status === "done"
            ? "已完成"
            : plan
              ? "计划已生成"
              : "待预检",
    title: "导资产 · 寒霜资产库",
    desc,
    buttons,
    stats,
    preview: overview + picker,
  });
}

function voiceCard(stage, status, detail) {
  const plan = state.run?.voice_plan;
  const group = state.run?.voice_group;
  const busy = state.voiceBusy;
  const generated = Number(group?.generated) || 0;
  const total = Number(group?.subtitle_count) || 0;
  const percent = total ? Math.round((generated / total) * 100) : 0;
  const desc = [
    plan
      ? `整剧音色 ${plan.voices_total} 个 · 库内已有 ${plan.voices_existing} · 待补 ${plan.voices_required} · 取证段 ${plan.selected_count} 条。`
      : "扫描整本剧的分镜台词，找出需要补的音色，再选最少覆盖的取证分镜。",
    plan && plan.filtered_lines
      ? `已过滤语气词、纯感叹和无有效内容短句 ${plan.filtered_lines} 条。`
      : "",
    group
      ? `寒霜取证组：${group.name || "音色取证"}（ID ${group.id}）· 已出片 ${generated}/${total} 条。`
      : "创建组后到寒霜里逐条生视频；成片回来后提取 3–4 秒参考音色。",
    group && generated < total
      ? "取证组全部出片后，再点「提取音色」；提取会按转写时间戳定位台词。"
      : "",
    "提取规则：只保留 3.0–4.0 秒有效人声，语气词和纯短句不进入音色库。",
  ]
    .filter(Boolean)
    .join("\n");
  const segmentRows = (plan?.segments || [])
    .slice(0, 80)
    .map(
      (item) => `<div class="voice-segment-row">
        <span>E${String(item.episode).padStart(2, "0")} · 分镜${item.source_idx}</span>
        <span>${(item.voices || [])
          .map((voice) => escapeHtml(voice.name))
          .join("、")}</span>
      </div>`
    )
    .join("");
  const planPreview = plan
    ? `<details class="event-detail"${
        plan.segments?.length <= 18 ? " open" : ""
      }><summary>取证分段（${plan.selected_count}）</summary>
        ${
          segmentRows
            ? `<div class="voice-segment-list">${segmentRows}</div>`
            : ""
        }
        <pre>${escapeHtml(plan.summary || "")}</pre>
      </details>`
    : "";
  const groupPreview = group?.subtitle_count
    ? `<div class="voice-group-progress">
        <div class="voice-group-progress-head"><span>取证组出片</span><b>${generated}/${total}</b></div>
        <div class="voice-group-progress-track"><i style="width:${percent}%"></i></div>
      </div>`
    : "";
  const buttons = [
    `<button class="btn${plan ? "" : " primary"}" data-action="voice-plan"${
      busy ? " disabled" : ""
    }>${busy ? "扫描中…" : plan ? "重新扫描音色" : "扫描整剧音色"}</button>`,
    plan?.token && !group
      ? `<button class="btn primary" data-action="voice-create-group"${
          busy ? " disabled" : ""
        }>创建音色取证组</button>`
      : "",
    group
      ? `<button class="btn" data-action="voice-status"${
          busy ? " disabled" : ""
        }>刷新出片状态</button>`
      : "",
    group && generated > 0
      ? `<button class="btn" data-action="voice-extract-dry"${
          busy ? " disabled" : ""
        }>试提取音色</button>
        <button class="btn primary" data-action="voice-extract-apply"${
          busy ? " disabled" : ""
        }>提取并入库</button>`
      : "",
    `<button class="btn" data-action="manual-note" data-stage="${stage.id}">备注并标记完成</button>`,
    detail
      ? `<button class="btn" data-action="clear-focus">返回下一步</button>`
      : "",
  ]
    .filter(Boolean)
    .join("");
  return card({
    status: group?.generated === group?.subtitle_count && group?.subtitle_count
      ? "needs_confirmation"
      : group
        ? "running"
        : plan
          ? "needs_confirmation"
          : "pending",
    statusLabel: group?.generated === group?.subtitle_count && group?.subtitle_count
      ? "待提取"
      : group
        ? "等待出片"
        : plan
          ? "待建组"
          : "待扫描",
    title: "补音色 · 整剧取证",
    desc,
    buttons,
    preview: planPreview + groupPreview,
  });
}

async function voicePlan() {
  if (!state.runId || state.voiceBusy) return false;
  state.voiceBusy = true;
  renderAll(true);
  toast("正在扫描整剧音色和取证分镜…");
  try {
    const data = await apiJson("/api/voice/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "音色扫描失败");
    toast(data.message || "音色扫描完成");
    return true;
  } catch (error) {
    toast(`音色扫描失败：${error.message}`);
    return false;
  } finally {
    state.voiceBusy = false;
    renderAll(true);
  }
}

async function voiceCreateGroup() {
  if (!state.runId || state.voiceBusy) return false;
  const plan = state.run?.voice_plan;
  if (!plan?.token) {
    toast("先扫描整剧音色");
    return false;
  }
  const confirmed = window.confirm(
    `将在寒霜创建「${plan.group_name}」取证组，包含 ${plan.selected_count} 条分镜。\n\n` +
      "写库前会自动备份寒霜数据库。\n" +
      "寒霜必须已完全退出，创建后请到寒霜中逐条生视频。\n\n继续吗？"
  );
  if (!confirmed) return false;
  state.voiceBusy = true;
  renderAll(true);
  toast("正在创建音色取证组…");
  try {
    const data = await apiJson("/api/voice/create_group", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        plan_token: plan.token,
        apply: true,
      }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "创建音色取证组失败");
    toast(data.message || "音色取证组创建完成");
    return true;
  } catch (error) {
    toast(`创建音色取证组失败：${error.message}`);
    return false;
  } finally {
    state.voiceBusy = false;
    renderAll(true);
  }
}

async function voiceRefreshStatus() {
  if (!state.runId || state.voiceBusy) return false;
  state.voiceBusy = true;
  try {
    const data = await apiJson("/api/voice/status", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "读取出片状态失败");
    toast(data.message || "已刷新");
    return true;
  } catch (error) {
    toast(`读取出片状态失败：${error.message}`);
    return false;
  } finally {
    state.voiceBusy = false;
    renderAll(true);
  }
}

async function voiceExtract(apply = false) {
  if (!state.runId || state.voiceBusy) return false;
  const group = state.run?.voice_group;
  if (!group?.generated) {
    toast("取证组还没有已生成视频");
    return false;
  }
  if (
    apply &&
    !window.confirm(
      "将从取证组成片提取 3–4 秒有效人声并写入寒霜音色资产。\n\n" +
        "语气词、纯感叹和无效短句会被跳过。\n" +
        "写库前会自动备份寒霜数据库。\n\n继续吗？"
    )
  ) {
    return false;
  }
  state.voiceBusy = true;
  renderAll(true);
  toast(apply ? "正在提取音色并入库…" : "正在试提取音色…");
  try {
    const data = await apiJson("/api/voice/extract", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        apply,
        region: "cn",
      }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "音色提取失败");
    toast(data.message || "音色提取完成");
    return true;
  } catch (error) {
    toast(`音色提取失败：${error.message}`);
    return false;
  } finally {
    state.voiceBusy = false;
    renderAll(true);
  }
}

function qcCard(stage, status, detail) {
  const qc = state.run?.output_qc;
  const busy = state.qcBusy;
  const items = qc?.items || [];
  const subtitleItems = items.filter((item) => (item.subtitle_hits || []).length);
  const issueItems = items.filter((item) => (item.issues || []).length);
  const previewRows = issueItems
    .slice(0, 80)
    .map((item) => {
      const problems = (item.issues || [])
        .map((issue) => issue.detail)
        .join("；");
      return `<div class="voice-segment-row">
        <span>E${String(item.episode || 0).padStart(2, "0")} · 分镜${item.board || item.idx}</span>
        <span>${escapeHtml(problems)}</span>
      </div>`;
    })
    .join("");
  const desc = [
    "本地出片审核只读视频：抽帧、技术检查、底部字幕 OCR，不调用付费去字幕或重抽。",
    qc
      ? `已扫描 ${qc.scanned || 0} 条 · 视频 ${qc.video_files || 0} 条 · 字幕候选 ${
          qc.subtitle_candidates || 0
        } 条 · 问题 ${qc.issue_items || 0} 条。`
      : "还没有审核报告。建议先跑 30 条样本，确认抽帧尺度和字幕带范围。",
    qc?.report_md ? `报告：${qc.report_md}` : "",
    subtitleItems.length
      ? `字幕候选 ${subtitleItems.length} 条；确认后再走寒霜去字幕，当前不自动提交。`
      : "",
    issueItems.length
      ? "穿帮/技术异常会列在下面；重抽清单生成后仍需人工确认，当前不自动重抽。"
      : "",
  ]
    .filter(Boolean)
    .join("\n");
  const buttons = [
    `<button class="btn primary" data-action="qc-scan" data-limit="30"${
      busy ? " disabled" : ""
    }>${busy ? "审核中…" : "扫描 30 条样本"}</button>`,
    `<button class="btn" data-action="qc-scan" data-limit="all"${
      busy ? " disabled" : ""
    }>扫描全部</button>`,
    qc?.report_md
      ? `<button class="btn" data-action="qc-open">查看报告目录</button>`
      : "",
    `<button class="btn" data-action="manual-note" data-stage="${stage.id}">备注并标记完成</button>`,
    detail
      ? `<button class="btn" data-action="clear-focus">返回下一步</button>`
      : "",
  ]
    .filter(Boolean)
    .join("");
  return card({
    status: qc ? "needs_confirmation" : "pending",
    statusLabel: qc ? (issueItems.length ? "有问题" : "审核完成") : "待审核",
    title: "出片质检 · 画面审核",
    desc,
    stats: qc
      ? [
          { value: qc.scanned || 0, label: "已扫描" },
          { value: qc.video_files || 0, label: "有效视频" },
          { value: qc.subtitle_candidates || 0, label: "字幕候选" },
          { value: qc.issue_items || 0, label: "问题条目" },
        ]
      : undefined,
    preview: previewRows
      ? `<div class="voice-segment-list">${previewRows}</div>`
      : "",
    buttons,
  });
}

async function qcScan(limit = 30) {
  if (!state.runId || state.qcBusy) return false;
  if (
    limit === "all" &&
    !window.confirm("扫描全部成片只做本地抽帧和 OCR，不调用付费接口，但会花较长时间。继续吗？")
  ) {
    return false;
  }
  state.qcBusy = true;
  renderAll(true);
  toast(limit === "all" ? "正在扫描全部成片…" : "正在扫描 30 条样本…");
  try {
    const data = await apiJson("/api/qc/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, limit }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "出片质检失败");
    toast(
      `审核完成：${data.report?.scanned || 0} 条，字幕候选 ${
        data.report?.subtitle_candidates || 0
      } 条`
    );
    return true;
  } catch (error) {
    toast(`出片质检失败：${error.message}`);
    return false;
  } finally {
    state.qcBusy = false;
    renderAll(true);
  }
}

async function qcOpenReport() {
  if (!state.runId) return false;
  try {
    const data = await apiJson("/api/qc/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "打开失败");
    return true;
  } catch (error) {
    toast(`打开质检报告失败：${error.message}`);
    return false;
  }
}

// 已经接了自动执行器的人工工序（和 pipeline.MANUAL_STAGE_LABELS 对齐）。
// 只加「自动执行」入口，原来的「标记完成」保留 —— 执行器跑完不会自动
// 把工序标成完成，质检类要人看过报告再确认。
const MANUAL_EXECUTORS = {
  subtitle: "字幕校对",
  bgm: "配乐 BGM",
  video_split: "视频分集",
  delivery_pack: "交付包",
  release: "发布物料索引",
  highlight: "高光剪辑",
};

const BGM_ACTIONS = {
  config: "检查环境",
  verify: "校验铺满",
  info: "看时间线",
  catalog: "看素材库",
  apply: "写入草稿",
};

function executorControls(stage) {
  if (!MANUAL_EXECUTORS[stage.id]) return "";
  if (stage.id === "video_split") {
    return `<div class="executor-controls">
    <label class="field executor-field executor-field-wide">
      <span>剪映草稿名（草稿目录里的文件夹名）</span>
      <input data-executor-draft type="text" autocomplete="off"
             value="${escapeHtml(state.executorVideoDraft || "")}"
             placeholder="例如 11月25日">
    </label>
  </div>`;
  }
  if (stage.id !== "bgm") return "";
  const action = state.executorBgmAction || "config";
  return `<div class="executor-controls">
    <label class="field executor-field">
      <span>动作</span>
      <select data-executor-action aria-label="配乐动作">${Object.entries(
        BGM_ACTIONS
      )
        .map(
          ([value, label]) =>
            `<option value="${value}"${value === action ? " selected" : ""}>${label}</option>`
        )
        .join("")}</select>
    </label>
    <label class="field executor-field executor-field-wide">
      <span>草稿名或路径（校验/看时间线/写入时需要）</span>
      <input data-executor-draft type="text" autocomplete="off"
             value="${escapeHtml(state.executorBgmDraft || "")}"
             placeholder="例如 七零辣妈-01">
    </label>
  </div>`;
}

function executorHighlights(stageId, data) {
  const lines = [];
  if (data.error) lines.push(`失败：${data.error}`);
  if (data.message) lines.push(data.message);
  if (stageId === "delivery_pack") {
    const episodes = data.manifest?.episodes || {};
    const counts = data.manifest?.counts || {};
    if (episodes.expected) {
      lines.push(
        `交付进度：${episodes.finished_found || 0}/${episodes.expected} 集${
          episodes.gap ? `，缺 ${episodes.gap} 集` : "，已齐"
        }`
      );
    }
    const countText = Object.entries(counts)
      .map(([key, value]) => `${key} ${value}`)
      .join(" · ");
    if (countText) lines.push(`文件：${countText}`);
    if (data.manifest?.size_mb) lines.push(`合计 ${data.manifest.size_mb} MB`);
  } else if (stageId === "release") {
    if (typeof data.ready_count === "number") {
      lines.push(`可发布：${data.ready_count}/${data.total || 0} 部`);
    }
    for (const item of (data.index?.items || []).slice(0, 6)) {
      lines.push(
        `${item.drama || "未命名"} · ${item.verdict || "-"}${
          item.episodes_found ? ` · ${item.episodes_found} 集` : ""
        }`
      );
    }
  } else if (stageId === "subtitle") {
    if (typeof data.all_passed === "boolean") {
      lines.push(
        data.all_passed
          ? "字幕检查全部通过"
          : `字幕问题 ${data.error_count || 0} 处`
      );
    }
    for (const file of (data.files || []).slice(0, 5)) {
      if (file.errors?.length) {
        lines.push(`${file.name || "文件"}：${file.errors.slice(0, 3).join("；")}`);
      }
    }
  } else if (stageId === "bgm") {
    if (data.passed === true) lines.push("配乐校验通过");
    if (data.passed === false) lines.push("配乐校验未通过");
    if (data.ready === true) lines.push("配乐工具环境就绪");
    if (data.ready === false) lines.push("配乐工具还没配置好草稿目录");
  } else if (stageId === "video_split") {
    if (typeof data.cut_count === "number") lines.push(`切点：${data.cut_count} 条`);
    if (typeof data.comfort_zone === "number") {
      lines.push(`舒适带：${data.comfort_zone} 条`);
    }
    if (data.apply === true) lines.push("已写入副本草稿（原稿未改）");
    if (data.apply === false) lines.push("只算了切点，草稿没动");
  }
  return lines.filter(Boolean).slice(0, 10);
}

function executorResultBlock(stageId) {
  const data = state.executorResults?.[stageId];
  if (!data) return "";
  const ok = data.ok !== false;
  const payload = { ...data };
  delete payload.state;
  const raw = JSON.stringify(payload, null, 2);
  const lines = executorHighlights(stageId, data);
  const ignored = Array.isArray(data.ignored_keys) ? data.ignored_keys : [];
  const errorLine =
    !ok && data.error
      ? `<div class="executor-line bad">${escapeHtml(data.error)}</div>`
      : "";
  const output =
    stageId === "video_split" && data.output
      ? `<pre class="executor-output">${escapeHtml(data.output)}</pre>`
      : "";
  return `<div class="executor-result ${ok ? "ok" : "bad"}">
    ${lines
      .map((line) => `<div class="executor-line">${escapeHtml(line)}</div>`)
      .join("")}
    ${errorLine}
    ${
      ignored.length
        ? `<div class="executor-line warn">以下参数未被识别，可能没有生效：${escapeHtml(
            ignored.join("、")
          )}</div>`
        : ""
    }
    ${output}
    <details class="event-detail"><summary>查看明细</summary><pre>${escapeHtml(
      raw
    )}</pre></details>
  </div>`;
}

const COVER_FIELDS = [
  { key: "original", label: "原剧名", placeholder: "必填，例如：被逼下乡后我嫁给了糙汉" },
  { key: "genre", label: "题材 / 年代", placeholder: "例如：女频年代文 / 七十年代北方农村" },
  { key: "style", label: "画风", placeholder: "例如：3D 半写实国漫" },
  { key: "relation", label: "人物关系", placeholder: "例如：女主 + 糙汉男主 + 后妈与孩子" },
  { key: "selling", label: "核心卖点", placeholder: "例如：下乡、糙汉、后妈" },
  { key: "platform", label: "目标平台", placeholder: "没有就留空（通用）" },
];

function coverFieldValues() {
  const draft = state.coverDraft || {};
  const out = {};
  for (const field of COVER_FIELDS) {
    const input = document.querySelector(`[data-cover-field="${field.key}"]`);
    out[field.key] = String(input ? input.value : draft[field.key] || "").trim();
  }
  return out;
}

function buildCoverMessage(template, values) {
  let text = String(template || "");
  for (const field of COVER_FIELDS) {
    text = text.split(`{{${field.key}}}`).join(values[field.key] || "");
  }
  return `${text}\n\n请严格按【输出格式】只输出一个 json 代码块。`;
}

function parseCoverPlan(answer) {
  const raw = String(answer || "");
  const fenced = raw.match(/```(?:json)?\s*([\s\S]*?)```/i);
  const candidate = fenced ? fenced[1] : raw;
  try {
    const data = JSON.parse(candidate);
    if (data && typeof data === "object" && (data.final_name || data.candidates)) {
      return data;
    }
  } catch {}
  return { raw };
}

function renderCoverPlan(plan) {
  if (!plan) return "";
  if (plan.raw) {
    return `<div class="cover-plan"><pre class="executor-output">${escapeHtml(plan.raw)}</pre></div>`;
  }
  const candidates = Array.isArray(plan.candidates) ? plan.candidates : [];
  const issues = Array.isArray(plan.original_check?.issues) ? plan.original_check.issues : [];
  const pitfalls = Array.isArray(plan.pitfalls) ? plan.pitfalls : [];
  const lines = Array.isArray(plan.line_break) ? plan.line_break : [];
  const overlay = plan.overlay || {};
  return `<div class="cover-plan">
    <div class="cover-plan-head">
      <span class="cover-kicker">定版剧名</span>
      <b class="cover-title">${escapeHtml(plan.final_name || "—")}</b>
      <span class="cover-line">${escapeHtml(lines.join(" / "))}</span>
    </div>
    ${
      plan.original_check?.verdict || issues.length
        ? `<div class="cover-block"><h4>原名体检</h4>
            ${plan.original_check?.verdict ? `<p>${escapeHtml(plan.original_check.verdict)}</p>` : ""}
            ${
              issues.length
                ? `<ul>${issues.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
                : ""
            }
          </div>`
        : ""
    }
    ${
      candidates.length
        ? `<div class="cover-block"><h4>备选（${candidates.length}）</h4>
            <div class="cover-options">${candidates
              .map(
                (item) => `<div class="cover-option">
                  <b>${escapeHtml(item.name || "—")}</b>
                  <span class="cover-angle">${escapeHtml(item.angle || "")}</span>
                  <span class="cover-reason">${escapeHtml(item.reason || "")}</span>
                </div>`
              )
              .join("")}</div>
          </div>`
        : ""
    }
    ${
      plan.positive_prompt
        ? `<div class="cover-block"><h4>正面提示词</h4><p class="cover-prompt">${escapeHtml(
            plan.positive_prompt
          )}</p></div>`
        : ""
    }
    ${
      plan.negative_prompt
        ? `<div class="cover-block"><h4>负面词</h4><p class="cover-prompt">${escapeHtml(
            plan.negative_prompt
          )}</p></div>`
        : ""
    }
    ${
      Object.keys(overlay).length
        ? `<div class="cover-block"><h4>压字参数</h4><p class="cover-prompt">${escapeHtml(
            `比例 ${overlay.ratio || "3:4"} · 留白 ${overlay.top_space || "35%"} · 位置 ${
              overlay.title_position || "上方"
            } · 字体 ${overlay.font_hint || "—"} · 字色 ${overlay.color_hint || "—"}`
          )}</p></div>`
        : ""
    }
    ${
      pitfalls.length
        ? `<div class="cover-block"><h4>上架避坑</h4><ul>${pitfalls
            .map((item) => `<li>${escapeHtml(item)}</li>`)
            .join("")}</ul></div>`
        : ""
    }
  </div>`;
}

async function generateCoverPlan() {
  if (!state.runId || state.coverBusy) return;
  const values = coverFieldValues();
  if (!values.original) {
    toast("先在卡片的「原剧名」里填上现在的剧名");
    return;
  }
  state.coverDraft = values;
  state.coverBusy = true;
  renderAll();
  try {
    let template = "";
    try {
      const data = await apiJson("/api/prompts/content?name=PROMPT_COVER_PLAN");
      if (!data?.ok || !data.text) throw new Error(data?.error || "模板内容为空");
      template = String(data.text);
    } catch (error) {
      throw new Error(
        `提示词模板接口未就绪（/api/prompts/content）：${error.message}。模板文件已放在 prompts/cover/cover_plan_v1.0.txt`
      );
    }
    const data = await apiJson("/api/pipeline/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, message: buildCoverMessage(template, values) }),
    });
    if (!data?.ok) throw new Error(data?.error || "生成失败");
    state.coverPlan = parseCoverPlan(data.answer);
  } catch (error) {
    toast(`生成失败：${error.message}`);
  } finally {
    state.coverBusy = false;
    renderAll();
  }
}

function coverCard(stage, status, detail) {
  const draft = state.coverDraft || {};
  const busy = state.coverBusy;
  const form = `<div class="executor-controls cover-form">${COVER_FIELDS.map(
    (field) => `<label class="field executor-field">
      <span>${escapeHtml(field.label)}</span>
      <input type="text" data-cover-field="${field.key}" autocomplete="off"
             value="${escapeHtml(draft[field.key] || "")}"
             placeholder="${escapeHtml(field.placeholder)}"${busy ? " disabled" : ""}>
    </label>`
  ).join("")}</div>`;
  const desc =
    status === "done"
      ? `${stage.desc} 已完成。${detail || ""}`
      : `${stage.desc} 填好输入后生成名字与封面方案；方案只做文案，不代出图，确认后手动标记完成。`;
  const buttons =
    status === "done"
      ? `<button class="btn" data-action="manual-reset" data-stage="${stage.id}">撤销完成</button>`
      : `<button class="btn primary" data-action="cover-plan"${busy ? " disabled" : ""}>${
          busy ? "生成中…" : "生成名字与封面方案"
        }</button>
        <button class="btn" data-action="manual-note" data-stage="${stage.id}">填写备注并完成</button>`;
  return card({
    status: status === "done" ? "done" : "needs_confirmation",
    statusLabel: status === "done" ? "已完成" : "待人工",
    title: stage.label,
    desc,
    buttons,
    preview: `${form}${renderCoverPlan(state.coverPlan)}`,
  });
}

function highlightCard(stage, status, detail) {
  const draft = state.highlightDraft || {};
  const busy = state.executorBusy === stage.id;
  const form = `<div class="executor-controls highlight-params">
    <label class="field executor-field executor-field-wide">
      <span>集数范围</span>
      <input type="text" data-highlight-field="episodes" autocomplete="off"
             value="${escapeHtml(draft.episodes || "")}"
             placeholder="留空 = 本剧全部已出分镜集；也可写 1-10,15"${busy ? " disabled" : ""}>
    </label>
    <label class="field executor-field">
      <span>单条时长（分钟，4–6）</span>
      <input type="number" min="4" max="6" step="0.5" data-highlight-field="duration"
             value="${escapeHtml(String(draft.duration ?? 5))}"${busy ? " disabled" : ""}>
    </label>
  </div>`;
  const desc =
    status === "done"
      ? `${stage.desc} 已完成。${detail || ""}`
      : `${stage.desc} 按集数范围和单条时长剪高光；产物先落 staging 并出清单，人工确认后才进正式成片目录。`;
  const buttons =
    status === "done"
      ? `<button class="btn" data-action="manual-reset" data-stage="${stage.id}">撤销完成</button>`
      : `<button class="btn primary" data-action="highlight-run"${busy ? " disabled" : ""}>${
          busy ? "剪辑中…" : "开始剪辑"
        }</button>
        <button class="btn" data-action="manual-note" data-stage="${stage.id}">填写备注并完成</button>`;
  return card({
    status: status === "done" ? "done" : "needs_confirmation",
    statusLabel: status === "done" ? "已完成" : "待人工",
    title: stage.label,
    desc,
    buttons,
    preview: `${form}${executorResultBlock(stage.id)}`,
  });
}

const SUBTITLE_STATE_LABELS = {
  done: { text: "已去字幕", cls: "is-ready" },
  pending_removal: { text: "待处理", cls: "is-todo" },
  unknown: { text: "未知（需检测）", cls: "is-unknown" },
};

function scheduleSubtitleSummary() {
  if (state.subtitleTimer) return;
  state.subtitleTimer = setTimeout(() => {
    state.subtitleTimer = null;
    void loadSubtitleSummary();
  }, 0);
}

async function loadSubtitleSummary() {
  const runId = state.runId;
  if (!runId || state.subtitleBusy) return;
  state.subtitleBusy = true;
  state.subtitleError = "";
  state.subtitleFailure = null;
  renderAll();
  try {
    const data = await apiJson(
      `/api/subtitles/summary?project=${encodeURIComponent(runId)}`
    );
    if (runId !== state.runId) return;
    if (!data?.ok) {
      state.subtitleSummary = null;
      state.subtitleFailure = {
        error: data?.error || "读取字幕台账失败",
        candidates: data?.candidates || null,
      };
      state.subtitleLoadedFor = runId;
      return;
    }
    state.subtitleSummary = data;
    state.subtitleFailure = null;
    state.subtitleLoadedFor = runId;
  } catch (error) {
    if (runId !== state.runId) return;
    state.subtitleSummary = null;
    state.subtitleFailure = { error: error.message, candidates: null };
    state.subtitleLoadedFor = runId;
    state.subtitleError = error.message;
  } finally {
    state.subtitleBusy = false;
    if (runId === state.runId) renderAll();
  }
}

async function checkSubtitleEpisode() {
  if (!state.runId || state.subtitleCheckBusy) return;
  const idxEl = document.querySelector("[data-subtitle-idx]");
  const idx = Number(idxEl?.value || 0);
  if (!Number.isInteger(idx) || idx <= 0) {
    toast("先填一个正整数集号");
    return;
  }
  state.subtitleCheckBusy = true;
  state.subtitleCheck = { idx, busy: true };
  renderAll();
  try {
    const data = await apiJson(
      `/api/subtitles/check?project=${encodeURIComponent(state.runId)}&idx=${idx}`
    );
    state.subtitleCheck = { idx, ...data };
  } catch (error) {
    state.subtitleCheck = { idx, ok: false, error: error.message };
  } finally {
    state.subtitleCheckBusy = false;
    renderAll();
  }
}

function subtitleCard(stage, status, detail) {
  const fresh = state.subtitleLoadedFor === state.runId;
  const data = fresh ? state.subtitleSummary : null;
  const failure = fresh ? state.subtitleFailure : null;
  const busy = state.subtitleBusy;
  if (!fresh && !busy) scheduleSubtitleSummary();
  const items = Array.isArray(data?.items) ? data.items : [];
  const shown = items.slice(0, 24);
  const rows = shown
    .map((item) => {
      const meta = SUBTITLE_STATE_LABELS[item.state] || SUBTITLE_STATE_LABELS.unknown;
      return `<div class="ledger-row">
        <span class="ledger-ep">第 ${escapeHtml(String(item.idx))} 集</span>
        <span class="ledger-state ${meta.cls}">${meta.text}</span>
      </div>`;
    })
    .join("");
  const more =
    items.length > shown.length
      ? `<div class="executor-line">还有 ${items.length - shown.length} 集未展开（共 ${items.length} 集）</div>`
      : "";
  const sources = data?.sources
    ? `<div class="executor-line">台账：${escapeHtml(
        data.sources.ledger ? data.sources.ledger.split(/[\\/]/).pop() : "未找到"
      )}（${data.sources.ledger_rows} 条） · 对账：${escapeHtml(
        data.sources.csv ? data.sources.csv.split(/[\\/]/).pop() : "未找到"
      )}（${data.sources.csv_rows} 条）</div>`
    : "";
  const candidateList = failure?.candidates
    ? [
        ...(failure.candidates.ledger || []),
        ...(failure.candidates.csv || []),
      ].slice(0, 4)
    : [];
  const body = busy
    ? `<div class="executor-line">正在读取字幕台账…</div>`
    : failure
      ? `<div class="executor-line bad">${escapeHtml(failure.error)}</div>${
          candidateList.length
            ? `<div class="executor-line">搜到的候选：${candidateList
                .map((p) => escapeHtml(String(p).split(/[\\/]/).pop()))
                .join("；")}</div>`
            : ""
        }`
      : data
        ? `<div class="subtitle-ledger">${rows}</div>${more}${sources}`
        : `<div class="executor-line">打开后自动读取台账。</div>`;
  const check = state.subtitleCheck;
  const checkLine = check
    ? check.busy
      ? `<div class="executor-line">正在检测第 ${check.idx} 集…</div>`
      : check.ok
        ? `<div class="executor-line${check.has_subtitle ? " warn" : ""}">第 ${check.idx} 集：${
            check.has_subtitle ? "检测到字幕" : "未检测到字幕"
          }（命中 ${check.hits ?? "—"}/${check.frames ?? "—"} 帧）</div>`
        : `<div class="executor-line bad">第 ${check.idx} 集检测失败：${escapeHtml(check.error || "")}</div>`
    : "";
  const controls = `<div class="executor-controls">
    <label class="field executor-field"><span>检测某一集（可选）</span>
      <input type="number" min="1" step="1" data-subtitle-idx placeholder="集号"${state.subtitleCheckBusy ? " disabled" : ""}>
    </label>
  </div>${checkLine}`;
  const desc =
    status === "done"
      ? `${stage.desc} 已完成。${detail || ""}`
      : `${stage.desc} 这里只做检测和台账，云端去字幕仍走外部「去字幕_菜单.bat」；确认处理完再手动标记完成。`;
  const buttons =
    status === "done"
      ? `<button class="btn" data-action="manual-reset" data-stage="${stage.id}">撤销完成</button>`
      : `<button class="btn" data-action="subtitle-refresh"${busy ? " disabled" : ""}>刷新台账</button>
        <button class="btn" data-action="subtitle-check"${state.subtitleCheckBusy ? " disabled" : ""}>检测这一集</button>
        <button class="btn primary" data-action="manual-note" data-stage="${stage.id}">填写备注并完成</button>`;
  return card({
    status: status === "done" ? "done" : "needs_confirmation",
    statusLabel: status === "done" ? "已完成" : "待人工",
    title: stage.label,
    desc,
    buttons,
    stats: data
      ? [
          { label: "总集数", value: String(data.total ?? "—") },
          { label: "已去字幕", value: String(data.done ?? "—") },
          { label: "待处理", value: String(data.pending_removal ?? "—") },
        ]
      : [],
    preview: `${controls}${body}`,
  });
}

async function runHighlight() {
  if (state.executorBusy) return;
  const episodesEl = document.querySelector('[data-highlight-field="episodes"]');
  const durationEl = document.querySelector('[data-highlight-field="duration"]');
  const episodes = String(episodesEl?.value || "").trim();
  const duration = Number(durationEl?.value || 5);
  if (!(duration >= 4 && duration <= 6)) {
    toast("单条时长请填 4–6 分钟");
    return;
  }
  state.highlightDraft = { episodes, duration };
  await runManualExecutor("highlight", { episodes, duration });
}

function manualCard(stage, status, detail) {
  if (stage.id === "import_storyboard") {
    return hanshuangStoryboardCard(stage, status, detail);
  }
  if (stage.id === "import_assets") {
    return hanshuangAssetsCard(stage, status, detail);
  }
  if (stage.id === "voice") {
    return voiceCard(stage, status, detail);
  }
  if (stage.id === "output_check") {
    return qcCard(stage, status, detail);
  }
  if (stage.id === "cover") {
    return coverCard(stage, status, detail);
  }
  if (stage.id === "subtitle") {
    return subtitleCard(stage, status, detail);
  }
  if (stage.id === "highlight" && MANUAL_EXECUTORS.highlight) {
    return highlightCard(stage, status, detail);
  }
  const manual = state.run?.manual_stages?.[stage.id];
  const note = manual?.note ? ` 备注：${manual.note}` : "";
  const deliverable = stage.deliverable ? ` 预期交付：${stage.deliverable}。` : "";
  const executable = Boolean(MANUAL_EXECUTORS[stage.id]);
  const busy = state.executorBusy === stage.id;
  const desc =
    status === "done"
      ? `${stage.desc}${deliverable} 已完成。${note}`
      : executable
        ? `${stage.desc}${deliverable} 可以点「自动执行」让程序先跑一遍，看过结果再标记完成。${note}`
        : `${stage.desc}${deliverable} 执行器尚未接入，可在外部完成后手动标记。${note}`;
  const execButton =
    executable && status !== "done"
      ? `<button class="btn primary" data-action="manual-exec" data-stage="${
          stage.id
        }"${busy ? " disabled" : ""}>${
          busy ? "执行中…" : stage.id === "video_split" ? "试算切点" : "自动执行"
        }</button>`
      : "";
  // 视频分集的写入会复制草稿并改它，不可逆：单独一个按钮 + 二次确认
  const applyButton =
    stage.id === "video_split" && status !== "done"
      ? `<button class="btn" data-action="manual-exec-apply" data-stage="video_split"${
          busy ? " disabled" : ""
        }>写入草稿…</button>`
      : "";
  const buttons =
    status === "done"
      ? `<button class="btn" data-action="manual-reset" data-stage="${stage.id}">撤销完成</button>${
          detail ? `<button class="btn" data-action="clear-focus">返回下一步</button>` : ""
        }`
      : `${execButton}${applyButton}<button class="btn${
          executable ? "" : " primary"
        }" data-action="manual-done" data-stage="${stage.id}">标记完成</button>
        <button class="btn" data-action="manual-note" data-stage="${stage.id}">填写备注并完成</button>${
          detail ? `<button class="btn" data-action="clear-focus">返回下一步</button>` : ""
        }`;
  return card({
    status: status === "done" ? "done" : "needs_confirmation",
    statusLabel: status === "done" ? "已完成" : "待人工",
    title: stage.label,
    desc,
    buttons,
    preview: `${executorControls(stage)}${executorResultBlock(stage.id)}`,
  });
}

function stageDetailCard(stage) {
  if (!isApplicable(stage)) {
    return card({
      status: "pending",
      title: stage.label,
      desc: "该工序只适用于其他风格，当前项目会跳过。",
      buttons: `<button class="btn" data-action="clear-focus">返回下一步</button>`,
    });
  }
  if (stage.id === "asset_gen") {
    return assetGenCard(stage, stageStatus(stage.id), true);
  }
  if (stage.executor === "manual") return manualCard(stage, stageStatus(stage.id), true);
  return pipelineCard(stage, stageStatus(stage.id), true);
}

function card({ status, statusLabel, title, desc, buttons, stats, preview }) {
  return `<div class="action-card">
    <div class="action-head">
      <span class="dot ${status}"></span>
      <span>下一步 · ${escapeHtml(title)}</span>
      <span class="action-status">${statusLabel || statusText(status)}</span>
    </div>
    ${
      stats && stats.length
        ? `<div class="action-stats">${stats
            .map(
              (item) =>
                `<span class="action-stat"><b>${escapeHtml(item.value)}</b><span>${escapeHtml(
                  item.label
                )}</span></span>`
            )
            .join("")}</div>`
        : ""
    }
    ${preview || ""}
    <div class="action-desc">${escapeHtml(desc)}</div>
    <div class="action-row">${buttons}</div>
  </div>`;
}

function renderChat(forceScroll = false) {
  const log = $("chat-log");
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 140;
  // 每次都用 innerHTML 重建整段聊天，重建会把「展开的详情」和
  // 「当前滚动位置」一起冲掉：用户点开质检输出往下看，一次轮询
  // 就自己收起来、位置也跳了。先记下来，重建后还回去。
  const prevScroll = log.scrollTop;
  const openDetails = [...log.querySelectorAll("details")].map(
    (node) => node.open
  );
  if (!state.run) {
    log.innerHTML = `<div class="chat-empty" id="chat-empty">
      <h1>拖入剧本</h1>
      <p>或点击右上角“添加项目”。每个节点先出预览，确认后才写入正式目录。</p>
      <button id="empty-add" class="btn primary" type="button">选择剧本</button>
    </div>`;
    return;
  }

  const events = state.run.events || [];
  const items = events.map(eventHtml).join("");
  const executorName =
    state.account?.executor_name ||
    state.account?.display_name ||
    "你";
  const pending = state.chatPending
    ? `<div class="msg user"><div class="msg-meta">${escapeHtml(
        executorName
      )}</div><div class="bubble">${formatText(state.chatPending)}</div></div>
      <div class="msg assistant typing"><div class="msg-meta">工作流助手</div><div class="bubble">正在解析指令并执行…</div></div>`
    : "";
  const queued = state.messageQueue
    .map((item, index) => {
      const label = item.processing
        ? "执行中"
        : item.retryAt && Date.now() < item.retryAt
          ? "等待重试"
          : `排队 ${index + 1}`;
      return `<div class="msg user queued"><div class="msg-meta">${escapeHtml(
        executorName
      )} · ${label}</div><div class="bubble">${formatText(item.text)}</div></div>`;
    })
    .join("");
  log.innerHTML = `<div class="chat-messages">${items}${pending}${queued}${actionCard()}</div>`;

  if (openDetails.length) {
    [...log.querySelectorAll("details")].forEach((node, index) => {
      if (openDetails[index]) node.open = true;
    });
  }

  if (forceScroll || nearBottom) log.scrollTop = log.scrollHeight;
  else log.scrollTop = prevScroll;
}

function renderSignature() {
  if (!state.run) return "none";
  const stageSig = applicableStages()
    .map((stage) => `${stage.id}:${stageStatus(stage.id)}`)
    .join("|");
  const asset = stageResult("asset_gen");
  const batch = state.run.previz_batch || {};
  const sbBatch = state.run.storyboard_batch || {};
  const repair = state.run.storyboard_repair || {};
  const hsPlan = state.run.hanshuang_plan || {};
  const hsAssetPlan = state.run.hanshuang_asset_plan || {};
  const hsAssetProgress = state.run.hanshuang_asset_import || {};
  const hsAssetPlans = state.run.hanshuang_asset_plans || {};
  const hsAssetImports = state.run.hanshuang_asset_imports || {};
  const voicePlan = state.run.voice_plan || {};
  const voiceGroup = state.run.voice_group || {};
  const outputQc = state.run.output_qc || {};
  const hsManual = state.run.manual_stages?.import_storyboard || {};
  return [
    stageSig,
    state.run.events?.length || 0,
    (asset.candidates || []).length,
    (asset.jobs || []).length,
    (asset.queue || []).length,
    (asset.repair_jobs || []).length,
    (asset.user_final || []).length,
    (asset.last_errors || []).length,
    asset.archive?.count || 0,
    batch.status || "",
    batch.completed || 0,
    batch.failed || 0,
    sbBatch.status || "",
    sbBatch.completed || 0,
    sbBatch.success || 0,
    sbBatch.failed || 0,
    repair.status || "",
    repair.after?.count || 0,
    (repair.fixed_segments || []).length,
    hsPlan.token || "",
    hsAssetPlan.token || "",
    hsAssetProgress.status || "",
    hsAssetProgress.done || 0,
    hsAssetProgress.active || 0,
    hsAssetProgress.failed || 0,
    Object.keys(hsAssetPlans)
      .sort()
      .map((region) => `${region}:${hsAssetPlans[region]?.token || ""}`)
      .join(","),
    Object.keys(hsAssetImports)
      .sort()
      .map(
        (region) =>
          `${region}:${hsAssetImports[region]?.status || ""}:${
            hsAssetImports[region]?.done || 0
          }`
      )
      .join(","),
    voicePlan.token || "",
    voiceGroup.id || "",
    voiceGroup.generated || 0,
    voiceGroup.subtitle_count || 0,
    outputQc.token || "",
    outputQc.scanned || 0,
    outputQc.subtitle_candidates || 0,
    hsManual.status || "",
    state.hanshuang?.running ? 1 : 0,
    state.hanshuang?.imported_stuck || 0,
  ].join("::");
}

function preserveLiveStoryboardBatch(nextState) {
  const live = state.run?.storyboard_batch;
  const incoming = nextState?.storyboard_batch;
  if (
    live?.status === "running" &&
    incoming?.status === "running" &&
    (Number(live.completed) || 0) > (Number(incoming.completed) || 0)
  ) {
    nextState.storyboard_batch = live;
  }
  return nextState;
}

function subtaskItems() {
  if (!state.run) return [];
  const tasks = [];
  const asset = assetProgress();
  const assetStage = stageStatus("asset_gen");
  if (assetStage === "running" || asset.jobs || asset.queue) {
    tasks.push({
      key: "asset",
      title: "生资产",
      status: asset.jobs || asset.queue ? "running" : assetStage,
      desc: `已出图 ${asset.ready}/${asset.total}，剩余 ${asset.remaining}；运行 ${asset.jobs}，排队 ${asset.queue}`,
      percent: asset.total ? Math.round((asset.ready / asset.total) * 100) : 3,
      action: "asset",
    });
  }
  const batch = state.run.previz_batch;
  if (batch && ["running", "needs_confirmation", "error"].includes(batch.status)) {
    const total = Number(batch.total) || 0;
    const completed = Number(batch.completed) || 0;
    tasks.push({
      key: "previz",
      title: "白膜预演 · 批量",
      status: batch.status,
      desc: `${completed}/${total} 集，成功 ${batch.success || 0}，失败 ${batch.failed || 0}`,
      percent: total ? Math.round((completed / total) * 100) : 0,
      action: "previz",
    });
  }
  const sbBatch = state.run.storyboard_batch;
  if (
    sbBatch &&
    ["running", "needs_confirmation", "error"].includes(sbBatch.status)
  ) {
    const total = Number(sbBatch.total) || 0;
    const completed = Number(sbBatch.completed) || 0;
    tasks.push({
      key: "storyboard_batch",
      title: "批量出分镜",
      status: sbBatch.status,
      desc: `${completed}/${total} 集，成功 ${sbBatch.success || 0}，失败 ${
        sbBatch.failed || 0
      }`,
      percent: total ? Math.round((completed / total) * 100) : 0,
      action: "storyboard_batch",
    });
  }
  if (
    stageStatus("storyboard") === "running" &&
    state.run.storyboard_batch?.status !== "running"
  ) {
    const progress =
      state.progress?.stage === "storyboard" ? state.progress : null;
    tasks.push({
      key: "storyboard",
      title: "出分镜",
      status: "running",
      desc: progress?.message || `正在后台生成第 ${selectedEpisode(state.run)} 集分镜`,
      percent: Number(progress?.percent) || 3,
      action: "storyboard",
    });
  }
  const process = activeProcess();
  if (
    process &&
    !["asset_gen", "storyboard"].includes(process.stage) &&
    !(state.run.previz_batch?.status === "running" && process.stage === "previz")
  ) {
    const progress =
      state.progress?.stage === process.stage ? state.progress : null;
    tasks.push({
      key: `stage_${process.stage}`,
      title: STAGE_MAP[process.stage]?.label || process.stage,
      status: "running",
      desc: progress?.message || "正在后台执行",
      percent: Number(progress?.percent) || 3,
      action: "stage",
    });
  }
  return tasks;
}

function activeAgentCount() {
  const batch = state.run?.storyboard_batch;
  if (batch?.status === "running") {
    const total = Number(batch.total) || 0;
    const completed = Number(batch.completed) || 0;
    const concurrency = Number(batch.concurrency) || 3;
    return Math.max(0, Math.min(concurrency, total - completed));
  }
  let count = 0;
  if (stageStatus("storyboard") === "running") count += 1;
  if (stageStatus("assets") === "running") count += 1;
  return count;
}

// 顶部「N 个后台任务」只给数量，看不出进度。
// 有批量在跑时改显示「分镜 12/40」，不用点开弹窗才知道卡在哪一集。
function runningBatchProgress() {
  const run = state.run;
  if (!run) return null;
  const sb = run.storyboard_batch;
  if (sb?.status === "running") {
    return {
      label: "分镜",
      done: Number(sb.completed) || 0,
      total: Number(sb.total) || 0,
      current: sb.current,
    };
  }
  const pv = run.previz_batch;
  if (pv?.status === "running") {
    return {
      label: "预演",
      done: Number(pv.completed) || 0,
      total: Number(pv.total) || 0,
      current: pv.current,
    };
  }
  const process = activeProcess();
  if (process?.stage === "asset_gen") {
    const info = assetProgress();
    if (info?.total) {
      return { label: "资产", done: info.ready, total: info.total, current: "" };
    }
  }
  return null;
}

function renderSubtasks() {
  const tasks = subtaskItems();
  const agentCount = activeAgentCount();
  const taskCount = tasks.filter((task) => task.status === "running").length;
  const agentEl = $("agent-count");
  const taskEl = $("task-count");
  if (agentEl) agentEl.textContent = String(agentCount);
  const batch = runningBatchProgress();
  if (taskEl) {
    taskEl.textContent = batch
      ? `${batch.done}/${batch.total}`
      : String(taskCount);
  }
  const taskLabel = document.querySelector("#task-trigger .activity-label");
  if (taskLabel) {
    taskLabel.textContent = batch ? batch.label : "个后台任务";
  }
  const taskTrigger = $("task-trigger");
  const taskChip = taskTrigger?.querySelector(".activity-chip");
  if (taskChip) {
    taskChip.title = batch
      ? `${batch.label}批量：已完成 ${batch.done}/${batch.total}${
          batch.current ? `，当前第 ${batch.current} 集` : ""
        }`
      : "正在执行的后台任务";
  }
  $("agent-trigger")?.classList.toggle("has-activity", Boolean(agentCount));
  taskTrigger?.classList.toggle("has-activity", Boolean(taskCount || batch));
  const list = $("subtask-list");
  if (!list) return;
  const summary = `<div class="subtask-summary">
    <span>◈ <b>${agentCount}</b> 个子智能体</span>
    <span>▤ <b>${taskCount}</b> 个后台任务</span>
  </div>`;
  if (!tasks.length) {
    list.innerHTML = `${summary}<div class="viewer-empty">当前没有后台子任务。可以新建生资产、批量预演或出分镜任务。</div>`;
    return;
  }
  list.innerHTML = summary + tasks
    .map(
      (task) => `<div class="subtask-card">
        <div class="subtask-card-head">
          <span class="dot ${escapeHtml(task.status)}"></span>
          <span>${escapeHtml(task.title)}</span>
          <span class="action-status">${escapeHtml(statusText(task.status))}</span>
        </div>
        <div class="subtask-card-desc">${escapeHtml(task.desc)}</div>
        <div class="progress-wrap" style="margin-top:7px">
          <div class="progress-track"><div class="progress-fill" style="width:${Math.max(
            0,
            Math.min(100, task.percent)
          )}%"></div></div>
        </div>
        <div class="subtask-card-actions">
          <button class="mini-btn" type="button" data-subtask-open="${task.action}">打开</button>
        </div>
      </div>`
    )
    .join("");
}

function agentEpisodeKey(value) {
  return String(Number(String(value ?? "").replace(/\D/g, "") || 0));
}

function agentEpisodeLabel(value) {
  return agentEpisodeKey(value).padStart(2, "0");
}

function formatDuration(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  return total < 60
    ? `${total} 秒`
    : `${Math.floor(total / 60)} 分 ${total % 60} 秒`;
}

function formatAgentTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

function modelName(modelId) {
  if (!modelId) return "";
  return state.models.find((model) => model.id === modelId)?.name || modelId;
}

function storyboardAgentSnapshot() {
  const batch = state.run?.storyboard_batch;
  const all = episodeOptions(state.run).map(agentEpisodeKey);
  if (!batch) {
    return {
      batch: null,
      all,
      active: [],
      queued: [],
      done: [],
      failed: [],
      waveStart: Date.now(),
    };
  }
  const results = batch.results || {};
  const done = [];
  const failed = [];
  const missing = [];
  for (const episode of all) {
    const item = results[episode];
    if (item?.ok) done.push({ ...item, episode, status: "done" });
    else if (item) failed.push({ ...item, episode, status: "error" });
    else missing.push(episode);
  }
  const concurrency = Number(batch.concurrency) || 8;
  const activeCount =
    batch.status === "running" ? Math.min(concurrency, missing.length) : 0;
  const active = missing
    .slice(0, activeCount)
    .map((episode) => ({ episode, status: "running" }));
  const queued = missing
    .slice(activeCount)
    .map((episode) => ({ episode, status: "queued" }));
  const completionTimes = done
    .map((item) => Date.parse(item.generated_at))
    .filter((value) => Number.isFinite(value));
  const waveStart = completionTimes.length
    ? Math.max(...completionTimes)
    : Date.parse(batch.started_at) || Date.now();
  return { batch, all, active, queued, done, failed, waveStart };
}

function agentWaveText(snapshot) {
  if (snapshot.batch?.status !== "running") return "";
  return `本波已运行 ${formatDuration(
    (Date.now() - snapshot.waveStart) / 1000
  )}`;
}

function agentRowHtml(agent, snapshot) {
  const label = agentEpisodeLabel(agent.episode);
  const statusLabel =
    { running: "生成中", queued: "排队", done: "已完成", error: "失败" }[
      agent.status
    ] || agent.status;
  let meta = "等待并行槽位";
  if (agent.status === "running") {
    meta = `<span data-agent-elapsed>${agentWaveText(snapshot)}</span>`;
  } else if (agent.status === "done") {
    meta = `${agent.chars || 0} 字 · ${formatAgentTime(agent.generated_at)}`;
  } else if (agent.status === "error") {
    meta = agent.error || "生成失败";
  }
  const metaHtml = agent.status === "running" ? meta : escapeHtml(meta);
  return `<button class="agent-row ${agent.status}" type="button" data-agent-episode="${agent.episode}">
    <span class="agent-ep">${label}</span>
    <span class="agent-main">
      <span class="agent-row-title">
        <span>第 ${label} 集</span>
        <span class="agent-status ${agent.status}">${statusLabel}</span>
      </span>
      <span class="agent-bar"><i></i></span>
      <span class="agent-meta">${metaHtml}</span>
    </span>
    <span class="agent-meta">›</span>
  </button>`;
}

function renderAgentPopover(force = false) {
  const snapshot = storyboardAgentSnapshot();
  const signature = [
    snapshot.batch?.status || "",
    snapshot.batch?.completed || 0,
    snapshot.batch?.success || 0,
    snapshot.batch?.failed || 0,
    snapshot.active.map((item) => item.episode).join(","),
    snapshot.failed
      .map((item) => `${item.episode}:${item.error || ""}`)
      .join(","),
    snapshot.done.map((item) => `${item.episode}:${item.chars || 0}`).join(","),
  ].join("::");
  if (!force && signature === state.agentPopoverSignature) return;
  state.agentPopoverSignature = signature;
  const batch = snapshot.batch;
  const count = $("agent-popover-count");
  if (count) {
    if (!batch) count.textContent = "暂无任务";
    else if (batch.status === "running") {
      count.textContent = `${snapshot.active.length} 个运行中 · ${snapshot.done.length}/${snapshot.all.length} 完成`;
    } else {
      count.textContent = `${snapshot.done.length}/${snapshot.all.length} 完成`;
    }
  }
  const list = $("agent-popover-list");
  if (!list) return;
  let rows = snapshot.active;
  if (!rows.length) {
    rows = snapshot.failed.length
      ? snapshot.failed.slice(0, 8)
      : [...snapshot.done]
          .sort(
            (a, b) =>
              Date.parse(b.generated_at || 0) -
              Date.parse(a.generated_at || 0)
          )
          .slice(0, 8);
  }
  list.innerHTML = rows.length
    ? rows.map((agent) => agentRowHtml(agent, snapshot)).join("")
    : `<div class="viewer-empty">当前没有子智能体。</div>`;
}

function updateAgentElapsedDom() {
  const snapshot = storyboardAgentSnapshot();
  if (snapshot.batch?.status !== "running") return;
  const text = agentWaveText(snapshot);
  document.querySelectorAll("[data-agent-elapsed]").forEach((element) => {
    element.textContent = text;
  });
}

function startAgentClock() {
  if (state.agentClockTimer) return;
  state.agentClockTimer = setInterval(() => {
    const popoverOpen = !$("agent-popover").classList.contains("hidden");
    const modalOpen = !$("agent-modal").classList.contains("hidden");
    if (!popoverOpen && !modalOpen) {
      clearInterval(state.agentClockTimer);
      state.agentClockTimer = null;
      return;
    }
    updateAgentElapsedDom();
  }, 1000);
}

function stopAgentClockIfIdle() {
  const popoverOpen = !$("agent-popover").classList.contains("hidden");
  const modalOpen = !$("agent-modal").classList.contains("hidden");
  if ((popoverOpen || modalOpen) || !state.agentClockTimer) return;
  clearInterval(state.agentClockTimer);
  state.agentClockTimer = null;
}

function toggleAgentPopover() {
  const popover = $("agent-popover");
  if (popover.classList.contains("hidden")) {
    renderAgentPopover(true);
    popover.classList.remove("hidden");
    startAgentClock();
  } else {
    popover.classList.add("hidden");
    stopAgentClockIfIdle();
  }
}

function agentInfoForEpisode(episode) {
  const snapshot = storyboardAgentSnapshot();
  const key = agentEpisodeKey(episode);
  const agent =
    snapshot.active.find((item) => item.episode === key) ||
    snapshot.failed.find((item) => item.episode === key) ||
    snapshot.done.find((item) => item.episode === key) || {
      episode: key,
      status: "queued",
    };
  return { snapshot, agent };
}

function agentViewSignature(agent, snapshot) {
  return [
    state.agentEpisode || "",
    agent.status,
    agent.chars || 0,
    state.agentEpisode && state.agentEpisode in state.agentContentCache ? 1 : 0,
    state.agentMessages.filter(
      (item) => item.episode === state.agentEpisode
    ).length,
    snapshot.batch?.status || "",
  ].join("::");
}

async function loadAgentContent(episode) {
  const key = agentEpisodeKey(episode);
  if (!state.runId || state.agentLoading[key]) return;
  state.agentLoading[key] = true;
  try {
    const data = await apiJson(
      `/api/pipeline/content?id=${encodeURIComponent(
        state.runId
      )}&stage=storyboard&episode=${encodeURIComponent(agentEpisodeLabel(key))}`
    );
    state.agentContentCache[key] = data.ok ? data.content || "" : "";
  } catch {
    state.agentContentCache[key] = "";
  } finally {
    state.agentLoading[key] = false;
    if (state.agentEpisode === key) renderAgentView(true);
  }
}

function renderAgentView(force = false, scrollToBottom = false) {
  if (!state.agentEpisode) return;
  if ($("agent-modal").classList.contains("hidden")) return;
  const { snapshot, agent } = agentInfoForEpisode(state.agentEpisode);
  const label = agentEpisodeLabel(agent.episode);
  const signature = agentViewSignature(agent, snapshot);
  if (!force && signature === state.agentViewSignature) return;
  state.agentViewSignature = signature;
  const statusLabels = {
    running: "生成中",
    queued: "排队中",
    done: "已完成",
    error: "失败",
  };
  $("agent-title").textContent = `子智能体 · 第 ${label} 集`;
  $("agent-sub").textContent = `${statusLabels[agent.status] || agent.status}${
    snapshot.batch?.model ? ` · ${modelName(snapshot.batch.model)}` : ""
  }`;
  const openButton = $("agent-open-content");
  openButton.disabled = agent.status !== "done";
  openButton.textContent =
    agent.status === "done" ? "查看完整分镜" : "分镜生成后可查看";
  const parts = [];
  if (agent.status === "done") {
    parts.push(
      `<div class="agent-bubble system">第 ${label} 集分镜已完成，共 ${
        agent.chars || 0
      } 字。${agent.model ? `\n模型：${escapeHtml(modelName(agent.model))}` : ""}</div>`
    );
    if (agent.episode in state.agentContentCache) {
      const content = state.agentContentCache[agent.episode];
      parts.push(
        content
          ? `<pre class="agent-preview">${escapeHtml(content)}</pre>`
          : `<div class="agent-bubble system">暂时读不到该集分镜预览。</div>`
      );
    } else {
      parts.push(`<div class="agent-bubble system">正在读取该集分镜预览…</div>`);
      void loadAgentContent(agent.episode);
    }
  } else if (agent.status === "running") {
    parts.push(
      `<div class="agent-bubble system">第 ${label} 集正在生成分镜。\n<span data-agent-elapsed>${agentWaveText(
        snapshot
      )}</span></div>`
    );
    parts.push(
      `<div class="agent-bubble system">读取分集剧本 → 组装提示词 → 调用模型 → 写入 staging
        <div class="agent-steps">
          ${["读取分集", "组装提示词", "调用模型", "写入 staging"]
            .map(
              (step, index) =>
                `<span class="agent-step${index === 2 ? " active" : ""}">${step}</span>`
            )
            .join("")}
        </div>
      </div>`
    );
  } else if (agent.status === "error") {
    parts.push(
      `<div class="agent-bubble system">第 ${label} 集生成失败：${escapeHtml(
        agent.error || "未知错误"
      )}</div>`
    );
  } else {
    parts.push(
      `<div class="agent-bubble system">第 ${label} 集排队中，等待并行槽位。当前并行 ${
        snapshot.batch?.concurrency || 8
      } 集。</div>`
    );
  }
  for (const message of state.agentMessages.filter(
    (item) => item.episode === agent.episode
  )) {
    parts.push(
      `<div class="agent-bubble ${
        message.role === "assistant" ? "system" : "user"
      }">${escapeHtml(message.text)}</div>`
    );
  }
  const log = $("agent-log");
  log.innerHTML = parts.join("");
  log.scrollTop = scrollToBottom || agent.status !== "done" ? log.scrollHeight : 0;
}

function openAgentModal(episode) {
  state.agentEpisode = agentEpisodeKey(episode);
  state.agentViewSignature = null;
  $("agent-popover").classList.add("hidden");
  $("agent-modal").classList.remove("hidden");
  $("agent-input").value = "";
  $("agent-input").style.height = "26px";
  renderAgentView(true);
  startAgentClock();
  setTimeout(() => $("agent-input").focus(), 50);
}

function sendAgentMessage() {
  const episode = state.agentEpisode;
  const input = $("agent-input");
  const text = input.value.trim();
  if (!episode || !text) return;
  state.agentMessages.push({
    episode,
    role: "user",
    text,
    at: Date.now(),
  });
  input.value = "";
  input.style.height = "26px";
  renderAgentView(true, true);
  const command = `第 ${agentEpisodeLabel(episode)} 集：${text}`;
  if (activeProcess() || state.queueProcessing || state.chatBusy) {
    enqueueMessage(command);
  } else {
    void handleCommand(command);
  }
  toast("已发送到该集子智能体；执行结果会同步到主线");
}

function openSubtasksModal() {
  renderSubtasks();
  $("subtasks-modal").classList.remove("hidden");
}

async function handleSubtaskCreate(kind) {
  closeModal("subtasks-modal");
  if (kind === "asset") return openAssetGenerateModal();
  if (kind === "previz") return startPrevizBatch();
  if (kind === "storyboard") return startStoryboardBatch();
}

function handleSubtaskOpen(action) {
  closeModal("subtasks-modal");
  if (action === "asset") return openAssetGenerateModal();
  if (action === "previz") return openViewer("previz_all");
  if (action === "storyboard") {
    state.focusStage = "storyboard";
    return renderAll(true);
  }
  if (action === "storyboard_batch") {
    state.focusStage = "storyboard";
    return renderAll(true);
  }
  return renderAll(true);
}

// ===== 仪表盘视图 =====
// 数据只有一个来源：GET /api/dashboard?id=<run_id>。
// 算不出来的字段后端给 null，这里一律显示「—」，绝不用 0 冒充
// （「没做过」和「结果是零」在界面上是两回事，这条是 2026-11-29 定的）。
const DASH_EMPTY = "—";

// 仪表盘卡片上的图标：分镜板 / 质检勾。纯装饰，aria-hidden，不承担语义。
const DASH_ICONS = {
  board:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4.5" width="18" height="15" rx="3.4"/><path d="M3 9.6h18"/><path d="M9.4 9.6v9.9"/></svg>',
  check:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.6"/><path d="M8.2 12.3l2.7 2.7 4.9-5.4"/></svg>',
  arrow:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 16L16 8"/><path d="M9.4 8h6.6v6.6"/></svg>',
};

function dashValue(value, suffix = "") {
  if (value === null || value === undefined || value === "") return DASH_EMPTY;
  const num = Number(value);
  if (!Number.isFinite(num)) return DASH_EMPTY;
  return `${num.toLocaleString("zh-CN")}${suffix}`;
}

function dashStatusLabel(status) {
  return (
    {
      done: "已完成",
      running: "运行中",
      needs_confirmation: "待确认",
      pending: "待开始",
      error: "未通过",
    }[status] || "待开始"
  );
}

function dashNormalize(data) {
  const kpis = data.kpis || {};
  const stagesRaw = data.stages;
  const stageItems = Array.isArray(stagesRaw)
    ? stagesRaw
    : Array.isArray(stagesRaw?.items)
      ? stagesRaw.items
      : [];
  const counts = kpis.assets || data.assets || {};
  const check = data.check || data.storyboard_check || null;
  // 后端 36e72b1 起 stages 是数组（每项带 status）。分类计数缺字段时
  // 直接按同一份 items 数出来，不猜、不写死。
  const countStatus = (status) =>
    stageItems.filter((item) => item.status === status).length;
  return {
    drama: data.drama || "",
    style: data.style || "",
    episode: data.selected_episode || "",
    updatedAt: data.updated_at || "",
    episodes: kpis.episodes,
    assetsTotal: kpis.assets_total ?? counts.total,
    assets: {
      人物: counts["人物"] ?? counts.characters,
      场景: counts["场景"] ?? counts.locations,
      道具: counts["道具"] ?? counts.items,
    },
    membersTotal: kpis.members_total,
    membersOnline: kpis.members_online,
    storyboard: data.storyboard || null,
    check: check && {
      episode: check.episode,
      checked: check.checked !== false && (check.issues !== null || check.problems !== null || check.checked === true),
      problems: check.problems ?? check.issues,
      segs: check.segs ?? check.segments,
      shots: check.shots,
      lines: check.lines,
    },
    stages: {
      total: kpis.stages_total ?? stagesRaw?.total,
      done: kpis.stages_done ?? stagesRaw?.done,
      needsConfirmation:
        stagesRaw?.needs_confirmation ??
        (stageItems.length ? countStatus("needs_confirmation") : null),
      pending:
        stagesRaw?.pending ?? (stageItems.length ? countStatus("pending") : null),
      items: stageItems,
    },
    projects: Array.isArray(data.projects) ? data.projects : [],
    activity: Array.isArray(data.activity) ? data.activity : [],
  };
}

function renderDashboard(model) {
  const greeting = $("dash-greeting");
  const subtitle = $("dash-subtitle");
  if (!greeting || !subtitle) return;
  if (!model) {
    greeting.textContent = "仪表盘";
    subtitle.textContent = "还没有选中剧集。先在上方选一部剧，或拖入剧本新建。";
    $("dash-kpis").innerHTML = `<div class="dash-empty">还没有项目。</div>`;
    $("dash-cards").innerHTML = "";
    $("dash-activity").innerHTML = "";
    $("dash-side").innerHTML = "";
    $("dash-chips").innerHTML = "";
    return;
  }
  const hour = new Date().getHours();
  const when = hour < 6 ? "凌晨好" : hour < 12 ? "上午好" : hour < 18 ? "下午好" : "晚上好";
  const name = state.account?.display_name || "";
  greeting.textContent = name ? `${when}，${name}` : when;

  const bits = [`《${model.drama}》`];
  if (model.style) bits.push(model.style);
  if (model.episode) bits.push(`第 ${model.episode} 集`);
  subtitle.textContent = bits.join(" · ");

  const sb = model.storyboard;
  const sbDone = sb?.completed ?? null;
  const sbTotal = sb?.total ?? null;
  const sbFailed = sb?.failed ?? null;
  const check = model.check;
  const stageInfo = model.stages;

  const chips = [
    `<button class="dash-chip" type="button" data-dash-action="visibility">设为私密</button>`,
    `<button class="dash-chip" type="button" data-dash-action="invite">邀请成员</button>`,
    `<button class="dash-chip" type="button" data-dash-action="add">添加项目</button>`,
    `<button class="dash-chip" type="button" data-dash-action="style">切换风格</button>`,
  ].join("");
  $("dash-chips").innerHTML = chips;

  $("dash-kpis").innerHTML = `
    <div class="dash-kpi">
      <div class="k-label">全剧集数</div>
      <div class="k-value">${dashValue(model.episodes, " 集")}</div>
      <div class="k-sub">${model.episode ? `当前第 ${escapeHtml(model.episode)} 集` : "总集数"}</div>
    </div>
    <div class="dash-kpi">
      <div class="k-label">资产总数</div>
      <div class="k-value">${dashValue(model.assetsTotal, " 项")}</div>
      <div class="k-sub">人物 ${dashValue(model.assets.人物)} · 场景 ${dashValue(model.assets.场景)} · 道具 ${dashValue(model.assets.道具)}</div>
    </div>
    <div class="dash-kpi">
      <div class="k-label">团队成员</div>
      <div class="k-value">${dashValue(model.membersTotal, " 人")}</div>
      <div class="k-sub">${dashValue(model.membersOnline)} 人在线</div>
    </div>`;

  const sbPercent =
    Number.isFinite(sbDone) && Number.isFinite(sbTotal) && sbTotal > 0
      ? Math.round((sbDone / sbTotal) * 100)
      : null;
  const updatedLabel =
    typeof model.updatedAt === "string" && model.updatedAt.includes("T")
      ? `${model.updatedAt.slice(5, 10)} 更新`
      : "";
  $("dash-cards").innerHTML = `
    <article class="dash-card dash-card-green">
      <span class="c-icon">${DASH_ICONS.board}</span>
      <span class="c-more">${DASH_ICONS.arrow}</span>
      <div class="c-title">出分镜</div>
      <div class="c-big">${dashValue(sbDone)}<small>/ ${dashValue(sbTotal)} 集</small></div>
      <div class="c-bar"><i style="width:${sbPercent === null ? 0 : sbPercent}%"></i></div>
      <div class="c-foot"><span>${
        sbFailed === null || sbFailed === undefined
          ? "失败数：—"
          : sbFailed === 0
            ? "全部完成 · 0 集失败"
            : `${sbFailed} 集失败，需要重跑`
      }</span>${updatedLabel ? `<span>${updatedLabel}</span>` : ""}</div>
    </article>
    <article class="dash-card dash-card-warm">
      <span class="c-icon">${DASH_ICONS.check}</span>
      <span class="c-more">${DASH_ICONS.arrow}</span>
      <div class="c-title">${check?.episode ? `第 ${escapeHtml(check.episode)} 集分镜质检` : "分镜质检"}</div>
      <div class="c-big">${check?.problems === null || check?.problems === undefined ? DASH_EMPTY : check.problems}<small>${check?.checked ? "处问题" : ""}</small></div>
      <div class="c-foot"><span>${
        !check?.checked
          ? "还没做过质检"
          : `段 ${dashValue(check.segs)} · 镜头 ${dashValue(check.shots)} · 台词 ${dashValue(check.lines)}`
      }</span>${updatedLabel ? `<span>${updatedLabel}</span>` : ""}</div>
    </article>`;

  const stageRows = (stageInfo.items || []).slice(0, 8);
  const stageLines = stageRows.length
    ? stageRows
        .map(
          (item) => `<div class="dash-row">
            <span class="r-main"><b>${escapeHtml(item.label || item.key || "")}</b></span>
            <span class="r-tag">${dashStatusLabel(item.status)}</span>
          </div>`
        )
        .join("")
    : `<div class="dash-empty">这个项目还没有工序记录。</div>`;

  // 「最近动态」只放工序 / 系统 / 人工确认事件；聊天问答留在对话页。
  // 上一版的兜底（非聊天不足 2 条就整批回退）会把 ping/pong 放上首页，
  // 已去掉：宁可这块少几条，也不当聊天记录墙。
  const chatKinds = new Set(["chat", ""]);
  const activity = (model.activity || [])
    .filter((item) => !chatKinds.has(String(item.kind ?? "").trim()))
    .slice(-6)
    .reverse();
  const activityHtml = activity.length
    ? activity
        .map((item) => {
          const at = String(item.at || "");
          const time = at.includes("T") ? at.split("T")[1].slice(0, 5) : at.slice(-5);
          // 日志原文可能有几千字（寒霜落库预检那种），一行就把列表撑爆。
          // 列表只给 60 字，全文放 title，鼠标停一下就能看。
          const full = String(item.text || "");
          const short = full.length > 60 ? `${full.slice(0, 60)}…` : full;
          return `<div class="a-row" title="${escapeHtml(full)}"><span class="a-time">${escapeHtml(
            time
          )}</span><span class="a-text">${escapeHtml(short)}</span></div>`;
        })
        .join("")
    : `<div class="dash-empty">本轮还没有新的工序动态</div>`;

  $("dash-activity").innerHTML = `<div class="dash-panel dash-activity-block">
      <h3>最近动态</h3>
      <div class="dash-activity">${activityHtml}</div>
    </div>`;

  const teamMembers = Array.isArray(state.team?.members) ? state.team.members : [];
  const avatarChar = (name) => {
    const chars = Array.from(String(name || "?").trim());
    return escapeHtml((chars[0] || "?").toUpperCase());
  };
  const teamHtml = teamMembers.length
    ? teamMembers
        .slice(0, 6)
        .map(
          (member, idx) => `<div class="dash-person">
            <span class="dash-avatar av-${idx % 4}" aria-hidden="true">${avatarChar(member.display_name)}</span>
            <span class="p-main"><b>${escapeHtml(member.display_name || "")}</b><small>${escapeHtml(
              member.role_label || ""
            )}</small></span>
            <span class="p-state${member.online ? " is-online" : ""}">${member.online ? "在线" : "离线"}</span>
          </div>`
        )
        .join("")
    : `<div class="dash-empty">还没有成员。</div>`;

  const others = (model.projects || [])
    .filter((project) => project.id && project.id !== (state.run?.project_id || ""))
    .slice(0, 4);
  const othersHtml = others.length
    ? others
        .map(
          (project) => `<div class="dash-row">
            <span class="r-main"><b>${escapeHtml(project.short || project.name || "")}</b></span>
            <span class="r-tag">${escapeHtml(
              project.visibility === "private" ? "私密" : "团队"
            )}</span>
          </div>`
        )
        .join("")
    : "";

  const epLabel = model.episode ? `第 ${escapeHtml(model.episode)} 集` : "";
  $("dash-side").innerHTML = `
    <div class="dash-panel dash-members">
      <div class="p-head">
        <h3>项目成员</h3>
        <span class="p-count">${dashValue(model.membersOnline)} 人在线</span>
      </div>
      ${teamHtml}
      <button class="dash-invite" type="button" data-dash-action="invite">＋ 邀请成员进这部剧</button>
      <div class="dash-minis">
        <div class="dash-mini"><small>资产库</small><b>${dashValue(model.assetsTotal)}<i>项</i></b></div>
        <div class="dash-mini"><small>${epLabel ? `${epLabel}分镜` : "本集分镜"}</small><b>${dashValue(
          check?.segs
        )}<i>段</i></b></div>
      </div>
    </div>
    <div class="dash-panel">
      <h3>工序进度</h3>
      <div class="dash-row"><span class="r-main"><b>${dashValue(stageInfo.done)} / ${dashValue(
        stageInfo.total
      )}</b><small>已完成 · 待确认 ${dashValue(stageInfo.needsConfirmation)} · 待开始 ${dashValue(
        stageInfo.pending
      )}</small></span></div>
      ${stageLines}
    </div>
    ${othersHtml ? `<div class="dash-panel"><h3>其它剧目</h3>${othersHtml}</div>` : ""}`;

}

async function loadDashboard() {
  if (!state.runId) {
    renderDashboard(null);
    return;
  }
  try {
    const data = await apiJson(
      `/api/dashboard?id=${encodeURIComponent(state.runId)}`
    );
    if (!data?.ok) throw new Error(data?.error || "仪表盘读取失败");
    // 成员数由后端聚合；没给就用团队摘要兜底，仍然显示真实值
    if (data.kpis && data.kpis.members_total == null) {
      if (!Array.isArray(state.team?.members)) await loadTeam();
      const members = Array.isArray(state.team?.members) ? state.team.members : [];
      data.kpis = data.kpis || {};
      data.kpis.members_total = members.length;
      data.kpis.members_online = members.filter((m) => m.online).length;
    }
    if (!Array.isArray(data.projects)) {
      try {
        const projects = await apiJson("/api/projects");
        data.projects = projects.items || [];
      } catch {}
    }
    renderDashboard(dashNormalize(data));
  } catch (error) {
    const subtitle = $("dash-subtitle");
    if (subtitle) subtitle.textContent = `仪表盘读取失败：${error.message}`;
    $("dash-kpis").innerHTML = `<div class="dash-empty">读取失败，稍后重试。</div>`;
    $("dash-cards").innerHTML = "";
    $("dash-activity").innerHTML = "";
    $("dash-side").innerHTML = "";
  }
}

function setView(view, persist = true) {
  const target = view === "workflow" ? "workflow" : "dashboard";
  state.view = target;
  const dash = $("dashboard-view");
  const log = $("chat-log");
  const tabDash = $("view-tab-dashboard");
  const tabFlow = $("view-tab-workflow");
  if (dash) dash.classList.toggle("hidden", target !== "dashboard");
  if (log) log.classList.toggle("hidden", target === "dashboard");
  if (tabDash) {
    tabDash.classList.toggle("is-active", target === "dashboard");
    tabDash.setAttribute("aria-selected", String(target === "dashboard"));
  }
  if (tabFlow) {
    tabFlow.classList.toggle("is-active", target === "workflow");
    tabFlow.setAttribute("aria-selected", String(target === "workflow"));
  }
  if (persist) {
    try {
      localStorage.setItem("workbench-view", target);
    } catch {}
  }
  if (target === "dashboard") void loadDashboard();
  else {
    syncComposerOffset();
    renderChat(false);
  }
}

// ===== 顶栏轻量搜索（项目 / 成员 / 工序） =====
// 只搜前端已经加载的数据，不新建接口，不做全文检索。
function topSearchItems(query) {
  const needle = String(query || "").trim().toLowerCase();
  if (!needle) return [];
  const out = [];
  for (const run of state.runs || []) {
    const text = `${run.drama || ""} ${styleLabel(run)} ${run.status || ""}`.toLowerCase();
    if (text.includes(needle)) {
      out.push({ kind: "project", id: run.id, label: run.drama || "未命名", meta: "项目" });
    }
  }
  for (const member of state.team?.members || []) {
    const text = `${member.display_name || ""} ${member.username || ""} ${member.role_label || ""}`.toLowerCase();
    if (text.includes(needle)) {
      out.push({
        kind: "member",
        id: member.user_id,
        label: member.display_name || member.username || "成员",
        meta: member.online ? "在线成员" : "成员",
      });
    }
  }
  for (const stage of STAGES) {
    if (`${stage.label || ""} ${stage.id}`.toLowerCase().includes(needle)) {
      out.push({ kind: "stage", id: stage.id, label: stage.label, meta: "工序" });
    }
  }
  return out.slice(0, 12);
}

function renderTopSearch(query) {
  const box = $("global-search-results");
  if (!box) return;
  const items = topSearchItems(query);
  if (!String(query || "").trim()) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = items.length
    ? items
        .map(
          (item, index) => `<button class="global-search-result${index === 0 ? " is-selected" : ""}" type="button"
            data-search-kind="${item.kind}" data-search-id="${escapeHtml(item.id)}" role="option">
            <b>${escapeHtml(item.label)}</b><small>${escapeHtml(item.meta)}</small>
          </button>`
        )
        .join("")
    : `<div class="global-search-empty">没有匹配结果</div>`;
}

function activateTopSearch(kind, id) {
  if (kind === "project") {
    void loadRun(id);
  } else if (kind === "stage") {
    state.focusStage = id;
    setView("workflow");
    renderHeader();
    renderSidebar();
    renderChat(true);
  } else if (kind === "member") {
    void openProjectInvite();
  }
  const input = $("global-search-input");
  if (input) input.value = "";
  document.querySelector(".global-search")?.classList.remove("is-open");
  renderTopSearch("");
}

function dashboardSignature() {
  const run = state.run;
  if (!run) return "";
  const stages = run.stages || {};
  const manual = run.manual_stages || {};
  const keys = Object.keys(stages).sort().concat(Object.keys(manual).sort());
  const parts = keys.map(
    (key) => `${key}:${(stages[key] || {}).status || (manual[key] || {}).status || ""}`
  );
  return `${run.updated_at || ""}|${run.selected_episode || ""}|${parts.join(",")}`;
}

function renderAll(forceScroll = false) {
  renderRunSelect();
  renderHeader();
  renderSidebar();
  renderChat(forceScroll);
  updateComposer();
  syncComposerOffset();
  syncBatchPolling();
  syncAssetPolling();
  syncHanshuangImportPolling();
  renderSubtasks();
  if (!$("agent-popover").classList.contains("hidden")) renderAgentPopover();
  if (!$("agent-modal").classList.contains("hidden")) renderAgentView();
  state.lastRenderSignature = renderSignature();
  // 仪表盘开着时，换剧 / 工序状态一变就同步一次数字。
  // 用「上次渲染时记住的签名」比对，所以换剧后的第一次 renderAll 也会命中。
  const dashSig = dashboardSignature();
  if (state.view === "dashboard" && dashSig !== state.lastDashSignature) {
    state.lastDashSignature = dashSig;
    void loadDashboard();
  }
}

// 「下一步」卡片是 sticky 的，底边要刚好落在输入框上方。
// chat-log 底部本来就留了 124/136px 给输入框，所以常态下不需要额外偏移；
// 只有输入框长得比那段留白还高（返修条、多行、手机端）才补差值。
function syncComposerOffset() {
  const composer = document.querySelector(".composer");
  const log = $("chat-log");
  if (!composer || !log) return;
  const reserved = parseFloat(getComputedStyle(log).paddingBottom) || 0;
  const offset = Math.max(0, Math.round(composer.offsetHeight + 16 - reserved));
  const value = `${offset}px`;
  // 仪表盘是独立滚动区，输入条压不到它（它是 absolute 盖在 .chat 上），
  // 所以按输入条实测高度给它留白；输入框多行变高时会跟着更新。
  // 这一句必须放在提前 return 之前，否则高度没变时永远不会写。
  document.documentElement.style.setProperty(
    "--dash-composer-space",
    `${Math.round(composer.offsetHeight + 32)}px`
  );
  if (state.composerOffset === value) return;
  state.composerOffset = value;
  document.documentElement.style.setProperty("--composer-offset", value);
}

function syncHanshuangImportPolling() {
  const imports = state.run?.hanshuang_asset_imports || {};
  const running =
    state.hanshuangAssetActiveRegions.size > 0 ||
    Object.values(imports).some((item) => item?.status === "running");
  if (running && !state.hanshuangAssetImportTimer) {
    state.hanshuangAssetImportTimer = setInterval(async () => {
      if (!state.runId) return;
      try {
        const before = state.lastRenderSignature;
        const data = await apiJson(
          `/api/pipeline/state?id=${encodeURIComponent(state.runId)}`
        );
        if (!data.ok || !data.state) return;
        state.run = data.state;
        updateSummaryFromRun();
        if (renderSignature() !== before) renderAll(false);
      } catch {}
    }, 1800);
  } else if (!running && state.hanshuangAssetImportTimer) {
    clearInterval(state.hanshuangAssetImportTimer);
    state.hanshuangAssetImportTimer = null;
  }
}

function syncBatchPolling() {
  const previzRunning = state.run?.previz_batch?.status === "running";
  const storyboardRunning = state.run?.storyboard_batch?.status === "running";
  const running = Boolean(state.runId) && (previzRunning || storyboardRunning);
  if (running && !state.batchTimer) {
    state.batchTimer = setInterval(async () => {
      if (!state.runId) return;
      try {
        const before = state.lastRenderSignature;
        let full = null;
        if (state.run?.storyboard_batch?.status === "running") {
          const batch = await apiJson(
            `/api/pipeline/storyboard_batch?id=${encodeURIComponent(state.runId)}`
          );
          if (!batch.ok) return;
          state.run.storyboard_batch = batch.batch || {};
          if (batch.batch?.status !== "running") {
            full = await apiJson(
              `/api/pipeline/state?id=${encodeURIComponent(state.runId)}`
            );
          }
        }
        if (state.run?.previz_batch?.status === "running" || full) {
          const data =
            full ||
            (await apiJson(
              `/api/pipeline/state?id=${encodeURIComponent(state.runId)}`
            ));
          if (!data.ok) return;
          state.run = preserveLiveStoryboardBatch(data.state);
        }
        updateSummaryFromRun();
        const pendingRetry = state.pendingStoryboardRetry;
        if (
          pendingRetry?.runId === state.runId &&
          pendingRetry.episodes.length &&
          state.run?.storyboard_batch?.status === "needs_confirmation"
        ) {
          state.pendingStoryboardRetry = null;
          window.setTimeout(
            () => void runQueuedStoryboardRetry(pendingRetry),
            400
          );
        }
        if (renderSignature() !== before) renderAll(false);
      } catch {}
    }, 2000);
  } else if (!running && state.batchTimer) {
    clearInterval(state.batchTimer);
    state.batchTimer = null;
  }
}

function updateComposer() {
  const input = $("chat-input");
  const process = activeProcess();
  const queueCount = state.messageQueue.length;
  input.placeholder = state.repairTarget
    ? `描述要怎么改「${state.repairTarget.name}」…`
    : queueCount
      ? `工序执行中，${queueCount} 条排队；继续输入会继续排队…`
      : process || state.chatBusy
        ? "工序执行中，执行类指令会自动排队…"
      : state.run
        ? "输入指令，或直接问进度 / 预演结果…"
        : "先添加项目，再输入指令…";
  $("send").disabled = !state.run || Boolean(state.repairBusy);
}

function updateSummaryFromRun() {
  if (!state.run) return;
  const item = state.runs.find((run) => run.id === state.run.id);
  if (!item) {
    state.runs.unshift({
      id: state.run.id,
      drama: state.run.drama,
      style: state.run.style,
      style_dir: state.run.style_dir,
      updated_at: state.run.updated_at,
      selected_episode: state.run.selected_episode,
      stage_status: Object.fromEntries(STAGES.map((stage) => [stage.id, stageStatus(stage.id)])),
    });
    return;
  }
  item.drama = state.run.drama;
  item.updated_at = state.run.updated_at;
  item.selected_episode = state.run.selected_episode;
  item.stage_status = Object.fromEntries(STAGES.map((stage) => [stage.id, stageStatus(stage.id)]));
}

async function loadModels() {
  try {
    const [data, registry] = await Promise.all([
      apiJson("/api/agent/models"),
      apiJson("/api/agent/models/manage").catch(() => ({ items: [] })),
    ]);
    state.models = data.items || [];
    state.modelRecords = registry.items || [];
    state.modelStatuses = Object.fromEntries(
      state.modelRecords.map((item) => [item.id, item])
    );
    renderModels();
  } catch (error) {
    toast(`模型列表读取失败：${error.message}`);
  }
}

function modelStatusLabel(record) {
  return {
    online: "在线",
    reachable: "可达",
    auth: "鉴权失败",
    offline: "离线",
    unknown: "未检测",
  }[record?.status] || record?.status_text || "未检测";
}

async function refreshModelRegistry() {
  const data = await apiJson("/api/agent/models/manage");
  state.modelRecords = data.items || [];
  state.modelStatuses = Object.fromEntries(
    state.modelRecords.map((item) => [item.id, item])
  );
  renderModels();
  renderModelApiList();
}

function renderModelApiList() {
  const list = $("model-api-list");
  if (!list) return;
  list.innerHTML = (state.modelRecords || [])
    .map(
      (item) => `<div class="model-api-row" data-model-row="${escapeHtml(item.id)}">
        <span class="model-status-dot ${escapeHtml(item.status || "unknown")}" title="${escapeHtml(
          item.status_text || "未检测"
        )}"></span>
        <div class="model-api-row-main">
          <div class="model-api-row-title">
            <b>${escapeHtml(item.name || item.id)}</b>
            <span>${escapeHtml(modelStatusLabel(item))}</span>
          </div>
          <code>${escapeHtml(item.id)}</code>
          <small>${escapeHtml(item.url || "")}</small>
        </div>
        <div class="model-api-row-actions">
          <button class="mini-btn" type="button" data-model-api-check="${escapeHtml(
            item.id
          )}">检测</button>
          <button class="mini-btn" type="button" data-model-api-edit="${escapeHtml(
            item.id
          )}">编辑</button>
        </div>
      </div>`
    )
    .join("");
}

async function openModelApiModal() {
  try {
    await refreshModelRegistry();
    $("model-api-status").textContent = "";
    $("model-api-modal").classList.remove("hidden");
  } catch (error) {
    toast(`模型 API 管理读取失败：${error.message}`);
  }
}

async function saveModelApi() {
  const payload = {
    id: $("model-api-id").value.trim(),
    name: $("model-api-name").value.trim(),
    url: $("model-api-url").value.trim(),
    api_key: $("model-api-key").value.trim(),
    vendor: $("model-api-vendor").value.trim(),
    supports_tool_call: $("model-api-tools").checked,
  };
  const button = $("model-api-save");
  button.disabled = true;
  $("model-api-status").textContent = "保存中…";
  try {
    const data = await apiJson("/api/agent/models/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!data.ok) throw new Error(data.error || "保存失败");
    $("model-api-key").value = "";
    $("model-api-status").textContent = "已保存";
    await loadModels();
    await refreshModelRegistry();
    toast(`API 已保存：${data.model.name}`);
  } catch (error) {
    $("model-api-status").textContent = `失败：${error.message}`;
    toast(`API 保存失败：${error.message}`);
  } finally {
    button.disabled = false;
  }
}

async function checkModelApi(modelId = null) {
  const label = modelId || "全部模型";
  $("model-api-status").textContent = `检测中：${label}…`;
  try {
    const data = await apiJson("/api/agent/models/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(modelId ? { id: modelId } : {}),
    });
    if (!data.ok) throw new Error(data.error || "检测失败");
    await refreshModelRegistry();
    $("model-api-status").textContent = "检测完成";
  } catch (error) {
    $("model-api-status").textContent = `检测失败：${error.message}`;
  }
}

function fillModelApiForm(modelId) {
  const item = (state.modelRecords || []).find((entry) => entry.id === modelId);
  if (!item) return;
  $("model-api-id").value = item.id || "";
  $("model-api-name").value = item.name || "";
  $("model-api-url").value = item.url || "";
  $("model-api-key").value = "";
  $("model-api-vendor").value = item.vendor || "";
  $("model-api-tools").checked = item.supportsToolCall !== false;
  $("model-api-name").focus();
}

async function loadBlueprint() {
  try {
    const data = await apiJson("/api/pipeline/blueprint");
    if (!data.ok) throw new Error(data.error || "蓝图读取失败");
    BLUEPRINT = {
      groups: data.groups || [],
      deliverables: data.deliverables || [],
    };
    rebuildStageIndex();
    renderAll();
  } catch (error) {
    toast(`工作流蓝图读取失败，使用内置工序：${error.message}`);
  }
}

// run 列表按项目权限过滤（契约：/api/projects 每项带 my_role/owner/members，
// /api/pipeline/runs 每项带 project_id；两者在后端 M1 已落地）。
async function loadRuns(preferredId = null) {
  try {
    // 项目级协同（M1 契约第 2 条）：run 列表按项目归属过滤，
    // 每项带 owner_id / my_role / members[]（含在线状态）。
    // 后端落地前接口缺字段时优雅降级：按旧结构渲染，不炸。
    let runs = [];
    let projectsById = {};
    try {
      const projects = await apiJson("/api/projects");
      for (const item of projects.items || []) {
        if (item?.id) projectsById[item.id] = item;
      }
    } catch {}
    const data = await apiJson("/api/pipeline/runs");
    runs = (data.items || []).filter((run) => {
      const projectId = String(run.project_id || "");
      if (!projectId) return true; // 未关联的历史 run：后端闸负责，前端放行
      return Boolean(projectsById[projectId]);
    });
    for (const run of runs) {
      const project = projectsById[String(run.project_id || "")];
      if (project) {
        run.my_role = project.my_role || "";
        run.owner_id = project.owner_id || "";
        run.visibility = project.visibility || "";
        run.members = Array.isArray(project.members) ? project.members : [];
      }
    }
    state.runs = runs;
    const remembered = localStorage.getItem("pipeline-run");
    const target =
      preferredId ||
      (state.runId && state.runs.some((run) => run.id === state.runId) ? state.runId : null) ||
      (remembered && state.runs.some((run) => run.id === remembered) ? remembered : null) ||
      state.runs[0]?.id;
    if (target) {
      await loadRun(target);
    } else {
      state.runId = null;
      state.run = null;
      state.focusStage = null;
      state.assetPhotoshopSessions = {};
      state.photoshopMissTicks = {};
      state.photoshopSeenRunning = {};
      stopPhotoshopPolling();
      renderAll();
      if (state.viewer.open) renderViewerEmpty("添加项目后显示文件。");
    }
  } catch (error) {
    $("step-list").innerHTML = `<div class="error">读取失败：${escapeHtml(error.message)}</div>`;
  }
}

async function loadWorkspaceData() {
  await loadBlueprint();
  await Promise.all([loadModels(), loadKnowledgeStats()]);
  await loadRuns();
}

async function loadRun(runId) {
  const data = await apiJson(`/api/pipeline/state?id=${encodeURIComponent(runId)}`);
  if (!data.ok) throw new Error(data.error || "流水线不存在");
  state.runId = runId;
  state.run = data.state;
  // 执行器结果是按工序缓存的，换项目必须清掉，否则会看到上一个项目的报告
  state.executorResults = {};
  state.executorBusy = null;
  state.assetPhotoshopSessions = {};
  state.photoshopMissTicks = {};
  state.photoshopSeenRunning = {};
  stopPhotoshopPolling();
  if (state.pendingStoryboardRetry?.runId !== runId) {
    state.pendingStoryboardRetry = null;
  }
  state.focusStage = null;
  restoreMessageQueue(runId);
  state.repairTarget = null;
  renderRepairChip();
  try {
    localStorage.setItem("pipeline-run", runId);
  } catch {}
  const running = applicableStages().find((stage) => stageStatus(stage.id) === "running");
  state.progress = null;
  state.external = null;
  if (running) {
    const started = Date.parse(state.run.stages?.[running.id]?.updated_at || "");
    state.external = {
      stage: running.id,
      started: Number.isNaN(started) ? Date.now() : started,
      external: true,
    };
    startBusyTimer();
  } else {
    stopBusyTimer();
  }
  updateSummaryFromRun();
  renderAll(true);
  if (state.viewer.open) loadViewerScope(state.viewer.scope);
  void sendPresence();
}

function startBusyTimer() {
  stopBusyTimer();
  state.busyTimer = setInterval(() => {
    const process = activeProcess();
    if (!process) return;
    const seconds = Math.max(0, Math.round((Date.now() - process.started) / 1000));
    const el = document.querySelector("[data-busy-elapsed]");
    if (el) {
      el.textContent = `已运行 ${formatDuration(seconds)}`;
    }
    document.querySelectorAll("[data-asset-elapsed]").forEach((element) => {
      const started = Date.parse(element.dataset.assetStart || "");
      if (!Number.isNaN(started)) {
        element.textContent = `本批已运行 ${formatDuration((Date.now() - started) / 1000)}`;
      }
    });
    if (seconds >= 3) updateFallbackProgress();
  }, 1000);
  startProgressPolling();
}

function stopBusyTimer() {
  if (state.busyTimer) clearInterval(state.busyTimer);
  state.busyTimer = null;
  stopProgressPolling();
  state.progress = null;
}

function startProgressPolling() {
  stopProgressPolling();
  const poll = async () => {
    const process = activeProcess();
    if (!state.runId || !process) return;
    try {
      const data = await apiJson(
        `/api/pipeline/progress?id=${encodeURIComponent(state.runId)}`
      );
      if (data.ok && data.progress && data.progress.stage === process.stage) {
        state.progress = data.progress;
        updateProgressDom();
      }
      if (process.external) {
        const stateData = await apiJson(
          `/api/pipeline/state?id=${encodeURIComponent(state.runId)}`
        );
        if (!stateData.ok) return;
        const status = stateData.state?.stages?.[process.stage]?.status;
        if (status && status !== "running") {
          state.run = stateData.state;
          state.external = null;
          updateSummaryFromRun();
          stopBusyTimer();
          renderAll(true);
        }
      }
    } catch {}
  };
  poll();
  state.progressTimer = setInterval(poll, 1200);
}

function stopProgressPolling() {
  if (state.progressTimer) clearInterval(state.progressTimer);
  state.progressTimer = null;
}

function updateProgressDom() {
  const process = activeProcess();
  if (!process || !state.progress) return;
  const progress = state.progress;
  const percent = Math.max(0, Math.min(100, Number(progress.percent) || 0));
  const percentEl = document.querySelector("[data-progress-percent]");
  const messageEl = document.querySelector("[data-progress-message]");
  const fillEl = document.querySelector("[data-progress-fill]");
  const trackEl = fillEl?.closest(".progress-track");
  if (percentEl) percentEl.textContent = String(percent);
  if (messageEl) messageEl.textContent = progress.message || "";
  if (fillEl) fillEl.style.width = `${percent}%`;
  if (trackEl) trackEl.classList.remove("indeterminate");
}

function updateFallbackProgress() {
  const process = activeProcess();
  if (!process || state.progress) return;
  const isModel = process.stage === "assets" || process.stage === "storyboard";
  const messageEl = document.querySelector("[data-progress-message]");
  if (messageEl) {
    messageEl.textContent = isModel
      ? "正在等待模型返回…"
      : "正在处理…";
  }
}

async function runStage(stage, options = {}) {
  if (!state.runId) return false;
  if (stage === "previz") {
    const prerequisite = previzPrerequisite();
    if (!prerequisite.ok) {
      toast(prerequisite.message);
      return false;
    }
  }
  const process = activeProcess();
  const allowedParallel =
    process?.stage === "asset_gen" &&
    (stage === "storyboard" || stage === "previz");
  if (process && !allowedParallel) return false;
  if (stage === "previz" && state.run?.previz_batch?.status === "running") {
    toast("批量白膜预演正在运行，完成后统一确认");
    return false;
  }
  state.focusStage = null;
  state.progress = null;
  state.busy = { stage, started: Date.now() };
  renderAll();
  startBusyTimer();
  let ok = false;
  try {
    const data = await apiJson("/api/pipeline/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        stage,
        apply: Boolean(options.apply),
        episode: options.episode || selectedEpisode(state.run),
        model: state.model,
        preserve_assets: options.preserveAssets || "none",
      }),
    });
    if (data.state) {
      state.run = data.state;
      updateSummaryFromRun();
    }
    ok = Boolean(data.ok);
    if (!ok) toast(data.error || "执行未完成");
  } catch (error) {
    toast(`执行失败：${error.message}`);
  } finally {
    state.busy = null;
    stopBusyTimer();
    renderAll(true);
  }
  if (ok) await autoAdvance(stage, options);
  return ok;
}

function openAssetRerunModal() {
  const inputs = [...document.querySelectorAll('input[name="asset-preserve-mode"]')];
  const preferred = inputs.find((input) => input.value === "protagonists");
  if (preferred) preferred.checked = true;
  renderAssetRerunOptions();
  $("asset-rerun-modal").classList.remove("hidden");
}

function renderAssetRerunOptions() {
  for (const option of document.querySelectorAll(".asset-rerun-option")) {
    option.classList.toggle("selected", Boolean(option.querySelector("input")?.checked));
  }
}

function assetHistoryKey(item) {
  return [item.archive_id, item.entity_type, item.name, item.archive_rel].join("|");
}

function filteredAssetHistory() {
  const version = $("asset-history-version").value;
  const type = $("asset-history-type").value;
  const search = $("asset-history-search").value.trim().toLowerCase();
  return (state.assetHistoryItems || []).filter((item) =>
    (version === "all" || item.archive_id === version) &&
    (type === "all" || item.entity_type === type) &&
    (!search || item.name.toLowerCase().includes(search))
  );
}

function renderAssetHistory() {
  const items = filteredAssetHistory();
  const labels = { character: "人物", location: "场景", item: "道具" };
  const selected = state.assetHistorySelected.size;
  $("asset-history-summary").textContent = `筛选 ${items.length} / 共 ${state.assetHistoryItems.length} 个历史资产 · ${state.assetHistoryArchives.length} 个版本`;
  $("asset-history-selected").textContent = `已选 ${selected} 个`;
  $("asset-history-restore").disabled = !selected;
  $("asset-history-restore-generate").disabled = !selected;
  $("asset-history-list").innerHTML = items.length
    ? items.map((item) => {
        const key = assetHistoryKey(item);
        const image = `/api/asset_gen/archive_image?id=${encodeURIComponent(state.runId)}&archive_id=${encodeURIComponent(item.archive_id)}&path=${encodeURIComponent(item.archive_rel)}&thumb=1`;
        const time = item.archived_at ? new Date(item.archived_at).toLocaleString("zh-CN") : item.archive_id;
        return `<label class="asset-history-item${state.assetHistorySelected.has(key) ? " selected" : ""}">
          <input type="checkbox" data-asset-history-key="${escapeHtml(key)}"${state.assetHistorySelected.has(key) ? " checked" : ""}>
          <img loading="lazy" src="${image}" alt="">
          <span class="asset-history-item-body"><b title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</b><small>${labels[item.entity_type] || item.entity_type} · ${escapeHtml(time)}</small><small>版本 ${escapeHtml(item.archive_id)}</small></span>
        </label>`;
      }).join("")
    : '<div class="viewer-empty">当前筛选下没有历史资产。</div>';
}

async function openAssetHistoryModal() {
  if (!state.runId) return toast("先打开项目");
  state.assetHistoryItems = [];
  state.assetHistoryArchives = [];
  state.assetHistorySelected.clear();
  $("asset-history-modal").classList.remove("hidden");
  $("asset-history-list").innerHTML = '<div class="viewer-empty">正在读取历史归档…</div>';
  try {
    const data = await apiJson(`/api/asset_gen/archive_library?id=${encodeURIComponent(state.runId)}`);
    if (!data.ok) throw new Error(data.error || "历史归档读取失败");
    state.assetHistoryItems = data.items || [];
    state.assetHistoryArchives = data.archives || [];
    $("asset-history-version").innerHTML = '<option value="all">全部归档版本</option>' +
      state.assetHistoryArchives.map((item) => `<option value="${escapeHtml(item.archive_id)}">${escapeHtml(item.archived_at || item.archive_id)} · ${item.count} 个</option>`).join("");
    renderAssetHistory();
  } catch (error) {
    $("asset-history-list").innerHTML = `<div class="viewer-empty">读取失败：${escapeHtml(error.message)}</div>`;
  }
}

async function restoreAssetHistory(continueGenerate = false) {
  const selected = state.assetHistoryItems.filter((item) => state.assetHistorySelected.has(assetHistoryKey(item)));
  if (!selected.length || state.assetBusy) return;
  state.assetBusy = true;
  try {
    const data = await apiJson("/api/asset_gen/archive_restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, items: selected, mode: "candidate" }),
    });
    if (!data.ok) throw new Error(data.error || "历史资产加回失败");
    if (data.state) state.run = data.state;
    const restoredKeys = new Set((data.restored || []).map((item) => `${item.entity_type}:${item.name}`));
    closeModal("asset-history-modal");
    if (!continueGenerate) {
      toast(`已加回 ${data.restored?.length || 0} 个旧版候选，不覆盖新版终稿`);
      if (!$("asset-gen-modal").classList.contains("hidden")) {
        const entities = await apiJson(`/api/asset_gen/entities?id=${encodeURIComponent(state.runId)}`);
        state.assetGenEntities = entities.items || [];
        renderAssetPicker();
      }
      return;
    }
    await openAssetGenerateModal({ regenerate: true });
    for (const item of state.assetGenEntities) {
      if (restoredKeys.has(assetEntityKey(item))) state.assetGenSelected.add(assetEntityKey(item));
    }
    renderAssetPicker();
    toast(`已加回 ${data.restored?.length || 0} 个旧版候选；可直接继续生成新版`);
  } catch (error) {
    toast(`历史资产加回失败：${error.message}`);
  } finally {
    state.assetBusy = false;
    renderAll(true);
  }
}

async function confirmStage(stage, options = {}) {
  if (!state.runId) return false;
  const process = activeProcess();
  const allowedParallel = stage === "previz" && process?.stage === "asset_gen";
  if (process && !allowedParallel) return false;
  if (stage === "previz") {
    const prerequisite = previzPrerequisite();
    if (!prerequisite.ok) {
      toast(prerequisite.message);
      return false;
    }
  }
  if (stage === "previz" && state.run?.previz_batch?.status === "running") {
    toast("批量白膜预演正在运行，完成后统一确认");
    return false;
  }
  if (stage === "assets" && stageResult("assets").counts?.repaired) {
    const ok = window.confirm(
      "模型输出末尾不完整，已自动补齐 JSON。建议先编辑检查最后一个道具，确认仍要入库吗？"
    );
    if (!ok) return false;
  }
  state.focusStage = null;
  state.progress = null;
  state.busy = { stage, started: Date.now() };
  renderAll();
  startBusyTimer();
  let ok = false;
  try {
    const data = await apiJson("/api/pipeline/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, stage }),
    });
    if (data.state) {
      state.run = data.state;
      updateSummaryFromRun();
    }
    ok = Boolean(data.ok);
    if (!ok) toast(data.error || "确认未完成");
  } catch (error) {
    toast(`确认失败：${error.message}`);
  } finally {
    state.busy = null;
    stopBusyTimer();
    renderAll(true);
  }
  if (ok && state.autoRun && stage === "storyboard") {
    await runStage("storyboard_check");
  }
  return ok;
}

async function autoAdvance(stage, options) {
  if (!state.autoRun) return;
  if (stage === "split" && options.apply) {
    const checked = await runStage("split_check");
    if (checked && state.autoRun) await runStage("assets");
  }
}

async function openStage(stage) {
  try {
    const data = await apiJson("/api/pipeline/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, stage }),
    });
    if (!data.ok) {
      toast(data.error || "目录暂不存在");
      return false;
    }
    return true;
  } catch (error) {
    toast(`打开失败：${error.message}`);
    return false;
  }
}

async function editStageContent(stage, episode = null) {
  if (!state.runId) return;
  try {
    const data = await apiJson(
      `/api/pipeline/content?id=${encodeURIComponent(state.runId)}&stage=${encodeURIComponent(
        stage
      )}${episode ? `&episode=${encodeURIComponent(String(episode).padStart(2, "0"))}` : ""}`
    );
    if (!data.ok) throw new Error(data.error || "暂无可编辑内容");
    state.editStage = { stage, episode: episode || null };
    $("edit-title").textContent =
      stage === "assets"
        ? "编辑资产清单"
        : stage === "storyboard_repair"
          ? "查看/编辑修复预览"
          : `编辑分镜${episode ? ` · 第 ${String(episode).padStart(2, "0")} 集` : ""}`;
    $("edit-content").value = data.content || "";
    updateEditCount();
    $("edit-modal").classList.remove("hidden");
    $("edit-content").focus();
  } catch (error) {
    toast(`读取失败：${error.message}`);
  }
}

function updateEditCount() {
  const value = $("edit-content").value;
  $("edit-count").textContent = `${value.length} 字`;
}

async function saveEditContent() {
  if (!state.editStage || !state.runId) return;
  const button = $("edit-save");
  button.disabled = true;
  button.textContent = "保存中…";
  try {
    const data = await apiJson("/api/pipeline/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        stage: state.editStage.stage,
        episode: state.editStage.episode || undefined,
        content: $("edit-content").value,
      }),
    });
    if (!data.ok) throw new Error(data.error || "保存失败");
    state.run = data.state;
    updateSummaryFromRun();
    $("edit-modal").classList.add("hidden");
    state.editStage = null;
    renderAll(true);
    toast("已保存到 staging，仍需确认入库");
  } catch (error) {
    toast(`保存失败：${error.message}`);
  } finally {
    button.disabled = false;
    button.textContent = "保存修改";
  }
}

async function setEpisode(episode) {
  if (!state.runId) return false;
  try {
    const data = await apiJson("/api/pipeline/episode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, episode }),
    });
    if (data.ok && data.state) {
      state.run = data.state;
      renderAll();
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

// 跑某个手点工序的自动执行器。执行成功也不会把工序标成完成：
// 质检类（字幕、配乐）要人看过报告再点「标记完成」。
async function runManualExecutor(stage, extra = {}) {
  if (!state.runId) return;
  const options = { ...extra };
  if (stage === "bgm") {
    const actionEl = document.querySelector("[data-executor-action]");
    const draftEl = document.querySelector("[data-executor-draft]");
    state.executorBgmAction = actionEl?.value || "config";
    state.executorBgmDraft = draftEl?.value.trim() || "";
    options.action = state.executorBgmAction;
    if (state.executorBgmDraft) options.draft = state.executorBgmDraft;
  } else if (stage === "video_split") {
    const draftEl = document.querySelector("[data-executor-draft]");
    state.executorVideoDraft = draftEl?.value.trim() || "";
    if (!state.executorVideoDraft) {
      toast("先填剪映草稿名（草稿目录里的文件夹名）");
      return;
    }
    options.draft = state.executorVideoDraft;
  }
  state.executorBusy = stage;
  renderAll();
  try {
    const data = await apiJson("/api/pipeline/manual/executor", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, stage, ...options }),
    });
    // 服务端只转发白名单里的参数；如果 apply 被吞了，会静默变成只算切点。
    // 这种「看起来成功、其实没写」的假成功必须显式报出来。
    if (options.apply && data.ok && data.apply !== true) {
      data.ok = false;
      data.error =
        "写入没有生效：服务端没有把 apply 参数传给执行器（需要把 apply 加入参数白名单）。本次只算了切点，草稿没被修改。";
    }
    state.executorResults[stage] = data;
    if (data.state) {
      state.run = data.state;
      updateSummaryFromRun();
    }
    toast(data.ok ? data.message || "执行完成" : data.error || "执行失败");
  } catch (error) {
    state.executorResults[stage] = { ok: false, error: error.message };
    toast(`执行失败：${error.message}`);
  } finally {
    state.executorBusy = null;
    renderAll(true);
  }
}

async function setManualStage(stage, status, note = "") {
  if (!state.runId) return;
  try {
    const data = await apiJson("/api/pipeline/manual", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, stage, status, note }),
    });
    if (!data.ok) throw new Error(data.error || "操作失败");
    state.run = data.state;
    state.focusStage = null;
    updateSummaryFromRun();
    renderAll(true);
    toast(status === "done" ? "已标记完成" : "已撤销完成标记");
  } catch (error) {
    toast(`操作失败：${error.message}`);
  }
}

async function addNote(text) {
  if (!state.runId) return false;
  try {
    const data = await apiJson("/api/pipeline/note", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, text, model: state.model }),
    });
    if (!data.ok) throw new Error(data.error || "记录失败");
    state.run = data.state;
    renderAll(true);
    toast("已记为干预备注；需要改内容请用阶段里的“编辑”");
    return true;
  } catch (error) {
    toast(`备注失败：${error.message}`);
    return false;
  }
}

async function askAssistant(text) {
  if (!state.runId || state.chatBusy) return false;
  state.chatBusy = true;
  state.chatPending = text;
  let uiActions = [];
  let liveTimer = null;
  updateComposer();
  renderChat(true);
  try {
    liveTimer = setInterval(async () => {
      if (!state.runId) return;
      try {
        const latest = await apiJson(
          `/api/pipeline/state?id=${encodeURIComponent(state.runId)}`
        );
        if (!latest.ok || !latest.state) return;
        state.run = preserveLiveStoryboardBatch(latest.state);
        updateSummaryFromRun();
        if (activeProcess() && !state.progressTimer) startProgressPolling();
        renderAll(false);
      } catch {}
    }, 1600);
    const data = await apiJson("/api/pipeline/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        message: text,
        model: state.model,
      }),
    });
    if (!data.ok) throw new Error(data.error || "助手没有返回内容");
    if (data.state) state.run = data.state;
    uiActions = data.ui_actions || [];
    updateSummaryFromRun();
    return true;
  } catch (error) {
    toast(`助手查询失败：${error.message}`);
    return false;
  } finally {
    state.chatBusy = false;
    state.chatPending = null;
    if (liveTimer) clearInterval(liveTimer);
    updateComposer();
    renderAll(true);
    if (uiActions.length) applyAssistantUiActions(uiActions);
  }
}

async function startPrevizBatch() {
  if (!state.runId) return;
  const process = activeProcess();
  if (process && process.stage !== "asset_gen") return;
  const prerequisite = previzPrerequisite();
  if (!prerequisite.ok) {
    toast(prerequisite.message);
    return;
  }
  const episodes = episodeOptions(state.run);
  const count = episodes.length;
  const estimate = Math.max(1, Math.ceil((count * 8) / 60));
  const ok = window.confirm(
    `将批量生成 ${count} 集白膜预演，约需 ${estimate} 分钟，预计占用 ${Math.round(
      count * 10
    )}MB。后台运行，完成后仍需人工确认写入。继续吗？`
  );
  if (!ok) return;
  try {
    const data = await apiJson("/api/pipeline/previz_batch/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "批量预演启动失败");
    await loadRun(state.runId);
    toast("批量白膜预演已启动");
  } catch (error) {
    toast(`批量预演启动失败：${error.message}`);
  }
}

async function rerunStalePreviz() {
  if (!state.runId || state.batchBusy) return false;
  const batch = state.run?.previz_batch || {};
  const episodes = (batch.asset_dirty_episodes || []).map(Number);
  if (!episodes.length) {
    toast("没有需要重跑的预演集");
    return false;
  }
  const ok = window.confirm(
    `资产终稿已更新，将只重跑受影响的 ${episodes.length} 集白膜预演，其他集保留。继续吗？`
  );
  if (!ok) return false;
  state.batchBusy = true;
  renderAll(true);
  try {
    const data = await apiJson("/api/pipeline/previz_batch/rerun_missing", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, episodes }),
    });
    if (!data.ok) throw new Error(data.error || "预演重跑失败");
    await loadRun(state.runId);
    toast(`已开始重跑 ${data.episodes?.length || episodes.length} 集预演`);
    return true;
  } catch (error) {
    toast(`预演重跑失败：${error.message}`);
    return false;
  } finally {
    state.batchBusy = false;
    renderAll(true);
  }
}

async function confirmPrevizBatch() {
  if (!state.runId) return;
  const process = activeProcess();
  if (process && process.stage !== "asset_gen") return;
  if ((state.run?.previz_batch?.asset_dirty_episodes || []).length) {
    toast("资产终稿已更新，请先重跑受影响预演");
    return;
  }
  state.batchBusy = true;
  renderAll(true);
  toast("正在写入预演目录，请稍候…");
  try {
    const data = await apiJson("/api/pipeline/previz_batch/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "确认失败");
    state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    toast("批量白膜预演已写入预演目录");
  } catch (error) {
    toast(`批量确认失败：${error.message}`);
  } finally {
    state.batchBusy = false;
    renderAll(true);
  }
}

function storyboardBatchFailures(batch) {
  return Object.values(batch?.results || {})
    .filter((item) => !item.ok)
    .sort((a, b) => Number(a.episode) - Number(b.episode));
}

async function startStoryboardBatch(options = {}) {
  if (!state.runId) return false;
  const process = activeProcess();
  if (process && process.stage !== "asset_gen") {
    toast("当前有工序正在执行，先等它完成");
    return false;
  }
  if (state.run?.storyboard_batch?.status === "running") {
    toast("批量出分镜已经在运行");
    return false;
  }
  const episodes = (options.episodes || episodeOptions(state.run)).map((item) =>
    String(item).padStart(2, "0")
  );
  if (!episodes.length) {
    toast("没有可生成的分集");
    return false;
  }
  const concurrency = Math.max(
    1,
    Math.min(
      8,
      Number(document.querySelector("[data-batch-concurrency]")?.value) || 3
    )
  );
  if (!options.skipConfirm) {
    const retry = Boolean(options.episodes);
    const ok = window.confirm(
      retry
        ? `将重试 ${episodes.length} 集失败分镜，最多 ${concurrency} 集并行。生成后仍需人工确认入库，继续吗？`
        : `将批量生成 ${episodes.length} 集分镜，最多 ${concurrency} 集并行。后台运行，生成后仍需人工确认入库，继续吗？`
    );
    if (!ok) return false;
  }
  try {
    const data = await apiJson("/api/pipeline/storyboard_batch/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        episodes,
        model: state.model,
        concurrency,
      }),
    });
    if (!data.ok) throw new Error(data.error || "批量出分镜启动失败");
    await loadRun(state.runId);
    toast(`批量出分镜已启动：本次 ${episodes.length} 集`);
    return true;
  } catch (error) {
    toast(`批量出分镜启动失败：${error.message}`);
    return false;
  }
}

async function resumeStoryboardBatch() {
  if (!state.runId || state.batchBusy) return false;
  const batch = state.run?.storyboard_batch || {};
  if (batch.status === "running") {
    toast("批量出分镜还在运行");
    return false;
  }
  const remaining = storyboardBatchRemaining(batch);
  if (!remaining) {
    toast("没有需要继续生成的分集");
    return false;
  }
  const concurrency = Math.max(
    1,
    Math.min(
      8,
      Number(document.querySelector("[data-batch-concurrency]")?.value) || 3
    )
  );
  const preserved = Number(batch.success) || 0;
  const ok = window.confirm(
    `保留已生成的 ${preserved} 集，继续生成剩余 ${remaining} 集，最多 ${concurrency} 集并行。继续吗？`
  );
  if (!ok) return false;
  state.batchBusy = true;
  renderAll(true);
  try {
    const data = await apiJson("/api/pipeline/storyboard_batch/resume", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        model: state.model,
        concurrency,
      }),
    });
    if (!data.ok) throw new Error(data.error || "续跑启动失败");
    await loadRun(state.runId);
    toast(
      `已续跑：保留 ${data.preserved || preserved} 集，本次补 ${data.pending || remaining} 集`
    );
    return true;
  } catch (error) {
    toast(`批量分镜续跑失败：${error.message}`);
    return false;
  } finally {
    state.batchBusy = false;
    renderAll(true);
  }
}

async function rerunStaleStoryboards() {
  if (!state.runId || state.batchBusy) return false;
  const batch = state.run?.storyboard_batch || {};
  const episodes = (batch.asset_dirty_episodes || []).map(Number);
  if (!episodes.length) {
    toast("没有需要重跑的分镜集");
    return false;
  }
  const concurrency = Math.max(
    1,
    Math.min(
      8,
      Number(document.querySelector("[data-batch-concurrency]")?.value) || 3
    )
  );
  const ok = window.confirm(
    `资产终稿已更新，将只重跑受影响的 ${episodes.length} 集分镜，其他集保留。继续吗？`
  );
  if (!ok) return false;
  state.batchBusy = true;
  renderAll(true);
  try {
    const data = await apiJson("/api/pipeline/storyboard_batch/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        episodes,
        model: state.model,
        concurrency,
      }),
    });
    if (!data.ok) throw new Error(data.error || "重跑分镜失败");
    await loadRun(state.runId);
    toast(`已开始重跑 ${episodes.length} 集分镜`);
    return true;
  } catch (error) {
    toast(`重跑分镜失败：${error.message}`);
    return false;
  } finally {
    state.batchBusy = false;
    renderAll(true);
  }
}

async function confirmStoryboardBatch() {
  if (!state.runId || state.batchBusy) return false;
  const batch = state.run?.storyboard_batch || {};
  if (batch.status === "running") {
    toast("批量出分镜还在运行");
    return false;
  }
  if (storyboardBatchInterrupted(batch)) {
    toast(
      `批量分镜已中断，请先继续剩余 ${storyboardBatchRemaining(batch)} 集`
    );
    return false;
  }
  if ((batch.asset_dirty_episodes || []).length) {
    toast("资产终稿已更新，请先重跑受影响分镜");
    return false;
  }
  if (batch.status === "done") {
    toast("这批分镜已经确认入库");
    return false;
  }
  const success = Number(batch.success) || 0;
  if (!success) {
    toast("没有可确认的批量分镜");
    return false;
  }
  const failed = Number(batch.failed) || 0;
  const ok = window.confirm(
    `将把 ${success} 集分镜写入正式目录，同名文件会先备份。${
      failed ? `失败 ${failed} 集不会写入。` : ""
    }继续吗？`
  );
  if (!ok) return false;
  state.batchBusy = true;
  renderAll(true);
  toast(`正在批量写入 ${success} 集分镜，请稍候…`);
  try {
    const data = await apiJson("/api/pipeline/storyboard_batch/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "批量确认失败");
    state.run = data.state;
    updateSummaryFromRun();
    state.focusStage = null;
    renderAll(true);
    toast(
      `批量分镜已入库：${data.copied || 0} 集${
        data.errors?.length ? `；${data.errors.length} 集写入失败` : ""
      }`
    );
    if (data.errors?.length) toast(data.errors[0]);
    return true;
  } catch (error) {
    toast(`批量确认失败：${error.message}`);
    return false;
  } finally {
    state.batchBusy = false;
    renderAll(true);
  }
}

async function repairStoryboard() {
  if (!state.runId || state.repairBusy) return false;
  const episode = selectedEpisode(state.run);
  state.repairBusy = true;
  renderAll(true);
  toast(`正在定向修复第 ${episode} 集，只改失败分镜…`);
  try {
    const data = await apiJson("/api/pipeline/storyboard_repair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        episode,
        model: state.model,
      }),
    });
    if (!data.ok) throw new Error(data.error || "定向修复失败");
    state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    const repair = data.repair || {};
    toast(
      `已修 ${repair.fixed_segments?.length || 0} 段；修复后剩余 ${
        repair.after?.count ?? "?"
      } 项问题`
    );
    return true;
  } catch (error) {
    toast(`定向修复失败：${error.message}`);
    return false;
  } finally {
    state.repairBusy = false;
    renderAll(true);
  }
}

async function confirmStoryboardRepair() {
  if (!state.runId || state.repairBusy) return false;
  state.repairBusy = true;
  renderAll(true);
  toast("正在把修复结果写入正式分镜…");
  try {
    const data = await apiJson("/api/pipeline/storyboard_repair/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "确认修复失败");
    state.run = data.state;
    updateSummaryFromRun();
    state.focusStage = null;
    renderAll(true);
    toast(data.qc_ok ? "修复已写入，复检通过" : "修复已写入，但复检仍有问题");
    return true;
  } catch (error) {
    toast(`确认修复失败：${error.message}`);
    return false;
  } finally {
    state.repairBusy = false;
    renderAll(true);
  }
}

async function recheckStoryboardRepair() {
  if (!state.runId || state.repairBusy) return false;
  state.repairBusy = true;
  renderAll(true);
  try {
    const data = await apiJson("/api/pipeline/storyboard_repair/recheck", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "复检失败");
    state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    toast(
      data.repair?.after?.ok
        ? "复检通过"
        : `复检仍有 ${data.repair?.after?.count || 0} 项问题`
    );
    return true;
  } catch (error) {
    toast(`复检失败：${error.message}`);
    return false;
  } finally {
    state.repairBusy = false;
    renderAll(true);
  }
}

async function discardStoryboardRepair() {
  if (!state.runId || state.repairBusy) return false;
  state.repairBusy = true;
  try {
    const data = await apiJson("/api/pipeline/storyboard_repair/discard", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (!data.ok) throw new Error(data.error || "放弃修复失败");
    state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    toast("已放弃这次修复，正式分镜未改动");
    return true;
  } catch (error) {
    toast(`放弃修复失败：${error.message}`);
    return false;
  } finally {
    state.repairBusy = false;
    renderAll(true);
  }
}

function hanshuangGrouping() {
  return (
    document.querySelector("[data-hanshuang-grouping]")?.value || "episode"
  );
}

function hanshuangCustomGroups() {
  return (document.querySelector("[data-hanshuang-custom-groups]")?.value || "")
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

async function hanshuangPreflight() {
  if (!state.runId || state.hanshuangBusy) return false;
  state.hanshuangBusy = true;
  renderAll(true);
  try {
    const data = await apiJson(
      `/api/hanshuang/preflight?id=${encodeURIComponent(state.runId)}`
    );
    const { state: runState, ...report } = data;
    state.hanshuang = report;
    if (runState) state.run = runState;
    updateSummaryFromRun();
    renderAll(true);
    toast(data.ok ? "寒霜预检完成" : `寒霜预检失败：${data.error}`);
    return Boolean(data.ok);
  } catch (error) {
    toast(`寒霜预检失败：${error.message}`);
    return false;
  } finally {
    finishHanshuangBusy();
  }
}

async function hanshuangDryRun() {
  if (!state.runId || state.hanshuangBusy) return false;
  state.hanshuangBusy = true;
  renderAll(true);
  toast("正在生成寒霜落库试运行计划…");
  try {
    const data = await apiJson("/api/hanshuang/import_storyboards", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        apply: false,
        grouping: hanshuangGrouping(),
        custom_groups:
          hanshuangGrouping() === "custom" ? hanshuangCustomGroups() : undefined,
      }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "试运行失败");
    toast(
      `试运行完成：${data.plan?.totals?.groups || 0} 个子项目，${
        data.plan?.totals?.segments || 0
      } 条分镜`
    );
    return true;
  } catch (error) {
    toast(`寒霜试运行失败：${error.message}`);
    return false;
  } finally {
    finishHanshuangBusy();
  }
}

async function hanshuangApply() {
  if (!state.runId || state.hanshuangBusy) return false;
  const plan = state.run?.hanshuang_plan;
  if (!plan?.token) {
    toast("先执行「试运行导入计划」");
    return false;
  }
  const ok = window.confirm(
    `将写入寒霜：${plan.groups?.length || 0} 个子项目。\n` +
      "请确认寒霜AI已完全退出。写库前会自动备份 hanshuangai.db，并复检子项目/分镜数量。继续吗？"
  );
  if (!ok) return false;
  state.hanshuangBusy = true;
  renderAll(true);
  toast("正在写入寒霜，请勿启动寒霜AI…");
  try {
    const data = await apiJson("/api/hanshuang/import_storyboards", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        apply: true,
        grouping: plan.grouping || hanshuangGrouping(),
        custom_groups: plan.custom_groups || undefined,
        plan_token: plan.token,
      }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "寒霜落库失败");
    toast(data.message || "寒霜落库完成");
    return true;
  } catch (error) {
    toast(`寒霜落库失败：${error.message}`);
    return false;
  } finally {
    finishHanshuangBusy();
  }
}

async function hanshuangBackup() {
  if (!state.runId || state.hanshuangBusy) return false;
  state.hanshuangBusy = true;
  renderAll(true);
  try {
    const data = await apiJson("/api/hanshuang/backup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "备份失败");
    toast(`寒霜库已备份：${data.backup_dir}`);
    return true;
  } catch (error) {
    toast(`寒霜备份失败：${error.message}`);
    return false;
  } finally {
    finishHanshuangBusy();
  }
}

async function hanshuangFixStatus() {
  if (!state.runId || state.hanshuangBusy) return false;
  let count = Number(state.hanshuang?.imported_stuck) || 0;
  if (!count) {
    await hanshuangPreflight();
    count = Number(state.hanshuang?.imported_stuck) || 0;
  }
  if (!count) {
    toast("没有需要修复的导入状态");
    return false;
  }
  const ok = window.confirm(
    `将把 ${count} 条“已导入但未生成视频”的分镜状态从“生成中”清空为“—”。\n` +
      "写前会自动备份数据库；请确认寒霜AI已完全退出。继续吗？"
  );
  if (!ok) return false;
  state.hanshuangBusy = true;
  renderAll(true);
  toast("正在修复导入生成状态…");
  try {
    const data = await apiJson("/api/hanshuang/fix_imported_status", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, apply: true }),
    });
    if (data.state) state.run = data.state;
    if (state.hanshuang) state.hanshuang.imported_stuck = 0;
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "修复失败");
    toast(data.message || `已修复 ${data.count || 0} 条`);
    return true;
  } catch (error) {
    toast(`修复导入状态失败：${error.message}`);
    return false;
  } finally {
    finishHanshuangBusy();
  }
}

function hanshuangAssetLibrary() {
  return (
    document.querySelector("[data-hanshuang-asset-library]")?.value || "cn"
  );
}

async function hanshuangAssetPlan(region = null) {
  if (!state.runId) return false;
  const targetRegion = region || currentHanshuangAssetRegion();
  if (state.hanshuangAssetPlanBusy.has(targetRegion)) return false;
  if (state.hanshuangAssetActiveRegions.has(targetRegion)) {
    toast("该资产库正在同步，完成后可刷新计划");
    return false;
  }
  state.hanshuangAssetViewRegion = targetRegion;
  state.hanshuangAssetPlanBusy.add(targetRegion);
  renderAll(false);
  toast(
    `正在刷新资产库「${
      { cn: "国内", databao: "CZ", wan3: "万相" }[targetRegion] || targetRegion
    }」…`
  );
  try {
    const data = await apiJson("/api/hanshuang/import_assets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        region: targetRegion,
        apply: false,
      }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    renderAll(false);
    if (!data.ok) throw new Error(data.error || "资产导入计划失败");
    toast(
      `资产导入计划：可选新增 ${data.new || 0} 个（清单外 ${
        data.unmatched || 0
      } 个）`
    );
    return true;
  } catch (error) {
    toast(`资产导入计划失败：${error.message}`);
    return false;
  } finally {
    state.hanshuangAssetPlanBusy.delete(targetRegion);
    renderAll(true);
  }
}

function hanshuangAssetLibraryChanged(region) {
  state.hanshuangAssetViewRegion = region;
  localStorage.setItem("hanshuang-asset-region", region);
  renderAll(false);
  void hanshuangAssetPlan(region);
}

function finishHanshuangBusy() {
  state.hanshuangBusy = false;
  renderAll(true);
}

async function hanshuangAssetApply(limit = null) {
  if (!state.runId) return false;
  const region = currentHanshuangAssetRegion();
  const plan = hanshuangAssetPlanFor(region);
  if (!plan?.token) {
    toast("先试运行资产导入计划");
    return false;
  }
  if (
    state.hanshuangAssetActiveRegions.has(region) ||
    state.hanshuangAssetPlanBusy.has(region)
  ) {
    toast("该资产库正在处理，请等待当前任务结束");
    return false;
  }
  ensureHanshuangAssetSelection(plan);
  const labels = { cn: "国内", databao: "CZ", wan3: "万相" };
  const selected = (plan.items || [])
    .filter(
      (item) => !item.existing && state.hanshuangAssetSelected.has(item.name)
    )
    .map((item) => item.name);
  const names = limit ? selected.slice(0, Math.max(1, Number(limit))) : selected;
  const count = names.length;
  if (!count) {
    toast("先在列表里勾选需要上传的资产");
    return false;
  }
  const mode = limit ? "小批测试" : "正式导入";
  const confirmed = window.confirm(
    `${mode}：向寒霜「${
      labels[region] || region
    }」资产库上传 ${count} 个资产。\n\n` +
      "上传前会自动备份寒霜数据库。\n" +
      "寒霜必须已完全退出，上传期间不要打开寒霜。\n\n继续吗？"
  );
  if (!confirmed) return false;
  state.hanshuangAssetActiveRegions.add(region);
  renderAll(true);
  toast(`${mode}中：${count} 个资产…`);
  try {
    const data = await apiJson("/api/hanshuang/import_assets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        region,
        apply: true,
        plan_token: plan.token,
        names,
      }),
    });
    if (data.state) state.run = data.state;
    delete state.hanshuangAssetSelections[plan.token];
    updateSummaryFromRun();
    renderAll(true);
    if (!data.ok) throw new Error(data.error || "资产上传失败");
    toast(
      data.message ||
        `资产上传完成：Active ${data.active || 0} / ${data.count || 0}`
    );
    return true;
  } catch (error) {
    toast(`资产上传失败：${error.message}`);
    return false;
  } finally {
    state.hanshuangAssetActiveRegions.delete(region);
    try {
      const latest = await apiJson(
        `/api/pipeline/state?id=${encodeURIComponent(state.runId)}`
      );
      if (latest.ok && latest.state) state.run = latest.state;
    } catch {}
    updateSummaryFromRun();
    renderAll(true);
  }
}

async function hanshuangAssetDedupe() {
  if (!state.runId || state.hanshuangBusy) return false;
  const region = currentHanshuangAssetRegion();
  state.hanshuangBusy = true;
  renderAll(true);
  toast("正在检查重复资产…");
  try {
    let data = await apiJson("/api/hanshuang/dedupe_assets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, region, apply: false }),
    });
    if (!data.ok) throw new Error(data.error || "检查失败");
    if (!data.duplicate_rows) {
      toast(data.message || "没有重复资产");
      return true;
    }
    const confirmed = window.confirm(
      `${data.message}\n\n` +
        "将保留每组中最新的 Active 资产，删除其余重复行。\n" +
        "清理前会自动备份寒霜数据库，且寒霜必须完全退出。\n\n继续清理吗？"
    );
    if (!confirmed) return false;
    toast(`正在清理 ${data.duplicate_rows} 条重复资产…`);
    data = await apiJson("/api/hanshuang/dedupe_assets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, region, apply: true }),
    });
    if (data.state) state.run = data.state;
    updateSummaryFromRun();
    if (!data.ok) throw new Error(data.error || "清理失败");
    toast(data.message || "重复资产已清理");
    return true;
  } catch (error) {
    toast(`重复资产处理失败：${error.message}`);
    return false;
  } finally {
    finishHanshuangBusy();
  }
}

function hanshuangAssetSelectVisible() {
  const plan = hanshuangAssetPlanFor(currentHanshuangAssetRegion());
  if (!plan) return;
  for (const item of hanshuangAssetVisibleItems(plan)) {
    state.hanshuangAssetSelected.add(item.name);
  }
  state.hanshuangAssetSelections[plan.token] = state.hanshuangAssetSelected;
  renderHanshuangAssetList();
}

function hanshuangAssetSelectUnlisted() {
  const plan = hanshuangAssetPlanFor(currentHanshuangAssetRegion());
  if (!plan) return;
  state.hanshuangAssetSelected = new Set(
    (plan.items || [])
      .filter(
        (item) =>
          !item.existing && item.source === "asset" && !item.listed
      )
      .map((item) => item.name)
  );
  state.hanshuangAssetSelections[plan.token] = state.hanshuangAssetSelected;
  renderHanshuangAssetList();
}

function hanshuangAssetSelectPreview() {
  const plan = hanshuangAssetPlanFor(currentHanshuangAssetRegion());
  if (!plan) return;
  state.hanshuangAssetSelected = new Set(
    (plan.items || [])
      .filter((item) => !item.existing && item.source === "previz")
      .map((item) => item.name)
  );
  state.hanshuangAssetSelections[plan.token] = state.hanshuangAssetSelected;
  renderHanshuangAssetList();
}

function hanshuangAssetClearSelection() {
  const plan = hanshuangAssetPlanFor(currentHanshuangAssetRegion());
  state.hanshuangAssetSelected = new Set();
  if (plan?.token) {
    state.hanshuangAssetSelections[plan.token] = state.hanshuangAssetSelected;
  }
  renderHanshuangAssetList();
}

function retryFailedStoryboards() {
  const failures = storyboardBatchFailures(state.run?.storyboard_batch);
  if (!failures.length) {
    toast("没有失败集需要重试");
    return false;
  }
  return startStoryboardBatch({
    episodes: failures.map((item) => item.episode),
  });
}

function queueStoryboardRetry() {
  const failures = storyboardBatchFailures(state.run?.storyboard_batch);
  if (!failures.length) {
    toast("没有失败集需要重试");
    return false;
  }
  const episodes = failures.map((item) => item.episode);
  state.pendingStoryboardRetry = { runId: state.runId, episodes };
  const button = document.querySelector(
    '[data-action="queue-storyboard-retry"]'
  );
  if (button) {
    button.disabled = true;
    button.textContent = `失败集已排队 ${episodes.length} 集`;
  }
  toast(
    `已排队 ${episodes.length} 集失败分镜，当前批次结束后自动重试`
  );
  return true;
}

async function runQueuedStoryboardRetry(pending, attempt = 0) {
  if (!pending?.episodes?.length) return false;
  if (state.runId !== pending.runId) return false;
  const started = await startStoryboardBatch({
    episodes: pending.episodes,
    skipConfirm: true,
  });
  if (started) return true;
  if (attempt < 5) {
    state.pendingStoryboardRetry = pending;
    window.setTimeout(
      () => void runQueuedStoryboardRetry(pending, attempt + 1),
      2500
    );
  } else {
    toast("失败集自动重试没有启动，请在卡片上再点一次重试");
  }
  return false;
}

function editStoryboardBatchEpisode() {
  const picker = document.querySelector("[data-batch-episode]");
  const episode = picker?.value;
  if (!episode) {
    toast("先选择要编辑的集");
    return false;
  }
  return editStageContent("storyboard", episode);
}

function openUpload(file = null) {
  state.uploadFile = file || null;
  $("upload-modal").classList.remove("hidden");
  if (file) {
    $("file-name").textContent = file.name;
    $("file-drop").classList.add("has-file");
    const base = file.name.replace(/\.(docx|txt)$/i, "").replace(/[_-]?(剧本|原文|初稿)$/g, "").trim();
    $("project-drama").value = base;
  } else {
    $("file-name").textContent = "拖入 .docx / .txt，或点击选择";
    $("file-drop").classList.remove("has-file");
  }
}

function closeModal(id) {
  $(id).classList.add("hidden");
  if (id === "edit-modal") state.editStage = null;
  if (id === "asset-gen-modal") stopPhotoshopPolling();
  if (id === "asset-quick-modify-modal") state.assetQuickModifyTarget = null;
  if (id === "agent-modal") {
    state.agentEpisode = null;
    state.agentViewSignature = null;
    stopAgentClockIfIdle();
  }
}

const STYLE_LABELS = { real: "仿真人", "3d": "3D漫" };

function openRecoveryModal(options = {}) {
  if (!state.runId || !state.run) return toast("先选择一个项目");
  const style = state.run.style || "real";
  $("recovery-style").value = style;
  $("recovery-current-style").textContent = `当前：${STYLE_LABELS[style] || style}`;
  const stageIds = [
    "split",
    "split_check",
    "assets",
    "asset_gen",
    "previz",
    "storyboard",
    "storyboard_check",
  ];
  $("recovery-summary").textContent = `${state.run.drama} · ${stageIds
    .map((id) => `${STAGE_MAP[id]?.label || id} ${statusText(stageStatus(id))}`)
    .join(" · ")}`;
  const finalized = [
    ["import_storyboard", "导分镜"],
    ["import_assets", "导资产"],
    ["voice", "补音色"],
    ["output_check", "出片质检"],
    ["delivery_pack", "交付包"],
  ]
    .filter(([id]) => stageStatus(id) === "done")
    .map(([, label]) => label);
  if (finalized.length) {
    $("recovery-summary").textContent += ` · 已落库/后期：${finalized.join("、")}`;
  }
  const next = nextStage();
  if (next && $("recovery-stage").querySelector(`option[value="${next.stage.id}"]`)) {
    $("recovery-stage").value = next.stage.id;
  }
  if (options.style && $("recovery-style").querySelector(`option[value="${options.style}"]`)) {
    $("recovery-style").value = options.style;
  }
  if (
    options.stage &&
    $("recovery-stage").querySelector(`option[value="${options.stage}"]`)
  ) {
    $("recovery-stage").value = options.stage;
  }
  $("recovery-status").textContent = activeProcess()
    ? "有任务正在运行，需完成后再撤回"
    : "";
  $("project-recovery-modal").classList.remove("hidden");
}

function applyAssistantUiActions(actions) {
  for (const action of actions || []) {
    if (action.type === "open_recovery") {
      openRecoveryModal({ stage: action.stage, style: action.style });
    } else if (action.type === "open_asset_gen") {
      void openAssetGenerateModal({ types: action.types || null });
    } else if (action.type === "open_missing_assets") {
      void openMissingAssetsModal();
    } else if (action.type === "focus_stage" && STAGE_MAP[action.stage]) {
      state.focusStage = action.stage;
      renderHeader();
      renderSidebar();
      renderChat(true);
    } else if (action.type === "open_viewer") {
      void openViewer(action.scope || "previz", action.path || "");
    }
  }
}

async function submitRecovery(endpoint, payload) {
  let data = await apiJson(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...payload, force: false }),
  });
  if (!data.ok && data.requires_force) {
    const finalized = (data.finalized || []).join("、") || "后续工序";
    const confirmed = window.confirm(
      `${data.error}\n\n已确认完成：${finalized}\n\n工作台只回退本地状态和文件，不会修改寒霜数据库。仍要继续吗？`
    );
    if (!confirmed) return null;
    data = await apiJson(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, force: true }),
    });
  }
  if (!data.ok) throw new Error(data.error || "撤回失败");
  return data;
}

function finishRecovery(data, message) {
  if (data.state) state.run = data.state;
  state.focusStage = null;
  updateSummaryFromRun();
  closeModal("project-recovery-modal");
  renderAll(true);
  if (state.viewer.open) {
    void loadViewerScope(state.viewer.scope, state.viewer.selected?.path || "");
  }
  toast(`${message}；备份：${data.backup_dir || "已写入 _备份"}`);
}

async function applyRecoveryStyle() {
  if (!state.runId) return;
  const style = $("recovery-style").value;
  if (style === state.run?.style) return toast("项目已经是这个风格");
  const confirmed = window.confirm(
    `把《${state.run.drama}》切换为「${STYLE_LABELS[style] || style}」？\n\n` +
      "会保留拆集，回退提资产、生资产、白膜预演、出分镜及后续。旧产物会先备份。"
  );
  if (!confirmed) return;
  const button = $("recovery-style-apply");
  button.disabled = true;
  $("recovery-status").textContent = "正在备份并改风格…";
  try {
    const data = await submitRecovery("/api/pipeline/style", {
      id: state.runId,
      style,
    });
    if (!data) {
      $("recovery-status").textContent = "已取消";
      return;
    }
    finishRecovery(data, `已切换为${STYLE_LABELS[style] || style}`);
  } catch (error) {
    $("recovery-status").textContent = `失败：${error.message}`;
    toast(`改风格失败：${error.message}`);
  } finally {
    button.disabled = false;
  }
}

async function applyRecoveryStage() {
  if (!state.runId) return;
  const stage = $("recovery-stage").value;
  const label = STAGE_MAP[stage]?.label || stage;
  const confirmed = window.confirm(
    `撤回「${label}」及后续全部工序？\n\n旧文件会先移入 _备份/撤回；寒霜数据库不会被自动回滚。`
  );
  if (!confirmed) return;
  const button = $("recovery-stage-apply");
  button.disabled = true;
  $("recovery-status").textContent = "正在备份并撤回…";
  try {
    const data = await submitRecovery("/api/pipeline/rollback", {
      id: state.runId,
      stage,
    });
    if (!data) {
      $("recovery-status").textContent = "已取消";
      return;
    }
    finishRecovery(data, `已从${label}起撤回`);
  } catch (error) {
    $("recovery-status").textContent = `失败：${error.message}`;
    toast(`撤回失败：${error.message}`);
  } finally {
    button.disabled = false;
  }
}

async function submitUpload() {
  const file = state.uploadFile;
  const drama = $("project-drama").value.trim();
  const style = $("project-style").value;
  const episode = $("project-episode").value.trim() || "01";
  if (!file) return toast("先选择剧本文件");
  if (!drama) return toast("填写剧名");

  const button = $("upload-start");
  button.disabled = true;
  button.textContent = "上传中…";
  try {
    const response = await fetch("/api/pipeline/upload", {
      method: "POST",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Filename": encodeURIComponent(file.name),
        "X-Drama": encodeURIComponent(drama),
        "X-Style": style,
        "X-Episode": episode,
      },
      body: file,
    });
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || "上传失败");
    closeModal("upload-modal");
    state.uploadFile = null;
    await loadRuns(data.state.id);
    toast("剧本已接收，开始拆集试运行");
    await runStage("split");
  } catch (error) {
    toast(`添加失败：${error.message}`);
  } finally {
    button.disabled = false;
    button.textContent = "开始流水线";
  }
}

function isQuestionText(text) {
  return (
    /[?？]|为什么|怎么|多少|有没有|什么情况|进度|状态|结果|是不是|能不能/.test(
      text
    ) && !/^(确认|生成|执行|拆集|提资产|出分镜|批量|标记|打开|重新)/.test(text)
  );
}

function isAgenticInstruction(text) {
  const domain =
    /(拆集|分集|资产|人物|场景|道具|白膜|预演|分镜|质检|风格|工序|项目|第\s*\d+\s*集)/;
  const cues =
    /(帮我|给我|请把|请你|麻烦|然后把|然后|接着|撤回|回退|退回|改成|换成|切换到|切换为|一键|推进|继续|按顺序|同时|顺便|确认|开始|执行|生成|跑|出|批量|同步|归档|提取|提资产)/;
  return domain.test(text) && cues.test(text);
}

async function handleCommand(raw) {
  const text = String(raw || "").trim();
  if (!text) return { ok: false };
  if (!state.run) {
    toast("先添加项目");
    return { ok: false };
  }
  if (isQuestionText(text)) {
    const ok = await askAssistant(text);
    return { ok, busy: !ok && state.chatBusy };
  }

  if (/停止自动|关闭自动/.test(text)) {
    state.autoRun = false;
    $("auto-run").checked = false;
    localStorage.setItem("pipeline-auto", "0");
    renderHeader();
    toast("自动推进已关闭");
    return { ok: true };
  }
  if (/开启自动|打开自动/.test(text)) {
    state.autoRun = true;
    $("auto-run").checked = true;
    localStorage.setItem("pipeline-auto", "1");
    renderHeader();
    toast("自动推进已开启");
    return { ok: true };
  }

  if (/寒霜.*(状态|预检)|落库.*预检|^落库$/.test(text)) {
    return { ok: await hanshuangPreflight() };
  }
  if (/备份.*寒霜|寒霜.*备份/.test(text)) {
    return { ok: await hanshuangBackup() };
  }
  if (/修复.*(导入|生成).*状态|清空.*生成中/.test(text)) {
    return { ok: await hanshuangFixStatus() };
  }
  if (/上传.*资产|资产.*上传|确认.*资产.*(导入|入库)/.test(text)) {
    return { ok: await hanshuangAssetApply() };
  }
  if (/确认.*(写入|导入).*寒霜|确认.*落库/.test(text)) {
    return { ok: await hanshuangApply() };
  }
  if (/导入.*分镜.*寒霜|分镜.*落库|落库.*分镜|寒霜.*导入/.test(text)) {
    return { ok: await hanshuangDryRun() };
  }
  if (/资产.*导入.*计划|试运行.*资产|资产.*试运行/.test(text)) {
    return { ok: await hanshuangAssetPlan() };
  }

  if (isAgenticInstruction(text)) {
    const ok = await askAssistant(text);
    return { ok, busy: !ok && state.chatBusy };
  }

  const episodeMatch = text.match(/第\s*(\d+)\s*集/);
  if (episodeMatch && /分镜|出片|生成/.test(text)) {
    const episode = episodeMatch[1].padStart(2, "0");
    const ok = await runStage("storyboard", { episode });
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (episodeMatch) {
    return { ok: await setEpisode(episodeMatch[1]) };
  }

  if (/确认.{0,4}(拆集|分集)|写入.{0,4}分集|确认分集/.test(text)) {
    const ok = await runStage("split", { apply: true });
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/确认.{0,6}资产|资产.{0,4}入库/.test(text)) {
    const ok = await confirmStage("assets");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (
    /批量.{0,8}分镜.{0,8}(入库|确认)|(确认|入库).{0,8}(批量|全部).{0,8}分镜/.test(
      text
    )
  ) {
    const ok = await confirmStoryboardBatch();
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/确认.{0,6}分镜|分镜.{0,4}入库/.test(text)) {
    const batch = state.run?.storyboard_batch;
    if (batch && batch.status === "needs_confirmation" && batch.success) {
      const ok = await confirmStoryboardBatch();
      return { ok, busy: !ok && Boolean(activeProcess()) };
    }
    const ok = await confirmStage("storyboard");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (
    /批量.{0,6}分镜|分镜.{0,6}批量|全部.{0,4}分镜|所有.{0,4}分镜/.test(text)
  ) {
    const ok = await startStoryboardBatch();
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/确认.{0,6}(白膜|预演)|白膜.{0,4}入库/.test(text)) {
    const ok = await confirmStage("previz");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/拆集质检|质检.{0,4}拆集|检查.{0,4}拆集/.test(text)) {
    const ok = await runStage("split_check");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/分镜质检|质检.{0,4}分镜|检查.{0,4}分镜/.test(text)) {
    const ok = await runStage("storyboard_check");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/重新.{0,4}拆集|重试.{0,4}拆集/.test(text)) {
    const ok = await runStage("split");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/^(拆集|分集|开始拆集|开始分集|重新拆集|重新分集)$/.test(text)) {
    const ok = await runStage("split");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/(跑|开始|生成|执行|提取|做).{0,6}(提资产|资产清单)/.test(text)) {
    const ok = await runStage("assets");
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/^(白膜|预演|白膜预演|开始预演|运行预演)$/.test(text)) {
    const ok = await runStage("previz", { episode: selectedEpisode(state.run) });
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/(跑|开始|生成|执行|做|出).{0,6}分镜/.test(text)) {
    const ok = await runStage("storyboard", { episode: selectedEpisode(state.run) });
    return { ok, busy: !ok && Boolean(activeProcess()) };
  }
  if (/打开.{0,4}分集/.test(text)) return { ok: await openStage("split") };
  if (/打开.{0,4}资产/.test(text)) return { ok: await openStage("assets") };
  if (/打开.{0,4}分镜/.test(text)) return { ok: await openStage("storyboard") };

  if (/^备注/.test(text)) {
    return { ok: await addNote(text.replace(/^备注[:：]?\s*/, "")) };
  }
  const ok = await askAssistant(text);
  return { ok, busy: !ok && state.chatBusy };
}

const DEFAULT_COMPOSER_PLACEHOLDER =
  "直接说：帮我跑提资产 / 确认后继续预演 / 撤回生资产…";

function setRepairTarget(target) {
  if (!target) return;
  state.repairTarget = target;
  $("chat-input").placeholder = `描述要怎么改「${target.name}」…`;
  $("chat-input").focus();
  renderRepairChip();
  updateComposer();
}

function clearRepairTarget() {
  state.repairTarget = null;
  $("chat-input").placeholder = DEFAULT_COMPOSER_PLACEHOLDER;
  renderRepairChip();
  updateComposer();
}

function renderRepairChip() {
  const chip = $("repair-chip");
  if (!chip) return;
  const target = state.repairTarget;
  chip.classList.toggle("hidden", !target);
  if (!target) return;
  $("repair-name").textContent =
    target.name || target.path.split("/").pop() || "当前图片";
  chip.querySelector(".repair-label").textContent = state.repairBusy
    ? "提交中"
    : "返修";
  $("repair-cancel").disabled = Boolean(state.repairBusy);
}

async function submitAssetRepair(text) {
  const target = state.repairTarget;
  if (!state.runId || !target || state.repairBusy) return;
  state.repairBusy = true;
  renderRepairChip();
  try {
    const data = await apiJson("/api/asset_gen/repair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        path: target.path,
        instruction: text,
      }),
    });
    if (!data.ok) throw new Error(data.error || "提交返修失败");
    state.run = data.state;
    updateSummaryFromRun();
    toast("已提交字字动画返修；新图会自动回到候选区");
    clearRepairTarget();
    startAssetPolling();
    renderAll(false);
  } catch (error) {
    $("chat-input").value = text;
    toast(`返修失败：${error.message}`);
  } finally {
    state.repairBusy = false;
    renderRepairChip();
    updateComposer();
  }
}

function enqueueMessage(text) {
  state.messageQueue.push({
    id: `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
    text,
    at: Date.now(),
  });
  saveMessageQueue();
  renderChat(true);
  updateComposer();
  toast("当前工序执行中，指令已排队");
}

function messageQueueKey(runId = state.runId) {
  return `pipeline-message-queue:${runId || ""}`;
}

function saveMessageQueue() {
  if (!state.runId) return;
  try {
    localStorage.setItem(
      messageQueueKey(),
      JSON.stringify(
        state.messageQueue.map((item) => ({
          id: item.id,
          text: item.text,
          at: item.at,
          retryAt: item.retryAt || 0,
        }))
      )
    );
  } catch {}
}

function restoreMessageQueue(runId = state.runId) {
  state.messageQueue = [];
  state.queueProcessing = false;
  if (!runId) return;
  try {
    const items = JSON.parse(localStorage.getItem(messageQueueKey(runId)) || "[]");
    state.messageQueue = Array.isArray(items)
      ? items
          .filter((item) => item && String(item.text || "").trim())
          .map((item) => ({
            id: item.id || `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
            text: String(item.text).trim(),
            at: item.at || Date.now(),
            retryAt: item.retryAt || 0,
            processing: false,
          }))
      : [];
  } catch {
    state.messageQueue = [];
  }
}

function startQueuePump() {
  setInterval(async () => {
    if (!state.run || state.queueProcessing || !state.messageQueue.length) return;
    if (activeProcess() || state.chatBusy) return;
    const item = state.messageQueue[0];
    if (item.retryAt && Date.now() < item.retryAt) return;
    state.queueProcessing = true;
    item.processing = true;
    renderChat(true);
    updateComposer();
    toast(`执行排队指令：${item.text}`);
    let result = { ok: false };
    try {
      result = await handleCommand(item.text);
    } catch (error) {
      toast(`排队指令执行失败：${error.message}`);
    }
    item.processing = false;
    if (result?.busy) {
      item.retryAt = Date.now() + 1500;
      state.queueProcessing = false;
      saveMessageQueue();
      renderChat(false);
      updateComposer();
      return;
    }
    state.messageQueue.shift();
    state.queueProcessing = false;
    saveMessageQueue();
    renderChat(false);
    updateComposer();
  }, 700);
}

function sendComposer() {
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  input.style.height = "24px";
  if (state.repairTarget) {
    return void submitAssetRepair(text);
  }
  const process = activeProcess();
  const parallelStoryboard =
    process?.stage === "asset_gen" &&
    !state.queueProcessing &&
    /出分镜|生成分镜|做分镜/.test(text) &&
    !/确认|质检|检查/.test(text);
  const parallelPreviz =
    process?.stage === "asset_gen" &&
    !state.queueProcessing &&
    previzPrerequisite().ok &&
    /白膜预演|预演|白膜/.test(text) &&
    !/确认|质检|检查/.test(text);
  if (
    (state.queueProcessing && !isQuestionText(text)) ||
    state.chatBusy ||
    (process && !isQuestionText(text) && !parallelStoryboard && !parallelPreviz)
  ) {
    return void enqueueMessage(text);
  }
  void handleCommand(text);
}

function handleAction(action, element) {
  switch (action) {
    case "focus-bg-stage":
      state.focusStage = element.dataset.stage || null;
      renderHeader();
      renderSidebar();
      renderChat(true);
      return;
    case "run-split":
      return void runStage("split");
    case "retry-split":
      return void runStage("split");
    case "apply-split":
      return void runStage("split", { apply: true });
    case "open-split":
      return void openStage("split");
    case "run-split-check":
      return void runStage("split_check");
    case "run-assets":
      return void openAssetRerunModal();
    case "run-previz": {
      const picker = document.querySelector("[data-episode-picker]");
      return void runStage("previz", { episode: picker?.value || selectedEpisode(state.run) });
    }
    case "confirm-previz":
      return void confirmStage("previz");
    case "start-previz-batch":
      return void startPrevizBatch();
    case "rerun-stale-previz":
      return void rerunStalePreviz();
    case "confirm-previz-batch":
      return void confirmPrevizBatch();
    case "rerun-missing-previz":
      return void rerunMissingAssetPreviz();
    case "view-previz":
      return void openViewer("previz", "");
    case "view-previz-all":
      return void openViewer("previz_all", "");
    case "view-files":
      return void openViewer(element.dataset.scope, element.dataset.file || "");
    case "asset-sync":
      return void assetSync();
    case "missing-assets-open":
      return void openMissingAssetsModal();
    case "asset-generate":
      return void openAssetGenerateModal();
    case "asset-open-unfinished":
      return void openAssetGenerateModal({
        types: element.dataset.type ? [element.dataset.type] : undefined,
        status: "unfinished",
      });
    case "asset-regenerate-batch":
      return void openAssetGenerateModal({ regenerate: true });
    case "asset-poll":
      return void assetPoll();
    case "asset-confirm":
      return void confirmAssetGeneration();
    case "asset-approve-group":
      return void approveAssetGroup(element.dataset.group);
    case "asset-review-character":
      return void openAssetGenerateModal({ types: ["character"] });
    case "asset-sync-finals":
      return void syncAssetFinals();
    case "style-anchor":
      return void openStyleModal();
    case "asset-import":
      return void $("asset-import-input").click();
    case "asset-archive":
      return void assetArchive();
    case "open-previz":
      return void openStage("previz");
    case "open-assets":
      return void openStage("assets");
    case "edit-assets":
      return void editStageContent("assets");
    case "confirm-assets":
      return void confirmStage("assets");
    case "run-storyboard": {
      const picker = document.querySelector("[data-episode-picker]");
      return void runStage("storyboard", { episode: picker?.value || selectedEpisode(state.run) });
    }
    case "start-storyboard-batch":
      return void startStoryboardBatch();
    case "open-storyboard-rerun":
      return void openStoryboardRerunModal();
    case "resume-storyboard-batch":
      return void resumeStoryboardBatch();
    case "rerun-stale-storyboards":
      return void rerunStaleStoryboards();
    case "confirm-storyboard-batch":
      return void confirmStoryboardBatch();
    case "retry-storyboard-batch":
      return void retryFailedStoryboards();
    case "queue-storyboard-retry":
      return void queueStoryboardRetry();
    case "edit-storyboard-batch":
      return void editStoryboardBatchEpisode();
    case "open-storyboard-batch":
      return void openStage("storyboard_batch");
    case "edit-storyboard":
      return void editStageContent("storyboard");
    case "confirm-storyboard":
      return void confirmStage("storyboard");
    case "run-storyboard-check":
      return void runStage("storyboard_check");
    case "repair-storyboard":
      return void repairStoryboard();
    case "edit-storyboard-repair":
      return void editStageContent("storyboard_repair");
    case "confirm-storyboard-repair":
      return void confirmStoryboardRepair();
    case "recheck-storyboard-repair":
      return void recheckStoryboardRepair();
    case "discard-storyboard-repair":
      return void discardStoryboardRepair();
    case "next-episode": {
      const episode = element.dataset.episode;
      setEpisode(episode);
      return void runStage("storyboard", { episode });
    }
    case "open-storyboard":
      return void openStage("storyboard");
    case "clear-focus":
      state.focusStage = null;
      renderAll(true);
      return;
    case "cover-plan":
      return void generateCoverPlan();
    case "highlight-run":
      return void runHighlight();
    case "subtitle-refresh":
      state.subtitleLoadedFor = null;
      return void loadSubtitleSummary();
    case "subtitle-check":
      return void checkSubtitleEpisode();
    case "manual-done":
      return void setManualStage(element.dataset.stage, "done");
    case "manual-exec":
      return void runManualExecutor(element.dataset.stage);
    case "manual-exec-apply": {
      const confirmed = window.confirm(
        "这一步会复制一份剪映草稿（原名 + _分集），再往副本里写透明轨。\n" +
          "原稿只读不动，但副本会占几 GB 空间，而且不可撤销。\n\n确定继续吗？"
      );
      if (!confirmed) return;
      return void runManualExecutor(element.dataset.stage, { apply: true });
    }
    case "manual-reset":
      return void setManualStage(element.dataset.stage, "pending");
    case "manual-note": {
      const note = window.prompt("填写产出位置或备注（可留空）", "");
      if (note === null) return;
      return void setManualStage(element.dataset.stage, "done", note);
    }
    case "hanshuang-preflight":
      return void hanshuangPreflight();
    case "hanshuang-dry-run":
      return void hanshuangDryRun();
    case "hanshuang-apply":
      return void hanshuangApply();
    case "hanshuang-backup":
      return void hanshuangBackup();
    case "hanshuang-fix-status":
      return void hanshuangFixStatus();
    case "hanshuang-asset-plan":
      return void hanshuangAssetPlan();
    case "hanshuang-asset-apply":
      return void hanshuangAssetApply();
    case "hanshuang-asset-dedupe":
      return void hanshuangAssetDedupe();
    case "hanshuang-asset-select-visible":
      return hanshuangAssetSelectVisible();
    case "hanshuang-asset-select-unlisted":
      return hanshuangAssetSelectUnlisted();
    case "hanshuang-asset-select-preview":
      return hanshuangAssetSelectPreview();
    case "hanshuang-asset-clear":
      return hanshuangAssetClearSelection();
    case "voice-plan":
      return void voicePlan();
    case "voice-create-group":
      return void voiceCreateGroup();
    case "voice-status":
      return void voiceRefreshStatus();
    case "voice-extract-dry":
      return void voiceExtract(false);
    case "voice-extract-apply":
      return void voiceExtract(true);
    case "qc-scan":
      return void qcScan(element.dataset.limit || 30);
    case "qc-open":
      return void qcOpenReport();
  }
}

async function loadKnowledgeStats() {
  try {
    const data = await apiJson("/api/knowledge/stats");
    if (!data.ok) return;
    $("knowledge-stat").textContent = `规则库 · ${data.rule_docs} 个 MD · 共 ${data.total_files} 个文件`;
  } catch {
    $("knowledge-stat").textContent = "规则库统计读取失败";
  }
}

function renderViewerScopes() {
  const select = $("viewer-scope");
  if (!select) return;
  const scopes = [...VIEWER_SCOPES];
  if (!scopes.some((item) => item.id === state.viewer.scope)) {
    scopes.push({
      id: state.viewer.scope,
      label: VIEWER_SCOPE_LABELS[state.viewer.scope] || state.viewer.scope,
      temporary: true,
    });
  }
  select.innerHTML = scopes.map(
    (item) => `<option value="${item.id}">${item.label}</option>`
  ).join("");
  select.value = state.viewer.scope;
  select.disabled = !state.run;
}

function viewerScopeLabel(scope) {
  return VIEWER_SCOPE_LABELS[scope] ||
    VIEWER_SCOPES.find((item) => item.id === scope)?.label ||
    scope;
}

function fileBadge(item) {
  const suffix = String(item.suffix || "").replace(".", "").toUpperCase();
  if (suffix === "JSON") return "JSON";
  if (suffix === "MD") return "MD";
  if (suffix === "SRT") return "SRT";
  if (suffix === "DOCX") return "DOCX";
  if (suffix === "TXT") return "TXT";
  return suffix || "FILE";
}

function formatSize(bytes) {
  const value = Number(bytes) || 0;
  if (value >= 1048576) return `${(value / 1048576).toFixed(1)} MB`;
  if (value >= 1024) return `${Math.round(value / 1024)} KB`;
  return `${value} B`;
}

function viewerDisplayName(item) {
  if (!item) return "";
  return item.label || item.asset_name || item.name || item.path || "";
}

async function toggleViewer(force = null) {
  if (force === null && state.viewer.open && state.viewer.collapsed) {
    applyViewerCollapsed(false);
    return;
  }
  state.viewer.open = force === null ? !state.viewer.open : Boolean(force);
  $("layout").classList.toggle("viewer-hidden", !state.viewer.open);
  $("toggle-viewer").classList.toggle("active", state.viewer.open);
  $("toggle-viewer").setAttribute("aria-pressed", String(state.viewer.open));
  try {
    localStorage.setItem("viewer-open", state.viewer.open ? "1" : "0");
  } catch {}
  if (!state.viewer.open) return;
  if (!state.run) {
    renderViewerEmpty("添加项目后显示文件。");
    return;
  }
  await loadViewerScope(state.viewer.scope);
}

function applyViewerCollapsed(collapsed) {
  state.viewer.collapsed = Boolean(collapsed);
  $("viewer").classList.toggle("collapsed", state.viewer.collapsed);
  $("layout").classList.toggle("viewer-collapsed", state.viewer.collapsed);
  try {
    localStorage.setItem(
      "viewer-collapsed",
      state.viewer.collapsed ? "1" : "0"
    );
  } catch {}
}

function renderViewerEmpty(message) {
  $("viewer-list").innerHTML = `<div class="viewer-empty">${escapeHtml(message)}</div>`;
  $("viewer-preview").innerHTML = `<div class="viewer-empty">选择文件后在这里预览。</div>`;
  $("viewer-sub").textContent = "当前项目产物";
  $("viewer-open-file").disabled = true;
  $("viewer-wechat")?.classList.add("hidden");
  $("viewer-repair").classList.add("hidden");
  $("viewer-pick-final").classList.add("hidden");
}

function viewerItemsHtml(items) {
  if (!items.length) return `<div class="viewer-empty">这个范围还没有文件。</div>`;
  const images = items.filter((item) => item.is_image);
  const others = items.filter((item) => !item.is_image);
  const grid = images.length
    ? `<div class="viewer-grid">${images
        .map(
          (item) => `<button class="viewer-thumb${
            state.viewer.selected?.path === item.path ? " active" : ""
          }" type="button" data-viewer-path="${escapeHtml(item.path)}" title="${escapeHtml(
            item.path
          )}">
            <img loading="lazy" src="/api/pipeline/file_raw?id=${encodeURIComponent(
              state.runId
            )}&scope=${encodeURIComponent(state.viewer.scope)}&path=${encodeURIComponent(
              item.path
            )}&thumb=1" alt="">
            <span>${escapeHtml(viewerDisplayName(item))}</span>
          </button>`
        )
        .join("")}</div>`
    : "";
  const rows = others
    .map(
      (item) => `<button class="viewer-item${
        state.viewer.selected?.path === item.path ? " active" : ""
      }" type="button" data-viewer-path="${escapeHtml(item.path)}" title="${escapeHtml(
        item.path
      )}">
        <span class="viewer-badge">${fileBadge(item)}</span>
        <span class="viewer-name">${escapeHtml(viewerDisplayName(item))}</span>
        <span class="viewer-size">${formatSize(item.size)}</span>
      </button>`
    )
    .join("");
  return grid + (rows ? `<div class="viewer-rows">${rows}</div>` : "");
}

function viewerVisibleItems() {
  const items = state.viewer.items || [];
  if (state.viewer.scope !== "storyboard_batch") return items;
  const results = state.run?.storyboard_batch?.results || {};
  return items.filter((item) => {
    const match = String(item.name || "").match(/-(\d{2,3})-分镜\.txt$/i);
    return match && results[String(Number(match[1]))]?.ok;
  });
}

function renderViewerList() {
  $("viewer-list").innerHTML = viewerItemsHtml(viewerVisibleItems());
}

async function copyImageForWeChat(scope, path, name, button = null) {
  if (!state.runId || !path) {
    toast("没有可分享的图片");
    return;
  }
  const originalLabel = button?.textContent || "复制图片";
  if (button) {
    button.disabled = true;
    button.textContent = "复制中…";
  }
  try {
    const data = await apiJson("/api/share/copy_image", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        scope,
        path,
        name: name || "",
      }),
    });
    if (!data?.ok) throw new Error(data?.error || "复制失败");
    toast(
      data.hint ||
        `已复制「${name || "图片"}」到剪贴板，打开微信聊天后按 Ctrl+V 发送。`
    );
  } catch (error) {
    toast(`复制图片失败：${error.message}`);
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
  }
}

async function openViewerFile(scope, path) {
  if (!state.runId) return;
  try {
    const data = await apiJson(
      `/api/pipeline/file?id=${encodeURIComponent(state.runId)}&scope=${encodeURIComponent(
        scope
      )}&path=${encodeURIComponent(path)}`
    );
    if (!data.ok) throw new Error(data.error || "文件读取失败");
    state.viewer.selected = { scope, path, data };
    renderViewerList();
    $("viewer-open-file").disabled = false;
    $("viewer-wechat")?.classList.toggle("hidden", data.kind !== "image");
    $("viewer-repair").classList.toggle(
      "hidden",
      !(scope === "asset_gen" && data.kind === "image")
    );
    $("viewer-pick-final").classList.toggle(
      "hidden",
      !(scope === "asset_gen" && path.startsWith("zizi/"))
    );
    const viewerItem = state.viewer.items.find((item) => item.path === path);
    const displayName = viewerDisplayName(viewerItem) || data.name;
    const head = `<div class="viewer-file-head">
      <span class="viewer-badge">${fileBadge(data)}</span>
      <span class="viewer-file-name">${escapeHtml(displayName)}</span>
      <span class="viewer-size">${formatSize(data.size)}</span>
    </div>`;
    if (data.kind === "image") {
      $("viewer-preview").innerHTML = `${head}
        <img class="viewer-large" src="/api/pipeline/file_raw?id=${encodeURIComponent(
          state.runId
        )}&scope=${encodeURIComponent(scope)}&path=${encodeURIComponent(path)}" alt="${escapeHtml(
          data.name
        )}">`;
    } else if (data.kind === "text") {
      $("viewer-preview").innerHTML = `${head}
        <pre class="viewer-text">${escapeHtml(data.content || "")}</pre>
        ${data.truncated ? `<div class="viewer-note">内容较长，已截断显示。</div>` : ""}`;
    } else {
      $("viewer-preview").innerHTML = `${head}
        <div class="viewer-empty">这个格式不能内嵌预览，可用“用系统打开”。${
          data.error ? `<br>${escapeHtml(data.error)}` : ""
        }</div>`;
    }
  } catch (error) {
    toast(`文件读取失败：${error.message}`);
  }
}

async function loadViewerScope(scope, selectPath = "") {
  state.viewer.scope = scope;
  try {
    localStorage.setItem("viewer-scope", scope);
  } catch {}
  renderViewerScopes();
  if (!state.runId) {
    renderViewerEmpty("添加项目后显示文件。");
    return;
  }
  try {
    const data = await apiJson(
      `/api/pipeline/files?id=${encodeURIComponent(state.runId)}&scope=${encodeURIComponent(
        scope
      )}`
    );
    if (!data.ok) throw new Error(data.error || "文件列表读取失败");
    state.viewer.items = data.items || [];
    state.viewer.selected = null;
    $("viewer-wechat")?.classList.add("hidden");
    $("viewer-pick-final").classList.add("hidden");
    $("viewer-repair").classList.add("hidden");
    const visibleItems = viewerVisibleItems();
    $("viewer-sub").textContent = `${viewerScopeLabel(scope)} · ${
      scope === "storyboard_batch"
        ? `${visibleItems.length} 集已完成`
        : `${visibleItems.length} 个文件`
    }`;
    renderViewerList();
    if (selectPath) {
      await openViewerFile(scope, selectPath);
    } else if (
      scope === "previz" ||
      scope === "previz_all" ||
      scope === "asset_gen" ||
      scope === "asset_gen_flat"
    ) {
      const first = state.viewer.items.find((item) => item.is_image);
      if (first) await openViewerFile(scope, first.path);
    } else if (scope === "storyboard_batch") {
      const first =
        viewerVisibleItems().find((item) => item.kind === "text") ||
        viewerVisibleItems()[0];
      if (first) await openViewerFile(scope, first.path);
    } else if (scope === "prompts_current" || scope === "prompts_archive") {
      const preferred =
        (scope === "prompts_current" &&
          state.viewer.items.find((item) => item.path === "提示词台账.md")) ||
        state.viewer.items.find((item) =>
          item.path.includes("README_独立仓归档说明")
        ) ||
        state.viewer.items[0];
      if (preferred) await openViewerFile(scope, preferred.path);
    } else {
      $("viewer-preview").innerHTML = `<div class="viewer-empty">选择左侧文件预览。</div>`;
      $("viewer-open-file").disabled = true;
    }
  } catch (error) {
    renderViewerEmpty(`读取失败：${error.message}`);
  }
}

async function openViewer(scope, path = "") {
  if (!state.run) {
    toast("先添加项目");
    return;
  }
  state.viewer.open = true;
  applyViewerCollapsed(false);
  $("layout").classList.remove("viewer-hidden");
  $("toggle-viewer").classList.add("active");
  $("toggle-viewer").setAttribute("aria-pressed", "true");
  try {
    localStorage.setItem("viewer-open", "1");
  } catch {}
  await loadViewerScope(scope, path);
}

$("step-list").addEventListener("click", (event) => {
  const group = event.target.closest("[data-group]");
  if (group) {
    const key = group.dataset.group;
    if (state.collapsed.has(key)) state.collapsed.delete(key);
    else state.collapsed.add(key);
    saveCollapsed();
    renderSidebar();
    return;
  }
  const step = event.target.closest("[data-stage]");
  if (step) {
    state.focusStage = step.dataset.stage;
    renderHeader();
    renderSidebar();
    renderChat(true);
  }
});

$("artifact-list").addEventListener("click", (event) => {
  const group = event.target.closest("[data-group]");
  if (group) {
    const key = group.dataset.group;
    if (state.collapsed.has(key)) state.collapsed.delete(key);
    else state.collapsed.add(key);
    saveCollapsed();
    renderSidebar();
    return;
  }
  const open = event.target.closest("[data-open]");
  if (open && !open.disabled) openStage(open.dataset.open);
  const focus = event.target.closest("[data-focus-stage]");
  if (focus && !focus.disabled) {
    state.focusStage = focus.dataset.focusStage;
    renderHeader();
    renderSidebar();
    renderChat(true);
  }
});

$("chat-log").addEventListener("click", (event) => {
  const chatImage = event.target.closest("[data-chat-image][data-viewer-path]");
  if (chatImage) {
    event.preventDefault();
    event.stopPropagation();
    void openChatImagePreview(chatImage);
    return;
  }
  const viewerTarget = event.target.closest("[data-viewer-path]");
  if (viewerTarget) {
    openViewer(
      viewerTarget.dataset.viewerScope || "previz",
      viewerTarget.dataset.viewerPath || ""
    );
    return;
  }
  const action = event.target.closest("[data-action]");
  if (action) {
    handleAction(action.dataset.action, action);
    return;
  }
  if (event.target.closest("#empty-add")) openUpload();
});

$("chat-log").addEventListener("change", (event) => {
  const picker = event.target.closest("[data-episode-picker]");
  if (picker) {
    setEpisode(picker.value);
    return;
  }
  const library = event.target.closest("[data-hanshuang-asset-library]");
  if (library) {
    hanshuangAssetLibraryChanged(library.value);
    return;
  }
  const asset = event.target.closest("[data-hanshuang-asset-name]");
  if (asset) {
    const name = asset.dataset.hanshuangAssetName;
    if (asset.checked) state.hanshuangAssetSelected.add(name);
    else state.hanshuangAssetSelected.delete(name);
    renderHanshuangAssetList();
    return;
  }
  const assetType = event.target.closest("[data-hanshuang-asset-type]");
  if (assetType) {
    state.hanshuangAssetType = assetType.value;
    renderHanshuangAssetList();
  }
});

$("chat-log").addEventListener("input", (event) => {
  const search = event.target.closest("[data-hanshuang-asset-search]");
  if (!search) return;
  state.hanshuangAssetFilter = search.value;
  renderHanshuangAssetList();
});

$("toggle-sidebar").addEventListener("click", () => {
  state.sidebarHidden = !state.sidebarHidden;
  $("layout").classList.toggle("sidebar-hidden", state.sidebarHidden);
  localStorage.setItem("pipeline-sidebar-hidden", state.sidebarHidden ? "1" : "0");
});

$("add-project").addEventListener("click", () => openUpload());
$("composer-plus").addEventListener("click", () => openUpload());
$("refresh-runs").addEventListener("click", () => loadRuns(state.runId));

// 视图切换：仪表盘 / 工序。选择记在 localStorage，刷新后保持。
for (const tab of document.querySelectorAll("[data-view]")) {
  tab.addEventListener("click", () => {
    const view = tab.dataset.view;
    if (view === state.view) return;
    setView(view);
  });
}

for (const button of document.querySelectorAll("[data-route-action]")) {
  button.addEventListener("click", () => {
    const action = button.dataset.routeAction;
    if (action === "assets") void openAssetGenerateModal();
    else if (action === "storyboard") {
      state.focusStage = "storyboard";
      setView("workflow");
      renderHeader();
      renderSidebar();
      renderChat(true);
    } else if (action === "members") void openProjectInvite();
  });
}

const topSearchInput = $("global-search-input");
const topSearchBox = document.querySelector(".global-search");
topSearchBox?.addEventListener("click", () => {
  if (window.innerWidth <= 720) {
    topSearchBox.classList.add("is-open");
    topSearchInput?.focus();
  }
});
topSearchInput?.addEventListener("input", () => renderTopSearch(topSearchInput.value));
topSearchInput?.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    topSearchInput.value = "";
    renderTopSearch("");
    topSearchBox?.classList.remove("is-open");
    topSearchInput.blur();
    return;
  }
  if (event.key === "Enter") {
    const first = $("global-search-results")?.querySelector("[data-search-kind]");
    if (!first) return;
    event.preventDefault();
    activateTopSearch(first.dataset.searchKind, first.dataset.searchId);
  }
});

$("global-search-results")?.addEventListener("click", (event) => {
  const item = event.target.closest("[data-search-kind]");
  if (!item) return;
  activateTopSearch(item.dataset.searchKind, item.dataset.searchId);
});

document.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    topSearchInput?.focus();
    if (topSearchInput?.value) renderTopSearch(topSearchInput.value);
  }
});

document.addEventListener("click", (event) => {
  if (!event.target.closest(".global-search")) {
    renderTopSearch("");
    topSearchBox?.classList.remove("is-open");
  }
});

// 委托挂在 #dashboard-view 上（不是 dash-chips）：侧栏那个
// 「邀请成员进这部剧」大按钮也在仪表盘里，挂在 chips 上它就点不动。
$("dashboard-view").addEventListener("click", (event) => {
  const button = event.target.closest("[data-dash-action]");
  if (!button) return;
  const action = button.dataset.dashAction;
  if (action === "visibility") void toggleProjectVisibility();
  else if (action === "invite") void openProjectInvite();
  else if (action === "add") openUpload();
  else if (action === "style") void openStyleModal();
});

$("theme-toggle").addEventListener("click", () => {
  applyTheme(
    document.documentElement.dataset.theme === "dark" ? "light" : "dark"
  );
});
$("open-asset-gen").addEventListener("click", () => openAssetGenerateModal());
$("agent-trigger").addEventListener("click", toggleAgentPopover);
$("task-trigger").addEventListener("click", () => {
  $("agent-popover").classList.add("hidden");
  stopAgentClockIfIdle();
  openSubtasksModal();
});
$("agent-popover-all").addEventListener("click", () => {
  $("agent-popover").classList.add("hidden");
  stopAgentClockIfIdle();
  openSubtasksModal();
});
$("agent-popover-list").addEventListener("click", (event) => {
  const row = event.target.closest("[data-agent-episode]");
  if (!row) return;
  event.stopPropagation();
  openAgentModal(row.dataset.agentEpisode);
});
$("agent-back").addEventListener("click", () => closeModal("agent-modal"));
$("agent-close").addEventListener("click", () => closeModal("agent-modal"));
$("agent-open-content").addEventListener("click", () => {
  if (!state.agentEpisode) return;
  editStageContent("storyboard", state.agentEpisode);
});
$("agent-send").addEventListener("click", sendAgentMessage);
$("agent-input").addEventListener("input", (event) => {
  const input = event.target;
  input.style.height = "26px";
  input.style.height = `${Math.min(input.scrollHeight, 120)}px`;
});
$("agent-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendAgentMessage();
  }
});
$("prompt-library").addEventListener("click", () => openPromptLibrary());
$("style-anchor").addEventListener("click", () => openStyleModal());
$("project-trigger").addEventListener("click", (event) => {
  event.stopPropagation();
  toggleProjectMenu();
});
$("project-menu").addEventListener("click", (event) => {
  const project = event.target.closest("[data-project-run]");
  if (project) {
    closeProjectMenu();
    $("drama-select").value = project.dataset.projectRun;
    void loadRun(project.dataset.projectRun);
    return;
  }
  if (event.target.closest("#project-menu-recovery")) {
    closeProjectMenu();
    openRecoveryModal();
  }
});
document.addEventListener("click", (event) => {
  if (!event.target.closest(".project-switcher")) closeProjectMenu();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeProjectMenu();
});
$("recovery-style-apply").addEventListener("click", () => {
  void applyRecoveryStyle();
});
$("recovery-stage-apply").addEventListener("click", () => {
  void applyRecoveryStage();
});

$("toggle-viewer").addEventListener("click", () => toggleViewer());
$("viewer-collapse").addEventListener("click", () => {
  applyViewerCollapsed(true);
});
$("viewer-rail").addEventListener("click", () => {
  applyViewerCollapsed(false);
});
$("viewer-close").addEventListener("click", () => toggleViewer(false));
$("viewer-refresh").addEventListener("click", () =>
  loadViewerScope(state.viewer.scope, state.viewer.selected?.path || "")
);
$("viewer-scope").addEventListener("change", (event) =>
  loadViewerScope(event.target.value)
);
$("viewer-list").addEventListener("click", (event) => {
  const target = event.target.closest("[data-viewer-path]");
  if (target) {
    openViewerFile(state.viewer.scope, target.dataset.viewerPath);
  }
});
$("viewer-open-folder").addEventListener("click", () => {
  if (!state.run) return toast("先添加项目");
  openStage(state.viewer.scope);
});
$("viewer-open-file").addEventListener("click", async () => {
  const selected = state.viewer.selected;
  if (!selected) return;
  try {
    const data = await apiJson("/api/pipeline/open_file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        scope: selected.scope,
        path: selected.path,
      }),
    });
    if (!data.ok) toast(data.error || "打开失败");
  } catch (error) {
    toast(`打开失败：${error.message}`);
  }
});

$("viewer-wechat")?.addEventListener("click", () => {
  const selected = state.viewer.selected;
  if (!selected || selected.data?.kind !== "image") {
    toast("当前不是图片");
    return;
  }
  void copyImageForWeChat(
    selected.scope,
    selected.path,
    selected.data?.name || selected.path,
    $("viewer-wechat")
  );
});

$("viewer-repair").addEventListener("click", () => {
  const selected = state.viewer.selected;
  if (!selected || selected.scope !== "asset_gen") return;
  const item = state.viewer.items.find((entry) => entry.path === selected.path);
  setRepairTarget({
    path: selected.path,
    name: viewerDisplayName(item) || selected.data?.name || selected.path,
  });
  toast("已锁定图片；在底部对话框描述要怎么改");
});

$("repair-cancel").addEventListener("click", () => {
  if (state.repairBusy) return;
  clearRepairTarget();
});

$("viewer-pick-final").addEventListener("click", async () => {
  const selected = state.viewer.selected;
  if (!selected || selected.scope !== "asset_gen") return;
  try {
    const data = await apiJson("/api/asset_gen/pick", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.runId, path: selected.path }),
    });
    if (!data.ok) throw new Error(data.error || "设为终稿失败");
    state.run = data.state;
    const finals = data.result?.user_final || [];
    const chosen = finals.filter((item) => item.source === "zizi").slice(-1)[0];
    await loadViewerScope("asset_gen", chosen?.rel || "");
    renderAll(true);
    toast("已设为终稿，归档时使用这张");
  } catch (error) {
    toast(`设为终稿失败：${error.message}`);
  }
});

$("profile").addEventListener("click", (event) => {
  event.stopPropagation();
  $("profile-popover").classList.toggle("hidden");
});

$("open-account").addEventListener("click", () => {
  void openAccountModal();
});
$("account-save").addEventListener("click", () => {
  void saveAccountProfile();
});
$("account-password-save").addEventListener("click", () => {
  void saveAccountPassword();
});
$("security-banner-action").addEventListener("click", () => {
  void openAccountModal();
});
$("account-logout").addEventListener("click", () => {
  void logoutAccount();
});
$("device-refresh").addEventListener("click", () => {
  void loadDeviceScan(true);
});
$("env-check-refresh").addEventListener("click", () => {
  void loadEnvCheck();
});
$("env-check-copy").addEventListener("click", () => {
  void copyEnvCheck();
});
$("team-refresh").addEventListener("click", () => {
  void loadTeam();
});
$("team-invite-create").addEventListener("click", () => {
  void createTeamInvite();
});
$("team-members").addEventListener("change", (event) => {
  const select = event.target.closest("[data-team-role]");
  if (select) void changeTeamRole(select.dataset.teamRole, select.value);
});
$("team-members").addEventListener("click", (event) => {
  const button = event.target.closest("[data-team-remove]");
  if (button) void removeTeamMember(button.dataset.teamRemove);
});
$("project-visibility-toggle").addEventListener("click", () => {
  void toggleProjectVisibility();
});
$("project-invite-open").addEventListener("click", () => {
  void openProjectInvite();
});
$("project-invite-create").addEventListener("click", () => {
  void createProjectInviteCode();
});
$("invite-arrive-accept")?.addEventListener("click", () => {
  void answerPendingInvite(true);
});
$("invite-arrive-decline")?.addEventListener("click", () => {
  void answerPendingInvite(false);
});
$("device-list").addEventListener("click", (event) => {
  const target = event.target.closest("[data-device-open]");
  if (target) void openDeviceDirectory(target.dataset.deviceOpen);
});
$("device-agent-hint").addEventListener("click", (event) => {
  if (event.target.closest("[data-device-agent-download]")) {
    window.location.href = "/api/device/client_package";
    return;
  }
  if (event.target.closest("[data-device-agent-exe]")) {
    window.location.href = "/api/device/client_exe";
    return;
  }
  if (event.target.closest("[data-device-agent-token]")) {
    void copyDeviceToken();
  }
});
$("login-submit").addEventListener("click", () => {
  void loginAccount();
});
$("login-password").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    void loginAccount();
  }
});
$("login-join-submit").addEventListener("click", () => {
  void registerWithInvite();
});
$("login-join-password").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    void registerWithInvite();
  }
});

$("open-rules").addEventListener("click", async () => {
  try {
    const data = await apiJson("/api/knowledge/open", { method: "POST" });
    if (!data.ok) toast(data.error || "打开失败");
  } catch (error) {
    toast(`打开失败：${error.message}`);
  }
});

// 窄屏下顶部那几个按钮收进了头像菜单（宽屏仍然在原位）
function closeProfilePopover() {
  $("profile-popover").classList.add("hidden");
}

$("more-viewer").addEventListener("click", () => {
  closeProfilePopover();
  toggleViewer();
});
$("more-theme").addEventListener("click", () => {
  closeProfilePopover();
  applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
});
$("more-visibility").addEventListener("click", () => {
  closeProfilePopover();
  void toggleProjectVisibility();
});
$("more-invite").addEventListener("click", () => {
  closeProfilePopover();
  void openProjectInvite();
});

document.addEventListener("click", (event) => {
  if (!event.target.closest("#profile") && !event.target.closest("#profile-popover")) {
    $("profile-popover").classList.add("hidden");
  }
  if (!event.target.closest(".activity-wrap")) {
    $("agent-popover").classList.add("hidden");
  }
  const close = event.target.closest("[data-close]");
  if (close) closeModal(close.dataset.close);
  if (event.target.classList.contains("modal")) {
    closeModal(event.target.id);
  }
});

document.addEventListener("change", (event) => {
  if (!event.target.matches("[data-hanshuang-grouping]")) return;
  const input = document.querySelector("[data-hanshuang-custom-groups]");
  if (input) input.disabled = event.target.value !== "custom";
});

$("drama-select").addEventListener("change", (event) => {
  closeProjectMenu();
  if (event.target.value) loadRun(event.target.value);
});

$("model-select").addEventListener("change", (event) => {
  state.model = event.target.value;
  localStorage.setItem("pipeline-model", state.model);
  renderModelStatus();
  renderAll();
});
$("model-api-manager").addEventListener("click", () => {
  void openModelApiModal();
});
$("model-api-save").addEventListener("click", () => {
  void saveModelApi();
});
$("model-check-all").addEventListener("click", () => {
  void checkModelApi();
});
$("model-api-list").addEventListener("click", (event) => {
  const check = event.target.closest("[data-model-api-check]");
  if (check) {
    void checkModelApi(check.dataset.modelApiCheck);
    return;
  }
  const edit = event.target.closest("[data-model-api-edit]");
  if (edit) fillModelApiForm(edit.dataset.modelApiEdit);
});

$("auto-run").addEventListener("change", (event) => {
  state.autoRun = event.target.checked;
  localStorage.setItem("pipeline-auto", state.autoRun ? "1" : "0");
  renderHeader();
});

$("send").addEventListener("click", sendComposer);

$("chat-input").addEventListener("input", (event) => {
  const input = event.target;
  input.style.height = "24px";
  input.style.height = `${Math.min(input.scrollHeight, 140)}px`;
  // 输入框长高后要立刻重算底部留白：--dash-composer-space 只会在
  // renderAll / resize 时更新，敲字时没人通知它，卡片会被抬高的输入条压住。
  syncComposerOffset();
});

$("chat-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendComposer();
  }
});

$("file-drop").addEventListener("click", () => $("file-input").click());
$("file-input").addEventListener("change", (event) => {
  const file = event.target.files?.[0];
  if (file) openUpload(file);
});
$("upload-start").addEventListener("click", submitUpload);
$("asset-generate-start").addEventListener("click", startAssetGenerate);
$("asset-quick-modify-submit").addEventListener("click", () => {
  void submitAssetQuickModify();
});
$("asset-quick-modify-input").addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
    event.preventDefault();
    void submitAssetQuickModify();
  }
});
$("missing-assets-list").addEventListener("change", (event) => {
  const checkbox = event.target.closest("[data-missing-select]");
  if (checkbox) {
    const name = checkbox.dataset.missingSelect;
    if (checkbox.checked) state.missingSelected.add(name);
    else state.missingSelected.delete(name);
    updateMissingSelectionState();
    return;
  }
  const type = event.target.closest("[data-missing-type]");
  if (type) {
    state.missingTypeOverrides[type.dataset.missingType] = type.value;
  }
});
$("missing-assets-search").addEventListener("input", () =>
  renderMissingAssetsModal()
);
$("missing-select-pending").addEventListener("click", () => {
  for (const item of state.missingReport?.items || []) {
    if (item.status === "pending") state.missingSelected.add(item.name);
  }
  renderMissingAssetsModal();
});
$("missing-clear").addEventListener("click", () => {
  state.missingSelected.clear();
  renderMissingAssetsModal();
});
$("missing-apply").addEventListener("click", () => {
  void applyMissingAssets();
});
$("missing-rerun").addEventListener("click", () => {
  void rerunMissingAssetStoryboards();
});
$("storyboard-rerun-list").addEventListener("change", (event) => {
  const checkbox = event.target.closest("[data-storyboard-rerun-episode]");
  if (!checkbox) return;
  const episode = checkbox.dataset.storyboardRerunEpisode;
  if (checkbox.checked) state.storyboardRerunSelected.add(episode);
  else state.storyboardRerunSelected.delete(episode);
  renderStoryboardRerunModal();
});
$("storyboard-rerun-search").addEventListener("input", () =>
  renderStoryboardRerunModal()
);
$("storyboard-rerun-failed").addEventListener("click", () => {
  const batch = state.run?.storyboard_batch || {};
  state.storyboardRerunSelected = new Set(
    Object.values(batch.results || {})
      .filter((item) => !item.ok)
      .map((item) => String(item.episode).padStart(2, "0"))
  );
  renderStoryboardRerunModal();
});
$("storyboard-rerun-dirty").addEventListener("click", () => {
  const batch = state.run?.storyboard_batch || {};
  state.storyboardRerunSelected = new Set(
    (batch.asset_dirty_episodes || []).map((episode) =>
      String(episode).padStart(2, "0")
    )
  );
  renderStoryboardRerunModal();
});
$("storyboard-rerun-all").addEventListener("click", () => {
  state.storyboardRerunSelected = new Set(episodeOptions(state.run));
  renderStoryboardRerunModal();
});
$("storyboard-rerun-clear").addEventListener("click", () => {
  state.storyboardRerunSelected.clear();
  renderStoryboardRerunModal();
});
$("storyboard-rerun-start").addEventListener("click", () => {
  void rerunStoryboardEpisodes(
    [...state.storyboardRerunSelected],
    "选中的"
  );
});
$("storyboard-rerun-everything").addEventListener("click", () => {
  void rerunStoryboardEpisodes(episodeOptions(state.run), "全部");
});
$("asset-picker-list").addEventListener("change", (event) => {
  const checkbox = event.target.closest("[data-asset-key]");
  if (!checkbox) return;
  const key = checkbox.dataset.assetKey;
  if (checkbox.checked) state.assetGenSelected.add(key);
  else state.assetGenSelected.delete(key);
  checkbox
    .closest(".asset-picker-row, .asset-picker-card")
    ?.classList.toggle("selected", checkbox.checked);
  const selected = state.assetGenSelected.size;
  $("asset-picker-count").textContent = `筛选 ${
    filteredAssetEntities().length
  } / 共 ${state.assetGenEntities.length} · 已选 ${selected}`;
  $("asset-selected-count").textContent = `已选 ${selected} 个`;
});
$("asset-picker-list").addEventListener("click", (event) => {
  const imageView = event.target.closest("[data-asset-image-view]");
  if (imageView) {
    event.preventDefault();
    event.stopPropagation();
    openAssetQuickPreview(imageView.dataset.assetImageView);
    return;
  }
  const quickModify = event.target.closest("[data-asset-quick-modify]");
  if (quickModify) {
    event.preventDefault();
    event.stopPropagation();
    quickModifyAsset(quickModify.dataset.assetQuickModify);
    return;
  }
  const enhance = event.target.closest("[data-asset-enhance]");
  if (enhance) {
    event.preventDefault();
    event.stopPropagation();
    void enhanceAsset(enhance.dataset.assetEnhance);
    return;
  }
  const photoshop = event.target.closest("[data-asset-photoshop]");
  if (photoshop) {
    event.preventDefault();
    event.stopPropagation();
    void editAssetInPhotoshop(photoshop.dataset.assetPhotoshop);
    return;
  }
  const preview = event.target.closest("[data-asset-preview-candidate]");
  if (preview) {
    event.preventDefault();
    event.stopPropagation();
    state.assetCandidatePreview[preview.dataset.assetPreviewCandidate] =
      preview.dataset.rel || "";
    renderAssetPicker();
    return;
  }
  const confirmCandidate = event.target.closest("[data-asset-confirm-candidate]");
  if (confirmCandidate) {
    event.preventDefault();
    event.stopPropagation();
    const key = confirmCandidate.dataset.assetConfirmCandidate;
    const relative = state.assetCandidatePreview[key] || "";
    if (relative) void pickAssetCandidate(key, relative);
    return;
  }
  const candidateView = event.target.closest("[data-asset-view-candidate]");
  if (candidateView) {
    event.preventDefault();
    event.stopPropagation();
    openAssetCandidatePreview(
      candidateView.dataset.assetViewCandidate,
      candidateView.dataset.rel
    );
    return;
  }
  const reopen = event.target.closest("[data-asset-reopen-candidate]");
  if (reopen) {
    event.preventDefault();
    event.stopPropagation();
    state.assetCandidateExpanded.add(reopen.dataset.assetReopenCandidate);
    renderAssetPicker();
    return;
  }
  const collapse = event.target.closest("[data-asset-collapse-candidate]");
  if (collapse) {
    event.preventDefault();
    event.stopPropagation();
    state.assetCandidateExpanded.delete(collapse.dataset.assetCollapseCandidate);
    renderAssetPicker();
    return;
  }
  const view = event.target.closest("[data-asset-view]");
  if (view) {
    event.preventDefault();
    event.stopPropagation();
    openAssetQuickPreview(view.dataset.assetView);
    return;
  }
  const card = event.target.closest(".asset-picker-card, .asset-picker-row");
  if (!card || event.target.closest("button, input, label, .asset-candidate-strip")) return;
  const checkbox = card.querySelector("[data-asset-key]");
  if (!checkbox) return;
  checkbox.checked = !checkbox.checked;
  checkbox.dispatchEvent(new Event("change", { bubbles: true }));
});
$("asset-preview-close").addEventListener("click", closeAssetQuickPreview);
$("asset-preview-prev").addEventListener("click", () => stepAssetPreview(-1));
$("asset-preview-next").addEventListener("click", () => stepAssetPreview(1));
$("asset-preview-zoom")?.addEventListener("click", resetAssetPreviewZoom);

const assetPreviewCanvas = $("asset-preview-canvas");
let assetPreviewDrag = null;
let assetPreviewGestureZoom = 1;

if (assetPreviewCanvas) {
assetPreviewCanvas.addEventListener(
  "wheel",
  (event) => {
    if (!event.ctrlKey) return;
    event.preventDefault();
    const rect = assetPreviewCanvas.getBoundingClientRect();
    let delta = event.deltaY;
    if (event.deltaMode === 1) delta *= 16;
    else if (event.deltaMode === 2) delta *= rect.height;
    const factor = Math.exp(-delta * 0.002);
    setAssetPreviewZoom(
      state.assetPreviewZoom * factor,
      event.clientX,
      event.clientY
    );
  },
  { passive: false }
);

assetPreviewCanvas.addEventListener("gesturestart", (event) => {
  event.preventDefault();
  assetPreviewGestureZoom = state.assetPreviewZoom;
});
assetPreviewCanvas.addEventListener("gesturechange", (event) => {
  event.preventDefault();
  setAssetPreviewZoom(
    assetPreviewGestureZoom * Number(event.scale || 1),
    event.clientX,
    event.clientY
  );
});

assetPreviewCanvas.addEventListener("pointerdown", (event) => {
  if (
    state.assetPreviewZoom <= 1.001 ||
    event.button !== 0 ||
    event.target.closest("button")
  ) {
    return;
  }
  event.preventDefault();
  assetPreviewDrag = {
    pointerId: event.pointerId,
    clientX: event.clientX,
    clientY: event.clientY,
    panX: state.assetPreviewPanX,
    panY: state.assetPreviewPanY,
  };
  assetPreviewCanvas.setPointerCapture(event.pointerId);
  assetPreviewCanvas.classList.add("dragging");
});

assetPreviewCanvas.addEventListener("pointermove", (event) => {
  if (!assetPreviewDrag || event.pointerId !== assetPreviewDrag.pointerId) {
    return;
  }
  state.assetPreviewPanX =
    assetPreviewDrag.panX + event.clientX - assetPreviewDrag.clientX;
  state.assetPreviewPanY =
    assetPreviewDrag.panY + event.clientY - assetPreviewDrag.clientY;
  renderAssetPreviewZoom();
});

function finishAssetPreviewDrag(event) {
  if (!assetPreviewDrag || event.pointerId !== assetPreviewDrag.pointerId) return;
  assetPreviewDrag = null;
  assetPreviewCanvas.classList.remove("dragging");
  if (assetPreviewCanvas.hasPointerCapture(event.pointerId)) {
    assetPreviewCanvas.releasePointerCapture(event.pointerId);
  }
}

assetPreviewCanvas.addEventListener("pointerup", finishAssetPreviewDrag);
assetPreviewCanvas.addEventListener("pointercancel", finishAssetPreviewDrag);
assetPreviewCanvas.addEventListener("dblclick", (event) => {
  event.preventDefault();
  resetAssetPreviewZoom();
});
}

$("asset-preview-pick").addEventListener("click", () => {
  const slide = currentAssetPreviewSlide();
  if (slide) void pickAssetCandidate(slide.key, slide.relative);
});
$("asset-preview-modify").addEventListener("click", () => {
  const slide = currentAssetPreviewSlide();
  if (slide) quickModifyAsset(slide.key, slide.relative);
});
$("asset-preview-enhance").addEventListener("click", () => {
  const slide = currentAssetPreviewSlide();
  if (slide) void enhanceAsset(slide.key, slide.relative);
});
$("asset-preview-photoshop").addEventListener("click", () => {
  const slide = currentAssetPreviewSlide();
  if (slide) void editAssetInPhotoshop(slide.key, slide.relative);
});
$("asset-preview-wechat")?.addEventListener("click", () => {
  const slide = currentAssetPreviewSlide();
  if (!slide) return;
  void copyImageForWeChat(
    slide.scope || "asset_gen",
    slide.relative,
    slide.item?.name || "图片",
    $("asset-preview-wechat")
  );
});
$("asset-preview-versions").addEventListener("click", showCurrentAssetVersions);
$("asset-quick-preview").addEventListener("click", (event) => {
  if (event.target === $("asset-quick-preview")) closeAssetQuickPreview();
});
$("asset-search").addEventListener("input", () => renderAssetPicker());
$("asset-status-filter").addEventListener("change", () => renderAssetPicker());
$("asset-view-list").addEventListener("click", () => {
  state.assetViewMode = "list";
  localStorage.setItem("asset-view-mode", "list");
  renderAssetPicker();
});
$("asset-view-grid").addEventListener("click", () => {
  state.assetViewMode = "grid";
  localStorage.setItem("asset-view-mode", "grid");
  renderAssetPicker();
});
for (const id of ["asset-type-character", "asset-type-location", "asset-type-item"]) {
  $(id).addEventListener("change", () => renderAssetPicker());
}
$("asset-select-ungenerated").addEventListener("click", () => {
  for (const item of state.assetGenEntities) {
    if (!item.has_candidate && !item.has_final && !item.in_progress) {
      state.assetGenSelected.add(assetEntityKey(item));
    }
  }
  renderAssetPicker();
});
$("asset-sync-finals").addEventListener("click", () => {
  const items = state.assetGenEntities
    .filter((item) => state.assetGenSelected.has(assetEntityKey(item)))
    .map((item) => ({
      entity_type: item.entity_type,
      entity_id: item.entity_id,
      name: item.name,
    }));
  if (!items.length) return toast("先选择要同步终稿的资产");
  syncAssetFinals(items);
});
$("asset-share").addEventListener("click", () => {
  void shareSelectedAssets();
});
$("asset-share-download").addEventListener("click", downloadAssetShare);
$("asset-share-open-folder").addEventListener("click", () => {
  void openAssetShareFolder();
});
$("asset-pick-selected").addEventListener("click", () => {
  void bulkPickSelectedCandidates();
});
$("asset-sync-all").addEventListener("click", () => {
  void syncAllAssetsToZizi();
});
$("asset-select-visible").addEventListener("click", () => {
  for (const item of filteredAssetEntities()) {
    state.assetGenSelected.add(assetEntityKey(item));
  }
  renderAssetPicker();
});
$("asset-character-reopen").addEventListener("click", () => {
  reopenAllCharacterFinals();
});
$("asset-clear").addEventListener("click", () => {
  state.assetGenSelected.clear();
  renderAssetPicker();
});
$("asset-final-json").addEventListener("click", (event) => {
  event.stopPropagation();
  showAssetJsonMenu(event.currentTarget);
});
for (const input of document.querySelectorAll('input[name="asset-hanshuang-region"]')) {
  input.addEventListener("change", renderHanshuangBundleOptions);
}
$("asset-hanshuang-zip").addEventListener("click", () => {
  const selectedOnly = state.assetGenSelected.size > 0;
  const options = selectedHanshuangBundleOptions();
  closeModal("asset-hanshuang-modal");
  void hanshuangBundleAction(selectedOnly, false, options);
});
$("asset-hanshuang-import").addEventListener("click", () => {
  const selectedOnly = state.assetGenSelected.size > 0;
  const options = selectedHanshuangBundleOptions();
  closeModal("asset-hanshuang-modal");
  void hanshuangBundleAction(selectedOnly, true, options);
});
$("asset-history-open").addEventListener("click", () => {
  void openAssetHistoryModal();
});
for (const input of document.querySelectorAll('input[name="asset-preserve-mode"]')) {
  input.addEventListener("change", renderAssetRerunOptions);
}
$("asset-rerun-start").addEventListener("click", () => {
  const preserveAssets = document.querySelector('input[name="asset-preserve-mode"]:checked')?.value || "protagonists";
  closeModal("asset-rerun-modal");
  void runStage("assets", { preserveAssets });
});
for (const id of ["asset-history-version", "asset-history-type"]) {
  $(id).addEventListener("change", renderAssetHistory);
}
$("asset-history-search").addEventListener("input", renderAssetHistory);
$("asset-history-list").addEventListener("change", (event) => {
  const checkbox = event.target.closest("[data-asset-history-key]");
  if (!checkbox) return;
  if (checkbox.checked) state.assetHistorySelected.add(checkbox.dataset.assetHistoryKey);
  else state.assetHistorySelected.delete(checkbox.dataset.assetHistoryKey);
  renderAssetHistory();
});
$("asset-history-select-visible").addEventListener("click", () => {
  for (const item of filteredAssetHistory()) state.assetHistorySelected.add(assetHistoryKey(item));
  renderAssetHistory();
});
$("asset-history-clear").addEventListener("click", () => {
  state.assetHistorySelected.clear();
  renderAssetHistory();
});
$("asset-history-restore").addEventListener("click", () => void restoreAssetHistory(false));
$("asset-history-restore-generate").addEventListener("click", () => void restoreAssetHistory(true));
$("asset-import-input").addEventListener("change", (event) => {
  const files = [...(event.target.files || [])];
  event.target.value = "";
  importAssetFinals(files);
});
$("style-add-image").addEventListener("click", () => $("style-file-input").click());
$("style-file-input").addEventListener("change", (event) => {
  const files = [...(event.target.files || [])];
  event.target.value = "";
  uploadStyleFiles(files);
});
$("style-image-grid").addEventListener("click", (event) => {
  const remove = event.target.closest("[data-style-remove]");
  if (!remove || !state.styleDraft || state.styleBusy) return;
  state.styleDraft.images = state.styleDraft.images.filter(
    (item) => item.name !== remove.dataset.styleRemove
  );
  renderStyleImages();
});
$("style-image-history-grid").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-library-image]");
  if (!button || state.styleBusy) return;
  const name = button.dataset.libraryImage;
  const images = state.styleDraft?.images || [];
  const index = images.findIndex(
    (image) => image.library_name === name || image.name === name
  );
  if (index >= 0) {
    images.splice(index, 1);
    renderStyleImages();
    renderStyleImageHistory();
    return;
  }
  if (images.length >= 4) return toast("最多 4 张垫图");
  state.styleBusy = true;
  renderStyleImages();
  try {
    const data = await apiJson("/api/style/library/use", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: state.runId, name }),
    });
    if (!data.ok) throw new Error(data.error || "载入历史垫图失败");
    data.image.library_name = data.library_name || name;
    state.styleDraft.images.push(data.image);
    toast("已从历史垫图库加入 1 张");
  } catch (error) {
    toast(`载入历史垫图失败：${error.message}`);
  } finally {
    state.styleBusy = false;
    renderStyleImages();
    renderStyleImageHistory();
  }
});
$("style-character-version").addEventListener("change", (event) => {
  const item = (state.stylePromptItems || []).find(
    (entry) => entry.id === event.target.value
  );
  if (!item) return;
  $("style-prompt-character").value = item.prompt;
  toast(`已载入人物提示词：${item.name}`);
});
$("style-prompt-character").addEventListener("input", () => {
  renderStylePromptVersions();
});
$("style-character-save-version").addEventListener("click", async () => {
  if (state.styleBusy) return;
  const prompt = $("style-prompt-character").value.trim();
  if (!prompt) return toast("人物提示词为空");
  const defaultName = `人物提示词 v${(state.stylePromptItems || []).length + 1}`;
  const name = window.prompt("这个版本的名称", defaultName);
  if (name === null) return;
  state.styleBusy = true;
  try {
    const data = await apiJson("/api/style/prompts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim() || defaultName, prompt }),
    });
    if (!data.ok) throw new Error(data.error || "保存版本失败");
    state.stylePromptItems = [
      data.item,
      ...(state.stylePromptItems || []).filter(
        (item) => item.id !== data.item.id
      ),
    ];
    renderStylePromptVersions();
    $("style-character-version").value = data.item.id;
    toast(data.existing ? "这个版本已存在" : `已保存版本：${data.item.name}`);
  } catch (error) {
    toast(`保存版本失败：${error.message}`);
  } finally {
    state.styleBusy = false;
  }
});
$("style-save").addEventListener("click", saveStylePreset);
$("prompt-library-modal").addEventListener("click", (event) => {
  const item = event.target.closest("[data-prompt-path]");
  if (!item) return;
  loadPromptPreview(item.dataset.promptScope, item.dataset.promptPath);
});
$("prompt-open-system").addEventListener("click", async () => {
  const selected = state.promptLibrary.selected;
  if (!selected) return;
  try {
    const data = await apiJson("/api/pipeline/open_file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.runId,
        scope: selected.scope,
        path: selected.path,
      }),
    });
    if (!data.ok) toast(data.error || "打开失败");
  } catch (error) {
    toast(`打开失败：${error.message}`);
  }
});
$("prompt-open-viewer").addEventListener("click", () => {
  const selected = state.promptLibrary.selected;
  if (!selected) return;
  closeModal("prompt-library-modal");
  openViewer(selected.scope, selected.path);
});
$("subtasks-modal").addEventListener("click", (event) => {
  const create = event.target.closest("[data-subtask]");
  if (create) {
    handleSubtaskCreate(create.dataset.subtask);
    return;
  }
  const open = event.target.closest("[data-subtask-open]");
  if (open) handleSubtaskOpen(open.dataset.subtaskOpen);
});
const styleModalCard = $("style-modal").querySelector(".modal-card");
$("style-modal").addEventListener("dragover", (event) => {
  if (!event.dataTransfer?.types?.includes("Files")) return;
  event.preventDefault();
  styleModalCard.classList.add("dragging");
});
$("style-modal").addEventListener("dragleave", (event) => {
  if (event.target !== $("style-modal")) return;
  styleModalCard.classList.remove("dragging");
});
$("style-modal").addEventListener("drop", (event) => {
  const files = [...(event.dataTransfer?.files || [])].filter((file) =>
    file.type.startsWith("image/")
  );
  if (!files.length) return;
  event.preventDefault();
  styleModalCard.classList.remove("dragging");
  uploadStyleFiles(files);
});
$("edit-save").addEventListener("click", saveEditContent);
$("edit-content").addEventListener("input", updateEditCount);

document.addEventListener("keydown", (event) => {
  if (!$("asset-quick-preview").classList.contains("hidden")) {
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      return stepAssetPreview(-1);
    }
    if (event.key === "ArrowRight") {
      event.preventDefault();
      return stepAssetPreview(1);
    }
  }
  if (event.key !== "Escape") return;
  if (!$("asset-quick-preview").classList.contains("hidden")) {
    closeAssetQuickPreview();
    return;
  }
  // 按 DOM 顺序取最后一个打开的弹窗：它就是视觉上最上面那层。
  // 原来这里是一串 if/else 硬编码，18 个弹窗只有 13 个在里面，
  // 资产库、模型 API、撤回、分享、快速修改按 Esc 没反应。
  const openModals = [...document.querySelectorAll(".modal")].filter(
    (node) => !node.classList.contains("hidden")
  );
  const topModal = openModals[openModals.length - 1];
  if (topModal && topModal.id) {
    event.preventDefault();
    closeModal(topModal.id);
  }
});

let dragDepth = 0;
document.addEventListener("dragenter", (event) => {
  if (!$("style-modal").classList.contains("hidden")) return;
  if (!event.dataTransfer?.types?.includes("Files")) return;
  dragDepth += 1;
  $("drop-overlay").classList.add("show");
});
document.addEventListener("dragover", (event) => {
  if (!$("style-modal").classList.contains("hidden")) return;
  if (event.dataTransfer?.types?.includes("Files")) event.preventDefault();
});
document.addEventListener("dragleave", (event) => {
  if (!$("style-modal").classList.contains("hidden")) return;
  if (!event.dataTransfer?.types?.includes("Files")) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) $("drop-overlay").classList.remove("show");
});
document.addEventListener("drop", (event) => {
  if (!$("style-modal").classList.contains("hidden")) return;
  if (!event.dataTransfer?.files?.length) return;
  event.preventDefault();
  dragDepth = 0;
  $("drop-overlay").classList.remove("show");
  const file = event.dataTransfer.files[0];
  if (!/\.(docx|txt)$/i.test(file.name)) {
    toast("只支持 .docx 或 .txt 剧本");
    return;
  }
  openUpload(file);
});

let resizeState = null;
$("resizer").addEventListener("pointerdown", (event) => {
  resizeState = {
    startX: event.clientX,
    startWidth: $("sidebar").getBoundingClientRect().width,
  };
  $("resizer").setPointerCapture(event.pointerId);
});

$("resizer").addEventListener("pointermove", (event) => {
  if (!resizeState) return;
  const width = Math.max(
    220,
    Math.min(520, resizeState.startWidth + event.clientX - resizeState.startX)
  );
  document.documentElement.style.setProperty("--sidebar-width", `${width}px`);
});

$("resizer").addEventListener("pointerup", () => {
  if (!resizeState) return;
  resizeState = null;
  const width = Math.round($("sidebar").getBoundingClientRect().width);
  localStorage.setItem("pipeline-sidebar-width", String(width));
});

$("resizer").addEventListener("dblclick", () => {
  document.documentElement.style.setProperty("--sidebar-width", "292px");
  localStorage.setItem("pipeline-sidebar-width", "292");
});

let viewerResizeState = null;
$("viewer-resizer").addEventListener("pointerdown", (event) => {
  viewerResizeState = {
    startX: event.clientX,
    startWidth: $("viewer").getBoundingClientRect().width,
  };
  $("viewer-resizer").setPointerCapture(event.pointerId);
});

$("viewer-resizer").addEventListener("pointermove", (event) => {
  if (!viewerResizeState) return;
  const width = Math.max(
    280,
    Math.min(680, viewerResizeState.startWidth + viewerResizeState.startX - event.clientX)
  );
  document.documentElement.style.setProperty("--viewer-width", `${width}px`);
});

$("viewer-resizer").addEventListener("pointerup", () => {
  if (!viewerResizeState) return;
  viewerResizeState = null;
  const width = Math.round($("viewer").getBoundingClientRect().width);
  localStorage.setItem("viewer-width", String(width));
});

$("viewer-resizer").addEventListener("dblclick", () => {
  document.documentElement.style.setProperty("--viewer-width", "360px");
  localStorage.setItem("viewer-width", "360");
});

/* iOS glass select */
const IOS_SELECT_SKIP = new Set(["drama-select"]);
let iosSelectMenu = null;
let iosSelectOpen = null;
let iosSelectRefreshTimer = 0;

function iosSelectText(select) {
  const option = select.options[select.selectedIndex];
  return (option?.textContent || (select.disabled ? "不可用" : "请选择")).trim();
}

function syncIosSelect(select) {
  const trigger = select.__iosTrigger;
  if (!trigger || !trigger.isConnected) return;
  const classes = [...select.classList].filter(
    (name) => name !== "ios-select-source" && name !== "ios-select-trigger"
  );
  const className = ["ios-select-trigger", ...classes].join(" ");
  if (trigger.className !== className) trigger.className = className;
  trigger.disabled = select.disabled;
  trigger.setAttribute("aria-label", select.getAttribute("aria-label") || "选择");
  trigger.setAttribute("aria-expanded", String(iosSelectOpen === select));
  if (select.title) trigger.title = select.title;
  else trigger.removeAttribute("title");
  const value = trigger.querySelector(".ios-select-value");
  const text = iosSelectText(select);
  if (value && value.textContent !== text) value.textContent = text;
}

function enhanceIosSelect(select) {
  if (!select || IOS_SELECT_SKIP.has(select.id) || select.multiple) return;
  if (select.__iosTrigger?.isConnected) {
    syncIosSelect(select);
    return;
  }
  select.classList.add("ios-select-source");
  select.dataset.iosSelect = "1";
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "ios-select-trigger";
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  trigger.innerHTML =
    '<span class="ios-select-value"></span><span class="ios-select-chevron" aria-hidden="true"></span>';
  select.after(trigger);
  select.__iosTrigger = trigger;
  trigger.__iosSelect = select;
  syncIosSelect(select);
}

function ensureIosSelectMenu() {
  if (iosSelectMenu?.isConnected) return iosSelectMenu;
  iosSelectMenu = document.createElement("div");
  iosSelectMenu.id = "ios-select-menu";
  iosSelectMenu.className = "ios-select-menu";
  iosSelectMenu.setAttribute("role", "listbox");
  iosSelectMenu.setAttribute("aria-hidden", "true");
  document.body.append(iosSelectMenu);
  return iosSelectMenu;
}

function closeIosSelect(restoreFocus = false) {
  const previous = iosSelectOpen;
  iosSelectOpen = null;
  if (iosSelectMenu) {
    iosSelectMenu.classList.remove("open");
    iosSelectMenu.setAttribute("aria-hidden", "true");
  }
  if (previous) syncIosSelect(previous);
  if (restoreFocus) previous?.__iosTrigger?.focus();
}

function positionIosSelectMenu() {
  if (!iosSelectOpen || !iosSelectMenu) return;
  const trigger = iosSelectOpen.__iosTrigger;
  if (!trigger) return;
  const rect = trigger.getBoundingClientRect();
  const gap = 8;
  const pad = 12;
  iosSelectMenu.style.minWidth = `${Math.max(
    180,
    Math.min(rect.width, window.innerWidth - pad * 2)
  )}px`;
  iosSelectMenu.style.maxWidth = `${Math.min(380, window.innerWidth - pad * 2)}px`;
  const menuRect = iosSelectMenu.getBoundingClientRect();
  const left = Math.min(
    Math.max(pad, rect.left),
    Math.max(pad, window.innerWidth - menuRect.width - pad)
  );
  let top = rect.bottom + gap;
  if (top + menuRect.height > window.innerHeight - pad) {
    const above = rect.top - gap - menuRect.height;
    top =
      above >= pad
        ? above
        : Math.max(pad, window.innerHeight - menuRect.height - pad);
  }
  iosSelectMenu.style.left = `${Math.round(left)}px`;
  iosSelectMenu.style.top = `${Math.round(top)}px`;
}

function openIosSelect(select) {
  if (!select || select.disabled) return;
  if (iosSelectOpen === select) {
    closeIosSelect();
    return;
  }
  closeIosSelect();
  const menu = ensureIosSelectMenu();
  const options = [...select.options];
  const optionHtml = options.length
    ? options
        .map((option, index) => {
          const selected = index === select.selectedIndex;
          return `<button class="ios-select-option${
            selected ? " selected" : ""
          }" type="button" role="option" aria-selected="${selected}" data-ios-select-index="${index}"${
            option.disabled ? " disabled" : ""
          }><span>${escapeHtml(option.textContent.trim())}</span></button>`;
        })
        .join("")
    : '<div class="ios-select-empty">暂无可选项</div>';
  const actionHtml =
    select.id === "model-select"
      ? `<div class="ios-select-divider"></div>
        <button class="ios-select-action" type="button" data-ios-select-action="model-api">
          <span class="ios-select-action-code">API</span>
          <span class="ios-select-action-label">管理模型 API</span>
          <span class="ios-select-action-arrow" aria-hidden="true">›</span>
        </button>`
      : "";
  menu.innerHTML = optionHtml + actionHtml;
  menu.setAttribute(
    "aria-label",
    select.getAttribute("aria-label") || "选项"
  );
  menu.classList.add("open");
  menu.setAttribute("aria-hidden", "false");
  iosSelectOpen = select;
  syncIosSelect(select);
  positionIosSelectMenu();
}

function chooseIosSelect(index) {
  const select = iosSelectOpen;
  if (!select) return;
  const option = select.options[index];
  if (!option || option.disabled) return;
  const changed = select.value !== option.value;
  select.value = option.value;
  syncIosSelect(select);
  closeIosSelect(true);
  if (changed) select.dispatchEvent(new Event("change", { bubbles: true }));
}

function refreshIosSelects() {
  if (iosSelectOpen && !iosSelectOpen.isConnected) closeIosSelect();
  document.querySelectorAll("select").forEach((select) => {
    if (IOS_SELECT_SKIP.has(select.id) || select.multiple) return;
    if (!select.__iosTrigger?.isConnected) enhanceIosSelect(select);
    else syncIosSelect(select);
  });
}

function scheduleIosSelectRefresh() {
  window.clearTimeout(iosSelectRefreshTimer);
  iosSelectRefreshTimer = window.setTimeout(refreshIosSelects, 60);
}

document.addEventListener(
  "click",
  (event) => {
    const target = event.target;
    const trigger = target.closest?.(".ios-select-trigger");
    if (trigger) {
      event.preventDefault();
      event.stopPropagation();
      openIosSelect(trigger.__iosSelect);
      return;
    }
    const action = target.closest?.(".ios-select-action");
    if (action) {
      event.preventDefault();
      event.stopPropagation();
      const actionName = action.dataset.iosSelectAction;
      closeIosSelect();
      if (actionName === "model-api") void openModelApiModal();
      return;
    }
    const option = target.closest?.(".ios-select-option");
    if (option) {
      event.preventDefault();
      event.stopPropagation();
      chooseIosSelect(Number(option.dataset.iosSelectIndex));
      return;
    }
    if (iosSelectOpen && !target.closest?.("#ios-select-menu")) closeIosSelect();
  },
  true
);

document.addEventListener(
  "keydown",
  (event) => {
    if (!iosSelectOpen) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeIosSelect(true);
    } else if (event.key === "Tab") {
      closeIosSelect();
    }
  },
  true
);

document.addEventListener(
  "scroll",
  (event) => {
    if (
      iosSelectOpen &&
      !event.target.closest?.("#ios-select-menu")
    ) {
      closeIosSelect();
    }
  },
  true
);

window.addEventListener("resize", () => {
  if (iosSelectOpen) positionIosSelectMenu();
  syncComposerOffset();
  renderProjectTrigger();
});

const iosSelectObserver = new MutationObserver((mutations) => {
  let relevant = false;
  for (const mutation of mutations) {
    if (mutation.type === "attributes") {
      if (mutation.target.tagName === "SELECT") relevant = true;
      continue;
    }
    if (mutation.target.tagName === "SELECT") {
      relevant = true;
      continue;
    }
    for (const node of mutation.addedNodes) {
      if (
        node.nodeType === 1 &&
        (node.matches?.("select, option, optgroup") ||
          node.querySelector?.("select, option, optgroup"))
      ) {
        relevant = true;
        break;
      }
    }
  }
  if (relevant) scheduleIosSelectRefresh();
});

refreshIosSelects();
iosSelectObserver.observe(document.body, {
  childList: true,
  subtree: true,
  attributes: true,
  attributeFilter: ["disabled", "class", "hidden", "multiple"],
});

restorePrefs();
applyResponsiveDefaults();
startQueuePump();

// ===== 数据导出（只读；接口 GET /api/data/export，未挂时明确报未就绪）=====
function dataExportFieldKey(field) {
  if (typeof field === "string") return field;
  return field?.key || field?.name || field?.label || "";
}

function dataExportFieldLabel(field) {
  if (typeof field === "string") return field;
  return field?.label || field?.name || field?.key || "";
}

function renderDataExport() {
  const report = state.dataExport?.report || null;
  const status = $("data-export-status");
  const summary = $("data-export-summary");
  const warnings = $("data-export-warnings");
  const preview = $("data-export-preview");
  const download = $("data-export-download");
  const busy = Boolean(state.dataExport?.busy);
  if (status) {
    status.textContent = busy
      ? "正在生成…"
      : state.dataExport?.error
        ? `导出失败：${state.dataExport.error}`
        : report
          ? ""
          : "点「重新生成」读取导出数据。";
  }
  if (warnings) {
    const notes = Array.isArray(report?.warnings) ? report.warnings : [];
    warnings.textContent = notes.join("；");
    warnings.classList.toggle("hidden", !notes.length);
  }
  if (summary) {
    if (!report) {
      summary.textContent = "";
    } else {
      const fields = report.fields || report.columns || [];
      const rows = report.rows || report.cost_rows || [];
      const sources = report.sources || {};
      const bits = [
        report.drama ? `《${report.drama}》` : "",
        `${rows.length} 行 × ${fields.length} 列`,
        report.rule_version || sources.rule_version || "",
      ].filter(Boolean);
      summary.textContent = bits.join(" · ");
    }
  }
  if (preview) {
    if (!report) {
      preview.innerHTML = "";
    } else {
      const fields = report.fields || report.columns || [];
      const rows = report.rows || report.cost_rows || [];
      const sources = report.sources || {};
      const unavailable = report.unavailable || {};
      const keys = fields.map(dataExportFieldKey);
      const head = fields
        .map((field) => `<th>${escapeHtml(dataExportFieldLabel(field))}</th>`)
        .join("");
      const body = rows
        .slice(0, 20)
        .map(
          (row) =>
            `<tr>${keys
              .map((key) => {
                const value = row?.[key];
                const reason = unavailable[key] || "";
                const text =
                  value === null || value === undefined || value === ""
                    ? "—"
                    : String(value);
                return `<td${reason ? ` title="${escapeHtml(reason)}"` : ""}>${escapeHtml(
                  text
                )}</td>`;
              })
              .join("")}</tr>`
        )
        .join("");
      const sampleNote = report.sample_note || sources.sample_note || "";
      preview.innerHTML = `<div class="data-export-scroll"><table class="data-export-table">
        <thead><tr>${head}</tr></thead><tbody>${body}</tbody>
      </table></div>${
        sampleNote ? `<div class="executor-line">${escapeHtml(sampleNote)}</div>` : ""
      }${
        rows.length > 20
          ? `<div class="executor-line">预览前 20 行，共 ${rows.length} 行；完整内容用「下载 CSV」。</div>`
          : ""
      }`;
    }
  }
  if (download) {
    download.disabled = busy || !report?.csv;
  }
}

async function loadDataExport() {
  if (!state.runId) return;
  const kind = $("data-export-kind")?.value || "cost";
  state.dataExport = { kind, busy: true, report: null, error: "" };
  renderDataExport();
  try {
    const data = await apiJson(
      `/api/data/export?project=${encodeURIComponent(state.runId)}&kind=${encodeURIComponent(kind)}`
    );
    if (!data?.ok) throw new Error(data?.error || "导出失败");
    state.dataExport.report = data;
  } catch (error) {
    const message = String(error.message || error);
    state.dataExport.error = /404|not found/i.test(message)
      ? "导出接口未就绪（/api/data/export），后端挂载后再试"
      : message;
  } finally {
    state.dataExport.busy = false;
    renderDataExport();
  }
}

async function openDataExport() {
  if (!state.runId) {
    toast("先选一部剧再导出");
    return;
  }
  $("data-export-modal")?.classList.remove("hidden");
  await loadDataExport();
}

function downloadDataExportCsv() {
  const report = state.dataExport?.report;
  const csv = report?.csv;
  if (!csv) {
    toast("还没有可下载的 CSV");
    return;
  }
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `剪辑成本台账_${String(report.drama || "未命名").replace(
    /[\\/:*?"<>|]/g,
    "_"
  )}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

$("open-data-export")?.addEventListener("click", () => {
  closeProfilePopover();
  void openDataExport();
});
$("data-export-generate")?.addEventListener("click", () => void loadDataExport());
$("data-export-download")?.addEventListener("click", downloadDataExportCsv);
$("data-export-kind")?.addEventListener("change", () => void loadDataExport());

// ===== 版本提示：静态文件更新后提醒刷新（不强制、不打断正在做的工序）=====
// 为什么不看 build.commit：前端静态文件改了不需要重启服务，commit 不会变；
// 服务端 index.html 里的 app.js?v= 是按文件 mtime 现算的，拿它跟当前
// 页面实际加载的版本比，静态文件一变就能发现。
function loadedAppVersion() {
  const script = [...document.scripts].find((item) =>
    /(^|\/)app\.js(\?|$)/.test(item.src)
  );
  if (!script) return "";
  try {
    return new URL(script.src, location.href).searchParams.get("v") || "";
  } catch {
    return "";
  }
}

async function checkAppVersion() {
  const mine = loadedAppVersion();
  if (!mine) return;
  try {
    const response = await fetch("/index.html", { cache: "no-store" });
    if (!response.ok) return;
    const html = await response.text();
    const match = html.match(/app\.js\?v=([^"']+)/);
    if (match && match[1] !== mine) {
      $("version-banner")?.classList.remove("hidden");
    }
  } catch {}
}

$("version-banner-action")?.addEventListener("click", () => location.reload());
window.setInterval(checkAppVersion, 5 * 60 * 1000);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") void checkAppVersion();
});
void checkAppVersion();

(async () => {
  const earlyParams = new URLSearchParams(location.search);
  if (earlyParams.get("theme")) {
    applyTheme(earlyParams.get("theme"), false);
  }
  const accountReady = await loadAccount();
  if (!accountReady) return;
  // 先恢复视图（默认仪表盘），再load 数据：这样 loadRun 后的 renderAll
  // 会按签名变化拉一次仪表盘，不会在启动时重复请求两遍。
  setView(state.view, false);
  await loadWorkspaceData();
  const params = new URLSearchParams(location.search);
  if (params.get("viewer") === "1") {
    await openViewer(params.get("scope") || "previz");
  }
  if (params.get("assetgen") === "1") await openAssetGenerateModal();
  if (params.get("style") === "1") await openStyleModal();
  if (params.get("prompts") === "1") await openPromptLibrary();
  if (params.get("upload") === "1") openUpload();
  if (params.get("demoShare") === "1") {
    window.setTimeout(async () => {
      try {
        await openAssetGenerateModal();
        await new Promise((resolve) => window.setTimeout(resolve, 500));
        const item = state.assetGenEntities[0];
        if (!item) throw new Error("没有资产");
        state.assetGenSelected = new Set([assetEntityKey(item)]);
        renderAssetPicker();
        window.confirm = () => true;
        const ok = await shareSelectedAssets();
        document.title = ok ? "SHARE_TEST_OK" : "SHARE_TEST_FAIL";
      } catch (error) {
        document.title = `SHARE_TEST_ERROR:${error.message}`;
      }
    }, 1500);
  }
})();
