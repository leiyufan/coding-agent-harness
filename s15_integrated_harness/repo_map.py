"""AST-based repository map generator for fast codebase navigation."""
import os
import re
import ast
from pathlib import Path

IGNORE_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".tasks", ".mailboxes", ".worktrees", ".memory", ".transcripts",
    ".task_outputs", "node_modules", ".next",
}


def _format_args(args: ast.arguments) -> str:
    parts = [arg.arg for arg in args.posonlyargs]
    if args.posonlyargs:
        parts.append("/")
    parts.extend(arg.arg for arg in args.args)
    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        parts.append("*")
    parts.extend(arg.arg for arg in args.kwonlyargs)
    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)


def _format_func(node: ast.FunctionDef | ast.AsyncFunctionDef, indent: str = "  ") -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
    return f"{indent}{prefix} {node.name}({_format_args(node.args)}){ret}  # L{node.lineno}-L{end_ln}"


def _extract_file_symbols(py_file: Path) -> list[str]:
    try:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
    except (OSError, SyntaxError, ValueError):
        return []

    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = [ast.unparse(b) for b in node.bases]
            base_str = f"({', '.join(bases)})" if bases else ""
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            lines.append(f"  class {node.name}{base_str}:  # L{node.lineno}-L{end_ln}")
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    lines.append(_format_func(item, indent="    "))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lines.append(_format_func(node, indent="  "))
    return lines


_STOP_TERMS = {
    "the", "and", "for", "not", "no", "in", "on", "of", "to", "is", "it",
    "an", "as", "at", "by", "or", "be", "if", "with", "from", "this", "that",
    "none", "self",
}


def _split_terms(text: str) -> list[str]:
    """Split camelCase / snake_case / whitespace queries into lowercase search terms."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    raw = [t.lower() for t in re.split(r"[^A-Za-z0-9\u4e00-\u9fff]+", spaced) if t]
    meaningful = [t for t in raw if len(t) >= 2 and t not in _STOP_TERMS]
    return list(dict.fromkeys(meaningful or [t for t in raw if t not in _STOP_TERMS] or raw))


def _score_candidate(rel_path: str, symbols: list[str], terms: list[str]) -> int:
    path_tokens = set(_split_terms(rel_path))
    sym_tokens = set(_split_terms("\n".join(symbols)))
    path_low = rel_path.lower()
    sym_low = "\n".join(symbols).lower()
    score = 0
    for term in terms:
        if term in path_tokens:
            score += 4
        elif len(term) >= 3 and term in path_low:
            score += 2
        if term in sym_tokens:
            score += 3
        elif len(term) >= 3 and term in sym_low:
            score += 1
    return score


def _format_dir_hint(dir_counts: dict[str, int]) -> str:
    if not dir_counts:
        return ""
    return "dirs: " + ", ".join(f"{k}({v})" for k, v in sorted(dir_counts.items())) + "; "


def build_repo_map(
    workdir: Path,
    subdir: str = "",
    max_chars: int = 8000,
    query: str = "",
    top_k: int = 10,
) -> str:
    """Scan Python files under workdir/subdir and return a compact AST symbol map.

    Pass `query` (space/snake/camel keywords) to rank and filter relevant files.
    Pass `top_k=0` to disable the file-count cap (useful for unfiltered ablations).
    """
    base = workdir.resolve()
    target = (base / subdir).resolve() if subdir else base
    if not target.is_relative_to(base):
        return f"Error: subdir '{subdir}' escapes workspace"
    if not target.exists():
        return f"Error: path '{subdir}' does not exist"

    py_files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS)
        for fname in sorted(filenames):
            if fname.endswith(".py"):
                py_files.append(Path(dirpath) / fname)

    if not py_files:
        return "(no Python files found)"

    terms = _split_terms(query) if query else []
    candidates: list[tuple[int, str, str]] = []
    dir_counts: dict[str, int] = {}

    for py_file in py_files:
        symbols = _extract_file_symbols(py_file)
        if not symbols:
            continue
        rel_path = py_file.relative_to(base).as_posix()
        top_dir = rel_path.split("/", 1)[0] if "/" in rel_path else "."
        dir_counts[top_dir] = dir_counts.get(top_dir, 0) + 1
        score = _score_candidate(rel_path, symbols, terms) if terms else 1
        if terms and score == 0:
            continue
        block = f"{rel_path}:\n" + "\n".join(symbols)
        candidates.append((score, rel_path, block))

    if terms and not candidates:
        return (
            f"(no symbols matched query '{query}'; "
            f"{_format_dir_hint(dir_counts)}retry with broader keywords or pass 'subdir')"
        )

    if terms:
        candidates.sort(key=lambda item: (-item[0], item[1]))

    limit = top_k if top_k > 0 else len(candidates)
    sections: list[str] = []
    total_chars = 0
    omitted = max(0, len(candidates) - limit)

    for _, _, block in candidates[:limit]:
        if total_chars + len(block) > max_chars:
            omitted += 1
            continue
        sections.append(block)
        total_chars += len(block) + 2

    output = "\n\n".join(sections)
    if omitted:
        suffix = (
            f"... ({omitted} more files omitted; "
            f"{_format_dir_hint(dir_counts)}pass 'query' or 'subdir' to narrow scope)"
        )
        output = f"{output}\n\n{suffix}" if output else suffix
    return output or "(no top-level classes or functions found)"