#!/usr/bin/env python3
"""Add new publications from the ORCID record to _bibliography/papers.bib.

Existing BibTeX entries are preserved verbatim, including manual annotations such
as corresponding-author '*' markers and firstauthor fields for co-first authors.
The ORCID public API supplies the work list; Crossref supplies metadata only for
DOIs that are not already present in papers.bib. If any new DOI cannot be resolved,
the script exits without writing so a partial list is never committed.
"""

import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

ORCID_ID = "0000-0002-9962-3691"
ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "_bibliography" / "papers.bib"
USER_AGENT = "qusichao-website/1.0 (mailto:qsc4977@gmail.com)"
HEADER = (
    "% Managed by bin/update_publications.py from ORCID "
    f"{ORCID_ID} and Crossref. Do not edit generated entries by hand.\n"
    "% Existing entries are preserved; only newly published DOIs are appended.\n"
    "% Manual co-first/corresponding markers are kept as-is.\n\n"
)


def normalize_doi(value):
    value = value.strip().lower()
    for prefix in ("https://doi.org/", "http://dx.doi.org/", "doi:"):
        if value.startswith(prefix):
            value = value[len(prefix):]
    return value


def existing_state():
    """Return (raw text, DOIs and citation keys already in papers.bib)."""
    if not OUTPUT.exists():
        return "", set(), set()
    text = OUTPUT.read_text(encoding="utf-8")
    dois = {normalize_doi(m.group(1)) for m in re.finditer(r"doi\s*=\s*\{([^}]+)\}", text, re.I)}
    keys = {m.group(1) for m in re.finditer(r"@\w+\s*\{\s*([^,\s]+)\s*,", text)}
    return text, dois, keys


def fetch_json(url):
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def journal_article_dois():
    data = fetch_json(f"https://pub.orcid.org/v3.0/{ORCID_ID}/works")
    dois = set()
    for group in data.get("group", []):
        summary = group["work-summary"][0]
        if summary.get("type") != "journal-article":
            continue
        for ext in (group.get("external-ids") or {}).get("external-id", []):
            if ext.get("external-id-type") == "doi":
                dois.add(ext["external-id-value"].lower())
                break
    return sorted(dois)


def strip_markup(text):
    return re.sub(r"<[^>]+>", "", text).strip()


def bib_escape(text):
    return re.sub(r"([&%$#_])", r"\\\1", text)


def ascii_slug(text):
    normalized = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^a-z0-9]", "", normalized.encode("ascii", "ignore").decode().lower())


def year_of(message):
    for key in ("published-print", "published-online", "published", "issued"):
        parts = (message.get(key) or {}).get("date-parts", [[None]])[0]
        if parts and parts[0]:
            return str(parts[0])
    return "n.d."


def author_field(authors):
    names = []
    for author in authors:
        if "family" in author:
            given = author.get("given", "")
            names.append(f"{author['family']}, {given}".rstrip(", "))
        elif "name" in author:
            names.append("{" + author["name"] + "}")
    return " and ".join(names)


def build_entry(message, used_keys):
    authors = message.get("author", [])
    year = year_of(message)
    title = strip_markup((message.get("title") or [message["DOI"]])[0])
    journal = (message.get("container-title") or message.get("short-container-title") or [""])[0]

    first_family = authors[0].get("family", authors[0].get("name", "paper")) if authors else "paper"
    first_word = ascii_slug(title.split()[0]) if title.split() else "paper"
    base_key = f"{ascii_slug(first_family) or 'paper'}{year}{first_word}"
    key, suffix = base_key, 2
    while key in used_keys:
        key = f"{base_key}{suffix}"
        suffix += 1
    used_keys.add(key)

    fields = [
        ("title", "{" + bib_escape(title) + "}"),
        ("author", author_field(authors)),
        ("journal", bib_escape(journal)),
        ("year", year),
        ("volume", message.get("volume", "")),
        ("number", message.get("issue", "")),
        ("pages", (message.get("page") or "").replace("-", "--")),
        ("doi", message["DOI"]),
    ]
    body = ",\n".join(f"  {name}={{{value}}}" for name, value in fields if value)
    text = f"@article{{{key},\n{body}\n}}\n"
    return year, title, text, lead_flag(text)


def lead_flag(entry_text):
    """1 if Sichao Qu is first, co-first (firstauthor field) or corresponding (*), else 0."""
    author = re.search(r"author=\{(.*?)\},\n", entry_text, re.S)
    firstauthor = re.search(r"firstauthor=\{(.*?)\}", entry_text)
    author = author.group(1) if author else ""
    firstauthor = firstauthor.group(1) if firstauthor else ""
    is_first = re.match(r"\s*Qu\b", author) is not None
    is_corr = re.search(r"\bQu\*", author) is not None
    is_cofirst = "Sichao Qu" in firstauthor
    return int(is_first or is_corr or is_cofirst)


def entry_year(entry_text):
    match = re.search(r"year=\{(\d+)\}", entry_text)
    return int(match.group(1)) if match else 0


def reorder_bib(text):
    """Sort all entries: newest year first; within a year, Qu-led/co-first/corresponding first.
    Entries with the same (year, flag) keep their existing relative order."""
    first_entry = re.search(r"^@", text, re.M)
    if not first_entry:
        return text
    preamble, body = text[:first_entry.start()], text[first_entry.start():]
    entries = [e.strip("\n") for e in re.split(r"\n(?=@)", body) if e.strip()]
    entries.sort(key=lambda e: (-entry_year(e), -lead_flag(e)))
    return preamble + "\n\n".join(entries) + "\n"


def main():
    dois = journal_article_dois()
    if not dois:
        print("No journal articles with DOIs found on ORCID; nothing written.", file=sys.stderr)
        return 1

    existing_text, existing_dois, used_keys = existing_state()
    new_dois = [doi for doi in dois if normalize_doi(doi) not in existing_dois]
    if not new_dois:
        print("No new publications; papers.bib left unchanged.")
        return 0

    entries, failed = [], []
    for doi in new_dois:
        try:
            url = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="/")
            message = fetch_json(url)["message"]
        except Exception as error:
            failed.append((doi, str(error)))
            continue
        entries.append(build_entry(message, used_keys))

    if failed:
        for doi, error in failed:
            print(f"Failed to resolve {doi}: {error}", file=sys.stderr)
        print("Aborted without writing papers.bib.", file=sys.stderr)
        return 1

    new_texts = [item[2] for item in entries]
    if existing_text:
        combined = existing_text.rstrip("\n") + "\n\n" + "\n".join(new_texts)
    else:
        combined = HEADER + "\n".join(new_texts)
    # Ordering rule applied to the whole list (existing + new), so the rule always holds.
    OUTPUT.write_text(reorder_bib(combined), encoding="utf-8")
    print(f"Appended {len(entries)} new entries to {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
