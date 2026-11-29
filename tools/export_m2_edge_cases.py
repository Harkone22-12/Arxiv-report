"""Count the LaTeX edge cases of the corpus and the completeness of the BibTeX rows, for chapter 3 of Milestone 2.

Usage (from the report repository, on Colab or on a machine with a copy of the project folder):

    python tools/export_m2_edge_cases.py <project folder> [--out data] [--limit N] [--workers 16]

`<project folder>` is `MyDrive/arxiv-project` (the folder of `src/15_run_parsing.ipynb`). Only these files are
read, and nothing in the project folder is modified:

    data/raw/<id>/vN/*.tex      the sources kept by Milestone 1
    data/parsed/<id>.json       the parser output (versions with their reference source, BibTeX rows)

Written to `--out` (default `data/` of the report):

    m2_edge_cases.csv   one row per version with LaTeX: files, inclusions, macro definitions, line ends,
                        math forms and bibliography markers, counted in the raw source (comments removed)
    m2_bib_fields.csv   one row per (reference source, field): BibTeX rows and how many have the field

Papers are read by `--workers` threads (the time goes into reading files from Drive). Every finished paper is
appended to `<out>/m2_edge_checkpoint.jsonl`: after an interruption, run the same command again and only the
papers that are not in that file are read. On Colab, give an `--out` on Drive.

The counts are made on the raw `.tex` files of the version, not inside the parser: they say how often the
parser met each case, not how it resolved it.
"""

import argparse
import csv
import json
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

COMMENT = re.compile(r"(?<!\\)%.*")
PATTERNS = {
    # inclusions followed by the parser (chapter 2.1)
    "n_include": re.compile(r"\\(?:input|include|subfile|import|subimport|inputfrom|includefrom)\b"),
    # macro definitions expanded by expand_macros (chapter 2.2)
    "n_macro_defs": re.compile(r"\\(?:newcommand|renewcommand|providecommand|DeclareMathOperator|def\\)"),
    # math forms unified by normalize_math (chapter 2.2)
    "n_display_dollars": re.compile(r"\$\$"),
    "n_display_brackets": re.compile(r"\\\["),
    "n_inline_parens": re.compile(r"\\\("),
    "n_starred_env": re.compile(r"\\begin\{(?:equation|align|gather|multline)\*\}"),
    "n_eqnarray": re.compile(r"\\begin\{eqnarray\*?\}"),
    # bibliography written in the .tex (chapter 2.3)
    "n_bibitem": re.compile(r"\\bibitem\b"),
    "n_bibitem_revtex": re.compile(r"\\BibitemOpen\b"),
}
EDGE_FIELDS = (["arxiv_id", "version", "n_tex", "n_bib", "multi_file", "n_cr_only_files", "n_crlf_files"]
               + list(PATTERNS))
BIB_FIELDS = ["title", "authors", "year", "doi", "journal", "url"]


def read_text(path):
    data = path.read_bytes()
    for encoding in ("utf-8", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def version_row(arxiv_id, version, vdir):
    """The counts of one version folder, or None when it has no .tex file (empty_source)."""
    tex = sorted(p for p in vdir.rglob("*") if p.is_file() and p.suffix.lower() == ".tex")
    if not tex:
        return None
    row = {"arxiv_id": arxiv_id, "version": version, "n_tex": len(tex),
           "n_bib": sum(1 for p in vdir.rglob("*.bib") if p.is_file()),
           "multi_file": int(len(tex) > 1), "n_cr_only_files": 0, "n_crlf_files": 0}
    row.update({name: 0 for name in PATTERNS})
    for path in tex:
        text = read_text(path)
        if "\r" in text and "\n" not in text:
            row["n_cr_only_files"] += 1
            text = text.replace("\r", "\n")
        elif "\r\n" in text:
            row["n_crlf_files"] += 1
        text = "\n".join(COMMENT.sub("", line) for line in text.splitlines())
        for name, pattern in PATTERNS.items():
            row[name] += len(pattern.findall(text))
    return row


def filled(value):
    if value is None:
        return False
    if isinstance(value, (list, str)):
        return len(value) > 0
    return True


def read_paper(folder, parsed):
    """Everything counted for one paper: {"folder", "rows": [version rows], "source", "bib": {field: count}}."""
    doc_path = parsed / f"{folder.name}.json"
    doc = json.loads(doc_path.read_text(encoding="utf-8")) if doc_path.is_file() else None
    arxiv_id = doc["arxiv_id"] if doc else folder.name.replace("-", ".", 1)
    rows = []
    for vdir in sorted(folder.glob("v*")):
        if vdir.is_dir() and vdir.name[1:].isdigit():
            row = version_row(arxiv_id, int(vdir.name[1:]), vdir)
            if row:
                rows.append(row)
    result = {"folder": folder.name, "rows": rows, "source": "none", "bib": {}}
    if doc:
        # The BibTeX rows of a paper are unified over its versions: label them with the source of its latest
        # parsed version. parsed.json stores `bibtex` by column: {column: [values]}.
        ok = sorted((v for v in doc.get("versions", []) if v.get("status") == "ok"), key=lambda v: v["version"])
        if ok:
            result["source"] = ok[-1].get("bib_source") or "none"
        table = doc.get("bibtex") or {}
        n = len(table.get("citation_key", []))
        if n:
            result["bib"] = {"rows": n, **{f: sum(map(filled, table.get(f, []))) for f in BIB_FIELDS}}
    return result


def load_checkpoint(path):
    """{folder: record} of the papers already read. A line torn by a disconnection is ignored."""
    done = {}
    if path.is_file():
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                    done[record["folder"]] = record
                except (ValueError, KeyError, TypeError):
                    continue
    return done


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("project", type=Path)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "data")
    parser.add_argument("--limit", type=int, default=None, help="only the first N papers (for a test)")
    parser.add_argument("--workers", type=int, default=16, help="threads reading files")
    args = parser.parse_args()

    raw, parsed = args.project / "data" / "raw", args.project / "data" / "parsed"
    if not raw.is_dir() or not parsed.is_dir():
        sys.exit(f"{raw} or {parsed} is missing: give the folder that holds data/raw and data/parsed")
    # paper folders are named like 2603-21809; anything else in data/raw is not a paper
    papers = sorted(p for p in raw.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{4,5}", p.name))[: args.limit]
    args.out.mkdir(parents=True, exist_ok=True)
    checkpoint = args.out / "m2_edge_checkpoint.jsonl"
    done = load_checkpoint(checkpoint)
    todo = [p for p in papers if p.name not in done]
    print(f"{len(papers):,} papers, {len(papers) - len(todo):,} already in the checkpoint, {len(todo):,} to read",
          flush=True)
    if checkpoint.is_file():
        data = checkpoint.read_bytes()
        if data and not data.endswith(b"\n"):   # end a torn last line, so the next record starts on its own line
            with open(checkpoint, "ab") as handle:
                handle.write(b"\n")

    failed, start = [], time.time()
    with open(checkpoint, "a", encoding="utf-8") as handle, ThreadPoolExecutor(args.workers) as pool:
        futures = {pool.submit(read_paper, folder, parsed): folder for folder in todo}
        for i, future in enumerate(as_completed(futures), start=1):
            try:
                record = future.result()
            except Exception as err:   # one unreadable paper must not stop the run
                failed.append((futures[future].name, f"{type(err).__name__}: {err}"))
            else:
                done[record["folder"]] = record
                handle.write(json.dumps(record) + "\n")
                handle.flush()
            if i % 200 == 0 or i == len(todo):
                spent = time.time() - start
                print(f"{i:,} / {len(todo):,} papers, {spent / 60:.1f} min, about "
                      f"{spent / i * (len(todo) - i) / 60:.0f} min left, {len(failed):,} failed", flush=True)

    bib = defaultdict(Counter)   # source -> Counter(rows=..., title=..., ...)
    versions = read = 0
    with open(args.out / "m2_edge_cases.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=EDGE_FIELDS)
        writer.writeheader()
        for folder in papers:
            record = done.get(folder.name)
            if record is None:
                continue
            read += 1
            writer.writerows(record["rows"])
            versions += len(record["rows"])
            bib[record["source"]].update(record["bib"])
    with open(args.out / "m2_bib_fields.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["source", "rows"] + BIB_FIELDS)
        for source, counts in sorted(bib.items()):
            if counts["rows"]:
                writer.writerow([source, counts["rows"]] + [counts[f] for f in BIB_FIELDS])
    total = sum(counts["rows"] for counts in bib.values())
    print(f"done: {read:,} / {len(papers):,} papers, {versions:,} versions with LaTeX, {total:,} BibTeX rows "
          f"-> {args.out}")
    if failed:
        for name, error in failed[:10]:
            print(f"  failed {name}: {error}")
        sys.exit(f"{len(failed):,} papers failed, so the two CSV files are incomplete: run the same command again")


if __name__ == "__main__":
    main()
