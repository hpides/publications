"""Apply a publication submission from GitHub Actions or Pages CMS."""

import json
import os
import re
from pathlib import Path
from textwrap import dedent
from urllib.parse import urlsplit

import yaml

PUBLICATION_FIELDS = (
    "id", "title", "authors", "venue", "year", "type", "abstract", "doi", "bibtex", "artifacts",
)
INPUT_NAMES = {"id": "publication_id", "type": "publication_type"}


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


def parse_field(key, value):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text.")
    if key == "authors":
        return [single_line(name, "Author name", required=True) for name in value.split(";")]
    if key == "year":
        year = value.strip()
        if not re.fullmatch(r"[1-9][0-9]{3}", year):
            raise ValueError("Year must be a four-digit number.")
        return int(year)
    if key == "abstract":
        return "\n".join(line.strip() for line in value.splitlines()).strip()
    if key == "bibtex":
        return dedent("\n".join(value.splitlines()).expandtabs(4)).strip()
    if key == "artifacts":
        return parse_artifacts(value)
    labels = {"id": "Publication ID", "type": "Publication type", "doi": "DOI"}
    return single_line(value, labels.get(key, key.title()), required=key in ("id", "title", "type"))


def publication_from_inputs(inputs):
    return {
        key: parse_field(key, inputs.get(INPUT_NAMES.get(key, key), ""))
        for key in PUBLICATION_FIELDS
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


def render_field(key, value):
    if key == "authors":
        return ["    authors:", *(f"      - {quoted(name)}" for name in value)]
    if key == "artifacts" and value:
        return ["    artifacts:", *(f"      {quoted(label)}: {quoted(url)}" for label, url in value.items())]
    if key in ("abstract", "bibtex"):
        return block_field(key, ">-" if key == "abstract" else "|-", value)
    return [f"    {key}: {quoted(value)}"]


def render_publication(publication):
    return "\n".join([
        f'  - id: {quoted(publication["id"])}',
        *(line for key in PUBLICATION_FIELDS[1:] for line in render_field(key, publication[key])),
    ]) + "\n"


def read_archive(source):
    document = yaml.safe_load(source)
    if not isinstance(document, dict) or not isinstance(document.get("publications"), list):
        raise ValueError("The YAML file must contain a top-level publications list.")
    return document


def append_publication(path, publication):
    original = path.read_bytes()
    document = read_archive(original)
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


def edit_publication(path, publication_id, key, value):
    source = path.read_bytes().decode()
    document = read_archive(source)
    entries = document["publications"]
    matches = [i for i, entry in enumerate(entries) if str(entry["id"]).strip() == publication_id]
    if len(matches) != 1:
        raise ValueError(f"Expected one publication with ID {publication_id}, found {len(matches)}.")
    index = matches[0]
    newline = "\r\n" if "\r\n" in source else "\n"
    field_text = newline.join(render_field(key, value))
    saved_value = yaml.safe_load(field_text)[key]
    if entries[index].get(key) == saved_value:
        return

    # PyYAML's source marks let us replace just the edited field.
    archive = yaml.compose(source, Loader=yaml.SafeLoader)
    fields = next(node.value[index].value for name, node in archive.value if name.value == "publications")
    first_property = fields[1][0].start_mark
    start = end = first_property.index - first_property.column
    replacement = field_text + newline
    for name, node in fields:
        if name.value != key:
            continue
        start = name.start_mark.index - name.start_mark.column
        mark = node.end_mark
        if (isinstance(node, yaml.ScalarNode) and node.style not in ("|", ">")) or getattr(node, "flow_style", False):
            end = mark.index
            replacement = field_text
        else:
            end = mark.index if mark.index == len(source) else mark.index - mark.column
            blank_lines = re.search(r"(?:^[ \t]*\r?\n)+\Z", source[start:end], re.MULTILINE)
            replacement = field_text + newline + (blank_lines[0] if blank_lines else "")
        break

    updated = source[:start] + replacement + source[end:]
    entries[index][key] = saved_value
    if read_archive(updated) != document:
        raise ValueError("Updating the publication would change other YAML data.")
    path.write_bytes(updated.encode())


def apply_submission(path, inputs):
    action = "add-publication"
    if "payload" in inputs:
        payload = json.loads(inputs["payload"])
        if (
            not isinstance(payload, dict) or payload.get("source") != "pages-cms"
            or not isinstance(payload.get("inputs"), dict) or not isinstance(payload.get("action"), dict)
        ):
            raise ValueError("Expected a Pages CMS action payload.")
        action = payload["action"].get("name")
        inputs = payload["inputs"]
    if action == "add-publication":
        publication = publication_from_inputs(inputs)
        append_publication(path, publication)
        return f'Add publication: {publication["id"]}'
    if action == "edit-publication":
        publication_id = parse_field("id", inputs.get("publication_id"))
        key = inputs.get("field")
        if key not in PUBLICATION_FIELDS[1:]:
            raise ValueError("Select a publication field to update.")
        edit_publication(path, publication_id, key, parse_field(key, inputs.get("value")))
        return f"Edit publication: {publication_id} ({key})"
    raise ValueError("Unknown Pages CMS publication action.")


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    try:
        print(apply_submission(Path("publications.yaml"), event["inputs"]))
    except (ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"Could not save publication. {error}") from None


if __name__ == "__main__":
    main()
