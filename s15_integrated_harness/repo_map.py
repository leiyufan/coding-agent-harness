"""AST-based repository map generator for fast codebase navigation."""
import os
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


def build_repo_map(workdir: Path, subdir: str = "", max_chars: int = 8000) -> str:
    """Scan Python files under workdir/subdir and return a compact AST symbol map."""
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

    sections: list[str] = []
    total_chars = 0
    omitted = 0

    for py_file in py_files:
        symbols = _extract_file_symbols(py_file)
        if not symbols:
            continue
        rel_path = py_file.relative_to(base).as_posix()
        block = f"{rel_path}:\n" + "\n".join(symbols)
        if total_chars + len(block) > max_chars:
            omitted += 1
            continue
        sections.append(block)
        total_chars += len(block) + 2

    output = "\n\n".join(sections)
    if omitted:
        output += f"\n\n... ({omitted} more files omitted; pass 'subdir' to narrow scope)"
    return output or "(no top-level classes or functions found)"