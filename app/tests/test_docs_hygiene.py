"""Automated freshness and integrity checks for repository documentation."""
from __future__ import annotations

from pathlib import Path
import re

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = REPO_ROOT / "docs"
ALLOWED_TOP_DIRS = {"spec", "decision", "proposal", "verification", "需求池", "research"}
ALLOWED_TOP_FILES = {"版本路线图.md", "Github规范.md", "工作流.md", "BUG列表.md"}
ALLOWED_DOC_TYPES = {"spec", "decision", "proposal", "backlog", "verification", "guide", "buglist", "research"}

_FENCED_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")


def _require_docs() -> None:
    if not DOCS_DIR.is_dir():
        pytest.skip("docs/ not present in public-only checkout")


def _read_utf8_no_bom(path: Path) -> str:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{path} must be UTF-8 without BOM"
    return raw.decode("utf-8")


def _parse_frontmatter(path: Path) -> tuple[dict[str, str | list[str]], str]:
    text = _read_utf8_no_bom(path)
    lines = text.splitlines()
    assert len(lines) >= 3 and lines[0].strip() == "---", f"{path} missing YAML frontmatter"
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    assert end_idx is not None, f"{path} frontmatter not closed with ---"

    data: dict[str, str | list[str]] = {}
    current_list_key: str | None = None
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- "):
            assert current_list_key is not None, f"{path}: list item outside key: {line}"
            cast = data[current_list_key]
            assert isinstance(cast, list)
            cast.append(stripped[2:].strip())
            continue
        current_list_key = None
        assert ":" in stripped, f"{path}: invalid frontmatter line: {line}"
        key, value = stripped.split(":", 1)
        key = key.strip()
        value = value.strip()
        if value == "":
            data[key] = []
            current_list_key = key
        else:
            data[key] = value.strip("\"'")
    return data, "\n".join(lines[end_idx + 1 :])


def test_docs_top_level_whitelist() -> None:
    _require_docs()
    actual_dirs = {p.name for p in DOCS_DIR.iterdir() if p.is_dir()}
    actual_files = {p.name for p in DOCS_DIR.iterdir() if p.is_file()}
    unexpected_dirs = actual_dirs - ALLOWED_TOP_DIRS
    unexpected_files = actual_files - ALLOWED_TOP_FILES
    assert not unexpected_dirs, f"Unexpected dirs in docs/: {sorted(unexpected_dirs)}"
    assert not unexpected_files, f"Unexpected files in docs/: {sorted(unexpected_files)}"


def test_docs_frontmatter_and_active_status() -> None:
    _require_docs()
    md_files = sorted(DOCS_DIR.rglob("*.md"))
    assert md_files, "Expected active markdown files under docs/"
    for path in md_files:
        meta, _ = _parse_frontmatter(path)
        doc_type = meta.get("doc_type")
        status = meta.get("status")
        updated = meta.get("updated")
        assert isinstance(doc_type, str) and doc_type in ALLOWED_DOC_TYPES, f"{path}: invalid doc_type={doc_type!r}"
        assert status == "active", f"{path}: non-active docs must be archived, found status={status!r}"
        assert isinstance(updated, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", updated), (
            f"{path}: invalid updated={updated!r}"
        )


def test_docs_markdown_links_resolve() -> None:
    _require_docs()
    targets = [REPO_ROOT / "AGENTS.md", *sorted(DOCS_DIR.rglob("*.md"))]
    broken: list[str] = []
    for path in targets:
        text = _read_utf8_no_bom(path)
        cleaned = _INLINE_CODE_RE.sub("", _FENCED_BLOCK_RE.sub("", text))
        for match in _LINK_RE.finditer(cleaned):
            raw_target = match.group(1).strip()
            if raw_target.startswith("<") and raw_target.endswith(">"):
                raw_target = raw_target[1:-1].strip()
            if not raw_target or raw_target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel = raw_target.split("#", 1)[0].strip()
            if not rel:
                continue
            resolved = (path.parent / rel).resolve()
            if not resolved.exists():
                broken.append(f"{path.relative_to(REPO_ROOT)} -> {raw_target}")
    assert not broken, "Broken relative links:\n" + "\n".join(broken)


def test_spec_and_decision_code_refs_exist() -> None:
    _require_docs()
    for folder in ("spec", "decision"):
        files = sorted((DOCS_DIR / folder).glob("*.md"))
        assert files, f"Expected markdown files in docs/{folder}/"
        for path in files:
            meta, _ = _parse_frontmatter(path)
            refs = meta.get("code_refs")
            assert isinstance(refs, list) and refs, f"{path}: spec/decision docs must declare non-empty code_refs"
            for ref in refs:
                target = (REPO_ROOT / ref).resolve()
                assert target.exists(), f"{path}: missing code_ref {ref}"


def test_public_github_docs_synced() -> None:
    readme_zh = REPO_ROOT / "README.md"
    readme_en = REPO_ROOT / "readme.en.md"
    changelog = REPO_ROOT / "CHANGELOG.md"
    for path in (readme_zh, readme_en, changelog):
        assert path.is_file(), f"Missing public root file: {path.name}"

    zh_text = _read_utf8_no_bom(readme_zh)
    en_text = _read_utf8_no_bom(readme_en)
    cl_text = _read_utf8_no_bom(changelog)

    assert "readme.en.md" in zh_text, "README.md must link to readme.en.md"
    assert "README.md" in en_text, "readme.en.md must link to README.md"
    assert "### 简体中文" in cl_text and "### English" in cl_text, "CHANGELOG.md must include bilingual sections"
