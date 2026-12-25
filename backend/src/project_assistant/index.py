"""只读结构索引（M1-02）：Markdown 标题行区间、Python 定义与直接调用。

约束：
- 只解析传入的快照文本，不 import/执行目标项目；
- 注释与字符串天然由 AST/围栏规则排除；
- 动态调用（globals().get / getattr / eval / 动态变量）无法确认时单列 ``uncertain``，
  不冒充直接调用。
"""

from __future__ import annotations

import ast
import re
from typing import Any, Dict, List, Optional, Tuple

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_DYNAMIC_LOOKUP_BUILTINS = {"getattr", "eval", "exec", "__import__"}


def parse_markdown(text: str) -> List[Dict[str, Any]]:
    """提取标题（忽略 ``` / ~~~ 围栏代码块里的 # 行）并计算节区行区间。"""
    lines = text.splitlines()
    headings: List[Dict[str, Any]] = []
    fence: Optional[str] = None
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = stripped[:3]
            if fence is None:
                fence = marker
                continue
            if fence == marker:
                fence = None
                continue
        if fence is not None:
            continue
        match = _HEADING_RE.match(line)
        if match:
            headings.append(
                {
                    "level": len(match.group(1)),
                    "title": match.group(2).strip(),
                    "line": idx,
                }
            )
    for i, heading in enumerate(headings):
        end_line = len(lines)
        for nxt in headings[i + 1 :]:
            if nxt["level"] <= heading["level"]:
                end_line = nxt["line"] - 1
                break
        heading["end_line"] = max(end_line, heading["line"])
    return headings


def _lookup_info(node: ast.Call) -> Optional[Dict[str, Any]]:
    """识别动态查找/执行调用，返回信息；普通调用返回 None。"""
    func = node.func
    if isinstance(func, ast.Name) and func.id in _DYNAMIC_LOOKUP_BUILTINS:
        target = None
        if func.id == "getattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
            if isinstance(node.args[1].value, str):
                target = node.args[1].value
        return {"kind": "dynamic_lookup", "target": target, "line": node.lineno}
    if isinstance(func, ast.Attribute) and func.attr in {"get", "getattr", "import_module"}:
        value = func.value
        is_namespace_lookup = (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id in {"globals", "locals", "vars"}
        )
        is_import_module = (
            func.attr == "import_module"
            and isinstance(value, ast.Name)
            and value.id in {"importlib", "import_module"}
        )
        if is_namespace_lookup or is_import_module:
            target = None
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                target = node.args[0].value
            return {"kind": "dynamic_lookup", "target": target, "line": node.lineno}
    return None


def _has_lookup(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Call) and _lookup_info(child) is not None:
            return True
    return False


class _PythonVisitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.definitions: List[Dict[str, Any]] = []
        self.calls: List[Dict[str, Any]] = []
        self.uncertain: List[Dict[str, Any]] = []
        self._names: List[str] = []
        self._dyn_stack: List[set] = [set()]

    def _qualname(self, name: str) -> str:
        return ".".join([*self._names, name]) if self._names else name

    def _caller_scope(self) -> str:
        return ".".join(self._names) if self._names else "<module>"

    def _visit_function(self, node: ast.AST) -> None:
        name = node.name  # type: ignore[attr-defined]
        qual = self._qualname(name)
        self.definitions.append(
            {
                "name": name,
                "qualname": qual,
                "kind": "function",
                "lineno": node.lineno,  # type: ignore[attr-defined]
                "end_lineno": getattr(node, "end_lineno", node.lineno),  # type: ignore[attr-defined]
                "is_async": isinstance(node, ast.AsyncFunctionDef),
            }
        )
        self._names.append(name)
        self._dyn_stack.append(set())
        for stmt in node.body:  # type: ignore[attr-defined]
            self.visit(stmt)
        self._dyn_stack.pop()
        self._names.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        qual = self._qualname(node.name)
        self.definitions.append(
            {
                "name": node.name,
                "qualname": qual,
                "kind": "class",
                "lineno": node.lineno,
                "end_lineno": getattr(node, "end_lineno", node.lineno),
                "is_async": False,
            }
        )
        self._names.append(node.name)
        self._dyn_stack.append(set())
        for stmt in node.body:
            self.visit(stmt)
        self._dyn_stack.pop()
        self._names.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        if _has_lookup(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self._dyn_stack[-1].add(target.id)
        self.visit(node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None and _has_lookup(node.value):
            if isinstance(node.target, ast.Name):
                self._dyn_stack[-1].add(node.target.id)
        if node.value is not None:
            self.visit(node.value)

    def visit_Call(self, node: ast.Call) -> None:
        info = _lookup_info(node)
        if info is not None:
            self.uncertain.append(
                {
                    "caller": self._caller_scope(),
                    "kind": info["kind"],
                    "line": info["line"],
                    "target": info.get("target"),
                    "expression": ast.unparse(node)[:160],
                }
            )
            return
        func = node.func
        if isinstance(func, ast.Name):
            if func.id in self._dyn_stack[-1]:
                self.uncertain.append(
                    {
                        "caller": self._caller_scope(),
                        "kind": "dynamic_call",
                        "line": node.lineno,
                        "target": func.id,
                        "expression": ast.unparse(node)[:160],
                    }
                )
                for arg in node.args:
                    self.visit(arg)
                return
            self.calls.append(
                {
                    "caller": self._caller_scope(),
                    "callee": func.id,
                    "line": node.lineno,
                    "col": getattr(node, "col_offset", 0),
                    "kind": "direct",
                }
            )
        elif isinstance(func, ast.Attribute):
            self.calls.append(
                {
                    "caller": self._caller_scope(),
                    "callee": ast.unparse(func)[:160],
                    "line": node.lineno,
                    "col": getattr(node, "col_offset", 0),
                    "kind": "attribute",
                }
            )
        self.generic_visit(node)


def parse_python(path: str, text: str) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """解析单个 Python 文件，返回 (索引条目, 解析错误或 None)。"""
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError) as exc:
        return (
            {
                "path": path,
                "definitions": [],
                "calls": [],
                "uncertain_calls": [],
                "call_graph": {},
            },
            {
                "path": path,
                "reason": "unparsable_python",
                "error": f"{type(exc).__name__}: {exc}",
                "line": getattr(exc, "lineno", None),
            },
        )
    visitor = _PythonVisitor(path)
    for stmt in tree.body:
        visitor.visit(stmt)
    definitions = sorted(visitor.definitions, key=lambda d: (d["lineno"], d["qualname"]))
    calls = sorted(visitor.calls, key=lambda c: (c["line"], c["col"], c["callee"]))
    uncertain = sorted(set(
        (
            item["line"],
            item["kind"],
            item["caller"],
            item.get("target") or "",
            item["expression"],
        )
        for item in visitor.uncertain
    ))
    call_graph: Dict[str, List[str]] = {}
    for call in calls:
        if call["kind"] == "direct":
            call_graph.setdefault(call["caller"], [])
            if call["callee"] not in call_graph[call["caller"]]:
                call_graph[call["caller"]].append(call["callee"])

    entry = {
        "path": path,
        "definitions": definitions,
        "calls": calls,
        "uncertain_calls": [
            {
                "caller": caller,
                "kind": kind,
                "line": line,
                "target": target,
                "expression": expression,
            }
            for line, kind, caller, target, expression in uncertain
        ],
        "call_graph": {k: sorted(set(v)) for k, v in sorted(call_graph.items())},
    }
    return entry, None


def build_index(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """从快照的临时内容构建 Markdown/Python 索引与解析错误列表（确定性排序）。"""
    contents: Dict[str, str] = snapshot.get("contents") or {}
    file_kinds = {item["path"]: item["kind"] for item in snapshot["scope"]["files"]}
    # 显式纳入内容的新增文件（include_new_content=True）在 scope.new_files 里
    for item in snapshot["scope"].get("new_files") or []:
        if item.get("content_included"):
            file_kinds[item["path"]] = item.get("kind") or ""
    markdown: List[Dict[str, Any]] = []
    python: List[Dict[str, Any]] = []
    parse_errors: List[Dict[str, Any]] = []
    for path in sorted(contents):
        kind = file_kinds.get(path)
        text = contents[path]
        if kind == "markdown":
            markdown.append({"path": path, "headings": parse_markdown(text)})
        elif kind == "python":
            entry, error = parse_python(path, text)
            python.append(entry)
            if error:
                parse_errors.append(error)
    return {
        "schema_version": 1,
        "markdown": markdown,
        "python": python,
        "parse_errors": parse_errors,
    }
