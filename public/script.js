(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);

  const form = $("#calc-form");
  const lInput = $("#L");
  const errorsBox = $("#errors");
  const calcBtn = $("#calc-btn");
  const resetBtn = $("#reset-btn");
  const resultsEl = $("#results");
  const summaryEl = $("#summary");
  const stepsEl = $("#steps");
  const plotEl = $("#plot");
  const downloadBtn = $("#download-btn");

  const MAX_ITEMS = 20;
  const DEFAULTS = {
    L: 10,
    dist: [{ q: 10, x_start: 0, x_end: 4 }],
    point: [{ P: 20, theta: 60, x: 7 }],
    moment: [{ M: 10, x: 5 }],
  };

  let currentPlot = null;

  // ---------- small helpers ----------
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderTex(node, tex, display = true) {
    if (window.katex) {
      try {
        window.katex.render(tex, node, { displayMode: display, throwOnError: false });
        return;
      } catch (_) { /* fall through to raw text */ }
    }
    node.classList.add("raw");
    node.textContent = tex;
  }

  // ---------- dynamic rows ----------
  function addRow(kind, values = {}) {
    const container = $(`#rows-${kind}`);
    if (container.children.length >= MAX_ITEMS) return;
    const row = $(`#tpl-${kind}`).content.firstElementChild.cloneNode(true);
    for (const [name, value] of Object.entries(values)) {
      const input = row.querySelector(`[name="${name}"]`);
      if (input) input.value = value;
    }
    row.querySelector(".remove").addEventListener("click", () => row.remove());
    container.appendChild(row);
  }

  function loadDefaults() {
    lInput.value = DEFAULTS.L;
    for (const kind of ["dist", "point", "moment"]) {
      $(`#rows-${kind}`).replaceChildren();
      DEFAULTS[kind].forEach((vals) => addRow(kind, vals));
    }
    clearErrors();
  }

  // ---------- validation (mirrors the server) ----------
  function readNumber(input) {
    const raw = input.value.trim();
    return raw === "" ? NaN : Number(raw);
  }

  function collect() {
    const problems = [];

    function check(input, label, val, opts = {}) {
      const { positive = false, min = null, max = null } = opts;
      const fail = (msg) => { problems.push({ input, msg: `${label}: ${msg}` }); return false; };
      if (!Number.isFinite(val)) return fail("enter a valid number.");
      if (positive && val <= 0) return fail("must be greater than 0.");
      if (min !== null && val < min) return fail(`minimum value is ${min}.`);
      if (max !== null && val > max) return fail(`maximum value is ${max}.`);
      return true;
    }

    const L = readNumber(lInput);
    const Lok = check(lInput, "Beam length L", L, { positive: true });
    const maxPos = Lok ? L : null;

    const payload = { L, dist_loads: [], point_loads: [], point_moments: [] };

    [...$("#rows-dist").children].forEach((row, idx) => {
      const tag = `Distributed load ${idx + 1}`;
      const inQ = row.querySelector('[name="q"]');
      const inS = row.querySelector('[name="x_start"]');
      const inE = row.querySelector('[name="x_end"]');
      const q = readNumber(inQ), xs = readNumber(inS), xe = readNumber(inE);
      check(inQ, `${tag}, q`, q);
      check(inS, `${tag}, x_start`, xs, { min: 0, max: maxPos });
      check(inE, `${tag}, x_end`, xe, { min: Number.isFinite(xs) ? xs : 0, max: maxPos });
      payload.dist_loads.push({ q, x_start: xs, x_end: xe });
    });

    [...$("#rows-point").children].forEach((row, idx) => {
      const tag = `Point load ${idx + 1}`;
      const inP = row.querySelector('[name="P"]');
      const inT = row.querySelector('[name="theta"]');
      const inX = row.querySelector('[name="x"]');
      const P = readNumber(inP), theta = readNumber(inT), x = readNumber(inX);
      check(inP, `${tag}, P`, P);
      check(inT, `${tag}, angle θ`, theta, { min: 0, max: 180 });
      check(inX, `${tag}, position x`, x, { min: 0, max: maxPos });
      payload.point_loads.push({ P, theta, x });
    });

    [...$("#rows-moment").children].forEach((row, idx) => {
      const tag = `Point moment ${idx + 1}`;
      const inM = row.querySelector('[name="M"]');
      const inX = row.querySelector('[name="x"]');
      const M = readNumber(inM), x = readNumber(inX);
      check(inM, `${tag}, M`, M);
      check(inX, `${tag}, position x`, x, { min: 0, max: maxPos });
      payload.point_moments.push({ M, x });
    });

    return { payload, problems };
  }

  // ---------- errors ----------
  function clearErrors() {
    errorsBox.hidden = true;
    errorsBox.querySelector("ul").replaceChildren();
    form.querySelectorAll("input.invalid").forEach((i) => i.classList.remove("invalid"));
  }

  function showErrors(messages) {
    const ul = errorsBox.querySelector("ul");
    ul.replaceChildren(...messages.map((m) => el("li", null, m)));
    errorsBox.hidden = false;
  }

  // ---------- rendering ----------
  function renderSummary(items) {
    summaryEl.replaceChildren();
    for (const it of items) {
      const card = el("div", "card");
      const sym = el("div", "card-sym");
      renderTex(sym, it.tex, false);

      const val = el("div", "card-val");
      val.append(el("span", "num", it.value), el("span", "unit", it.unit));

      card.append(sym, val, el("div", "card-label", it.label));
      if (it.note) card.append(el("div", "card-note", it.note));
      summaryEl.append(card);
    }
  }

  function renderSteps(steps) {
    stepsEl.replaceChildren();
    for (const step of steps) {
      const wrap = el("div", "step");
      wrap.append(el("h3", null, step.title));
      const box = el("div", "tex-box");
      for (const tex of step.lines) {
        const line = el("div", "tex-line");
        renderTex(line, tex, true);
        box.append(line);
      }
      wrap.append(box);
      stepsEl.append(wrap);
    }
  }

  function render(data) {
    renderSummary(data.results);
    renderSteps(data.steps);
    currentPlot = data.plot;
    plotEl.src = data.plot;
    resultsEl.hidden = false;
    resultsEl.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // ---------- submit ----------
  function setBusy(busy) {
    calcBtn.disabled = busy;
    calcBtn.textContent = busy ? "Calculating…" : "Calculate";
  }

  async function onSubmit(event) {
    event.preventDefault();
    clearErrors();

    const { payload, problems } = collect();
    if (problems.length) {
      showErrors(problems.map((p) => p.msg));
      problems.forEach((p) => p.input.classList.add("invalid"));
      return;
    }

    setBusy(true);
    try {
      const res = await fetch("/calculate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      let data = null;
      try { data = await res.json(); } catch (_) { /* non-JSON response */ }

      if (!res.ok || !data || !data.ok) {
        showErrors((data && data.errors) || [`Server error (${res.status}).`]);
        return;
      }
      render(data);
    } catch (_) {
      showErrors(["Could not reach the server. Is app.py running?"]);
    } finally {
      setBusy(false);
    }
  }

  // ---------- events ----------
  form.addEventListener("submit", onSubmit);
  form.addEventListener("input", (e) => e.target.classList.remove("invalid"));
  form.querySelectorAll("[data-add]").forEach((btn) =>
    btn.addEventListener("click", () => addRow(btn.dataset.add))
  );
  resetBtn.addEventListener("click", loadDefaults);

  downloadBtn.addEventListener("click", () => {
    if (!currentPlot) return;
    const a = document.createElement("a");
    a.href = currentPlot;
    a.download = "beam_NFD_SFD_BMD.png";
    document.body.appendChild(a);
    a.click();
    a.remove();
  });

  loadDefaults();
})();
