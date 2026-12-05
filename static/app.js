async function jpost(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({ ok: false, error: "响应无法解析" }));
  return { status: res.status, data };
}

function setResult(el, text, kind) {
  el.textContent = text || "";
  el.className = "result" + (kind ? " " + kind : "");
}

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function renderStats(stats) {
  const box = document.getElementById("stats");
  const items = [
    ["逻辑页总数", stats.logical_count],
    ["其中冷数据", stats.cold_count],
    ["冷数据池空闲页", stats.cold_free],
    ["各块擦除次数合计", stats.total_erase],
    ["本次搬页数", stats.last_moved ?? "—"],
    ["累计搬页数", stats.total_moved],
    ["物理写入累计", stats.physical_writes],
  ];
  box.innerHTML = items.map(([label, value]) =>
    `<div class="stat"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div></div>`
  ).join("");
}

function pageTitle(p) {
  if (p.state === "free") return `p${p.index} 空闲`;
  const kind = p.state === "obsolete" ? "无效" : p.state === "staged" ? "暂存" : "有效";
  const cold = p.cold ? "冷" : "普通";
  return `p${p.index} · ${kind}${cold} L${p.lpn}\n${p.content}\n写入序号 ${p.write_seq ?? "—"}`;
}

function renderBlocks(blocks, size) {
  const box = document.getElementById("blocks");
  box.innerHTML = blocks.map((b) => {
    const pages = b.pages.map((p) => {
      const cls = p.state === "free" ? "free" : `${p.state}${p.state === "valid" ? (p.cold ? " cold" : " normal") : ""}`;
      const label = p.state === "free" ? "" : "L" + p.lpn;
      return `<div class="page-cell ${cls}" title="${esc(pageTitle(p))}">${label}</div>`;
    }).join("");
    const poolBadge = b.pool === "cold"
      ? `<span class="badge cold">冷数据池</span>`
      : `<span class="badge normal">普通池</span>`;
    return `<div class="block ${b.pool === "cold" ? "cold-pool" : ""}">
      <header><h3>${b.id}</h3>${poolBadge}</header>
      <div class="meta">${esc(b.note)}</div>
      <div class="pages">${pages}</div>
      <div class="meta" style="margin-top:8px">
        <span class="erase">擦除 ${b.erase}</span> ·
        有效 ${b.valid} · 无效 ${b.obsolete} · 空闲 ${b.free}
      </div>
    </div>`;
  }).join("");
}

function renderLogical(pages) {
  const body = document.getElementById("logicalBody");
  if (!pages.length) {
    body.innerHTML = `<tr><td colspan="4" class="meta">暂无有效逻辑页</td></tr>`;
    return;
  }
  body.innerHTML = pages.map((p) =>
    `<tr>
      <td class="mono">L${p.lpn}</td>
      <td>${esc(p.content)}</td>
      <td class="mono">${p.block} / p${p.page}</td>
      <td>${p.cold ? "冷数据" : "普通"}</td>
    </tr>`
  ).join("");
}

function renderEvents(events) {
  const box = document.getElementById("events");
  box.innerHTML = events.map((e) =>
    `<li><span class="time">${esc(e.time)}</span><span class="action">${esc(e.action)}</span><span class="lv-${esc(e.level)}">${esc(e.detail)}</span></li>`
  ).join("") || `<li class="meta">暂无事件</li>`;
}

function renderFault(fault, force) {
  // 服务端确认值只在“没有未提交编辑”或显式强制时写回输入框，
  // 避免迟到的回包覆盖用户等待期间改的值（这些值留到下一次执行）。
  const toggle = document.getElementById("faultToggle");
  const pageInput = document.getElementById("faultPage");
  const dirty = faultInputsDirty();
  if (force || !dirty) {
    toggle.checked = fault.enabled;
    pageInput.value = fault.at_page;
    toggle.dataset.touched = "";
    pageInput.dataset.touched = "";
  }
  renderFaultBadge();
}

function renderFaultBadge() {
  const badge = document.getElementById("faultBadge");
  const enabled = document.getElementById("faultToggle").checked;
  const atPage = Number(document.getElementById("faultPage").value) || 2;
  const pending = faultInputsDirty() ? "（待下次搬移生效）" : "";
  badge.textContent = enabled
    ? `故障启用：第 ${atPage} 页失败${pending}`
    : `故障未启用${pending}`;
  badge.className = "fault-badge" + (enabled ? " on" : "");
}

function faultInputsDirty() {
  return document.getElementById("faultToggle").dataset.touched === "1"
    || document.getElementById("faultPage").dataset.touched === "1";
}

const editRev = { threshold: 0, fault: 0 };

function migrateSettings() {
  // 点击时的设置快照：阈值、故障开关与页序随搬移请求一起提交，
  // 不依赖先前设置请求是否已经到达服务端。
  return {
    threshold: Number(document.getElementById("threshold").value),
    fault: {
      enabled: document.getElementById("faultToggle").checked,
      at_page: Number(document.getElementById("faultPage").value) || 2,
    },
  };
}

function markSettingsTouched(selector) {
  document.getElementById(selector).dataset.touched = "1";
  if (selector === "threshold") {
    editRev.threshold += 1;
    document.getElementById("migrateResult").textContent = "";
  } else {
    editRev.fault += 1;
    renderFaultBadge();
  }
}

function confirmSettings(revAtClick) {
  // 只有等待期间没有再编辑，才把点击时的快照算作“已确认”；否则保留输入，
  // 留到下一次执行。
  if (editRev.threshold === revAtClick.threshold) {
    document.getElementById("threshold").dataset.touched = "";
  }
  if (editRev.fault === revAtClick.fault) {
    document.getElementById("faultToggle").dataset.touched = "";
    document.getElementById("faultPage").dataset.touched = "";
  }
}

function renderMigration(m) {
  if (!m) return;
  const kind = m.status === "success" ? "ok" : m.status === "none" ? "warn" : "err";
  setResult(document.getElementById("migrateResult"), m.message, kind);
}

let state = null;
let refreshing = 0;

async function refresh() {
  const ticket = ++refreshing;
  const res = await fetch("/api/state");
  const data = await res.json();
  if (ticket !== refreshing) return; // 只看最新一次状态，旧回包不覆盖新结果
  state = data;
  renderStats(state.stats);
  renderBlocks(state.blocks, state.block_size);
  renderLogical(state.logical_pages);
  renderEvents(state.events);
  if (!faultInputsDirty()) renderFault(state.fault, true);
  else renderFault(state.fault);
  if (!document.getElementById("threshold").dataset.touched) {
    document.getElementById("threshold").value = state.threshold;
  }
  const migrateOut = document.getElementById("migrateResult");
  if (!migrateOut.textContent) renderMigration(state.last_migration);
  if (!document.getElementById("lpn").dataset.touched && state.logical_pages.length) {
    document.getElementById("lpn").value = state.logical_pages[0].lpn;
  }
}

document.getElementById("threshold").addEventListener("input", () => {
  markSettingsTouched("threshold");
});
document.getElementById("lpn").addEventListener("input", (e) => {
  e.target.dataset.touched = "1";
});
document.getElementById("faultPage").addEventListener("input", () => {
  markSettingsTouched("faultPage");
});
document.getElementById("faultPage").addEventListener("change", () => {
  syncFault();
});
document.getElementById("faultToggle").addEventListener("change", () => {
  markSettingsTouched("faultToggle");
  syncFault();
});

async function syncFault() {
  const revAtClick = editRev.fault;
  const enabled = document.getElementById("faultToggle").checked;
  const rawPage = document.getElementById("faultPage").value;
  const atPage = Number(rawPage);
  if (!Number.isInteger(atPage) || atPage < 1 || atPage > 8) {
    // 先在前端拦住非法页序，回包不会到达，输入原样保留。
    setResult(
      document.getElementById("migrateResult"),
      `设置未生效：故障页序号必须在 1–8 之间，已保留输入。块、映射和擦除次数均未改动。`,
      "err",
    );
    renderFaultBadge();
    return;
  }
  const { data } = await jpost("/api/fault", { enabled, at_page: atPage });
  if (!data.ok) {
    // 设置被拒：页面说明原因并保留输入，块/映射/擦除次数均不受影响。
    setResult(
      document.getElementById("migrateResult"),
      `设置未生效：${data.error} 已保留输入；修正后再次调整，或直接执行搬移（设置会随搬移提交）。`,
      "err",
    );
    renderFaultBadge();
    return;
  }
  if (editRev.fault !== revAtClick) {
    // 等待期间又改了值：迟到的回包不回写输入，新值留到下一次执行。
    renderFaultBadge();
    return;
  }
  renderFault(data.fault, true);
}

async function runMigration(prefix) {
  const revAtClick = { ...editRev };
  const settings = migrateSettings();
  const { data } = await jpost("/api/migrate", settings);
  const kind = data.ok ? "ok" : data.status === "none" ? "warn" : "err";
  const shown = data.error || data.message;
  setResult(document.getElementById("migrateResult"), prefix + shown, kind);
  // 设置被拒时保留全部输入，修正后可原样重试；其余结果说明设置已按快照受理。
  if (data.status !== "invalid_settings") confirmSettings(revAtClick);
  else renderFaultBadge();
  await refresh();
}

document.getElementById("migrateBtn").addEventListener("click", () => {
  document.getElementById("migrateBtn").disabled = true;
  runMigration("").finally(() => {
    document.getElementById("migrateBtn").disabled = false;
  });
});

document.getElementById("retryBtn").addEventListener("click", () => {
  const revAtClick = { ...editRev };
  const settings = migrateSettings();
  // 重试同样把“解除故障”与本次搬移一起提交，不依赖设置回包先后。
  settings.fault.enabled = false;
  document.getElementById("retryBtn").disabled = true;
  const prefix = "已解除故障并重试：\n";
  jpost("/api/migrate", settings)
    .then(({ data }) => {
      const kind = data.ok ? "ok" : data.status === "none" ? "warn" : "err";
      const shown = data.error || data.message;
      setResult(document.getElementById("migrateResult"), prefix + shown, kind);
      if (data.ok && editRev.fault === revAtClick.fault) {
        // 解除故障已随搬移提交成功；若等待期间未再编辑，才回写开关。
        document.getElementById("faultToggle").checked = false;
        document.getElementById("faultToggle").dataset.touched = "";
      }
      renderFaultBadge();
      return refresh();
    })
    .finally(() => {
      document.getElementById("retryBtn").disabled = false;
    });
});

document.getElementById("readBtn").addEventListener("click", async () => {
  const lpn = Number(document.getElementById("lpn").value);
  const res = await fetch(`/api/read?lpn=${encodeURIComponent(lpn)}`);
  const data = await res.json();
  const out = document.getElementById("writeResult");
  if (!data.found) {
    setResult(out, `L${lpn} 尚未写入。`, "warn");
    return;
  }
  document.getElementById("content").value = data.content;
  document.getElementById("coldWrite").checked = data.cold;
  setResult(out, `L${lpn} = “${data.content}”\n实际位置：${data.block} / p${data.page}（${data.cold ? "冷数据" : "普通"}，写入序号 ${data.write_seq}）`, "ok");
});

document.getElementById("writeBtn").addEventListener("click", async () => {
  const lpn = Number(document.getElementById("lpn").value);
  const content = document.getElementById("content").value;
  const cold = document.getElementById("coldWrite").checked;
  const { data } = await jpost("/api/write", { lpn, content, cold });
  const out = document.getElementById("writeResult");
  if (!data.ok) {
    setResult(out, data.error, "err");
    return;
  }
  const overwrite = data.overwrote
    ? `覆盖了 ${data.overwrote.block}/p${data.overwrote.page}（该页标记为无效）`
    : "首次写入";
  setResult(out, `L${lpn} 写入成功 → ${data.block} / p${data.page}（${data.cold ? "冷数据" : "普通"}）\n${overwrite}，写入序号 ${data.write_seq}`, "ok");
  await refresh();
});

document.getElementById("resetBtn").addEventListener("click", async () => {
  if (!confirm("重置演练并恢复预置的冷/热数据块？")) return;
  await jpost("/api/reset", {});
  document.getElementById("threshold").dataset.touched = "";
  document.getElementById("lpn").dataset.touched = "";
  document.getElementById("migrateResult").textContent = "";
  document.getElementById("writeResult").textContent = "";
  await refresh();
});

refresh();
