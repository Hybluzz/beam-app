"""
Simply supported beam analysis: Flask backend.

All mechanics and all plotting run in Python. The calculation logic is the logic
of main.py, wrapped in functions. No formula, loop, threshold or plot detail has
been changed. The only additions are server-side validation, the JSON layer,
the step-by-step equation text, and a light "web" plot style.

The frontend lives in ./public and is served by Flask when running locally;
on Netlify the same folder is published as a static site and /calculate is
proxied to this backend (see netlify.toml).
"""

import base64
import io
import math
import os
import threading

import matplotlib

matplotlib.use("Agg")  # headless backend; must be set before importing pyplot
import matplotlib.pyplot as plt
import numpy as np
from flask import Flask, jsonify, request

app = Flask(__name__, static_folder="public", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # 64 KB request cap

MAX_ITEMS = 20          # max rows per load type
PLOT_DPI = 180          # 150-200 as required
_plot_lock = threading.Lock()  # pyplot keeps global state: serialise plotting

# Minimalist look for the figure (colours of the curves are untouched).
PLOT_STYLE = {
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "savefig.facecolor": "white",
    "axes.edgecolor": "#c9ced6",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.labelcolor": "#1f2328",
    "xtick.color": "#57606a",
    "ytick.color": "#57606a",
    "font.family": "sans-serif",
}

# LaTeX unit snippets used in the step-by-step output
KN = r"\ \mathrm{kN}"
M_UNIT = r"\ \mathrm{m}"
KNM = r"\ \mathrm{kN{\cdot}m}"


class CalculationError(Exception):
    """Raised when inputs are valid but the numbers overflow."""


# =============================================================================
# SERVER-SIDE VALIDATION (twin of get_valid_float in main.py)
# =============================================================================
def _num(raw, label, errors, min_val=None, max_val=None, allow_zero=True):
    if raw is None or isinstance(raw, bool) or (isinstance(raw, str) and not raw.strip()):
        errors.append(f"{label}: enter a valid number.")
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        errors.append(f"{label}: enter a valid number.")
        return None
    if not math.isfinite(val):
        errors.append(f"{label}: enter a finite number.")
        return None
    if not allow_zero and val <= 0:
        errors.append(f"{label}: must be greater than 0.")
        return None
    if min_val is not None and val < min_val:
        errors.append(f"{label}: minimum value is {min_val:g}.")
        return None
    if max_val is not None and val > max_val:
        errors.append(f"{label}: maximum value is {max_val:g}.")
        return None
    return val


def _rows(payload, key, title, errors):
    rows = payload.get(key)
    if rows is None:
        return []
    if not isinstance(rows, list):
        errors.append(f"{title}: expected a list.")
        return []
    if len(rows) > MAX_ITEMS:
        errors.append(f"{title}: at most {MAX_ITEMS} entries are allowed.")
        return []
    clean = []
    for i, row in enumerate(rows, 1):
        if isinstance(row, dict):
            clean.append((i, row))
        else:
            errors.append(f"{title} {i}: invalid entry.")
    return clean


def parse_inputs(payload):
    errors = []
    L = _num(payload.get("L"), "Beam length L", errors, allow_zero=False)

    # 1. Partial distributed loads
    dist_loads = []
    for i, row in _rows(payload, "dist_loads", "Distributed load", errors):
        tag = f"Distributed load {i}"
        q_val = _num(row.get("q"), f"{tag}, q", errors)
        x_start = _num(row.get("x_start"), f"{tag}, x_start", errors, min_val=0.0, max_val=L)
        x_end = _num(row.get("x_end"), f"{tag}, x_end", errors, min_val=x_start, max_val=L)
        if None not in (q_val, x_start, x_end):
            dist_loads.append((q_val, x_start, x_end))

    # 2. Point loads with angle
    point_loads = []
    for i, row in _rows(payload, "point_loads", "Point load", errors):
        tag = f"Point load {i}"
        P_val = _num(row.get("P"), f"{tag}, P", errors)
        theta_deg = _num(row.get("theta"), f"{tag}, angle θ", errors, min_val=0.0, max_val=180.0)
        x_P_val = _num(row.get("x"), f"{tag}, position x", errors, min_val=0.0, max_val=L)
        if None not in (P_val, theta_deg, x_P_val):
            theta_rad = np.radians(theta_deg)
            Py = P_val * np.sin(theta_rad)  # vertical component (+ = downward)
            Px = P_val * np.cos(theta_rad)  # horizontal component (+ = right)
            point_loads.append((P_val, theta_deg, Px, Py, x_P_val))

    # 3. Point moments
    point_moments = []
    for i, row in _rows(payload, "point_moments", "Point moment", errors):
        tag = f"Point moment {i}"
        M_val = _num(row.get("M"), f"{tag}, M", errors)
        x_M_val = _num(row.get("x"), f"{tag}, position x", errors, min_val=0.0, max_val=L)
        if None not in (M_val, x_M_val):
            point_moments.append((M_val, x_M_val))

    return L, dist_loads, point_loads, point_moments, errors


# =============================================================================
# MECHANICS (same logic as main.py)
# =============================================================================
def compute_beam(L, dist_loads, point_loads, point_moments):
    # --- Support reactions ---------------------------------------------------
    # Sigma Fx = 0: Ra_x + Sigma(Px) = 0
    Ra_x = -sum(Px for _, _, Px, _, _ in point_loads)

    # Moments of the partial UDLs about B and A
    M_B_q = 0.0
    M_A_q = 0.0
    total_Q = 0.0
    dist_detail = []
    for q_val, x_start, x_end in dist_loads:
        L_q = x_end - x_start
        Q = q_val * L_q
        x_centroid = x_start + (L_q / 2.0)
        total_Q += Q
        M_B_q += Q * (L - x_centroid)
        M_A_q += Q * x_centroid
        dist_detail.append(
            {"q": q_val, "x_start": x_start, "x_end": x_end,
             "L_q": L_q, "Q": Q, "x_c": x_centroid}
        )

    # Moments of the point loads about B and A
    M_B_P = sum(Py * (L - x_P) for _, _, _, Py, x_P in point_loads)
    M_A_P = sum(Py * x_P for _, _, _, Py, x_P in point_loads)

    # Total external point moment (CW positive)
    M_ext = sum(M_val for M_val, _ in point_moments)

    # Sigma M_B = 0 => Ra_y * L - M_B_q - M_B_P + M_ext = 0
    Ra_y = (M_B_q + M_B_P - M_ext) / L

    # Sigma M_A = 0 => -Rb_y * L + M_A_q + M_A_P + M_ext = 0
    Rb_y = (M_A_q + M_A_P + M_ext) / L

    # --- Internal forces (NFD, SFD, BMD) -------------------------------------
    x = np.linspace(0, L, 2000)
    NFD = np.zeros_like(x)
    SFD = np.zeros_like(x)
    BMD = np.zeros_like(x)

    for i, xi in enumerate(x):
        N = Ra_x
        V = Ra_y
        M = Ra_y * xi

        # Partial UDLs to the left of the cut
        for q_val, x_start, x_end in dist_loads:
            if xi > x_start:
                active_len = min(xi, x_end) - x_start
                Q_active = q_val * active_len
                lever_arm = (xi - x_start) - (active_len / 2.0)
                V -= Q_active
                M -= Q_active * lever_arm

        # Point loads to the left of the cut
        for _, _, Px, Py, x_P_val in point_loads:
            if xi >= x_P_val:
                N += Px
                V -= Py
                M -= Py * (xi - x_P_val)

        # Point moments to the left of the cut
        for M_val, x_M_val in point_moments:
            if xi >= x_M_val:
                M += M_val

        NFD[i] = N
        SFD[i] = V
        BMD[i] = M

    # Indonesian civil convention: positive moment is drawn downward
    BMD_plot = -BMD

    idx_max = np.argmax(BMD)
    M_max = BMD[idx_max]
    x_M_max = x[idx_max]

    idx_min = np.argmin(BMD)
    M_min = BMD[idx_min]
    x_M_min = x[idx_min]

    finite = all(np.isfinite(a).all() for a in (NFD, SFD, BMD)) and all(
        math.isfinite(float(v)) for v in (Ra_x, Ra_y, Rb_y, M_max, M_min)
    )
    if not finite:
        raise CalculationError("Numerical overflow: the input values are too large.")

    return {
        "L": L, "dist_loads": dist_loads, "point_loads": point_loads,
        "point_moments": point_moments, "dist_detail": dist_detail,
        "Ra_x": Ra_x, "Ra_y": Ra_y, "Rb_y": Rb_y,
        "M_B_q": M_B_q, "M_A_q": M_A_q, "total_Q": total_Q,
        "M_B_P": M_B_P, "M_A_P": M_A_P, "M_ext": M_ext,
        "x": x, "NFD": NFD, "SFD": SFD, "BMD": BMD, "BMD_plot": BMD_plot,
        "M_max": M_max, "x_M_max": x_M_max, "M_min": M_min, "x_M_min": x_M_min,
    }


# =============================================================================
# PLOT (same figure as main.py, rendered headless to Base64 PNG)
# =============================================================================
def make_plot(c):
    L = c["L"]
    x, NFD, SFD, BMD_plot = c["x"], c["NFD"], c["SFD"], c["BMD_plot"]
    Ra_x, Ra_y, Rb_y = c["Ra_x"], c["Ra_y"], c["Rb_y"]
    M_max, x_M_max = c["M_max"], c["x_M_max"]
    M_min, x_M_min = c["M_min"], c["x_M_min"]

    with _plot_lock, plt.rc_context(PLOT_STYLE):
        fig, (ax0, ax1, ax2) = plt.subplots(3, 1, figsize=(10, 10), sharex=True)
        try:
            # 1. Normal Force Diagram (NFD)
            ax0.plot(x, NFD, 'green', linewidth=2)
            ax0.fill_between(x, NFD, color='green', alpha=0.1)
            ax0.axhline(0, color='black', linewidth=1.2, linestyle='--')
            ax0.set_title('Normal Force Diagram (NFD) - Bidang Gaya Normal (+ Tarik / - Tekan)',
                          fontsize=11, fontweight='bold')
            ax0.set_ylabel('Gaya Normal', fontsize=10)
            ax0.grid(True, linestyle=':', alpha=0.6)
            if abs(Ra_x) > 1e-5:
                ax0.text(0.02 * L, Ra_x, f'N_A = {Ra_x:.2f}', color='green',
                         fontweight='bold', va='top' if Ra_x < 0 else 'bottom')

            # 2. Shear Force Diagram (SFD)
            ax1.plot(x, SFD, 'blue', linewidth=2)
            ax1.fill_between(x, SFD, color='blue', alpha=0.1)
            ax1.axhline(0, color='black', linewidth=1.2, linestyle='--')
            ax1.set_title('Shear Force Diagram (SFD) - Bidang Gaya Lintang',
                          fontsize=11, fontweight='bold')
            ax1.set_ylabel('Gaya Lintang', fontsize=10)
            ax1.grid(True, linestyle=':', alpha=0.6)
            ax1.text(0.02 * L, Ra_y, f'Ra_y = {Ra_y:.2f}', color='blue',
                     fontweight='bold', va='bottom')
            ax1.text(0.98 * L, -Rb_y, f'Rb_y = {Rb_y:.2f}', color='blue',
                     fontweight='bold', ha='right', va='top')

            # 3. Bending Moment Diagram (BMD)
            ax2.plot(x, BMD_plot, 'red', linewidth=2)
            ax2.fill_between(x, BMD_plot, color='red', alpha=0.1)
            ax2.axhline(0, color='black', linewidth=1.2, linestyle='--')
            ax2.set_title('Bending Moment Diagram (BMD) - Bidang Momen (Positif ke Bawah)',
                          fontsize=11, fontweight='bold')
            ax2.set_xlabel('Panjang Balok (m)', fontsize=10)
            ax2.set_ylabel('Momen', fontsize=10)
            ax2.grid(True, linestyle=':', alpha=0.6)

            if M_max > 1e-5:
                ax2.plot(x_M_max, -M_max, 'ro')
                ax2.text(x_M_max, -M_max, f' Mmax = {M_max:.2f}\n (x = {x_M_max:.2f} m)',
                         color='red', fontweight='bold', va='top',
                         bbox=dict(facecolor='white', alpha=0.7, edgecolor='none'))

            if M_min < -1e-5:
                ax2.plot(x_M_min, -M_min, 'darkred', marker='o')
                ax2.text(x_M_min, -M_min, f' Mmin = {M_min:.2f}\n (x = {x_M_min:.2f} m)',
                         color='darkred', fontweight='bold', va='bottom',
                         bbox=dict(facecolor='white', alpha=0.7, edgecolor='none'))

            y_ticks = ax2.get_yticks()
            ax2.set_yticks(y_ticks)
            ax2.set_yticklabels([f'{-tick:.1f}' for tick in y_ticks])

            fig.tight_layout()

            buf = io.BytesIO()
            fig.savefig(buf, format="png", dpi=PLOT_DPI, bbox_inches="tight")
        finally:
            plt.close(fig)  # always release the figure

    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


# =============================================================================
# FORMATTED OUTPUT (summary + step-by-step equations as LaTeX)
# =============================================================================
def f2(v):
    s = f"{float(v):.2f}"
    return "0.00" if s == "-0.00" else s


def f3(v):
    s = f"{float(v):.3f}"
    return "0.000" if s == "-0.000" else s


def p3(v):
    s = f3(v)
    return f"({s})" if s.startswith("-") else s


def tx(template, **values):
    """Fill @key@ placeholders (avoids brace-escaping inside LaTeX strings)."""
    for key, val in values.items():
        template = template.replace(f"@{key}@", str(val))
    return template


def build_summary(c):
    Ra_x = float(c["Ra_x"])
    note = "to the right" if Ra_x > 0 else "to the left" if Ra_x < 0 else ""
    items = [
        {"tex": r"R_{Ax}", "label": "Horizontal reaction, pin A", "value": f2(Ra_x), "unit": "kN", "note": note},
        {"tex": r"R_{Ay}", "label": "Vertical reaction, left support", "value": f2(c["Ra_y"]), "unit": "kN", "note": ""},
        {"tex": r"R_{By}", "label": "Vertical reaction, right support", "value": f2(c["Rb_y"]), "unit": "kN", "note": ""},
        {"tex": r"M_{max}", "label": "Maximum positive moment", "value": f2(c["M_max"]), "unit": "kN·m",
         "note": f"at x = {c['x_M_max']:.2f} m"},
    ]
    if c["M_min"] < -1e-5:
        items.append(
            {"tex": r"M_{min}", "label": "Maximum negative moment", "value": f2(c["M_min"]), "unit": "kN·m",
             "note": f"at x = {c['x_M_min']:.2f} m"}
        )
    return items


def build_steps(c):
    L = c["L"]
    pl, dl, pm = c["point_loads"], c["dist_detail"], c["point_moments"]
    steps = []

    # 1 -- horizontal equilibrium
    lines = [r"\Sigma F_x = 0:\quad R_{Ax} + \sum P_x = 0"]
    for i, (P, th, Px, Py, _) in enumerate(pl, 1):
        lines.append(tx(r"P_{x,@i@} = P_{@i@}\cos\theta_{@i@} = @P@\cos(@th@^\circ) = @v@@u@",
                        i=i, P=p3(P), th=f"{th:g}", v=f3(Px), u=KN))
        lines.append(tx(r"P_{y,@i@} = P_{@i@}\sin\theta_{@i@} = @P@\sin(@th@^\circ) = @v@@u@",
                        i=i, P=p3(P), th=f"{th:g}", v=f3(Py), u=KN))
    if pl:
        terms = " + ".join(p3(Px) for _, _, Px, _, _ in pl)
        lines.append(tx(r"R_{Ax} = -\sum P_x = -\left(@t@\right) = @v@@u@",
                        t=terms, v=f3(c["Ra_x"]), u=KN))
    else:
        lines.append(r"R_{Ax} = 0\quad(\text{no point loads})")
    steps.append({"title": "1 · Horizontal equilibrium", "lines": lines})

    # 2 -- partial distributed loads
    lines = []
    if dl:
        for i, d in enumerate(dl, 1):
            lines.append(tx(r"L_{q,@i@} = x_{e} - x_{s} = @xe@ - @xs@ = @v@@m@",
                            i=i, xe=f3(d["x_end"]), xs=f3(d["x_start"]), v=f3(d["L_q"]), m=M_UNIT))
            lines.append(tx(r"Q_{@i@} = q_{@i@}\,L_{q,@i@} = @q@ \times @Lq@ = @v@@u@",
                            i=i, q=p3(d["q"]), Lq=f3(d["L_q"]), v=f3(d["Q"]), u=KN))
            lines.append(tx(r"\bar{x}_{@i@} = x_{s} + \frac{L_{q,@i@}}{2} = @xs@ + \frac{@Lq@}{2} = @v@@m@",
                            i=i, xs=f3(d["x_start"]), Lq=f3(d["L_q"]), v=f3(d["x_c"]), m=M_UNIT))
        tb = " + ".join(tx(r"@Q@(@L@ - @xc@)", Q=p3(d["Q"]), L=f3(L), xc=f3(d["x_c"])) for d in dl)
        ta = " + ".join(tx(r"@Q@ \times @xc@", Q=p3(d["Q"]), xc=f3(d["x_c"])) for d in dl)
        lines.append(tx(r"Q_{tot} = \sum Q_i = @v@@u@", v=f3(c["total_Q"]), u=KN))
        lines.append(tx(r"M_{B,q} = \sum Q_i\,(L - \bar{x}_i) = @t@ = @v@@k@", t=tb, v=f3(c["M_B_q"]), k=KNM))
        lines.append(tx(r"M_{A,q} = \sum Q_i\,\bar{x}_i = @t@ = @v@@k@", t=ta, v=f3(c["M_A_q"]), k=KNM))
    else:
        lines.append(r"Q_{tot} = 0,\; M_{B,q} = 0,\; M_{A,q} = 0\quad(\text{no distributed loads})")
    steps.append({"title": "2 · Partial distributed loads (resultant and centroid)", "lines": lines})

    # 3 -- moments of point loads
    lines = []
    if pl:
        tb = " + ".join(tx(r"@Py@(@L@ - @x@)", Py=p3(Py), L=f3(L), x=f3(xP)) for _, _, _, Py, xP in pl)
        ta = " + ".join(tx(r"@Py@ \times @x@", Py=p3(Py), x=f3(xP)) for _, _, _, Py, xP in pl)
        lines.append(tx(r"M_{B,P} = \sum P_{y,i}\,(L - x_{P,i}) = @t@ = @v@@k@", t=tb, v=f3(c["M_B_P"]), k=KNM))
        lines.append(tx(r"M_{A,P} = \sum P_{y,i}\,x_{P,i} = @t@ = @v@@k@", t=ta, v=f3(c["M_A_P"]), k=KNM))
    else:
        lines.append(r"M_{B,P} = 0,\; M_{A,P} = 0\quad(\text{no point loads})")
    steps.append({"title": "3 · Moments of the point loads (vertical components)", "lines": lines})

    # 4 -- external moments
    if pm:
        terms = " + ".join(p3(M) for M, _ in pm)
        lines = [tx(r"M_{ext} = \sum M_i = @t@ = @v@@k@", t=terms, v=f3(c["M_ext"]), k=KNM)]
    else:
        lines = [r"M_{ext} = 0\quad(\text{no point moments})"]
    steps.append({"title": "4 · External point moments (clockwise positive)", "lines": lines})

    # 5 -- vertical reactions
    sum_Py = sum(Py for _, _, _, Py, _ in pl)
    check = c["Ra_y"] + c["Rb_y"] - c["total_Q"] - sum_Py
    lines = [
        r"\Sigma M_B = 0:\quad R_{Ay}L - M_{B,q} - M_{B,P} + M_{ext} = 0",
        tx(r"R_{Ay} = \dfrac{M_{B,q} + M_{B,P} - M_{ext}}{L} = \dfrac{@a@ + @b@ - @c@}{@L@} = @v@@u@",
           a=p3(c["M_B_q"]), b=p3(c["M_B_P"]), c=p3(c["M_ext"]), L=f3(L), v=f3(c["Ra_y"]), u=KN),
        r"\Sigma M_A = 0:\quad -R_{By}L + M_{A,q} + M_{A,P} + M_{ext} = 0",
        tx(r"R_{By} = \dfrac{M_{A,q} + M_{A,P} + M_{ext}}{L} = \dfrac{@a@ + @b@ + @c@}{@L@} = @v@@u@",
           a=p3(c["M_A_q"]), b=p3(c["M_A_P"]), c=p3(c["M_ext"]), L=f3(L), v=f3(c["Rb_y"]), u=KN),
        tx(r"\text{Check: } \Sigma F_y = R_{Ay} + R_{By} - Q_{tot} - \sum P_y = @a@ + @b@ - @c@ - @d@ = @r@",
           a=p3(c["Ra_y"]), b=p3(c["Rb_y"]), c=p3(c["total_Q"]), d=p3(sum_Py), r=f3(check)),
    ]
    steps.append({"title": "5 · Vertical reactions (moment equilibrium)", "lines": lines})

    # 6 -- internal forces
    lines = [
        r"N(x) = R_{Ax} + \sum_{x \geq x_P} P_x",
        r"V(x) = R_{Ay} - \sum Q_{active} - \sum_{x \geq x_P} P_y",
        r"M(x) = R_{Ay}\,x - \sum Q_{active}\,d_q - \sum_{x \geq x_P} P_y\,(x - x_P) + \sum_{x \geq x_M} M",
        r"\ell_{active} = \min(x, x_e) - x_s,\quad Q_{active} = q\,\ell_{active},\quad d_q = (x - x_s) - \tfrac{\ell_{active}}{2}\quad(x > x_s)",
        tx(r"M_{max} = @v@@k@\ \text{at}\ x = @x@\,\mathrm{m}", v=f3(c["M_max"]), k=KNM, x=f"{c['x_M_max']:.2f}"),
    ]
    if c["M_min"] < -1e-5:
        lines.append(tx(r"M_{min} = @v@@k@\ \text{at}\ x = @x@\,\mathrm{m}",
                        v=f3(c["M_min"]), k=KNM, x=f"{c['x_M_min']:.2f}"))
    steps.append({"title": "6 · Internal forces along the beam (left free body)", "lines": lines})

    return steps


def run_analysis(L, dist_loads, point_loads, point_moments):
    calc = compute_beam(L, dist_loads, point_loads, point_moments)
    return {
        "ok": True,
        "results": build_summary(calc),
        "steps": build_steps(calc),
        "plot": make_plot(calc),
    }


# =============================================================================
# ROUTES
# =============================================================================
@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.post("/calculate")
def calculate():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(ok=False, errors=["Request body must be a JSON object."]), 400

    L, dist_loads, point_loads, point_moments, errors = parse_inputs(payload)
    if errors:
        return jsonify(ok=False, errors=errors), 400

    try:
        return jsonify(run_analysis(L, dist_loads, point_loads, point_moments))
    except CalculationError as exc:
        return jsonify(ok=False, errors=[str(exc)]), 422
    except Exception:  # noqa: BLE001 - never leak internals to the client
        app.logger.exception("Calculation failed")
        return jsonify(ok=False, errors=["Internal calculation error."]), 500


@app.errorhandler(413)
def too_large(_err):
    return jsonify(ok=False, errors=["Request is too large."]), 413


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
