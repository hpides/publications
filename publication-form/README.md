# DES publication form

This is a standalone web page for `hpides/publications`. It shows the form after GitHub sign-in and rechecks repository write access when the contributor submits. The existing **Add publication** workflow validates the submitted data and commits it to `main`. The page links to the workflow run so the contributor can check the result.

## Set up the GitHub App

1. Make sure [.github/workflows/add-publication.yml](../.github/workflows/add-publication.yml) and its Python helper are on `main`, and that `publications.yaml` is valid.
2. Register a GitHub App owned by the `hpides` organization. Set the homepage URL to where the form will be served. Set the callback URL to that origin plus `/auth/callback`, for example `https://publications-form.example.org/auth/callback`. For local testing, also register `http://127.0.0.1:8000/auth/callback` or use a separate test app. Select **Only on this account** for installation and clear **Active** under Webhook. [Registering a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app)
3. Under **Repository permissions**, grant **Actions → Read and write**. GitHub includes **Metadata → Read-only**. Install the App on **Only select repositories** and select `publications`. Open the installation settings to find the numeric installation ID at the end of the URL. Copy the App's **Client ID** and generate a **Client secret** in the App settings. [GitHub App permissions](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app)

## Run the page

Deploy the complete repository checkout so the web app can use the workflow's validation script. From the `publication-form` folder, install the dependencies with Python 3.10 or newer.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Set these environment variables in the hosting platform or process manager. Use the local origin shown above for local testing.

| Variable | Value |
| --- | --- |
| `PUBLICATION_FORM_URL` | HTTPS origin serving the form, including any port. For a local test use `http://127.0.0.1:8000`. |
| `PUBLICATION_FORM_SECRET` | A random secret for signing session cookies. Generate it with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`. |
| `PUBLICATION_GITHUB_CLIENT_ID` | Client ID from the GitHub App settings. |
| `PUBLICATION_GITHUB_CLIENT_SECRET` | Client secret from the GitHub App settings. Store it in the host's secret manager. |
| `PUBLICATION_GITHUB_INSTALLATION_ID` | Numeric ID of the GitHub App installation on `hpides`. |
| `PUBLICATION_FORM_SESSION_DB` | Optional path to a private, writable SQLite file on the host. Defaults to `instance/sessions.sqlite3`. |

Run locally with `.venv/bin/flask --app app run --port 8000`.

On a Linux host, run the application behind an HTTPS reverse proxy that forwards the original `Host` header. Run Gunicorn from the `publication-form` folder.

```bash
.venv/bin/gunicorn --bind 127.0.0.1:8000 'app:create_app()'
```

Use a single host with a private session database shared by its workers. GitHub user tokens are stored in that database and expire from the form session after four hours or at token expiration, whichever comes first. The browser receives an opaque session ID in a signed cookie.

Edit [the HTML template](templates/index.html) and [the stylesheet](static/form.css) to change the presentation. The current form accepts multiline Abstract and BibTeX, a bare DOI or publisher URL, custom publication types, and repeatable artifact links.
