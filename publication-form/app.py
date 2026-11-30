"""GitHub-authenticated publication form for hpides/publications."""

import base64
import hashlib
import hmac
import json
import os
import re
import runpy
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for

REPOSITORY = "hpides/publications"
WORKFLOW = "add-publication.yml"
WORKFLOW_URL = f"https://github.com/{REPOSITORY}/actions/workflows/{WORKFLOW}"
API_VERSION = "2026-03-10"
SESSION_SECONDS = 4 * 60 * 60
INPUTS = (
    "publication_id", "title", "authors", "venue", "year", "publication_type",
    "abstract", "doi", "bibtex",
)


class GitHubError(Exception):
    pass


class ExpiredSignIn(GitHubError):
    pass


def github_request(method, url, *, headers, **kwargs):
    try:
        return requests.request(
            method, url, headers=headers, timeout=(3, 10), allow_redirects=False, **kwargs
        )
    except requests.RequestException as error:
        raise GitHubError("GitHub could not be reached.") from error


def github_json(response):
    try:
        data = response.json()
    except ValueError as error:
        raise GitHubError("GitHub returned an unexpected response.") from error
    if not isinstance(data, dict):
        raise GitHubError("GitHub returned an unexpected response.")
    return data


def github_api(method, path, token, **kwargs):
    response = github_request(
        method, f"https://api.github.com{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
        },
        **kwargs,
    )
    if response.status_code == 401:
        raise ExpiredSignIn("Please sign in to GitHub again.")
    return response


def can_write(installation_id, token):
    page = 1
    while True:
        response = github_api(
            "GET", f"/user/installations/{installation_id}/repositories", token,
            params={"per_page": 100, "page": page},
        )
        if response.status_code in (403, 404):
            return False
        if response.status_code != 200:
            raise GitHubError("GitHub could not verify repository access.")
        for repo in github_json(response)["repositories"]:
            if repo["full_name"].casefold() == REPOSITORY:
                return repo.get("permissions", {}).get("push") is True
        if "next" not in response.links:
            return False
        page += 1


def create_app():
    app = Flask(__name__)
    origin = os.environ["PUBLICATION_FORM_URL"].rstrip("/")
    host = urlsplit(origin)
    loopback = host.hostname in ("localhost", "127.0.0.1", "::1")
    if (
        not host.hostname or host.username is not None or host.path or host.query or host.fragment
        or (host.scheme != "https" and not (host.scheme == "http" and loopback))
    ):
        raise ValueError("PUBLICATION_FORM_URL must be an HTTPS origin or a loopback HTTP origin.")
    secret = os.environ["PUBLICATION_FORM_SECRET"]
    if len(secret) < 32:
        raise ValueError("PUBLICATION_FORM_SECRET must contain at least 32 characters.")
    client_id = os.environ["PUBLICATION_GITHUB_CLIENT_ID"]
    client_secret = os.environ["PUBLICATION_GITHUB_CLIENT_SECRET"]
    installation_id = int(os.environ["PUBLICATION_GITHUB_INSTALLATION_ID"])
    callback_url = f"{origin}/auth/callback"
    app.config.update(
        SECRET_KEY=secret,
        TRUSTED_HOSTS=[host.hostname],
        SESSION_COOKIE_NAME="hpides_publication_session",
        SESSION_COOKIE_SECURE=host.scheme == "https",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=262_144,
        PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_SECONDS),
        SESSION_REFRESH_EACH_REQUEST=False,
    )

    database = Path(os.environ.get(
        "PUBLICATION_FORM_SESSION_DB", str(Path(app.instance_path) / "sessions.sqlite3")
    ))
    database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(database, os.O_RDWR | os.O_CREAT, 0o600))

    @contextmanager
    def session_db():
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.row_factory = sqlite3.Row
            yield connection

    with session_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, access_token TEXT NOT NULL,
                login TEXT NOT NULL, expires_at INTEGER NOT NULL
            )
        """)

    script = Path(app.root_path).parent / ".github/scripts/append_publication.py"
    validate_inputs = runpy.run_path(str(script))["publication_from_inputs"]

    def active_login():
        with session_db() as db:
            return db.execute(
                "SELECT access_token, login FROM sessions WHERE id = ? AND expires_at > ?",
                (session.get("id"), int(time.time())),
            ).fetchone()

    def end_session():
        with session_db() as db:
            db.execute("DELETE FROM sessions WHERE id = ?", (session.get("id"),))
        session.clear()

    def page(*, login=None, allowed=False, values=None, artifacts=None, error=None, status=200):
        return render_template(
            "index.html", login=login, allowed=allowed, values=values or {},
            artifacts=artifacts or [("", "")], error=error, workflow_url=WORKFLOW_URL,
        ), status

    def require_csrf():
        expected = session.get("csrf")
        submitted = request.form.get("csrf", "")
        if not expected or not hmac.compare_digest(expected.encode(), submitted.encode()):
            abort(400, "This form has expired. Reload the page and try again.")

    @app.after_request
    def secure_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.get("/")
    def index():
        user = active_login()
        if not user:
            return page()
        try:
            allowed = can_write(installation_id, user["access_token"])
        except ExpiredSignIn as error:
            end_session()
            return page(error=str(error), status=401)
        except GitHubError as error:
            return page(login=user["login"], error=str(error), status=502)
        return page(login=user["login"], allowed=allowed, status=200 if allowed else 403)

    @app.get("/sign-in")
    def sign_in():
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).decode().rstrip("=")
        state = secrets.token_urlsafe(32)
        session["oauth"] = {
            "state": state, "verifier": verifier, "expires_at": int(time.time()) + 600
        }
        query = urlencode({
            "client_id": client_id,
            "redirect_uri": callback_url,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        return redirect(f"https://github.com/login/oauth/authorize?{query}")

    @app.get("/auth/callback")
    def callback():
        oauth = session.pop("oauth", None)
        state = request.args.get("state", "").encode()
        code = request.args.get("code")
        if (
            not oauth or oauth["expires_at"] <= time.time()
            or not hmac.compare_digest(oauth["state"].encode(), state) or not code
        ):
            return page(error="GitHub sign-in was cancelled or expired. Try signing in again.", status=400)

        try:
            response = github_request(
                "POST", "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                data={
                    "client_id": client_id, "client_secret": client_secret, "code": code,
                    "redirect_uri": callback_url, "code_verifier": oauth["verifier"],
                },
            )
            token_data = github_json(response)
            token = token_data.get("access_token")
            if response.status_code != 200 or not token:
                raise GitHubError("GitHub sign-in failed. Try signing in again.")
            response = github_api("GET", "/user", token)
            if response.status_code != 200:
                raise GitHubError("GitHub could not identify the signed-in account.")
            login = github_json(response)["login"]
        except GitHubError as error:
            return page(error=str(error), status=502)

        end_session()
        session_id = secrets.token_urlsafe(32)
        now = int(time.time())
        lifetime = min(int(token_data.get("expires_in", SESSION_SECONDS)), SESSION_SECONDS)
        with session_db() as db:
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (session_id, token, login, now + lifetime))
        session.update(id=session_id, csrf=secrets.token_urlsafe(32))
        session.permanent = True
        return redirect(url_for("index"), code=303)

    @app.post("/sign-out")
    def sign_out():
        require_csrf()
        end_session()
        return redirect(url_for("index"), code=303)

    @app.post("/submit")
    def submit():
        user = active_login()
        if not user:
            return page(error="Sign in with GitHub to submit a publication.", status=401)
        require_csrf()
        try:
            if not can_write(installation_id, user["access_token"]):
                return page(login=user["login"], status=403)
        except ExpiredSignIn as error:
            end_session()
            return page(error=str(error), status=401)
        except GitHubError as error:
            return page(login=user["login"], error=str(error), status=502)

        values = {key: request.form.get(key, "") for key in INPUTS}
        labels = request.form.getlist("artifact_label")
        urls = request.form.getlist("artifact_url")
        artifacts = list(zip(labels, urls))
        try:
            if len(labels) != len(urls) or any(re.search(r"[\r\n]", value) for value in labels + urls):
                raise ValueError("Enter each artifact name and URL on a single line.")
            if any("=" in label or re.search(r"\s\|\s", label) for label, _ in artifacts):
                raise ValueError("Artifact names cannot contain an equals sign or a spaced pipe.")
            inputs = {
                **values,
                "artifacts": "\n".join(
                    f"{label.strip()}={url.strip()}" for label, url in artifacts
                    if label.strip() or url.strip()
                ),
            }
            validate_inputs(inputs)
            if len(json.dumps(inputs, ensure_ascii=False).encode()) > 65_535:
                raise ValueError("The encoded submission must be 65,535 bytes or less.")
        except ValueError as error:
            return page(login=user["login"], allowed=True, values=values,
                        artifacts=artifacts, error=str(error), status=422)

        try:
            response = github_api(
                "POST", f"/repos/{REPOSITORY}/actions/workflows/{WORKFLOW}/dispatches",
                user["access_token"], json={"ref": "main", "inputs": inputs},
            )
            if response.status_code == 200:
                run_id = github_json(response)["workflow_run_id"]
                run_url = f"https://github.com/{REPOSITORY}/actions/runs/{int(run_id)}"
            elif response.status_code == 204:
                run_url = WORKFLOW_URL
            elif response.status_code in (403, 404):
                raise GitHubError("GitHub could not start the workflow. Check the App permissions and workflow installation.")
            else:
                raise GitHubError("GitHub did not accept the submission. Check the workflow before retrying.")
        except ExpiredSignIn as error:
            end_session()
            return page(error=str(error), status=401)
        except GitHubError as error:
            return page(login=user["login"], allowed=True, values=values,
                        artifacts=artifacts, error=str(error), status=502)

        flash(run_url, "workflow_run")
        return redirect(url_for("index"), code=303)

    return app
