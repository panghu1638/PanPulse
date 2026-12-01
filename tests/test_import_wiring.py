# -*- coding: utf-8 -*-
"""导入接线锁：调用 db 连接的函数必须在模块级或本函数内完成导入。

P3-2 统一 db.get_conn 时曾出现「调用点改了名、导入没插上」的静默坏线
（market_verdict/decision_engine/battle_plan/trend_confirm_screener 四处，
live 数据路径 NameError，测试全绿未覆盖——2026-08-27 终验发现）。此测试用
AST 扫描把这类断线锁死在 CI 层，不再依赖运行时踩雷。
"""
import ast
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"


def _imported_names(stmts):
    """语句块里 `from db import ...` 引入的别名集合（a as b 记 b）。"""
    names = set()
    for node in stmts:
        if isinstance(node, ast.ImportFrom) and node.module == "db":
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def test_db_connection_call_sites_are_wired():
    offenders = []
    for path in sorted(BACKEND_DIR.glob("*.py")):
        if path.name.startswith("_") or path.name == "db.py":
            continue  # db.py 自己定义 get_conn
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        module_names = _imported_names(tree.body)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            local_names = _imported_names(node.body)
            for call_name in ("db_get_conn", "get_conn"):
                calls = [
                    n.lineno
                    for n in ast.walk(node)
                    if isinstance(n, ast.Name) and n.id == call_name and isinstance(n.ctx, ast.Load)
                ]
                if calls and call_name not in module_names and call_name not in local_names:
                    offenders.append(f"{path.name}:{calls[0]} {call_name}")
    assert not offenders, "db 连接调用点缺导入（NameError 断线）: " + ", ".join(offenders)
