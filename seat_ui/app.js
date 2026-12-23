"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: "", rooms: [], layout: null, selected: null, verified: false,
  hasSavedCookie: false, busy: true, reservation: null, submitted: false, user: null, watch: {} };

function notice(message, kind = "") {
  $("notice").textContent = message;
  $("notice").className = `notice ${kind}`;
}

function log(message, kind = "") {
  $("activityLog").querySelector(".log-empty")?.remove();
  const entry = document.createElement("li");
  const time = document.createElement("time");
  time.textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  entry.className = kind;
  entry.append(time, document.createTextNode(message));
  $("activityLog").prepend(entry);
  while ($("activityLog").children.length > 30) $("activityLog").lastChild.remove();
}

async function api(path, body) {
  const response = await fetch(`/api/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Seat-Token": state.token },
    body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "操作失败，请稍后重试。");
    error.status = response.status;
    throw error;
  }
  return result;
}

function credentials() {
  const input = $("cookieInput").value.trim();
  const cookie = input.replace(/^cookie\s*:\s*/i, "");
  if (input && !cookie) throw new Error("请粘贴 Cookie 请求头中的完整值。");
  return { cookie };
}

function normalizePastedCookies(text) {
  const lines = text.split(/\r\n|\n|\r/).map(line => line.trim()).filter(Boolean);
  const headerValues = lines.map(line => line.match(/^cookie(?:\s*:\s*|\t+)(.+)$/i))
    .filter(Boolean).map(match => match[1]);
  if (headerValues.length) return headerValues.join("; ");
  if (lines.length > 1 && lines.every(line => /^[^\s;:=]+=[^\r\n]*$/.test(line))) {
    return lines.join("; ");
  }
  return null;
}

function currentRoom() { return state.rooms.find((room) => room.lib_id === Number($("roomSelect").value)); }

function scopeSettings() {
  const scope = document.querySelector('input[name="scope"]:checked').value;
  if (scope === "floor") return { scope, floor: $("watchFloor").value };
  if (scope === "room") return { scope, lib_id: Number($("watchRoom").value) };
  return { scope };
}

function renderRange() {
  const task = state.watch;
  const settings = task.active ? task : scopeSettings();
  const { scope, lib_id, floor } = settings;
  $("watchRoomField").hidden = scope !== "room";
  $("watchFloorField").hidden = scope !== "floor";
  const rooms = task.active && task.rooms ? task.rooms : state.rooms.filter(room => {
    if (scope === "room") return room.lib_id === lib_id;
    if (scope === "floor") return room.lib_floor === floor;
    return true;
  });
  const live = state.verified || (task.active && !!task.rooms);
  const openCount = rooms.filter(room => room.is_open === true).length;
  $("rangeCount").textContent = live
    ? `共 ${rooms.length} 个房间 · ${openCount} 个开放`
    : `抓包预览 · ${rooms.length} 个房间`;
  $("rangeRooms").replaceChildren(...rooms.map(room => {
    const row = document.createElement("li");
    const count = document.createElement("small");
    if (!live) count.textContent = "预览";
    else if (!room.is_open) count.textContent = "未开放";
    else count.textContent = room.seats_has == null ? "开放" : `余 ${room.seats_has} 座`;
    row.append(`${room.lib_floor} · ${room.lib_name}`, count);
    return row;
  }));
  if (scope === "room") return rooms[0]?.lib_name || task.room?.lib_name || "待选择";
  return scope === "floor" ? floor : "全部房间";
}

function update() {
  const room = currentRoom();
  const seat = state.selected;
  const live = state.layout?.source === "live" && state.verified;
  const watching = !!state.watch.active;
  const watchMode = $("runMode").value === "watch";
  const locked = state.busy || watching;
  $("manualCard").hidden = watchMode;
  $("scopeCard").hidden = !watchMode;
  $("manualId").hidden = $("manualKey").hidden = watchMode;
  $("summaryLabel").textContent = watchMode ? "捡漏范围" : "房间";
  $("summaryRoom").textContent = watchMode ? renderRange() : room?.lib_name || "待选择";
  $("summaryLibId").textContent = room?.lib_id || "—";
  $("summarySeat").textContent = state.reservation?.seat_name || (watchMode ? "任意空位" : seat?.name || "待选");
  $("summaryCaption").textContent = state.reservation ? "当前预约" : "目标座位";
  $("summaryKey").textContent = seat?.key || "选择座位后自动获取";
  $("roomTitle").textContent = room?.lib_name || "请选择房间";
  $("roomFloor").textContent = room?.lib_floor || "—";
  const background = watching && !state.verified;
  $("summaryAuth").textContent = background ? "后台运行中" : state.verified ? state.user?.name || "已验证" : "等待验证";
  $("authBadge").textContent = state.verified ? "已验证" : "尚未验证";
  $("connectionBadge").classList.toggle("live", state.verified || watching);
  $("connectionBadge").replaceChildren(document.createElement("i"),
    document.createTextNode(watching ? "后台捡漏中" : state.verified ? "已连接学校接口" : "抓包预览"));
  $("layoutDescription").textContent = live
    ? "实时查询结果；提交预约前会再次检查房间和座位状态。"
    : "抓包预览用于熟悉界面，座位状态不是实时数据。";
  $("dataSource").textContent = live ? "实时数据" : "抓包样本";
  $("dataSource").classList.toggle("live", live);
  $("totalSeats").textContent = state.layout?.total ?? "—";
  $("availableSeats").textContent = state.layout?.available ?? "—";
  for (const id of ["scopes", "watchFloor", "watchRoom", "saveButton", "refreshButton", "roomSelect", "profileName", "cookieInput", "rememberCookie", "seatSearch", "availableOnly"]) {
    $(id).disabled = locked;
  }
  $("connectButton").disabled = locked || (!$("cookieInput").value.trim() && !state.hasSavedCookie);
  $("connectButton").textContent = state.busy ? "正在处理…" : "验证登录并同步 ↗";
  $("reserveButton").hidden = watchMode || watching;
  $("reserveButton").disabled = locked || !live || !seat?.available
    || state.layout?.room.is_open !== true || !!state.reservation || state.submitted;
  let hint = "验证登录并选中实时空座后，可提交预约。";
  if (state.submitted) hint = "已提交预约，请核对学校页面后再操作。";
  else if (state.reservation) hint = "账号已有预约，可在学校页面核对。";
  else if (live && state.layout.room.is_open !== true) hint = "房间当前未开放，不能提交预约。";
  else if (live && seat && !seat.available) hint = "这个座位当前不可预约，请选择其他空座。";
  else if (live && seat?.available) hint = "点击后将向学校接口提交一次真实预约。";
  $("runMode").disabled = locked;
  $("watchButton").hidden = !watchMode && !watching;
  $("watchButton").textContent = watching ? "停止等待" : "开始等待捡漏";
  $("watchButton").disabled = state.busy || (!watching && (!state.verified || !state.rooms.length
    || !!state.reservation || state.submitted));
  const watchRoom = state.watch.room;
  const watchRoomLabel = watchRoom && `${watchRoom.lib_floor} · ${watchRoom.lib_name}`;
  $("watchStatus").hidden = !watchMode || !state.watch.id;
  const watchMessage = !watching && state.watch.confirmed ? "上次捡漏成功" : state.watch.message;
  $("watchStatus").textContent = [watchMessage, watchRoomLabel,
    state.watch.seat_name && `${state.watch.seat_name} 号`,
    state.watch.checks && `已检查 ${state.watch.checks} 轮`,
    state.watch.round_seconds && `实际间隔 ${state.watch.round_seconds} 秒`,
    state.watch.query_ms && `上轮耗时 ${state.watch.query_ms} ms`].filter(Boolean).join(" · ");
  if (watching) {
    hint = `目标每 ${state.watch.interval || state.interval} 秒检查一轮，网络慢时自动顺延。关闭网页后仍会运行。`;
  } else if (watchMode && state.verified && !state.submitted && !state.reservation) {
    hint = `目标每 ${state.interval} 秒查询一轮，发现空位立即提交，预约成功即停止。`;
  } else if (watchMode && !state.verified) {
    hint = "请先填写登录 Cookie 并点击「验证登录并同步」。";
  }
  $("reserveHint").textContent = hint;
  $("reservationNote").hidden = !state.reservation;
  if (state.reservation) {
    const reservation = state.reservation;
    const info = [reservation.lib_floor, reservation.lib_name,
      reservation.seat_name && `${reservation.seat_name} 号`].filter(Boolean);
    if (reservation.exp_date_str) info.push(`到期时间 ${reservation.exp_date_str}`);
    if (state.submitted) info.push("请在预约后 30 分钟内到对应自习室终端刷脸签到。");
    $("reservationNote").textContent = info.join(" · ");
  }
  document.querySelectorAll(".seat").forEach((button) => {
    const selected = button.dataset.key === seat?.key;
    button.classList.toggle("selected", selected);
    button.setAttribute("aria-pressed", String(selected));
    button.disabled = locked;
  });
}

async function run(task) {
  if (state.busy) return;
  state.busy = true;
  update();
  try {
    await task();
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      state.verified = false;
      state.user = null;
      state.reservation = null;
      state.submitted = false;
      if (state.layout?.source === "live") {
        state.layout = null;
        state.selected = null;
        renderSeats("登录状态已失效，请重新验证后查询实时座位。");
      }
    }
    const message = error.message || "本地服务未响应，请检查终端中的面板是否仍在运行。";
    notice(message, "error");
    log(message, "error");
  } finally {
    state.busy = false;
    update();
  }
}

function populateRooms(preferredId) {
  $("roomSelect").replaceChildren();
  for (const room of state.rooms) {
    const option = document.createElement("option");
    option.value = room.lib_id;
    option.textContent = `${room.lib_floor} · ${room.lib_name}`;
    $("roomSelect").append(option);
  }
  if (state.rooms.some((room) => room.lib_id === Number(preferredId))) {
    $("roomSelect").value = preferredId;
  }
  $("watchRoom").replaceChildren(...Array.from($("roomSelect").options, option => option.cloneNode(true)));
  $("watchRoom").value = $("roomSelect").value;
  const floors = [...new Set(state.rooms.map(room => room.lib_floor).filter(Boolean))];
  $("watchFloor").replaceChildren(...floors.map(floor => new Option(floor, floor)));
  if (currentRoom()?.lib_floor) $("watchFloor").value = currentRoom().lib_floor;
}

function renderSeats(emptyMessage = "这个房间暂无可显示的座位。") {
  const grid = $("seatGrid");
  grid.replaceChildren();
  grid.setAttribute("aria-busy", "false");
  const seats = (state.layout?.seats || []).filter((seat) => !$("availableOnly").checked || seat.available);
  if (!seats.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = emptyMessage;
    grid.append(empty);
  }
  for (const seat of seats) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `seat${seat.available ? "" : " occupied"}`;
    button.textContent = seat.name;
    button.dataset.key = seat.key || "";
    button.setAttribute("aria-label", `${seat.name} 号，${seat.available ? "可预约" : "不可预约"}`);
    button.addEventListener("click", () => {
      state.selected = seat;
      $("seatSearch").value = seat.name;
      update();
    });
    grid.append(button);
  }
  $("seatCountLabel").textContent = `显示 ${seats.length} 项 · 按编号排列，非平面座位图`;
  update();
}

async function loadLayout() {
  const name = $("seatSearch").value.trim();
  state.selected = null;
  state.layout = null;
  renderSeats("正在查询座位…");
  $("seatGrid").setAttribute("aria-busy", "true");
  const source = state.verified ? "live" : "sample";
  try {
    state.layout = await api("layout", { ...credentials(), lib_id: Number($("roomSelect").value), source });
    state.selected = state.layout.seats.find((seat) => seat.name === name) || null;
    renderSeats();
    const room = state.layout.room;
    const message = source === "live"
      ? `${room.lib_name}已刷新，当前${room.is_open === true ? "开放" : "未开放"}。`
      : `已载入${room.lib_name}抓包样本，仅供预览，不代表当前开放或空座情况。`;
    notice(message);
    log(message);
  } catch (error) {
    renderSeats(error.message);
    throw error;
  }
}

$("revealCookie").addEventListener("click", () => {
  const reveal = $("cookieInput").type === "password";
  $("cookieInput").type = reveal ? "text" : "password";
  $("revealCookie").textContent = reveal ? "隐藏" : "显示";
  $("revealCookie").setAttribute("aria-pressed", String(reveal));
});

$("cookieInput").addEventListener("paste", event => {
  const text = event.clipboardData?.getData("text/plain");
  if (!text) return;
  const combined = normalizePastedCookies(text);
  if (combined === null) return;
  event.preventDefault();
  const input = $("cookieInput");
  input.value = combined;
  input.dispatchEvent(new Event("input", { bubbles: true }));
});

$("cookieInput").addEventListener("input", () => {
  state.verified = false;
  state.user = null;
  state.reservation = null;
  if (state.layout?.source === "live") {
    state.layout = null;
    state.selected = null;
    renderSeats("Cookie 已更改，请重新验证登录并同步座位。");
  }
  update();
});

async function connect() {
  const preferred = $("runMode").value === "watch" ? $("watchRoom").value : $("roomSelect").value;
  const floor = $("watchFloor").value;
  state.verified = false;
  const login = credentials();
  const result = await api("connect", login);
  state.verified = true;
  state.user = result.user;
  state.reservation = result.reservation;
  state.submitted = false;
  state.rooms = result.rooms;
  populateRooms(preferred);
  if (state.rooms.some(room => room.lib_floor === floor)) $("watchFloor").value = floor;
  log(`登录验证通过 · ${result.user.school}`);
  if ($("rememberCookie").checked && login.cookie && state.rooms.length) {
    await saveProfile();
    $("cookieInput").value = "";
    $("cookieInput").placeholder = "已记住登录，留空可使用本机配置";
  }
  if (state.rooms.length && $("runMode").value === "watch") {
    state.layout = null;
    state.selected = null;
    notice(`登录已验证，已同步 ${state.rooms.length} 个房间。请选择捡漏范围。`, "success");
  } else if (state.rooms.length) await loadLayout();
  else { state.layout = null; state.selected = null; renderSeats(); notice("账号已验证，接口暂未返回房间。"); }
}

$("connectButton").addEventListener("click", () => run(connect));

$("roomSelect").addEventListener("change", () => {
  $("seatSearch").value = "";
  run(loadLayout);
});
$("refreshButton").addEventListener("click", () => run(loadLayout));
$("availableOnly").addEventListener("change", () => renderSeats("当前列表中没有可预约的座位。"));
$("seatSearch").addEventListener("input", () => {
  state.selected = state.layout?.seats.find((seat) => seat.name === $("seatSearch").value.trim()) || null;
  update();
  const selectedButton = $("seatGrid").querySelector(".selected");
  if (selectedButton) {
    $("seatGrid").scrollTop = selectedButton.offsetTop - $("seatGrid").clientHeight / 2;
  }
});

async function saveProfile() {
  if ($("rememberCookie").checked && credentials().cookie && !state.verified) {
    throw new Error("请先验证新登录，验证成功后会自动保存。");
  }
  const watchMode = $("runMode").value === "watch";
  const result = await api("profile", { ...credentials(), remember_cookie: $("rememberCookie").checked,
    profile: { profile_name: $("profileName").value.trim(),
      scope: scopeSettings().scope, floor: $("watchFloor").value,
      lib_id: Number($(watchMode ? "watchRoom" : "roomSelect").value),
      seat_name: state.selected?.name || "", seat_key: state.selected?.key || "" } });
  state.hasSavedCookie = result.has_saved_cookie;
  $("saveState").textContent = "已保存到本机 .local/seat-profile.json";
  $("credentialHint").textContent = result.has_saved_cookie
    ? "下次打开时会自动验证登录。取消勾选并再次保存可移除。"
    : "当前配置没有保存 Cookie；下次打开时需重新填写。";
  notice(result.has_saved_cookie ? "配置与 Cookie 已保存到本机。" : "房间和座位偏好已保存，Cookie 未保存。", "success");
  log("预约配置已保存到本机。");
}

$("saveButton").addEventListener("click", () => run(saveProfile));

$("reserveButton").addEventListener("click", () => run(async () => {
  const result = await api("reserve", { ...credentials(), lib_id: Number($("roomSelect").value),
    seat_key: state.selected.key });
  state.submitted = result.submitted;
  state.reservation = result.reservation || null;
  notice(result.message, result.confirmed ? "success" : "");
  log(result.message);
}));

$("runMode").addEventListener("change", () => {
  update();
  if ($("runMode").value === "manual" && state.rooms.length) run(loadLayout);
});
for (const id of ["scopes", "watchRoom", "watchFloor"]) $(id).addEventListener("change", update);

function showWatch(watch) {
  const previouslyActive = state.watch.active;
  const newTask = watch.id && watch.id !== state.watch.id;
  state.watch = watch;
  if (watch.active || (newTask && previouslyActive)) {
    $("runMode").value = "watch";
    const radio = document.querySelector(`input[name="scope"][value="${watch.scope || "room"}"]`);
    if (radio) radio.checked = true;
    if (watch.floor) $("watchFloor").value = watch.floor;
    if (watch.lib_id) $("watchRoom").value = watch.lib_id;
  }
  if (previouslyActive && (watch.submitted || watch.reservation) && state.appliedWatch !== watch.id) {
    state.appliedWatch = watch.id;
    state.submitted = !!watch.submitted;
    state.reservation = watch.reservation || null;
  }
  if (previouslyActive && !watch.active) {
    if (watch.error_status === 401) state.verified = false;
    log(watch.message, watch.error_status ? "error" : "");
  }
  if (watch.active || previouslyActive) {
    notice(watch.message, watch.confirmed ? "success" : watch.error_status ? "error" : "");
  } else if (watch.id && !state.verified) {
    notice("已载入上次捡漏记录，请验证登录并同步当前预约。");
  }
  update();
}

$("watchButton").addEventListener("click", () => run(async () => {
  if (state.watch.active) {
    showWatch(await api("watch/stop", {}));
  } else {
    showWatch(await api("watch/start", { ...credentials(), ...scopeSettings() }));
  }
}));

async function pollWatch() {
  try {
    if (!state.busy) {
      const previous = state.watch;
      const watch = await api("watch/status", {});
      if (!state.busy && previous === state.watch && JSON.stringify(previous) !== JSON.stringify(watch)) {
        showWatch(watch);
      }
    }
  } catch {
    $("watchStatus").textContent = "暂时无法读取后台任务状态。";
  } finally {
    setTimeout(pollWatch, 2000);
  }
}

async function init() {
  try {
    const response = await fetch("/api/bootstrap");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "本地配置读取失败。");
    state.token = data.csrf_token;
    state.interval = data.watch_interval || 3;
    state.rooms = data.rooms;
    state.hasSavedCookie = data.has_saved_cookie;
    $("profileName").value = data.profile.profile_name;
    $("seatSearch").value = data.profile.seat_name;
    $("rememberCookie").checked = data.has_saved_cookie;
    $("storageType").textContent = data.protected_storage ? "Windows 加密保存" : "本机明文保存";
    if (data.has_saved_cookie) {
      $("cookieInput").placeholder = "已有本机 Cookie；留空可继续使用，或粘贴新值替换";
      $("credentialHint").textContent = "已启用自动验证。取消勾选并保存配置可移除本机登录信息。";
    }
    populateRooms(data.profile.lib_id);
    for (const radio of document.querySelectorAll('input[name="scope"]')) {
      if (radio.value === data.profile.scope) radio.checked = true;
    }
    if (state.rooms.some(room => room.lib_floor === data.profile.floor)) $("watchFloor").value = data.profile.floor;
    showWatch(await api("watch/status", {}));
    if (!state.watch.active && data.has_saved_cookie) {
      notice("正在验证本机保存的登录信息…");
      await connect();
    } else if (!state.watch.id) {
      notice("请验证登录并同步学校房间，再选择捡漏范围。");
    }
  } catch (error) {
    if (error.status === 401) {
      $("credentialHint").textContent = "登录已过期。请从东农图书馆公众号进入座位预约，更新本机 Cookie 后重新验证。";
      $("cookieInput").placeholder = "请更新已过期的 Cookie";
      state.hasSavedCookie = false;
    }
    notice(error.message || "无法连接本地服务，请确认 seat_panel.py 已启动。", "error");
    renderSeats("暂未载入座位数据。");
  } finally {
    state.busy = false;
    update();
    if (state.token) setTimeout(pollWatch, 2000);
  }
}

init();
