const state = {
  orders: [],
  filterStatus: "all",
  search: "",
  activeOrder: null,
  rotation: 0,
  zoom: 1,
  currency: "S$",
};

const $ = (id) => document.getElementById(id);

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function money(val) {
  return `${state.currency} ${Number(val || 0).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function fmtDatePretty(d) {
  if (!d) return "—";
  const m = String(d).match(/^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$/);
  if (!m) return d;
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const idx = parseInt(m[2], 10) - 1;
  return `${m[1]} ${months[idx] || m[2]} ${m[3]}`;
}

function showLoader(title, sub = "Please wait while we read the document.") {
  $("loadingTitle").textContent = title;
  $("loadingSub").textContent = sub;
  $("loadingOverlay").hidden = false;
}

const MIN_UPLOAD_LOADER_MS = 15000;

function hideLoader() {
  $("loadingOverlay").hidden = true;
}

function toast(msg, type = "info") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("toastContainer").appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      msg = j.detail || JSON.stringify(j);
    } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

function statusPill(status) {
  const map = {
    pending: ["status-pending", "Needs review"],
    approved: ["status-approved", "Approved"],
    emailed: ["status-emailed", "Sent"],
    rejected: ["status-rejected", "Rejected"],
  };
  const [cls, label] = map[status] || ["status-pending", status];
  return `<span class="status-pill ${cls}">● ${label}</span>`;
}

// --- Sidebar Navigation ---
const viewTitles = { inbox: "Order inbox", invoices: "Invoices", activity: "Activity" };
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    btn.classList.add("active");
    const view = btn.dataset.view;
    $(`view-${view}`).classList.add("active");
    $("crumbCurrent").textContent = viewTitles[view] || view;
    renderAllViews();
  });
});

// --- Dashboard Load ---
async function refreshDashboard() {
  const [stats, orders] = await Promise.all([
    api("/api/stats"),
    api(`/api/orders?status=${encodeURIComponent(state.filterStatus)}&search=${encodeURIComponent(state.search)}`),
  ]);
  state.orders = orders;

  const invCount = (stats.approved ?? 0) + (stats.emailed ?? 0);
  $("navPendingCount").textContent = stats.pending ?? 0;
  $("navInvoicesCount").textContent = invCount;

  $("kpiPending").textContent = stats.pending ?? 0;
  $("kpiApproved").textContent = invCount;
  $("kpiInvoices").textContent = invCount;
  $("kpiTotal").textContent = money(stats.total_invoiced ?? 0);
  $("tableCountPill").textContent = orders.length;

  renderAllViews();
}

function renderAllViews() {
  renderOrdersTable();
  renderInvoicesTable();
  renderActivity();
}

function renderOrdersTable() {
  const tbody = $("ordersTbody");
  if (!state.orders.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-row">No orders yet. Click <strong>+ Upload delivery order</strong> or drop a DO image anywhere.</td></tr>`;
    return;
  }

  tbody.innerHTML = state.orders
    .map((o) => {
      const code = o.do_no ? `DO-${esc(o.do_no)}` : `DO-#${o.id}`;
      const poLine = o.po_no ? `PO-${esc(o.po_no)}` : "No PO number";
      const hasAmount = Number(o.total_amount || 0) > 0;
      const amtCell = hasAmount
        ? `<strong>${money(o.total_amount)}</strong>`
        : `<span class="amt-muted">-</span>`;
      const btnLabel = o.status === "pending" ? "Review" : "View";

      return `
        <tr>
          <td>
            <div class="order-code" onclick="openReview(${o.id})">${code}</div>
            <div class="subline">${esc(o.source_filename || o.source)}</div>
          </td>
          <td>
            <div><strong>${esc(o.customer_name || "Unknown customer")}</strong></div>
            <div class="subline">${poLine}</div>
          </td>
          <td>${esc(fmtDatePretty(o.order_date))}</td>
          <td>${amtCell}</td>
          <td>${statusPill(o.status)}</td>
          <td class="right"><div class="row-actions">
            <button class="btn btn-xs btn-outline" onclick="openReview(${o.id})">${btnLabel}</button>
            <button class="btn btn-xs btn-danger-outline" onclick="deleteOrder(${o.id})" title="Delete this order">Delete</button>
          </div></td>
        </tr>
      `;
    })
    .join("");
}

window.deleteOrder = async (orderId) => {
  const o = state.orders.find((x) => x.id === orderId) || {};
  const label = o.do_no ? `DO-${o.do_no}` : `order #${orderId}`;
  const who = o.customer_name ? ` (${o.customer_name})` : "";
  if (!confirm(`Delete ${label}${who}? This removes the order and its items and cannot be undone.`)) return;
  try {
    await api(`/api/orders/${orderId}`, { method: "DELETE" });
    toast(`${label} deleted`, "success");
    await refreshDashboard();
  } catch (err) {
    toast(`Delete failed: ${err.message}`, "error");
  }
};

function renderInvoicesTable() {
  const tbody = $("invoicesTbody");
  const invOrders = state.orders.filter((o) => o.status === "approved" || o.status === "emailed");
  if (!invOrders.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-row">No invoices created yet. Approve an order from Order inbox.</td></tr>`;
    return;
  }
  tbody.innerHTML = invOrders
    .map(
      (o) => `
      <tr>
        <td><strong>INV-${esc(o.invoice_no || o.do_no || o.id)}</strong><div class="subline">DO-${esc(o.do_no || o.id)}</div></td>
        <td><strong>${esc(o.customer_name)}</strong><div class="subline">${esc(o.customer_email || "No email")}</div></td>
        <td>${esc(fmtDatePretty(o.order_date))}</td>
        <td><strong>${money(o.total_amount)}</strong></td>
        <td>${statusPill(o.status)}</td>
        <td class="right"><button class="btn btn-xs btn-outline" onclick="openInvoicePage(${o.id})">Open Invoice</button></td>
      </tr>`
    )
    .join("");
}

function renderActivity() {
  const list = $("activityList");
  if (!state.orders.length) {
    list.innerHTML = `<div class="muted">No activity recorded yet.</div>`;
    return;
  }
  list.innerHTML = state.orders
    .map((o) => {
      const logLine = o.email_logs?.length
        ? ` • Email: <strong>${esc(o.email_logs[0].status === "sent" ? "Sent" : "Pending setup")}</strong> (${esc(o.email_logs[0].recipient)})`
        : "";
      return `
        <div class="activity-row">
          <strong>DO-${esc(o.do_no || o.id)}</strong> (${esc(o.customer_name || "Unknown")}) — ${statusPill(o.status)}${logLine}
          <div class="subline">${esc(o.created_at)}</div>
        </div>`;
    })
    .join("");
}

// --- Upload / Sample / Sync with Persistent Buffering Overlay ---
async function handleFileUpload(file) {
  if (!file) return;
  const loaderStartedAt = Date.now();
  showLoader(`Reading ${file.name}...`, "Uploading image and extracting delivery order details.");
  const fd = new FormData();
  fd.append("file", file);
  try {
    const order = await api("/api/orders/upload", { method: "POST", body: fd });
    await refreshDashboard();
    await openReview(order.id);
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, MIN_UPLOAD_LOADER_MS - (Date.now() - loaderStartedAt))));
    hideLoader();
  } catch (err) {
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, MIN_UPLOAD_LOADER_MS - (Date.now() - loaderStartedAt))));
    hideLoader();
    toast(`Upload failed: ${err.message}`, "error");
  }
}

$("btnUploadDo").addEventListener("click", () => $("fileInput").click());
$("fileInput").addEventListener("change", (e) => {
  handleFileUpload(e.target.files[0]);
  e.target.value = "";
});

const rootDrop = $("appDropRoot");
rootDrop.addEventListener("dragover", (e) => e.preventDefault());
rootDrop.addEventListener("drop", (e) => {
  e.preventDefault();
  if (e.dataTransfer.files?.length) handleFileUpload(e.dataTransfer.files[0]);
});

$("btnSyncInbox").addEventListener("click", async () => {
  showLoader("Checking email inbox...", "Looking for new delivery orders.");
  try {
    const res = await api("/api/inbox/sync", { method: "POST" });
    hideLoader();
    toast(res.message, res.ok ? "success" : "info");
    if (res.ingested > 0) await refreshDashboard();
  } catch (err) {
    hideLoader();
    toast(`Inbox check failed: ${err.message}`, "error");
  }
});

$("searchInput").addEventListener("input", (e) => {
  state.search = e.target.value;
  refreshDashboard();
});
$("statusSelect").addEventListener("change", (e) => {
  state.filterStatus = e.target.value;
  refreshDashboard();
});

// --- Modal Step Management ---
function showEditStep() {
  $("stepEditPage").hidden = false;
  $("stepInvoicePage").hidden = true;
}

function showInvoiceStep(order) {
  $("stepEditPage").hidden = true;
  $("stepInvoicePage").hidden = false;
  $("invoicePreviewFrame").src = `/api/orders/${order.id}/invoice-preview?t=${Date.now()}`;
  $("btnDownloadPdf").href = `/api/orders/${order.id}/invoice-pdf?download=1`;
  $("fInvoiceSendTo").value = order.customer_email || "";
}

function populateOrderModal(order) {
  state.activeOrder = order;
  state.rotation = Number(order.rotation_deg || 0);
  state.zoom = 1;

  $("modalTitle").textContent = `Order DO-${order.do_no || order.id}`;
  const pill = $("modalStatusPill");
  const labelMap = { pending: "Needs review", approved: "Approved", emailed: "Sent", rejected: "Rejected" };
  pill.textContent = `● ${labelMap[order.status] || order.status}`;
  pill.className = `status-pill status-${order.status}`;

  $("fCustomerName").value = order.customer_name || "";
  $("fCustomerEmail").value = order.customer_email || "";
  $("fCustomerAddress").value = order.customer_address || "";
  $("fCustomerAttn").value = order.customer_attn || "";
  $("fDoNo").value = order.do_no || "";
  $("fInvoiceNo").value = order.invoice_no || "";
  $("fInvoiceNo").placeholder = order.do_no ? order.do_no : "25298";
  $("fPoNo").value = order.po_no || "";
  $("fOrderDate").value = order.order_date || "";
  $("fTerms").value = order.terms || "";
  $("fDueDate").value = order.due_date || "";
  $("fDueDate").placeholder = order.order_date || "10.12.2026";
  $("fGstRate").value = order.gst_rate ?? 9;

  renderLineItemRows(order.line_items || []);
  const notes = String(order.notes || "");
  const ci = notes.indexOf("Check items:");
  const warnEl = $("extractWarn");
  if (ci >= 0) {
    // Show the item checks first, then any reader errors recorded before them (e.g. why Gemini failed).
    const before = notes.slice(0, ci).trim();
    warnEl.textContent = "⚠ " + notes.slice(ci) + (before ? `\nDetails: ${before}` : "");
    warnEl.hidden = false;
  } else {
    warnEl.textContent = "";
    warnEl.hidden = true;
  }
  // Which reader produced this order (e.g. "openai:gemini-3.1-flash-lite" = vision model).
  const engine = String(order.extraction_engine || "");
  $("extractEngine").textContent = engine ? `Read by: ${engine}${order.created_at ? " · " + order.created_at.slice(0, 16).replace("T", " ") + " UTC" : ""}` : "";
  recalcTotals();

  const isPdf = (order.image_path || "").toLowerCase().endsWith(".pdf");
  $("doPreviewImg").hidden = isPdf;
  $("doPreviewPdf").hidden = !isPdf;
  if (isPdf) {
    $("doPreviewPdf").src = order.image_path;
  } else {
    $("doPreviewImg").src = order.image_path || "";
    applyImageTransform();
  }
}

window.openReview = async (orderId) => {
  const order = await api(`/api/orders/${orderId}`);
  populateOrderModal(order);
  showEditStep();
  $("reviewModal").hidden = false;
};

window.openInvoicePage = async (orderId) => {
  const order = await api(`/api/orders/${orderId}`);
  populateOrderModal(order);
  showInvoiceStep(order);
  $("reviewModal").hidden = false;
};

function renderLineItemRows(items) {
  const body = $("editItemsBody");
  body.innerHTML = "";
  const rows = items.length
    ? items
    : [{ item_no: "1", qty: 1, unit: "pcs", description: "", rate: 0, amount: 0, suggested_rate: 0 }];

  rows.forEach((it, idx) => {
    const qty = Number(it.qty ?? 1);
    const rate = Number(it.rate ?? 0);
    const sugg = Number(it.suggested_rate ?? 0);
    const ratePh = "-";
    const amtPh = "-";
    const rateVal = rate > 0 ? rate : "";
    const amtVal = rate > 0 ? (qty * rate).toFixed(2) : "";

    const tr = document.createElement("tr");
    tr.dataset.suggestedRate = String(sugg);
    tr.innerHTML = `
      <td><input class="li-no" value="${esc(it.item_no || idx + 1)}" placeholder="${idx + 1}" /></td>
      <td><input class="li-qty" type="number" step="0.01" value="${esc(qty)}" placeholder="1" /></td>
      <td><input class="li-unit" value="${esc(it.unit || "")}" placeholder="pcs" /></td>
      <td><textarea class="li-desc" rows="2" placeholder="Item description">${esc(it.description || "")}</textarea></td>
      <td><input class="li-rate" type="number" step="0.01" value="${esc(rateVal)}" placeholder="${ratePh}" /></td>
      <td><input class="li-amt" type="number" step="0.01" value="${esc(amtVal)}" placeholder="${amtPh}" readonly /></td>
      <td><button type="button" class="btn btn-xs btn-outline li-del">✕</button></td>
    `;
    tr.querySelector(".li-qty").addEventListener("input", recalcTotals);
    tr.querySelector(".li-rate").addEventListener("input", recalcTotals);
    tr.querySelector(".li-del").addEventListener("click", () => {
      tr.remove();
      recalcTotals();
    });
    body.appendChild(tr);
  });
}

$("btnAddRow").addEventListener("click", () => {
  const items = collectFormOrder().line_items;
  items.push({ item_no: String(items.length + 1), qty: 1, unit: "pcs", description: "", rate: 0, amount: 0, suggested_rate: 0 });
  renderLineItemRows(items);
  recalcTotals();
});

function recalcTotals() {
  let subtotal = 0;
  let hasMissingRate = false;

  $("editItemsBody")
    .querySelectorAll("tr")
    .forEach((tr) => {
      const qty = parseFloat(tr.querySelector(".li-qty").value || 0);
      const rawRate = tr.querySelector(".li-rate").value.trim();
      if (rawRate === "") {
        hasMissingRate = true;
        tr.querySelector(".li-amt").value = "";
        tr.querySelector(".li-amt").placeholder = "-";
      } else {
        const rate = parseFloat(rawRate || 0);
        const amt = Math.round(qty * rate * 100) / 100;
        tr.querySelector(".li-amt").value = amt.toFixed(2);
        subtotal += amt;
      }
    });

  const gstRate = parseFloat($("fGstRate").value || 9);
  const subEl = $("tSubtotal");
  const gstEl = $("tGst");
  const totEl = $("tTotal");

  if (hasMissingRate && subtotal === 0) {
    subEl.textContent = "-";
    gstEl.textContent = "-";
    totEl.textContent = "-";
    subEl.classList.add("ph-muted");
    gstEl.classList.add("ph-muted");
    totEl.classList.add("ph-muted");
    $("rateHintNote").textContent = "Unit rate was not on the delivery order. Enter or edit the rate above.";
  } else {
    const gstAmt = Math.round(subtotal * (gstRate / 100) * 100) / 100;
    const total = Math.round((subtotal + gstAmt) * 100) / 100;
    subEl.textContent = money(subtotal);
    gstEl.textContent = money(gstAmt);
    totEl.textContent = money(total);
    subEl.classList.remove("ph-muted");
    gstEl.classList.remove("ph-muted");
    totEl.classList.remove("ph-muted");
    $("rateHintNote").textContent = hasMissingRate ? "Enter unit rate for items above." : "";
  }
}

$("fGstRate").addEventListener("input", recalcTotals);

function collectFormOrder() {
  const line_items = [];
  $("editItemsBody")
    .querySelectorAll("tr")
    .forEach((tr, idx) => {
      const qty = parseFloat(tr.querySelector(".li-qty").value || 0);
      const rawRate = tr.querySelector(".li-rate").value.trim();
      const rate = rawRate === "" ? 0 : parseFloat(rawRate || 0);
      const sugg = parseFloat(tr.dataset.suggestedRate || 0);
      line_items.push({
        item_no: tr.querySelector(".li-no").value || String(idx + 1),
        qty,
        unit: tr.querySelector(".li-unit").value || "",
        description: tr.querySelector(".li-desc").value || "",
        rate,
        amount: Math.round(qty * rate * 100) / 100,
        suggested_rate: sugg,
      });
    });

  const doNo = $("fDoNo").value.trim();
  const invNo = $("fInvoiceNo").value.trim() || doNo;
  const orderDate = $("fOrderDate").value.trim();
  const dueDate = $("fDueDate").value.trim() || orderDate;

  return {
    do_no: doNo,
    invoice_no: invNo,
    po_no: $("fPoNo").value.trim(),
    order_date: orderDate,
    due_date: dueDate,
    terms: $("fTerms").value.trim() || "C.O.D",
    customer_name: $("fCustomerName").value.trim(),
    customer_address: $("fCustomerAddress").value.trim(),
    customer_attn: $("fCustomerAttn").value.trim(),
    customer_email: $("fCustomerEmail").value.trim(),
    gst_rate: parseFloat($("fGstRate").value || 9),
    rotation_deg: state.rotation,
    notes: (state.activeOrder && state.activeOrder.notes) || "",
    line_items,
  };
}

function applyImageTransform() {
  $("doPreviewImg").style.transform = `rotate(${state.rotation}deg) scale(${state.zoom})`;
}
$("btnRotLeft").addEventListener("click", () => { state.rotation -= 90; applyImageTransform(); });
$("btnRotRight").addEventListener("click", () => { state.rotation += 90; applyImageTransform(); });
$("btnZoomIn").addEventListener("click", () => { state.zoom = Math.min(2.5, state.zoom + 0.2); applyImageTransform(); });
$("btnZoomOut").addEventListener("click", () => { state.zoom = Math.max(0.5, state.zoom - 0.2); applyImageTransform(); });

$("btnCloseModal").addEventListener("click", () => { $("reviewModal").hidden = true; });

// Step 1 Buttons: Reject, Save changes, Approve & Create Invoice
$("btnSaveDraft").addEventListener("click", async () => {
  if (!state.activeOrder) return;
  const updated = await api(`/api/orders/${state.activeOrder.id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(collectFormOrder()),
  });
  state.activeOrder = updated;
  toast("Changes saved", "success");
  await refreshDashboard();
});

$("btnRejectOrder").addEventListener("click", async () => {
  if (!state.activeOrder) return;
  const reason = prompt("Reason for rejecting:", "Details incorrect");
  if (reason === null) return;
  await api(`/api/orders/${state.activeOrder.id}/reject`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason }),
  });
  toast("Order rejected", "info");
  $("reviewModal").hidden = true;
  await refreshDashboard();
});

$("btnApproveOrder").addEventListener("click", async () => {
  if (!state.activeOrder) return;
  const blankRates = Array.from($("editItemsBody").querySelectorAll(".li-rate")).filter((el) => el.value.trim() === "");
  if (blankRates.length) {
    const n = blankRates.length;
    if (!confirm(`Unit rate is empty for ${n} item${n > 1 ? "s" : ""}. Create the invoice without a rate for ${n > 1 ? "them" : "it"}?`)) {
      blankRates[0].focus();
      return;
    }
  }

  showLoader("Creating invoice...", "Generating your Tax Invoice PDF.");
  try {
    const res = await api(`/api/orders/${state.activeOrder.id}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order: collectFormOrder(), send_email: false }),
    });
    await refreshDashboard();
    populateOrderModal(res.order);
    showInvoiceStep(res.order);
    hideLoader();
    toast("Invoice created", "success");
  } catch (err) {
    hideLoader();
    toast(`Could not create invoice: ${err.message}`, "error");
  }
});

// Step 2 Buttons: Back to Edit, Download Invoice, Send Mail
$("btnBackToEdit").addEventListener("click", () => {
  showEditStep();
});

$("btnSendMail").addEventListener("click", async () => {
  if (!state.activeOrder) return;
  const to = $("fInvoiceSendTo").value.trim();
  if (!to || !to.includes("@")) {
    toast("Please enter a valid recipient email address.", "error");
    $("fInvoiceSendTo").focus();
    return;
  }
  showLoader("Sending invoice...", `Emailing Tax Invoice to ${to}`);
  try {
    const res = await api(`/api/orders/${state.activeOrder.id}/resend-email`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ recipient_email: to, send_email: true }),
    });
    hideLoader();
    await refreshDashboard();
    if (res.email.sent) {
      populateOrderModal(res.order);
      showInvoiceStep(res.order);
      toast(`Invoice sent to ${to}`, "success");
    } else {
      toast(res.email.message || "Could not send email — check Email Setup in Settings.", "error");
    }
  } catch (err) {
    hideLoader();
    toast(`Send failed: ${err.message}`, "error");
  }
});

// --- Settings & Directory Modal ---
$("btnOpenSettings").addEventListener("click", async () => {
  await loadSettings();
  await loadDirectory();
  $("settingsModal").hidden = false;
});
$("btnCloseSettings").addEventListener("click", () => { $("settingsModal").hidden = true; });

document.querySelectorAll(".stab").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".stab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".stab-pane").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    $(`stab-${b.dataset.stab}`).classList.add("active");
  });
});

async function loadSettings() {
  const s = await api("/api/settings");
  s.smtp_user ||= "stenytr05@gmail.com";
  s.smtp_from_email ||= "stenytr05@gmail.com";
  state.currency = s.currency_symbol || "S$";
  const form = $("settingsForm");
  Object.entries(s).forEach(([k, v]) => {
    if (form.elements[k]) form.elements[k].value = v;
  });
}

$("btnSaveSettings").addEventListener("click", async () => {
  const updates = {};
  Array.from($("settingsForm").elements).forEach((el) => {
    if (el.name) updates[el.name] = el.value;
  });
  await api("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ settings: updates }),
  });
  toast("Settings saved", "success");
  await loadSettings();
  $("settingsModal").hidden = true;
});

async function loadDirectory() {
  const [customers, rates] = await Promise.all([api("/api/customers"), api("/api/rate-card")]);
  $("customersList").innerHTML = customers
    .map((c) => `<div class="mini-item"><div><strong>${esc(c.name)}</strong><br><span class="muted">${esc(c.email)}</span></div><button class="btn btn-xs btn-outline" onclick="delCust(${c.id})">✕</button></div>`)
    .join("");
  $("ratesList").innerHTML = rates
    .map((r) => `<div class="mini-item"><div><strong>${esc(r.keyword)}</strong> (${esc(r.unit)}) • ${money(r.default_rate)}</div><button class="btn btn-xs btn-outline" onclick="delRate(${r.id})">✕</button></div>`)
    .join("");
}

$("customerForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/customers", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: $("custName").value, email: $("custEmail").value, attn: $("custAttn").value }),
  });
  e.target.reset();
  loadDirectory();
});

$("rateForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/rate-card", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ keyword: $("rateKeyword").value, unit: $("rateUnit").value, default_rate: parseFloat($("ratePrice").value || 0) }),
  });
  e.target.reset();
  loadDirectory();
});

window.delCust = async (id) => { await api(`/api/customers/${id}`, { method: "DELETE" }); loadDirectory(); };
window.delRate = async (id) => { await api(`/api/rate-card/${id}`, { method: "DELETE" }); loadDirectory(); };

// Init
api("/api/health").then((health) => {
  if (health.demo_mode) {
    $("btnOpenSettings").hidden = true;
    $("btnSyncInbox").hidden = true;
    $("btnSendMail").hidden = true;
  }
}).catch(() => {});
loadSettings().then(refreshDashboard);
