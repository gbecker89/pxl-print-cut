/* Romeo Print & Cut Studio — Client Controller, Themes, Direct ET-8550 Print & Library */

const state = {
  artworks: [],
  activeArtId: null,
  selectedArtIds: new Set(),
  distributeEnabled: false,
  distributeStyle: "grouped", // "grouped" | "alternating"
  artTransforms: {}, // { [artId]: { fit, zoom, rotation, pan_x, pan_y } }
  disabledIndices: new Set(),
  slotArtMap: {},
  shape: "circle",
  packMode: "auto",
  splitMode: "none",
  customContours: [], // global fallback contour loops [[[x, y], ...]]
  artContours: {},    // per-artwork traced contours { [artId]: [[[x, y], ...]] }
  artContourMeta: {}, // { [artId]: { mode_used, point_count, offset_mm, ... } }
  machineModel: "romeo", // "romeo" (24") | "juliet" (12")
  layout: null,
  hoverSlot: -1,
  pendingCutAction: null,
  pendingPrintProject: null,
  // Library state
  currentProject: null,
  libFolder: "__all__",
  libTag: null,
  libSearch: "",
  libFoldersList: [],
  // Update state
  updateInfo: null,
  updatePollTimer: null,
  // Print queue & DPI auto-size state
  printQueue: [],
  printQueueTimer: null,
  seenJobStatus: {},
  lastAutoJobName: null,
  // Canvas layer inspection & zoom state
  layers: {
    artView: "full", // "full" | "dim" | "hide"
    cuts: true,
    boldCuts: false,
    marks: true,
  },
  canvasZoom: 1,
  canvasPanX: 0,
  canvasPanY: 0,
  // Base finished label size for proportional % scaling & yield advisor
  labelBaseSize: null, // { w, h, r, shape }
  // Active recalled/printed cut code (e.g. "K7M-4Q2")
  activeRecallCode: null,
};

const $ = (id) => document.getElementById(id);

let toastTimer = null;
function showToast(msg, duration = 3600) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), duration);
}

// --- Theme Management (Modern Web Guidance compliant) ---
const systemDarkMql = window.matchMedia("(prefers-color-scheme: dark)");

function getStoredScheme() {
  try {
    const v = localStorage.getItem("color-scheme");
    return v === "light" || v === "dark" ? v : "system";
  } catch {
    return "system";
  }
}

function getStoredPalette() {
  try {
    return localStorage.getItem("romeo-palette") || "cobalt";
  } catch {
    return "cobalt";
  }
}

function applyTheme(scheme, palette) {
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (scheme === "light" || scheme === "dark") {
    meta.content = scheme;
    try { localStorage.setItem("color-scheme", scheme); } catch {}
  } else {
    meta.content = "light dark";
    try { localStorage.removeItem("color-scheme"); } catch {}
  }
  const pal = palette || "cobalt";
  if (pal === "cobalt") {
    delete document.documentElement.dataset.palette;
    try { localStorage.removeItem("romeo-palette"); } catch {}
  } else {
    document.documentElement.dataset.palette = pal;
    try { localStorage.setItem("romeo-palette", pal); } catch {}
  }
  syncThemePickerUI();
}

function syncThemePickerUI() {
  const scheme = getStoredScheme();
  const palette = getStoredPalette();
  const sysLabel = systemDarkMql.matches ? "dark" : "light";
  $("btnSchemeSystem").textContent = `System (${sysLabel})`;

  document.querySelectorAll("#schemePicker .pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.scheme === scheme);
  });
  document.querySelectorAll("#palettePicker .palette-card").forEach((b) => {
    b.classList.toggle("active", b.dataset.palette === palette);
  });
}

systemDarkMql.addEventListener("change", () => syncThemePickerUI());
window.addEventListener("storage", (e) => {
  if (e.key === "color-scheme" || e.key === "romeo-palette") {
    applyTheme(getStoredScheme(), getStoredPalette());
  }
});

function getPayload() {
  const sheetW = parseFloat($("sheetW").value) || 13;
  const sheetH = parseFloat($("sheetH").value) || 19;
  const labelW = parseFloat($("labelW").value) || 3.1;
  const labelH = state.shape === "circle" ? labelW : (parseFloat($("labelH").value) || 2.0);
  const gutterVal =
    state.splitMode === "box"
      ? (parseFloat($("gutterInBox").value) || 0)
      : (parseFloat($("gutterIn").value) || 0);

  return {
    job_name: $("jobName").value.trim() || "labels",
    sheet_w: sheetW,
    sheet_h: sheetH,
    top_band: parseFloat($("topBand").value) || 0,
    margin_left: parseFloat($("marginLeft").value) || 0.15,
    margin_right: parseFloat($("marginRight").value) || 0.15,
    margin_bottom: parseFloat($("marginBottom").value) || 0.15,
    mark_buffer_mm: parseFloat($("markBufferMm").value) ?? 0.5,
    mark_length_mm: parseFloat($("markLengthMm").value) || 7.0,
    mark_stroke_mm: parseFloat($("markStrokeMm").value) || 1.0,
    show_corner_arrow: true,
    split_mode: state.splitMode,
    split_rows: parseInt($("splitRows").value, 10) || 1,
    split_cols: parseInt($("splitCols").value, 10) || 1,
    gutter_in: gutterVal,
    box_w: parseFloat($("boxW").value) || 14.0,
    box_h: parseFloat($("boxH").value) || 10.0,
    box_clearance: parseFloat($("boxClearance").value) || 0.25,
    trim_ticks: $("trimTicks").checked,
    shape: state.shape,
    width: labelW,
    height: labelH,
    corner_radius: parseFloat($("cornerRadius").value) || 0.25,
    bleed: parseFloat($("bleed").value) || 0,
    gap: parseFloat($("gap").value) || 0,
    pack_mode: state.packMode,
    custom_contours: state.customContours,
    art_contours: state.artContours,
    kiss_cut_card: Boolean($("kissCutCard")?.checked),
    card_trim_ticks: Boolean($("cardTrimTicks")?.checked),
    cut_outer_card: Boolean($("cutOuterCard")?.checked),
    outer_card_radius: parseFloat($("outerCardRadius")?.value) || 0.0,
    outer_card_inset_mm: parseFloat($("outerCardInsetMm")?.value) || 0.0,
    disabled_indices: Array.from(state.disabledIndices),
    slot_art_map: state.slotArtMap,
    default_art_id: state.activeArtId,
    distribute_art_ids: state.distributeEnabled ? getOrderedSelectedArtIds() : [],
    distribute_style: state.distributeStyle,
    art_transforms: state.artTransforms,
    show_cut_lines: $("showCutLinesPdf").checked,
    print_recall_code: $("printRecallCode")?.checked !== false,
    scale_x: (parseFloat($("scaleX").value) || 100) / 100.0,
    scale_y: (parseFloat($("scaleY").value) || 100) / 100.0,
    offset_x_mm: parseFloat($("offsetXMm").value) || 0,
    offset_y_mm: parseFloat($("offsetYMm").value) || 0,
    overcut_mm: parseFloat($("overcutMm").value) || 0.5,
    romeo_ip: $("romeoIp").value.trim(),
    romeo_port: parseInt($("romeoPort").value, 10) || 8080,
    printer_ip: $("printerIp").value.trim(),
    printer_port: parseInt($("printerPort").value, 10) || 631,
    printer_media_source: $("printMediaSource").value,
    printer_media_type: $("printMediaType").value,
    printer_quality: parseInt($("printQuality").value, 10) || 4,
    printer_copies: parseInt($("printCopies").value, 10) || 1,
  };
}

let layoutDebounce = null;
function scheduleLayout(resetOverrides = false) {
  if (resetOverrides) {
    state.disabledIndices.clear();
    state.slotArtMap = {};
    state.activeRecallCode = null;
  }
  clearTimeout(layoutDebounce);
  layoutDebounce = setTimeout(fetchLayout, 60);
}

async function fetchLayout() {
  const payload = getPayload();
  try {
    const res = await fetch("/api/layout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) return;
    state.layout = await res.json();
    updatePackPills();
    updateMeta();
    renderArtTray();
    drawSheet();
  } catch (err) {
    console.error("Layout error:", err);
  }
}

function updatePackPills() {
  const wrap = $("packModes");
  if (!state.layout) return;
  const bestCount = Math.max(0, ...state.layout.candidates.map((c) => c.count));
  const buttons = [
    { mode: "auto", label: `Auto (${bestCount})` },
    ...state.layout.candidates.map((c) => ({
      mode: c.mode,
      label: `${c.label} (${c.count})`,
    })),
  ];
  wrap.innerHTML = "";
  for (const b of buttons) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pill" + (state.packMode === b.mode ? " active" : "");
    btn.textContent = b.label;
    btn.addEventListener("click", () => {
      state.packMode = b.mode;
      scheduleLayout(true);
    });
    wrap.appendChild(btn);
  }
}

function fmtDimIn(v) {
  return String(Number(Math.max(0.25, Number(v) || 0.25).toFixed(3)));
}

function captureLabelBaseSize() {
  const w = parseFloat($("labelW")?.value) || 3.1;
  const h = state.shape === "circle" ? w : (parseFloat($("labelH")?.value) || 2.0);
  const r = parseFloat($("cornerRadius")?.value) || 0.25;
  state.labelBaseSize = { w, h, r, shape: state.shape };
  syncLabelScaleReadout();
}

function syncLabelScaleReadout() {
  if (!state.labelBaseSize || !state.labelBaseSize.w) {
    captureLabelBaseSize();
    return;
  }
  const base = state.labelBaseSize;
  const curW = parseFloat($("labelW")?.value) || base.w;
  const pct = Math.max(50, Math.min(200, (curW / base.w) * 100));
  const pctRound = Math.round(pct * 10) / 10;
  const pctInput = $("labelScalePct");
  const rangeInput = $("labelScaleRange");
  if (pctInput && document.activeElement !== pctInput) {
    pctInput.value = String(pctRound);
  }
  if (rangeInput && document.activeElement !== rangeInput) {
    rangeInput.value = String(Math.max(75, Math.min(125, pctRound)));
  }
  const baseEl = $("labelScaleBase");
  if (baseEl) {
    const baseTxt = state.shape === "circle"
      ? `${Number(base.w.toFixed(2))}"`
      : `${Number(base.w.toFixed(2))}"×${Number(base.h.toFixed(2))}"`;
    const diff = pctRound - 100;
    if (Math.abs(diff) < 0.05) {
      baseEl.textContent = `Base: ${baseTxt}`;
    } else {
      const sign = diff > 0 ? "+" : "";
      baseEl.textContent = `${sign}${diff.toFixed(1)}% vs ${baseTxt}`;
    }
  }
}

function applyLabelScalePct(pct, { syncInput = true } = {}) {
  if (!state.labelBaseSize || !state.labelBaseSize.w) captureLabelBaseSize();
  const base = state.labelBaseSize;
  const clamped = Math.max(50, Math.min(200, Number(pct) || 100));
  const factor = clamped / 100;
  const nw = Math.max(0.25, base.w * factor);
  const nh = state.shape === "circle" ? nw : Math.max(0.25, base.h * factor);
  const nr = Math.min(Math.max(0, base.r * factor), Math.min(nw, nh) / 2);

  $("labelW").value = fmtDimIn(nw);
  if (state.shape !== "circle") {
    $("labelH").value = fmtDimIn(nh);
  }
  if (state.shape === "rounded_rect") {
    $("cornerRadius").value = String(Number(nr.toFixed(3)));
  }

  const pctRound = Math.round(clamped * 10) / 10;
  if (syncInput && $("labelScalePct")) $("labelScalePct").value = String(pctRound);
  if ($("labelScaleRange")) $("labelScaleRange").value = String(Math.max(75, Math.min(125, pctRound)));
  syncLabelScaleReadout();
  scheduleLayout(true);
}

function applyYieldSuggestion(s) {
  if (!s) return;
  if (!state.labelBaseSize || !state.labelBaseSize.w) captureLabelBaseSize();
  $("labelW").value = fmtDimIn(s.width);
  if (state.shape !== "circle") {
    $("labelH").value = fmtDimIn(s.height);
  }
  if (state.shape === "rounded_rect" && typeof s.corner_radius === "number") {
    $("cornerRadius").value = String(Number(s.corner_radius.toFixed(3)));
  }
  syncLabelScaleReadout();
  scheduleLayout(true);
  const dimTxt = state.shape === "circle"
    ? `${s.width}"`
    : `${s.width}" × ${s.height}"`;
  const sign = s.delta_pct > 0 ? "+" : "";
  showToast(`Adjusted to ${dimTxt} (${sign}${s.delta_pct}%) → ${s.count} label${s.count === 1 ? "" : "s"}`, 3600);
}

function renderYieldSuggestions() {
  const wrap = $("yieldSuggestions");
  if (!wrap || !state.layout) return;
  const items = state.layout.yield_suggestions || [];
  wrap.innerHTML = "";
  if (!items.length) return;

  const isCircle = state.shape === "circle";
  for (const s of items) {
    const btn = document.createElement("button");
    btn.type = "button";
    const dimTxt = isCircle
      ? `${Number(s.width.toFixed(2))}"`
      : `${Number(s.width.toFixed(2))}×${Number(s.height.toFixed(2))}"`;

    if (s.kind === "shrink_more") {
      btn.className = "ys-pill ys-more";
      btn.innerHTML = `<span>&#9660; ${s.delta_pct.toFixed(1)}% &rarr; <strong>${s.count}</strong> (+${s.delta_count})</span><span class="ys-dim">${dimTxt}</span>`;
      btn.title = `Shrink ${Math.abs(s.delta_pct).toFixed(1)}% to ${dimTxt} to fit ${s.count} labels (+${s.delta_count} more per sheet)`;
    } else if (s.kind === "grow_max_same") {
      btn.className = "ys-pill ys-max";
      btn.innerHTML = `<span>&#9650; +${s.delta_pct.toFixed(1)}% &rarr; max <strong>${s.count}</strong></span><span class="ys-dim">${dimTxt}</span>`;
      btn.title = `Grow up to +${s.delta_pct.toFixed(1)}% bigger (${dimTxt}) and still keep all ${s.count} labels!`;
    } else {
      btn.className = "ys-pill ys-fewer";
      const thrNote = s.threshold_pct ? `Past +${s.threshold_pct.toFixed(1)}% drops to ${s.count} (${s.delta_count}). ` : "";
      btn.innerHTML = `<span>&#9650; +${s.delta_pct.toFixed(1)}% &rarr; ${s.count} (${s.delta_count})</span><span class="ys-dim">${dimTxt}</span>`;
      btn.title = `${thrNote}Click for max size (${dimTxt}) at ${s.count} labels`;
    }

    btn.addEventListener("click", () => applyYieldSuggestion(s));
    wrap.appendChild(btn);
  }
}

function updateMeta() {
  if (!state.layout) return;
  const { active_count, total_count, marks, mode_used, split } = state.layout;
  const payload = getPayload();
  $("yieldBadge").textContent = `${active_count} label${active_count === 1 ? "" : "s"}`;
  renderYieldSuggestions();
  const skipped = total_count - active_count;
  const skipNote = skipped > 0 ? ` (${skipped} skipped)` : "";
  const splitStr =
    split && (split.rows > 1 || split.cols > 1 || split.horiz_cuts.length || split.vert_cuts.length)
      ? ` · ${split.summary}`
      : "";
  const projPrefix = state.activeRecallCode
    ? `[CUT: ${state.activeRecallCode}] `
    : (state.currentProject ? `[${state.currentProject.name}] ` : "");

  $("canvasMeta").textContent =
    `${projPrefix}${payload.sheet_w}"×${payload.sheet_h}" · ${active_count} active${skipNote} · ` +
    `${mode_used} · Reg ${marks.width_in.toFixed(3)}"×${marks.height_in.toFixed(3)}"${splitStr}`;

  if (split) {
    $("splitBadge").textContent =
      split.rows * split.cols > 1 || split.horiz_cuts.length || split.vert_cuts.length
        ? `${split.rows * split.cols} pcs (${split.piece_w.toFixed(1)}"×${split.piece_h.toFixed(1)}")`
        : "Full sheet";
    $("splitSummary").textContent = split.summary;
  }

  const warn = $("marginWarn");
  const distL = marks.left;
  const distR = payload.sheet_w - marks.right;
  const distB = marks.bottom;
  const minEdge = Math.min(distL, distR, distB);
  const warns = [];
  if (state.machineModel === "juliet" && payload.sheet_w > 12.1) {
    warns.push(
      `Sheet width (${payload.sheet_w}") exceeds Siser Juliet's 12" max cut width — switch to Siser Romeo (24") or a ≤12" wide sheet.`
    );
  }
  if (minEdge < 0.14) {
    warns.push(
      `L-marks are ${minEdge.toFixed(2)}" from the paper edge — standard (non-borderless) printing clips below 0.12"–0.15". Increase L/R/B margins to ≥0.15".`
    );
  }
  if (warns.length) {
    warn.textContent = warns.join(" ");
    warn.classList.remove("hidden");
  } else {
    warn.classList.add("hidden");
  }
}

function syncSplitUI() {
  document.querySelectorAll("#splitModeTabs .pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.splitMode === state.splitMode);
  });
  $("splitManualBox").classList.toggle("hidden", state.splitMode !== "manual");
  $("splitBoxTarget").classList.toggle("hidden", state.splitMode !== "box");
  $("splitCommonOpts").classList.toggle("hidden", state.splitMode === "none");
}

let canvasTransform = { ox: 0, oy: 0, pxPerIn: 1, sheetW: 13, sheetH: 19 };

function drawRoundedRectPath(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function getContoursForArt(artId) {
  if (artId && state.artContours[artId]?.length) return state.artContours[artId];
  return state.customContours || [];
}

function traceCustomContoursPath(ctx, loops, cx, cy, unrotW, unrotH, rotated) {
  ctx.beginPath();
  for (const loop of loops) {
    if (!loop || loop.length < 3) continue;
    for (let i = 0; i < loop.length; i++) {
      const lx = (loop[i][0] - 0.5) * unrotW;
      const lyUp = (loop[i][1] - 0.5) * unrotH;
      const rx = rotated ? -lyUp : lx;
      const ry = rotated ? lx : lyUp;
      const px = cx + rx;
      const py = cy - ry;
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.closePath();
  }
}

function traceShape(ctx, shape, cx, cy, w, h, radius, customLoops = null, unrotW = w, unrotH = h, rotated = false) {
  if (shape === "custom" && customLoops && customLoops.length) {
    traceCustomContoursPath(ctx, customLoops, cx, cy, unrotW, unrotH, rotated);
    return;
  }
  if (shape === "circle") {
    ctx.beginPath();
    ctx.arc(cx, cy, w / 2, 0, Math.PI * 2);
    ctx.closePath();
  } else if (shape === "oval") {
    ctx.beginPath();
    ctx.ellipse(cx, cy, w / 2, h / 2, 0, 0, Math.PI * 2);
    ctx.closePath();
  } else if (shape === "rounded_rect" && radius > 0.5) {
    drawRoundedRectPath(ctx, cx - w / 2, cy - h / 2, w, h, radius);
  } else {
    ctx.beginPath();
    ctx.rect(cx - w / 2, cy - h / 2, w, h);
    ctx.closePath();
  }
}

function syncZoomReadout() {
  const pct = Math.round((state.canvasZoom || 1) * 100);
  const btn = $("btnZoomReset");
  if (btn) {
    btn.textContent = `${pct}%`;
    btn.setAttribute("aria-pressed", String(state.canvasZoom > 1.01));
  }
}

function zoomCanvasTo(nextZoom, pivotPx = null, pivotPy = null) {
  const clamped = Math.max(1, Math.min(8, Number(nextZoom) || 1));
  const ct = canvasTransform;
  if (clamped <= 1.01) {
    state.canvasZoom = 1;
    state.canvasPanX = 0;
    state.canvasPanY = 0;
    syncZoomReadout();
    drawSheet();
    return;
  }
  if (ct && ct.pxPerIn > 0 && ct.fitPxPerIn > 0 && ct.cssW > 0) {
    const px = pivotPx !== null ? pivotPx : ct.cssW / 2;
    const py = pivotPy !== null ? pivotPy : ct.cssH / 2;
    const xIn = (px - ct.ox) / ct.pxPerIn;
    const yIn = ct.sheetH - (py - ct.oy) / ct.pxPerIn;
    const newPxPerIn = ct.fitPxPerIn * clamped;
    const newSheetPxW = ct.sheetW * newPxPerIn;
    const newSheetPxH = ct.sheetH * newPxPerIn;
    const newBaseOx = (ct.cssW - newSheetPxW) / 2 + 10;
    const newBaseOy = (ct.cssH - newSheetPxH) / 2 + 10;
    state.canvasPanX = px - newBaseOx - xIn * newPxPerIn;
    state.canvasPanY = py - newBaseOy - (ct.sheetH - yIn) * newPxPerIn;
  }
  state.canvasZoom = clamped;
  syncZoomReadout();
  drawSheet();
}

function focusSlotZoom(slot) {
  const ct = canvasTransform;
  if (!slot || !ct || !ct.fitPxPerIn) return;
  if (state.canvasZoom >= 2.2) {
    zoomCanvasTo(1);
    return;
  }
  const targetH = ct.cssH * 0.72;
  const targetW = ct.cssW * 0.72;
  const zH = targetH / Math.max(1, slot.h * ct.fitPxPerIn);
  const zW = targetW / Math.max(1, slot.w * ct.fitPxPerIn);
  const clamped = Math.max(2.5, Math.min(6, Math.min(zH, zW)));
  const newPxPerIn = ct.fitPxPerIn * clamped;
  const newSheetPxW = ct.sheetW * newPxPerIn;
  const newSheetPxH = ct.sheetH * newPxPerIn;
  const newBaseOx = (ct.cssW - newSheetPxW) / 2 + 10;
  const newBaseOy = (ct.cssH - newSheetPxH) / 2 + 10;
  state.canvasZoom = clamped;
  state.canvasPanX = ct.cssW / 2 - newBaseOx - slot.cx * newPxPerIn;
  state.canvasPanY = ct.cssH / 2 - newBaseOy - (ct.sheetH - slot.cy) * newPxPerIn;
  syncZoomReadout();
  drawSheet();
}

function drawSheet() {
  const wrap = $("canvasWrap");
  const canvas = $("sheetCanvas");
  const layout = state.layout;
  if (!layout) return;

  const payload = getPayload();
  const rect = wrap.getBoundingClientRect();
  const cssW = Math.max(280, Math.floor(rect.width - 16));
  const cssH = Math.max(240, Math.floor(rect.height - 16));

  const rulerPad = 24;
  const fitPxPerIn = Math.min(
    (cssW - rulerPad - 20) / payload.sheet_w,
    (cssH - rulerPad - 20) / payload.sheet_h
  );
  const zoom = Math.max(1, Math.min(8, Number(state.canvasZoom || 1)));
  state.canvasZoom = zoom;
  const pxPerIn = fitPxPerIn * zoom;
  canvas.classList.toggle("can-pan", zoom > 1.01);

  const layers = state.layers || { artView: "full", cuts: true, boldCuts: false, marks: true };
  const artView = layers.artView || "full";
  const showCuts = layers.cuts !== false;
  const boldCuts = Boolean(layers.boldCuts);
  const showMarks = layers.marks !== false;

  const strokeCutPath = (isHover, isCustom, isOuterCard = false) => {
    const baseW = isHover
      ? 2.6
      : boldCuts
        ? (isOuterCard ? 2.4 : 2.8)
        : artView === "hide"
          ? (isOuterCard ? 1.8 : 2.1)
          : (isCustom ? 1.65 : (isOuterCard ? 1.45 : 1.25));
    const mainColor = isHover
      ? "#f97316"
      : artView === "hide"
        ? (isOuterCard ? "#0369a1" : "#0284c7")
        : boldCuts
          ? "#00e5ff"
          : "#06b6d4";

    ctx.lineJoin = "round";
    ctx.lineCap = "round";

    // Draw a crisp contrast halo under bold or dimmed-artwork cut lines so cyan never vanishes against cream or charcoal
    if (boldCuts || (artView === "dim" && !isHover)) {
      ctx.save();
      ctx.strokeStyle = artView === "hide" ? "rgba(2, 132, 199, 0.22)" : "rgba(15, 23, 42, 0.88)";
      ctx.lineWidth = baseW + (boldCuts ? 2.6 : 1.5);
      ctx.stroke();
      ctx.restore();
    }

    ctx.strokeStyle = mainColor;
    ctx.lineWidth = baseW;
    ctx.stroke();
  };

  const dpr = window.devicePixelRatio || 1;
  canvas.style.width = `${cssW}px`;
  canvas.style.height = `${cssH}px`;
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);

  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const sheetPxW = payload.sheet_w * pxPerIn;
  const sheetPxH = payload.sheet_h * pxPerIn;
  const baseOx = (cssW - sheetPxW) / 2 + 10;
  const baseOy = (cssH - sheetPxH) / 2 + 10;

  if (zoom <= 1.01) {
    state.canvasPanX = 0;
    state.canvasPanY = 0;
  } else {
    const maxPanX = Math.max(40, (sheetPxW - cssW) / 2 + 90);
    const maxPanY = Math.max(40, (sheetPxH - cssH) / 2 + 90);
    state.canvasPanX = Math.max(-maxPanX, Math.min(maxPanX, state.canvasPanX));
    state.canvasPanY = Math.max(-maxPanY, Math.min(maxPanY, state.canvasPanY));
  }

  const ox = baseOx + state.canvasPanX;
  const oy = baseOy + state.canvasPanY;
  canvasTransform = {
    ox,
    oy,
    baseOx,
    baseOy,
    fitPxPerIn,
    pxPerIn,
    cssW,
    cssH,
    sheetW: payload.sheet_w,
    sheetH: payload.sheet_h,
  };

  const toX = (xIn) => ox + xIn * pxPerIn;
  const toY = (yIn) => oy + (payload.sheet_h - yIn) * pxPerIn;

  ctx.fillStyle = "#1c212b";
  ctx.fillRect(0, 0, cssW, cssH);

  ctx.save();
  ctx.shadowColor = "rgba(0, 0, 0, 0.35)";
  ctx.shadowBlur = 22;
  ctx.shadowOffsetY = 6;
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(ox, oy, sheetPxW, sheetPxH);
  ctx.restore();

  ctx.fillStyle = "#9aa4b8";
  ctx.strokeStyle = "#485164";
  ctx.font = "10px system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  const subStep = pxPerIn >= 95 ? 0.25 : pxPerIn >= 48 ? 0.5 : 1;
  for (let v = 0; v <= payload.sheet_w + 1e-6; v += subStep) {
    const isWhole = Math.abs(v - Math.round(v)) < 1e-4;
    const x = ox + v * pxPerIn;
    if (x < -10 || x > cssW + 10) continue;
    ctx.beginPath();
    ctx.moveTo(x, oy - (isWhole ? 6 : 3.5));
    ctx.lineTo(x, oy);
    ctx.stroke();
    if (isWhole && v > 0 && pxPerIn >= 18) ctx.fillText(`${Math.round(v)}"`, x, oy - 14);
  }
  ctx.textAlign = "right";
  for (let v = 0; v <= payload.sheet_h + 1e-6; v += subStep) {
    const isWhole = Math.abs(v - Math.round(v)) < 1e-4;
    const y = toY(v);
    if (y < -10 || y > cssH + 10) continue;
    ctx.beginPath();
    ctx.moveTo(ox - (isWhole ? 6 : 3.5), y);
    ctx.lineTo(ox, y);
    ctx.stroke();
    if (isWhole && v > 0 && pxPerIn >= 18) ctx.fillText(`${Math.round(v)}"`, ox - 8, y);
  }

  ctx.strokeStyle = "rgba(0,0,0,0.06)";
  ctx.lineWidth = 1;
  for (let i = 1; i < payload.sheet_w; i++) {
    ctx.beginPath();
    ctx.moveTo(toX(i), oy);
    ctx.lineTo(toX(i), oy + sheetPxH);
    ctx.stroke();
  }
  for (let i = 1; i < payload.sheet_h; i++) {
    ctx.beginPath();
    ctx.moveTo(ox, toY(i));
    ctx.lineTo(ox + sheetPxW, toY(i));
    ctx.stroke();
  }

  // Top Matless Roller Band (Amber)
  if (showMarks && payload.top_band > 0.01) {
    const bandH = payload.top_band * pxPerIn;
    ctx.save();
    ctx.beginPath();
    ctx.rect(ox, oy, sheetPxW, bandH);
    ctx.clip();
    ctx.fillStyle = "rgba(245, 158, 11, 0.14)";
    ctx.fillRect(ox, oy, sheetPxW, bandH);
    ctx.strokeStyle = "rgba(217, 119, 6, 0.28)";
    ctx.lineWidth = 1;
    for (let x = ox - bandH; x < ox + sheetPxW + bandH; x += 12) {
      ctx.beginPath();
      ctx.moveTo(x, oy);
      ctx.lineTo(x + bandH, oy + bandH);
      ctx.stroke();
    }
    ctx.restore();

    ctx.strokeStyle = "#d97706";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(ox, oy + bandH);
    ctx.lineTo(ox + sheetPxW, oy + bandH);
    ctx.stroke();
    ctx.setLineDash([]);

    if (bandH >= 15) {
      ctx.fillStyle = "#92400e";
      ctx.font = "bold 10.5px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(
        `MATLESS ROLLER ZONE (${payload.top_band.toFixed(2)}" — NO PRINT / CUT)`,
        ox + sheetPxW / 2,
        oy + bandH / 2
      );
    }
  }

  // Split Gutters & Trim Lines (Rose)
  const sr = layout.split;
  if (showMarks && sr && (sr.horiz_cuts.length || sr.vert_cuts.length)) {
    const gPx = (sr.gutter_in || 0) * pxPerIn;
    ctx.save();
    for (const yIn of sr.horiz_cuts) {
      const y = toY(yIn);
      if (gPx > 1) {
        ctx.fillStyle = "rgba(236, 72, 153, 0.12)";
        ctx.fillRect(ox, y - gPx / 2, sheetPxW, gPx);
      }
      ctx.strokeStyle = "#db2777";
      ctx.lineWidth = 1.25;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(ox, y);
      ctx.lineTo(ox + sheetPxW, y);
      ctx.stroke();
      ctx.setLineDash([]);

      if (payload.trim_ticks) {
        ctx.strokeStyle = "#4b5563";
        ctx.lineWidth = 1.5;
        const inset = Math.max(0.14, payload.margin_left) * pxPerIn;
        const tick = (4.5 / 25.4) * pxPerIn;
        ctx.beginPath();
        ctx.moveTo(ox + inset, y);
        ctx.lineTo(ox + inset + tick, y);
        ctx.moveTo(ox + sheetPxW - inset - tick, y);
        ctx.lineTo(ox + sheetPxW - inset, y);
        ctx.stroke();
      }
    }

    for (const xIn of sr.vert_cuts) {
      const x = toX(xIn);
      if (gPx > 1) {
        ctx.fillStyle = "rgba(236, 72, 153, 0.12)";
        ctx.fillRect(x - gPx / 2, oy, gPx, sheetPxH);
      }
      ctx.strokeStyle = "#db2777";
      ctx.lineWidth = 1.25;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(x, oy);
      ctx.lineTo(x, oy + sheetPxH);
      ctx.stroke();
      ctx.setLineDash([]);

      if (payload.trim_ticks) {
        ctx.strokeStyle = "#4b5563";
        ctx.lineWidth = 1.5;
        const inset = Math.max(0.14, payload.margin_bottom) * pxPerIn;
        const tick = (4.5 / 25.4) * pxPerIn;
        ctx.beginPath();
        ctx.moveTo(x, oy + sheetPxH - inset);
        ctx.lineTo(x, oy + sheetPxH - inset - tick);
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  // Slots & Cyan Cut Lines
  const bleedPx = payload.bleed * pxPerIn;
  const radiusPx = payload.corner_radius * pxPerIn;

  for (const slot of layout.slots) {
    const cx = toX(slot.cx);
    const cy = toY(slot.cy);
    const w = slot.w * pxPerIn;
    const h = slot.h * pxPerIn;
    const bw = w + 2 * bleedPx;
    const bh = h + 2 * bleedPx;
    const br = payload.shape === "rounded_rect" ? radiusPx + bleedPx : 0;

    const customLoops = payload.shape === "custom" ? getContoursForArt(slot.art_id) : null;
    const unrotW = payload.width * pxPerIn;
    const unrotH = (payload.shape === "circle" ? payload.width : payload.height) * pxPerIn;
    const clipShape = (payload.shape === "custom" && payload.kiss_cut_card) ? "rect" : payload.shape;

    if (!slot.enabled) {
      ctx.save();
      traceShape(ctx, clipShape, cx, cy, w, h, radiusPx, clipShape === "custom" ? customLoops : null, unrotW, unrotH, slot.rotated);
      ctx.fillStyle = "rgba(148, 163, 184, 0.18)";
      ctx.fill();
      ctx.strokeStyle = "rgba(100, 116, 139, 0.55)";
      ctx.setLineDash([3, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();
      continue;
    }

    const art = state.artworks.find((a) => a.id === slot.art_id);
    if (artView !== "hide") {
      if (art && art.img && art.img.complete) {
        const tr = getArtTransform(art.id);
        ctx.save();
        traceShape(ctx, clipShape, cx, cy, bw, bh, br, clipShape === "custom" ? customLoops : null, unrotW, unrotH, slot.rotated);
        ctx.clip();
        if (artView === "dim") ctx.globalAlpha = 0.24;

        ctx.translate(cx, cy);
        if (slot.rotated) ctx.rotate(-Math.PI / 2);

        const targetW = slot.rotated ? bh : bw;
        const targetH = slot.rotated ? bw : bh;
        const offX = (tr.pan_x || 0) * targetW;
        const offY = (tr.pan_y || 0) * targetH;
        ctx.translate(offX, offY);

        if (tr.rotation) ctx.rotate((tr.rotation * Math.PI) / 180);

        const iw = art.img.naturalWidth || 1;
        const ih = art.img.naturalHeight || 1;
        const effIw = (tr.rotation % 180 !== 0) ? ih : iw;
        const effIh = (tr.rotation % 180 !== 0) ? iw : ih;
        const s =
          (tr.fit === "contain"
            ? Math.min(targetW / effIw, targetH / effIh)
            : Math.max(targetW / effIw, targetH / effIh)) * (tr.zoom || 1.0);
        ctx.drawImage(art.img, (-iw * s) / 2, (-ih * s) / 2, iw * s, ih * s);
        ctx.restore();
      } else {
        ctx.save();
        traceShape(ctx, clipShape, cx, cy, bw, bh, br, clipShape === "custom" ? customLoops : null, unrotW, unrotH, slot.rotated);
        ctx.fillStyle = "rgba(8, 145, 178, 0.08)";
        ctx.fill();
        ctx.restore();
      }
    } else if (art && pxPerIn >= 22) {
      // Subtle slot name watermark when artwork is hidden so you know which design each cut path belongs to
      ctx.save();
      ctx.fillStyle = "rgba(100, 116, 139, 0.52)";
      const fs = Math.max(8, Math.min(11, Math.round(Math.min(w, h) * 0.11)));
      ctx.font = `600 ${fs}px system-ui, sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      const rawName = String(art.name || "").replace(/\.[^.]+$/, "");
      const maxChars = Math.max(6, Math.floor((w - 10) / (fs * 0.58)));
      const labelTxt = rawName.length > maxChars ? rawName.slice(0, maxChars - 1) + "…" : rawName;
      ctx.fillText(labelTxt, cx, cy);
      ctx.restore();
    }

    if (showMarks && bleedPx > 0.8) {
      ctx.save();
      traceShape(ctx, clipShape, cx, cy, bw, bh, br, clipShape === "custom" ? customLoops : null, unrotW, unrotH, slot.rotated);
      ctx.strokeStyle = "rgba(239, 68, 68, 0.45)";
      ctx.lineWidth = 0.8;
      ctx.setLineDash([2, 2]);
      ctx.stroke();
      ctx.restore();
    }

    // In Kiss-Cut Card mode, draw either solid cyan outer card cut line (when weeding webbing) or subtle dashed card edge
    if (payload.shape === "custom" && payload.kiss_cut_card) {
      ctx.save();
      if (payload.cut_outer_card) {
        if (showCuts) {
          const insetPx = Math.max(0, (payload.outer_card_inset_mm / 25.4) * pxPerIn);
          const ow = Math.max(2, w - 2 * insetPx);
          const oh = Math.max(2, h - 2 * insetPx);
          const orad = (payload.outer_card_radius || 0) * pxPerIn;
          const oshape = orad > 0.5 ? "rounded_rect" : "rect";
          traceShape(ctx, oshape, cx, cy, ow, oh, orad);
          strokeCutPath(state.hoverSlot === slot.index, false, true);
        }
      } else if (showMarks || artView === "hide") {
        ctx.strokeStyle = artView === "hide" ? "rgba(148, 163, 184, 0.72)" : "rgba(148, 163, 184, 0.65)";
        ctx.lineWidth = 0.9;
        ctx.setLineDash([3, 3]);
        ctx.strokeRect(cx - w / 2, cy - h / 2, w, h);
        ctx.setLineDash([]);
      }
      ctx.restore();
    }

    if (showCuts) {
      ctx.save();
      traceShape(ctx, payload.shape, cx, cy, w, h, radiusPx, customLoops, unrotW, unrotH, slot.rotated);
      strokeCutPath(state.hoverSlot === slot.index, payload.shape === "custom", false);
      ctx.restore();
    }
  }

  // 7mm x 1mm Black L-marks
  if (showMarks) {
    const m = layout.marks;
    const arm = (payload.mark_length_mm / 25.4) * pxPerIn;
    const thick = Math.max(1.5, (payload.mark_stroke_mm / 25.4) * pxPerIn);
    const half = thick / 2;

    const mx0 = toX(m.left);
    const mx1 = toX(m.right);
    const my0 = toY(m.bottom);
    const my1 = toY(m.top);

    ctx.fillStyle = "#000000";
    ctx.fillRect(mx0 - half, my0 - half, arm + half, thick);
    ctx.fillRect(mx0 - half, my0 - arm, thick, arm + half);
    ctx.fillRect(mx1 - arm, my0 - half, arm + half, thick);
    ctx.fillRect(mx1 - half, my0 - arm, thick, arm + half);
    ctx.fillRect(mx1 - arm, my1 - half, arm + half, thick);
    ctx.fillRect(mx1 - half, my1 - half, thick, arm + half);
    ctx.fillRect(mx0 - half, my1 - half, arm + half, thick);
    ctx.fillRect(mx0 - half, my1 - half, thick, arm + half);

    const triW = (2.4 / 25.4) * pxPerIn;
    const triH = (2.0 / 25.4) * pxPerIn;
    const tx = mx0 + (3.5 / 25.4) * pxPerIn;
    const ty = my0 + half + (1.8 / 25.4) * pxPerIn;
    ctx.beginPath();
    ctx.moveTo(tx, ty);
    ctx.lineTo(tx - triW / 2, ty + triH);
    ctx.lineTo(tx + triW / 2, ty + triH);
    ctx.closePath();
    ctx.fill();

    ctx.strokeStyle = "rgba(0,0,0,0.16)";
    ctx.lineWidth = 0.75;
    ctx.setLineDash([4, 4]);
    ctx.strokeRect(mx0, my1, mx1 - mx0, my0 - my1);
    ctx.setLineDash([]);

    // Preview tiny camera-safe cut recall stamp centered in the top strip
    if (payload.print_recall_code && pxPerIn >= 18) {
      const stampYIn =
        payload.top_band >= 0.38
          ? Math.min(payload.sheet_h - 0.24, Math.max(m.top + 0.16, payload.sheet_h - payload.top_band + 0.18))
          : m.bottom >= 0.30
            ? Math.max(0.18, m.bottom - 0.14)
            : payload.sheet_h - 0.20;
      const stampY = toY(stampYIn);
      const codeLabel = state.activeRecallCode ? `CUT: ${state.activeRecallCode}` : "CUT: AUTO-6CHAR";
      const fs = Math.max(8, Math.min(12, Math.round(pxPerIn * 0.12)));
      ctx.save();
      ctx.fillStyle = state.activeRecallCode ? "rgba(15, 23, 42, 0.82)" : "rgba(71, 85, 105, 0.58)";
      ctx.font = `700 ${fs}px ui-monospace, SFMono-Regular, Menlo, monospace`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(codeLabel, ox + sheetPxW / 2, stampY);
      ctx.restore();
    }
  }

  drawCropPreview();
}

function getArtTransform(artId) {
  if (!state.artTransforms[artId]) {
    state.artTransforms[artId] = { fit: "cover", zoom: 1.0, rotation: 0, pan_x: 0, pan_y: 0 };
  }
  const tr = state.artTransforms[artId];
  if (typeof tr.pan_x !== "number") tr.pan_x = 0;
  if (typeof tr.pan_y !== "number") tr.pan_y = 0;
  return tr;
}

function clampPan(tr) {
  const limit = Math.max(0.85, (tr.zoom || 1.0) * 0.85);
  tr.pan_x = Math.max(-limit, Math.min(limit, tr.pan_x));
  tr.pan_y = Math.max(-limit, Math.min(limit, tr.pan_y));
}

function drawCropPreview() {
  const canvas = $("cropCanvas");
  if (!canvas || !state.activeArtId) return;
  const art = state.artworks.find((a) => a.id === state.activeArtId);
  if (!art || !art.img || !art.img.complete) return;

  const dpr = window.devicePixelRatio || 1;
  const size = 116;
  if (canvas.width !== Math.round(size * dpr)) {
    canvas.width = Math.round(size * dpr);
    canvas.height = Math.round(size * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  ctx.clearRect(0, 0, size, size);
  ctx.fillStyle = "#181c24";
  ctx.fillRect(0, 0, size, size);

  const payload = getPayload();
  const lw = payload.width + 2 * payload.bleed;
  const lh = (payload.shape === "circle" ? payload.width : payload.height) + 2 * payload.bleed;
  const pad = 10;
  const scaleBox = Math.min((size - pad * 2) / lw, (size - pad * 2) / lh);
  const bw = lw * scaleBox;
  const bh = lh * scaleBox;
  const br = payload.shape === "rounded_rect" ? (payload.corner_radius + payload.bleed) * scaleBox : 0;
  const cx = size / 2;
  const cy = size / 2;

  const tr = getArtTransform(art.id);
  const customLoops = payload.shape === "custom" ? getContoursForArt(art.id) : null;
  const clipShape = (payload.shape === "custom" && payload.kiss_cut_card) ? "rect" : payload.shape;
  ctx.save();
  traceShape(ctx, clipShape, cx, cy, bw, bh, br, clipShape === "custom" ? customLoops : null, bw, bh, false);
  ctx.fillStyle = "#ffffff";
  ctx.fill();
  ctx.clip();

  ctx.translate(cx + tr.pan_x * bw, cy + tr.pan_y * bh);
  if (tr.rotation) ctx.rotate((tr.rotation * Math.PI) / 180);

  const iw = art.img.naturalWidth || 1;
  const ih = art.img.naturalHeight || 1;
  const effIw = (tr.rotation % 180 !== 0) ? ih : iw;
  const effIh = (tr.rotation % 180 !== 0) ? iw : ih;
  const s =
    (tr.fit === "contain"
      ? Math.min(bw / effIw, bh / effIh)
      : Math.max(bw / effIw, bh / effIh)) * (tr.zoom || 1.0);
  ctx.drawImage(art.img, (-iw * s) / 2, (-ih * s) / 2, iw * s, ih * s);
  ctx.restore();

  // Cut shape outline & subtle center crosshair
  ctx.save();
  traceShape(ctx, payload.shape, cx, cy, bw, bh, br, customLoops, bw, bh, false);
  ctx.strokeStyle = "#22d3ee";
  ctx.lineWidth = 1.6;
  ctx.stroke();
  ctx.strokeStyle = "rgba(255,255,255,0.4)";
  ctx.lineWidth = 0.8;
  ctx.beginPath();
  ctx.moveTo(cx - 8, cy); ctx.lineTo(cx + 8, cy);
  ctx.moveTo(cx, cy - 8); ctx.lineTo(cx, cy + 8);
  ctx.stroke();
  ctx.restore();
}

function hitTestSlot(evt) {
  if (!state.layout) return -1;
  const canvas = $("sheetCanvas");
  const rect = canvas.getBoundingClientRect();
  const px = evt.clientX - rect.left;
  const py = evt.clientY - rect.top;
  const xIn = (px - canvasTransform.ox) / canvasTransform.pxPerIn;
  const yIn = canvasTransform.sheetH - (py - canvasTransform.oy) / canvasTransform.pxPerIn;

  for (const s of state.layout.slots) {
    if (Math.abs(xIn - s.cx) <= s.w / 2 && Math.abs(yIn - s.cy) <= s.h / 2) {
      return s.index;
    }
  }
  return -1;
}

function getOrderedSelectedArtIds() {
  return state.artworks.filter((a) => state.selectedArtIds.has(a.id)).map((a) => a.id);
}

function syncDistributeUI() {
  const trayBar = $("artTrayBar");
  const distBar = $("artDistributeBar");
  const btnGrouped = $("btnDistributeGrouped");
  const btnAlt = $("btnDistributeAlt");
  const summary = $("artDistributeSummary");
  if (!trayBar || !distBar) return;

  trayBar.classList.toggle("hidden", state.artworks.length === 0);
  distBar.classList.toggle("hidden", state.artworks.length < 2);

  const selIds = getOrderedSelectedArtIds();
  const selCount = selIds.length;
  btnGrouped.textContent = selCount >= 2 ? `Distribute Evenly (${selCount})` : "Distribute Evenly";
  btnAlt.textContent = selCount >= 2 ? `Alternating (${selCount})` : "Alternating";
  btnGrouped.classList.toggle("active", state.distributeEnabled && state.distributeStyle === "grouped" && selCount >= 2);
  btnAlt.classList.toggle("active", state.distributeEnabled && state.distributeStyle === "alternating" && selCount >= 2);

  if (state.distributeEnabled && selCount >= 2) {
    const counts = state.layout?.artwork_counts || {};
    const breakdown = selIds.map((id) => counts[id] || 0).join(" · ");
    const activeTotal = state.layout?.active_count ?? 0;
    summary.textContent = activeTotal
      ? `Distributed (${state.distributeStyle}): ${breakdown} across ${activeTotal} labels`
      : `${selCount} artworks selected for even distribution`;
  } else if (selCount >= 2) {
    summary.textContent = `${selCount} artworks checked — click "Distribute Evenly" to spread across sheet`;
  } else {
    summary.textContent = "Check 2+ artworks above (or Cmd+Click) to evenly distribute on one sheet";
  }
}

function renderArtTray() {
  const tray = $("artTray");
  tray.innerHTML = "";
  const counts = state.layout?.artwork_counts || {};

  for (const art of state.artworks) {
    const isSel = state.selectedArtIds.has(art.id);
    const chip = document.createElement("div");
    chip.className =
      "art-chip" +
      (isSel ? " selected" : "") +
      (art.id === state.activeArtId ? " active" : "");
    chip.title = `${art.name} (${art.width}×${art.height}px) — click to focus, checkbox or Cmd+Click to multi-select`;

    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.className = "art-chip-check";
    chk.checked = isSel;
    chk.title = "Include in multi-artwork distribution";
    chk.addEventListener("click", (e) => e.stopPropagation());
    chk.addEventListener("change", () => {
      if (chk.checked) state.selectedArtIds.add(art.id);
      else state.selectedArtIds.delete(art.id);
      const selCount = getOrderedSelectedArtIds().length;
      if (state.distributeEnabled && selCount < 2) {
        state.distributeEnabled = false;
      }
      renderArtTray();
      if (state.distributeEnabled || selCount < 2) {
        state.slotArtMap = {};
        scheduleLayout(false);
      }
    });
    chip.appendChild(chk);

    const img = document.createElement("img");
    img.src = art.url;
    img.alt = art.name;
    chip.appendChild(img);

    const cnt = counts[art.id] || 0;
    if (cnt > 0 && state.artworks.length > 1) {
      const badge = document.createElement("span");
      badge.className = "art-chip-count";
      badge.textContent = `×${cnt}`;
      chip.appendChild(badge);
    }

    const del = document.createElement("button");
    del.type = "button";
    del.className = "art-chip-del";
    del.textContent = "×";
    del.title = "Remove artwork from tray";
    del.addEventListener("click", async (e) => {
      e.stopPropagation();
      const res = await fetch(`/api/artworks/${art.id}`, { method: "DELETE" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(data.detail || "Cannot remove artwork", 4500);
        return;
      }
      state.artworks = state.artworks.filter((a) => a.id !== art.id);
      state.selectedArtIds.delete(art.id);
      for (const [k, v] of Object.entries(state.slotArtMap)) {
        if (v === art.id) delete state.slotArtMap[k];
      }
      if (state.activeArtId === art.id) {
        state.activeArtId = state.artworks[0]?.id || null;
      }
      if (state.distributeEnabled && getOrderedSelectedArtIds().length < 2) {
        state.distributeEnabled = false;
      }
      if (data.kept_for_library) {
        showToast(`Removed "${art.name}" from tray (kept in Library for saved project)`);
      }
      syncArtControls();
      renderArtTray();
      scheduleLayout(false);
    });
    chip.appendChild(del);

    chip.addEventListener("click", (e) => {
      if (e.metaKey || e.ctrlKey) {
        if (state.selectedArtIds.has(art.id)) state.selectedArtIds.delete(art.id);
        else state.selectedArtIds.add(art.id);
        if (state.distributeEnabled && getOrderedSelectedArtIds().length < 2) {
          state.distributeEnabled = false;
        }
        renderArtTray();
        if (state.distributeEnabled) {
          state.slotArtMap = {};
          scheduleLayout(false);
        }
        return;
      }
      state.activeArtId = art.id;
      syncArtControls();
      renderArtTray();
      if (!state.distributeEnabled) {
        scheduleLayout(false);
      }
    });

    tray.appendChild(chip);
  }
  syncArtControls();
  syncDistributeUI();
}

function getArtworkDpi() {
  const sel = $("artworkDpiSelect");
  if (!sel) return 300;
  const raw = sel.value === "custom" ? parseFloat($("artworkDpiCustom").value) : parseFloat(sel.value);
  if (!Number.isFinite(raw) || raw < 36) return 300;
  return Math.min(2400, Math.max(36, Math.round(raw)));
}

function setArtworkDpiUI(dpi) {
  const d = Math.min(2400, Math.max(36, Math.round(Number(dpi) || 300)));
  const sel = $("artworkDpiSelect");
  const customWrap = $("artworkDpiCustomWrap");
  const customInput = $("artworkDpiCustom");
  if (!sel) return;
  const presets = ["150", "200", "300", "360", "600"];
  if (presets.includes(String(d))) {
    sel.value = String(d);
    customWrap.classList.add("hidden");
  } else {
    sel.value = "custom";
    customWrap.classList.remove("hidden");
  }
  customInput.value = String(d);
  updateArtSizeHint();
}

function setShapeUI(shape) {
  state.shape = shape;
  document.querySelectorAll("#shapePresets .pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.shape === shape);
  });
  const isCircle = shape === "circle";
  $("lblWidthLabel").firstChild.textContent = isCircle ? "Diameter (in)" : "Width (in)";
  $("lblHeightWrap").classList.toggle("hidden", isCircle);
  $("lblRadiusWrap").classList.toggle("hidden", shape !== "rounded_rect");
  $("customContourBox")?.classList.toggle("hidden", shape !== "custom");
  syncContourInfo();
}

function syncContourInfo() {
  const info = $("contourInfo");
  if (!info) return;
  const aid = state.activeArtId;
  const meta = aid ? state.artContourMeta[aid] : null;
  const loops = getContoursForArt(aid);
  if (meta && loops.length) {
    const pts = loops.reduce((acc, c) => acc + c.length, 0);
    info.textContent = `Traced (${meta.mode_used}) · ${loops.length} loop${loops.length > 1 ? "s" : ""} · ${pts} pts · offset ${meta.offset_mm ?? 0} mm`;
  } else if (loops.length) {
    const pts = loops.reduce((acc, c) => acc + c.length, 0);
    info.textContent = `Custom contour ready · ${loops.length} loop${loops.length > 1 ? "s" : ""} · ${pts} pts`;
  } else {
    info.textContent = "Click Auto-Trace or upload an SVG / transparent mask to define the cut outline.";
  }
}

let traceDebounceTimer = null;
function scheduleLiveRetrace() {
  if (state.shape !== "custom" || !state.activeArtId) return;
  clearTimeout(traceDebounceTimer);
  traceDebounceTimer = setTimeout(() => traceContourForArtwork(state.activeArtId, { silent: true }), 140);
}

async function traceContourForArtwork(artId, { silent = false } = {}) {
  if (!artId) {
    if (!silent) showToast("Upload an artwork first to trace its contour.");
    return null;
  }
  const p = getPayload();
  const body = {
    art_id: artId,
    mode: $("traceMode").value || "auto",
    threshold: parseInt($("traceThreshold").value, 10) || 120,
    offset_mm: parseFloat($("traceOffsetMm").value) || 0.0,
    smoothing: parseFloat($("traceSmoothing").value) || 1.0,
    label_w_in: p.width,
    label_h_in: p.height,
  };
  try {
    const res = await fetch("/api/contour/trace", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({ detail: "Trace failed" }));
    if (!res.ok) {
      if (!silent) showToast(`Trace failed: ${data.detail || "Error"}`, 5000);
      return null;
    }
    state.artContours[artId] = data.contours;
    state.customContours = data.contours;
    state.artContourMeta[artId] = data;
    // If auto-traced a light_on_dark or dark_on_light card (opaque), default Kiss-Cut Card ON;
    // if transparent PNG alpha, user can toggle Kiss-Cut Card as desired
    if (!silent && data.mode_used === "light_on_dark") {
      $("kissCutCard").checked = true;
      $("cardTrimTicksWrap").classList.remove("hidden");
    }
    syncContourInfo();
    drawSheet();
    if (!silent) {
      showToast(`Traced emblem contour (${data.mode_used}, ${data.point_count} pts)!`, 3600);
    }
    return data;
  } catch (err) {
    if (!silent) showToast(`Trace failed: ${err.message || err}`, 5000);
    return null;
  }
}

async function uploadContourFile(file) {
  if (!file) return;
  const p = getPayload();
  const fd = new FormData();
  fd.append("file", file, file.name);
  fd.append("threshold", String(parseInt($("traceThreshold").value, 10) || 120));
  fd.append("offset_mm", String(parseFloat($("traceOffsetMm").value) || 0.0));
  fd.append("smoothing", String(parseFloat($("traceSmoothing").value) || 1.0));
  fd.append("label_w_in", String(p.width));
  fd.append("label_h_in", String(p.height));
  try {
    const res = await fetch("/api/contour/upload", { method: "POST", body: fd });
    const data = await res.json().catch(() => ({ detail: "Contour upload failed" }));
    if (!res.ok) {
      showToast(`Contour upload failed: ${data.detail || "Error"}`, 6000);
      return;
    }
    state.customContours = data.contours;
    if (state.activeArtId) {
      state.artContours[state.activeArtId] = data.contours;
      state.artContourMeta[state.activeArtId] = data;
    }
    setShapeUI("custom");
    syncContourInfo();
    drawSheet();
    showToast(`Loaded contour from ${file.name} (${data.contour_count} loop, ${data.point_count} pts)!`, 4500);
  } catch (err) {
    showToast(`Contour upload failed: ${err.message || err}`, 6000);
  }
}

function updateArtSizeHint() {
  const hint = $("artSizeHint");
  if (!hint) return;
  const art = state.artworks.find((a) => a.id === state.activeArtId);
  if (!art || !art.width || !art.height) {
    hint.classList.add("hidden");
    return;
  }
  const dpi = getArtworkDpi();
  const wIn = art.width / dpi;
  const hIn = art.height / dpi;
  hint.textContent = `${art.width}×${art.height} px → ${wIn.toFixed(2)}" × ${hIn.toFixed(2)}" @ ${dpi} DPI`;
  hint.classList.remove("hidden");
}

function applyArtworkDpiSize(art, { notify = true, resetSlots = false } = {}) {
  if (!art || !art.width || !art.height) return;
  const dpi = getArtworkDpi();
  const rawW = art.width / dpi;
  const rawH = art.height / dpi;
  const isSquare = Math.abs(art.width - art.height) / Math.max(art.width, art.height, 1) <= 0.02;

  // Pick a compatible shape so non-square artwork isn't squashed into a circle
  if (art.suggested_shape === "circle") {
    setShapeUI("circle");
  } else if (art.suggested_shape === "rounded_rect" && state.shape === "circle") {
    setShapeUI("rounded_rect");
  } else if (!isSquare && state.shape === "circle") {
    setShapeUI("rect");
  }

  // Fit inside current sheet's usable area if the raw DPI dimensions exceed the sheet
  const p = getPayload();
  const bufIn = (p.mark_buffer_mm || 0.5) / 25.4;
  const bleed = p.bleed || 0;
  const usableW = Math.max(0.5, p.sheet_w - p.margin_left - p.margin_right - 2 * bufIn - 2 * bleed);
  const usableH = Math.max(0.5, p.sheet_h - p.top_band - p.margin_bottom - 2 * bufIn - 2 * bleed);

  let targetW = rawW;
  let targetH = rawH;
  let clamped = false;
  const fitsNormal = rawW <= usableW + 1e-4 && rawH <= usableH + 1e-4;
  const fitsRotated = rawH <= usableW + 1e-4 && rawW <= usableH + 1e-4;
  if (!fitsNormal && !fitsRotated) {
    const sNorm = Math.min(usableW / rawW, usableH / rawH);
    const sRot = Math.min(usableW / rawH, usableH / rawW);
    const scale = Math.max(sNorm, sRot) * 0.995;
    targetW = Math.max(0.5, rawW * scale);
    targetH = Math.max(0.5, rawH * scale);
    clamped = true;
  }

  const fmtIn = (v) => String(Number(Math.max(0.25, v).toFixed(3)));
  if (state.shape === "circle") {
    const diam = Math.min(targetW, targetH);
    $("labelW").value = fmtIn(diam);
    $("labelH").value = fmtIn(diam);
  } else {
    $("labelW").value = fmtIn(targetW);
    $("labelH").value = fmtIn(targetH);
  }
  captureLabelBaseSize();

  state.packMode = "auto";
  state.disabledIndices.clear();
  if (resetSlots) {
    state.slotArtMap = {};
  }
  updateArtSizeHint();
  drawCropPreview();
  scheduleLayout(true);

  if (notify) {
    const dimText = state.shape === "circle"
      ? `${Number(Math.min(targetW, targetH).toFixed(2))}" circle`
      : `${Number(targetW.toFixed(2))}" × ${Number(targetH.toFixed(2))}"`;
    const note = clamped
      ? `Sized to ${dimText} (scaled to fit sheet — raw ${rawW.toFixed(1)}"×${rawH.toFixed(1)}" @ ${dpi} DPI)`
      : `Sized to ${dimText} @ ${dpi} DPI · maximized sheet packing`;
    showToast(note, 4200);
  }
}

function syncArtControls() {
  const box = $("artControls");
  updateArtSizeHint();
  if (!state.activeArtId) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  const tr = getArtTransform(state.activeArtId);
  $("artFit").value = tr.fit;
  $("artRotation").value = String(tr.rotation);
  const zPct = Math.round((tr.zoom || 1.0) * 100);
  $("artZoom").value = String(zPct);
  $("artZoomVal").textContent = `${zPct}%`;
  drawCropPreview();
}

async function uploadFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => f && f.size > 0);
  if (!files.length) {
    showToast("No readable file found — try clicking the dropzone to pick the file.", 4500);
    return;
  }
  showToast(
    files.length > 1 ? `Uploading ${files.length} files…` : `Uploading ${files[0].name}…`,
    4000
  );

  let res;
  let data;
  try {
    const fd = new FormData();
    for (const file of files) {
      fd.append("files", file, file.name);
    }
    res = await fetch("/api/artworks/batch", { method: "POST", body: fd });
    data = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
  } catch (err) {
    console.error("Upload error:", err);
    showToast(`Upload failed: ${err?.message || err}`, 7000);
    return;
  }
  if (!res.ok) {
    showToast(`Upload failed: ${data.detail || "Error"}`, 6000);
    return;
  }

  const uploaded = data.uploaded || [];
  if (data.errors?.length) {
    showToast(`${data.errors.length} file(s) skipped: ${data.errors[0].error}`, 5000);
  }
  if (!uploaded.length) return;

  const addedIds = [];
  for (const art of uploaded) {
    const img = new Image();
    img.onload = () => drawSheet();
    img.src = art.url;
    art.img = img;
    state.artworks.push(art);
    state.artTransforms[art.id] = { fit: "cover", zoom: 1.0, rotation: 0, pan_x: 0, pan_y: 0 };
    addedIds.push(art.id);
  }

  const firstNew = uploaded[0];
  const lastNew = uploaded[uploaded.length - 1];
  state.activeArtId = lastNew.id;

  const curName = $("jobName").value.trim();
  if (!curName || curName === "labels" || curName === state.lastAutoJobName) {
    const nextName = uploaded.length > 1 ? `${firstNew.name}_mix_${uploaded.length}` : lastNew.name;
    $("jobName").value = nextName;
    state.lastAutoJobName = nextName;
  }

  if (uploaded.length >= 2) {
    // Bulk upload: select all newly uploaded files & evenly distribute across sheet!
    state.selectedArtIds = new Set(addedIds);
    state.distributeEnabled = true;
    state.distributeStyle = "grouped";
    state.slotArtMap = {};
  } else {
    state.selectedArtIds.add(lastNew.id);
    if (!state.distributeEnabled) {
      state.slotArtMap = {};
    }
  }

  renderArtTray();
  if ($("autoSizeDpi")?.checked) {
    applyArtworkDpiSize(firstNew, { notify: uploaded.length === 1, resetSlots: true });
    if (uploaded.length >= 2) {
      showToast(`Uploaded ${uploaded.length} files · auto-sized @ ${getArtworkDpi()} DPI & evenly distributed!`, 4800);
    }
  } else {
    scheduleLayout(false);
    if (uploaded.length >= 2) {
      showToast(`Uploaded & evenly distributed ${uploaded.length} files!`, 4200);
    }
  }
}

// --- Direct Printer & Romeo Status ---

async function checkPrinterStatus() {
  const dot = $("printerStatusDot");
  const text = $("printerStatusText");
  dot.className = "status-dot";
  const ip = $("printerIp").value.trim();
  const port = $("printerPort").value.trim();
  if (!ip) {
    text.textContent = "Printer: Set IP";
    return;
  }
  text.textContent = "Printer…";
  try {
    const res = await fetch(`/api/printer/status?ip=${encodeURIComponent(ip)}&port=${encodeURIComponent(port)}`);
    const data = await res.json();
    if (data.unconfigured) {
      text.textContent = "Printer: Set IP";
    } else if (data.online) {
      dot.classList.add("online");
      const shortModel = (data.model || "Printer").replace("EPSON ", "").replace(" Series", "");
      text.textContent = `${shortModel} · ${data.state || "Ready"}`;
    } else {
      dot.classList.add("offline");
      text.textContent = `Printer Offline`;
    }
  } catch {
    dot.classList.add("offline");
    text.textContent = "Printer Offline";
  }
}

async function checkRomeoStatus() {
  const dot = $("romeoStatusDot");
  const text = $("romeoStatusText");
  dot.className = "status-dot";
  const ip = $("romeoIp").value.trim();
  const port = $("romeoPort").value.trim();
  const label = state.machineModel === "juliet" ? "Juliet" : "Romeo";
  if (!ip) {
    text.textContent = `${label}: Set IP`;
    return;
  }
  text.textContent = `${label}…`;
  try {
    const res = await fetch(`/api/romeo/status?ip=${encodeURIComponent(ip)}&port=${encodeURIComponent(port)}`);
    const data = await res.json();
    if (data.unconfigured) {
      text.textContent = `${label}: Set IP`;
    } else if (data.online) {
      dot.classList.add("online");
      text.textContent = `${label} · ${data.version}`;
    } else {
      dot.classList.add("offline");
      text.textContent = `${label} Offline`;
    }
  } catch {
    dot.classList.add("offline");
    text.textContent = `${label} Offline`;
  }
}

async function scanLanDevices() {
  const btn = $("btnScanLan");
  const box = $("discoverResults");
  btn.disabled = true;
  btn.textContent = "Scanning LAN…";
  box.classList.remove("hidden");
  box.textContent = "Scanning Wi-Fi for IPP printers and Siser cutters (takes ~3–5s)…";
  try {
    const res = await fetch("/api/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        romeo_ip: $("romeoIp").value.trim(),
        printer_ip: $("printerIp").value.trim(),
      }),
    });
    const data = await res.json();
    box.innerHTML = "";
    const printers = data.printers || [];
    const cutters = data.cutters || [];
    if (!printers.length && !cutters.length) {
      box.textContent = `No devices found on ${(data.subnets_scanned || []).join(", ") || "LAN"}. Enter IPs manually below.`;
      return;
    }
    for (const p of printers) {
      const row = document.createElement("div");
      row.className = "discover-item";
      const lbl = document.createElement("span");
      lbl.textContent = `Printer: ${p.model} (${p.ip}:${p.port})`;
      const useBtn = document.createElement("button");
      useBtn.type = "button";
      useBtn.className = "btn btn-ghost btn-xs";
      useBtn.textContent = "Use";
      useBtn.addEventListener("click", () => {
        $("printerIp").value = p.ip;
        $("printerPort").value = p.port;
        checkPrinterStatus();
        showToast(`Selected printer ${p.model} (${p.ip})`);
      });
      row.append(lbl, useBtn);
      box.appendChild(row);
    }
    for (const c of cutters) {
      const row = document.createElement("div");
      row.className = "discover-item";
      const lbl = document.createElement("span");
      lbl.textContent = `Cutter: ${c.model} ${c.version} (${c.ip}:${c.port})`;
      const useBtn = document.createElement("button");
      useBtn.type = "button";
      useBtn.className = "btn btn-ghost btn-xs";
      useBtn.textContent = "Use";
      useBtn.addEventListener("click", () => {
        $("romeoIp").value = c.ip;
        $("romeoPort").value = c.port;
        checkRomeoStatus();
        showToast(`Selected Siser cutter (${c.ip})`);
      });
      row.append(lbl, useBtn);
      box.appendChild(row);
    }
  } catch (err) {
    box.textContent = `Scan failed: ${err}`;
  } finally {
    btn.disabled = false;
    btn.textContent = "Scan LAN for Printer & Cutter";
  }
}

function openPrintDialog(savedProject = null) {
  state.pendingPrintProject = savedProject;
  const p = getPayload();
  if (savedProject) {
    $("printModalTitle").textContent = `Print "${savedProject.name}"`;
    $("printModalSub").textContent =
      `Direct 1:1 360 DPI PWG Raster to ${p.printer_ip} · ${savedProject.summary}`;
  } else {
    $("printModalTitle").textContent = `Print ${p.sheet_w}" × ${p.sheet_h}" Sheet`;
    $("printModalSub").textContent =
      `Sends an exact 1:1 360 DPI bordered raster (3 mm margins, zero scaling) straight to ${p.printer_ip}:${p.printer_port}.`;
  }
  refreshPrintQueue();
  $("printDialog").showModal();
}

async function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const res = String(reader.result || "");
      resolve(res.includes(",") ? res.split(",")[1] : res);
    };
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}

async function saveBlobFile(blob, filename) {
  if (window.pywebview?.api?.save_file) {
    const b64 = await blobToBase64(blob);
    const out = await window.pywebview.api.save_file(filename, b64);
    if (out?.ok) showToast(`Saved ${out.filename}`);
    else if (!out?.cancelled) showToast(`Save failed: ${out?.error || "Error"}`);
    return;
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  showToast(`Downloaded ${filename}`);
}

async function triggerBrowserPrint(pdfBlob, filename = "PXL_PRINT.pdf") {
  if (window.pywebview?.api?.open_pdf_external) {
    const b64 = await blobToBase64(pdfBlob);
    const out = await window.pywebview.api.open_pdf_external(filename, b64);
    if (out?.ok) showToast("Opened PDF in Preview for system printing");
    else showToast(`Could not open Preview: ${out?.error || "Error"}`);
    return;
  }
  const url = URL.createObjectURL(pdfBlob);
  const frame = $("browserPrintFrame");
  frame.src = url;
  frame.onload = () => {
    try {
      frame.contentWindow.focus();
      frame.contentWindow.print();
    } catch {
      window.open(url, "_blank");
    }
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  };
}

function renderPrintQueue(queueData) {
  const jobs = queueData?.jobs || [];
  const runningCount = queueData?.running_count || 0;
  const queuedCount = queueData?.queued_count || 0;
  const activeCount = queueData?.active_count || 0;
  const finishedCount = jobs.length - activeCount;

  // Update topbar live queue pill
  const pill = $("printQueuePill");
  const pillText = $("printQueuePillText");
  if (pill && pillText) {
    if (activeCount > 0) {
      const activeJob = jobs.find((j) => j.status === "running") || jobs[0];
      const pct = activeJob ? `${Number(activeJob.progress || 0)}%` : "";
      pillText.textContent = queuedCount > 0
        ? `Printing (${pct}) · +${queuedCount} Queued`
        : `Printing (${pct})`;
      pill.classList.remove("hidden");
    } else {
      pill.classList.add("hidden");
    }
  }

  // Update Print button label so user knows they can queue more sheets
  const printBtn = $("btnPrintDirect");
  if (printBtn && !printBtn.disabled) {
    printBtn.textContent = activeCount > 0 ? "Add to Print Queue" : "Print to ET-8550";
  }

  // Render queue list inside Print Dialog
  const sec = $("printQueueSection");
  const list = $("printQueueList");
  const countBadge = $("printQueueCount");
  const clearBtn = $("btnClearPrintQueue");
  if (!sec || !list) return;

  if (!jobs.length) {
    sec.classList.add("hidden");
    return;
  }
  sec.classList.remove("hidden");
  countBadge.textContent = activeCount > 0
    ? `${runningCount} active${queuedCount > 0 ? ` · ${queuedCount} queued` : ""}`
    : `${jobs.length} recent`;
  if (clearBtn) clearBtn.classList.toggle("hidden", finishedCount === 0);

  list.innerHTML = "";
  for (const job of jobs) {
    const item = document.createElement("div");
    item.className = `pq-item ${job.status}`;

    const top = document.createElement("div");
    top.className = "pq-top";

    const title = document.createElement("span");
    title.className = "pq-title";
    title.textContent = job.job_name || "Sheet";
    title.title = `${job.job_name || "Sheet"} — ${job.summary || ""}`;

    const right = document.createElement("div");
    right.className = "btn-row";

    const badge = document.createElement("span");
    badge.className = `pq-badge ${job.status}`;
    if (job.status === "running") badge.textContent = `${Number(job.progress || 0)}%`;
    else if (job.status === "queued") badge.textContent = `#${job.queue_position || "?"} Queued`;
    else if (job.status === "done") badge.textContent = "Done";
    else if (job.status === "cancelled") badge.textContent = "Cancelled";
    else badge.textContent = "Failed";
    right.appendChild(badge);

    const canCancelRunning =
      job.status === "running" &&
      (["preparing", "probing", "rasterizing", "waiting_printer"].includes(job.stage) ||
        Number(job.copies || 1) > 1);
    if (job.status === "queued" || canCancelRunning) {
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn btn-ghost btn-xs";
      cancelBtn.textContent =
        job.status === "running" && Number(job.copies || 1) > 1 && job.stage === "streaming"
          ? "Stop Remaining"
          : "Cancel";
      cancelBtn.addEventListener("click", () => cancelQueuedPrintJob(job.job_token));
      right.appendChild(cancelBtn);
    }

    top.append(title, right);
    item.appendChild(top);

    const meta = document.createElement("div");
    meta.className = "pq-meta";
    const elapsed = Number(job.elapsed_s || 0);
    if (job.status === "running") {
      meta.textContent = elapsed >= 1
        ? `${job.message || "Streaming…"} (${Math.round(elapsed)}s)`
        : (job.message || "Preparing…");
    } else if (job.status === "queued") {
      meta.textContent = `${job.summary || ""} · Waiting for printer`.replace(/^ · /, "");
    } else if (job.status === "done") {
      const r = job.result || {};
      meta.textContent = `${job.summary || ""} · Job #${r.job_id ?? "ok"} (${r.elapsed_s ?? elapsed}s)`.replace(/^ · /, "");
    } else if (job.status === "error") {
      meta.textContent = job.error || job.message || "Printer error";
    } else {
      meta.textContent = job.message || "Cancelled";
    }
    item.appendChild(meta);

    if (job.status === "running") {
      const bar = document.createElement("progress");
      bar.max = 100;
      bar.value = Number(job.progress || 0);
      item.appendChild(bar);
    }

    list.appendChild(item);
  }
}

async function cancelQueuedPrintJob(token) {
  try {
    const res = await fetch(`/api/printer/job/${encodeURIComponent(token)}`, { method: "DELETE" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || "Could not cancel print job", 5000);
    } else {
      showToast(data.message || "Cancelled queued print job", 4500);
    }
  } finally {
    refreshPrintQueue();
  }
}

async function clearCompletedPrintJobs() {
  await fetch("/api/printer/queue/completed", { method: "DELETE" }).catch(() => {});
  refreshPrintQueue();
}

async function refreshPrintQueue() {
  clearTimeout(state.printQueueTimer);
  state.printQueueTimer = null;
  try {
    const res = await fetch("/api/printer/queue");
    if (!res.ok) return;
    const data = await res.json();
    state.printQueue = data.jobs || [];

    // Notify on state transitions (running/queued -> done or error)
    let anyFinishedNow = false;
    for (const j of state.printQueue) {
      const prev = state.seenJobStatus[j.job_token];
      if ((prev === "running" || prev === "queued") && j.status === "done") {
        const r = j.result || {};
        showToast(
          `Finished printing "${j.job_name}" (Job #${r.job_id ?? "ok"}, ${r.elapsed_s ?? j.elapsed_s}s)!`,
          5500
        );
        anyFinishedNow = true;
      } else if ((prev === "running" || prev === "queued") && j.status === "error") {
        showToast(`Print failed for "${j.job_name}": ${j.error || "Printer error"}`, 9000);
        anyFinishedNow = true;
      }
      state.seenJobStatus[j.job_token] = j.status;
    }
    if (anyFinishedNow) checkPrinterStatus();

    renderPrintQueue(data);

    if ((data.active_count || 0) > 0) {
      state.printQueueTimer = setTimeout(refreshPrintQueue, 650);
    }
  } catch {
    // Retry gently if transient network hiccup while modal is open
    if ($("printDialog")?.open) {
      state.printQueueTimer = setTimeout(refreshPrintQueue, 1500);
    }
  }
}

async function executeDirectPrint() {
  const btn = $("btnPrintDirect");
  btn.disabled = true;
  btn.textContent = "Queueing…";

  try {
    const p = getPayload();
    let res;
    if (state.pendingPrintProject) {
      const qs = new URLSearchParams({
        ip: p.printer_ip,
        port: String(p.printer_port),
        media_source: p.printer_media_source,
        media_type: p.printer_media_type,
        quality: String(p.printer_quality),
        copies: String(p.printer_copies),
      });
      res = await fetch(`/api/projects/${state.pendingPrintProject.id}/print?${qs.toString()}`, {
        method: "POST",
      });
    } else {
      res = await fetch("/api/printer/print", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(p),
      });
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(`Print failed: ${data.detail || "Printer error"}`, 7000);
      return;
    }
    if (data.job_token) {
      state.seenJobStatus[data.job_token] = data.queued ? "queued" : "running";
      const label = state.pendingPrintProject ? state.pendingPrintProject.name : p.job_name;
      if (data.recall_display_code) {
        state.activeRecallCode = data.recall_display_code;
        if ($("recallCodeInput")) $("recallCodeInput").value = data.recall_display_code;
        updateMeta();
        drawSheet();
      }
      const codeTag = data.recall_display_code ? ` · CUT: ${data.recall_display_code}` : "";
      if (data.queued) {
        showToast(`Added "${label}" to Print Queue (#${data.queue_position})${codeTag}`, 5000);
      } else {
        showToast(`Started printing "${label}" to ET-8550${codeTag}`, 5000);
      }
      await refreshPrintQueue();
      return;
    }
    $("printDialog").close();
    showToast(
      `Sent to ET-8550 (Job #${data.job_id ?? "ok"}, ${data.raster_px}, ${data.elapsed_s}s)!`,
      5000
    );
    checkPrinterStatus();
  } catch (err) {
    showToast(`Print failed: ${err.message || err}`, 7000);
  } finally {
    btn.disabled = false;
    const hasActive = state.printQueue.some((j) => j.status === "running" || j.status === "queued");
    btn.textContent = hasActive ? "Add to Print Queue" : "Print to ET-8550";
  }
}

// --- Project Library ---

async function refreshLibraryData() {
  const params = new URLSearchParams();
  if (state.libFolder && state.libFolder !== "__all__") params.set("folder", state.libFolder);
  if (state.libTag) params.set("tag", state.libTag);
  if (state.libSearch.trim()) params.set("q", state.libSearch.trim());

  const res = await fetch(`/api/projects?${params.toString()}`);
  if (!res.ok) return;
  const data = await res.json();
  $("libCount").textContent = String(data.total);
  state.libFoldersList = data.folders.map((f) => f.name);

  const dl = $("folderDatalist");
  dl.innerHTML = "";
  for (const f of data.folders) {
    const opt = document.createElement("option");
    opt.value = f.name;
    dl.appendChild(opt);
  }

  const fWrap = $("libFolders");
  fWrap.innerHTML = "";
  const allBtn = document.createElement("button");
  allBtn.type = "button";
  allBtn.className = "pill" + (state.libFolder === "__all__" ? " active" : "");
  allBtn.textContent = `All (${data.total})`;
  allBtn.addEventListener("click", () => {
    state.libFolder = "__all__";
    refreshLibraryData();
  });
  fWrap.appendChild(allBtn);

  for (const f of data.folders) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pill" + (state.libFolder === f.name ? " active" : "");
    btn.textContent = `${f.name} (${f.count})`;
    btn.addEventListener("click", () => {
      state.libFolder = f.name;
      refreshLibraryData();
    });
    fWrap.appendChild(btn);
  }

  const tWrap = $("libTags");
  tWrap.innerHTML = "";
  for (const t of data.tags) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "tag-chip" + (state.libTag === t.name ? " active" : "");
    chip.textContent = `#${t.name} (${t.count})`;
    chip.addEventListener("click", () => {
      state.libTag = state.libTag === t.name ? null : t.name;
      refreshLibraryData();
    });
    tWrap.appendChild(chip);
  }

  const list = $("libList");
  list.innerHTML = "";
  if (!data.projects.length) {
    const empty = document.createElement("div");
    empty.className = "lib-empty";
    empty.textContent = data.total === 0
      ? 'No saved projects yet. Set up a sheet and click "Save" to build your library.'
      : "No projects match the current folder/tag/search filter.";
    list.appendChild(empty);
    return;
  }

  for (const proj of data.projects) {
    const card = document.createElement("div");
    card.className = "lib-card";

    const thumb = document.createElement("div");
    thumb.className = "lib-thumb";
    if (proj.thumb_url) {
      const img = document.createElement("img");
      img.src = proj.thumb_url;
      img.alt = proj.name;
      thumb.appendChild(img);
    } else {
      thumb.textContent = "NO ART";
    }
    card.appendChild(thumb);

    const info = document.createElement("div");
    info.className = "lib-info";

    const titleRow = document.createElement("div");
    titleRow.className = "lib-title-row";
    const title = document.createElement("span");
    title.className = "lib-title";
    title.textContent = proj.name;
    const folder = document.createElement("span");
    folder.className = "lib-folder";
    folder.textContent = proj.folder;
    titleRow.append(title, folder);
    info.appendChild(titleRow);

    const sum = document.createElement("div");
    sum.className = "lib-summary";
    const dateStr = (proj.updated_at || "").slice(0, 10);
    sum.textContent = `${proj.summary}${proj.notes ? ` · ${proj.notes}` : ""} · ${dateStr}`;
    info.appendChild(sum);

    if (proj.tags.length) {
      const tagsRow = document.createElement("div");
      tagsRow.className = "lib-tags";
      for (const tg of proj.tags) {
        const pill = document.createElement("span");
        pill.className = "lib-tag-pill";
        pill.textContent = `#${tg}`;
        tagsRow.appendChild(pill);
      }
      info.appendChild(tagsRow);
    }
    card.appendChild(info);

    const actions = document.createElement("div");
    actions.className = "lib-actions";

    const btnLoad = document.createElement("button");
    btnLoad.type = "button";
    btnLoad.className = "btn btn-secondary btn-sm";
    btnLoad.textContent = "Load";
    btnLoad.addEventListener("click", () => {
      applyProjectToEditor(proj);
      $("libraryDialog").close();
      showToast(`Loaded "${proj.name}"`);
    });

    const btnPrint = document.createElement("button");
    btnPrint.type = "button";
    btnPrint.className = "btn btn-print btn-sm";
    btnPrint.textContent = "Print";
    btnPrint.addEventListener("click", () => openPrintDialog(proj));

    const btnCut = document.createElement("button");
    btnCut.type = "button";
    btnCut.className = "btn btn-primary btn-sm";
    btnCut.textContent = "Cut";
    btnCut.addEventListener("click", () => {
      const ip = $("romeoIp").value.trim();
      const port = $("romeoPort").value.trim();
      openCutConfirm(
        `Cut "${proj.name}" on Siser Romeo?`,
        `Target: ${ip}:${port} · ${proj.summary}`,
        async () => {
          showToast(`Sending "${proj.name}" to Siser Romeo…`);
          const res = await fetch(
            `/api/projects/${proj.id}/cut?ip=${encodeURIComponent(ip)}&port=${encodeURIComponent(port)}`,
            { method: "POST" }
          );
          const out = await res.json().catch(() => ({}));
          if (!res.ok) showToast(`Cut failed: ${out.detail || "Error"}`, 5000);
          else showToast(`Sent "${proj.name}" (${out.bytes_sent} bytes) — scanning marks!`, 5000);
        }
      );
    });

    const btnDel = document.createElement("button");
    btnDel.type = "button";
    btnDel.className = "btn btn-danger btn-sm";
    btnDel.textContent = "Delete";
    btnDel.addEventListener("click", async () => {
      if (!confirm(`Delete saved project "${proj.name}"?`)) return;
      await fetch(`/api/projects/${proj.id}`, { method: "DELETE" });
      if (state.currentProject?.id === proj.id) state.currentProject = null;
      refreshLibraryData();
      showToast(`Deleted "${proj.name}"`);
    });

    actions.append(btnLoad, btnPrint, btnCut, btnDel);
    card.appendChild(actions);
    list.appendChild(card);
  }
}

async function applyProjectToEditor(proj) {
  const c = proj.config;
  state.currentProject = {
    id: proj.id,
    name: proj.name,
    folder: proj.folder,
    tags: proj.tags,
    notes: proj.notes,
  };

  // Ensure any artworks referenced by this saved project (even if previously removed from tray) are loaded
  const neededIds = new Set();
  if (c.default_art_id) neededIds.add(c.default_art_id);
  for (const aid of Object.values(c.slot_art_map || {})) if (aid) neededIds.add(aid);
  for (const aid of (c.distribute_art_ids || [])) if (aid) neededIds.add(aid);
  const missing = [...neededIds].filter((id) => !state.artworks.some((a) => a.id === id));
  if (missing.length) {
    try {
      const res = await fetch("/api/artworks?include_hidden=true");
      if (res.ok) {
        const allArts = await res.json();
        for (const a of allArts) {
          if (neededIds.has(a.id) && !state.artworks.some((x) => x.id === a.id)) {
            const img = new Image();
            img.onload = () => drawSheet();
            img.src = a.url;
            state.artworks.push({ ...a, img });
          }
        }
      }
    } catch {}
  }

  $("jobName").value = c.job_name || proj.name;
  $("sheetW").value = c.sheet_w ?? 13;
  $("sheetH").value = c.sheet_h ?? 19;
  document.querySelectorAll("#paperPresets .pill").forEach((b) => {
    const match = parseFloat(b.dataset.w) === Number(c.sheet_w) && parseFloat(b.dataset.h) === Number(c.sheet_h);
    b.classList.toggle("active", match);
  });

  const tb = c.top_band ?? 0.85;
  $("topBand").value = tb;
  $("topBandRange").value = Math.min(4, tb);
  $("topBandVal").textContent = `${Number(tb).toFixed(2)}"`;
  $("marginLeft").value = c.margin_left ?? 0.15;
  $("marginRight").value = c.margin_right ?? 0.15;
  $("marginBottom").value = c.margin_bottom ?? 0.15;
  $("markLengthMm").value = c.mark_length_mm ?? 7;
  $("markStrokeMm").value = c.mark_stroke_mm ?? 1;
  $("markBufferMm").value = c.mark_buffer_mm ?? 0.5;

  state.splitMode = c.split_mode || "none";
  $("splitRows").value = c.split_rows ?? 2;
  $("splitCols").value = c.split_cols ?? 1;
  $("gutterIn").value = c.gutter_in ?? 0.25;
  $("gutterInBox").value = c.gutter_in ?? 0.25;
  $("boxW").value = c.box_w ?? 14;
  $("boxH").value = c.box_h ?? 10;
  $("boxClearance").value = c.box_clearance ?? 0.25;
  $("trimTicks").checked = c.trim_ticks ?? true;
  syncSplitUI();

  state.shape = c.shape || "circle";
  setShapeUI(state.shape);
  state.customContours = c.custom_contours || [];
  state.artContours = { ...(c.art_contours || {}) };
  if ($("kissCutCard")) $("kissCutCard").checked = Boolean(c.kiss_cut_card);
  if ($("cardTrimTicks")) $("cardTrimTicks").checked = c.card_trim_ticks !== false;
  if ($("cutOuterCard")) $("cutOuterCard").checked = Boolean(c.cut_outer_card);
  if ($("outerCardRadius")) $("outerCardRadius").value = c.outer_card_radius ?? 0;
  if ($("outerCardInsetMm")) $("outerCardInsetMm").value = c.outer_card_inset_mm ?? 0.2;
  $("cardTrimTicksWrap")?.classList.toggle("hidden", !Boolean(c.kiss_cut_card));
  $("cutOuterCardWrap")?.classList.toggle("hidden", !Boolean(c.kiss_cut_card));
  $("outerCardOpts")?.classList.toggle("hidden", !(Boolean(c.kiss_cut_card) && Boolean(c.cut_outer_card)));
  $("labelW").value = c.width ?? 3.1;
  $("labelH").value = c.height ?? 3.1;
  $("cornerRadius").value = c.corner_radius ?? 0.25;
  captureLabelBaseSize();
  $("bleed").value = c.bleed ?? 0;
  $("gap").value = c.gap ?? 0.06;
  state.packMode = c.pack_mode || "auto";
  $("showCutLinesPdf").checked = Boolean(c.show_cut_lines);
  if ($("printRecallCode")) $("printRecallCode").checked = c.print_recall_code !== false;

  $("scaleX").value = ((c.scale_x ?? 1.0) * 100).toFixed(1);
  $("scaleY").value = ((c.scale_y ?? 1.0) * 100).toFixed(1);
  $("offsetXMm").value = c.offset_x_mm ?? 0;
  $("offsetYMm").value = c.offset_y_mm ?? 0;
  $("overcutMm").value = c.overcut_mm ?? 0.5;

  state.disabledIndices = new Set(c.disabled_indices || []);
  state.slotArtMap = { ...(c.slot_art_map || {}) };
  state.artTransforms = { ...(c.art_transforms || {}) };
  const distIds = (c.distribute_art_ids || []).filter((id) => state.artworks.some((a) => a.id === id));
  if (distIds.length >= 2) {
    state.selectedArtIds = new Set(distIds);
    state.distributeEnabled = true;
    state.distributeStyle = c.distribute_style === "alternating" ? "alternating" : "grouped";
  } else {
    state.distributeEnabled = false;
  }
  if (c.default_art_id && state.artworks.some((a) => a.id === c.default_art_id)) {
    state.activeArtId = c.default_art_id;
  }
  renderArtTray();
  fetchLayout();
}

function openSaveProjectDialog() {
  const cur = state.currentProject;
  $("saveModalTitle").textContent = cur ? `Save Project ("${cur.name}")` : "Save Project to Library";
  $("projName").value = cur ? cur.name : ($("jobName").value.trim() || "Untitled Labels");
  $("projFolder").value = cur ? cur.folder : "General";
  $("projTags").value = cur ? cur.tags.join(", ") : "";
  $("projNotes").value = cur ? cur.notes : "";
  $("btnSaveAsNew").classList.toggle("hidden", !cur);
  $("btnSubmitSave").textContent = cur ? "Update Project" : "Save Project";
  $("saveProjectDialog").showModal();
}

async function submitSaveProject(saveAsNew = false) {
  const name = $("projName").value.trim() || "Untitled Labels";
  const folder = $("projFolder").value.trim() || "General";
  const tags = $("projTags").value
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean);
  const notes = $("projNotes").value.trim();

  const body = {
    id: !saveAsNew && state.currentProject ? state.currentProject.id : null,
    name,
    folder,
    tags,
    notes,
    config: getPayload(),
  };

  const res = await fetch("/api/projects", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    showToast("Failed to save project");
    return;
  }
  const saved = await res.json();
  state.currentProject = {
    id: saved.id,
    name: saved.name,
    folder: saved.folder,
    tags: saved.tags,
    notes: saved.notes,
  };
  $("jobName").value = saved.name;
  $("saveProjectDialog").close();
  await refreshLibraryData();
  updateMeta();
  showToast(`Saved "${saved.name}" to ${saved.folder}`);
}

// --- Auto-Update Checker & Installer ---

async function checkForAppUpdate(silent = true) {
  try {
    const res = await fetch("/api/update/check");
    if (!res.ok) return null;
    const info = await res.json();
    state.updateInfo = info;
    if (info.current_version) {
      $("aboutVersionText").textContent = `PXL Print & Cut v${info.current_version}`;
    }
    const pill = $("btnUpdatePill");
    if (info.ok && info.update_available) {
      pill.textContent = `Update v${info.latest_version}`;
      pill.classList.remove("hidden");
    } else {
      pill.classList.add("hidden");
      if (!silent) {
        if (info.ok) showToast(`You're up to date (v${info.current_version})`);
        else showToast(`Update check failed: ${info.error || "Offline"}`);
      }
    }
    return info;
  } catch (err) {
    if (!silent) showToast("Could not reach GitHub to check for updates");
    return null;
  }
}

function openUpdateDialog(info) {
  if (!info) return;
  $("updateModalTitle").textContent = info.update_available
    ? `Update Available: v${info.latest_version}`
    : `PXL Print & Cut v${info.current_version}`;
  $("updateModalSub").textContent = info.update_available
    ? `Installed: v${info.current_version} → Latest: v${info.latest_version}`
    : "You are running the latest release.";

  const notes = $("updateNotes");
  if (info.release_notes) {
    notes.textContent = info.release_notes;
    notes.classList.remove("hidden");
  } else {
    notes.classList.add("hidden");
  }

  $("updateDockerHint").classList.toggle("hidden", !(info.update_available && info.mode === "docker"));
  $("updateProgressBox").classList.add("hidden");

  const installBtn = $("btnUpdateInstall");
  if (info.update_available && info.can_auto_install) {
    installBtn.classList.remove("hidden");
    installBtn.disabled = false;
    installBtn.textContent = "Download & Install Update";
  } else {
    installBtn.classList.add("hidden");
  }

  $("updateDialog").showModal();
}

async function startAutoUpdateInstall() {
  const btn = $("btnUpdateInstall");
  btn.disabled = true;
  btn.textContent = "Updating…";
  $("updateProgressBox").classList.remove("hidden");
  $("updateProgressBar").value = 2;
  $("updateProgressPct").textContent = "2%";
  $("updateProgressMsg").textContent = "Starting download…";

  try {
    const res = await fetch("/api/update/install", { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(`Update failed: ${data.detail || "Error"}`, 5000);
      btn.disabled = false;
      btn.textContent = "Download & Install Update";
      return;
    }
    clearInterval(state.updatePollTimer);
    state.updatePollTimer = setInterval(async () => {
      try {
        const pr = await fetch("/api/update/progress");
        if (!pr.ok) return;
        const st = await pr.json();
        $("updateProgressBar").value = st.progress || 0;
        $("updateProgressPct").textContent = `${st.progress || 0}%`;
        $("updateProgressMsg").textContent = st.message || st.status;
        if (st.status === "error") {
          clearInterval(state.updatePollTimer);
          showToast(`Update error: ${st.error || "Unknown error"}`, 6000);
          btn.disabled = false;
          btn.textContent = "Retry Update";
        } else if (st.status === "restarting") {
          clearInterval(state.updatePollTimer);
          btn.textContent = "Restarting…";
        }
      } catch {
        clearInterval(state.updatePollTimer);
      }
    }, 350);
  } catch (err) {
    showToast(`Update error: ${err}`, 5000);
    btn.disabled = false;
    btn.textContent = "Download & Install Update";
  }
}

async function loadInitialState() {
  syncThemePickerUI();
  try {
    const [settingsRes, artRes] = await Promise.all([
      fetch("/api/settings"),
      fetch("/api/artworks"),
    ]);
    if (settingsRes.ok) {
      const s = await settingsRes.json();
      state.machineModel = s.machine_model === "juliet" ? "juliet" : "romeo";
      document.querySelectorAll("#machinePresets .pill").forEach((b) => {
        b.classList.toggle("active", b.dataset.machine === state.machineModel);
      });
      $("romeoIp").value = s.romeo_ip ?? "";
      $("romeoPort").value = s.romeo_port ?? 8080;
      $("printerIp").value = s.printer_ip ?? "";
      $("printerPort").value = s.printer_port ?? 631;
      $("printMediaSource").value = s.printer_media_source ?? "rear";
      $("printMediaType").value = s.printer_media_type ?? "photographic-glossy";
      $("printQuality").value = String(s.printer_quality ?? 4);
      setArtworkDpiUI(s.artwork_dpi ?? 300);
      $("autoSizeDpi").checked = s.auto_size_dpi !== false;
      $("topBand").value = s.top_band ?? 0.85;
      $("topBandRange").value = s.top_band ?? 0.85;
      $("topBandVal").textContent = `${Number(s.top_band ?? 0.85).toFixed(2)}"`;
      $("marginLeft").value = s.margin_left ?? 0.15;
      $("marginRight").value = s.margin_right ?? 0.15;
      $("marginBottom").value = s.margin_bottom ?? 0.15;
      $("markBufferMm").value = s.mark_buffer_mm ?? 0.5;
      $("markLengthMm").value = s.mark_length_mm ?? 7.0;
      $("markStrokeMm").value = s.mark_stroke_mm ?? 1.0;
      $("scaleX").value = ((s.scale_x ?? 1.0) * 100).toFixed(1);
      $("scaleY").value = ((s.scale_y ?? 1.0) * 100).toFixed(1);
      $("offsetXMm").value = s.offset_x_mm ?? 0.0;
      $("offsetYMm").value = s.offset_y_mm ?? 0.0;
      $("overcutMm").value = s.overcut_mm ?? 0.5;
    }
    if (artRes.ok) {
      const list = await artRes.json();
      state.artworks = list.map((a) => {
        const img = new Image();
        img.onload = () => drawSheet();
        img.src = a.url;
        return { ...a, img };
      });
      if (state.artworks.length > 0) {
        state.activeArtId = state.artworks[state.artworks.length - 1].id;
      }
      renderArtTray();
    }
  } catch (err) {
    console.error("Init error:", err);
  }
  syncSplitUI();
  captureLabelBaseSize();
  await Promise.all([fetchLayout(), refreshLibraryData()]);
  checkPrinterStatus();
  checkRomeoStatus();
  refreshPrintQueue();
  // Quiet background check for newer GitHub releases
  setTimeout(() => checkForAppUpdate(true), 2000);
}

async function downloadFromEndpoint(url, payload, fallbackFilename) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Export failed" }));
    showToast(`Error: ${err.detail}`);
    return;
  }
  const blob = await res.blob();
  const cd = res.headers.get("Content-Disposition") || "";
  const match = cd.match(/filename="([^"]+)"/);
  const filename = match ? match[1] : fallbackFilename;
  const recallCode = res.headers.get("X-PXL-Recall-Code");
  if (recallCode) {
    state.activeRecallCode = recallCode;
    if ($("recallCodeInput")) $("recallCodeInput").value = recallCode;
    updateMeta();
    drawSheet();
    showToast(`Exported ${filename} · CUT Recall Code: ${recallCode}`, 5500);
  }
  await saveBlobFile(blob, filename);
}

// --- Printed Sheet Recall Codes & History ---

async function recallPrintCode(rawCode) {
  const cleaned = String(rawCode || "").trim();
  if (!cleaned) {
    showToast("Enter the 6-char CUT code printed on your sheet (e.g. K7M-4Q2).", 4000);
    return false;
  }
  try {
    const res = await fetch(`/api/print-records/${encodeURIComponent(cleaned)}`);
    const rec = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(rec.detail || `No printed setup found for "${cleaned}".`, 5500);
      return false;
    }

    // Load any artworks referenced by this printed setup into memory so canvas preview matches the paper
    for (const a of (rec.artworks || [])) {
      if (!state.artworks.some((x) => x.id === a.id)) {
        const img = new Image();
        img.onload = () => drawSheet();
        img.src = a.url;
        state.artworks.push({ ...a, img });
      }
    }

    // Reuse applyProjectToEditor's exact config restoration pipeline
    await applyProjectToEditor({
      id: null,
      name: rec.job_name,
      config: rec.config,
    });
    state.currentProject = null;
    state.activeRecallCode = rec.display_code;
    if ($("recallCodeInput")) $("recallCodeInput").value = rec.display_code;
    updateMeta();
    drawSheet();
    showToast(
      `Recalled ${rec.display_code} ("${rec.job_name}" · ${rec.summary}) — ready to Cut on Romeo!`,
      5500
    );
    return true;
  } catch (err) {
    showToast(`Recall failed: ${err?.message || err}`, 5000);
    return false;
  }
}

async function refreshPrintHistory() {
  const list = $("historyList");
  if (!list) return;
  const q = ($("historySearch")?.value || "").trim();
  const qs = q ? `?q=${encodeURIComponent(q)}` : "";
  try {
    const res = await fetch(`/api/print-records${qs}`);
    if (!res.ok) return;
    const data = await res.json();
    const records = data.records || [];
    list.innerHTML = "";

    if (!records.length) {
      const empty = document.createElement("div");
      empty.className = "lib-empty";
      empty.textContent = q
        ? `No printed sheets matching "${q}".`
        : "No printed sheets recorded yet — every sheet you Print or Export to PDF automatically gets a 6-char recall code.";
      list.appendChild(empty);
      return;
    }

    for (const rec of records) {
      const card = document.createElement("div");
      card.className = "lib-card";

      const left = document.createElement("div");
      left.className = "lib-card-main";

      if (rec.thumb_url) {
        const img = document.createElement("img");
        img.className = "lib-thumb";
        img.src = rec.thumb_url;
        img.alt = rec.job_name;
        left.appendChild(img);
      } else {
        const ph = document.createElement("div");
        ph.className = "lib-thumb placeholder";
        ph.textContent = rec.display_code;
        left.appendChild(ph);
      }

      const info = document.createElement("div");
      info.className = "lib-info";

      const head = document.createElement("div");
      head.className = "lib-card-head";
      const codePill = document.createElement("span");
      codePill.className = "recall-code-pill";
      codePill.textContent = rec.display_code;
      const nameEl = document.createElement("strong");
      nameEl.textContent = rec.job_name;
      head.append(codePill, nameEl);
      info.appendChild(head);

      const when = rec.last_printed_at
        ? new Date(rec.last_printed_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
        : "";
      const times = rec.print_count > 1 ? ` · printed ${rec.print_count}×` : "";
      const metaEl = document.createElement("div");
      metaEl.className = "lib-summary";
      metaEl.textContent = `${rec.summary}${when ? ` · ${when}` : ""}${times}`;
      info.appendChild(metaEl);

      left.appendChild(info);
      card.appendChild(left);

      const actions = document.createElement("div");
      actions.className = "lib-card-actions";

      const btnLoad = document.createElement("button");
      btnLoad.type = "button";
      btnLoad.className = "btn btn-secondary btn-xs";
      btnLoad.textContent = "Load";
      btnLoad.addEventListener("click", async () => {
        const ok = await recallPrintCode(rec.code);
        if (ok) $("historyDialog").close();
      });

      const btnCut = document.createElement("button");
      btnCut.type = "button";
      btnCut.className = "btn btn-primary btn-xs";
      btnCut.textContent = "Cut Now";
      btnCut.addEventListener("click", () => {
        const ip = $("romeoIp").value.trim();
        const port = $("romeoPort").value.trim() || "8080";
        openCutConfirm(
          `Cut Recalled Sheet ${rec.display_code}?`,
          `Code: ${rec.display_code} · "${rec.job_name}" (${rec.summary}) · Target: ${ip}:${port}`,
          async () => {
            showToast(`Sending ${rec.display_code} cut job to Romeo…`);
            const qsCut = new URLSearchParams({ ip, port });
            const r = await fetch(`/api/print-records/${encodeURIComponent(rec.code)}/cut?${qsCut.toString()}`, {
              method: "POST",
            });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) showToast(`Cut failed: ${d.detail || "Error"}`, 6000);
            else showToast(`Sent ${rec.display_code} to Romeo (${d.bytes_sent} bytes) — scanning marks!`, 5500);
          }
        );
      });

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-ghost btn-xs";
      btnDel.textContent = "×";
      btnDel.title = "Remove print record from history";
      btnDel.addEventListener("click", async () => {
        await fetch(`/api/print-records/${encodeURIComponent(rec.code)}`, { method: "DELETE" });
        refreshPrintHistory();
      });

      actions.append(btnLoad, btnCut, btnDel);
      card.appendChild(actions);
      list.appendChild(card);
    }
  } catch (err) {
    console.error("Print history error:", err);
  }
}

function openCutConfirm(title, details, onConfirm) {
  $("confirmCutTitle").textContent = title;
  $("confirmCutDetails").textContent = details;
  state.pendingCutAction = onConfirm;
  $("confirmCutDialog").showModal();
}

function bindEvents() {
  // Theme picker & updates
  $("btnTheme").addEventListener("click", () => {
    syncThemePickerUI();
    $("themeDialog").showModal();
  });
  $("btnCloseTheme").addEventListener("click", () => $("themeDialog").close());

  // Printed Sheet Recall Code form & History modal
  $("recallForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = $("recallCodeInput")?.value || "";
    await recallPrintCode(val);
  });
  $("btnOpenHistory")?.addEventListener("click", () => {
    $("historyDialog").showModal();
    refreshPrintHistory();
  });
  $("btnCloseHistory")?.addEventListener("click", () => $("historyDialog").close());
  $("historySearch")?.addEventListener("input", () => refreshPrintHistory());
  $("printRecallCode")?.addEventListener("change", () => drawSheet());
  $("btnCheckUpdateManual").addEventListener("click", async () => {
    const btn = $("btnCheckUpdateManual");
    btn.disabled = true;
    btn.textContent = "Checking…";
    const info = await checkForAppUpdate(false);
    btn.disabled = false;
    btn.textContent = "Check for Updates";
    if (info && info.update_available) {
      $("themeDialog").close();
      openUpdateDialog(info);
    }
  });
  $("btnUpdatePill").addEventListener("click", () => openUpdateDialog(state.updateInfo));
  $("btnCloseUpdate").addEventListener("click", () => $("updateDialog").close());
  $("btnUpdateCancel").addEventListener("click", () => $("updateDialog").close());
  $("btnUpdateInstall").addEventListener("click", startAutoUpdateInstall);
  $("btnUpdateGithub").addEventListener("click", () => {
    const url = state.updateInfo?.release_url || "https://github.com/gbecker89/pxl-print-cut/releases";
    if (window.pywebview?.api?.open_url) window.pywebview.api.open_url(url);
    else window.open(url, "_blank");
  });
  document.querySelectorAll("#schemePicker .pill").forEach((btn) => {
    btn.addEventListener("click", () => applyTheme(btn.dataset.scheme, getStoredPalette()));
  });
  document.querySelectorAll("#palettePicker .palette-card").forEach((btn) => {
    btn.addEventListener("click", () => applyTheme(getStoredScheme(), btn.dataset.palette));
  });

  // Dropzone & full-window file drop (reset fi.value ONLY in finally AFTER upload completes!)
  const dz = $("dropzone");
  const fi = $("fileInput");
  const extractDroppedFiles = (dt) => {
    if (!dt) return [];
    if (dt.files && dt.files.length) return Array.from(dt.files);
    if (dt.items && dt.items.length) {
      return Array.from(dt.items)
        .filter((it) => it.kind === "file")
        .map((it) => it.getAsFile())
        .filter(Boolean);
    }
    return [];
  };
  fi.addEventListener("change", async (e) => {
    const picked = Array.from(e.target.files || []);
    if (!picked.length) return;
    try {
      await uploadFiles(picked);
    } finally {
      fi.value = "";
    }
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    e.stopPropagation();
    dz.classList.remove("dragover");
    const dropped = extractDroppedFiles(e.dataTransfer);
    if (dropped.length) {
      uploadFiles(dropped);
    } else {
      showToast("Couldn't read a file from that drop — click the upload box to pick the PNG from Finder.", 6000);
    }
  });
  // Allow dropping artwork files anywhere on the window (not just inside the small box)
  window.addEventListener("dragover", (e) => {
    const types = e.dataTransfer?.types ? Array.from(e.dataTransfer.types) : [];
    if (types.includes("Files") || types.includes("public.file-url")) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      dz.classList.add("dragover");
    }
  });
  window.addEventListener("dragleave", (e) => {
    if (!e.relatedTarget) dz.classList.remove("dragover");
  });
  window.addEventListener("drop", (e) => {
    if (e.target && e.target.id === "rawPltFile") return;
    const dropped = extractDroppedFiles(e.dataTransfer);
    const types = e.dataTransfer?.types ? Array.from(e.dataTransfer.types) : [];
    if (!dropped.length) {
      if (types.includes("Files") || types.includes("public.file-url") || types.includes("text/uri-list")) {
        e.preventDefault();
        dz.classList.remove("dragover");
        showToast("Couldn't read a file from that drop — click the upload box to pick the PNG from Finder.", 6000);
      }
      return;
    }
    e.preventDefault();
    dz.classList.remove("dragover");
    uploadFiles(dropped);
  });
  // Support pasting copied PNG/images directly with Cmd+V / Ctrl+V
  window.addEventListener("paste", (e) => {
    const tag = (e.target?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || e.target?.isContentEditable) return;
    const pasted = extractDroppedFiles(e.clipboardData);
    if (pasted.length) {
      e.preventDefault();
      uploadFiles(pasted);
    }
  });

  // Artwork tray selection, clear tray, and even multi-artwork distribution
  $("btnSelectAllArts").addEventListener("click", () => {
    state.selectedArtIds = new Set(state.artworks.map((a) => a.id));
    renderArtTray();
    if (state.distributeEnabled && getOrderedSelectedArtIds().length >= 2) {
      state.slotArtMap = {};
      scheduleLayout(false);
    }
  });
  $("btnClearArtSel").addEventListener("click", () => {
    state.selectedArtIds.clear();
    state.distributeEnabled = false;
    renderArtTray();
    scheduleLayout(false);
  });
  $("btnClearTray").addEventListener("click", async () => {
    if (!state.artworks.length) return;
    const res = await fetch("/api/artworks/clear-tray", { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast("Could not clear tray");
      return;
    }
    state.artworks = [];
    state.activeArtId = null;
    state.selectedArtIds.clear();
    state.distributeEnabled = false;
    state.slotArtMap = {};
    renderArtTray();
    scheduleLayout(false);
    const note = data.kept_for_library
      ? `Cleared tray (${data.deleted} deleted, ${data.kept_for_library} kept in Library)`
      : `Cleared tray (${data.deleted} removed)`;
    showToast(note);
  });

  const applyDistribute = (style) => {
    let selIds = getOrderedSelectedArtIds();
    if (selIds.length < 2) {
      // Helpful default: if user clicked Distribute without checking boxes yet, select all tray artworks!
      if (state.artworks.length >= 2) {
        state.selectedArtIds = new Set(state.artworks.map((a) => a.id));
        selIds = getOrderedSelectedArtIds();
      } else {
        showToast("Upload at least 2 artworks to evenly distribute on a sheet.");
        return;
      }
    }
    state.distributeEnabled = true;
    state.distributeStyle = style;
    state.slotArtMap = {};
    renderArtTray();
    scheduleLayout(false);
    showToast(`Evenly distributed ${selIds.length} artworks (${style}) across sheet!`);
  };
  $("btnDistributeGrouped").addEventListener("click", () => applyDistribute("grouped"));
  $("btnDistributeAlt").addEventListener("click", () => applyDistribute("alternating"));

  // Artwork DPI selector & Size & Max button
  $("artworkDpiSelect").addEventListener("change", () => {
    const isCustom = $("artworkDpiSelect").value === "custom";
    $("artworkDpiCustomWrap").classList.toggle("hidden", !isCustom);
    if (!isCustom) {
      $("artworkDpiCustom").value = $("artworkDpiSelect").value;
    }
    updateArtSizeHint();
    const art = state.artworks.find((a) => a.id === state.activeArtId);
    if (art && $("autoSizeDpi").checked) {
      applyArtworkDpiSize(art, { notify: true, resetSlots: false });
    }
  });
  $("artworkDpiCustom").addEventListener("change", () => {
    updateArtSizeHint();
    const art = state.artworks.find((a) => a.id === state.activeArtId);
    if (art && $("autoSizeDpi").checked) {
      applyArtworkDpiSize(art, { notify: true, resetSlots: false });
    }
  });
  $("btnApplyDpiSize").addEventListener("click", () => {
    const art = state.artworks.find((a) => a.id === state.activeArtId);
    if (!art) {
      showToast("Upload or select an artwork first.");
      return;
    }
    applyArtworkDpiSize(art, { notify: true, resetSlots: false });
  });

  // Art transform controls & interactive pan/crop dragging
  $("artFit").addEventListener("change", () => {
    if (!state.activeArtId) return;
    getArtTransform(state.activeArtId).fit = $("artFit").value;
    drawSheet();
  });
  $("artRotation").addEventListener("change", () => {
    if (!state.activeArtId) return;
    getArtTransform(state.activeArtId).rotation = parseInt($("artRotation").value, 10) || 0;
    drawSheet();
  });
  $("artZoom").addEventListener("input", () => {
    if (!state.activeArtId) return;
    const pct = parseInt($("artZoom").value, 10) || 100;
    $("artZoomVal").textContent = `${pct}%`;
    const tr = getArtTransform(state.activeArtId);
    tr.zoom = pct / 100.0;
    clampPan(tr);
    drawSheet();
  });
  $("btnCenterPan").addEventListener("click", () => {
    if (!state.activeArtId) return;
    const tr = getArtTransform(state.activeArtId);
    tr.pan_x = 0;
    tr.pan_y = 0;
    drawSheet();
  });

  // Mini crop preview drag-to-pan & scroll-to-zoom
  const cropEl = $("cropCanvas");
  let cropDrag = null;
  cropEl.addEventListener("pointerdown", (e) => {
    if (!state.activeArtId) return;
    const tr = getArtTransform(state.activeArtId);
    cropDrag = { x: e.clientX, y: e.clientY, panX: tr.pan_x, panY: tr.pan_y };
    cropEl.setPointerCapture(e.pointerId);
  });
  cropEl.addEventListener("pointermove", (e) => {
    if (!cropDrag || !state.activeArtId) return;
    const payload = getPayload();
    const lw = payload.width + 2 * payload.bleed;
    const lh = (payload.shape === "circle" ? payload.width : payload.height) + 2 * payload.bleed;
    const scaleBox = Math.min(96 / lw, 96 / lh);
    const bw = lw * scaleBox;
    const bh = lh * scaleBox;
    const tr = getArtTransform(state.activeArtId);
    tr.pan_x = cropDrag.panX + (e.clientX - cropDrag.x) / bw;
    tr.pan_y = cropDrag.panY + (e.clientY - cropDrag.y) / bh;
    clampPan(tr);
    drawSheet();
  });
  cropEl.addEventListener("pointerup", () => { cropDrag = null; });
  cropEl.addEventListener("pointercancel", () => { cropDrag = null; });
  cropEl.addEventListener("wheel", (e) => {
    if (!state.activeArtId) return;
    e.preventDefault();
    const cur = parseInt($("artZoom").value, 10) || 100;
    const next = Math.max(70, Math.min(250, cur + (e.deltaY < 0 ? 5 : -5)));
    $("artZoom").value = String(next);
    $("artZoomVal").textContent = `${next}%`;
    const tr = getArtTransform(state.activeArtId);
    tr.zoom = next / 100.0;
    clampPan(tr);
    drawSheet();
  }, { passive: false });

  // Machine model & Scan LAN
  document.querySelectorAll("#machinePresets .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#machinePresets .pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.machineModel = btn.dataset.machine;
      updateMeta();
      checkRomeoStatus();
    });
  });
  $("btnScanLan").addEventListener("click", scanLanDevices);
  $("btnApplyAll").addEventListener("click", () => {
    state.distributeEnabled = false;
    state.slotArtMap = {};
    renderArtTray();
    scheduleLayout(false);
    showToast("Applied active image to all slots");
  });
  $("btnEnableAll").addEventListener("click", () => {
    state.disabledIndices.clear();
    scheduleLayout(false);
  });

  // Paper presets
  document.querySelectorAll("#paperPresets .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#paperPresets .pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("sheetW").value = btn.dataset.w;
      $("sheetH").value = btn.dataset.h;
      scheduleLayout(true);
    });
  });

  $("btnFlipPaper").addEventListener("click", () => {
    const w = $("sheetW").value;
    $("sheetW").value = $("sheetH").value;
    $("sheetH").value = w;
    document.querySelectorAll("#paperPresets .pill").forEach((b) => b.classList.remove("active"));
    scheduleLayout(true);
  });

  // Top band sync (allow free typing of decimals like .85 without fighting cursor)
  $("topBandRange").addEventListener("input", () => {
    const v = parseFloat($("topBandRange").value);
    if (!Number.isFinite(v)) return;
    $("topBand").value = String(Number(v.toFixed(2)));
    $("topBandVal").textContent = `${v.toFixed(2)}"`;
    scheduleLayout(true);
  });
  $("topBand").addEventListener("input", () => {
    const raw = $("topBand").value.trim();
    if (raw === "" || raw === "." || raw === "0.") return;
    const v = parseFloat(raw);
    if (!Number.isFinite(v) || v < 0) return;
    $("topBandRange").value = String(Math.min(4, v));
    $("topBandVal").textContent = `${v.toFixed(2)}"`;
    scheduleLayout(true);
  });
  $("topBand").addEventListener("change", () => {
    const v = Math.max(0, Math.min(6, parseFloat($("topBand").value) || 0));
    $("topBand").value = String(Number(v.toFixed(2)));
    $("topBandRange").value = String(Math.min(4, v));
    $("topBandVal").textContent = `${v.toFixed(2)}"`;
    scheduleLayout(true);
  });

  // Finish Size Scale (%) controls
  $("labelScaleRange")?.addEventListener("input", () => {
    applyLabelScalePct(parseFloat($("labelScaleRange").value), { syncInput: true });
  });
  $("labelScalePct")?.addEventListener("input", () => {
    const raw = $("labelScalePct").value.trim();
    if (raw === "" || raw === "." || raw.endsWith(".")) return;
    const v = parseFloat(raw);
    if (!Number.isFinite(v) || v < 50 || v > 200) return;
    applyLabelScalePct(v, { syncInput: false });
  });
  $("labelScalePct")?.addEventListener("change", () => {
    const v = Math.max(50, Math.min(200, parseFloat($("labelScalePct").value) || 100));
    applyLabelScalePct(v, { syncInput: true });
  });
  $("btnScaleDown")?.addEventListener("click", () => {
    const cur = parseFloat($("labelScalePct")?.value) || 100;
    applyLabelScalePct(Math.round((cur - 1) * 10) / 10, { syncInput: true });
  });
  $("btnScaleUp")?.addEventListener("click", () => {
    const cur = parseFloat($("labelScalePct")?.value) || 100;
    applyLabelScalePct(Math.round((cur + 1) * 10) / 10, { syncInput: true });
  });
  $("btnScaleReset")?.addEventListener("click", () => {
    applyLabelScalePct(100, { syncInput: true });
  });

  // Shape presets
  document.querySelectorAll("#shapePresets .pill").forEach((btn) => {
    btn.addEventListener("click", async () => {
      setShapeUI(btn.dataset.shape);
      captureLabelBaseSize();
      scheduleLayout(true);
      if (btn.dataset.shape === "custom" && state.activeArtId && !getContoursForArt(state.activeArtId).length) {
        await traceContourForArtwork(state.activeArtId, { silent: false });
      }
    });
  });

  // Custom Contour & Kiss-Cut Card controls
  const syncKissCutSubOpts = () => {
    const kc = $("kissCutCard").checked;
    const co = $("cutOuterCard").checked;
    $("cardTrimTicksWrap").classList.toggle("hidden", !kc);
    $("cutOuterCardWrap").classList.toggle("hidden", !kc);
    $("outerCardOpts").classList.toggle("hidden", !(kc && co));
  };
  $("kissCutCard").addEventListener("change", () => {
    syncKissCutSubOpts();
    drawSheet();
  });
  $("cutOuterCard").addEventListener("change", () => {
    syncKissCutSubOpts();
    drawSheet();
  });
  $("outerCardRadius").addEventListener("input", () => drawSheet());
  $("outerCardInsetMm").addEventListener("input", () => drawSheet());
  $("cardTrimTicks").addEventListener("change", () => drawSheet());
  $("traceMode").addEventListener("change", () => scheduleLiveRetrace());
  $("traceThreshold").addEventListener("input", () => {
    $("traceThresholdVal").textContent = $("traceThreshold").value;
    scheduleLiveRetrace();
  });
  $("traceOffsetMm").addEventListener("input", () => {
    $("traceOffsetVal").textContent = Number($("traceOffsetMm").value).toFixed(1);
    scheduleLiveRetrace();
  });
  $("traceSmoothing").addEventListener("input", () => {
    $("traceSmoothingVal").textContent = Number($("traceSmoothing").value).toFixed(1);
    scheduleLiveRetrace();
  });
  $("btnTraceContour").addEventListener("click", () => traceContourForArtwork(state.activeArtId, { silent: false }));
  $("btnTraceAllContours").addEventListener("click", async () => {
    if (!state.artworks.length) {
      showToast("Upload artworks first.");
      return;
    }
    let ok = 0;
    for (const art of state.artworks) {
      const r = await traceContourForArtwork(art.id, { silent: true });
      if (r) ok += 1;
    }
    syncContourInfo();
    drawSheet();
    showToast(`Auto-traced custom contours for ${ok} / ${state.artworks.length} artworks!`, 4200);
  });
  $("contourFileInput").addEventListener("change", async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    try {
      await uploadContourFile(f);
    } finally {
      e.target.value = "";
    }
  });

  // Split mode tabs
  document.querySelectorAll("#splitModeTabs .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.splitMode = btn.dataset.splitMode;
      syncSplitUI();
      scheduleLayout(true);
    });
  });

  document.querySelectorAll("#splitQuickPresets .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#splitQuickPresets .pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("splitRows").value = btn.dataset.r;
      $("splitCols").value = btn.dataset.c;
      scheduleLayout(true);
    });
  });

  document.querySelectorAll("#boxSizePresets .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#boxSizePresets .pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("boxW").value = btn.dataset.bw;
      $("boxH").value = btn.dataset.bh;
      scheduleLayout(true);
    });
  });

  $("gutterIn").addEventListener("input", () => {
    $("gutterInBox").value = $("gutterIn").value;
    scheduleLayout(true);
  });
  $("gutterInBox").addEventListener("input", () => {
    $("gutterIn").value = $("gutterInBox").value;
    scheduleLayout(true);
  });
  $("trimTicks").addEventListener("change", () => drawSheet());

  // Numeric inputs
  [
    "sheetW", "sheetH", "marginLeft", "marginRight", "marginBottom",
    "labelW", "labelH", "cornerRadius", "bleed", "gap",
    "splitRows", "splitCols", "boxW", "boxH", "boxClearance",
    "markLengthMm", "markStrokeMm", "markBufferMm",
    "scaleX", "scaleY", "offsetXMm", "offsetYMm", "overcutMm",
  ].forEach((id) => {
    $(id).addEventListener("input", () => {
      if (id === "sheetW" || id === "sheetH") {
        document.querySelectorAll("#paperPresets .pill").forEach((b) => b.classList.remove("active"));
      }
      if (id === "boxW" || id === "boxH") {
        document.querySelectorAll("#boxSizePresets .pill").forEach((b) => b.classList.remove("active"));
      }
      if (id === "splitRows" || id === "splitCols") {
        document.querySelectorAll("#splitQuickPresets .pill").forEach((b) => b.classList.remove("active"));
      }
      if (id === "labelW" || id === "labelH" || id === "cornerRadius") {
        captureLabelBaseSize();
      }
      const resetsSlots = [
        "sheetW", "sheetH", "labelW", "labelH", "gap", "bleed",
        "splitRows", "splitCols", "boxW", "boxH", "boxClearance",
      ].includes(id);
      scheduleLayout(resetsSlots);
    });
  });

  // Canvas interaction:
  // - When zoomed in (>100%) or middle-dragging: drag pans the zoomed sheet smoothly.
  // - At 100% Fit: drag on a label pans its photo; quick click assigns/skips slot.
  // - Pinch / Cmd+Scroll / Ctrl+Scroll zooms smoothly anchored under the cursor (100%..800%).
  // - Double-click a sticker zooms straight into it (double-click again to return to 100%).
  const canvas = $("sheetCanvas");
  let sheetDrag = null;
  let viewPan = null;
  let suppressNextClick = false;

  canvas.addEventListener("wheel", (e) => {
    if (!state.layout) return;
    const rect = canvas.getBoundingClientRect();
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      const px = e.clientX - rect.left;
      const py = e.clientY - rect.top;
      const factor = Math.exp(-e.deltaY * 0.0085);
      zoomCanvasTo(state.canvasZoom * factor, px, py);
    } else if (state.canvasZoom > 1.01) {
      e.preventDefault();
      state.canvasPanX -= e.deltaX;
      state.canvasPanY -= e.deltaY;
      drawSheet();
    }
  }, { passive: false });

  let clickTimer = null;
  canvas.addEventListener("dblclick", (e) => {
    clearTimeout(clickTimer);
    clickTimer = null;
    if (!state.layout) return;
    const idx = hitTestSlot(e);
    if (idx >= 0) {
      focusSlotZoom(state.layout.slots[idx]);
    } else if (state.canvasZoom > 1.01) {
      zoomCanvasTo(1);
    }
  });

  canvas.addEventListener("pointerdown", (e) => {
    if (!state.layout) return;
    // Viewport pan when zoomed in (or middle mouse button)
    if (e.button === 1 || (e.button === 0 && !e.shiftKey && state.canvasZoom > 1.01)) {
      if (e.button === 1) e.preventDefault();
      viewPan = {
        startX: e.clientX,
        startY: e.clientY,
        panX: state.canvasPanX,
        panY: state.canvasPanY,
        moved: false,
      };
      canvas.classList.add("panning");
      canvas.setPointerCapture(e.pointerId);
      return;
    }
    if (e.button !== 0 || e.shiftKey) return;
    const idx = hitTestSlot(e);
    if (idx === -1) return;
    const slot = state.layout.slots[idx];
    if (!slot || !slot.enabled || !slot.art_id) return;
    const tr = getArtTransform(slot.art_id);
    sheetDrag = {
      artId: slot.art_id,
      slot,
      startX: e.clientX,
      startY: e.clientY,
      panX: tr.pan_x,
      panY: tr.pan_y,
      moved: false,
    };
    canvas.setPointerCapture(e.pointerId);
  });

  canvas.addEventListener("pointermove", (e) => {
    if (viewPan) {
      const dx = e.clientX - viewPan.startX;
      const dy = e.clientY - viewPan.startY;
      if (!viewPan.moved && Math.hypot(dx, dy) > 4) {
        viewPan.moved = true;
        suppressNextClick = true;
      }
      if (viewPan.moved) {
        state.canvasPanX = viewPan.panX + dx;
        state.canvasPanY = viewPan.panY + dy;
        drawSheet();
        return;
      }
    }
    if (sheetDrag) {
      const dx = e.clientX - sheetDrag.startX;
      const dy = e.clientY - sheetDrag.startY;
      if (!sheetDrag.moved && Math.hypot(dx, dy) > 4) {
        sheetDrag.moved = true;
        suppressNextClick = true;
      }
      if (sheetDrag.moved) {
        const payload = getPayload();
        const bleedPx = payload.bleed * canvasTransform.pxPerIn;
        const bw = sheetDrag.slot.w * canvasTransform.pxPerIn + 2 * bleedPx;
        const bh = sheetDrag.slot.h * canvasTransform.pxPerIn + 2 * bleedPx;
        const tr = getArtTransform(sheetDrag.artId);
        if (sheetDrag.slot.rotated) {
          // Slot rotated 90 deg CCW on canvas: screen +X -> local +Y, screen +Y -> local -X
          tr.pan_x = sheetDrag.panX - dy / bh;
          tr.pan_y = sheetDrag.panY + dx / bw;
        } else {
          tr.pan_x = sheetDrag.panX + dx / bw;
          tr.pan_y = sheetDrag.panY + dy / bh;
        }
        clampPan(tr);
        drawSheet();
        return;
      }
    }
    const idx = hitTestSlot(e);
    if (idx !== state.hoverSlot) {
      state.hoverSlot = idx;
      drawSheet();
    }
  });

  const endCanvasPointer = () => {
    sheetDrag = null;
    if (viewPan) {
      viewPan = null;
      canvas.classList.remove("panning");
    }
  };
  canvas.addEventListener("pointerup", endCanvasPointer);
  canvas.addEventListener("pointercancel", endCanvasPointer);

  canvas.addEventListener("mouseleave", () => {
    if (state.hoverSlot !== -1) {
      state.hoverSlot = -1;
      drawSheet();
    }
  });
  canvas.addEventListener("click", (e) => {
    if (suppressNextClick) {
      suppressNextClick = false;
      return;
    }
    if (e.detail > 1) {
      clearTimeout(clickTimer);
      clickTimer = null;
      return;
    }
    const idx = hitTestSlot(e);
    if (idx === -1) return;
    const isShift = e.shiftKey;
    clearTimeout(clickTimer);
    clickTimer = setTimeout(() => {
      clickTimer = null;
      if (isShift) {
        if (state.disabledIndices.has(idx)) state.disabledIndices.delete(idx);
        else state.disabledIndices.add(idx);
        scheduleLayout(false);
        return;
      }
      // While zoomed in (>100%) to inspect cut lines, avoid accidentally overwriting a slot's artwork on stray clicks
      if (state.canvasZoom > 1.01) return;
      if (state.activeArtId) {
        if (state.disabledIndices.has(idx)) state.disabledIndices.delete(idx);
        state.slotArtMap[String(idx)] = state.activeArtId;
      } else {
        if (state.disabledIndices.has(idx)) state.disabledIndices.delete(idx);
        else state.disabledIndices.add(idx);
      }
      scheduleLayout(false);
    }, 210);
  });
  canvas.addEventListener("contextmenu", (e) => {
    const idx = hitTestSlot(e);
    if (idx === -1) return;
    e.preventDefault();
    if (state.disabledIndices.has(idx)) state.disabledIndices.delete(idx);
    else state.disabledIndices.add(idx);
    scheduleLayout(false);
  });

  window.addEventListener("resize", () => drawSheet());

  // Library & Save Project
  $("btnOpenLibrary").addEventListener("click", async () => {
    await refreshLibraryData();
    $("libraryDialog").showModal();
  });
  $("btnCloseLibrary").addEventListener("click", () => $("libraryDialog").close());
  $("libSearch").addEventListener("input", () => {
    state.libSearch = $("libSearch").value;
    refreshLibraryData();
  });

  $("btnSaveProject").addEventListener("click", openSaveProjectDialog);
  $("btnCancelSave").addEventListener("click", () => $("saveProjectDialog").close());
  $("btnSaveAsNew").addEventListener("click", () => submitSaveProject(true));
  $("saveProjectForm").addEventListener("submit", (e) => {
    e.preventDefault();
    submitSaveProject(false);
  });

  // Status & Direct Print
  $("printerStatusBtn").addEventListener("click", () => {
    if (!$("printerIp").value.trim()) {
      $("stepDevices").open = true;
      $("stepDevices").scrollIntoView({ behavior: "smooth", block: "center" });
    } else {
      checkPrinterStatus();
    }
  });
  $("romeoStatusBtn").addEventListener("click", () => {
    if (!$("romeoIp").value.trim()) {
      $("stepDevices").open = true;
      $("stepDevices").scrollIntoView({ behavior: "smooth", block: "center" });
    } else {
      checkRomeoStatus();
    }
  });

  $("btnPrintOpen").addEventListener("click", () => openPrintDialog(null));
  $("printQueuePill").addEventListener("click", () => openPrintDialog(null));
  $("btnClearPrintQueue").addEventListener("click", clearCompletedPrintJobs);
  $("btnCancelPrint").addEventListener("click", () => $("printDialog").close());
  $("printForm").addEventListener("submit", (e) => {
    e.preventDefault();
    executeDirectPrint();
  });

  $("btnPrintDownloadPdf").addEventListener("click", async () => {
    if (state.pendingPrintProject) {
      const res = await fetch(`/api/projects/${state.pendingPrintProject.id}/pdf`);
      if (res.ok) {
        const blob = await res.blob();
        await saveBlobFile(blob, `${state.pendingPrintProject.name}_PRINT.pdf`);
      }
    } else {
      const p = getPayload();
      downloadFromEndpoint("/api/export/pdf", p, `${p.job_name}_PRINT.pdf`);
    }
  });

  $("btnPrintBrowser").addEventListener("click", async () => {
    let res;
    if (state.pendingPrintProject) {
      res = await fetch(`/api/projects/${state.pendingPrintProject.id}/pdf`);
    } else {
      res = await fetch("/api/export/pdf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getPayload()),
      });
    }
    if (!res.ok) {
      showToast("Could not generate PDF for browser print.");
      return;
    }
    const blob = await res.blob();
    $("printDialog").close();
    triggerBrowserPrint(blob);
  });

  // Direct download buttons in Step 6 & Cut modal
  $("btnDownloadPdf").addEventListener("click", () => {
    const p = getPayload();
    downloadFromEndpoint("/api/export/pdf", p, `${p.job_name}_PRINT.pdf`);
  });

  $("btnDownloadPlt").addEventListener("click", () => {
    const p = getPayload();
    downloadFromEndpoint("/api/export/plt", p, `${p.job_name}_CUT.plt`);
  });

  $("btnCutDialogPlt").addEventListener("click", () => {
    $("confirmCutDialog").close();
    const p = getPayload();
    downloadFromEndpoint("/api/export/plt", p, `${p.job_name}_CUT.plt`);
  });

  $("btnCutRomeo").addEventListener("click", () => {
    const p = getPayload();
    if (!state.layout || state.layout.active_count === 0) {
      showToast("No active labels to cut.");
      return;
    }
    const m = state.layout.marks;
    openCutConfirm(
      "Send Cut Job to Siser Romeo?",
      `Target: ${p.romeo_ip}:${p.romeo_port} · ${state.layout.active_count} label(s) · Reg Box ${m.width_in.toFixed(3)}" × ${m.height_in.toFixed(3)}" (TB26,${m.tb26_h},${m.tb26_w})`,
      async () => {
        showToast("Streaming cut job to Siser Romeo…");
        const res = await fetch("/api/romeo/cut", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(p),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(`Cut failed: ${data.detail || "Connection error"}`, 5000);
        } else {
          showToast(`Sent ${data.bytes_sent} bytes to Romeo (${data.elapsed_s}s) — scanning marks!`, 5000);
        }
      }
    );
  });

  $("confirmCutDialog").addEventListener("close", async () => {
    if ($("confirmCutDialog").returnValue === "confirm" && state.pendingCutAction) {
      const fn = state.pendingCutAction;
      state.pendingCutAction = null;
      await fn();
    } else {
      state.pendingCutAction = null;
    }
  });

  // Save defaults & Calibration
  $("btnSaveSettings").addEventListener("click", async () => {
    const p = getPayload();
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        machine_model: state.machineModel,
        romeo_ip: p.romeo_ip,
        romeo_port: p.romeo_port,
        printer_ip: p.printer_ip,
        printer_port: p.printer_port,
        printer_media_source: p.printer_media_source,
        printer_media_type: p.printer_media_type,
        printer_quality: p.printer_quality,
        artwork_dpi: getArtworkDpi(),
        auto_size_dpi: $("autoSizeDpi").checked,
        top_band: p.top_band,
        margin_left: p.margin_left,
        margin_right: p.margin_right,
        margin_bottom: p.margin_bottom,
        mark_buffer_mm: p.mark_buffer_mm,
        mark_length_mm: p.mark_length_mm,
        mark_stroke_mm: p.mark_stroke_mm,
        scale_x: p.scale_x,
        scale_y: p.scale_y,
        offset_x_mm: p.offset_x_mm,
        offset_y_mm: p.offset_y_mm,
        overcut_mm: p.overcut_mm,
      }),
    });
    if (res.ok) {
      showToast("Saved defaults to server");
      checkPrinterStatus();
      checkRomeoStatus();
    }
  });

  $("btnCalPdf").addEventListener("click", () => {
    downloadFromEndpoint("/api/calibration/pdf", getPayload(), "romeo_calibration_PRINT.pdf");
  });

  $("btnCalCut").addEventListener("click", () => {
    const p = getPayload();
    openCutConfirm(
      "Cut Calibration Test Sheet on Romeo?",
      `Target: ${p.romeo_ip}:${p.romeo_port} · Sheet ${p.sheet_w}" × ${p.sheet_h}" · 3 target circles`,
      async () => {
        showToast("Sending calibration cut to Romeo…");
        const res = await fetch("/api/calibration/cut", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(p),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) showToast(`Error: ${data.detail || "Failed"}`, 5000);
        else showToast(`Calibration cut sent (${data.bytes_sent} bytes)`, 4000);
      }
    );
  });

  // Raw PLT utility
  async function handleRawPlt(downloadOnly) {
    const file = $("rawPltFile").files?.[0];
    if (!file) {
      showToast("Pick a .plt file first.");
      return;
    }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("ip", $("romeoIp").value.trim());
    fd.append("port", $("romeoPort").value.trim());
    fd.append("delta_w_in", $("rawDeltaW").value || "0");
    fd.append("delta_h_in", $("rawDeltaH").value || "0");
    fd.append("download_only", downloadOnly ? "true" : "false");

    if (downloadOnly) {
      const res = await fetch("/api/romeo/send-raw-plt", { method: "POST", body: fd });
      if (!res.ok) {
        const e = await res.json().catch(() => ({ detail: "Failed" }));
        showToast(`Error: ${e.detail}`);
        return;
      }
      const blob = await res.blob();
      const fname = file.name.replace(/\.plt$/i, "") + "_adjusted.plt";
      await saveBlobFile(blob, fname);
      return;
    }

    openCutConfirm(
      "Send Raw .PLT to Siser Romeo?",
      `File: ${file.name} · Target: ${$("romeoIp").value.trim()}:${$("romeoPort").value.trim()} · ΔW=${$("rawDeltaW").value}" ΔH=${$("rawDeltaH").value}"`,
      async () => {
        const res = await fetch("/api/romeo/send-raw-plt", { method: "POST", body: fd });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) showToast(`Error: ${data.detail || "Failed"}`, 5000);
        else showToast(`Sent ${data.bytes_sent} bytes to Romeo (${data.elapsed_s}s)`, 5000);
      }
    );
  }

  $("btnRawDownload").addEventListener("click", () => handleRawPlt(true));
  $("btnRawSend").addEventListener("click", () => handleRawPlt(false));

  // Canvas Layers & Cut-Line Inspector Toolbar
  const layerBar = $("layerToolbar");
  const syncLayerToolbarUI = () => {
    if (!layerBar) return;
    layerBar.querySelectorAll("[data-art-view]").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.dataset.artView === state.layers.artView));
    });
    $("btnLayerCuts")?.setAttribute("aria-pressed", String(state.layers.cuts));
    $("btnLayerBold")?.setAttribute("aria-pressed", String(state.layers.boldCuts));
    $("btnLayerMarks")?.setAttribute("aria-pressed", String(state.layers.marks));
    syncZoomReadout();
  };

  if (layerBar) {
    layerBar.querySelectorAll("[data-art-view]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.layers.artView = btn.dataset.artView;
        syncLayerToolbarUI();
        drawSheet();
      });
    });
    $("btnLayerCuts")?.addEventListener("click", () => {
      state.layers.cuts = !state.layers.cuts;
      syncLayerToolbarUI();
      drawSheet();
    });
    $("btnLayerBold")?.addEventListener("click", () => {
      state.layers.boldCuts = !state.layers.boldCuts;
      if (state.layers.boldCuts && !state.layers.cuts) state.layers.cuts = true;
      syncLayerToolbarUI();
      drawSheet();
    });
    $("btnLayerMarks")?.addEventListener("click", () => {
      state.layers.marks = !state.layers.marks;
      syncLayerToolbarUI();
      drawSheet();
    });
    $("btnZoomOut")?.addEventListener("click", () => zoomCanvasTo(state.canvasZoom / 1.35));
    $("btnZoomIn")?.addEventListener("click", () => zoomCanvasTo(state.canvasZoom * 1.35));
    $("btnZoomReset")?.addEventListener("click", () => zoomCanvasTo(1));

    // Roving-tabindex fallback ONLY when native focusgroup is unsupported
    if (!("focusGroup" in HTMLElement.prototype)) {
      const items = Array.from(layerBar.querySelectorAll("button"));
      items.forEach((b, i) => { b.tabIndex = i ? -1 : 0; });
      layerBar.addEventListener("focusin", ({ target }) => {
        if (items.includes(target)) {
          items.forEach((b) => { b.tabIndex = b === target ? 0 : -1; });
        }
      });
      layerBar.addEventListener("keydown", (e) => {
        const idx = items.indexOf(document.activeElement);
        if (idx < 0) return;
        const rtl = getComputedStyle(layerBar).direction === "rtl";
        let next = -1;
        if (e.key === "ArrowRight") next = (idx + (rtl ? -1 : 1) + items.length) % items.length;
        else if (e.key === "ArrowLeft") next = (idx + (rtl ? 1 : -1) + items.length) % items.length;
        else if (e.key === "Home") next = 0;
        else if (e.key === "End") next = items.length - 1;
        if (next >= 0) {
          e.preventDefault();
          items[next].focus();
        }
      });
    }
    syncLayerToolbarUI();
  }

  // Quick inspection keyboard shortcuts (H = Full/Dim/Hide art, B = Bold cuts, C = Toggle cuts, +/-/0 = Zoom)
  document.addEventListener("keydown", (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const tag = (e.target?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || e.target?.isContentEditable) return;
    if (document.querySelector("dialog[open]")) return;
    const k = e.key.toLowerCase();
    if (k === "h") {
      const order = ["full", "dim", "hide"];
      state.layers.artView = order[(order.indexOf(state.layers.artView) + 1) % order.length];
      syncLayerToolbarUI();
      drawSheet();
    } else if (k === "b") {
      state.layers.boldCuts = !state.layers.boldCuts;
      if (state.layers.boldCuts) state.layers.cuts = true;
      syncLayerToolbarUI();
      drawSheet();
    } else if (k === "c") {
      state.layers.cuts = !state.layers.cuts;
      syncLayerToolbarUI();
      drawSheet();
    } else if (e.key === "+" || e.key === "=") {
      e.preventDefault();
      zoomCanvasTo(state.canvasZoom * 1.35);
    } else if (e.key === "-" || e.key === "_") {
      e.preventDefault();
      zoomCanvasTo(state.canvasZoom / 1.35);
    } else if (e.key === "0") {
      e.preventDefault();
      zoomCanvasTo(1);
    }
  });
}

bindEvents();
loadInitialState();
