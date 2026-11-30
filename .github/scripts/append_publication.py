"""Append a publication submitted through the Add publication workflow."""

import json
import os
import re
from pathlib import Path
from textwrap import dedent
from urllib.parse import urlsplit

import yaml


def single_line(value, label, *, required=False):
    value = value.strip()
    if required and not value:
        raise ValueError(f"{label} is required.")
    if re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError(f"{label} must be a single line.")
    return value


def parse_artifacts(value):
    artifacts = {}
    for item in re.split(r"\s+\|\s+|\n", value):
        if not item.strip():
            continue
        label, separator, url = item.partition("=")
        label = single_line(label, "Artifact label", required=True)
        url = single_line(url, "Artifact URL", required=True)
        try:
            parsed = urlsplit(url)
            valid_url = parsed.scheme in {"http", "https"} and parsed.hostname
        except ValueError:
            valid_url = False
        if not separator or not valid_url or any(char.isspace() for char in url):
            raise ValueError("Use Label=https://... for each artifact link.")
        if label in artifacts:
            raise ValueError(f"Duplicate artifact label: {label}")
        artifacts[label] = url
    return artifacts


def publication_from_inputs(inputs):
    field = inputs.get
    authors = [
        single_line(author, "Author name", required=True)
        for author in field("authors", "").split(";")
    ]
    year = field("year", "").strip()
    if not re.fullmatch(r"[1-9][0-9]{3}", year):
        raise ValueError("Year must be a four-digit number.")

    return {
        "id": single_line(field("publication_id", ""), "Publication ID", required=True),
        "title": single_line(field("title", ""), "Title", required=True),
        "authors": authors,
        "venue": single_line(field("venue", ""), "Venue"),
        "year": int(year),
        "type": single_line(field("publication_type", ""), "Publication type", required=True),
        "abstract": "\n".join(line.strip() for line in field("abstract", "").splitlines()).strip(),
        "doi": single_line(field("doi", ""), "DOI"),
        "bibtex": dedent("\n".join(field("bibtex", "").splitlines()).expandtabs(4)).strip(),
        "artifacts": parse_artifacts(field("artifacts", "")),
    }


def quoted(value):
    # The website reads double-quoted YAML values as JSON strings.
    return json.dumps(value, ensure_ascii=False)


def block_field(key, indicator, value):
    if not value:
        return [f'    {key}: ""']
    return [
        f"    {key}: {indicator}",
        *(f"      {line}" if line.strip() else "" for line in value.split("\n")),
    ]


def render_publication(publication):
    artifacts = publication["artifacts"]
    return "\n".join([
        f'  - id: {quoted(publication["id"])}',
        f'    title: {quoted(publication["title"])}',
        "    authors:",
        *(f"      - {quoted(author)}" for author in publication["authors"]),
        f'    venue: {quoted(publication["venue"])}',
        f'    year: {publication["year"]}',
        f'    type: {quoted(publication["type"])}',
        *block_field("abstract", ">-", publication["abstract"]),
        f'    doi: {quoted(publication["doi"])}',
        *block_field("bibtex", "|-", publication["bibtex"]),
        "    artifacts:" if artifacts else "    artifacts: {}",
        *(f"      {quoted(label)}: {quoted(url)}" for label, url in artifacts.items()),
    ]) + "\n"


def append_publication(path, publication):
    original = path.read_bytes()
    document = yaml.safe_load(original)
    if not isinstance(document, dict) or not isinstance(document.get("publications"), list):
        raise ValueError("The YAML file must contain a top-level publications list.")
    entries = document["publications"]
    if any(str(entry["id"]).strip() == publication["id"] for entry in entries):
        raise ValueError(f'Publication ID already exists: {publication["id"]}')

    newline = b"\r\n" if b"\r\n" in original else b"\n"
    separator = b"" if original.endswith(newline * 2) else newline
    if not original.endswith(newline):
        separator += newline
    block = render_publication(publication).encode().replace(b"\n", newline)
    updated = original + separator + block

    parsed = yaml.safe_load(updated)
    new_entries = parsed["publications"]
    if new_entries[-1]["id"] != publication["id"] or {
        **parsed, "publications": new_entries[:-1]
    } != document:
        raise ValueError("Appending the publication would change existing YAML data.")
    path.write_bytes(updated)


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    try:
        publication = publication_from_inputs(event["inputs"])
        append_publication(Path("publications.yaml"), publication)
    except (ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"Could not add publication. {error}") from None

    print(f'Add publication: {publication["id"]}')


if __name__ == "__main__":
    main()
