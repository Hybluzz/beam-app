# Simply Supported Beam Web App

A minimalist web interface for a Python engineering-mechanics calculator
(simply supported beam: reactions, NFD, SFD, BMD). All calculations and the
Matplotlib figure run on the Python/Flask backend; the browser only sends
inputs and displays results.

## Project structure

```
beam-app/
├── app.py              Flask backend: validation, mechanics, Matplotlib, JSON API
├── requirements.txt
├── netlify.toml        Netlify config (static frontend + proxy to the backend)
├── README.md
└── public/             Frontend (served by Flask locally, by Netlify in production)
    ├── index.html
    ├── styles.css
    └── script.js
```

## Run locally

Requirements: Python 3.10 or newer. KaTeX is loaded from a CDN; without
internet access the equations fall back to plain LaTeX text.

macOS / Linux:

```bash
cd beam-app
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Windows (PowerShell):

```powershell
cd beam-app
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Open <http://127.0.0.1:5000>.

Optional environment variables:

```bash
PORT=8000 python app.py          # different port (macOS/Linux)
FLASK_DEBUG=1 python app.py      # auto-reload while editing
```

On Windows PowerShell use `$env:PORT=8000; python app.py`.

## Deploy with Netlify

Netlify cannot run Python server code, so the app is split in two:

- **Netlify** hosts the static frontend in `public/`.
- **A Python host** (Render, Railway, Fly.io, PythonAnywhere, ...) runs the Flask backend.
- `netlify.toml` proxies `/calculate` from Netlify to the backend, so the
  browser only talks to your Netlify domain and no CORS setup is needed.

Order of steps:

1. Push this folder to a GitHub repository.
2. Deploy the backend on your Python host from that repo:
   - Build command: `pip install -r requirements.txt`
   - Start command: `gunicorn app:app`
   - Open the service URL and check that the app works. Copy the URL.
3. In `netlify.toml`, replace `YOUR-BACKEND-URL` with that host name
   (for example `https://my-beam-api.onrender.com/calculate`), then commit and push.
4. On Netlify: Add new site, Import from Git, select the repo.
   - Publish directory: `public`
   - Build command: leave empty
5. Open your `*.netlify.app` URL and press Calculate.

Drag-and-drop deploys do not read `netlify.toml`. In that case put a file
named `_redirects` inside `public/` containing:

```
/calculate  https://YOUR-BACKEND-URL/calculate  200!
```

Notes:

- Free Python hosts may put idle services to sleep, so the first request after
  a pause can be slow or fail. Retry once.
- If you do not need Netlify, deploying the whole app on the Python host
  works as is: the backend also serves `public/`.

## API

`POST /calculate` with a JSON body:

```json
{
  "L": 10,
  "dist_loads":    [{ "q": 10, "x_start": 0, "x_end": 4 }],
  "point_loads":   [{ "P": 20, "theta": 60, "x": 7 }],
  "point_moments": [{ "M": 10, "x": 5 }]
}
```

Example:

```bash
curl -s -X POST http://127.0.0.1:5000/calculate \
  -H "Content-Type: application/json" \
  -d '{"L":10,"dist_loads":[{"q":10,"x_start":0,"x_end":4}],"point_loads":[{"P":20,"theta":60,"x":7}],"point_moments":[{"M":10,"x":5}]}'
```

Success: `{"ok": true, "results": [...], "steps": [...], "plot": "data:image/png;base64,..."}`
Validation error: HTTP 400 with `{"ok": false, "errors": ["..."]}`.

## Input rules and sign conventions

| Input | Unit | Rule |
|---|---|---|
| L | m | > 0 |
| q (distributed load) | kN/m | + = downward; 0 <= x_start <= x_end <= L |
| P (point load) | kN | angle θ from +X axis, 0..180°, 90° = straight down |
| M (point moment) | kN·m | + = clockwise |
| positions | m | measured from the left support A, 0..L |

Up to 20 entries per load type. Bending moment is plotted positive downward.

## Troubleshooting

- **Port already in use:** run with another port, e.g. `PORT=8000 python app.py`.
- **Equations show as raw text:** the KaTeX CDN could not be reached; the numbers are still correct.
- **`ModuleNotFoundError`:** activate the virtual environment, then run `pip install -r requirements.txt` again.
- **Calculate fails on Netlify only:** check that `YOUR-BACKEND-URL` was replaced and that the backend is awake.
